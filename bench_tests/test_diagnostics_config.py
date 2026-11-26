import importlib
import os
from pathlib import Path
from types import SimpleNamespace

import cantools
import pytest

import test_support
from udsoncan.Response import Response
from udsoncan.exceptions import NegativeResponseException

from test_support.diagnostics import (
    OPERATING_STATE_DID,
    DiagnosticClient,
    DidWriteResult,
    VectorCanConfig,
    _RelevantCanFrames,
    _make_uds_client_config,
)


def test_bench_defaults_fill_missing_values_and_keep_overrides(monkeypatch):
    monkeypatch.delenv("TEST_VECTOR_APP", raising=False)
    importlib.reload(test_support)
    assert os.environ["TEST_VECTOR_APP"] == "CANoe"

    monkeypatch.setenv("TEST_VECTOR_APP", "BenchOverride")
    importlib.reload(test_support)
    assert os.environ["TEST_VECTOR_APP"] == "BenchOverride"


def test_vector_config_defaults_to_ecu_diagnostic_ids(monkeypatch):
    monkeypatch.setenv("TEST_CAN_CHANNEL", "1")
    monkeypatch.delenv("TEST_CAN_TX_ID", raising=False)
    monkeypatch.delenv("TEST_CAN_RX_ID", raising=False)
    monkeypatch.delenv("TEST_VECTOR_APP", raising=False)
    monkeypatch.delenv("TEST_UDS_TIMEOUT_S", raising=False)
    monkeypatch.delenv("TEST_DBC_PATH", raising=False)
    monkeypatch.delenv("TEST_ALLOW_CAN_COMMANDS", raising=False)
    monkeypatch.delenv("TEST_ALLOW_DID_WRITES", raising=False)

    config = VectorCanConfig.from_environment()

    assert config == VectorCanConfig(channel=1)


def test_vector_config_requires_explicit_channel(monkeypatch):
    monkeypatch.delenv("TEST_CAN_CHANNEL", raising=False)

    with pytest.raises(ValueError, match="TEST_CAN_CHANNEL"):
        VectorCanConfig.from_environment()


def test_uds_client_config_uses_local_p2_timeout():
    config = _make_uds_client_config(
        {
            "data_identifiers": {},
            "p2_timeout": 0.015,
            "p2_star_timeout": 5.0,
            "request_timeout": 2.0,
            "use_server_timing": True,
        },
        raw_did_codec=bytes,
    )

    assert config["p2_timeout"] == 1.0
    assert config["use_server_timing"] is False
    assert config["request_timeout"] == 2.0
    assert config["p2_star_timeout"] == 5.0
    assert config["data_identifiers"] == {"default": bytes}


@pytest.mark.parametrize("tx_id", [-1, 0x800])
def test_vector_config_rejects_non_11_bit_request_id(tx_id):
    with pytest.raises(ValueError, match="tx_id"):
        VectorCanConfig(channel=0, tx_id=tx_id)


def test_uds_reads_require_an_open_client():
    client = DiagnosticClient(VectorCanConfig(channel=0))

    with pytest.raises(RuntimeError, match="not open"):
        client.read_did(0xF303)


def test_did_write_permission_is_opt_in(monkeypatch):
    monkeypatch.setenv("TEST_CAN_CHANNEL", "1")
    monkeypatch.setenv("TEST_ALLOW_DID_WRITES", "1")

    assert VectorCanConfig.from_environment().allow_did_writes is True


def test_can_frame_listener_accepts_notifier_callbacks():
    frames = _RelevantCanFrames()
    frames.subscribe(0x250, "ExampleMessage")
    message = type(
        "CanMessage",
        (),
        {"arbitration_id": 0x250, "data": b"\x00"},
    )()

    frames(message)

    assert frames.next_frame("ExampleMessage", timeout_s=0.01) is message


