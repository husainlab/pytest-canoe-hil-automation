"""ECU UDS and decoded CAN client using the local Vector CAN interface."""

from __future__ import annotations

import math
import os
import threading
import time
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Mapping


OPERATING_STATE_DID = 0xF200


@dataclass(frozen=True)
class VectorCanConfig:
    channel: int
    app_name: str = "python-can"
    tx_id: int = 0x7E0
    rx_id: int = 0x7E8
    timeout_s: float = 2.0
    dbc_path: str | None = None
    allow_can_commands: bool = False
    allow_did_writes: bool = False

    def __post_init__(self) -> None:
        if self.channel < 0:
            raise ValueError("channel must be a non-negative Vector channel index")
        if not self.app_name.strip():
            raise ValueError("app_name must not be empty")
        for name, value in (("tx_id", self.tx_id), ("rx_id", self.rx_id)):
            if not 0 <= value <= 0x7FF:
                raise ValueError(f"{name} must be an 11-bit CAN identifier")
        if not math.isfinite(self.timeout_s) or self.timeout_s <= 0:
            raise ValueError("timeout_s must be a positive finite value")

    @classmethod
    def from_environment(cls) -> VectorCanConfig:
        channel_value = os.environ.get("TEST_CAN_CHANNEL")
        if channel_value is None:
            raise ValueError(
                "Set TEST_CAN_CHANNEL to the Vector channel index configured "
                "for the python-can application."
            )

        try:
            channel = int(channel_value, 10)
            tx_id = int(os.environ.get("TEST_CAN_TX_ID", "0x7E0"), 0)
            rx_id = int(os.environ.get("TEST_CAN_RX_ID", "0x7E8"), 0)
            timeout_s = float(os.environ.get("TEST_UDS_TIMEOUT_S", "2.0"))
        except ValueError as exc:
            raise ValueError(
                "TEST_CAN_CHANNEL, TEST_CAN_TX_ID, TEST_CAN_RX_ID, and "
                "TEST_UDS_TIMEOUT_S must contain valid numeric values."
            ) from exc

        return cls(
            channel=channel,
            app_name=os.environ.get("TEST_VECTOR_APP", "python-can"),
            tx_id=tx_id,
            rx_id=rx_id,
            timeout_s=timeout_s,
            dbc_path=os.environ.get("TEST_DBC_PATH"),
            allow_can_commands=os.environ.get("TEST_ALLOW_CAN_COMMANDS") == "1",
            allow_did_writes=os.environ.get("TEST_ALLOW_DID_WRITES") == "1",
        )


class _RelevantCanFrames:
    def __init__(self) -> None:
        self._message_names_by_id: dict[int, str] = {}
        self._queues: dict[str, deque[Any]] = {}
        self._overflowed: set[str] = set()
        self._condition = threading.Condition()

    def subscribe(self, frame_id: int, message_name: str) -> None:
        with self._condition:
            existing_name = self._message_names_by_id.get(frame_id)
            if existing_name is not None and existing_name != message_name:
                raise ValueError(
                    f"CAN frame 0x{frame_id:X} is already mapped to "
                    f"{existing_name!r}"
                )
            self._message_names_by_id[frame_id] = message_name
            self._queues.setdefault(message_name, deque())

    def __call__(self, message: Any) -> None:
        self.on_message_received(message)

    def on_message_received(self, message: Any) -> None:
        message_name = self._message_names_by_id.get(message.arbitration_id)
        if message_name is None:
            return

        with self._condition:
            queue = self._queues[message_name]
            if len(queue) >= 256:
                queue.popleft()
                self._overflowed.add(message_name)
            queue.append(message)
            self._condition.notify_all()

    def next_frame(self, message_name: str, timeout_s: float) -> Any:
        deadline = time.monotonic() + timeout_s
        with self._condition:
            while True:
                if message_name in self._overflowed:
                    raise RuntimeError(
                        f"CAN frame queue overflowed for {message_name}"
                    )

                queue = self._queues.get(message_name)
                if queue:
                    return queue.popleft()

                remaining_s = deadline - time.monotonic()
                if remaining_s <= 0:
                    raise TimeoutError(
                        f"No {message_name} CAN frame arrived within "
                        f"{timeout_s:g} s"
                    )
                self._condition.wait(remaining_s)

    def discard_pending(self, message_name: str) -> None:
        with self._condition:
            queue = self._queues.get(message_name)
            if queue is None:
                raise ValueError(f"Unsupported monitor message: {message_name!r}")
            queue.clear()
            self._overflowed.discard(message_name)


