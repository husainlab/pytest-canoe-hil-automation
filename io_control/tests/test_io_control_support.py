import json
import os
from pathlib import Path
from types import SimpleNamespace

from can import Message
import cantools
import pytest

import test_support.io_control as io_support
from io_control.tests import test_io_control_cases as io_cases
from test_support.io_control import (
    read_switch_input_mode,
    send_io_command,
    set_remote_commands_enabled,
    write_switch_input_non_latchable,
)
from test_support.diagnostics import (
    DiagnosticClient,
    DidWriteResult,
    VectorCanConfig,
)
from test_support.reporting import SessionStepReporter


def test_software_identification_decodes_ascii_and_padding():
    class FakeDiagnostics:
        def read_did(self, did):
            return {0xF195: b"SW_V1.0.0\x00\x00", 0xF194: b"202601\x00"}[did]

    assert io_cases._read_software_identifier(FakeDiagnostics()) == {
        "ECU software version": "SW_V1.0.0",
        "Build ID": "202601",
    }


@pytest.mark.parametrize("value", [b"\x00", b"\xff"])
def test_software_identification_rejects_empty_or_non_ascii(value):
    class FakeDiagnostics:
        def read_did(self, did):
            return value

    with pytest.raises((AssertionError, ValueError), match="DID 0xF195"):
        io_cases._read_software_identifier(FakeDiagnostics())


@pytest.mark.parametrize("on_time, expected_wait", [(6.0, 4.0), (10.0, 8.0)])
def test_actuation_uses_selected_on_time(monkeypatch, on_time, expected_wait):
    waits = []
    sleeps = []
    monkeypatch.setattr(io_cases.time, "sleep", sleeps.append)
    monkeypatch.setattr(
        io_support,
        "wait_voltage",
        lambda bridge, channel, expected, predicate, timeout: (
            waits.append(timeout) or (10.0 if len(waits) == 1 else 0.0)
        ),
    )
    bridge = SimpleNamespace(read_io_value=lambda channel, kind: 10.0)
    diagnostics = SimpleNamespace(
        wait_for_signal=lambda message, signal, value, timeout_s: {signal: value}
    )
    result = io_cases._verify_actuation(bridge, diagnostics, "activate", on_time)
    assert sleeps == [expected_wait]
    assert waits == [0.5, 3.0]
    assert result[f"output voltage after {expected_wait:g} s (V)"] == 10.0


@pytest.mark.parametrize("on_time", [0.0, -1.0, float("nan")])
def test_actuation_rejects_invalid_on_time(on_time):
    with pytest.raises(ValueError, match="on_time_s"):
        io_cases._verify_actuation(None, None, "activate", on_time)


