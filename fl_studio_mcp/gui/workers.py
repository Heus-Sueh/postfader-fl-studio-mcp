"""QThread background worker wrappers for non-blocking GUI tasks."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def _import_qt_core() -> tuple[type[Any], Any]:
    from PySide6.QtCore import QThread, Signal

    return QThread, Signal


try:
    _QThread, _Signal = _import_qt_core()
except ImportError:
    _QThread = None
    _Signal = None


if _QThread is not None and _Signal is not None:

    class TaskWorker(_QThread):  # type: ignore[misc, valid-type]
        """Execute a zero-argument callable on a background QThread."""

        succeeded = _Signal(object)
        failed = _Signal(str)

        def __init__(
            self,
            fn: Callable[[], Any],
            parent: Any | None = None,
        ) -> None:
            super().__init__(parent)
            self._fn = fn

        def run(self) -> None:
            try:
                result = self._fn()
            except Exception as exc:
                message = str(exc).strip() or exc.__class__.__name__
                self.failed.emit(message)
                return
            self.succeeded.emit(result)

else:

    class TaskWorker:  # type: ignore[no-redef]
        """Placeholder raised when PySide6 is not installed."""

        def __init__(
            self,
            fn: Callable[[], Any],
            parent: Any | None = None,
        ) -> None:
            del fn, parent
            raise RuntimeError(
                "PySide6 is required to use TaskWorker; install with "
                "`pip install 'postfader-fl-studio-mcp[gui]'`."
            )
