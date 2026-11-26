"""Terminal and HTML/JSON reporting for explicit pytest Test Steps."""

from __future__ import annotations

import html
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable


def _display(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


class SessionStepReporter:
    def __init__(
        self,
        output_dir: Path,
        write_terminal_line: Callable[[str], None],
    ) -> None:
        self.output_dir = output_dir
        self._write_terminal_line = write_terminal_line
        self._cases: dict[str, dict[str, Any]] = {}
        self._module_metadata: dict[str, dict[str, str]] = {}
        started_at = datetime.now().astimezone()
        self._started_at = started_at.isoformat()
        self.report_timestamp = started_at.strftime("%Y%m%d_%H%M%S_%f")

    def bind_case(
        self,
        node_id: str,
        module_name: str,
        testcase_id: str,
        testcase_title: str,
        is_fixture: bool = False,
    ) -> CaseStepReporter:
        case = self._cases.setdefault(
            node_id,
            {
                "node_id": node_id,
                "module_name": module_name,
                "testcase_id": testcase_id,
                "testcase_title": testcase_title,
                "is_fixture": is_fixture,
                "outcome": "RUNNING",
                "error": "",
                "steps": [],
            },
        )
        return CaseStepReporter(self, case)

    def record_test_outcome(
        self, node_id: str, outcome: str, error: str = ""
    ) -> None:
        case = self._cases.get(node_id)
        if case is None:
            return
        outcome = outcome.upper()
        priority = {"RUNNING": 0, "PASSED": 1, "SKIPPED": 2, "FAILED": 3}
        if priority[outcome] >= priority[case["outcome"]]:
            case["outcome"] = outcome
        if error:
            case["error"] = error

    def discard_case(self, node_id: str) -> None:
        self._cases.pop(node_id, None)

    def set_case_trace(self, node_id: str, path: Path) -> None:
        self._cases[node_id]["can_trace"] = str(path)

    def has_failed_fixture(self) -> bool:
        return any(
            case.get("is_fixture") and case["outcome"] == "FAILED"
            for case in self._cases.values()
        )

    def _record_step(self, case: dict[str, Any], step: dict[str, Any]) -> None:
        case["steps"].append(step)

    def _write_line(self, text: str) -> None:
        self._write_terminal_line(text)

    def write_reports(
        self, exit_status: int
    ) -> dict[str, tuple[Path, Path]] | None:
        if not self._cases:
            return None

        finished_at = datetime.now().astimezone().isoformat()
        cases_by_module: dict[str, list[dict[str, Any]]] = {}
        for case in self._cases.values():
            module_name = case["module_name"]
            if not re.fullmatch(r"[A-Za-z0-9_-]+", module_name):
                raise ValueError(
                    f"Invalid module name for report folder: {module_name!r}"
                )
            cases_by_module.setdefault(module_name, []).append(case)

        report_paths = {}
        for module_name, cases in cases_by_module.items():
            cases.sort(key=lambda case: not case["is_fixture"])
            output_dir = self.output_dir / module_name / "reports"
            output_dir.mkdir(parents=True, exist_ok=True)
            stem = f"test_report_{self.report_timestamp}"
            json_path = output_dir / f"{stem}.json"
            html_path = output_dir / f"{stem}.html"
            report = {
                "started_at": self._started_at,
                "finished_at": finished_at,
                "pytest_exit_status": exit_status,
                "module_name": module_name,
                "module_metadata": self._module_metadata.get(module_name, {}),
                "test_cases": cases,
            }
            json_path.write_text(
                json.dumps(report, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            html_path.write_text(_render_html(report), encoding="utf-8")
            report_paths[module_name] = (html_path, json_path)
        return report_paths


class CaseStepReporter:
    def __init__(
        self,
        session_reporter: SessionStepReporter,
        case: dict[str, Any],
    ) -> None:
        self._session_reporter = session_reporter
        self._case = case
        self._continue_after_failure = True
        self._failures: list[str] = []

    def set_module_metadata(self, values: dict[str, str]) -> None:
        self._session_reporter._module_metadata.setdefault(
            self._case["module_name"], {}
        ).update(values)

    def set_continue_after_failure(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise TypeError("enabled must be bool")
        self._continue_after_failure = enabled

    def raise_if_failed(self) -> None:
        if self._failures:
            failures = "\n".join(f"- {failure}" for failure in self._failures)
            raise AssertionError(
                f"{len(self._failures)} Test Step(s) failed:\n{failures}"
            )

    def run_step(
        self,
        step_name: str,
        expected: Any,
        action: Callable[[], Any],
    ) -> Any:
        reporter = self._session_reporter
        prefix = (
            f"[{self._case['module_name']}][{self._case['testcase_id']}]"
        )
        reporter._write_line(f"{prefix} START: {step_name}")
        reporter._write_line(f"{prefix} Expected: {_display(expected)}")
        started = time.monotonic()

        try:
            observed = action()
        except Exception as exc:
            step = {
                "name": step_name,
                "expected": expected,
                "observed": f"{type(exc).__name__}: {exc}",
                "status": "FAILED",
                "duration_seconds": time.monotonic() - started,
                "timestamp": datetime.now().astimezone().isoformat(),
            }
            reporter._record_step(self._case, step)
            reporter._write_line(
                f"{prefix} FAILED: {step_name} — {step['observed']}"
            )
            if self._continue_after_failure:
                self._failures.append(
                    f"{step_name}: {step['observed']}"
                )
                return None
            raise

        step = {
            "name": step_name,
            "expected": expected,
            "observed": observed,
            "status": "PASSED",
            "duration_seconds": time.monotonic() - started,
            "timestamp": datetime.now().astimezone().isoformat(),
        }
        reporter._record_step(self._case, step)
        reporter._write_line(
            f"{prefix} PASSED: {step_name}; "
            f"Observed: {_display(observed)}"
        )
        return observed


def _render_html(report: dict[str, Any]) -> str:
    rows = []
    index_rows = []
    metadata = "".join(
        f"<p>{html.escape(label)}: {html.escape(value)}</p>"
        for label, value in report["module_metadata"].items()
    )
    for number, case in enumerate(report["test_cases"], start=1):
        anchor = f"case-{number}"
        heading = f'{case["testcase_id"]} — {case["testcase_title"]}'
        outcome = case["outcome"]
        index_rows.append(
            f'<tr><td><a href="#{anchor}">{html.escape(case["testcase_id"])}</a></td>'
            f'<td>{html.escape(case["testcase_title"])}</td>'
            f'<td class="result {html.escape(outcome.lower())}">'
            f'{html.escape(outcome)}</td></tr>'
        )
        trace = case.get("can_trace")
        trace_link = ""
        if trace:
            trace_name = html.escape(Path(trace).name, quote=True)
            trace_link = f'<br><a href="can_traces/{trace_name}">CAN trace</a>'
        rows.append(
            f'<tr id="{anchor}" class="case-heading"><th colspan="4">'
            + html.escape(heading)
            + trace_link
            + "</th></tr>"
        )
        steps = case["steps"] or [{}]
        for step in steps:
            status = case["outcome"] if not step else step["status"]
            cells = (
                step.get("name", "No Test Steps recorded"),
                step.get("expected", ""),
                step.get("observed", case["error"]),
            )
            rows.append(
                "<tr>"
                + "".join(
                    f"<td>{html.escape(_display(cell))}</td>" for cell in cells
                )
                + f'<td class="result {html.escape(status.lower())}">'
                + html.escape(status)
                + "</td>"
                + "</tr>"
            )
        if case["steps"] and case["outcome"] == "FAILED" and case["error"]:
            rows.append(
                "<tr><td>Test outcome</td><td>PASSED</td>"
                f"<td>{html.escape(case['error'])}</td>"
                '<td class="result failed">FAILED</td></tr>'
            )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pytest automation report</title>
<style>
body {{ font-family: Segoe UI, Arial, sans-serif; margin: 2rem; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ border: 1px solid #bbb; padding: .55rem; text-align: left;
vertical-align: top; white-space: pre-wrap; }}
th {{ background: #e8eef5; }}
tr:nth-child(even) {{ background: #f7f9fb; }}
.case-heading th {{ text-align: center; }}
.result.passed {{ background: #b7e1b0; }}
.result.failed {{ background: #f4b4b4; }}
.result.skipped {{ background: #ffe599; }}
.result.running {{ background: #e8eef5; }}
nav {{ margin-bottom: 2rem; }}
</style>
</head>
<body>
<h1>Pytest automation report</h1>
<p>Module: {html.escape(report["module_name"])}</p>
{metadata}
<p>Started: {html.escape(report["started_at"])}</p>
<p>Finished: {html.escape(report["finished_at"])}</p>
<p>Pytest exit status: {report["pytest_exit_status"]}</p>
<nav aria-label="Test case index">
<h2>Test case index</h2>
<table>
<thead><tr><th>Test Case ID</th><th>Title</th><th>Result</th></tr></thead>
<tbody>{''.join(index_rows)}</tbody>
</table>
</nav>
<h2>Test steps</h2>
<table>
<thead><tr><th>Test Step</th><th>Expected Output</th><th>Observed Output</th>
<th>Result</th></tr></thead>
<tbody>{''.join(rows)}</tbody>
</table>
</body>
</html>
"""