@pytest.mark.parametrize("target", ["activate", "deactivate"])
@pytest.mark.parametrize("already_positioned", [False, True])
def test_io_preparation_ignores_stale_state_and_waits_for_output_idle(
    monkeypatch, target, already_positioned
):
    elapsed = 0.0
    moving_until = 1.0
    pulses = []
    initial_action = (
        target
        if already_positioned
        else {"activate": "deactivate", "deactivate": "activate"}[target]
    )
    state_for = {"activate": "Activated", "deactivate": "Deactivated"}
    state = state_for[initial_action]
    pending = [state_for[target]]
    reads = []

    def sleep(duration):
        nonlocal elapsed
        elapsed += duration

    def read_voltage(channel, kind):
        return 12.0 if elapsed < moving_until else 0.0

    def clear_pending(message):
        assert message == "IO_ChannelStatus"
        pending.clear()

    def read_signal(message, signal, timeout_s):
        reads.append(elapsed)
        return pending.pop(0) if pending else state

    def pulse(bridge, channel):
        nonlocal state, moving_until
        assert elapsed >= moving_until
        pulses.append(channel)
        state = state_for[target]
        moving_until = elapsed + 6.0

    def wait_for_signal(message, signal, expected, timeout_s):
        assert state == expected
        return {signal: state}

    monkeypatch.setattr(io_cases.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(io_cases.time, "sleep", sleep)
    monkeypatch.setattr(io_cases, "_pulse_output", pulse)
    bridge = SimpleNamespace(read_io_value=read_voltage)
    diagnostics = SimpleNamespace(
        clear_pending_frames=clear_pending,
        read_signal=read_signal,
        wait_for_signal=wait_for_signal,
    )

    result = io_cases._set_io_state(bridge, diagnostics, target)

    assert reads[0] >= 1.0
    assert elapsed >= moving_until
    assert pulses == ([] if already_positioned else ["DI_ControlSwitch"])
    assert result["IO_ChannelStatus.ChannelState"] == state_for[target]
    assert not pending


def test_io_preparation_does_not_pulse_when_output_never_stops(monkeypatch):
    elapsed = 0.0
    pulses = []

    def sleep(duration):
        nonlocal elapsed
        elapsed += duration

    monkeypatch.setattr(io_cases.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(io_cases.time, "sleep", sleep)
    monkeypatch.setattr(
        io_cases, "_pulse_output", lambda *args: pulses.append(args)
    )
    bridge = SimpleNamespace(read_io_value=lambda channel, kind: 12.0)
    diagnostics = SimpleNamespace(read_signal=lambda *args, **kwargs: "Deactivated")

    with pytest.raises(AssertionError, match="at most 2 V"):
        io_cases._set_io_state(bridge, diagnostics, "activate")

    assert not pulses
    assert elapsed <= 8.01


@pytest.mark.parametrize("scenario", ["already", "mode_transition"])
def test_failed_io_preparation_prevents_dependent_commands(
    monkeypatch, tmp_path, scenario
):
    session = SessionStepReporter(tmp_path, lambda _: None)
    reporter = session.bind_case(
        "case", "IOControl", "IOC-01", "Preparation failure"
    )
    commands = []

    def fail_preparation(*args):
        raise AssertionError("output channel did not stop")

    monkeypatch.setattr(io_cases, "_set_io_state", fail_preparation)
    monkeypatch.setattr(io_cases, "_set_operating_state", lambda *args: {})
    monkeypatch.setattr(io_cases.time, "sleep", lambda _: None)
    monkeypatch.setattr(
        io_cases, "_send_command", lambda *args: commands.append(args)
    )
    diagnostics = SimpleNamespace(wait_for_signal=lambda *args, **kwargs: {})
    case = SimpleNamespace(scenario=scenario, operating_state="IgnitionOn")

    io_cases._run_case(None, diagnostics, None, "Extended", case, reporter)

    assert not commands
    with pytest.raises(AssertionError, match="output channel did not stop"):
        reporter.raise_if_failed()


def test_already_case_does_not_send_commands_after_failed_positioning(
    monkeypatch, tmp_path
):
    session = SessionStepReporter(tmp_path, lambda _: None)
    reporter = session.bind_case(
        "case", "IOControl", "IOC-01", "Preparation failure"
    )
    commands = []

    def fail_preparation(*args):
        raise AssertionError("output channel did not stop")

    monkeypatch.setattr(io_cases, "_set_io_state", fail_preparation)
    monkeypatch.setattr(
        io_cases, "_send_command", lambda *args: commands.append(args)
    )

    io_cases._run_already_case(None, None, reporter)

    assert not commands
    with pytest.raises(AssertionError, match="2 Test Step"):
        reporter.raise_if_failed()


@pytest.mark.parametrize("value", ["ChannelFault", "unexpected acknowledgement"])
def test_mode_transition_rejects_unexpected_acknowledgement(value):
    bridge = SimpleNamespace(read_io_value=lambda channel, kind: 0.0)
    diagnostics = SimpleNamespace(
        collect_signal_values=lambda *args: [value]
    )

    with pytest.raises(AssertionError, match="Unexpected IO_CommandAck"):
        io_cases._verify_after_mode_transition(bridge, diagnostics, "activate")


@pytest.mark.parametrize(
    ("testcase_id", "operating_state"),
    [("IOC-09", "Running")],
)
def test_fault_case_sends_commands_and_checks_ack_while_output_is_active(
    monkeypatch, tmp_path, testcase_id, operating_state
):
    elapsed = 0.0
    started = 0.0
    moving_until = 0.0
    actions = iter(("activate", "deactivate"))
    active_action = None
    commands = []
    acknowledgements = []

    def sleep(duration):
        nonlocal elapsed
        elapsed += duration

    def set_output(channel, value):
        nonlocal started, moving_until, active_action
        assert channel == "DI_ControlSwitch"
        if value == 1:
            assert elapsed >= moving_until
            active_action = next(actions)
            started = elapsed
            moving_until = elapsed + 6.0

    def read_voltage(channel, kind):
        if active_action is not None:
            if channel == io_support.OUTPUT_IO[active_action][0]:
                return 12.0 if elapsed < moving_until else 0.0
        return 0.0

    def send_values(message, values):
        assert message == "Control_Command"
        assert active_action is not None
        expected_choice = (
            "EnableChannel" if active_action == "activate" else "DisableChannel"
        )
        assert values["CommandType"] == expected_choice
        assert elapsed < moving_until
        assert elapsed - started <= 0.5
        commands.append(active_action)

    def wait_for_signal(message, signal, expected, timeout_s):
        if message == io_support.ACK_MESSAGE:
            assert expected == io_support.ACK_VALUES["fault"]
            assert elapsed < moving_until
            acknowledgements.append(active_action)
        return {signal: expected}

    monkeypatch.setattr(io_cases.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(io_cases.time, "sleep", sleep)
    monkeypatch.setattr(io_cases, "_set_operating_state", lambda *args: {})
    bridge = SimpleNamespace(
        read_io_value=read_voltage, set_digital_output=set_output
    )
    diagnostics = SimpleNamespace(
        clear_pending_frames=lambda message: None,
        read_signal=lambda *args, **kwargs: "Deactivated",
        send_can_signal_values=send_values,
        wait_for_signal=wait_for_signal,
    )
    session = SessionStepReporter(tmp_path, lambda _: None)
    reporter = session.bind_case(
        "case", "IOControl", testcase_id, "Channel fault response"
    )
    case = io_cases.IOControlCase(
        testcase_id, "Channel fault response", operating_state, "fault"
    )

    io_cases._run_case(bridge, diagnostics, None, "Extended", case, reporter)

    reporter.raise_if_failed()
    assert commands == ["activate", "deactivate"]
    assert acknowledgements == ["activate", "deactivate"]
    assert elapsed >= moving_until


def test_operating_state_verification_discards_stale_matching_frames():
    pending = ["IgnitionOn"]

    def clear_pending(message):
        assert message == "ECU_Status"
        pending.clear()

    def wait_for_signal(message, signal, expected, timeout_s):
        if pending:
            return {signal: pending.pop(0)}
        raise TimeoutError("no fresh operating-state frame")

    diagnostics = SimpleNamespace(
        clear_pending_frames=clear_pending, wait_for_signal=wait_for_signal
    )

    with pytest.raises(TimeoutError, match="no fresh operating-state frame"):
        io_cases._wait_operating_state(diagnostics, "IgnitionOn")


def test_periodic_network_messages_use_dbc_defaults_and_stop():
    class FakeTask:
        stopped = False

        def stop(self):
            self.stopped = True

    class FakeBus:
        def __init__(self):
            self.sent = []

        def send_periodic(self, frame, period):
            task = FakeTask()
            self.sent.append((frame, period, task))
            return task

        def shutdown(self):
            pass

    client = DiagnosticClient(VectorCanConfig(channel=0, allow_can_commands=True))
    client._client = SimpleNamespace(close=lambda: None)
    bus = FakeBus()
    client._bus = bus
    network = cantools.database.load_file(os.environ["TEST_DBC_PATH"])
    ipc = cantools.database.load_file(os.environ["TEST_IPC_DBC_PATH"])

    client.start_periodic_can_messages([(network, 0x300), (ipc, 0x301)])
    assert [
        (frame.arbitration_id, bytes(frame.data), period)
        for frame, period, _ in bus.sent
    ] == [
        (0x300, bytes(8), 0.2),
        (0x301, bytes(8), 0.2),
    ]
    client.close()
    assert all(task.stopped for _, _, task in bus.sent)


def test_periodic_start_failure_stops_previously_started_task():
    stopped = []
    task = SimpleNamespace(stop=lambda: stopped.append(True))

    def send_periodic(frame, period):
        if frame.arbitration_id == 0x301:
            raise RuntimeError("periodic start failed")
        return task

    bus = SimpleNamespace(send_periodic=send_periodic)
    client = DiagnosticClient(VectorCanConfig(channel=0, allow_can_commands=True))
    client._client = object()
    client._bus = bus
    database = cantools.database.load_file(os.environ["TEST_DBC_PATH"])
    ipc = cantools.database.load_file(os.environ["TEST_IPC_DBC_PATH"])
    with pytest.raises(RuntimeError, match="periodic start failed"):
        client.start_periodic_can_messages([(database, 0x300), (ipc, 0x301)])
    assert stopped == [True]


def test_fixture_preparation_failure_is_reported_once_and_skips_cases(
    tmp_path, monkeypatch
):
    session = SessionStepReporter(tmp_path, lambda _: None)
    state = {"status": "pending", "error": ""}
    node = SimpleNamespace(nodeid="first")
    request = SimpleNamespace(
        node=node,
        config=SimpleNamespace(_step_reporter=session),
        module=SimpleNamespace(__name__="io_tests"),
    )
    session.bind_case("first", "IOControl", "IOC-01", "First")

    def fail_preparation(bridge, diagnostics, psu, profile, reporter):
        def fail():
            raise RuntimeError("DID write rejected")

        reporter.run_step("Write DID", "accepted", fail)

    monkeypatch.setattr(io_cases, "_prepare_fixture", fail_preparation)
    with pytest.raises(pytest.skip.Exception, match="test not executed"):
        io_cases.io_fixture_setup.__wrapped__(
            (None, None, None), "Extended", None, state, request
        )

    assert state["status"] == "failed"
    assert session.has_failed_fixture()
    assert node._fixture_preparation_failed
    session.bind_case("second", "IOControl", "IOC-02", "Second")
    second_node = SimpleNamespace(nodeid="second")
    second_request = SimpleNamespace(
        node=second_node, config=request.config
    )
    with pytest.raises(pytest.skip.Exception, match="DID write rejected"):
        io_cases._skip_after_fixture_failure(second_request, state["error"])
    paths = session.write_reports(1)
    assert paths is not None
    cases = json.loads(paths["IOControl"][1].read_text(encoding="utf-8"))[
        "test_cases"
    ]
    assert len(cases) == 1
    assert cases[0]["is_fixture"] is True
    assert cases[0]["outcome"] == "FAILED"
    assert cases[0]["steps"][0]["status"] == "FAILED"


def test_bench_startup_failure_is_recorded_as_fixture_failure(
    tmp_path, monkeypatch
):
    session = SessionStepReporter(tmp_path, lambda _: None)
    state = {"status": "pending", "error": ""}
    node = SimpleNamespace(nodeid="first")

    def getfixturevalue(name):
        if name == "_io_fixture_state":
            return state
        assert name == "io_bench"
        raise RuntimeError("bridge unavailable")

    request = SimpleNamespace(
        node=node,
        config=SimpleNamespace(_step_reporter=session),
        module=SimpleNamespace(__name__="io_tests"),
        getfixturevalue=getfixturevalue,
    )
    reporter = session.bind_case("first", "IOControl", "IOC-01", "First")
    case = SimpleNamespace(scenario="feature", operating_state="IgnitionOn")
    monkeypatch.setenv("TEST_RUN_HW", "1")

    with pytest.raises(pytest.skip.Exception, match="bridge unavailable"):
        io_cases.test_io_control_case(case, "Extended", request, reporter)
    assert state["status"] == "failed"
    assert session.has_failed_fixture()
    paths = session.write_reports(1)
    assert paths is not None
    cases = json.loads(paths["IOControl"][1].read_text(encoding="utf-8"))[
        "test_cases"
    ]
    assert [item["testcase_id"] for item in cases] == ["Fixture preparation"]


def test_io_fixture_writes_only_auto_mode_byte_02(monkeypatch):
    step_names = []
    delays = []

    class FakeDiagnostics:
        value = b"\xC3"

        def write_did(self, did, value):
            self.write = (did, value)
            self.value = value
            return DidWriteResult(
                did=did,
                value=self.value,
                payload_length=len(value),
                did_echo=did,
            )

        def read_did(self, did):
            assert did == 0xF305
            return self.value

        def begin_diagnostic_write_session(self):
            pass

        def hard_reset(self):
            pass

    class SelectiveReporter:
        result = None

        def run_step(self, step_name, expected, action):
            step_names.append(step_name)
            if step_name == "Enable auto-mode configuration":
                self.result = action()
            elif step_name == "Wait 100 ms after DID 0xF305 write":
                action()

    diagnostics = FakeDiagnostics()
    reporter = SelectiveReporter()
    monkeypatch.setattr(io_cases.time, "sleep", delays.append)
    io_cases._prepare_fixture(
        bridge=None,
        diagnostics=diagnostics,
        psu=None,
        profile="Extended",
        step_reporter=reporter,
    )

    assert diagnostics.write == (0xF305, b"\x02")
    assert reporter.result["raw write"] == "02"
    assert reporter.result["raw readback"] == "02"
    assert (
        step_names.index("Enable auto-mode configuration")
        < step_names.index("Wait 100 ms after DID 0xF305 write")
        < step_names.index("Set IOControl output hold time")
    )
    assert delays == [0.1]


@pytest.mark.parametrize(
    ("enabled", "auxiliary_enabled", "expected"),
    [(True, None, b"\x08"), (False, False, b"\x00")],
)
def test_remote_command_configuration_writes_exact_raw_value(
    enabled, auxiliary_enabled, expected
):
    class FakeDiagnostics:
        value = b"\xC3"

        def begin_diagnostic_write_session(self):
            self.session_started = True

        def write_did(self, did, value):
            self.write = (did, value)
            self.value = value
            return DidWriteResult(
                did=did,
                value=self.value,
                payload_length=len(value),
                did_echo=did,
            )

        def read_did(self, did):
            assert did == 0xF307
            return self.value

    diagnostics = FakeDiagnostics()

    result = set_remote_commands_enabled(
        diagnostics, enabled=enabled, auxiliary_enabled=auxiliary_enabled
    )

    assert diagnostics.session_started is True
    assert diagnostics.write == (0xF307, expected)
    assert result.value == expected
    assert diagnostics.value == expected


def test_remote_command_configuration_does_not_write_if_access_setup_fails():
    class FakeDiagnostics:
        writes = 0

        def begin_diagnostic_write_session(self):
            raise RuntimeError("ConditionsNotCorrect")

        def write_did(self, did, value):
            self.writes += 1

    diagnostics = FakeDiagnostics()

    with pytest.raises(RuntimeError, match="ConditionsNotCorrect"):
        set_remote_commands_enabled(diagnostics, enabled=False)

    assert diagnostics.writes == 0


@pytest.mark.parametrize(
    ("step_name", "did", "value"),
    [
        ("Configure auxiliary IO settings", 0xF308, b"\x01\x02"),
        ("Enable IOControl feature configuration", 0xF303, b"\x01\x01"),
    ],
)
def test_io_fixture_writes_exact_payload(step_name, did, value):
    class FakeDiagnostics:
        value = b"\x00\x00"
        write_did_fields = DiagnosticClient.write_did_fields

        def write_did(self, did, value):
            self.write = (did, value)
            self.value = value
            return DidWriteResult(
                did=did,
                value=value,
                payload_length=len(value),
                did_echo=did,
            )

        def read_did(self, requested_did):
            assert requested_did == did
            return self.value

        def begin_diagnostic_write_session(self):
            pass

        def hard_reset(self):
            pass

    class SelectiveReporter:
        result = None

        def run_step(self, name, expected, action):
            if name == step_name:
                self.result = action()

    diagnostics = FakeDiagnostics()
    reporter = SelectiveReporter()
    io_cases._prepare_fixture(
        bridge=None,
        diagnostics=diagnostics,
        psu=None,
        profile="Extended",
        step_reporter=reporter,
    )

    assert diagnostics.write == (did, value)
    assert reporter.result["raw write"] == value.hex(" ").upper()
    assert reporter.result["raw readback"] == value.hex(" ").upper()


@pytest.mark.parametrize("value", [b"\x01\x01", b"\x80\x00", b"\xFF\x01"])
def test_io_fixture_verifies_exact_configuration_after_reset(value):
    class SelectiveReporter:
        def run_step(self, step_name, expected, action):
            if step_name == "Read back IOControl feature configuration":
                return action()

    diagnostics = SimpleNamespace(read_did=lambda did: value)
    if value == b"\x01\x01":
        io_cases._verify_diagnostic_fixture(diagnostics, SelectiveReporter())
    else:
        with pytest.raises(AssertionError, match="0xF303"):
            io_cases._verify_diagnostic_fixture(
                diagnostics, SelectiveReporter()
            )


@pytest.mark.parametrize(
    ("service_mode", "mode_value"),
    [
        (False, b"\x00"),
        (True, b"\x03"),
    ],
)
def test_service_mode_configuration_writes_mode_and_reset_dids(
    monkeypatch, service_mode, mode_value
):
    events = []
    elapsed_s = 0.0
    last_write_s = None

    class FakeBridge:
        def set_digital_output(self, channel, value):
            events.append(("pin", channel, value))

        def set_system_variable(self, namespace, name, value):
            events.append(("sysvar", namespace, name, value))

    class FakeDiagnostics:
        current_mode = b"\xFF"

        def read_did(self, did):
            assert did == 0xF201
            events.append(("read", did))
            return self.current_mode

        def enter_extended_session(self):
            events.append(("session",))

        def request_security_seed(self):
            events.append(("seed",))
            return SimpleNamespace(seed_provided=True)

        def write_did(self, did, value):
            nonlocal last_write_s
            last_write_s = elapsed_s
            events.append(("write", did, value))
            if did == 0xF201:
                self.current_mode = value
            return DidWriteResult(
                did=did,
                value=value,
                payload_length=len(value),
                did_echo=did,
            )

    def sleep(duration):
        nonlocal elapsed_s
        elapsed_s += duration

    def power_cycle(bridge):
        assert last_write_s is not None
        assert elapsed_s - last_write_s >= 1.0
        events.append(("cycle",))

    monkeypatch.setattr(io_cases.time, "sleep", sleep)
    monkeypatch.setattr(io_cases, "_power_cycle", power_cycle)

    io_cases._set_service_mode_configuration(
        bridge=FakeBridge(),
        diagnostics=FakeDiagnostics(),
        psu=None,
        service_mode=service_mode,
    )

    assert events == [
        ("pin", "DI_ServicePin", 0 if service_mode else 1),
        ("read", 0xF201),
        ("sysvar", "SignalGen", "DriveFreq", 0),
        ("sysvar", "ControlBus", "OperatingState", 1),
        ("session",),
        ("seed",),
        ("write", 0xF201, mode_value),
        ("write", 0xF202, b"\x01"),
        ("cycle",),
        ("read", 0xF201),
    ]


@pytest.mark.parametrize("service_mode", [False, True])
def test_existing_service_mode_configuration_sets_pin_without_reset(
    service_mode,
):
    events = []
    desired = b"\x03" if service_mode else b"\x00"
    bridge = SimpleNamespace(
        set_digital_output=lambda channel, value: events.append(
            ("pin", channel, value)
        )
    )

    def read_did(did):
        events.append(("read", did))
        return desired

    result = io_cases._set_service_mode_configuration(
        bridge, SimpleNamespace(read_did=read_did), None, service_mode
    )

    assert events == [
        ("pin", "DI_ServicePin", 0 if service_mode else 1),
        ("read", 0xF201),
        ("read", 0xF201),
    ]
    assert result["configuration readback"] == desired.hex(" ").upper()


def test_power_cycle_delegates_to_pyvisa_psu():
    calls = []

    class FakePsu:
        def power_cycle(self, off_duration_s, settle_s, nominal_v):
            calls.append((off_duration_s, settle_s, nominal_v))
            return {
                "target_voltage_v": nominal_v,
                "measured_voltage_v": 12.0,
            }

    result = io_cases._power_cycle(FakePsu())

    assert calls == [(1.0, 1.2, 12.0)]
    assert result == {
        "target_voltage_v": 12.0,
        "measured_voltage_v": 12.0,
    }


def test_switch_input_write_uses_low_bit_value():
    class FakeDiagnostics:
        value = b"\x01"

        def write_did_fields(self, did, expected_length, fields):
            self.write = (did, expected_length, fields)
            mask, value = fields[0]
            updated = (self.value[0] & ~mask) | value
            self.value = bytes((updated,))
            return DidWriteResult(
                did=did,
                value=self.value,
                payload_length=1,
                did_echo=did,
            )

        def read_did(self, did):
            assert did == 0xF304
            return self.value

    diagnostics = FakeDiagnostics()

    write_result = write_switch_input_non_latchable(diagnostics)
    read_result = read_switch_input_mode(diagnostics)

    assert diagnostics.write == (0xF304, 1, {0: (0x01, 0x01)})
    assert write_result["raw write"] == "01"
    assert read_result["raw readback"] == "01"


def test_shared_io_fixture_preparation_runs_once(monkeypatch, tmp_path):
    preparation_calls = []

    def prepare(bridge, diagnostics, psu, profile, reporter):
        preparation_calls.append((bridge, diagnostics, psu, profile))

    monkeypatch.setattr(io_cases, "_prepare_fixture", prepare)
    fixture = io_cases.io_fixture_setup.__wrapped__
    bench = (object(), object(), object())
    state = {"status": "pending", "error": ""}
    session = SessionStepReporter(tmp_path, lambda _: None)
    request = SimpleNamespace(
        config=SimpleNamespace(_step_reporter=session),
        module=SimpleNamespace(__name__="io_tests"),
    )
    fixture(bench, "Extended", None, state, request)
    fixture(bench, "Extended", None, state, request)

    assert preparation_calls == [(bench[0], bench[1], bench[2], "Extended")]


@pytest.mark.parametrize("target_state", ["IgnitionOn", "Running"])
def test_active_transitions_pass_through_standby(
    monkeypatch, target_state
):
    system_variables = []

    class FakeBridge:
        def set_digital_output(self, channel, value):
            pass

        def set_system_variable(self, namespace, name, value):
            system_variables.append((namespace, name, value))

    class FakeDiagnostics:
        def __init__(self):
            self.state = io_cases._OPERATING_STATES[target_state][1]
            self.transitions = []

        def clear_pending_frames(self, message):
            assert message == "ECU_Status"

        def read_signal(self, message, signal, timeout_s):
            return self.state

        def write_operating_state(self, state_value):
            state = next(
                name
                for name, (value, _) in io_cases._OPERATING_STATES.items()
                if value == state_value
            )
            self.state = io_cases._OPERATING_STATES[state][1]
            self.transitions.append(state)
            return SimpleNamespace(did=0xF200, value=bytes((state_value,)))

        def wait_for_signal(self, message, signal, expected, timeout_s):
            assert self.state == expected
            return {signal: expected}

    monkeypatch.setattr(
        io_cases, "_set_service_mode_configuration", lambda *args: None
    )
    monkeypatch.setattr(io_cases.time, "sleep", lambda _: None)
    diagnostics = FakeDiagnostics()

    io_cases._set_operating_state(
        FakeBridge(), diagnostics, None, "Extended", target_state
    )

    assert diagnostics.transitions == ["Standby", target_state]
    if target_state == "Running":
        assert system_variables[-2:] == [
            ("SignalGen", "DriveFreq", 1000),
            ("ControlBus", "OperatingState", 3),
        ]


@pytest.mark.parametrize(
    ("action", "expected_choice"),
    [("activate", "EnableChannel"), ("deactivate", "DisableChannel")],
)
def test_io_command_uses_dbc_choice(action, expected_choice):
    database_path = (
        Path(__file__).parents[2]
        / "database"
        / "example_communication_matrix.dbc"
    )
    database = cantools.database.load_file(database_path, strict=False)

    class FakeBus:
        message: Message | None = None

        def send(self, message: Message) -> None:
            self.message = message

    bus = FakeBus()
    client = DiagnosticClient(
        VectorCanConfig(
            channel=0,
            dbc_path=str(database_path),
            allow_can_commands=True,
        )
    )
    client._database = database
    client._bus = bus
    client._client = object()
    cleared_messages = []
    client.clear_pending_frames = cleared_messages.append

    send_io_command(client, action)

    assert cleared_messages == ["IO_CommandAck"]
    assert bus.message is not None
    decoded = database.decode_message(
        bus.message.arbitration_id,
        bus.message.data,
        decode_choices=True,
    )
    assert bus.message.arbitration_id == 0x200
    assert decoded["CommandType"] == expected_choice


def test_generic_can_command_requires_explicit_opt_in():
    client = DiagnosticClient(VectorCanConfig(channel=0))

    with pytest.raises(RuntimeError, match="TEST_ALLOW_CAN_COMMANDS"):
        client.send_can_signal_values("Control_Command", {})
