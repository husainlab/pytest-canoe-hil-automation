import json
import re

import pytest

from test_support.reporting import SessionStepReporter


def test_step_report_writes_expected_and_observed_outputs(tmp_path):
    terminal_lines = []
    reporter = SessionStepReporter(tmp_path, terminal_lines.append)
    case = reporter.bind_case(
        node_id="tests/test_example.py::test_case",
        module_name="Example_Module",
        testcase_id="IOC-01",
        testcase_title="Example test",
    )

    observed = case.run_step(
        "Verify operating state",
        expected={"OperatingState": "IgnitionOn"},
        action=lambda: {"OperatingState": "IgnitionOn"},
    )
    reporter.record_test_outcome(
        "tests/test_example.py::test_case", "passed"
    )
    report_paths = reporter.write_reports(exit_status=0)
    assert report_paths is not None
    html_path, json_path = report_paths["Example_Module"]

    report = json.loads(json_path.read_text(encoding="utf-8"))
    test_case = report["test_cases"][0]
    step = test_case["steps"][0]
    assert observed == {"OperatingState": "IgnitionOn"}
    assert test_case["module_name"] == "Example_Module"
    assert test_case["testcase_id"] == "IOC-01"
    assert step["expected"] == {"OperatingState": "IgnitionOn"}
    assert step["observed"] == observed
    assert step["status"] == "PASSED"
    assert "Example_Module" in html_path.read_text(encoding="utf-8")
    assert any("Observed:" in line for line in terminal_lines)


def test_html_groups_cases_and_places_result_after_observed(tmp_path):
    reporter = SessionStepReporter(tmp_path, lambda _: None)
    case = reporter.bind_case("case", "Example_Module", "TC-1", "Check <CAN>")
    case.set_module_metadata({"ECU software version": "SW_V1.0.0", "Build ID": "202601"})
    case.run_step("Pass", "expected", lambda: "observed")
    case.run_step("Fail", "expected", lambda: 1 / 0)
    reporter.record_test_outcome("case", "failed")

    report_paths = reporter.write_reports(exit_status=1)
    assert report_paths is not None
    html_path, _ = report_paths["Example_Module"]
    rendered = html_path.read_text(encoding="utf-8")
    assert 'colspan="4">TC-1 — Check &lt;CAN&gt;' in rendered
    assert "<p>Module: Example_Module</p>" in rendered
    assert "<p>ECU software version: SW_V1.0.0</p>" in rendered
    assert "<p>Build ID: 202601</p>" in rendered
    assert "<th>Observed Output</th>\n<th>Result</th>" in rendered
    assert "<th>Test Case</th>" not in rendered
    assert 'class="result passed">PASSED' in rendered
    assert 'class="result failed">FAILED' in rendered


def test_step_report_continues_after_failure_and_fails_case_at_end(tmp_path):
    reporter = SessionStepReporter(tmp_path, lambda _: None)
    case = reporter.bind_case("case", "Example_Module", "TC-1", "Example")
    remaining_step_ran = False

    def fail_action():
        raise RuntimeError("CAN response timed out")

    assert case.run_step("Read CAN signal", "Enabled", fail_action) is None

    def run_remaining_step():
        nonlocal remaining_step_ran
        remaining_step_ran = True
        return "completed"

    assert (
        case.run_step("Continue with cleanup", "completed", run_remaining_step)
        == "completed"
    )
    assert remaining_step_ran is True
    with pytest.raises(AssertionError, match="CAN response timed out"):
        case.raise_if_failed()

    reporter.record_test_outcome("case", "failed", "CAN response timed out")
    report_paths = reporter.write_reports(exit_status=1)
    assert report_paths is not None
    _, json_path = report_paths["Example_Module"]
    steps = json.loads(json_path.read_text(encoding="utf-8"))[
        "test_cases"
    ][0]["steps"]
    step = steps[0]
    assert step["status"] == "FAILED"
    assert step["expected"] == "Enabled"
    assert step["observed"] == "RuntimeError: CAN response timed out"
    assert len(steps) == 2


