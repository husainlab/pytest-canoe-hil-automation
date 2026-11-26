import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

import pytest

from test_support.diagnostics import DiagnosticClient, VectorCanConfig
from test_support.power_supply import PowerSupplyClient, PowerSupplyConfig
from test_support.tcp_client import BridgeClient
from test_support.io_control import (
    ACK_MESSAGE as _ACK_MESSAGE,
    ACK_SIGNAL as _ACK_SIGNAL,
    ACK_VALUES as _ACK_VALUES,
    OUTPUT_IO as _OUTPUT_IO,
    read_verified_did_fields as _read_did_fields,
    send_auto_mode_off,
    send_io_command,
    set_remote_commands_enabled,
    write_verified_did_fields as _write_did_fields,
    write_verified_did_value as _write_did_value,
    write_auto_mode_enabled as _write_auto_mode_enabled,
    write_switch_input_non_latchable,
    write_remote_commands_configuration,
    verify_actuation as _verify_actuation,
    wait_voltage as _wait_voltage,
)


pytestmark = [
    pytest.mark.hardware,
    pytest.mark.vt,
    pytest.mark.can,
    pytest.mark.diag,
    pytest.mark.power,
    pytest.mark.canoe_tcp,
]

_UDS_MANAGED_PROFILES = {"Extended"}
_PIN_DRIVEN_PROFILES = {"Minimal", "Standard"}
_OPERATING_STATES = {
    "Off": (0, "Off"),
    "Standby": (1, "Standby"),
    "IgnitionOn": (2, "IgnitionOn"),
    "Running": (3, "Running"),
    "Cranking": (4, "Cranking"),
    "ServiceMode": (5, "ServiceMode"),
    "FaultSafe": (6, "FaultSafe"),
}


@dataclass(frozen=True)
class IOControlCase:
    testcase_id: str
    title: str
    operating_state: str
    scenario: str


def _case(testcase_id, title, operating_state, scenario):
    item = IOControlCase(testcase_id, title, operating_state, scenario)
    return pytest.param(
        item,
        id=testcase_id,
        marks=pytest.mark.report_case(
            module="IOControl",
            testcase_id=testcase_id,
            title=title,
        ),
    )


_CASES = (
    _case(
        "IOC-01",
        "RemoteControlEnabled signal reflects RemoteCommandConfig DID",
        "IgnitionOn",
        "feature",
    ),
    _case(
        "IOC-02",
        "IOControl remote commands ignored when RemoteCommandConfig is disabled",
        "IgnitionOn",
        "disabled",
    ),
    _case(
        "IOC-03",
        "IOControl activate and deactivate commands accepted in IgnitionOn state",
        "IgnitionOn",
        "positive",
    ),
    _case(
        "IOC-04",
        "IOControl activate and deactivate commands accepted in Running state",
        "Running",
        "positive",
    ),
    _case(
        "IOC-05",
        "IOControl remote commands ignored in Standby state",
        "Standby",
        "negative",
    ),
    _case(
        "IOC-06",
        "IOControl remote commands ignored in Cranking state",
        "Cranking",
        "negative",
    ),
    _case(
        "IOC-07",
        "IOControl remote commands ignored in ServiceMode state",
        "ServiceMode",
        "negative",
    ),
    _case(
        "IOC-08",
        "IOControl does not re-actuate when channel is already in target state",
        "IgnitionOn",
        "already",
    ),
    _case(
        "IOC-09",
        "Channel fault acknowledgement reported in Running state",
        "Running",
        "fault",
    ),
    _case(
        "IOC-10",
        "Command sent in Standby state followed by transition to IgnitionOn",
        "IgnitionOn",
        "mode_transition",
    ),
)


@pytest.fixture(scope="module")
def io_bench(request):
    if os.environ.get("TEST_RUN_HW") != "1":
        pytest.skip("Set TEST_RUN_HW=1 only when the CANoe bench is ready.")
    if os.environ.get("TEST_ALLOW_CAN_COMMANDS") != "1":
        pytest.fail(
            "Set TEST_ALLOW_CAN_COMMANDS=1 to authorize test CAN commands.",
            pytrace=False,
        )
    if os.environ.get("TEST_ALLOW_DID_WRITES") != "1":
        pytest.fail(
            "Set TEST_ALLOW_DID_WRITES=1 to authorize persistent test DID writes.",
            pytrace=False,
        )
    if os.environ.get("TEST_ALLOW_POWER_CONTROL") != "1":
        pytest.fail(
            "Set TEST_ALLOW_POWER_CONTROL=1 to authorize PyVISA power supply control.",
            pytrace=False,
        )

    can_config = VectorCanConfig.from_environment()
    if can_config.dbc_path is None or not Path(can_config.dbc_path).is_file():
        pytest.fail(
            "Set TEST_DBC_PATH to a valid CAN communication matrix DBC file.",
            pytrace=False,
        )
    psu_config = PowerSupplyConfig.from_environment()

    bridge = BridgeClient.from_environment()
    try:
        bridge.ping()
        with PowerSupplyClient(psu_config) as psu:
            with DiagnosticClient(can_config) as diagnostics:
                config = request.config
                config._active_can_diagnostics = diagnostics
                try:
                    config._begin_case_trace(
                        config._current_can_trace_item, diagnostics
                    )
                    config._begin_fixture_trace(
                        config, diagnostics, "IOControl"
                    )
                    yield bridge, diagnostics, psu
                finally:
                    config._active_can_diagnostics = None
                    if config._fixture_can_trace is not None:
                        config._fixture_can_trace.finish(keep=True)
                        config._failed_fixture_trace_path = (
                            config._fixture_can_trace.path
                        )
                        config._fixture_can_trace = None
    finally:
        bridge.close()


