"""PySide6 Maintenance Center dashboard and AI client management dialog."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..client_config import configuration_facts, render_codex_add_command
from ..client_registry import ClientMutationResult, ClientRegistrationPlan
from ._ui_helpers import (
    CLIENT_STATE_PILL,
    detach_tracked_workers,
    evaluate_doctor_report,
    retranslate_language_combo,
    set_style_property,
    start_tracked_worker,
    sync_language_combo,
)
from .controller import (
    DashboardSnapshot,
    GuiController,
    UpdateCheckResult,
    sanitize_diagnostic_report,
)
from .i18n import Language, save_language_preference, tr
from .workers import TaskWorker


try:
    from PySide6.QtCore import QUrl, Signal
    from PySide6.QtGui import QCloseEvent, QDesktopServices
    from PySide6.QtWidgets import (
        QApplication,
        QComboBox,
        QDialog,
        QFileDialog,
        QFrame,
        QGridLayout,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMainWindow,
        QPushButton,
        QScrollArea,
        QVBoxLayout,
        QWidget,
    )

    _HAS_PYSIDE6 = True
except ImportError:  # pragma: no cover - optional GUI extra
    _HAS_PYSIDE6 = False

    def Signal(*_args: Any, **_kwargs: Any) -> Any:  # type: ignore[misc]
        return None

    class QDialog:  # type: ignore[no-redef]
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError(
                "PySide6 is required to open ClientsManagerDialog; install with "
                "`pip install 'postfader-fl-studio-mcp[gui]'`."
            )

    class QMainWindow:  # type: ignore[no-redef]
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError(
                "PySide6 is required to open DashboardWindow; install with "
                "`pip install 'postfader-fl-studio-mcp[gui]'`."
            )

    QApplication = QCloseEvent = QComboBox = QDesktopServices = Any  # type: ignore[assignment]
    QFileDialog = QFrame = QGridLayout = QHBoxLayout = Any  # type: ignore[assignment]
    QLabel = QLineEdit = QPushButton = QScrollArea = Any  # type: ignore[assignment]
    QUrl = QVBoxLayout = QWidget = Any  # type: ignore[assignment]


def _preferred_midi_port(controller: GuiController, snapshot: DashboardSnapshot) -> str:
    return controller.preferred_midi_port(snapshot)


def _powershell_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


class ClientsManagerDialog(QDialog):
    """Modal dialog for connecting, updating, and disconnecting AI clients."""

    def __init__(
        self,
        controller: GuiController,
        snapshot: DashboardSnapshot,
        *,
        language: Language = "pt-BR",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._snapshot = snapshot
        self._language: Language = language
        self._workers: set[TaskWorker] = set()
        self._closing = False
        self._mutating = False
        self._plans: tuple[ClientRegistrationPlan, ...] = snapshot.clients
        self._status_text = ""

        self.setModal(True)
        self.setMinimumSize(720, 540)
        self._build_ui()
        self._populate_midi_ports()
        self._refresh_plans()
        self._retranslate_ui()

    def has_running_workers(self) -> bool:
        return bool(self._workers) or any(w.isRunning() for w in self._workers)

    def _start_worker(
        self,
        fn: Callable[[], Any],
        *,
        on_success: Callable[[Any], None],
        on_error: Callable[[str], None],
        on_finished: Callable[[], None] | None = None,
    ) -> TaskWorker:
        return start_tracked_worker(
            self,
            self._workers,
            lambda: self._closing,
            fn,
            on_success=on_success,
            on_error=on_error,
            on_finished=on_finished,
        )

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        self.desc_label = QLabel(self)
        self.desc_label.setProperty("role", "muted")
        self.desc_label.setWordWrap(True)
        layout.addWidget(self.desc_label)

        port_row = QHBoxLayout()
        self.midi_label = QLabel(self)
        self.midi_combo = QComboBox(self)
        self.midi_combo.currentTextChanged.connect(lambda _t: self._refresh_plans())
        port_row.addWidget(self.midi_label)
        port_row.addWidget(self.midi_combo, 1)
        layout.addLayout(port_row)

        self.no_midi_label = QLabel(self)
        self.no_midi_label.setProperty("role", "muted")
        self.no_midi_label.setWordWrap(True)
        layout.addWidget(self.no_midi_label)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        self.rows_host = QWidget(scroll)
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(8)
        scroll.setWidget(self.rows_host)
        layout.addWidget(scroll, 1)

        self.cli_card = QFrame(self)
        self.cli_card.setProperty("card", "true")
        cli_layout = QVBoxLayout(self.cli_card)
        cli_layout.setContentsMargins(14, 12, 14, 12)
        cli_layout.setSpacing(6)
        self.cli_section_label = QLabel(self.cli_card)
        self.cli_section_label.setProperty("role", "heading")
        cli_layout.addWidget(self.cli_section_label)

        self._cli_rows: list[tuple[QLabel, QLineEdit, QPushButton, str]] = []
        for attr in ("codex_add", "codex_remove", "claude_add", "claude_remove"):
            lbl = QLabel(self.cli_card)
            lbl.setProperty("role", "muted")
            row = QHBoxLayout()
            edit = QLineEdit(self.cli_card)
            edit.setReadOnly(True)
            btn = QPushButton(self.cli_card)
            btn.clicked.connect(
                lambda _checked=False, e=edit: self._copy_text(e.text())
            )
            row.addWidget(edit, 1)
            row.addWidget(btn)
            cli_layout.addWidget(lbl)
            cli_layout.addLayout(row)
            self._cli_rows.append((lbl, edit, btn, attr))
        layout.addWidget(self.cli_card)

        self.status_label = QLabel(self)
        self.status_label.setProperty("role", "muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.close_button = QPushButton(self)
        self.close_button.clicked.connect(self.accept)
        footer.addWidget(self.close_button)
        layout.addLayout(footer)

    def _populate_midi_ports(self) -> None:
        preferred = _preferred_midi_port(self._controller, self._snapshot)
        self.midi_combo.blockSignals(True)
        self.midi_combo.clear()
        for choice in self._snapshot.midi_choices:
            self.midi_combo.addItem(choice)
        if preferred and preferred in self._snapshot.midi_choices:
            self.midi_combo.setCurrentText(preferred)
        self.midi_combo.blockSignals(False)
        has_ports = bool(self._snapshot.midi_choices)
        self.midi_combo.setVisible(has_ports)
        self.midi_label.setVisible(has_ports)
        self.no_midi_label.setVisible(not has_ports)

    def _selected_port(self) -> str:
        return self.midi_combo.currentText().strip()

    def _resolved_facts(self):
        port = self._selected_port()
        if port:
            return self._controller.build_facts(
                user_data_dir=self._snapshot.user_data_dir,
                midi_port=port,
            )
        return configuration_facts(
            repository_root=self._controller.repository_root,
            interpreter=self._controller.interpreter,
            user_data_dir=self._snapshot.user_data_dir,
            transport="automatic",
            server_name="fl-studio",
            platform_name=self._controller.platform_name,
        )

    def _refresh_plans(self) -> None:
        port = self._selected_port()
        if port:
            try:
                self._plans = self._controller.plan_clients(
                    user_data_dir=self._snapshot.user_data_dir,
                    midi_port=port,
                )
            except Exception:
                self._snapshot = self._controller.inspect_dashboard(
                    user_data_dir=self._snapshot.user_data_dir,
                )
                self._plans = self._snapshot.clients
        else:
            self._snapshot = self._controller.inspect_dashboard(
                user_data_dir=self._snapshot.user_data_dir,
            )
            self._plans = self._snapshot.clients
        self._render_client_rows()
        self._render_cli_commands()

    def _render_cli_commands(self) -> None:
        try:
            facts = self._resolved_facts()
            codex_add = render_codex_add_command(facts).strip()
            claude_payload = json.dumps(
                {
                    "command": os.fspath(facts.interpreter),
                    "args": ["-m", "fl_studio_mcp.mcp_server"],
                    "cwd": os.fspath(facts.repository_root),
                    "env": dict(facts.environment),
                },
                sort_keys=True,
            )
            claude_add = (
                f"claude mcp add-json --scope user {facts.server_name} "
                f"{_powershell_single_quote(claude_payload)}"
            )
        except Exception:
            codex_add = ""
            claude_add = ""
        commands = {
            "codex_add": codex_add,
            "codex_remove": "codex mcp remove fl-studio",
            "claude_add": claude_add,
            "claude_remove": "claude mcp remove --scope user fl-studio",
        }
        for _lbl, edit, _btn, attr in self._cli_rows:
            edit.setText(commands[attr])

    def _render_client_rows(self) -> None:
        lang = self._language
        self.midi_combo.setEnabled(not self._mutating)
        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()

        port = self._selected_port()
        for plan in self._plans:
            card = QFrame(self.rows_host)
            card.setProperty("card", "true")
            card_layout = QHBoxLayout(card)
            card_layout.setContentsMargins(14, 10, 14, 10)
            card_layout.setSpacing(10)

            info_col = QVBoxLayout()
            info_col.setSpacing(2)
            name_row = QHBoxLayout()
            name_label = QLabel(plan.target.display_name, card)
            pill = QLabel(tr(f"client.state.{plan.state}", lang), card)
            set_style_property(
                pill, "pill", CLIENT_STATE_PILL.get(plan.state, "neutral")
            )
            name_row.addWidget(name_label)
            name_row.addWidget(pill)
            name_row.addStretch(1)
            info_col.addLayout(name_row)

            detail_parts: list[str] = []
            if plan.target.config_path is not None:
                detail_parts.append(os.fspath(plan.target.config_path))
            elif plan.target.cli_path is not None:
                detail_parts.append(plan.target.cli_path)
            if plan.reason:
                detail_parts.append(plan.reason)
            if detail_parts:
                detail = QLabel(" — ".join(detail_parts), card)
                detail.setProperty("role", "muted")
                detail.setWordWrap(True)
                info_col.addWidget(detail)
            card_layout.addLayout(info_col, 1)

            client_id = plan.target.client_id
            if plan.action in ("create", "add"):
                connect_btn = QPushButton(
                    tr("dashboard.clients_dialog.connect", lang), card
                )
                connect_btn.setProperty("primary", "true")
                connect_btn.setEnabled(bool(port) and not self._mutating)
                connect_btn.clicked.connect(
                    lambda _c=False, cid=client_id: self._connect_or_update(cid)
                )
                card_layout.addWidget(connect_btn)
            elif plan.action == "update":
                update_btn = QPushButton(
                    tr("dashboard.clients_dialog.update", lang), card
                )
                update_btn.setProperty("primary", "true")
                update_btn.setEnabled(bool(port) and not self._mutating)
                update_btn.clicked.connect(
                    lambda _c=False, cid=client_id: self._connect_or_update(cid)
                )
                card_layout.addWidget(update_btn)

            if plan.target.is_json_managed and plan.state in (
                "current",
                "upgradeable_postfader",
            ):
                disc_btn = QPushButton(
                    tr("dashboard.clients_dialog.disconnect", lang), card
                )
                disc_btn.setProperty("danger", "true")
                disc_btn.setEnabled(not self._mutating)
                disc_btn.clicked.connect(
                    lambda _c=False, cid=client_id: self._disconnect_client(cid)
                )
                card_layout.addWidget(disc_btn)

            if plan.manual_snippet:
                copy_btn = QPushButton(tr("common.copy", lang), card)
                snippet = plan.manual_snippet
                copy_btn.clicked.connect(
                    lambda _c=False, text=snippet: self._copy_text(text)
                )
                card_layout.addWidget(copy_btn)

            self.rows_layout.addWidget(card)
        self.rows_layout.addStretch(1)

    def _record_mutation_result(self, res: ClientMutationResult) -> None:
        status_text = tr(f"client.mutation.{res.status}", self._language)
        self._status_text = tr(
            "dashboard.clients_dialog.action_ok",
            self._language,
            client=res.client_id,
            status=status_text,
        )
        if res.reason:
            self._status_text = f"{self._status_text} ({res.reason})"
        self.status_label.setText(self._status_text)

    def _connect_or_update(self, client_id: str) -> None:
        if self._mutating:
            return
        port = self._selected_port()
        if not port:
            return
        user_data = self._snapshot.user_data_dir
        self._mutating = True
        self._render_client_rows()

        def _done(results: Any) -> None:
            self._mutating = False
            typed: tuple[ClientMutationResult, ...] = tuple(results)
            if typed:
                self._record_mutation_result(typed[0])
            self._refresh_plans()

        def _err(message: str) -> None:
            self._mutating = False
            self._status_text = tr(
                "dashboard.clients_dialog.action_error",
                self._language,
                error=message,
            )
            self.status_label.setText(self._status_text)
            self._render_client_rows()

        def _finished() -> None:
            if self._mutating:
                self._mutating = False
                self._render_client_rows()

        self._start_worker(
            lambda: self._controller.apply_clients(
                [client_id],
                user_data_dir=user_data,
                midi_port=port,
            ),
            on_success=_done,
            on_error=_err,
            on_finished=_finished,
        )

    def _disconnect_client(self, client_id: str) -> None:
        if self._mutating:
            return
        self._mutating = True
        self._render_client_rows()

        def _done(res: Any) -> None:
            self._mutating = False
            assert isinstance(res, ClientMutationResult)
            self._record_mutation_result(res)
            self._refresh_plans()

        def _err(message: str) -> None:
            self._mutating = False
            self._status_text = tr(
                "dashboard.clients_dialog.action_error",
                self._language,
                error=message,
            )
            self.status_label.setText(self._status_text)
            self._render_client_rows()

        def _finished() -> None:
            if self._mutating:
                self._mutating = False
                self._render_client_rows()

        self._start_worker(
            lambda: self._controller.unregister_client(client_id),
            on_success=_done,
            on_error=_err,
            on_finished=_finished,
        )

    def _copy_text(self, text: str) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self._status_text = tr("common.copied", self._language)
        self.status_label.setText(self._status_text)

    def _retranslate_ui(self) -> None:
        lang = self._language
        self.setWindowTitle(tr("dashboard.clients_dialog.title", lang))
        self.desc_label.setText(tr("dashboard.clients_dialog.desc", lang))
        self.midi_label.setText(tr("dashboard.clients_dialog.midi_label", lang))
        self.no_midi_label.setText(tr("dashboard.clients_dialog.no_midi", lang))
        self.cli_section_label.setText(tr("dashboard.clients_dialog.cli_section", lang))
        self.close_button.setText(tr("common.close", lang))
        label_keys = {
            "codex_add": "dashboard.clients_dialog.codex_add_label",
            "codex_remove": "dashboard.clients_dialog.codex_remove_label",
            "claude_add": "dashboard.clients_dialog.claude_add_label",
            "claude_remove": "dashboard.clients_dialog.claude_remove_label",
        }
        for lbl, _edit, btn, attr in self._cli_rows:
            lbl.setText(tr(label_keys[attr], lang))
            btn.setText(tr("common.copy", lang))
        self.status_label.setText(self._status_text)

    def done(self, result: int) -> None:
        self._closing = True
        detach_tracked_workers(self._workers)
        super().done(result)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._closing = True
        detach_tracked_workers(self._workers)
        super().closeEvent(event)


class DashboardWindow(QMainWindow):
    """PostFader Maintenance Center window backed by :class:`GuiController`."""

    reconfigure_requested = Signal()
    language_changed = Signal(str)

    def __init__(
        self,
        controller: GuiController,
        *,
        language: Language = "pt-BR",
        settings_path: Path | None = None,
        initial_snapshot: DashboardSnapshot | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._language: Language = language
        self._settings_path = settings_path
        self._workers: set[TaskWorker] = set()
        self._closing = False

        self._snapshot = (
            initial_snapshot
            if initial_snapshot is not None
            else self._controller.inspect_dashboard()
        )
        self._last_doctor_report: dict[str, object] | None = None
        self._doctor_running = False
        self._doctor_error: str | None = None

        self._feedback_kind = "success"
        self._feedback_key: str | None = None
        self._feedback_params: dict[str, object] = {}
        self._feedback_extra = ""

        self._last_update_result: UpdateCheckResult | None = None
        self._latest_release_url: str | None = None
        self._checking_updates = False

        self.setMinimumSize(860, 620)
        self._build_ui()
        sync_language_combo(self.language_combo, self._language)
        self._retranslate_ui()

    def has_running_workers(self) -> bool:
        return bool(self._workers) or any(w.isRunning() for w in self._workers)

    def _start_worker(
        self,
        fn: Callable[[], Any],
        *,
        on_success: Callable[[Any], None],
        on_error: Callable[[str], None],
        on_finished: Callable[[], None] | None = None,
    ) -> TaskWorker:
        return start_tracked_worker(
            self,
            self._workers,
            lambda: self._closing,
            fn,
            on_success=on_success,
            on_error=on_error,
            on_finished=on_finished,
        )

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        # Header
        header = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.title_label = QLabel(self)
        self.title_label.setProperty("role", "title")
        self.subtitle_label = QLabel(self)
        self.subtitle_label.setProperty("role", "muted")
        title_col.addWidget(self.title_label)
        title_col.addWidget(self.subtitle_label)
        header.addLayout(title_col, 1)

        self.readonly_pill = QLabel(self)
        set_style_property(self.readonly_pill, "pill", "ok")
        self.version_pill = QLabel(self)
        set_style_property(self.version_pill, "pill", "neutral")
        self.language_combo = QComboBox(self)
        self.language_combo.addItem("", "pt-BR")
        self.language_combo.addItem("", "en")
        self.language_combo.currentIndexChanged.connect(self._on_language_combo_changed)
        header.addWidget(self.readonly_pill)
        header.addWidget(self.version_pill)
        header.addWidget(self.language_combo)
        root.addLayout(header)

        self.fl_running_banner = QFrame(self)
        self.fl_running_banner.setProperty("banner", "warning")
        fl_banner_layout = QHBoxLayout(self.fl_running_banner)
        fl_banner_layout.setContentsMargins(14, 10, 14, 10)
        self.fl_running_label = QLabel(self.fl_running_banner)
        self.fl_running_label.setWordWrap(True)
        fl_banner_layout.addWidget(self.fl_running_label, 1)
        root.addWidget(self.fl_running_banner)

        # 2x2 Status Cards Grid
        cards_grid = QGridLayout()
        cards_grid.setSpacing(12)
        (
            bridge_card,
            self.bridge_card_title,
            self.bridge_status_pill,
            self.bridge_detail_label,
        ) = self._make_status_card()
        (
            midi_card,
            self.midi_card_title,
            self.midi_status_pill,
            self.midi_detail_label,
        ) = self._make_status_card()
        (
            clients_card,
            self.clients_card_title,
            self.clients_status_pill,
            self.clients_detail_label,
        ) = self._make_status_card()
        (
            doctor_card,
            self.doctor_card_title,
            self.doctor_status_pill,
            self.doctor_detail_label,
        ) = self._make_status_card()

        cards_grid.addWidget(bridge_card, 0, 0)
        cards_grid.addWidget(midi_card, 0, 1)
        cards_grid.addWidget(clients_card, 1, 0)
        cards_grid.addWidget(doctor_card, 1, 1)
        root.addLayout(cards_grid)

        # Action Buttons Grid
        actions_grid = QGridLayout()
        actions_grid.setSpacing(10)

        self.run_doctor_button = QPushButton(self)
        self.run_doctor_button.setProperty("primary", "true")
        self.run_doctor_button.clicked.connect(self._run_doctor)

        self.update_bridge_button = QPushButton(self)
        self.update_bridge_button.clicked.connect(self._update_bridge)

        self.manage_clients_button = QPushButton(self)
        self.manage_clients_button.clicked.connect(self.open_clients_dialog)

        self.export_diagnostics_button = QPushButton(self)
        self.export_diagnostics_button.clicked.connect(self._export_diagnostics)

        self.rerun_wizard_button = QPushButton(self)
        self.rerun_wizard_button.clicked.connect(self._on_rerun_wizard)

        self.check_updates_button = QPushButton(self)
        self.check_updates_button.clicked.connect(self._check_updates)

        actions_grid.addWidget(self.run_doctor_button, 0, 0)
        actions_grid.addWidget(self.update_bridge_button, 0, 1)
        actions_grid.addWidget(self.manage_clients_button, 0, 2)
        actions_grid.addWidget(self.export_diagnostics_button, 1, 0)
        actions_grid.addWidget(self.rerun_wizard_button, 1, 1)
        actions_grid.addWidget(self.check_updates_button, 1, 2)
        root.addLayout(actions_grid)

        self.feedback_banner = QFrame(self)
        fb_layout = QHBoxLayout(self.feedback_banner)
        fb_layout.setContentsMargins(14, 10, 14, 10)
        self.feedback_label = QLabel(self.feedback_banner)
        self.feedback_label.setWordWrap(True)
        fb_layout.addWidget(self.feedback_label, 1)
        self.feedback_banner.hide()
        root.addWidget(self.feedback_banner)

        self.update_banner = QFrame(self)
        upd_layout = QHBoxLayout(self.update_banner)
        upd_layout.setContentsMargins(14, 10, 14, 10)
        self.update_status_label = QLabel(self.update_banner)
        self.update_status_label.setWordWrap(True)
        self.open_release_button = QPushButton(self.update_banner)
        self.open_release_button.setProperty("primary", "true")
        self.open_release_button.clicked.connect(self._open_release_page)
        self.open_release_button.hide()
        upd_layout.addWidget(self.update_status_label, 1)
        upd_layout.addWidget(self.open_release_button)
        self.update_banner.hide()
        root.addWidget(self.update_banner)

        root.addStretch(1)

    def _make_status_card(self) -> tuple[QFrame, QLabel, QLabel, QLabel]:
        card = QFrame(self)
        card.setProperty("card", "true")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(8)

        top = QHBoxLayout()
        title = QLabel(card)
        title.setProperty("role", "heading")
        pill = QLabel(card)
        top.addWidget(title, 1)
        top.addWidget(pill)
        card_layout.addLayout(top)

        detail = QLabel(card)
        detail.setProperty("role", "muted")
        detail.setWordWrap(True)
        card_layout.addWidget(detail, 1)
        return card, title, pill, detail

    def set_language(self, language: Language, *, persist: bool = True) -> None:
        if language not in ("pt-BR", "en"):
            return
        changed = language != self._language
        self._language = language
        sync_language_combo(self.language_combo, language)
        if persist and self._settings_path is not None:
            try:
                save_language_preference(self._settings_path, language)
            except OSError:
                pass
        self._retranslate_ui()
        if changed:
            self.language_changed.emit(language)

    def _on_language_combo_changed(self, index: int) -> None:
        selected = self.language_combo.itemData(index)
        if selected in ("pt-BR", "en"):
            self.set_language(selected, persist=True)

    def refresh_snapshot(self) -> None:
        self._snapshot = self._controller.inspect_dashboard()
        self._retranslate_ui()

    def _retranslate_ui(self) -> None:
        lang = self._language
        self.setWindowTitle(tr("dashboard.title", lang))
        self.title_label.setText(tr("dashboard.title", lang))
        self.subtitle_label.setText(tr("app.subtitle", lang))
        self.readonly_pill.setText(tr("app.readonly_badge", lang))
        self.version_pill.setText(
            tr("app.version_pill", lang, version=self._snapshot.version)
        )
        retranslate_language_combo(self.language_combo, lang)

        self.fl_running_banner.setVisible(self._snapshot.fl_studio_running)
        self.fl_running_label.setText(tr("dashboard.status.fl_running", lang))

        self.run_doctor_button.setText(tr("dashboard.btn.run_doctor", lang))
        self.update_bridge_button.setText(tr("dashboard.btn.update_bridge", lang))
        self.manage_clients_button.setText(tr("dashboard.btn.manage_clients", lang))
        self.export_diagnostics_button.setText(
            tr("dashboard.btn.export_diagnostics", lang)
        )
        self.rerun_wizard_button.setText(tr("dashboard.btn.rerun_wizard", lang))
        self.check_updates_button.setText(tr("dashboard.btn.check_updates", lang))
        self.open_release_button.setText(tr("dashboard.btn.open_release", lang))

        self._render_cards()
        self._render_feedback()
        self._render_update_banner()

    def _render_cards(self) -> None:
        lang = self._language
        snap = self._snapshot

        # Bridge card
        self.bridge_card_title.setText(tr("dashboard.card.bridge", lang))
        bridge_map = {
            "current": ("ok", "dashboard.card.bridge_current"),
            "stale": ("warn", "dashboard.card.bridge_stale"),
            "blocked_missing_hardware_directory": (
                "error",
                "dashboard.card.bridge_blocked",
            ),
        }
        b_pill_kind, b_key = bridge_map.get(
            snap.bridge_status, ("error", "dashboard.card.bridge_missing")
        )
        set_style_property(self.bridge_status_pill, "pill", b_pill_kind)
        self.bridge_status_pill.setText(tr(b_key, lang))
        self.bridge_detail_label.setText(os.fspath(snap.bridge_target))

        # MIDI card
        self.midi_card_title.setText(tr("dashboard.card.midi", lang))
        if snap.midi_choices:
            set_style_property(self.midi_status_pill, "pill", "ok")
            self.midi_status_pill.setText(tr("dashboard.card.midi_ok", lang))
            self.midi_detail_label.setText(
                tr(
                    "dashboard.card.midi_detail",
                    lang,
                    count=len(snap.midi_choices),
                    ports=", ".join(snap.midi_choices),
                )
            )
        else:
            set_style_property(self.midi_status_pill, "pill", "warn")
            self.midi_status_pill.setText(tr("dashboard.card.midi_none", lang))
            self.midi_detail_label.setText(tr("wizard.step2.empty_desc", lang))

        # Clients card
        self.clients_card_title.setText(tr("dashboard.card.clients", lang))
        detected = [c for c in snap.clients if c.target.detected]
        configured = [c for c in snap.clients if c.state == "current"]
        if configured:
            set_style_property(self.clients_status_pill, "pill", "ok")
            self.clients_status_pill.setText(
                tr("dashboard.card.clients_ok", lang, configured=len(configured))
            )
        else:
            set_style_property(self.clients_status_pill, "pill", "neutral")
            self.clients_status_pill.setText(tr("dashboard.card.clients_none", lang))
        if detected:
            names = ", ".join(c.target.display_name for c in detected)
            self.clients_detail_label.setText(
                tr(
                    "dashboard.card.clients_detail",
                    lang,
                    configured=len(configured),
                    total=len(detected),
                    names=names,
                )
            )
        else:
            self.clients_detail_label.setText(
                tr("dashboard.card.clients_empty_detail", lang)
            )

        # Doctor card
        self.doctor_card_title.setText(tr("dashboard.card.doctor", lang))
        if self._doctor_running:
            set_style_property(self.doctor_status_pill, "pill", "neutral")
            self.doctor_status_pill.setText(tr("dashboard.card.doctor_running", lang))
            self.doctor_detail_label.setText(tr("wizard.step5.testing", lang))
        elif self._doctor_error is not None:
            set_style_property(self.doctor_status_pill, "pill", "error")
            self.doctor_status_pill.setText(tr("dashboard.card.doctor_fail", lang))
            self.doctor_detail_label.setText(self._doctor_error)
        elif self._last_doctor_report is None:
            set_style_property(self.doctor_status_pill, "pill", "neutral")
            self.doctor_status_pill.setText(tr("dashboard.card.doctor_not_run", lang))
            self.doctor_detail_label.setText(
                tr("dashboard.card.doctor_not_run_detail", lang)
            )
        else:
            pill_kind, _badge, detail_text = evaluate_doctor_report(
                self._last_doctor_report, lang
            )
            set_style_property(self.doctor_status_pill, "pill", pill_kind)
            if pill_kind == "ok":
                self.doctor_status_pill.setText(tr("dashboard.card.doctor_pass", lang))
                self.doctor_detail_label.setText(
                    tr("wizard.step5.connected_readonly", lang)
                )
            elif pill_kind == "warn":
                self.doctor_status_pill.setText(
                    tr("dashboard.card.doctor_partial", lang)
                )
                self.doctor_detail_label.setText(detail_text)
            else:
                self.doctor_status_pill.setText(tr("dashboard.card.doctor_fail", lang))
                self.doctor_detail_label.setText(detail_text)

    def _set_feedback(
        self,
        kind: str,
        key: str,
        *,
        extra: str = "",
        **params: object,
    ) -> None:
        self._feedback_kind = kind
        self._feedback_key = key
        self._feedback_params = dict(params)
        self._feedback_extra = extra
        self._render_feedback()

    def _render_feedback(self) -> None:
        if self._feedback_key is None:
            self.feedback_banner.hide()
            return
        set_style_property(self.feedback_banner, "banner", self._feedback_kind)
        text = tr(self._feedback_key, self._language, **self._feedback_params)
        if self._feedback_extra:
            text = f"{text}\n{self._feedback_extra}"
        self.feedback_label.setText(text)
        self.feedback_banner.show()

    def _render_update_banner(self) -> None:
        lang = self._language
        if self._checking_updates:
            set_style_property(self.update_banner, "banner", "warning")
            self.update_status_label.setText(
                tr("dashboard.status.checking_updates", lang)
            )
            self.open_release_button.hide()
            self.update_banner.show()
            return

        result = self._last_update_result
        if result is None:
            self.update_banner.hide()
            self.open_release_button.hide()
            return

        if result.status == "update_available":
            set_style_property(self.update_banner, "banner", "warning")
            self.update_status_label.setText(
                tr(
                    "dashboard.update.available",
                    lang,
                    latest=result.latest_version or "",
                    current=result.current_version,
                )
            )
            self._latest_release_url = result.release_url
            self.open_release_button.setVisible(bool(self._latest_release_url))
        elif result.status == "up_to_date":
            set_style_property(self.update_banner, "banner", "success")
            self.update_status_label.setText(
                tr("dashboard.update.up_to_date", lang, version=result.current_version)
            )
            self._latest_release_url = None
            self.open_release_button.hide()
        else:
            set_style_property(self.update_banner, "banner", "error")
            self.update_status_label.setText(
                tr("dashboard.update.error", lang, error=result.error or "")
            )
            self._latest_release_url = None
            self.open_release_button.hide()
        self.update_banner.show()

    # --- Action handlers ---

    def _set_doctor_buttons_enabled(self, enabled: bool) -> None:
        self.run_doctor_button.setEnabled(enabled)
        self.export_diagnostics_button.setEnabled(enabled)

    def _run_doctor(self) -> None:
        if self._doctor_running:
            return
        port = _preferred_midi_port(self._controller, self._snapshot)
        user_data = self._snapshot.user_data_dir
        self._doctor_running = True
        self._doctor_error = None
        self._set_doctor_buttons_enabled(False)
        self._render_cards()

        def _done(report: Any) -> None:
            self._doctor_running = False
            self._last_doctor_report = dict(report)
            self._render_cards()

        def _err(message: str) -> None:
            self._doctor_running = False
            self._doctor_error = message
            self._set_feedback("error", "dashboard.status.doctor_error", error=message)
            self._render_cards()

        def _finished() -> None:
            self._doctor_running = False
            self._set_doctor_buttons_enabled(True)

        self._start_worker(
            lambda: self._controller.run_doctor(
                user_data_dir=user_data,
                midi_port=port,
            ),
            on_success=_done,
            on_error=_err,
            on_finished=_finished,
        )

    def _update_bridge(self) -> None:
        user_data = self._snapshot.user_data_dir
        self.update_bridge_button.setEnabled(False)
        self._set_feedback("warning", "dashboard.status.updating_bridge")

        def _done(outcome: Any) -> None:
            target = os.fspath(outcome.get("target", user_data))
            changed = bool(outcome.get("changed"))
            backup = outcome.get("backup")
            extra = (
                tr("wizard.step3.deploy_backup", self._language, path=os.fspath(backup))
                if backup
                else ""
            )
            if changed:
                self._set_feedback(
                    "success",
                    "dashboard.status.bridge_updated",
                    extra=extra,
                    target=target,
                )
            else:
                self._set_feedback(
                    "success",
                    "dashboard.status.bridge_unchanged",
                    extra=extra,
                )
            self.refresh_snapshot()

        def _err(message: str) -> None:
            self._set_feedback("error", "dashboard.status.bridge_error", error=message)

        self._start_worker(
            lambda: self._controller.deploy_bridge(user_data),
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.update_bridge_button.setEnabled(True),
        )

    def _on_rerun_wizard(self) -> None:
        self.reconfigure_requested.emit()

    def build_clients_dialog(self) -> ClientsManagerDialog:
        """Create a modal :class:`ClientsManagerDialog` without blocking in exec()."""

        return ClientsManagerDialog(
            controller=self._controller,
            snapshot=self._snapshot,
            language=self._language,
            parent=self,
        )

    def open_clients_dialog(self) -> ClientsManagerDialog:
        dialog = self.build_clients_dialog()
        dialog.exec()
        self.refresh_snapshot()
        return dialog

    def _export_diagnostics(self) -> None:
        if self._doctor_running:
            return
        if self._last_doctor_report is not None:
            self._prompt_and_save_diagnostics(self._last_doctor_report)
            return

        port = _preferred_midi_port(self._controller, self._snapshot)
        user_data = self._snapshot.user_data_dir
        self._doctor_running = True
        self._doctor_error = None
        self._set_doctor_buttons_enabled(False)
        self._render_cards()

        def _done(report: Any) -> None:
            self._doctor_running = False
            self._last_doctor_report = dict(report)
            self._render_cards()
            self._prompt_and_save_diagnostics(self._last_doctor_report)

        def _err(message: str) -> None:
            self._doctor_running = False
            self._doctor_error = message
            self._render_cards()
            self._set_feedback("error", "dashboard.export.error", error=message)

        def _finished() -> None:
            self._doctor_running = False
            self._set_doctor_buttons_enabled(True)

        self._start_worker(
            lambda: self._controller.run_doctor(
                user_data_dir=user_data,
                midi_port=port,
            ),
            on_success=_done,
            on_error=_err,
            on_finished=_finished,
        )

    def _prompt_and_save_diagnostics(self, report: Mapping[str, object]) -> None:
        lang = self._language
        selected_path, _filter = QFileDialog.getSaveFileName(
            self,
            tr("dashboard.export.dialog_title", lang),
            "postfader-diagnostics.json",
            tr("dashboard.export.file_filter", lang),
        )
        if not selected_path:
            return
        try:
            sanitized = sanitize_diagnostic_report(
                report, home=self._controller.home
            )
            Path(selected_path).write_text(sanitized, encoding="utf-8")
        except OSError as exc:
            self._set_feedback("error", "dashboard.export.error", error=str(exc))
            return
        self._set_feedback("success", "dashboard.export.saved", path=selected_path)

    def _check_updates(self) -> None:
        self._checking_updates = True
        self.check_updates_button.setEnabled(False)
        self._render_update_banner()

        def _done(result: Any) -> None:
            assert isinstance(result, UpdateCheckResult)
            self._checking_updates = False
            self._last_update_result = result
            self._render_update_banner()

        def _err(message: str) -> None:
            self._checking_updates = False
            self._last_update_result = UpdateCheckResult(
                status="error",
                current_version=self._snapshot.version,
                error=message,
            )
            self._render_update_banner()

        self._start_worker(
            self._controller.check_updates,
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.check_updates_button.setEnabled(True),
        )

    def _open_release_page(self) -> None:
        if self._latest_release_url:
            QDesktopServices.openUrl(QUrl(self._latest_release_url))

    def closeEvent(self, event: QCloseEvent) -> None:
        self._closing = True
        detach_tracked_workers(self._workers)
        super().closeEvent(event)
