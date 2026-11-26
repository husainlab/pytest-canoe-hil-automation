import os
import re
import shutil
from pathlib import Path

import pytest

from test_support.reporting import SessionStepReporter


_CACHE_DIRECTORIES = frozenset({".pytest_cache", "__pycache__"})
_EXCLUDED_DIRECTORIES = frozenset({".git", "venv", ".venv"})


def _clear_cache_directories(root: Path):
    for current_path, directories, _ in os.walk(root):
        directories[:] = [
            name for name in directories if name not in _EXCLUDED_DIRECTORIES
        ]
        for name in tuple(directories):
            if name in _CACHE_DIRECTORIES:
                shutil.rmtree(Path(current_path) / name)
                directories.remove(name)


def _report_case_metadata(item):
    if getattr(item, "_fixture_preparation_failed", False):
        return None
    marker = item.get_closest_marker("report_case")
    if marker is None:
        return None
    required = ("module", "testcase_id", "title")
    missing = [key for key in required if key not in marker.kwargs]
    if missing:
        raise ValueError(
            "report_case marker is missing required fields: "
            + ", ".join(missing)
        )
    return marker.kwargs


def pytest_configure(config):
    configured_dir = os.environ.get("TEST_REPORT_DIR")
    output_dir = (
        Path(configured_dir)
        if configured_dir
        else Path(config.rootpath)
    )

    def write_terminal_line(message):
        terminal = config.pluginmanager.get_plugin("terminalreporter")
        if terminal is None:
            print(message)
        else:
            terminal.write_line(message)

    config._step_reporter = SessionStepReporter(
        output_dir=output_dir,
        write_terminal_line=write_terminal_line,
    )
    config._active_can_diagnostics = None
    config._current_can_trace_item = None
    config._fixture_can_trace = None
    config._failed_fixture_trace_path = None
    config._begin_case_trace = _begin_case_trace
    config._begin_fixture_trace = _begin_fixture_trace


def _trace_path(config, module_name, label):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", module_name):
        raise ValueError(f"Invalid module name for trace folder: {module_name!r}")
    safe_label = re.sub(r"[^A-Za-z0-9_-]+", "_", label).strip("_")
    if not safe_label:
        raise ValueError("CAN trace label must contain letters or digits")
    trace_dir = (
        config._step_reporter.output_dir / module_name / "reports" / "can_traces"
    )
    timestamp = config._step_reporter.report_timestamp
    path = trace_dir / f"{safe_label}_{timestamp}.asc"
    number = 2
    while path.exists():
        path = trace_dir / f"{safe_label}_{number}_{timestamp}.asc"
        number += 1
    return path


def _begin_case_trace(item, diagnostics):
    metadata = _report_case_metadata(item)
    if metadata is None or hasattr(item, "_can_trace"):
        return
    path = _trace_path(item.config, metadata["module"], metadata["testcase_id"])
    item._can_trace = diagnostics.start_can_trace(path)


def _begin_fixture_trace(config, diagnostics, module_name):
    path = _trace_path(config, module_name, "fixture_preparation")
    config._fixture_can_trace = diagnostics.start_can_trace(path)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    config = item.config
    config._current_can_trace_item = item
    if config._active_can_diagnostics is not None:
        _begin_case_trace(item, config._active_can_diagnostics)


@pytest.fixture
def step_reporter(request):
    metadata = _report_case_metadata(request.node)
    if metadata is None:
        pytest.fail(
            "step_reporter requires @pytest.mark.report_case metadata.",
            pytrace=False,
        )
    reporter = request.config._step_reporter.bind_case(
        node_id=request.node.nodeid,
        module_name=metadata["module"],
        testcase_id=metadata["testcase_id"],
        testcase_title=metadata["title"],
    )
    yield reporter
    reporter.raise_if_failed()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when not in ("setup", "call", "teardown"):
        return

    if report.failed:
        item._can_trace_failed = True
    if report.when == "teardown" and hasattr(item, "_can_trace"):
        trace = item._can_trace
        failed = getattr(item, "_can_trace_failed", False)
        trace.finish(keep=failed)
        if failed and not getattr(item, "_fixture_preparation_failed", False):
            item.config._step_reporter.set_case_trace(item.nodeid, trace.path)

    metadata = _report_case_metadata(item)
    if metadata is None:
        return
    if report.when in ("setup", "teardown") and report.outcome == "passed":
        return

    reporter = item.config._step_reporter
    reporter.bind_case(
        node_id=item.nodeid,
        module_name=metadata["module"],
        testcase_id=metadata["testcase_id"],
        testcase_title=metadata["title"],
    )
    error = str(report.longrepr) if report.failed else ""
    reporter.record_test_outcome(item.nodeid, report.outcome, error)


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item, nextitem):
    _clear_cache_directories(Path(item.config.rootpath))


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    reporter = session.config._step_reporter
    if reporter.has_failed_fixture() and session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
    paths = reporter.write_reports(int(session.exitstatus))
    if paths is not None:
        terminal = session.config.pluginmanager.get_plugin("terminalreporter")
        if terminal is not None:
            for module_name, (html_path, json_path) in paths.items():
                terminal.write_line(f"{module_name} HTML report: {html_path}")
                terminal.write_line(f"{module_name} JSON report: {json_path}")
    _clear_cache_directories(Path(session.config.rootpath))