@pytest.fixture(scope="module")
def _io_fixture_state():
    return {"status": "pending", "error": ""}


@pytest.fixture
def io_fixture_setup(
    io_bench, ecu_profile, step_reporter, _io_fixture_state, request
):
    state = _io_fixture_state
    status = state["status"]
    if status == "ready":
        return
    if status == "failed":
        _skip_after_fixture_failure(request, state["error"])
    if status != "pending":
        raise RuntimeError(
            f"Unexpected IOControl fixture preparation state: {status!r}"
        )

    state["status"] = "running"
    bridge, diagnostics, psu = io_bench
    session_reporter = request.config._step_reporter
    fixture_id = f"{request.module.__name__}::fixture_preparation"
    fixture_reporter = session_reporter.bind_case(
        fixture_id,
        "IOControl",
        "Fixture preparation",
        "IOControl setup",
        is_fixture=True,
    )
    fixture_reporter.set_continue_after_failure(False)
    try:
        _prepare_fixture(
            bridge, diagnostics, psu, ecu_profile, fixture_reporter
        )
    except Exception as exc:
        state["status"] = "failed"
        state["error"] = f"{type(exc).__name__}: {exc}"
        session_reporter.record_test_outcome(
            fixture_id, "failed", state["error"]
        )
        trace = getattr(request.config, "_fixture_can_trace", None)
        if trace is not None:
            trace.finish(keep=True)
            session_reporter.set_case_trace(fixture_id, trace.path)
            request.config._fixture_can_trace = None
        _skip_after_fixture_failure(request, state["error"])
    else:
        state["status"] = "ready"
        session_reporter.record_test_outcome(fixture_id, "passed")
        trace = getattr(request.config, "_fixture_can_trace", None)
        if trace is not None:
            trace.finish(keep=False)
            request.config._fixture_can_trace = None


def _skip_after_fixture_failure(request, error) -> NoReturn:
    request.node._fixture_preparation_failed = True
    request.config._step_reporter.discard_case(request.node.nodeid)
    pytest.skip(f"Fixture preparation failed; test not executed: {error}")


def _record_bench_failure(request, state, exc) -> NoReturn:
    state["status"] = "failed"
    state["error"] = f"{type(exc).__name__}: {exc}"
    session_reporter = request.config._step_reporter
    fixture_id = f"{request.module.__name__}::fixture_preparation"
    session_reporter.bind_case(
        fixture_id,
        "IOControl",
        "Fixture preparation",
        "IOControl setup",
        is_fixture=True,
    )
    session_reporter.record_test_outcome(fixture_id, "failed", state["error"])
    trace_path = getattr(request.config, "_failed_fixture_trace_path", None)
    if trace_path is not None:
        session_reporter.set_case_trace(fixture_id, trace_path)
        request.config._failed_fixture_trace_path = None
    _skip_after_fixture_failure(request, state["error"])


def _wait_operating_state(diagnostics, target_state, timeout_s=3.0):
    state_value, choice = _OPERATING_STATES[target_state]
    diagnostics.clear_pending_frames("ECU_Status")
    decoded = diagnostics.wait_for_signal(
        "ECU_Status",
        "OperatingState",
        choice,
        timeout_s=timeout_s,
    )
    return {
        "expected raw OperatingState": state_value,
        "observed OperatingState": decoded["OperatingState"],
    }


def _pulse_output(bridge, channel, duration_s=0.2):
    bridge.set_digital_output(channel, 1)
    try:
        time.sleep(duration_s)
    finally:
        bridge.set_digital_output(channel, 0)
    return f"{channel} pulsed for {duration_s:g} s"


def _power_cycle(psu):
    return psu.power_cycle(off_duration_s=1.0, settle_s=1.2, nominal_v=12.0)


def _set_service_mode_configuration(bridge, diagnostics, psu, service_mode):
    desired = b"\x03" if service_mode else b"\x00"
    bridge.set_digital_output(
        "DI_ServicePin", 0 if service_mode else 1
    )
    if diagnostics.read_did(0xF201) != desired:
        bridge.set_system_variable("SignalGen", "DriveFreq", 0)
        bridge.set_system_variable("ControlBus", "OperatingState", 1)
        time.sleep(0.2)
        diagnostics.enter_extended_session()
        time.sleep(0.2)
        seed = diagnostics.request_security_seed()
        if not seed.seed_provided:
            raise RuntimeError(
                "SecurityAccess seed request failed while selecting "
                f"{'Service' if service_mode else 'Normal'} mode"
            )
        time.sleep(0.2)
        diagnostics.write_did(0xF201, desired)
        time.sleep(0.2)
        diagnostics.write_did(0xF202, b"\x01")
        # Allow NVRAM commit to settle before removing ECU power.
        time.sleep(1.1)
        _power_cycle(psu)
    observed = diagnostics.read_did(0xF201)
    if observed != desired:
        raise AssertionError(
            "Service mode configuration readback was "
            f"{observed.hex(' ').upper()}; expected {desired.hex(' ').upper()}"
        )
    return {
        "DID 0xF201": desired.hex(" ").upper(),
        "configuration readback": observed.hex(" ").upper(),
    }


