import os

import pytest


pytestmark = [
    pytest.mark.hardware,
    pytest.mark.vt,
    pytest.mark.canoe_tcp,
]


def test_bridge_reports_discovered_io(live_bridge):
    capabilities = live_bridge.get_capabilities()

    assert capabilities["protocol"] == "2"
    assert capabilities["candidate_channels"] == "16"
    assert capabilities["sample_period_ms"] == "100"
    assert capabilities["stream"] == "push"
    assert capabilities["snapshot"] == "ro"
    assert int(capabilities["digital_outputs"]) > 0
    assert int(capabilities["averages"]) > 0


def test_allowlisted_system_variable_writes_read_back(live_bridge):
    if os.environ.get("TEST_ALLOW_SYSVAR_WRITES") != "1":
        pytest.skip(
            "Set TEST_ALLOW_SYSVAR_WRITES=1 to authorize the operating-state "
            "setup values: SignalGen::DriveFreq=0 and ControlBus::OperatingState=1."
        )

    writes = (
        ("SignalGen", "DriveFreq", 0),
        ("ControlBus", "OperatingState", 1),
    )
    for namespace, name, requested in writes:
        acknowledged = live_bridge.set_system_variable(
            namespace, name, requested
        )
        readback = live_bridge.read_system_variable(namespace, name)
        assert acknowledged == requested
        assert readback == requested
        print(f"SYSVAR {namespace}::{name}: write/readback = {readback}")
