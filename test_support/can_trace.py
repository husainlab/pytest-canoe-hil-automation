"""CANoe-compatible ASC capture attached to a python-can notifier."""

from __future__ import annotations

import threading
from pathlib import Path

import can


class CanTrace:
    def __init__(self, notifier, path: Path) -> None:
        self.path = path
        self._notifier = notifier
        self._lock = threading.Lock()
        self._writer = can.ASCWriter(path)
        self._stopped = False
        try:
            notifier.add_listener(self)
        except BaseException:
            self._writer.stop()
            raise

    def __call__(self, message) -> None:
        with self._lock:
            if not self._stopped:
                self._writer.on_message_received(message)

    def stop(self) -> None:
        with self._lock:
            if not self._stopped:
                self._writer.stop()
                self._stopped = True

    def finish(self, keep: bool) -> None:
        if self in self._notifier.listeners:
            self._notifier.remove_listener(self)
        self.stop()
        if self._notifier.exception is not None:
            raise RuntimeError("CAN notifier failed during trace capture") from self._notifier.exception
        if not keep:
            self.path.unlink()
