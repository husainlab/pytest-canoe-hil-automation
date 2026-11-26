"""Client for the allow-listed CANoe CAPL bridge."""

from __future__ import annotations

import math
import os
import socket
import threading
import time
from dataclasses import dataclass
from types import TracebackType
from typing import Callable


_MAX_RESPONSE_BYTES = 16384


@dataclass(frozen=True)
class IoSnapshot:
    sampled_at: float
    sequence: int
    values: dict[str, int | float]


class BridgeError(RuntimeError):
    """Base error for bridge communication and protocol failures."""


class BridgeUnavailable(BridgeError):
    """The CANoe TCP bridge could not be reached."""


class BridgeTimeout(BridgeUnavailable):
    """The bridge did not respond before the configured timeout."""


class BridgeProtocolError(BridgeError):
    """The bridge returned an invalid or unexpected response."""


class BridgeRejected(BridgeError):
    """The bridge rejected a command."""


class BridgeClient:
    """Send allow-listed requests over one connection to the CAPL server."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 50051,
        timeout_s: float = 2.0,
    ) -> None:
        if not 1 <= port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be a positive finite value")

        self.host = host
        self.port = port
        self.timeout_s = timeout_s
        self._connection: socket.socket | None = None
        self._request_lock = threading.Lock()
        self._state_changed = threading.Condition()
        self._reader_thread: threading.Thread | None = None
        self._reader_stop = threading.Event()
        self._pending_event: threading.Event | None = None
        self._pending_response: str | None = None
        self._pending_error: BridgeError | None = None
        self._reader_error: BridgeError | None = None
        self._stream_error: BridgeError | None = None
        self._latest_snapshot: IoSnapshot | None = None

    def __enter__(self) -> BridgeClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        connection = self._connection
        self._connection = None
        reader = self._reader_thread
        self._reader_thread = None
        self._reader_stop.set()
        with self._state_changed:
            if self._pending_event is not None:
                self._pending_error = BridgeUnavailable(
                    "Bridge connection closed while waiting for a response"
                )
                self._pending_event.set()
            self._state_changed.notify_all()
        if connection is not None:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            connection.close()
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=1.0)

    @classmethod
    def from_environment(cls) -> BridgeClient:
        """Create a client using the documented bridge environment."""
        try:
            host = os.environ.get("TEST_TCP_HOST", "127.0.0.1")
            port = int(os.environ.get("TEST_TCP_PORT", "50051"))
            timeout_s = float(os.environ.get("TEST_TCP_TIMEOUT_S", "2.0"))
        except ValueError as exc:
            raise ValueError(
                "TEST_TCP_PORT and TEST_TCP_TIMEOUT_S must be numeric"
            ) from exc
        return cls(
            host=host,
            port=port,
            timeout_s=timeout_s,
        )

    def ping(self) -> None:
        response = self._request("PING")
        fields = response.split("|")
        if (
            len(fields) != 4
            or fields[:2] != ["OK", "PONG"]
            or not fields[2]
            or fields[3] != "2"
        ):
            raise BridgeProtocolError(f"Unexpected PING response: {response!r}")

    def get_capabilities(self) -> dict[str, str]:
        fields = self._request("CAPS").split("|", 2)
        if len(fields) != 3 or fields[:2] != ["OK", "CAPS"]:
            raise BridgeProtocolError("Malformed CAPS response")

        capabilities: dict[str, str] = {}
        for item in fields[2].split(";"):
            key, separator, value = item.partition("=")
            if not separator or not key or not value or key in capabilities:
                raise BridgeProtocolError("Malformed CAPS capability list")
            capabilities[key] = value
        return capabilities

    def read_system_variable(self, namespace: str, name: str) -> int:
        _validate_system_variable_name(namespace, name)

        fields = self._request(f"GET|SYSVAR|{namespace}|{name}").split("|")
        if len(fields) != 3 or fields[:2] != ["OK", "INT"]:
            raise BridgeProtocolError(
                f"Malformed system variable response for {namespace}::{name}"
            )
        try:
            return int(fields[2])
        except ValueError as exc:
            raise BridgeProtocolError(
                f"Non-integer system variable value for {namespace}::{name}: "
                f"{fields[2]!r}"
            ) from exc

    def set_system_variable(
        self, namespace: str, name: str, value: int
    ) -> int:
        _validate_system_variable_name(namespace, name)
        if type(value) is not int:
            raise TypeError("system variable value must be an integer")

        fields = self._request(
            f"SET|SYSVAR|{namespace}|{name}|{value}"
        ).split("|")
        if len(fields) != 3 or fields[:2] != ["OK", "INT"]:
            raise BridgeProtocolError(
                f"Malformed system variable write acknowledgement for "
                f"{namespace}::{name}"
            )
        try:
            actual = int(fields[2])
        except ValueError as exc:
            raise BridgeProtocolError(
                f"Non-integer system variable acknowledgement for "
                f"{namespace}::{name}: {fields[2]!r}"
            ) from exc
        if actual != value:
            raise BridgeProtocolError(
                f"{namespace}::{name} readback was {actual}, requested {value}"
            )
        return actual

    def read_io_snapshot(self) -> IoSnapshot:
        self._ensure_connection()
        snapshot = self._wait_for_snapshot(None, self.timeout_s)
        if snapshot is None:
            raise BridgeTimeout("Stopped before receiving a CANoe I/O snapshot")
        return snapshot

    def monitor_io(
        self,
        callback: Callable[[IoSnapshot], None],
        stop_event: threading.Event,
        interval_s: float = 0.1,
    ) -> None:
        if not math.isfinite(interval_s) or interval_s <= 0:
            raise ValueError("interval_s must be a positive finite value")

        self._ensure_connection()
        next_sample = time.monotonic()
        last_sequence: int | None = None
        while not stop_event.is_set():
            snapshot = self._wait_for_snapshot(
                last_sequence, self.timeout_s, stop_event
            )
            if snapshot is None:
                return
            last_sequence = snapshot.sequence
            if time.monotonic() >= next_sample:
                callback(snapshot)
                next_sample = time.monotonic() + interval_s

    def read_io_value(self, channel: str, property_name: str) -> int | float:
        if not _valid_io_channel(channel):
            raise ValueError(f"Invalid I/O channel name: {channel!r}")
        if property_name not in {"Avg", "DigitalOutput"}:
            raise ValueError("property_name must be 'Avg' or 'DigitalOutput'")

        fields = self._request(
            f"GET|IO|{channel}|{property_name}"
        ).split("|")
        expected_type = "FLOAT" if property_name == "Avg" else "INT"
        if len(fields) != 3 or fields[:2] != ["OK", expected_type]:
            raise BridgeProtocolError(
                f"Malformed {property_name} response for {channel}"
            )
        try:
            value = float(fields[2]) if property_name == "Avg" else int(fields[2])
        except ValueError as exc:
            raise BridgeProtocolError(
                f"Invalid {property_name} value for {channel}: {fields[2]!r}"
            ) from exc
        if isinstance(value, float) and not math.isfinite(value):
            raise BridgeProtocolError(
                f"Non-finite {property_name} value for {channel}: {value}"
            )
        if property_name == "DigitalOutput" and value not in (0, 1):
            raise BridgeProtocolError(
                f"Out-of-range DigitalOutput value for {channel}: {value}"
            )
        return value

    def set_digital_output(self, channel: str, value: int | bool) -> int:
        if not _valid_io_channel(channel):
            raise ValueError(f"Invalid I/O channel name: {channel!r}")
        if type(value) not in (bool, int) or value not in (0, 1):
            raise ValueError("DigitalOutput value must be 0 or 1")

        requested = int(value)
        fields = self._request(
            f"SET|IO|{channel}|{requested}"
        ).split("|")
        if len(fields) != 3 or fields[:2] != ["OK", "INT"]:
            raise BridgeProtocolError(
                f"Malformed DigitalOutput acknowledgement for {channel}"
            )
        try:
            actual = int(fields[2])
        except ValueError as exc:
            raise BridgeProtocolError(
                f"Non-integer DigitalOutput acknowledgement for {channel}: "
                f"{fields[2]!r}"
            ) from exc
        if actual != requested:
            raise BridgeProtocolError(
                f"{channel} readback was {actual}, requested {requested}"
            )
        return actual

    def _request(self, command: str) -> str:
        if not command or "\n" in command or "\r" in command:
            raise ValueError("command must be a non-empty single line")

        try:
            request = command.encode("ascii") + b"\n"
        except UnicodeEncodeError as exc:
            raise ValueError("command must contain ASCII characters only") from exc

        with self._request_lock:
            connection = self._ensure_connection()
            response_event = threading.Event()
            with self._state_changed:
                self._pending_event = response_event
                self._pending_response = None
                self._pending_error = None

            try:
                connection.sendall(request)
            except (TimeoutError, OSError) as exc:
                self.close()
                raise BridgeUnavailable(
                    f"Cannot send command to {self.host}:{self.port}: {exc}"
                ) from exc

            if not response_event.wait(self.timeout_s):
                self.close()
                raise BridgeTimeout(
                    f"Timed out communicating with {self.host}:{self.port}"
                )

            with self._state_changed:
                response = self._pending_response
                pending_error = self._pending_error
                self._pending_event = None
                self._pending_response = None
                self._pending_error = None

            if pending_error is not None:
                self.close()
                raise pending_error
            if response is None:
                self.close()
                raise BridgeProtocolError("Bridge completed without a response")

        if response.startswith("ERR|"):
            raise BridgeRejected(response)
        if not response.startswith("OK|"):
            self.close()
            raise BridgeProtocolError(f"Unexpected bridge response: {response!r}")
        return response


    def _ensure_connection(self) -> socket.socket:
        connection = self._connection
        reader = self._reader_thread
        if (
            connection is not None
            and reader is not None
            and reader.is_alive()
            and self._reader_error is None
        ):
            return connection

        if connection is not None:
            self.close()

        try:
            connection = socket.create_connection(
                (self.host, self.port), timeout=self.timeout_s
            )
            connection.settimeout(0.2)
        except (TimeoutError, OSError) as exc:
            raise BridgeUnavailable(
                f"Cannot communicate with {self.host}:{self.port}: {exc}"
            ) from exc

        self._connection = connection
        self._reader_stop = threading.Event()
        with self._state_changed:
            self._reader_error = None
            self._stream_error = None
            self._latest_snapshot = None
        reader = threading.Thread(
            target=self._reader_loop,
            args=(connection, self._reader_stop),
            name="canoe-tcp-bridge-reader",
            daemon=True,
        )
        self._reader_thread = reader
        reader.start()
        return connection

    def _reader_loop(
        self, connection: socket.socket, stop_event: threading.Event
    ) -> None:
        received = bytearray()
        while not stop_event.is_set():
            try:
                chunk = connection.recv(4096)
            except socket.timeout:
                continue
            except OSError as exc:
                if not stop_event.is_set():
                    self._fail_reader(
                        BridgeUnavailable(f"Bridge connection failed: {exc}")
                    )
                return
            if not chunk:
                if not stop_event.is_set():
                    self._fail_reader(BridgeUnavailable("Bridge closed the connection"))
                return

            received.extend(chunk)
            if len(received) > _MAX_RESPONSE_BYTES and b"\n" not in received:
                self._fail_reader(
                    BridgeProtocolError("Bridge response line is too large")
                )
                return

            while b"\n" in received:
                newline = received.index(b"\n")
                line = bytes(received[:newline]).removesuffix(b"\r")
                del received[: newline + 1]
                if len(line) > _MAX_RESPONSE_BYTES:
                    self._fail_reader(
                        BridgeProtocolError("Bridge response line is too large")
                    )
                    return
                try:
                    text = line.decode("ascii")
                except UnicodeDecodeError:
                    self._fail_reader(
                        BridgeProtocolError("Bridge response is not ASCII")
                    )
                    return
                self._handle_line(text)

    def _handle_line(self, line: str) -> None:
        if line.startswith("EVT|SNAPSHOT|"):
            try:
                snapshot = _parse_snapshot(line, event=True)
            except BridgeProtocolError as exc:
                self._report_stream_error(exc)
                return
            with self._state_changed:
                if (
                    self._latest_snapshot is not None
                    and snapshot.sequence <= self._latest_snapshot.sequence
                ):
                    self._stream_error = BridgeProtocolError(
                        "CANoe snapshot sequence did not increase"
                    )
                    if self._pending_event is not None:
                        self._pending_error = self._stream_error
                        self._pending_event.set()
                else:
                    self._latest_snapshot = snapshot
                    self._stream_error = None
                self._state_changed.notify_all()
            return

        if line.startswith("EVT|ERROR|"):
            self._report_stream_error(
                BridgeProtocolError(f"CANoe CAPL reported an error: {line}")
            )
            return

        with self._state_changed:
            if self._pending_event is None:
                self._stream_error = BridgeProtocolError(
                    f"Unsolicited bridge response: {line!r}"
                )
                self._state_changed.notify_all()
                return
            self._pending_response = line
            self._pending_event.set()

    def _report_stream_error(self, error: BridgeError) -> None:
        with self._state_changed:
            self._stream_error = error
            if self._pending_event is not None:
                self._pending_error = error
                self._pending_event.set()
            self._state_changed.notify_all()

    def _fail_reader(self, error: BridgeError) -> None:
        with self._state_changed:
            self._reader_error = error
            self._stream_error = error
            if self._pending_event is not None:
                self._pending_error = error
                self._pending_event.set()
            self._state_changed.notify_all()

    def _wait_for_snapshot(
        self,
        after_sequence: int | None,
        timeout_s: float,
        stop_event: threading.Event | None = None,
    ) -> IoSnapshot | None:
        deadline = time.monotonic() + timeout_s
        with self._state_changed:
            while True:
                if stop_event is not None and stop_event.is_set():
                    return None
                if self._stream_error is not None:
                    raise self._stream_error
                snapshot = self._latest_snapshot
                if snapshot is not None and (
                    after_sequence is None or snapshot.sequence > after_sequence
                ):
                    if time.monotonic() - snapshot.sampled_at > 0.5:
                        raise BridgeTimeout("CANoe I/O snapshot stream is stale")
                    return snapshot

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BridgeTimeout(
                        "Timed out waiting for a CANoe I/O snapshot update"
                    )
                self._state_changed.wait(
                    min(remaining, 0.1) if stop_event is not None else remaining
                )


def _parse_snapshot(line: str, event: bool = False) -> IoSnapshot:
    expected_prefix = ["EVT", "SNAPSHOT"] if event else ["OK", "SNAPSHOT"]
    fields = line.split("|", 2)
    if len(fields) != 3 or fields[:2] != expected_prefix:
        raise BridgeProtocolError("Malformed I/O snapshot response")

    values: dict[str, int | float] = {}
    sequence: int | None = None
    for item in fields[2].split(";"):
        key, separator, raw_value = item.partition("=")
        if not separator:
            raise BridgeProtocolError("Malformed I/O snapshot field")
        if key == "seq":
            try:
                sequence = int(raw_value)
            except ValueError as exc:
                raise BridgeProtocolError(
                    f"Invalid snapshot sequence: {raw_value!r}"
                ) from exc
            if sequence < 0:
                raise BridgeProtocolError("Snapshot sequence cannot be negative")
            continue

        channel, property_separator, property_name = key.rpartition("::")
        if not property_separator or not channel:
            raise BridgeProtocolError(f"Invalid I/O name: {key!r}")
        if key in values:
            raise BridgeProtocolError(f"Duplicate I/O snapshot value: {key!r}")
        if property_name == "DigitalOutput":
            try:
                value = int(raw_value)
            except ValueError as exc:
                raise BridgeProtocolError(
                    f"Non-integer response for {key}: {raw_value!r}"
                ) from exc
            if value not in (0, 1):
                raise BridgeProtocolError(
                    f"Out-of-range DigitalOutput value for {key}: {value}"
                )
        elif property_name == "Avg":
            try:
                value = float(raw_value)
            except ValueError as exc:
                raise BridgeProtocolError(
                    f"Non-numeric response for {key}: {raw_value!r}"
                ) from exc
            if not math.isfinite(value):
                raise BridgeProtocolError(f"Non-finite response for {key}: {value}")
        else:
            raise BridgeProtocolError(
                f"Unsupported I/O snapshot property: {property_name!r}"
            )
        values[key] = value

    if sequence is None or not values:
        raise BridgeProtocolError("I/O snapshot is empty or missing its sequence")
    return IoSnapshot(
        sampled_at=time.monotonic(),
        sequence=sequence,
        values=values,
    )


def _valid_io_channel(channel: str) -> bool:
    return (
        isinstance(channel, str)
        and channel.isascii()
        and bool(channel)
        and all(character.isalnum() or character == "_" for character in channel)
    )


def _validate_system_variable_name(namespace: str, name: str) -> None:
    for label, value in (("namespace", namespace), ("name", name)):
        if not isinstance(value, str) or not value.isascii() or not value:
            raise ValueError(f"Invalid system variable {label}: {value!r}")
        if not all(character.isalnum() or character == "_" for character in value):
            raise ValueError(f"Invalid system variable {label}: {value!r}")