def _set_pin_sequence(bridge, sequence):
    for channel, value, delay_s in sequence:
        bridge.set_digital_output(channel, value)
        if delay_s:
            time.sleep(delay_s)


def _set_pin_driven_state(bridge, diagnostics, psu, target_state):
    diagnostics.clear_pending_frames("ECU_Status")
    current_choice = diagnostics.read_signal(
        "ECU_Status", "OperatingState", timeout_s=1.0
    )
    current_state = next(
        (
            name
            for name, (_, choice) in _OPERATING_STATES.items()
            if choice == current_choice
        ),
        None,
    )
    if current_state is None:
        raise AssertionError(
            f"Unsupported OperatingState value: {current_choice!r}"
        )
    if current_state == target_state:
        return _wait_operating_state(diagnostics, target_state)

    is_service_mode = target_state == "ServiceMode"
    _set_service_mode_configuration(bridge, diagnostics, psu, is_service_mode)
    diagnostics.clear_pending_frames("ECU_Status")
    current_choice = diagnostics.read_signal(
        "ECU_Status", "OperatingState", timeout_s=1.0
    )
    current_state = next(
        (
            name
            for name, (_, choice) in _OPERATING_STATES.items()
            if choice == current_choice
        ),
        None,
    )
    if current_state is None:
        raise AssertionError(
            f"Unsupported OperatingState value: {current_choice!r}"
        )

    bridge.set_system_variable("SignalGen", "DriveFreq", 0)
    bridge.set_system_variable("ControlBus", "OperatingState", 1)

    start_pin = "DI_Start"
    ignition_pin = "DI_Ignition"
    wake_pin = "DI_WakeInput"

    if target_state == "Standby":
        _set_pin_sequence(
            bridge,
            [(start_pin, 0, 0.1), (ignition_pin, 0, 0.1), (wake_pin, 1, 0.2)],
        )
    elif target_state == "IgnitionOn":
        _set_pin_sequence(
            bridge,
            [(start_pin, 0, 0.1), (wake_pin, 1, 0.1), (ignition_pin, 1, 0.3)],
        )
    elif target_state == "Running":
        _set_pin_sequence(
            bridge,
            [(start_pin, 0, 0.1), (wake_pin, 1, 0.1), (ignition_pin, 1, 0.1)],
        )
        bridge.set_system_variable("SignalGen", "DriveFreq", 1000)
        bridge.set_system_variable("ControlBus", "OperatingState", 3)
        time.sleep(0.5)
    elif target_state == "Cranking":
        bridge.set_digital_output("DI_InterlockA", 1)
        bridge.set_digital_output("DI_InterlockB", 1)
        bridge.set_system_variable("ControlBus", "OperatingState", 2)
        time.sleep(0.2)
        _set_pin_sequence(
            bridge,
            [(wake_pin, 1, 0.1), (ignition_pin, 1, 0.1), (start_pin, 1, 0.5)],
        )
    elif target_state == "ServiceMode":
        _set_pin_sequence(
            bridge,
            [(start_pin, 0, 0.1), (ignition_pin, 1, 0.1), (wake_pin, 1, 0.4)],
        )
    return _wait_operating_state(diagnostics, target_state)


def _set_operating_state(bridge, diagnostics, psu, profile, target_state):
    standby_transition = None
    if target_state in ("IgnitionOn", "Running"):
        diagnostics.clear_pending_frames("ECU_Status")
        current_state = diagnostics.read_signal(
            "ECU_Status", "OperatingState", timeout_s=1.0
        )
        if current_state != _OPERATING_STATES["Standby"][1]:
            standby_transition = _set_operating_state(
                bridge, diagnostics, psu, profile, "Standby"
            )

    if profile in _PIN_DRIVEN_PROFILES:
        result = _set_pin_driven_state(bridge, diagnostics, psu, target_state)
    else:
        state_value, _ = _OPERATING_STATES[target_state]
        _set_service_mode_configuration(
            bridge, diagnostics, psu, target_state == "ServiceMode"
        )
        bridge.set_system_variable("SignalGen", "DriveFreq", 0)
        bridge.set_system_variable(
            "ControlBus",
            "OperatingState",
            2 if target_state == "Cranking" else 1,
        )
        result = diagnostics.write_operating_state(state_value)
        if target_state == "Running":
            bridge.set_system_variable("SignalGen", "DriveFreq", 1000)
            bridge.set_system_variable("ControlBus", "OperatingState", 3)
            time.sleep(0.5)
        result = {
            "DID": f"0x{result.did:04X}",
            "DID data": result.value.hex(" ").upper(),
            "OperatingState": _wait_operating_state(diagnostics, target_state),
        }

    if standby_transition is not None:
        return {
            "transitioned through Standby": standby_transition,
            "requested state": result,
        }
    return result


def _run_did_write_step(
    step_reporter, did, step_name, expected, action
):
    step_reporter.run_step(step_name, expected=expected, action=action)
    step_reporter.run_step(
        f"Wait 100 ms after DID 0x{did:04X} write",
        expected="100 ms diagnostic inter-step delay",
        action=lambda: time.sleep(0.1),
    )


def _start_network_management(diagnostics):
    import cantools

    ipc_dbc_path = os.environ.get("TEST_IPC_DBC_PATH")
    if not ipc_dbc_path:
        raise ValueError("Set TEST_IPC_DBC_PATH to the secondary node IPC DBC")
    ipc_database = cantools.database.load_file(ipc_dbc_path)
    diagnostics.start_periodic_can_messages(
        [(diagnostics._require_database(), 0x300), (ipc_database, 0x301)]
    )
    return "Periodic NM frames 0x300 and 0x301 started"