@pytest.mark.parametrize(
    ("message_name", "signal_name", "raw_value", "expected_value"),
    [
        (
            "ECU_Status",
            "OperatingState",
            2,
            "IgnitionOn",
        ),
    ],
)
def test_monitored_can_signal_decodes_from_dbc(
    message_name, signal_name, raw_value, expected_value
):
    database_path = (
        Path(__file__).parents[1]
        / "database"
        / "example_communication_matrix.dbc"
    )
    database = cantools.database.load_file(database_path, strict=False)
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
    values[signal_name] = raw_value
    frame = SimpleNamespace(
        arbitration_id=message.frame_id,
        data=message.encode(values),
    )

    frames = _RelevantCanFrames()
    frames.subscribe(message.frame_id, message.name)
    frames(frame)
    client = DiagnosticClient(VectorCanConfig(channel=0))
    client._database = database
    client._frames = frames

    assert (
        client.read_signal(message_name, signal_name, timeout_s=0.01)
        == expected_value
    )


def test_security_seed_request_sends_only_request_and_omits_raw_seed():
    class FakeUdsClient:
        payload = None

        def send_request(self, request):
            self.payload = request.get_payload()
            return Response.from_payload(b"\x67\x01\x12\x34")

    uds_client = FakeUdsClient()
    client = DiagnosticClient(VectorCanConfig(channel=0))
    client._client = uds_client

    result = client.request_security_seed()

    assert uds_client.payload == b"\x27\x01"
    assert result.level == 0x01
    assert result.seed_provided is True
    assert result.seed_length == 2
    assert not hasattr(result, "seed")


def test_security_seed_request_reports_ecu_rejection():
    class FakeUdsClient:
        def send_request(self, request):
            response = Response.from_payload(b"\x7f\x27\x22")
            raise NegativeResponseException(response)

    client = DiagnosticClient(VectorCanConfig(channel=0))
    client._client = FakeUdsClient()

    result = client.request_security_seed()

    assert result.level == 0x01
    assert result.seed_provided is False
    assert result.negative_response_code == 0x22
    assert result.negative_response_name == "ConditionsNotCorrect"


def test_did_write_requires_explicit_permission():
    client = DiagnosticClient(VectorCanConfig(channel=0))

    with pytest.raises(RuntimeError, match="TEST_ALLOW_DID_WRITES"):
        client.write_did(OPERATING_STATE_DID, b"\x02")


@pytest.mark.parametrize(
    ("did", "value"),
    [
        (-1, b"\x02"),
        (0x10000, b"\x02"),
        (OPERATING_STATE_DID, b""),
        (OPERATING_STATE_DID, "02"),
    ],
)
def test_did_write_rejects_invalid_did_or_value(did, value):
    client = DiagnosticClient(
        VectorCanConfig(channel=0, allow_did_writes=True)
    )
    client._client = object()

    with pytest.raises(ValueError):
        client.write_did(did, value)


def test_did_write_sends_raw_value_and_checks_did_echo():
    class FakeUdsClient:
        def write_data_by_identifier(self, did, value):
            self.call = (did, value)
            return SimpleNamespace(
                service_data=SimpleNamespace(did_echo=did)
            )

    uds_client = FakeUdsClient()
    client = DiagnosticClient(
        VectorCanConfig(channel=0, allow_did_writes=True)
    )
    client._client = uds_client

    result = client.write_did(OPERATING_STATE_DID, b"\x02")

    assert uds_client.call == (OPERATING_STATE_DID, b"\x02")
    assert result.did == OPERATING_STATE_DID
    assert result.value == b"\x02"
    assert result.payload_length == 1
    assert result.did_echo == OPERATING_STATE_DID


