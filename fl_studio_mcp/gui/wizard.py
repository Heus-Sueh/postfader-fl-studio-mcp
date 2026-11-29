"""Five-step PySide6 Setup Wizard for PostFader."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..client_config import render_claude_json
from ..client_registry import ClientMutationResult, ClientRegistrationPlan
from ..host_config import HostConfigurationError
from ..setup_wizard import SetupError
from ._ui_helpers import (
    CLIENT_STATE_PILL,
    detach_tracked_workers,
    evaluate_doctor_report,
    retranslate_language_combo,
    set_style_property,
    start_tracked_worker,
    sync_language_combo,
)
from .controller import DashboardSnapshot, GuiController, sanitize_diagnostic_report
from .i18n import Language, save_language_preference, tr
from .workers import TaskWorker


try:
    from PySide6.QtCore import QUrl, Signal
    from PySide6.QtGui import QCloseEvent, QDesktopServices
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QComboBox,
        QFileDialog,
        QFrame,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMainWindow,
        QPlainTextEdit,
        QProgressBar,
        QPushButton,
        QScrollArea,
        QStackedWidget,
        QVBoxLayout,
        QWidget,
    )

    _HAS_PYSIDE6 = True
except ImportError:  # pragma: no cover - optional GUI extra
    _HAS_PYSIDE6 = False

    def Signal(*_args: Any, **_kwargs: Any) -> Any:  # type: ignore[misc]
        return None

    class QMainWindow:  # type: ignore[no-redef]
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError(
                "PySide6 is required to open SetupWizardWindow; install with "
                "`pip install 'postfader-fl-studio-mcp[gui]'`."
            )

    QApplication = QCheckBox = QCloseEvent = QComboBox = Any  # type: ignore[assignment]
    QDesktopServices = QFileDialog = QFrame = QHBoxLayout = Any  # type: ignore[assignment]
    QLabel = QLineEdit = QPlainTextEdit = QProgressBar = Any  # type: ignore[assignment]
    QPushButton = QScrollArea = QStackedWidget = QUrl = Any  # type: ignore[assignment]
    QVBoxLayout = QWidget = Any  # type: ignore[assignment]


_LOOPMIDI_URL = "https://www.tobias-erichsen.de/software/loopmidi.html"


def _bridge_action_from_status(status: str) -> str:
    if status == "current":
        return "none"
    if status == "stale":
        return "update_with_backup"
    if status == "blocked_missing_hardware_directory":
        return "blocked"
    return "install"


class SetupWizardWindow(QMainWindow):
    """Guided 5-step PySide6 setup wizard backed by :class:`GuiController`."""

    setup_completed = Signal()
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
        self._fl_running_pids = self._query_running_fl_pids()
        self._fl_is_running = bool(
            self._fl_running_pids or self._snapshot.fl_studio_running
        )

        self._midi_choices: tuple[str, ...] = self._snapshot.midi_choices
        self._midi_probe_error: str | None = None
        self._bridge_plan: dict[str, object] = {
            "target": os.fspath(self._snapshot.bridge_target),
            "status": self._snapshot.bridge_status,
            "action": _bridge_action_from_status(self._snapshot.bridge_status),
        }
        self._bridge_feedback_key: str | None = None
        self._bridge_feedback_params: dict[str, object] = {}
        self._bridge_feedback_is_error = False
        self._deploying_bridge = False

        self._client_plans: tuple[ClientRegistrationPlan, ...] = self._snapshot.clients
        self._client_checkboxes: dict[str, QCheckBox] = {}
        self._client_status_pills: dict[str, QLabel] = {}
        self._clients_feedback_text = ""
        self._applying_clients = False

        self._last_doctor_report: dict[str, object] | None = None
        self._doctor_error: str | None = None

        self.setMinimumSize(820, 620)
        self._build_ui()
        self._populate_initial_state()
        self._retranslate_ui()

    @property
    def client_checkboxes(self) -> dict[str, QCheckBox]:
        return self._client_checkboxes

    @property
    def client_status_pills(self) -> dict[str, QLabel]:
        return self._client_status_pills

    def has_running_workers(self) -> bool:
        return bool(self._workers) or any(w.isRunning() for w in self._workers)

    def selected_user_data_dir(self) -> Path:
        raw = self.user_data_edit.text().strip()
        if raw:
            return Path(raw)
        return self._snapshot.user_data_dir

    def selected_midi_port(self) -> str:
        return self.midi_combo.currentText().strip()

    def _query_running_fl_pids(self) -> tuple[int, ...]:
        probe = getattr(self._controller, "running_fl_pids", None)
        if callable(probe):
            try:
                return tuple(int(pid) for pid in probe())
            except Exception:
                return ()
        return ()

    def _probe_fl_running_state(
        self, user_data_dir: Path | None = None
    ) -> tuple[tuple[int, ...], bool]:
        probe = getattr(self._controller, "running_fl_pids", None)
        if callable(probe):
            pids = self._query_running_fl_pids()
            return pids, bool(pids)
        try:
            snap = self._controller.inspect_dashboard(
                user_data_dir=user_data_dir or self._snapshot.user_data_dir
            )
            return (), bool(snap.fl_studio_running)
        except Exception:
            return (), False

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
        header_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.header_title_label = QLabel(self)
        self.header_title_label.setProperty("role", "title")
        self.step_label = QLabel(self)
        self.step_label.setProperty("role", "muted")
        title_col.addWidget(self.header_title_label)
        title_col.addWidget(self.step_label)
        header_row.addLayout(title_col, 1)

        self.readonly_pill = QLabel(self)
        set_style_property(self.readonly_pill, "pill", "ok")
        self.version_pill = QLabel(self)
        set_style_property(self.version_pill, "pill", "neutral")
        self.language_combo = QComboBox(self)
        self.language_combo.addItem("", "pt-BR")
        self.language_combo.addItem("", "en")
        self.language_combo.currentIndexChanged.connect(self._on_language_combo_changed)

        header_row.addWidget(self.readonly_pill)
        header_row.addWidget(self.version_pill)
        header_row.addWidget(self.language_combo)
        root.addLayout(header_row)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(1, 5)
        self.progress_bar.setValue(1)
        self.progress_bar.setTextVisible(False)
        root.addWidget(self.progress_bar)

        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._build_step1_page())
        self.stack.addWidget(self._build_step2_page())
        self.stack.addWidget(self._build_step3_page())
        self.stack.addWidget(self._build_step4_page())
        self.stack.addWidget(self._build_step5_page())
        root.addWidget(self.stack, 1)

        # Footer navigation
        footer = QHBoxLayout()
        self.back_button = QPushButton(self)
        self.back_button.clicked.connect(self._go_back)
        self.next_button = QPushButton(self)
        self.next_button.setProperty("primary", "true")
        self.next_button.clicked.connect(self._go_next)
        self.finish_button = QPushButton(self)
        self.finish_button.setProperty("primary", "true")
        self.finish_button.clicked.connect(self._on_finish_clicked)
        footer.addWidget(self.back_button)
        footer.addStretch(1)
        footer.addWidget(self.next_button)
        footer.addWidget(self.finish_button)
        root.addLayout(footer)

    def _build_step1_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(12)

        self.step1_title_label = QLabel(page)
        self.step1_title_label.setProperty("role", "heading")
        self.step1_desc_label = QLabel(page)
        self.step1_desc_label.setProperty("role", "muted")
        self.step1_desc_label.setWordWrap(True)
        layout.addWidget(self.step1_title_label)
        layout.addWidget(self.step1_desc_label)

        card = QFrame(page)
        card.setProperty("card", "true")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 16, 16, 16)
        card_layout.setSpacing(10)

        path_row = QHBoxLayout()
        self.user_data_edit = QLineEdit(card)
        self.user_data_edit.textChanged.connect(self._on_user_data_text_changed)
        self.browse_button = QPushButton(card)
        self.browse_button.clicked.connect(self._browse_user_data_dir)
        path_row.addWidget(self.user_data_edit, 1)
        path_row.addWidget(self.browse_button)
        card_layout.addLayout(path_row)

        hw_row = QHBoxLayout()
        self.hardware_status_pill = QLabel(card)
        self.hardware_status_label = QLabel(card)
        self.hardware_status_label.setWordWrap(True)
        self.recheck_button = QPushButton(card)
        self.recheck_button.clicked.connect(self._recheck_step1)
        hw_row.addWidget(self.hardware_status_pill)
        hw_row.addWidget(self.hardware_status_label, 1)
        hw_row.addWidget(self.recheck_button)
        card_layout.addLayout(hw_row)
        layout.addWidget(card)

        self.fl_running_banner = QFrame(page)
        self.fl_running_banner.setProperty("banner", "error")
        banner_layout = QHBoxLayout(self.fl_running_banner)
        banner_layout.setContentsMargins(14, 12, 14, 12)
        self.fl_running_label = QLabel(self.fl_running_banner)
        self.fl_running_label.setWordWrap(True)
        banner_layout.addWidget(self.fl_running_label, 1)
        layout.addWidget(self.fl_running_banner)

        self.fl_closed_label = QLabel(page)
        self.fl_closed_label.setProperty("role", "muted")
        layout.addWidget(self.fl_closed_label)
        layout.addStretch(1)
        return page

    def _build_step2_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(12)

        self.step2_title_label = QLabel(page)
        self.step2_title_label.setProperty("role", "heading")
        self.step2_desc_label = QLabel(page)
        self.step2_desc_label.setProperty("role", "muted")
        self.step2_desc_label.setWordWrap(True)
        layout.addWidget(self.step2_title_label)
        layout.addWidget(self.step2_desc_label)

        card = QFrame(page)
        card.setProperty("card", "true")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 16, 16, 16)
        card_layout.setSpacing(10)

        self.midi_port_label = QLabel(card)
        card_layout.addWidget(self.midi_port_label)

        combo_row = QHBoxLayout()
        self.midi_combo = QComboBox(card)
        self.midi_combo.currentTextChanged.connect(
            lambda _text: self._update_navigation_buttons()
        )
        self.rescan_button = QPushButton(card)
        self.rescan_button.clicked.connect(self._rescan_midi_ports)
        combo_row.addWidget(self.midi_combo, 1)
        combo_row.addWidget(self.rescan_button)
        card_layout.addLayout(combo_row)

        self.midi_status_label = QLabel(card)
        self.midi_status_label.setProperty("role", "muted")
        self.midi_status_label.setWordWrap(True)
        card_layout.addWidget(self.midi_status_label)
        layout.addWidget(card)

        self.empty_midi_card = QFrame(page)
        self.empty_midi_card.setProperty("banner", "warning")
        empty_layout = QVBoxLayout(self.empty_midi_card)
        empty_layout.setContentsMargins(16, 14, 16, 14)
        empty_layout.setSpacing(8)
        self.empty_midi_title_label = QLabel(self.empty_midi_card)
        self.empty_midi_title_label.setProperty("role", "heading")
        self.empty_midi_desc_label = QLabel(self.empty_midi_card)
        self.empty_midi_desc_label.setWordWrap(True)
        self.open_loopmidi_button = QPushButton(self.empty_midi_card)
        self.open_loopmidi_button.clicked.connect(self._open_loopmidi_url)
        empty_layout.addWidget(self.empty_midi_title_label)
        empty_layout.addWidget(self.empty_midi_desc_label)
        empty_layout.addWidget(self.open_loopmidi_button)
        layout.addWidget(self.empty_midi_card)

        layout.addStretch(1)
        return page

    def _build_step3_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(12)

        self.step3_title_label = QLabel(page)
        self.step3_title_label.setProperty("role", "heading")
        self.step3_desc_label = QLabel(page)
        self.step3_desc_label.setProperty("role", "muted")
        self.step3_desc_label.setWordWrap(True)
        layout.addWidget(self.step3_title_label)
        layout.addWidget(self.step3_desc_label)

        card = QFrame(page)
        card.setProperty("card", "true")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 16, 16, 16)
        card_layout.setSpacing(10)

        top_row = QHBoxLayout()
        self.bridge_target_heading = QLabel(card)
        self.bridge_status_pill = QLabel(card)
        top_row.addWidget(self.bridge_target_heading)
        top_row.addStretch(1)
        top_row.addWidget(self.bridge_status_pill)
        card_layout.addLayout(top_row)

        self.bridge_target_label = QLabel(card)
        self.bridge_target_label.setProperty("role", "muted")
        self.bridge_target_label.setWordWrap(True)
        self.bridge_status_label = QLabel(card)
        self.bridge_status_label.setWordWrap(True)
        card_layout.addWidget(self.bridge_target_label)
        card_layout.addWidget(self.bridge_status_label)

        btn_row = QHBoxLayout()
        self.install_bridge_button = QPushButton(card)
        self.install_bridge_button.setProperty("primary", "true")
        self.install_bridge_button.clicked.connect(self._deploy_bridge)
        btn_row.addWidget(self.install_bridge_button)
        btn_row.addStretch(1)
        card_layout.addLayout(btn_row)
        layout.addWidget(card)

        self.bridge_feedback_banner = QFrame(page)
        fb_layout = QVBoxLayout(self.bridge_feedback_banner)
        fb_layout.setContentsMargins(14, 10, 14, 10)
        self.bridge_feedback_label = QLabel(self.bridge_feedback_banner)
        self.bridge_feedback_label.setWordWrap(True)
        fb_layout.addWidget(self.bridge_feedback_label)
        self.bridge_feedback_banner.hide()
        layout.addWidget(self.bridge_feedback_banner)

        layout.addStretch(1)
        return page

    def _build_step4_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(10)

        self.step4_title_label = QLabel(page)
        self.step4_title_label.setProperty("role", "heading")
        self.step4_desc_label = QLabel(page)
        self.step4_desc_label.setProperty("role", "muted")
        self.step4_desc_label.setWordWrap(True)
        layout.addWidget(self.step4_title_label)
        layout.addWidget(self.step4_desc_label)

        self.clients_scroll = QScrollArea(page)
        self.clients_scroll.setWidgetResizable(True)
        self.clients_list_host = QWidget(self.clients_scroll)
        self.clients_list_layout = QVBoxLayout(self.clients_list_host)
        self.clients_list_layout.setContentsMargins(0, 0, 0, 0)
        self.clients_list_layout.setSpacing(8)
        self.clients_scroll.setWidget(self.clients_list_host)
        layout.addWidget(self.clients_scroll, 1)

        actions_row = QHBoxLayout()
        self.apply_clients_button = QPushButton(page)
        self.apply_clients_button.setProperty("primary", "true")
        self.apply_clients_button.clicked.connect(self._apply_selected_clients)
        self.copy_other_client_button = QPushButton(page)
        self.copy_other_client_button.clicked.connect(self._copy_other_client_config)
        self.client_preview_toggle = QPushButton(page)
        self.client_preview_toggle.setCheckable(True)
        self.client_preview_toggle.toggled.connect(self._on_client_preview_toggled)
        actions_row.addWidget(self.apply_clients_button)
        actions_row.addWidget(self.copy_other_client_button)
        actions_row.addStretch(1)
        actions_row.addWidget(self.client_preview_toggle)
        layout.addLayout(actions_row)

        self.client_preview_edit = QPlainTextEdit(page)
        self.client_preview_edit.setReadOnly(True)
        self.client_preview_edit.setMaximumHeight(160)
        self.client_preview_edit.hide()
        layout.addWidget(self.client_preview_edit)

        self.clients_feedback_label = QLabel(page)
        self.clients_feedback_label.setProperty("role", "muted")
        self.clients_feedback_label.setWordWrap(True)
        layout.addWidget(self.clients_feedback_label)
        return page

    def _build_step5_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(10)

        self.step5_title_label = QLabel(page)
        self.step5_title_label.setProperty("role", "heading")
        layout.addWidget(self.step5_title_label)

        checklist_card = QFrame(page)
        checklist_card.setProperty("card", "true")
        checklist_layout = QVBoxLayout(checklist_card)
        checklist_layout.setContentsMargins(16, 14, 16, 14)
        checklist_layout.setSpacing(6)
        self.checklist_labels: list[QLabel] = []
        for _ in range(4):
            item = QLabel(checklist_card)
            item.setWordWrap(True)
            checklist_layout.addWidget(item)
            self.checklist_labels.append(item)
        layout.addWidget(checklist_card)

        test_row = QHBoxLayout()
        self.test_connection_button = QPushButton(page)
        self.test_connection_button.setProperty("primary", "true")
        self.test_connection_button.clicked.connect(self._run_live_doctor)
        self.doctor_badge = QLabel(page)
        self.doctor_details_toggle = QPushButton(page)
        self.doctor_details_toggle.setCheckable(True)
        self.doctor_details_toggle.toggled.connect(self._on_doctor_details_toggled)
        test_row.addWidget(self.test_connection_button)
        test_row.addWidget(self.doctor_badge)
        test_row.addStretch(1)
        test_row.addWidget(self.doctor_details_toggle)
        layout.addLayout(test_row)

        self.doctor_message_label = QLabel(page)
        self.doctor_message_label.setWordWrap(True)
        layout.addWidget(self.doctor_message_label)

        self.doctor_details_edit = QPlainTextEdit(page)
        self.doctor_details_edit.setReadOnly(True)
        self.doctor_details_edit.setMaximumHeight(170)
        self.doctor_details_edit.hide()
        layout.addWidget(self.doctor_details_edit)

        layout.addStretch(1)
        return page

    def _populate_initial_state(self) -> None:
        self.user_data_edit.setText(os.fspath(self._snapshot.user_data_dir))
        self._populate_midi_combo(self._midi_choices)
        sync_language_combo(self.language_combo, self._language)
        self.go_to_step(0)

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

    def _retranslate_ui(self) -> None:
        lang = self._language
        self.setWindowTitle(tr("wizard.title", lang))
        self.header_title_label.setText(tr("wizard.title", lang))
        self.readonly_pill.setText(tr("app.readonly_badge", lang))
        self.version_pill.setText(
            tr("app.version_pill", lang, version=self._snapshot.version)
        )
        retranslate_language_combo(self.language_combo, lang)

        self.back_button.setText(tr("common.back", lang))
        self.next_button.setText(tr("common.next", lang))
        self.finish_button.setText(tr("wizard.step5.finish_btn", lang))

        self.step1_title_label.setText(tr("wizard.step1.title", lang))
        self.step1_desc_label.setText(tr("wizard.step1.desc", lang))
        self.user_data_edit.setPlaceholderText(tr("wizard.step1.path_placeholder", lang))
        self.browse_button.setText(tr("wizard.step1.browse", lang))
        self.recheck_button.setText(tr("wizard.step1.recheck", lang))
        self._render_step1_status()

        self.step2_title_label.setText(tr("wizard.step2.title", lang))
        self.step2_desc_label.setText(tr("wizard.step2.desc", lang))
        self.midi_port_label.setText(tr("wizard.step2.port_label", lang))
        self.rescan_button.setText(tr("wizard.step2.rescan", lang))
        self.empty_midi_title_label.setText(tr("wizard.step2.empty_title", lang))
        self.empty_midi_desc_label.setText(tr("wizard.step2.empty_desc", lang))
        self.open_loopmidi_button.setText(tr("wizard.step2.open_loopmidi", lang))
        self._render_step2_status()

        self.step3_title_label.setText(tr("wizard.step3.title", lang))
        self.step3_desc_label.setText(tr("wizard.step3.desc", lang))
        self.bridge_target_heading.setText(tr("wizard.step3.target_label", lang))
        self.install_bridge_button.setText(tr("wizard.step3.install_btn", lang))
        self._render_step3_status()

        self.step4_title_label.setText(tr("wizard.step4.title", lang))
        self.step4_desc_label.setText(tr("wizard.step4.desc", lang))
        self.apply_clients_button.setText(tr("wizard.step4.apply_btn", lang))
        self.copy_other_client_button.setText(tr("wizard.step4.other_client_btn", lang))
        self._update_client_preview_toggle_text()
        self._render_client_cards()

        self.step5_title_label.setText(tr("wizard.step5.title", lang))
        self.test_connection_button.setText(tr("wizard.step5.test_btn", lang))
        self._render_step5_checklist()
        self._render_doctor_result()
        self._update_doctor_details_toggle_text()
        self._update_step_chrome()

    def _update_step_chrome(self) -> None:
        current = self.stack.currentIndex()
        self.step_label.setText(
            tr("wizard.step_indicator", self._language, current=current + 1, total=5)
        )
        self.progress_bar.setValue(current + 1)
        self.back_button.setEnabled(current > 0)
        is_last = current == 4
        self.next_button.setVisible(not is_last)
        self.finish_button.setVisible(is_last)
        self._update_navigation_buttons()

    def _update_navigation_buttons(self) -> None:
        current = self.stack.currentIndex()
        if current == 0:
            raw = self.user_data_edit.text().strip()
            can_advance = bool(raw) and Path(raw).is_absolute()
        elif current == 1:
            can_advance = bool(self.selected_midi_port())
        else:
            can_advance = True
        self.next_button.setEnabled(can_advance)

    def go_to_step(self, index: int) -> None:
        clamped = max(0, min(4, index))
        self.stack.setCurrentIndex(clamped)
        if clamped == 2:
            self._refresh_bridge_plan()
        elif clamped == 3:
            self._refresh_client_plans()
        elif clamped == 4:
            self._render_step5_checklist()
        self._update_step_chrome()

    def _go_back(self) -> None:
        self.go_to_step(self.stack.currentIndex() - 1)

    def _go_next(self) -> None:
        self.go_to_step(self.stack.currentIndex() + 1)

    def _on_finish_clicked(self) -> None:
        self.setup_completed.emit()

    # --- Step 1 handlers ---

    def _on_user_data_text_changed(self, _text: str) -> None:
        self._render_step1_status()
        self._update_navigation_buttons()

    def _browse_user_data_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            tr("wizard.step1.browse_title", self._language),
            self.user_data_edit.text().strip(),
        )
        if chosen:
            self.user_data_edit.setText(os.fspath(Path(chosen)))

    def _recheck_step1(self) -> None:
        user_data_dir = self.selected_user_data_dir()
        self.recheck_button.setEnabled(False)

        def _done(state: Any) -> None:
            pids, running = state
            self._fl_running_pids = tuple(pids) if isinstance(pids, tuple) else ()
            self._fl_is_running = bool(running)
            self._render_step1_status()

        def _err(_msg: str) -> None:
            self._render_step1_status()

        self._start_worker(
            lambda: self._probe_fl_running_state(user_data_dir),
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.recheck_button.setEnabled(True),
        )

    def _render_step1_status(self) -> None:
        lang = self._language
        raw = self.user_data_edit.text().strip()
        candidate = Path(raw) if raw else Path()
        if not raw or not candidate.is_absolute():
            set_style_property(self.hardware_status_pill, "pill", "warn")
            self.hardware_status_pill.setText("!")
            self.hardware_status_label.setText(tr("wizard.step1.path_invalid", lang))
        elif (candidate / "Settings" / "Hardware").is_dir():
            set_style_property(self.hardware_status_pill, "pill", "ok")
            self.hardware_status_pill.setText("OK")
            self.hardware_status_label.setText(tr("wizard.step1.hardware_ok", lang))
        else:
            set_style_property(self.hardware_status_pill, "pill", "warn")
            self.hardware_status_pill.setText("!")
            self.hardware_status_label.setText(tr("wizard.step1.hardware_missing", lang))

        self.fl_running_banner.setVisible(self._fl_is_running)
        self.fl_closed_label.setVisible(not self._fl_is_running)
        if self._fl_is_running:
            pids_text = (
                ", ".join(str(pid) for pid in self._fl_running_pids)
                if self._fl_running_pids
                else "?"
            )
            self.fl_running_label.setText(
                tr("wizard.step1.fl_running_warning", lang, pids=pids_text)
            )
        else:
            self.fl_closed_label.setText(tr("wizard.step1.fl_closed_ok", lang))

    # --- Step 2 handlers ---

    def _populate_midi_combo(self, choices: tuple[str, ...]) -> None:
        current = self.selected_midi_port()
        self.midi_combo.blockSignals(True)
        self.midi_combo.clear()
        for choice in choices:
            self.midi_combo.addItem(choice)
        if current and current in choices:
            self.midi_combo.setCurrentText(current)
        self.midi_combo.blockSignals(False)
        self._midi_choices = choices
        self._render_step2_status()
        self._update_navigation_buttons()

    def _render_step2_status(self) -> None:
        lang = self._language
        has_ports = bool(self._midi_choices)
        self.empty_midi_card.setVisible(not has_ports)
        if self._midi_probe_error:
            self.midi_status_label.setText(
                tr("wizard.step2.probe_error", lang, error=self._midi_probe_error)
            )
        else:
            self.midi_status_label.setText("")

    def _rescan_midi_ports(self) -> None:
        self.rescan_button.setEnabled(False)
        self._midi_probe_error = None
        self.midi_status_label.setText(tr("wizard.step2.scanning", self._language))

        def _done(inventory: Any) -> None:
            choices = tuple(choice.name for choice in inventory.choices)
            self._populate_midi_combo(choices)

        def _err(message: str) -> None:
            self._midi_probe_error = message
            self._populate_midi_combo(())

        self._start_worker(
            self._controller.inventory_midi,
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.rescan_button.setEnabled(True),
        )

    def _open_loopmidi_url(self) -> None:
        QDesktopServices.openUrl(QUrl(_LOOPMIDI_URL))

    # --- Step 3 handlers ---

    def _refresh_bridge_plan(self) -> None:
        user_data = self.selected_user_data_dir()
        try:
            self._bridge_plan = self._controller.plan_bridge(user_data)
        except Exception as exc:
            self._bridge_plan = {
                "target": os.fspath(user_data),
                "status": "blocked_missing_hardware_directory",
                "action": "blocked",
            }
            self._bridge_feedback_key = "wizard.step3.deploy_error"
            self._bridge_feedback_params = {"error": str(exc)}
            self._bridge_feedback_is_error = True
        self._render_step3_status()

    def _render_step3_status(self) -> None:
        lang = self._language
        target = str(self._bridge_plan.get("target", ""))
        action = str(self._bridge_plan.get("action", "install"))
        self.bridge_target_label.setText(target)

        action_map = {
            "none": ("ok", "wizard.step3.pill_current", "wizard.step3.status_current"),
            "update_with_backup": (
                "warn",
                "wizard.step3.pill_update",
                "wizard.step3.status_update",
            ),
            "blocked": (
                "error",
                "wizard.step3.pill_blocked",
                "wizard.step3.status_blocked",
            ),
        }
        pill_kind, pill_key, status_key = action_map.get(
            action,
            ("accent", "wizard.step3.pill_install", "wizard.step3.status_install"),
        )

        set_style_property(self.bridge_status_pill, "pill", pill_kind)
        self.bridge_status_pill.setText(tr(pill_key, lang))
        self.bridge_status_label.setText(tr(status_key, lang, target=target))
        self.install_bridge_button.setEnabled(
            not self._deploying_bridge and action in ("install", "update_with_backup")
        )

        if self._bridge_feedback_key is not None:
            banner_kind = "error" if self._bridge_feedback_is_error else "success"
            set_style_property(self.bridge_feedback_banner, "banner", banner_kind)
            self.bridge_feedback_label.setText(
                tr(self._bridge_feedback_key, lang, **self._bridge_feedback_params)
            )
            self.bridge_feedback_banner.show()
        else:
            self.bridge_feedback_banner.hide()

    def _deploy_bridge(self) -> None:
        if self._deploying_bridge:
            return
        user_data = self.selected_user_data_dir()
        self._deploying_bridge = True
        self._bridge_feedback_key = "wizard.step3.deploying"
        self._bridge_feedback_params = {}
        self._bridge_feedback_is_error = False
        self._render_step3_status()

        def _done(outcome: Any) -> None:
            self._deploying_bridge = False
            target = os.fspath(outcome.get("target", user_data))
            changed = bool(outcome.get("changed"))
            backup = outcome.get("backup")
            self._bridge_feedback_is_error = False
            self._bridge_feedback_key = (
                "wizard.step3.deploy_success"
                if changed
                else "wizard.step3.deploy_unchanged"
            )
            self._bridge_feedback_params = {"target": target}
            self._refresh_bridge_plan()
            if backup:
                backup_line = tr(
                    "wizard.step3.deploy_backup",
                    self._language,
                    path=os.fspath(backup),
                )
                self.bridge_feedback_label.setText(
                    f"{self.bridge_feedback_label.text()}\n{backup_line}"
                )

        def _err(message: str) -> None:
            self._deploying_bridge = False
            self._bridge_feedback_key = "wizard.step3.deploy_error"
            self._bridge_feedback_params = {"error": message}
            self._bridge_feedback_is_error = True
            self._refresh_bridge_plan()

        def _finished() -> None:
            if self._deploying_bridge:
                self._deploying_bridge = False
                self._render_step3_status()

        self._start_worker(
            lambda: self._controller.deploy_bridge(user_data),
            on_success=_done,
            on_error=_err,
            on_finished=_finished,
        )

    # --- Step 4 handlers ---

    def _refresh_client_plans(self) -> None:
        port = self.selected_midi_port()
        user_data = self.selected_user_data_dir()
        if not port:
            self._client_plans = ()
            self._render_client_cards()
            return
        try:
            self._client_plans = self._controller.plan_clients(
                user_data_dir=user_data,
                midi_port=port,
            )
        except Exception as exc:
            self._clients_feedback_text = str(exc)
        self._render_client_cards()

    def _clear_client_cards(self) -> None:
        self._client_checkboxes.clear()
        self._client_status_pills.clear()
        while self.clients_list_layout.count():
            item = self.clients_list_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()

    def _render_client_cards(self) -> None:
        lang = self._language
        previous_checked = {
            cid: cb.isChecked()
            for cid, cb in self._client_checkboxes.items()
            if cb.isEnabled()
        }
        self._clear_client_cards()
        port = self.selected_midi_port()
        if not port:
            msg = QLabel(tr("wizard.step4.no_midi_port", lang), self.clients_list_host)
            msg.setWordWrap(True)
            self.clients_list_layout.addWidget(msg)
            self.clients_list_layout.addStretch(1)
            self.client_preview_edit.setPlainText("")
            self.apply_clients_button.setEnabled(False)
            self.copy_other_client_button.setEnabled(False)
            return

        self.copy_other_client_button.setEnabled(True)
        preview_sections: list[str] = []
        any_actionable = False

        for plan in self._client_plans:
            card = QFrame(self.clients_list_host)
            card.setProperty("card", "true")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(14, 12, 14, 12)
            card_layout.setSpacing(6)

            top = QHBoxLayout()
            checkbox = QCheckBox(plan.target.display_name, card)
            actionable = plan.action in ("create", "add", "update")
            if actionable:
                checkbox.setChecked(previous_checked.get(plan.target.client_id, True))
                checkbox.setEnabled(True)
                any_actionable = True
            elif plan.state == "current":
                checkbox.setChecked(True)
                checkbox.setEnabled(False)
            else:
                checkbox.setChecked(False)
                checkbox.setEnabled(False)

            pill = QLabel(tr(f"client.state.{plan.state}", lang), card)
            set_style_property(
                pill, "pill", CLIENT_STATE_PILL.get(plan.state, "neutral")
            )
            top.addWidget(checkbox, 1)
            top.addWidget(pill)
            card_layout.addLayout(top)

            self._client_checkboxes[plan.target.client_id] = checkbox
            self._client_status_pills[plan.target.client_id] = pill

            detail_parts: list[str] = []
            if plan.target.config_path is not None:
                detail_parts.append(os.fspath(plan.target.config_path))
            elif plan.target.cli_path is not None:
                detail_parts.append(plan.target.cli_path)
            if plan.reason:
                detail_parts.append(plan.reason)
            if detail_parts:
                detail_label = QLabel(" — ".join(detail_parts), card)
                detail_label.setProperty("role", "muted")
                detail_label.setWordWrap(True)
                card_layout.addWidget(detail_label)

            if plan.manual_snippet and plan.action in ("refuse", "manual"):
                snippet_row = QHBoxLayout()
                snippet_btn = QPushButton(tr("wizard.step4.copy_snippet", lang), card)
                snippet_text = plan.manual_snippet
                snippet_btn.clicked.connect(
                    lambda _checked=False, s=snippet_text: self._copy_text_to_clipboard(s)
                )
                snippet_row.addWidget(snippet_btn)
                snippet_row.addStretch(1)
                card_layout.addLayout(snippet_row)

            self.clients_list_layout.addWidget(card)

            if plan.target.detected or plan.action in ("create", "add", "update"):
                preview_sections.append(
                    f"=== {plan.target.display_name} ({plan.action}) ===\n"
                    f"{plan.preview.rstrip()}"
                )

        self.clients_list_layout.addStretch(1)
        if not preview_sections:
            try:
                facts = self._controller.build_facts(
                    user_data_dir=self.selected_user_data_dir(),
                    midi_port=port,
                )
                preview_sections.append(render_claude_json(facts).rstrip())
            except Exception:
                pass
        self.client_preview_edit.setPlainText("\n\n".join(preview_sections))
        self.apply_clients_button.setEnabled(
            not self._applying_clients and any_actionable
        )
        self.clients_feedback_label.setText(self._clients_feedback_text)

    def _on_client_preview_toggled(self, checked: bool) -> None:
        self.client_preview_edit.setVisible(checked)
        self._update_client_preview_toggle_text()

    def _update_client_preview_toggle_text(self) -> None:
        key = (
            "wizard.step4.preview_hide"
            if self.client_preview_toggle.isChecked()
            else "wizard.step4.preview_toggle"
        )
        self.client_preview_toggle.setText(tr(key, self._language))

    def _copy_text_to_clipboard(self, text: str) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self._clients_feedback_text = tr("common.copied", self._language)
        self.clients_feedback_label.setText(self._clients_feedback_text)

    def _copy_other_client_config(self) -> None:
        port = self.selected_midi_port()
        if not port:
            self._clients_feedback_text = tr("wizard.step4.no_midi_port", self._language)
            self.clients_feedback_label.setText(self._clients_feedback_text)
            return
        try:
            facts = self._controller.build_facts(
                user_data_dir=self.selected_user_data_dir(),
                midi_port=port,
            )
            rendered = render_claude_json(facts)
        except (HostConfigurationError, SetupError, OSError, ValueError) as exc:
            self._clients_feedback_text = tr(
                "wizard.step4.apply_error",
                self._language,
                error=str(exc),
            )
            self.clients_feedback_label.setText(self._clients_feedback_text)
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(rendered)
        self._clients_feedback_text = tr("wizard.step4.config_copied", self._language)
        self.clients_feedback_label.setText(self._clients_feedback_text)

    def _apply_selected_clients(self) -> None:
        if self._applying_clients:
            return
        selected_ids = [
            client_id
            for client_id, checkbox in self._client_checkboxes.items()
            if checkbox.isEnabled() and checkbox.isChecked()
        ]
        if not selected_ids:
            self._clients_feedback_text = tr("wizard.step4.none_selected", self._language)
            self.clients_feedback_label.setText(self._clients_feedback_text)
            return

        port = self.selected_midi_port()
        user_data = self.selected_user_data_dir()
        self._applying_clients = True
        self.apply_clients_button.setEnabled(False)
        self._clients_feedback_text = tr("wizard.step4.applying", self._language)
        self.clients_feedback_label.setText(self._clients_feedback_text)

        def _done(results: Any) -> None:
            self._applying_clients = False
            typed_results: tuple[ClientMutationResult, ...] = tuple(results)
            parts = [
                f"{item.client_id}: {tr(f'client.mutation.{item.status}', self._language)}"
                for item in typed_results
            ]
            self._clients_feedback_text = tr(
                "wizard.step4.apply_done",
                self._language,
                summary=", ".join(parts),
            )
            self._refresh_client_plans()

        def _err(message: str) -> None:
            self._applying_clients = False
            self._clients_feedback_text = tr(
                "wizard.step4.apply_error",
                self._language,
                error=message,
            )
            self._refresh_client_plans()

        def _finished() -> None:
            if self._applying_clients:
                self._applying_clients = False
                self._render_client_cards()

        self._start_worker(
            lambda: self._controller.apply_clients(
                selected_ids,
                user_data_dir=user_data,
                midi_port=port,
            ),
            on_success=_done,
            on_error=_err,
            on_finished=_finished,
        )

    # --- Step 5 handlers ---

    def _render_step5_checklist(self) -> None:
        lang = self._language
        port = self.selected_midi_port() or "PostFader"
        keys = (
            "wizard.step5.checklist_1",
            "wizard.step5.checklist_2",
            "wizard.step5.checklist_3",
            "wizard.step5.checklist_4",
        )
        for label, key in zip(self.checklist_labels, keys):
            label.setText(tr(key, lang, port=port))

    def _on_doctor_details_toggled(self, checked: bool) -> None:
        self.doctor_details_edit.setVisible(checked)
        self._update_doctor_details_toggle_text()

    def _update_doctor_details_toggle_text(self) -> None:
        key = (
            "wizard.step5.tech_details_hide"
            if self.doctor_details_toggle.isChecked()
            else "wizard.step5.tech_details_show"
        )
        self.doctor_details_toggle.setText(tr(key, self._language))

    def _run_live_doctor(self) -> None:
        user_data = self.selected_user_data_dir()
        port = self.selected_midi_port()
        self.test_connection_button.setEnabled(False)
        self._doctor_error = None
        set_style_property(self.doctor_badge, "pill", "neutral")
        self.doctor_badge.setText(tr("wizard.step5.testing", self._language))
        self.doctor_message_label.setText("")

        def _done(report: Any) -> None:
            self._last_doctor_report = dict(report)
            self._render_doctor_result()

        def _err(message: str) -> None:
            self._doctor_error = message
            self._render_doctor_result()

        self._start_worker(
            lambda: self._controller.run_doctor(
                user_data_dir=user_data,
                midi_port=port,
            ),
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.test_connection_button.setEnabled(True),
        )

    def _render_doctor_result(self) -> None:
        lang = self._language
        if self._doctor_error is not None:
            set_style_property(self.doctor_badge, "pill", "error")
            self.doctor_badge.setText(tr("wizard.step5.test_failed", lang))
            self.doctor_message_label.setText(self._doctor_error)
            return

        report = self._last_doctor_report
        if report is None:
            set_style_property(self.doctor_badge, "pill", "neutral")
            self.doctor_badge.setText(tr("wizard.step5.not_tested", lang))
            self.doctor_message_label.setText("")
            self.doctor_details_edit.setPlainText("")
            return

        self.doctor_details_edit.setPlainText(
            sanitize_diagnostic_report(report, home=self._controller.home)
        )
        pill_kind, badge_text, detail_text = evaluate_doctor_report(report, lang)
        set_style_property(self.doctor_badge, "pill", pill_kind)
        self.doctor_badge.setText(badge_text)
        self.doctor_message_label.setText(detail_text)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._closing = True
        detach_tracked_workers(self._workers)
        super().closeEvent(event)