def _prepare_fixture(bridge, diagnostics, psu, profile, step_reporter):
    step_reporter.run_step(
        "Start periodic network-management messages",
        expected="Periodic NM frames 0x300 and 0x301 transmit",
        action=lambda: _start_network_management(diagnostics),
    )
    step_reporter.run_step(
        "Set PyVISA power supply to 12 V",
        expected={
            "psu_target_v": 12.0,
            "psu_measured_v": "12 V ± 1 V",
        },
        action=lambda: _set_supply_to_12v(psu),
    )
    software = step_reporter.run_step(
        "Read ECU software identification",
        expected="DIDs 0xF195 and 0xF194 return ASCII identifiers",
        action=lambda: _read_software_identifier(diagnostics),
    )
    if software is not None:
        step_reporter.set_module_metadata(software)
    step_reporter.run_step(
        "Set IgnitionOn operating state",
        expected="ECU_Status.OperatingState = IgnitionOn",
        action=lambda: _set_operating_state(
            bridge, diagnostics, psu, profile, "IgnitionOn"
        ),
    )
    step_reporter.run_step(
        "Prepare diagnostic write access",
        expected=(
            "Tester Present; extended diagnostic session; "
            "SecurityAccess seed accepted"
        ),
        action=diagnostics.begin_diagnostic_write_session,
    )
    step_reporter.run_step(
        "Wait after diagnostic security access",
        expected="100 ms diagnostic inter-step delay",
        action=lambda: time.sleep(0.1),
    )
    _run_did_write_step(
        step_reporter,
        0xF301,
        "Disable auxiliary wake feature configuration",
        "DID 0xF301 AuxFeatureConfig = Disable",
        lambda: _write_did_fields(
            diagnostics,
            0xF301,
            1,
            {"AuxFeatureConfig": (0, 0x80, 0)},
        ),
    )
    _run_did_write_step(
        step_reporter,
        0xF302,
        "Configure drive mode parameter",
        "DID 0xF302 DriveModeConfig = Mode3 (0x03)",
        lambda: _write_did_value(diagnostics, 0xF302, b"\x03"),
    )
    _run_did_write_step(
        step_reporter,
        0xF303,
        "Enable IOControl feature configuration",
        "DID 0xF303 raw value 01 01",
        lambda: _write_did_value(diagnostics, 0xF303, b"\x01\x01"),
    )
    _run_did_write_step(
        step_reporter,
        0xF304,
        "Set control switch input mode",
        "DID 0xF304 raw data = 0x01 (NonLatchable)",
        lambda: write_switch_input_non_latchable(diagnostics),
    )
    _run_did_write_step(
        step_reporter,
        0xF305,
        "Enable auto-mode configuration",
        "DID 0xF305 AutoModeConfig = Enable (raw data 0x02)",
        lambda: _write_auto_mode_enabled(diagnostics),
    )
    _run_did_write_step(
        step_reporter,
        0xF306,
        "Set IOControl output hold time",
        "DID 0xF306 OutputHoldTime = 6000 ms (raw byte 0x0C at offset 2)",
        lambda: _write_did_fields(
            diagnostics,
            0xF306,
            4,
            {"OutputHoldTime": (2, 0xFF, 0x0C)},
        ),
    )
    _run_did_write_step(
        step_reporter,
        0xF307,
        "Enable RemoteCommandConfig setting",
        "DID 0xF307 raw value 08",
        lambda: write_remote_commands_configuration(diagnostics, True),
    )
    _run_did_write_step(
        step_reporter,
        0xF308,
        "Configure auxiliary IO settings",
        "DID 0xF308 raw value 01 02",
        lambda: _write_did_value(diagnostics, 0xF308, b"\x01\x02"),
    )
    step_reporter.run_step(
        "Wait before diagnostic reset",
        expected="1 s",
        action=lambda: time.sleep(1.0),
    )
    step_reporter.run_step(
        "HardReset ECU",
        expected="ECUReset hard reset accepted",
        action=diagnostics.hard_reset,
    )
    step_reporter.run_step(
        "Wait after diagnostic reset",
        expected="200 ms",
        action=lambda: time.sleep(0.2),
    )
    _verify_diagnostic_fixture(diagnostics, step_reporter)
    step_reporter.run_step(
        "Disable controller Auto Mode feature",
        expected={
            "Control_FeatureConfig.AutoModeRequest": "Off",
            "IO_ConfigStatus.AutoModeState": "Off",
        },
        action=lambda: _disable_auto_mode(diagnostics),
    )


