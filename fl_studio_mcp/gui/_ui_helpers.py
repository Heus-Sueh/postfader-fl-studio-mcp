"""Shared PySide6 widget, worker, and diagnostic-rendering helpers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from .i18n import Language, tr, translate_diagnostic_code
from .workers import TaskWorker


if TYPE_CHECKING:
    from PySide6.QtWidgets import QComboBox, QWidget


CLIENT_STATE_PILL: dict[str, str] = {
    "current": "ok",
    "upgradeable_postfader": "warn",
    "conflict": "error",
    "invalid_json": "error",
    "missing_config": "accent",
    "not_registered": "accent",
    "cli_available": "accent",
    "not_installed": "neutral",
    "cli_unavailable": "neutral",
}

_LIVE_WORKERS: set[TaskWorker] = set()
_DETACH_HOOKS: dict[TaskWorker, Callable[[], None]] = {}


def set_style_property(widget: QWidget, name: str, value: str) -> None:
    """Set a dynamic QSS property and re-polish the widget immediately."""

    widget.setProperty(name, value)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def sync_language_combo(combo: QComboBox, language: Language) -> None:
    """Select ``language`` on ``combo`` without triggering change signals."""

    combo.blockSignals(True)
    idx = combo.findData(language)
    if idx >= 0:
        combo.setCurrentIndex(idx)
    combo.blockSignals(False)


def retranslate_language_combo(combo: QComboBox, language: Language) -> None:
    """Update localized labels for the language selector items."""

    combo.blockSignals(True)
    for index in range(combo.count()):
        code = combo.itemData(index)
        key = "common.lang_pt_br" if code == "pt-BR" else "common.lang_en"
        combo.setItemText(index, tr(key, language))
    combo.blockSignals(False)


def _safe_disconnect(signal: Any, slot: Callable[..., Any]) -> None:
    try:
        signal.disconnect(slot)
    except (RuntimeError, TypeError):
        pass


def start_tracked_worker(
    owner: QWidget,
    workers: set[TaskWorker],
    is_closing: Callable[[], bool],
    fn: Callable[[], Any],
    *,
    on_success: Callable[[Any], None],
    on_error: Callable[[str], None],
    on_finished: Callable[[], None] | None = None,
) -> TaskWorker:
    """Launch an unparented ``TaskWorker`` that survives window closure safely."""

    del owner
    worker = TaskWorker(fn, parent=None)
    workers.add(worker)
    _LIVE_WORKERS.add(worker)
    state = {"detached": False}

    def _handle_success(result: Any) -> None:
        if state["detached"] or is_closing():
            return
        on_success(result)

    def _handle_error(message: str) -> None:
        if state["detached"] or is_closing():
            return
        on_error(message)

    def _handle_owner_finished() -> None:
        workers.discard(worker)
        if state["detached"] or is_closing():
            return
        if on_finished is not None:
            on_finished()

    def _handle_global_finished() -> None:
        workers.discard(worker)
        _LIVE_WORKERS.discard(worker)
        _DETACH_HOOKS.pop(worker, None)
        delete_later = getattr(worker, "deleteLater", None)
        if callable(delete_later):
            delete_later()

    def _detach() -> None:
        state["detached"] = True
        _safe_disconnect(worker.succeeded, _handle_success)
        _safe_disconnect(worker.failed, _handle_error)
        _safe_disconnect(worker.finished, _handle_owner_finished)

    _DETACH_HOOKS[worker] = _detach
    worker.succeeded.connect(_handle_success)
    worker.failed.connect(_handle_error)
    worker.finished.connect(_handle_owner_finished)
    worker.finished.connect(_handle_global_finished)
    worker.start()
    return worker


def detach_tracked_workers(workers: set[TaskWorker]) -> None:
    """Disconnect owner callbacks while allowing active workers to finish safely."""

    for worker in list(workers):
        detach = _DETACH_HOOKS.pop(worker, None)
        if detach is not None:
            detach()
        workers.discard(worker)


def wait_for_live_workers(timeout_ms: int = 12000) -> None:
    """Wait at process exit for any detached background workers to finish."""

    for worker in list(_LIVE_WORKERS):
        if worker.isRunning():
            worker.wait(timeout_ms)
        _LIVE_WORKERS.discard(worker)
        _DETACH_HOOKS.pop(worker, None)


def evaluate_doctor_report(
    report: Mapping[str, object],
    language: Language,
) -> tuple[str, str, str]:
    """Classify doctor output into ``(pill_kind, status_summary, detail_text)``."""

    overall = report.get("overall")
    live = report.get("live")
    is_connected = isinstance(live, Mapping) and live.get("status") == "connected"
    writes_safe = (
        isinstance(live, Mapping)
        and live.get("verified_writes_enabled") is not True
        and live.get("read_only_bridge") is not False
    )
    if (
        overall == "pass"
        and is_connected
        and isinstance(live, Mapping)
        and live.get("bridge_mode") == "read_only"
        and writes_safe
    ):
        return (
            "ok",
            tr("wizard.step5.connected_readonly", language),
            "",
        )

    if overall == "partial":
        partial = tr("dashboard.card.doctor_partial", language)
        return ("warn", partial, partial)

    if is_connected and not writes_safe:
        return (
            "error",
            tr("wizard.step5.test_failed", language),
            tr("wizard.step5.write_mode_warning", language),
        )

    failures = report.get("failures")
    if isinstance(failures, list) and failures:
        first = failures[0]
        if isinstance(first, Mapping):
            code = str(first.get("code", ""))
            fallback = str(first.get("action") or first.get("message") or "")
            return (
                "error",
                tr("wizard.step5.test_failed", language),
                translate_diagnostic_code(code, fallback, language),
            )

    failed_text = tr("wizard.step5.test_failed", language)
    return ("error", failed_text, failed_text)
