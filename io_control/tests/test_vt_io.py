import math
import os
import time

import pytest

from test_support.tcp_client import BridgeClient


pytestmark = [
    pytest.mark.hardware,
    pytest.mark.vt,
    pytest.mark.canoe_tcp,
]


@pytest.fixture
def io_control_bridge():
    if os.environ.get("TEST_RUN_HW") != "1":
        pytest.skip("Set TEST_RUN_HW=1 only when the CANoe bench is ready.")

    bridge = BridgeClient.from_environment()
    try:
        bridge.ping()
        yield bridge
    finally:
        bridge.close()


def _wait_for_average(bridge, channel, minimum_v, timeout_s=0.5):
    deadline = time.monotonic() + timeout_s
    actual = bridge.read_io_value(channel, "Avg")
    while actual < minimum_v:
        remaining_s = deadline - time.monotonic()
        if remaining_s <= 0:
            raise TimeoutError(
                f"{channel}::Avg did not reach {minimum_v:g} V within "
                f"{timeout_s:g} s; last value was {actual:g} V"
            )
        time.sleep(min(0.01, remaining_s))
        actual = bridge.read_io_value(channel, "Avg")
    return actual


def test_io_control_vt_measurements_are_finite(io_control_bridge):
    switch_value = io_control_bridge.read_io_value(
        "DI_ControlSwitch", "DigitalOutput"
    )
    assert switch_value in (0, 1)
    snapshot = io_control_bridge.read_io_snapshot()
    assert snapshot.values["DI_ControlSwitch::DigitalOutput"] in (0, 1)
    for measurement in ("DO_ChannelA::Avg", "DO_ChannelB::Avg"):
        assert math.isfinite(snapshot.values[measurement])
    assert any(key.endswith("::Avg") for key in snapshot.values)
    assert any(key.endswith("::DigitalOutput") for key in snapshot.values)


def test_io_control_allowlisted_system_variables_are_readable(io_control_bridge):
    variables = (
        ("ECU_Status", "OperatingState"),
        ("IO_FeatureSupport", "RemoteControlEnabled"),
        ("IO_ChannelStatus", "ChannelState"),
        ("IO_CommandAck", "AckStatus"),
    )
    for namespace, name in variables:
        value = io_control_bridge.read_system_variable(namespace, name)
        print(f"SYSVAR {namespace}::{name} = {value}")


def test_io_control_switch_pulse_reaches_selected_output(io_control_bridge):
    if os.environ.get("IO_ACTUATE_HARDWARE") != "1":
        pytest.skip(
            "Set IO_ACTUATE_HARDWARE=1 only after confirming the actuator starts "
            "opposite to the selected target state."
        )

    action = os.environ.get("IO_EXPECTED_ACTION", "").lower()
    if action not in ("activate", "deactivate"):
        pytest.fail(
            "Set IO_EXPECTED_ACTION to 'activate' or 'deactivate' after verifying "
            "the actuator starting state.",
            pytrace=False,
        )
    if os.environ.get("IO_START_OPPOSITE") != "1":
        pytest.skip(
            "Set IO_START_OPPOSITE=1 only after confirming the "
            "actuator starts opposite to the selected target state."
        )

    switch_channel = "DI_ControlSwitch"
    voltage_channel = (
        "DO_ChannelA" if action == "activate" else "DO_ChannelB"
    )
    io_control_bridge.set_digital_output(switch_channel, 0)
    try:
        io_control_bridge.set_digital_output(switch_channel, 1)
        time.sleep(0.2)
    finally:
        io_control_bridge.set_digital_output(switch_channel, 0)
    actual_voltage = _wait_for_average(
        io_control_bridge, voltage_channel, minimum_v=9.0
    )

    assert actual_voltage >= 9.0