def _verify_diagnostic_fixture(diagnostics, step_reporter):
    checks = (
        (
            "Auxiliary wake configuration",
            0xF301,
            1,
            {"AuxFeatureConfig": (0, 0x80, 0)},
        ),
        (
            "Drive mode parameter",
            0xF302,
            1,
            {"DriveModeConfig": (0, 0xFF, 0x03)},
        ),
        (
            "Control switch input mode",
            0xF304,
            1,
            {"SwitchInputMode": (0, 0x01, 0x01)},
        ),
        (
            "Auto-mode configuration",
            0xF305,
            1,
            {"AutoModeConfig": (0, 0x02, 0x02)},
        ),
        (
            "IOControl output hold time",
            0xF306,
            4,
            {"OutputHoldTime": (2, 0xFF, 0x0C)},
        ),
        (
            "Remote commands setting",
            0xF307,
            1,
            {"RemoteCommandConfig": (0, 0x08, 0x08)},
        ),
    )
    for title, did, expected_length, fields in checks:
        step_reporter.run_step(
            f"Read back {title}",
            expected={
                "DID": f"0x{did:04X}",
                "configured fields": {
                    name: f"0x{value:02X}"
                    for name, (_, _, value) in fields.items()
                },
            },
            action=lambda did=did, expected_length=expected_length, fields=fields: (
                _read_did_fields(
                    diagnostics,
                    did,
                    expected_length,
                    fields,
                )
            ),
        )
    step_reporter.run_step(
        "Read back IOControl feature configuration",
        expected={"DID": "0xF303", "raw readback": "01 01"},
        action=lambda: _read_did_value(diagnostics, 0xF303, b"\x01\x01"),
    )
    step_reporter.run_step(
        "Read back auxiliary IO settings",
        expected={"DID": "0xF308", "raw readback": "01 02"},
        action=lambda: _read_did_value(diagnostics, 0xF308, b"\x01\x02"),
    )


def _set_supply_to_12v(psu):
    psu.set_voltage(12.0)
    time.sleep(1.2)
    actual_voltage = psu.read_voltage()
    assert abs(actual_voltage - 12.0) < 1.0, (
        "Power supply measured "
        f"{actual_voltage:g} V after setting target voltage to 12 V"
    )
    return actual_voltage


def _read_software_identifier(diagnostics):
    result = {}
    for label, did in (("ECU software version", 0xF195), ("Build ID", 0xF194)):
        value = diagnostics.read_did(did)
        try:
            text = value.rstrip(b"\x00").decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise ValueError(f"DID 0x{did:04X} is not ASCII") from exc
        if not text:
            raise AssertionError(f"DID 0x{did:04X} returned an empty identifier")
        result[label] = text
    return result


def _read_did_value(diagnostics, did, expected):
    observed = diagnostics.read_did(did)
    if observed != expected:
        raise AssertionError(
            f"DID 0x{did:04X} readback was "
            f"{observed.hex(' ').upper()}; expected "
            f"{expected.hex(' ').upper()}"
        )
    return {
        "DID": f"0x{did:04X}",
        "raw readback": observed.hex(" ").upper(),
    }


def _configure_remote_commands(diagnostics, enabled):
    result = set_remote_commands_enabled(
        diagnostics,
        enabled,
        auxiliary_enabled=False if not enabled else None,
    )
    time.sleep(2.0 if not enabled else 1.0)
    diagnostics.hard_reset()
    time.sleep(0.2)
    readback = diagnostics.read_did(0xF307)
    expected = b"\x08" if enabled else b"\x00"
    if readback != expected:
        raise AssertionError(
            "DID 0xF307 did not retain the expected "
            f"raw value: {readback.hex(' ').upper()} != "
            f"{expected.hex(' ').upper()}"
        )
    return {
        "DID write": result.value.hex(" ").upper(),
        "DID readback": readback.hex(" ").upper(),
    }


def _disable_auto_mode(diagnostics):
    send_auto_mode_off(diagnostics)
    decoded = diagnostics.wait_for_signal(
        "IO_ConfigStatus",
        "AutoModeState",
        "Off",
        timeout_s=0.5,
    )
    return decoded["AutoModeState"]


def _send_command(diagnostics, action):
    diagnostics.clear_pending_frames("IO_ChannelStatus")
    send_io_command(diagnostics, action)
    choice = "EnableChannel" if action == "activate" else "DisableChannel"
    return f"Control_Command.CommandType sent: {choice}"


def _verify_no_action(bridge, diagnostics, action, send_command=True):
    for channel, _ in _OUTPUT_IO.values():
        actual = _wait_voltage(
            bridge, channel, "at most 2 V", lambda value: value <= 2.0, 0.5
        )
        assert actual <= 2.0, f"{channel} was energized at {actual:g} V"
    if send_command:
        _send_command(diagnostics, action)
    acknowledgements = diagnostics.collect_signal_values(
        _ACK_MESSAGE, _ACK_SIGNAL, 2.0
    )
    for channel, _ in _OUTPUT_IO.values():
        actual = _wait_voltage(
            bridge, channel, "at most 2 V", lambda value: value <= 2.0, 0.5
        )
        assert actual <= 2.0, (
            f"{channel} energized to {actual:g} V for a rejected command"
        )
    assert not acknowledgements, (
        f"Expected no {_ACK_MESSAGE} frame; observed {acknowledgements!r}"
    )
    return {
        "outputs": "both remained <= 2 V",
        f"{_ACK_MESSAGE} frames": len(acknowledgements),
    }


def _verify_after_mode_transition(bridge, diagnostics, action):
    channel = _OUTPUT_IO[action][0]
    voltage = _wait_voltage(
        bridge, channel, "at most 2 V", lambda value: value <= 2.0, 0.5
    )
    acknowledgements = diagnostics.collect_signal_values(
        _ACK_MESSAGE, _ACK_SIGNAL, 2.0
    )
    expected_values = set(_ACK_VALUES.values()) - {_ACK_VALUES["fault"]}
    if not acknowledgements:
        raise AssertionError(
            f"No {_ACK_MESSAGE} frame arrived after switching to IgnitionOn state"
        )
    unexpected = [
        value for value in acknowledgements if str(value) not in expected_values
    ]
    assert not unexpected, (
        f"Unexpected {_ACK_MESSAGE} value after the state transition: "
        f"{unexpected!r}"
    )
    return {
        f"{channel}::Avg": voltage,
        f"{_ACK_MESSAGE} frames": len(acknowledgements),
        f"{_ACK_MESSAGE} values": str(acknowledgements),
    }


