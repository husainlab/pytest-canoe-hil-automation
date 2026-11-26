"""IOControl domain helpers shared across ECU test suites."""

from __future__ import annotations

import math
import time
from typing import Mapping

from test_support.diagnostics import DiagnosticClient, DidWriteResult


ACK_MESSAGE = "IO_CommandAck"
ACK_SIGNAL = "AckStatus"
ACK_VALUES = {
    "activate": "Activating",
    "deactivate": "Deactivating",
    "already_active": "AlreadyActive",
    "already_inactive": "AlreadyInactive",
    "fault": "ChannelFault",
}
OUTPUT_IO = {
    "activate": ("DO_ChannelA", "Activated"),
    "deactivate": ("DO_ChannelB", "Deactivated"),
}

_REMOTE_COMMANDS_DID = 0xF307
_REMOTE_COMMANDS_ENABLED_VALUE = b"\x08"
_REMOTE_COMMANDS_DISABLED_VALUE = b"\x00"
_SWITCH_INPUT_DID = 0xF304
_SWITCH_INPUT_FIELDS = {
    "SwitchInputMode": (0, 0x01, 0x01)
}
_AUTO_MODE_DID = 0xF305
_AUTO_MODE_VALUE = b"\x02"


def wait_voltage(bridge, channel, expected, predicate, timeout_s):
    deadline = time.monotonic() + timeout_s
    actual = bridge.read_io_value(channel, "Avg")
    while not predicate(actual):
        remaining_s = deadline - time.monotonic()
        if remaining_s <= 0:
            raise AssertionError(
                f"{channel}::Avg was {actual:g} V; expected {expected} "
                f"within {timeout_s:g} s"
            )
        time.sleep(min(0.01, remaining_s))
        actual = bridge.read_io_value(channel, "Avg")
    return actual


def verify_actuation(bridge, diagnostics, action, on_time_s):
    if not math.isfinite(on_time_s) or on_time_s <= 0:
        raise ValueError("on_time_s must be positive and finite")
    channel, state = OUTPUT_IO[action]
    voltage_on = wait_voltage(
        bridge, channel, "at least 9 V", lambda value: value >= 9.0, 0.5
    )
    minimum_on_s = max(0.0, on_time_s - 2.0)
    time.sleep(minimum_on_s)
    voltage_during = bridge.read_io_value(channel, "Avg")
    assert voltage_during >= 9.0, (
        f"{channel} voltage fell to {voltage_during:g} V before "
        f"{minimum_on_s:g} s"
    )
    voltage_off = wait_voltage(
        bridge,
        channel,
        "at most 2 V",
        lambda value: value <= 2.0,
        on_time_s + 1.0 - minimum_on_s,
    )
    state_signals = diagnostics.wait_for_signal(
        "IO_ChannelStatus", "ChannelState", state, timeout_s=0.5
    )
    acknowledgement = diagnostics.wait_for_signal(
        ACK_MESSAGE, ACK_SIGNAL, ACK_VALUES[action], timeout_s=0.5
    )
    return {
        "output voltage at start (V)": voltage_on,
        f"output voltage after {minimum_on_s:g} s (V)": voltage_during,
        "output voltage after completion (V)": voltage_off,
        "IO_ChannelStatus.ChannelState": state_signals["ChannelState"],
        f"{ACK_MESSAGE}.{ACK_SIGNAL}": acknowledgement[ACK_SIGNAL],
    }


def write_verified_did_value(
    diagnostics: DiagnosticClient, did: int, value: bytes
) -> dict[str, str]:
    result = diagnostics.write_did(did, value)
    observed = diagnostics.read_did(did)
    if observed != value:
        raise AssertionError(
            f"DID 0x{did:04X} readback was "
            f"{observed.hex(' ').upper()}; expected {value.hex(' ').upper()}"
        )
    return {
        "DID": f"0x{did:04X}",
        "raw write": result.value.hex(" ").upper(),
        "raw readback": observed.hex(" ").upper(),
    }


def write_verified_did_fields(
    diagnostics: DiagnosticClient,
    did: int,
    expected_length: int,
    fields: Mapping[str, tuple[int, int, int]],
) -> dict[str, object]:
    byte_updates: dict[int, tuple[int, int]] = {}
    for _, (byte_index, mask, value) in fields.items():
        existing_mask, existing_value = byte_updates.get(byte_index, (0, 0))
        overlap = existing_mask & mask
        if (existing_value ^ value) & overlap:
            raise ValueError(
                f"Conflicting field values for DID 0x{did:04X} "
                f"byte {byte_index}"
            )
        byte_updates[byte_index] = (
            existing_mask | mask,
            existing_value | value,
        )
    result = diagnostics.write_did_fields(did, expected_length, byte_updates)
    return {
        "DID": f"0x{did:04X}",
        "raw write": result.value.hex(" ").upper(),
        "fields": {
            name: f"0x{value:02X}"
            for name, (_, _, value) in fields.items()
        },
    }


