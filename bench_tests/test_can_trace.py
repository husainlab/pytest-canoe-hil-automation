import json
import uuid
from types import SimpleNamespace

import can
import pytest

from test_support.can_trace import CanTrace
from test_support.diagnostics import DiagnosticClient, VectorCanConfig
from test_support.reporting import SessionStepReporter


@pytest.mark.parametrize("keep", [True, False])
def test_trace_records_received_and_transmitted_frames(tmp_path, keep):
    channel = uuid.uuid4().hex
    bus = can.Bus(interface="virtual", channel=channel, receive_own_messages=True)
    peer = can.Bus(interface="virtual", channel=channel)
    notifier = can.Notifier(bus, [])
    trace = CanTrace(notifier, tmp_path / "trace.asc")
    received = can.BufferedReader()
    notifier.add_listener(received)
    try:
        bus.send(can.Message(arbitration_id=0x300, data=b"\x01", is_extended_id=False))
        peer.send(can.Message(arbitration_id=0x301, data=b"\x02", is_extended_id=False))
        assert received.get_message(timeout=2) is not None
        assert received.get_message(timeout=2) is not None
        trace.finish(keep=keep)
        if keep:
            with can.ASCReader(trace.path) as reader:
                frames = list(reader)
            assert {(m.arbitration_id, m.is_rx, bytes(m.data)) for m in frames} == {
                (0x300, False, b"\x01"),
                (0x301, True, b"\x02"),
            }
        else:
            assert not trace.path.exists()
    finally:
        notifier.stop()
        peer.shutdown()
        bus.shutdown()


def test_case_and_fixture_trace_names_match_report_timestamp(tmp_path, request):
    reporter = SessionStepReporter(tmp_path, lambda _: None)
    reporter.bind_case("case", "Example_Module", "TC-1", "Failed case")
    reporter.record_test_outcome("case", "failed", "verification failed")
    config = SimpleNamespace(_step_reporter=reporter)
    marker = pytest.mark.report_case(
        module="Example_Module", testcase_id="TC-1", title="Failed case"
    ).mark
    item = SimpleNamespace(
        config=config, get_closest_marker=lambda name: marker
    )
    bus = can.Bus(interface="virtual", channel=uuid.uuid4().hex)
    notifier = can.Notifier(bus, [])
    diagnostics = DiagnosticClient(VectorCanConfig(channel=0))
    diagnostics._notifier = notifier
    try:
        request.config._begin_case_trace(item, diagnostics)
        request.config._begin_fixture_trace(config, diagnostics, "Example_Module")
        trace = item._can_trace
        fixture_trace = config._fixture_can_trace
        trace.finish(keep=True)
        fixture_trace.finish(keep=True)
        duplicate_item = SimpleNamespace(
            config=config, get_closest_marker=lambda name: marker
        )
        request.config._begin_case_trace(duplicate_item, diagnostics)
        duplicate_trace = duplicate_item._can_trace
        duplicate_trace.finish(keep=True)
        reporter.set_case_trace("case", trace.path)
        paths = reporter.write_reports(1)
        assert paths is not None
        html_path, json_path = paths["Example_Module"]
        timestamp = html_path.stem.removeprefix("test_report_")
        assert json_path.stem == html_path.stem
        assert trace.path.name == f"TC-1_{timestamp}.asc"
        assert fixture_trace.path.name == f"fixture_preparation_{timestamp}.asc"
        assert duplicate_trace.path.name == f"TC-1_2_{timestamp}.asc"
        assert trace.path.is_file()
        assert fixture_trace.path.is_file()
        assert duplicate_trace.path.is_file()
        report = json.loads(json_path.read_text(encoding="utf-8"))
        assert report["test_cases"][0]["can_trace"] == str(trace.path)
        assert f'href="can_traces/{trace.path.name}"' in html_path.read_text(
            encoding="utf-8"
        )
    finally:
        notifier.stop()
        bus.shutdown()
