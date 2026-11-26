"""Pytest health checks for the CANoe CAPL TCP bridge."""

import math

import pytest

from test_support.tcp_client import BridgeProtocolError


pytestmark = [
    pytest.mark.hardware,
    pytest.mark.vt,
    pytest.mark.canoe_tcp,
]

EXPECTED_CAPABILITIES = {
    "protocol": "2",
    "candidate_channels": "16",
    "sample_period_ms": "100",
    "stream": "push",
    "snapshot": "ro",
    "system_variables": "7",
}
SYSTEM_VARIABLE_READS = (
    ("ECU_Status", "OperatingState"),
    ("ControlBus", "OperatingState"),
    ("SignalGen", "DriveFreq"),
)


def test_bridge_capabilities(live_tcp_bridge):
    capabilities = live_tcp_bridge.get_capabilities()

    for key, expected in EXPECTED_CAPABILITIES.items():
        assert capabilities.get(key) == expected
    for count_name in ("digital_outputs", "averages"):
        assert int(capabilities.get(count_name, "0")) > 0


def test_bridge_snapshot_and_direct_io_reads(live_tcp_bridge):
    snapshot = live_tcp_bridge.read_io_snapshot()
    assert snapshot.values, "The bridge returned an empty I/O snapshot"

    for key in snapshot.values:
        channel, separator, property_name = key.rpartition("::")
        assert separator, f"Malformed snapshot property: {key!r}"
        value = live_tcp_bridge.read_io_value(channel, property_name)

        if property_name == "Avg":
            assert isinstance(value, float) and math.isfinite(value), (
                f"Invalid Avg response for {channel}: {value!r}"
            )
        elif property_name == "DigitalOutput":
            assert value in (0, 1), (
                f"Invalid DigitalOutput response for {channel}: {value!r}"
            )
        else:
            raise BridgeProtocolError(
                f"Unexpected snapshot property: {property_name!r}"
            )
        print(f"GET|IO|{channel}|{property_name} -> {value}")


def test_allowlisted_system_variables_are_readable(live_tcp_bridge):
    for namespace, name in SYSTEM_VARIABLE_READS:
        value = live_tcp_bridge.read_system_variable(namespace, name)
        print(f"GET|SYSVAR|{namespace}|{name} -> {value}")