def read_verified_did_fields(
    diagnostics: DiagnosticClient,
    did: int,
    expected_length: int,
    fields: Mapping[str, tuple[int, int, int]],
) -> dict[str, object]:
    observed = diagnostics.read_did(did)
    if len(observed) != expected_length:
        raise AssertionError(
            f"DID 0x{did:04X} returned {len(observed)} bytes; "
            f"expected {expected_length}"
        )
    field_values = {}
    for name, (byte_index, mask, expected) in fields.items():
        value = observed[byte_index] & mask
        if value != expected:
            raise AssertionError(
                f"DID 0x{did:04X} {name} was 0x{value:02X}; "
                f"expected 0x{expected:02X} "
                f"(raw data {observed.hex(' ').upper()})"
            )
        field_values[name] = f"0x{value:02X}"
    return {
        "DID": f"0x{did:04X}",
        "raw readback": observed.hex(" ").upper(),
        "fields": field_values,
    }


def write_switch_input_non_latchable(
    diagnostics: DiagnosticClient,
) -> dict[str, object]:
    return write_verified_did_fields(
        diagnostics,
        _SWITCH_INPUT_DID,
        1,
        _SWITCH_INPUT_FIELDS,
    )


def write_auto_mode_enabled(
    diagnostics: DiagnosticClient,
) -> dict[str, str]:
    return write_verified_did_value(
        diagnostics,
        _AUTO_MODE_DID,
        _AUTO_MODE_VALUE,
    )


def read_switch_input_mode(
    diagnostics: DiagnosticClient,
) -> dict[str, object]:
    return read_verified_did_fields(
        diagnostics,
        _SWITCH_INPUT_DID,
        1,
        _SWITCH_INPUT_FIELDS,
    )


def write_remote_commands_configuration(
    diagnostics: DiagnosticClient,
    enabled: bool,
    auxiliary_enabled: bool | None = None,
) -> DidWriteResult:
    if type(enabled) is not bool:
        raise TypeError("enabled must be bool")
    if auxiliary_enabled is not None and type(auxiliary_enabled) is not bool:
        raise TypeError("auxiliary_enabled must be bool or None")
    if auxiliary_enabled:
        raise ValueError(
            "Auxiliary control mode payload is not supported in this configuration"
        )

    value = (
        _REMOTE_COMMANDS_ENABLED_VALUE
        if enabled
        else _REMOTE_COMMANDS_DISABLED_VALUE
    )
    result = diagnostics.write_did(_REMOTE_COMMANDS_DID, value)
    observed = diagnostics.read_did(_REMOTE_COMMANDS_DID)
    if observed != value:
        raise RuntimeError(
            f"DID 0x{_REMOTE_COMMANDS_DID:04X} readback did not match "
            f"requested payload: {observed.hex(' ').upper()} != "
            f"{value.hex(' ').upper()}"
        )
    return result


def set_remote_commands_enabled(
    diagnostics: DiagnosticClient,
    enabled: bool,
    auxiliary_enabled: bool | None = None,
) -> DidWriteResult:
    diagnostics.begin_diagnostic_write_session()
    result = write_remote_commands_configuration(
        diagnostics, enabled, auxiliary_enabled
    )
    readback = diagnostics.read_did(_REMOTE_COMMANDS_DID)
    expected = (
        _REMOTE_COMMANDS_ENABLED_VALUE
        if enabled
        else _REMOTE_COMMANDS_DISABLED_VALUE
    )
    if readback != expected:
        raise RuntimeError(
            f"DID 0x{_REMOTE_COMMANDS_DID:04X} readback did not match "
            f"requested payload: {readback.hex(' ').upper()} != "
            f"{expected.hex(' ').upper()}"
        )
    return result


def send_io_command(diagnostics: DiagnosticClient, action: str) -> None:
    choices = {"activate": "EnableChannel", "deactivate": "DisableChannel"}
    try:
        choice = choices[action]
    except KeyError as exc:
        raise ValueError("action must be 'activate' or 'deactivate'") from exc
    diagnostics.clear_pending_frames(ACK_MESSAGE)
    diagnostics.send_can_signal_values(
        "Control_Command", {"CommandType": choice}
    )


def send_auto_mode_off(diagnostics: DiagnosticClient) -> None:
    diagnostics.clear_pending_frames("IO_ConfigStatus")
    diagnostics.send_can_signal_values(
        "Control_FeatureConfig",
        {"AutoModeRequest": "Off"},
    )