def _wait_outputs_idle(bridge):
    for channel, _ in _OUTPUT_IO.values():
        _wait_voltage(
            bridge, channel, "at most 2 V", lambda value: value <= 2.0, 8.0
        )


def _set_io_state(bridge, diagnostics, target):
    state = "Activated" if target == "activate" else "Deactivated"
    _wait_outputs_idle(bridge)
    diagnostics.clear_pending_frames("IO_ChannelStatus")
    current = diagnostics.read_signal(
        "IO_ChannelStatus", "ChannelState", timeout_s=1.0
    )
    if current == state:
        return {
            "IO_ChannelStatus.ChannelState": current,
            "switch stimulus": "not required",
        }
    diagnostics.clear_pending_frames("IO_ChannelStatus")
    _pulse_output(bridge, "DI_ControlSwitch")
    diagnostics.wait_for_signal(
        "IO_ChannelStatus", "ChannelState", state, timeout_s=8.0
    )
    _wait_outputs_idle(bridge)
    diagnostics.clear_pending_frames("IO_ChannelStatus")
    current = diagnostics.read_signal(
        "IO_ChannelStatus", "ChannelState", timeout_s=1.0
    )
    assert current == state, (
        f"IO_ChannelStatus.ChannelState was {current!r} after output "
        f"completion; expected {state!r}"
    )
    return {"IO_ChannelStatus.ChannelState": current}


def _verify_already_state(bridge, diagnostics, action):
    channel = _OUTPUT_IO[action][0]
    actual = _wait_voltage(
        bridge, channel, "at most 2 V", lambda value: value <= 2.0, 0.5
    )
    assert actual <= 2.0, (
        f"{channel} energized to {actual:g} V although IOControl was already "
        f"{action}d"
    )
    ack = diagnostics.wait_for_signal(
        _ACK_MESSAGE,
        _ACK_SIGNAL,
        _ACK_VALUES[
            f"already_{'active' if action == 'activate' else 'inactive'}"
        ],
        timeout_s=0.5,
    )
    return {
        f"{channel}::Avg": actual,
        f"{_ACK_MESSAGE}.{_ACK_SIGNAL}": ack[_ACK_SIGNAL],
    }


def _verify_fault(bridge, diagnostics, action):
    channel = _OUTPUT_IO[action][0]
    _wait_voltage(bridge, channel, "at least 9 V", lambda v: v >= 9.0, 0.5)
    _send_command(diagnostics, action)
    ack = diagnostics.wait_for_signal(
        _ACK_MESSAGE, _ACK_SIGNAL, _ACK_VALUES["fault"], timeout_s=0.2
    )
    time.sleep(7.0)
    voltage_off = _wait_voltage(
        bridge, channel, "at most 2 V", lambda v: v <= 2.0, 0.5
    )
    return {
        f"{_ACK_MESSAGE}.{_ACK_SIGNAL}": ack[_ACK_SIGNAL],
        f"{channel}::Avg after 7 s": voltage_off,
    }


def _run_feature_case(bridge, diagnostics, psu, profile, reporter):
    reporter.run_step(
        "Set Standby operating state",
        expected="OperatingState = Standby",
        action=lambda: _set_operating_state(
            bridge, diagnostics, psu, profile, "Standby"
        ),
    )
    reporter.run_step(
        "Return to IgnitionOn operating state",
        expected="OperatingState = IgnitionOn",
        action=lambda: _set_operating_state(
            bridge, diagnostics, psu, profile, "IgnitionOn"
        ),
    )
    reporter.run_step(
        "Verify remote commands supported when configured",
        expected="IO_FeatureSupport.RemoteControlEnabled = Enabled",
        action=lambda: diagnostics.wait_for_signal(
            "IO_FeatureSupport",
            "RemoteControlEnabled",
            "Enabled",
            timeout_s=0.5,
        ),
    )
    reporter.run_step(
        "Disable RemoteCommandConfig using DID 0xF307",
        expected="DID 0xF307 = 0x00",
        action=lambda: _configure_remote_commands(diagnostics, False),
    )
    reporter.run_step(
        "Set IgnitionOn and verify remote commands disabled",
        expected="IO_FeatureSupport.RemoteControlEnabled = Disabled",
        action=lambda: _set_state_and_check_support(
            bridge, diagnostics, psu, profile, "IgnitionOn", "Disabled"
        ),
    )
    reporter.run_step(
        "Enable RemoteCommandConfig using DID 0xF307",
        expected="DID 0xF307 = 0x08",
        action=lambda: _configure_remote_commands(diagnostics, True),
    )
    reporter.run_step(
        "Verify remote commands enabled after re-enable",
        expected="IO_FeatureSupport.RemoteControlEnabled = Enabled",
        action=lambda: _set_state_and_check_support(
            bridge, diagnostics, psu, profile, "IgnitionOn", "Enabled"
        ),
    )


def _set_state_and_check_support(
    bridge, diagnostics, psu, profile, state, expected_support
):
    state_result = _set_operating_state(
        bridge, diagnostics, psu, profile, state
    )
    support = diagnostics.wait_for_signal(
        "IO_FeatureSupport",
        "RemoteControlEnabled",
        expected_support,
        timeout_s=0.5,
    )
    return {
        "operating state": state_result,
        "remote-command support": support["RemoteControlEnabled"],
    }


