"""Logging adapter for the asynchronous CANoe CAPL bridge client."""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

from test_support.tcp_client import (
    BridgeClient as _BridgeClient,
    BridgeError,
    BridgeProtocolError,
    BridgeRejected,
    BridgeTimeout,
    BridgeUnavailable,
    IoSnapshot,
)


_log_file = None
_log_lock = threading.Lock()


def setup_logging(log_dir: str | None = None) -> Path:
    """Initialize logging to a timestamped file and the console."""
    global _log_file

    if _log_file is not None:
        close_logging()

    directory = (
        Path(log_dir)
        if log_dir is not None
        else Path(__file__).resolve().parents[1] / "bench_tests" / "logs"
    )
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / f"hil_bridge_{datetime.now():%Y%m%d_%H%M%S}.log"
    with _log_lock:
        _log_file = log_path.open("w", buffering=1, encoding="utf-8")
    return log_path


def close_logging() -> None:
    """Close the active log file, if any."""
    global _log_file

    with _log_lock:
        if _log_file is not None:
            _log_file.close()
            _log_file = None


def log_message(message: str, level: str = "INFO") -> None:
    """Write one timestamped message to the console and active log file."""
    timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
    formatted = f"[{timestamp}] [{level}] {message}"
    print(formatted)
    with _log_lock:
        if _log_file is not None:
            _log_file.write(formatted + "\n")


class BridgeClient(_BridgeClient):
    """Bridge client that logs commands, pushed snapshots, and CAPL errors."""

    def _request(self, command: str) -> str:
        try:
            response = super()._request(command)
        except BridgeError as exc:
            log_message(f"REQUEST {command!r} failed: {exc}", "ERROR")
            raise
        log_message(f"REQUEST {command!r} -> {response}")
        return response

    def read_io_snapshot(self) -> IoSnapshot:
        try:
            snapshot = super().read_io_snapshot()
        except BridgeError as exc:
            log_message(f"CANoe stream error: {exc}", "ERROR")
            raise
        log_message(
            f"SNAPSHOT seq={snapshot.sequence} values={len(snapshot.values)}"
        )
        for name, value in snapshot.values.items():
            log_message(f"  {name}={value}")
        return snapshot

    def monitor_io(
        self,
        callback: Callable[[IoSnapshot], None],
        stop_event: threading.Event,
        interval_s: float = 0.1,
    ) -> None:
        def log_snapshot(snapshot: IoSnapshot) -> None:
            log_message(
                f"SNAPSHOT seq={snapshot.sequence} values={len(snapshot.values)}"
            )
            callback(snapshot)

        try:
            super().monitor_io(log_snapshot, stop_event, interval_s)
        except BridgeError as exc:
            log_message(f"CANoe stream error: {exc}", "ERROR")
            raise


__all__ = [
    "BridgeClient",
    "BridgeError",
    "BridgeProtocolError",
    "BridgeRejected",
    "BridgeTimeout",
    "BridgeUnavailable",
    "IoSnapshot",
    "close_logging",
    "log_message",
    "setup_logging",
]
