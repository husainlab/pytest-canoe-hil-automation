import os

import pytest

from test_support.diagnostics import OPERATING_STATE_DID


pytestmark = [
    pytest.mark.hardware,
    pytest.mark.can,
    pytest.mark.diag,
]

_CAN_SIGNALS = (
    ("ECU_Status", "OperatingState"),
)
_ACTIVE_STATE_DID = OPERATING_STATE_DID
_ACTIVE_STATE_VALUE = b"\x02"


def test_read_operating_state_can_signal(live_diagnostics):
    for message_name, signal_name in _CAN_SIGNALS:
        value = live_diagnostics.read_signal(
            message_name, signal_name, timeout_s=2.0
        )
        assert value is not None, f"{message_name}.{signal_name} decoded as None"
        print(f"CAN {message_name}.{signal_name} = {value}")


def test_read_active_state_did(live_diagnostics):
    value = live_diagnostics.read_did(_ACTIVE_STATE_DID)

    assert value, f"Read DID 0x{_ACTIVE_STATE_DID:04X} returned no data"
    print(f"UDS ReadDataByIdentifier 0x{_ACTIVE_STATE_DID:04X} = {value.hex(' ').upper()}")


def test_write_active_state_did(live_diagnostics):
    if os.environ.get("TEST_ALLOW_DID_WRITES") != "1":
        pytest.skip(
            f"Set TEST_ALLOW_DID_WRITES=1 to authorize writing the "
            f"IgnitionOn state DID 0x{_ACTIVE_STATE_DID:04X}=02."
        )

    result = live_diagnostics.request_ignition_on_state()
    assert result.seed_result.seed_provided, (
        "SecurityAccess seed request failed: "
        f"{result.seed_result.negative_response_name or 'no seed returned'}"
    )
    assert result.did_write is not None
    assert result.did_write.did == _ACTIVE_STATE_DID
    assert result.did_write.value == _ACTIVE_STATE_VALUE
    assert result.did_write.did_echo == _ACTIVE_STATE_DID
    print(
        "UDS WriteDataByIdentifier acknowledged: "
        f"DID=0x{result.did_write.did:04X}, "
        f"value={result.did_write.value.hex(' ').upper()}, "
        f"echo=0x{result.did_write.did_echo:04X}"
    )