@dataclass(frozen=True)
class SecuritySeedRequestResult:
    level: int
    seed_provided: bool
    seed_length: int | None = None
    negative_response_code: int | None = None
    negative_response_name: str | None = None


@dataclass(frozen=True)
class DidWriteResult:
    did: int
    value: bytes
    payload_length: int
    did_echo: int


def _make_uds_client_config(
    default_config: Mapping[str, Any], raw_did_codec: Any
) -> dict[str, Any]:
    config = dict(default_config)
    config["data_identifiers"] = {"default": raw_did_codec}
    config["p2_timeout"] = 1.0
    config["use_server_timing"] = False
    return config


@dataclass(frozen=True)
class OperatingStateRequestResult:
    seed_result: SecuritySeedRequestResult
    did_write: DidWriteResult | None


class DiagnosticClient:
    """UDS read/session client with seed-request-only SecurityAccess support."""

    def __init__(self, config: VectorCanConfig) -> None:
        self.config = config
        self._bus = None
        self._notifier = None
        self._client = None
        self._database = None
        self._frames = None
        self._periodic_tasks = ExitStack()

    def __enter__(self) -> DiagnosticClient:
        import can
        import cantools
        import isotp
        import udsoncan
        from udsoncan.client import Client
        from udsoncan.connections import PythonIsoTpConnection

        class RawDidCodec(udsoncan.DidCodec):
            def encode(self, value: bytes) -> bytes:
                if not isinstance(value, bytes):
                    raise TypeError("raw DID values must be bytes")
                return value

            def decode(self, payload: bytes) -> bytes:
                return payload

            def __len__(self) -> int:
                raise udsoncan.DidCodec.ReadAllRemainingData

        if self.config.dbc_path is not None:
            self._database = cantools.database.load_file(
                Path(self.config.dbc_path)
            )

        try:
            self._bus = can.Bus(
                interface="vector",
                channel=self.config.channel,
                app_name=self.config.app_name,
                receive_own_messages=True,
            )
            self._notifier = can.Notifier(self._bus, [])
            if self._database is not None:
                self._frames = _RelevantCanFrames()
                self._notifier.add_listener(self._frames)
            address = isotp.Address(
                isotp.AddressingMode.Normal_11bits,
                txid=self.config.tx_id,
                rxid=self.config.rx_id,
            )
            stack = isotp.NotifierBasedCanStack(
                bus=self._bus,
                notifier=self._notifier,
                address=address,
            )
            connection = PythonIsoTpConnection(stack)
            uds_config = _make_uds_client_config(
                udsoncan.configs.default_client_config,
                RawDidCodec,
            )
            self._client = Client(
                connection,
                config=uds_config,
                request_timeout=self.config.timeout_s,
            )
            self._client.open()
        except BaseException:
            self.close()
            raise

        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        client = self._client
        notifier = self._notifier
        bus = self._bus
        self._client = None
        self._notifier = None
        self._bus = None
        self._frames = None
        self._database = None

        try:
            self._periodic_tasks.close()
        finally:
            try:
                if client is not None:
                    client.close()
            finally:
                try:
                    if notifier is not None:
                        notifier.stop()
                finally:
                    if bus is not None:
                        bus.shutdown()

    def tester_present(self) -> None:
        client = self._require_open()
        with client.suppress_positive_response:
            client.tester_present()

    def enter_extended_session(self) -> None:
        self._require_open().change_session(0x03)

    def read_did(self, did: int) -> bytes:
        if not 0 <= did <= 0xFFFF:
            raise ValueError("DID must be a 16-bit value")

        response = self._require_open().read_data_by_identifier(did)
        value = response.service_data.values.get(did)
        if not isinstance(value, bytes):
            raise RuntimeError(
                f"UDS response for DID 0x{did:04X} did not contain raw bytes"
            )
        return value

    def write_did(self, did: int, value: bytes) -> DidWriteResult:
        if not self.config.allow_did_writes:
            raise RuntimeError(
                "UDS DID writes are disabled; set TEST_ALLOW_DID_WRITES=1 "
                "for an explicitly authorized test."
            )
        if type(did) is not int or not 0 <= did <= 0xFFFF:
            raise ValueError("DID must be a 16-bit integer")
        if not isinstance(value, bytes) or not value:
            raise ValueError("DID write value must be non-empty bytes")

        response = self._require_open().write_data_by_identifier(did, value)
        if response is None:
            raise RuntimeError(
                f"ECU returned no positive response for DID 0x{did:04X}"
            )
        did_echo = response.service_data.did_echo
        if did_echo != did:
            raise RuntimeError(
                f"ECU acknowledged DID 0x{did_echo:04X}; "
                f"requested DID 0x{did:04X}"
            )
        return DidWriteResult(
            did=did,
            value=value,
            payload_length=len(value),
            did_echo=did_echo,
        )

    def write_did_fields(
        self,
        did: int,
        expected_length: int,
        fields: Mapping[int, tuple[int, int]],
    ) -> DidWriteResult:
        if type(expected_length) is not int or expected_length <= 0:
            raise ValueError("expected_length must be a positive integer")
        if not fields:
            raise ValueError("at least one DID field update is required")

        current = self.read_did(did)
        if len(current) != expected_length:
            raise RuntimeError(
                f"DID 0x{did:04X} must contain {expected_length} bytes; "
                f"received {len(current)}"
            )

        updated = bytearray(current)
        for byte_index, (mask, value) in fields.items():
            if (
                type(byte_index) is not int
                or not 0 <= byte_index < expected_length
            ):
                raise ValueError(
                    f"byte index {byte_index!r} is outside DID "
                    f"0x{did:04X} data"
                )
            if type(mask) is not int or not 0 < mask <= 0xFF:
                raise ValueError("field mask must be an integer from 1 to 255")
            if (
                type(value) is not int
                or value < 0
                or value > 0xFF
                or value & ~mask
            ):
                raise ValueError("field value must fit within its byte mask")
            updated[byte_index] = (
                updated[byte_index] & ~mask
            ) | value

        payload = bytes(updated)
        result = self.write_did(did, payload)
        readback = self.read_did(did)
        if readback != payload:
            raise RuntimeError(
                f"DID 0x{did:04X} readback was "
                f"{readback.hex(' ').upper()}; expected "
                f"{payload.hex(' ').upper()}"
            )
        return result

    def begin_diagnostic_write_session(
        self, security_level: int = 0x01
    ) -> SecuritySeedRequestResult:
        self.tester_present()
        time.sleep(0.1)
        self.enter_extended_session()
        time.sleep(0.1)
        seed_result = self.request_security_seed(level=security_level)
        if not seed_result.seed_provided:
            detail = seed_result.negative_response_name or "no seed returned"
            raise RuntimeError(
                f"SecurityAccess seed request (level 0x{security_level:02X}) "
                f"failed before DID writes: {detail}"
            )
        time.sleep(0.1)
        return seed_result

    def send_can_signal_values(
        self, message_name: str, signal_values: Mapping[str, object]
    ) -> None:
        if not self.config.allow_can_commands:
            raise RuntimeError(
                "CAN command transmission is disabled; set "
                "TEST_ALLOW_CAN_COMMANDS=1 for an explicitly authorized test."
            )
        database = self._require_database()
        message = database.get_message_by_name(message_name)
        values = {
            signal.name: (
                signal.initial
                if signal.initial is not None
                else signal.minimum
                if signal.minimum is not None
                else 0
            )
            for signal in message.signals
        }
        values.update(signal_values)
        payload = message.encode(values)
        can_message = self._require_bus_message(
            message.frame_id,
            payload,
            message.is_extended_frame,
            message.is_fd,
        )
        self._require_open()
        self._bus.send(can_message)

    def start_periodic_can_messages(self, selections: list[tuple[Any, int]]) -> None:
        if not self.config.allow_can_commands:
            raise RuntimeError(
                "CAN command transmission is disabled; set "
                "TEST_ALLOW_CAN_COMMANDS=1 for an explicitly authorized test."
            )
        self._require_open()
        bus = self._bus
        if bus is None:
            raise RuntimeError("CAN bus is not open")
        if not selections:
            raise ValueError("At least one periodic CAN message is required")
        frames = []
        seen_ids = set()
        for database, frame_id in selections:
            if frame_id in seen_ids:
                raise ValueError(f"Duplicate periodic CAN ID 0x{frame_id:X}")
            seen_ids.add(frame_id)
            message = database.get_message_by_frame_id(frame_id)
            if message.cycle_time is None or message.cycle_time <= 0:
                raise ValueError(f"{message.name} has no positive DBC cycle time")
            missing = [signal.name for signal in message.signals if signal.initial is None]
            if missing:
                raise ValueError(
                    f"{message.name} has no DBC initial value for: {', '.join(missing)}"
                )
            payload = message.encode(
                {signal.name: signal.initial for signal in message.signals}
            )
            frame = self._require_bus_message(
                message.frame_id, payload, message.is_extended_frame, message.is_fd
            )
            frames.append((frame, message.cycle_time / 1000.0))

        with ExitStack() as pending:
            for frame, period in frames:
                task = bus.send_periodic(frame, period)
                pending.callback(task.stop)
            self._periodic_tasks.enter_context(pending.pop_all())

    def start_can_trace(self, path: Path):
        from test_support.can_trace import CanTrace

        if self._notifier is None:
            raise RuntimeError("CAN notifier is not open")
        path.parent.mkdir(parents=True, exist_ok=True)
        return CanTrace(self._notifier, path)

    def request_security_seed(
        self, level: int = 0x01
    ) -> SecuritySeedRequestResult:
        """Request a SecurityAccess seed without exposing raw seed bytes."""
        from udsoncan.exceptions import NegativeResponseException
        from udsoncan.services import SecurityAccess

        request = SecurityAccess.make_request(
            level=level,
            mode=SecurityAccess.Mode.RequestSeed,
        )
        try:
            response = self._require_open().send_request(request)
        except NegativeResponseException as exc:
            return SecuritySeedRequestResult(
                level=level,
                seed_provided=False,
                negative_response_code=exc.response.code,
                negative_response_name=exc.response.code_name,
            )

        if response is None:
            raise RuntimeError(
                f"ECU returned no response to the level-0x{level:02X} seed request"
            )

        response = SecurityAccess.interpret_response(
            response,
            mode=SecurityAccess.Mode.RequestSeed,
        )
        service_data = response.service_data
        if service_data.security_level_echo != level:
            raise RuntimeError(
                "ECU returned a seed for an unexpected security level "
                f"0x{service_data.security_level_echo:02X}"
            )
        if not isinstance(service_data.seed, bytes):
            raise RuntimeError(
                f"ECU returned an invalid level-0x{level:02X} seed"
            )

        return SecuritySeedRequestResult(
            level=level,
            seed_provided=True,
            seed_length=len(service_data.seed),
        )

    def request_ignition_on_state(self) -> OperatingStateRequestResult:
        """Request security access, then request IgnitionOn state using the DID."""
        self.enter_extended_session()
        seed_result = self.request_security_seed()
        if not seed_result.seed_provided:
            return OperatingStateRequestResult(
                seed_result=seed_result,
                did_write=None,
            )

        time.sleep(0.2)
        did_write = self.write_did(OPERATING_STATE_DID, b"\x02")
        return OperatingStateRequestResult(
            seed_result=seed_result,
            did_write=did_write,
        )

    def write_operating_state(self, state_value: int) -> DidWriteResult:
        if type(state_value) is not int or state_value not in range(1, 7):
            raise ValueError("state_value must be an OperatingState value 1-6")
        if not self.config.allow_did_writes:
            raise RuntimeError(
                "Operating-state DID writes are disabled; set "
                "TEST_ALLOW_DID_WRITES=1 for an explicitly authorized test."
            )

        self.enter_extended_session()
        seed_result = self.request_security_seed()
        if not seed_result.seed_provided:
            detail = (
                seed_result.negative_response_name or "no seed returned"
            )
            raise RuntimeError(
                f"SecurityAccess seed request failed before state write: {detail}"
            )
        time.sleep(0.2)
        return self.write_did(OPERATING_STATE_DID, bytes((state_value,)))

    def hard_reset(self) -> None:
        from udsoncan.services import ECUReset

        request = ECUReset.make_request(reset_type=0x01)
        response = self._require_open().send_request(request)
        if response is None:
            raise RuntimeError(
                "ECU returned no response to the hard-reset request"
            )

    def clear_pending_frames(self, message_name: str) -> None:
        frames = self._frames
        if frames is None:
            raise RuntimeError("CAN frame monitoring is not initialized")
        message = self._require_database().get_message_by_name(message_name)
        frames.subscribe(message.frame_id, message.name)
        frames.discard_pending(message_name)

    def read_signal(
        self,
        message_name: str,
        signal_name: str,
        timeout_s: float = 2.0,
    ) -> object:
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be a positive finite value")
        database = self._require_database()
        frames = self._frames
        if frames is None:
            raise RuntimeError("CAN frame monitoring is not initialized")
        message = database.get_message_by_name(message_name)
        frames.subscribe(message.frame_id, message.name)
        if signal_name not in {signal.name for signal in message.signals}:
            raise ValueError(
                f"Signal {signal_name!r} is not in message {message_name!r}"
            )
        frame = frames.next_frame(message_name, timeout_s)
        return message.decode(frame.data, decode_choices=True)[signal_name]

    def wait_for_signal(
        self,
        message_name: str,
        signal_name: str,
        expected_value: object,
        timeout_s: float,
    ) -> dict[str, object]:
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be a positive finite value")
        database = self._require_database()
        frames = self._frames
        if frames is None:
            raise RuntimeError("CAN frame monitoring is not initialized")
        message = database.get_message_by_name(message_name)
        frames.subscribe(message.frame_id, message.name)
        if signal_name not in {signal.name for signal in message.signals}:
            raise ValueError(
                f"Signal {signal_name!r} is not in message {message_name!r}"
            )
        deadline = time.monotonic() + timeout_s
        while True:
            remaining_s = deadline - time.monotonic()
            if remaining_s <= 0:
                raise TimeoutError(
                    f"{message_name}.{signal_name} did not reach "
                    f"{expected_value!r} within {timeout_s:g} s"
                )
            frame = frames.next_frame(message_name, remaining_s)
            decoded = message.decode(frame.data, decode_choices=True)
            if decoded[signal_name] == expected_value:
                return decoded

    def collect_signal_values(
        self,
        message_name: str,
        signal_name: str,
        duration_s: float,
    ) -> list[object]:
        if not math.isfinite(duration_s) or duration_s <= 0:
            raise ValueError("duration_s must be a positive finite value")
        database = self._require_database()
        frames = self._frames
        if frames is None:
            raise RuntimeError("CAN frame monitoring is not initialized")
        message = database.get_message_by_name(message_name)
        frames.subscribe(message.frame_id, message.name)
        if signal_name not in {signal.name for signal in message.signals}:
            raise ValueError(
                f"Signal {signal_name!r} is not in message {message_name!r}"
            )
        deadline = time.monotonic() + duration_s
        values = []
        while True:
            remaining_s = deadline - time.monotonic()
            if remaining_s <= 0:
                return values
            try:
                frame = frames.next_frame(message_name, remaining_s)
            except TimeoutError:
                return values
            decoded = message.decode(frame.data, decode_choices=True)
            values.append(decoded[signal_name])

    def _require_open(self):
        if self._client is None:
            raise RuntimeError("DiagnosticClient is not open")
        return self._client

    def _require_database(self):
        if self._database is None:
            raise RuntimeError("Set TEST_DBC_PATH before CAN signal operations")
        return self._database

    def _require_bus_message(
        self,
        arbitration_id: int,
        payload: bytes,
        is_extended_id: bool,
        is_fd: bool,
    ):
        import can

        return can.Message(
            arbitration_id=arbitration_id,
            data=payload,
            is_extended_id=is_extended_id,
            is_fd=is_fd,
        )