def test_did_write_rejects_missing_or_wrong_did_response():
    class FakeUdsClient:
        response: Response | SimpleNamespace | None = None

        def write_data_by_identifier(
            self, did, value
        ) -> Response | SimpleNamespace | None:
            return self.response

    uds_client = FakeUdsClient()
    client = DiagnosticClient(
        VectorCanConfig(channel=0, allow_did_writes=True)
    )
    client._client = uds_client

    with pytest.raises(RuntimeError, match="no positive response"):
        client.write_did(OPERATING_STATE_DID, b"\x02")

    uds_client.response = SimpleNamespace(
        service_data=SimpleNamespace(did_echo=OPERATING_STATE_DID + 1)
    )
    with pytest.raises(RuntimeError, match=f"acknowledged DID 0x{OPERATING_STATE_DID + 1:04X}"):
        client.write_did(OPERATING_STATE_DID, b"\x02")


def test_write_did_fields_preserves_unconfigured_bits():
    client = DiagnosticClient(
        VectorCanConfig(channel=0, allow_did_writes=True)
    )
    state = {"value": b"\x55\xAA"}

    def read_did(did: int) -> bytes:
        return state["value"]

    def write_did(did: int, value: bytes) -> DidWriteResult:
        state["value"] = value
        return DidWriteResult(
            did=did,
            value=value,
            payload_length=len(value),
            did_echo=did,
        )

    client.read_did = read_did
    client.write_did = write_did

    result = client.write_did_fields(
        0xF308,
        2,
        {0: (0xFC, 0xC0)},
    )

    assert result.value == b"\xC1\xAA"
    assert state["value"] == b"\xC1\xAA"


def test_write_did_fields_rejects_unexpected_payload_length():
    client = DiagnosticClient(
        VectorCanConfig(channel=0, allow_did_writes=True)
    )
    writes = []

    def read_did(did: int) -> bytes:
        return b"\x00"

    def write_did(did: int, value: bytes) -> DidWriteResult:
        writes.append((did, value))
        return DidWriteResult(
            did=did,
            value=value,
            payload_length=len(value),
            did_echo=did,
        )

    client.read_did = read_did
    client.write_did = write_did

    with pytest.raises(RuntimeError, match="must contain 2 bytes"):
        client.write_did_fields(0xF308, 2, {0: (0xFC, 0xFC)})

    assert writes == []


def test_ignition_on_state_requests_seed_then_writes_fixed_did(monkeypatch):
    class FakeUdsClient:
        calls = []

        def change_session(self, session):
            self.calls.append(("session", session))

        def send_request(self, request):
            self.calls.append(("seed", request.get_payload()))
            return Response.from_payload(b"\x67\x01\x12\x34")

        def write_data_by_identifier(self, did, value):
            self.calls.append(("write", did, value))
            return SimpleNamespace(
                service_data=SimpleNamespace(did_echo=did)
            )

    monkeypatch.setattr("test_support.diagnostics.time.sleep", lambda _: None)
    uds_client = FakeUdsClient()
    client = DiagnosticClient(
        VectorCanConfig(channel=0, allow_did_writes=True)
    )
    client._client = uds_client

    result = client.request_ignition_on_state()

    assert result.seed_result.seed_provided is True
    assert result.did_write.did == OPERATING_STATE_DID
    assert uds_client.calls == [
        ("session", 0x03),
        ("seed", b"\x27\x01"),
        ("write", OPERATING_STATE_DID, b"\x02"),
    ]


def test_ignition_on_state_does_not_write_when_seed_is_rejected(monkeypatch):
    class FakeUdsClient:
        calls = []

        def change_session(self, session):
            self.calls.append(("session", session))

        def send_request(self, request):
            self.calls.append(("seed", request.get_payload()))
            raise NegativeResponseException(
                Response.from_payload(b"\x7f\x27\x22")
            )

        def write_data_by_identifier(self, did, value):
            self.calls.append(("write", did, value))

    monkeypatch.setattr("test_support.diagnostics.time.sleep", lambda _: None)
    uds_client = FakeUdsClient()
    client = DiagnosticClient(VectorCanConfig(channel=0))
    client._client = uds_client

    result = client.request_ignition_on_state()

    assert result.seed_result.seed_provided is False
    assert result.did_write is None
    assert uds_client.calls == [
        ("session", 0x03),
        ("seed", b"\x27\x01"),
    ]