def _run_command_pair(bridge, diagnostics, reporter, allowed, on_time_s=6.0):
    for action in ("activate", "deactivate"):
        if action == "deactivate":
            time.sleep(5.0)

        choice = "EnableChannel" if action == "activate" else "DisableChannel"
        reporter.run_step(
            f"Send {action.title()} remote command",
            expected=f"Control_Command.CommandType = {choice}",
            action=lambda action=action: _send_command(
                diagnostics, action
            ),
        )
        if allowed:
            reporter.run_step(
                f"Verify {action.title()} output",
                expected={
                    _OUTPUT_IO[action][0]: [
                        ">= 9 V within 500 ms",
                        f">= 9 V after {max(0.0, on_time_s - 2.0):g} seconds",
                        f"<= 2 V within {on_time_s + 1.0:g} seconds of start",
                    ],
                    "IO_ChannelStatus.ChannelState": _OUTPUT_IO[action][1],
                    _ACK_SIGNAL: _ACK_VALUES[action],
                },
                action=lambda action=action: _verify_actuation(
                    bridge, diagnostics, action, on_time_s
                ),
            )
        else:
            reporter.run_step(
                f"Verify {action.title()} command rejected",
                expected=f"No output voltage and no {_ACK_MESSAGE} frame",
                action=lambda action=action: _verify_no_action(
                    bridge, diagnostics, action, send_command=False
                ),
            )


def _run_already_case(bridge, diagnostics, reporter):
    for action in ("activate", "deactivate"):
        state = "Activated" if action == "activate" else "Deactivated"
        prepared = reporter.run_step(
            f"Set IOControl to {action}d state",
            expected=f"IO_ChannelStatus.ChannelState = {state}",
            action=lambda action=action: _set_io_state(
                bridge, diagnostics, action
            ),
        )
        if prepared is None:
            continue
        ack_key = (
            "already_active" if action == "activate" else "already_inactive"
        )
        reporter.run_step(
            f"Send {action.title()} command while already {action}d",
            expected=f"{_ACK_MESSAGE} = {_ACK_VALUES[ack_key]}",
            action=lambda action=action: _send_command(
                diagnostics, action
            ),
        )
        reporter.run_step(
            f"Verify no duplicate {action} actuation",
            expected="output <= 2 V and already-state acknowledgement",
            action=lambda action=action: _verify_already_state(
                bridge, diagnostics, action
            ),
        )


def _run_fault_case(bridge, diagnostics, reporter):
    for action in ("activate", "deactivate"):
        reporter.run_step(
            f"Trigger {action} actuation before fault command",
            expected="Control switch input pulsed and output active",
            action=lambda: _pulse_output(bridge, "DI_ControlSwitch"),
        )
        reporter.run_step(
            f"Verify {action} fault response",
            expected={
                _ACK_SIGNAL: _ACK_VALUES["fault"],
                _OUTPUT_IO[action][0]: "<= 2 V after 7 seconds",
            },
            action=lambda action=action: _verify_fault(
                bridge, diagnostics, action
            ),
        )
        if action == "activate":
            time.sleep(5.0)


def _run_mode_transition_case(bridge, diagnostics, psu, profile, reporter):
    reporter.run_step(
        "Set Standby operating state",
        expected="OperatingState = Standby",
        action=lambda: _set_operating_state(
            bridge, diagnostics, psu, profile, "Standby"
        ),
    )
    reporter.run_step(
        "Send EnableChannel in non-operational state",
        expected="Control_Command.CommandType = EnableChannel",
        action=lambda: _send_command(diagnostics, "activate"),
    )
    reporter.run_step(
        "Verify EnableChannel rejected in non-operational state",
        expected=f"DO_ChannelA <= 2 V and no {_ACK_MESSAGE} frame",
        action=lambda: _verify_no_action(
            bridge, diagnostics, "activate", send_command=False
        ),
    )
    reporter.run_step(
        "Switch to IgnitionOn operating state",
        expected="OperatingState = IgnitionOn",
        action=lambda: _set_operating_state(
            bridge, diagnostics, psu, profile, "IgnitionOn"
        ),
    )
    reporter.run_step(
        "Verify EnableChannel acknowledgement after entering IgnitionOn",
        expected=f"DO_ChannelA <= 2 V and at least one accepted {_ACK_MESSAGE}",
        action=lambda: _verify_after_mode_transition(
            bridge, diagnostics, "activate"
        ),
    )
    prepared = reporter.run_step(
        "Set IOControl activated then return to Standby",
        expected="IO_ChannelStatus.ChannelState = Activated; OperatingState = Standby",
        action=lambda: _activate_then_standby(
            bridge, diagnostics, psu, profile
        ),
    )
    if prepared is None:
        return
    reporter.run_step(
        "Send DisableChannel in non-operational state",
        expected="Control_Command.CommandType = DisableChannel",
        action=lambda: _send_command(diagnostics, "deactivate"),
    )
    reporter.run_step(
        "Verify DisableChannel rejected in non-operational state",
        expected=f"DO_ChannelB <= 2 V and no {_ACK_MESSAGE} frame",
        action=lambda: _verify_no_action(
            bridge, diagnostics, "deactivate", send_command=False
        ),
    )
    reporter.run_step(
        "Return to IgnitionOn operating state",
        expected="OperatingState = IgnitionOn",
        action=lambda: _set_operating_state(
            bridge, diagnostics, psu, profile, "IgnitionOn"
        ),
    )
    reporter.run_step(
        "Verify DisableChannel acknowledgement after entering IgnitionOn",
        expected=f"DO_ChannelB <= 2 V and at least one accepted {_ACK_MESSAGE}",
        action=lambda: _verify_after_mode_transition(
            bridge, diagnostics, "deactivate"
        ),
    )