def test_html_shows_case_failure_after_passed_steps(tmp_path):
    reporter = SessionStepReporter(tmp_path, lambda _: None)
    case = reporter.bind_case("case", "Example_Module", "TC-1", "Example")
    case.run_step("Passed step", "ok", lambda: "ok")
    reporter.record_test_outcome("case", "failed", "teardown failed")

    paths = reporter.write_reports(exit_status=1)
    assert paths is not None
    html = paths["Example_Module"][0].read_text(encoding="utf-8")
    assert "<td>Test outcome</td>" in html
    assert "<td>teardown failed</td>" in html
    assert 'class="result failed">FAILED' in html


def test_shared_fixture_step_failure_is_not_deferred(tmp_path):
    reporter = SessionStepReporter(tmp_path, lambda _: None)
    case = reporter.bind_case("fixture", "Example_Module", "FIXTURE", "Setup")
    case.set_continue_after_failure(False)

    def fail_action():
        raise RuntimeError("DID write rejected")

    with pytest.raises(RuntimeError, match="DID write rejected"):
        case.run_step("Write DID", "accepted", fail_action)

    case.raise_if_failed()


def test_setup_failure_is_not_overwritten_by_following_skip(tmp_path):
    reporter = SessionStepReporter(tmp_path, lambda _: None)
    reporter.bind_case("case", "Example_Module", "TC-1", "Example")
    reporter.record_test_outcome("case", "failed", "fixture setup failed")
    reporter.record_test_outcome("case", "skipped")

    report_paths = reporter.write_reports(exit_status=1)
    assert report_paths is not None
    _, json_path = report_paths["Example_Module"]
    case = json.loads(json_path.read_text(encoding="utf-8"))["test_cases"][0]
    assert case["outcome"] == "FAILED"
    assert case["error"] == "fixture setup failed"


def test_reports_are_written_under_each_module_folder(tmp_path):
    reporter = SessionStepReporter(tmp_path, lambda _: None)
    reporter.bind_case("example", "Example_Module", "TC-100", "Example case")
    reporter.bind_case("ecu", "ECU", "CASE-1", "ECU case")

    report_paths = reporter.write_reports(exit_status=0)

    assert report_paths is not None
    for module_name, (html_path, json_path) in report_paths.items():
        assert html_path.parent == tmp_path / module_name / "reports"
        assert json_path.parent == html_path.parent
    assert len({paths[0].stem for paths in report_paths.values()}) == 1


def test_html_index_links_all_results_to_unique_case_sections_before_fixture(tmp_path):
    reporter = SessionStepReporter(tmp_path, lambda _: None)
    reporter.bind_case("pass", "Example_Module", "TC-1", "Pass <CAN>")
    failed = reporter.bind_case("fail", "Example_Module", "TC-1", "Failed & repeated ID")
    failed.run_step("Passed step", "ok", lambda: "ok")
    reporter.bind_case("skip", "Example_Module", "TC-3", "Skipped case")
    reporter.bind_case(
        "fixture", "Example_Module", "Fixture preparation", "Setup", is_fixture=True
    )
    for node, outcome in (
        ("pass", "passed"), ("fail", "failed"), ("skip", "skipped"), ("fixture", "passed")
    ):
        reporter.record_test_outcome(node, outcome)

    paths = reporter.write_reports(1)
    assert paths is not None
    rendered = paths["Example_Module"][0].read_text(encoding="utf-8")
    index = rendered.split('<nav aria-label="Test case index">', 1)[1].split(
        "</nav>", 1
    )[0]
    targets = re.findall(r'href="#([^"]+)"', index)
    sections = re.findall(r'<tr id="([^"]+)" class="case-heading">', rendered)
    assert len(targets) == 4
    assert targets == sections
    assert len(set(targets)) == 4
    assert rendered.index("</nav>") < rendered.index(f'<tr id="{sections[0]}"')
    assert "Fixture preparation" in index
    assert "Pass &lt;CAN&gt;" in index
    assert "Failed &amp; repeated ID" in index
    assert re.findall(r'class="result [^"]+">([^<]+)</td>', index) == [
        "PASSED", "PASSED", "FAILED", "SKIPPED"
    ]