def _activate_then_standby(bridge, diagnostics, psu, profile):
    _set_io_state(bridge, diagnostics, "activate")
    _set_operating_state(bridge, diagnostics, psu, profile, "Standby")
    time.sleep(5.0)
    return {
        "IO_ChannelStatus.ChannelState": diagnostics.read_signal(
            "IO_ChannelStatus", "ChannelState", timeout_s=1.0
        ),
        "OperatingState": "Standby",
    }


def _run_case(bridge, diagnostics, psu, profile, case, reporter):
    if case.scenario == "feature":
        _run_feature_case(bridge, diagnostics, psu, profile, reporter)
        return

    preparation_state = case.operating_state
    if case.scenario == "disabled":
        preparation_state = "IgnitionOn"
    elif case.scenario == "negative" and case.operating_state in (
        "Standby",
        "Cranking",
        "ServiceMode",
    ):
        preparation_state = "IgnitionOn"

    reporter.run_step(
        f"Set {preparation_state} operating state for IOControl preparation",
        expected=f"OperatingState = {_OPERATING_STATES[preparation_state][1]}",
        action=lambda: _set_operating_state(
            bridge, diagnostics, psu, profile, preparation_state
        ),
    )
    prepared = reporter.run_step(
        "Ensure output is deactivated before applying the target state",
        expected="IO_ChannelStatus.ChannelState = Deactivated",
        action=lambda: _set_io_state(bridge, diagnostics, "deactivate"),
    )
    if prepared is None:
        return
    if preparation_state != case.operating_state:
        reporter.run_step(
            f"Set {case.operating_state} operating state",
            expected=f"OperatingState = {_OPERATING_STATES[case.operating_state][1]}",
            action=lambda: _set_operating_state(
                bridge, diagnostics, psu, profile, case.operating_state
            ),
        )

    if case.scenario == "disabled":
        reporter.run_step(
            "Disable RemoteCommandConfig using DID 0xF307",
            expected="DID 0xF307 = 0x00",
            action=lambda: _configure_remote_commands(diagnostics, False),
        )
        reporter.run_step(
            "Set Standby operating state after reset",
            expected=f"OperatingState = {_OPERATING_STATES['Standby'][1]}",
            action=lambda: _set_operating_state(
                bridge, diagnostics, psu, profile, "Standby"
            ),
        )
        reporter.run_step(
            "Return to IgnitionOn and verify commands disabled",
            expected=(
                "OperatingState = IgnitionOn; "
                "IO_FeatureSupport.RemoteControlEnabled = Disabled"
            ),
            action=lambda: _set_state_and_check_support(
                bridge, diagnostics, psu, profile, "IgnitionOn", "Disabled"
            ),
        )
    elif case.scenario in ("positive", "already", "fault"):
        reporter.run_step(
            "Verify remote-command support",
            expected="IO_FeatureSupport.RemoteControlEnabled = Enabled",
            action=lambda: diagnostics.wait_for_signal(
                "IO_FeatureSupport",
                "RemoteControlEnabled",
                "Enabled",
                timeout_s=0.5,
            ),
        )

    if case.scenario in ("negative", "disabled"):
        _run_command_pair(bridge, diagnostics, reporter, allowed=False)
        if case.scenario == "disabled":
            reporter.run_step(
                "Re-enable RemoteCommandConfig using DID 0xF307",
                expected="DID 0xF307 = 0x08",
                action=lambda: _configure_remote_commands(diagnostics, True),
            )
    elif case.scenario == "positive":
        _run_command_pair(bridge, diagnostics, reporter, allowed=True)
    elif case.scenario == "already":
        _run_already_case(bridge, diagnostics, reporter)
    elif case.scenario == "fault":
        _run_fault_case(bridge, diagnostics, reporter)
    elif case.scenario == "mode_transition":
        _run_mode_transition_case(bridge, diagnostics, psu, profile, reporter)


@pytest.mark.parametrize("case", _CASES)
def test_io_control_case(case, ecu_profile, request, step_reporter):
    if os.environ.get("TEST_RUN_HW") != "1":
        pytest.skip("Set TEST_RUN_HW=1 only when the CANoe bench is ready.")

    profile = ecu_profile
    if profile not in _UDS_MANAGED_PROFILES | _PIN_DRIVEN_PROFILES:
        pytest.fail(f"Unsupported ECU profile {profile!r}", pytrace=False)
    if profile == "Minimal" and case.scenario != "feature":
        pytest.skip(
            "The Minimal profile does not support motorized IOControl actuation."
        )

    state = request.getfixturevalue("_io_fixture_state")
    if state["status"] == "failed":
        _skip_after_fixture_failure(request, state["error"])
    try:
        bridge, diagnostics, psu = request.getfixturevalue("io_bench")
    except (Exception, pytest.fail.Exception) as exc:
        _record_bench_failure(request, state, exc)
    request.getfixturevalue("io_fixture_setup")
    _run_case(bridge, diagnostics, psu, profile, case, step_reporter)
