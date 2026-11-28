"""Headless PySide6 smoke tests for SetupWizardWindow, DashboardWindow, and app.main."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
if os.fspath(ROOT) not in sys.path:
    sys.path.insert(0, os.fspath(ROOT))

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    _HAS_PYSIDE6 = True
except ImportError:
    QApplication = None  # type: ignore[assignment, misc]
    _HAS_PYSIDE6 = False


def _ensure_qt_app():
    assert QApplication is not None
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    return QApplication(["postfader-gui-smoke"])


def _wait_for_workers(window: object, qt_app: object, timeout_seconds: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    has_workers = getattr(window, "has_running_workers")
    while has_workers() and time.monotonic() < deadline:
        qt_app.processEvents()  # type: ignore[attr-defined]
        time.sleep(0.01)
    qt_app.processEvents()  # type: ignore[attr-defined]
    if has_workers():
        raise AssertionError("background TaskWorker did not finish within timeout")


def _make_hermetic_controller(
    root: Path,
    *,
    midi_choices: tuple[str, ...] = ("PostFader Loop",),
    update_result: object | None = None,
):
    from fl_studio_mcp.gui.controller import GuiController, UpdateCheckResult

    fake_home = root / "profile"
    appdata = fake_home / "AppData" / "Roaming"
    localappdata = fake_home / "AppData" / "Local"
    (appdata / "Claude").mkdir(parents=True, exist_ok=True)
    user_data = fake_home / "Documents" / "Image-Line" / "FL Studio"
    (user_data / "Settings" / "Hardware").mkdir(parents=True, exist_ok=True)

    def _fake_doctor(**_kwargs: object) -> dict[str, object]:
        return {
            "overall": "pass",
            "paths": {"user_data_root": os.fspath(user_data)},
            "live": {
                "status": "connected",
                "bridge_mode": "read_only",
                "verified_writes_enabled": False,
                "read_only_bridge": True,
            },
            "failures": [],
        }

    class _SmokeController(GuiController):
        def check_updates(self, *, fetcher=None):  # type: ignore[override]
            del fetcher
            if update_result is not None:
                return update_result
            return UpdateCheckResult(
                status="up_to_date",
                current_version=self.manifest.version,
                latest_version=f"v{self.manifest.version}",
                release_url="https://github.com/synopsys0/postfader-fl-studio-mcp/releases/tag/v12.0.3",
            )

    controller = _SmokeController(
        install_root=root,
        interpreter=Path(sys.executable),
        midi_probe=lambda: {"in": list(midi_choices), "out": list(midi_choices)},
        doctor_collector=_fake_doctor,
        running_fl_probe=lambda: (),
        platform_name="win32",
        appdata=appdata,
        localappdata=localappdata,
        home=fake_home,
        which=lambda _name: None,
    )
    return controller, user_data


@unittest.skipUnless(_HAS_PYSIDE6, "PySide6 not installed")
class GuiSmokeTests(unittest.TestCase):
    def test_wizard_five_steps_render_and_language_switch(self) -> None:
        from fl_studio_mcp.gui import i18n
        from fl_studio_mcp.gui.wizard import SetupWizardWindow

        qt_app = _ensure_qt_app()
        with tempfile.TemporaryDirectory(prefix="postfader-smoke-wizard-") as raw:
            root = Path(raw)
            controller, user_data = _make_hermetic_controller(root)
            settings_path = root / "gui-settings.json"

            wizard = SetupWizardWindow(
                controller=controller,
                language="pt-BR",
                settings_path=settings_path,
            )
            try:
                completed_hits: list[bool] = []
                wizard.setup_completed.connect(lambda: completed_hits.append(True))
                wizard.show()
                qt_app.processEvents()

                wizard.user_data_edit.setText(os.fspath(user_data))
                qt_app.processEvents()

                self.assertEqual(wizard.stack.count(), 5)
                self.assertEqual(wizard.stack.currentIndex(), 0)
                self.assertEqual(
                    wizard.step1_title_label.text(),
                    i18n.tr("wizard.step1.title", "pt-BR"),
                )
                self.assertEqual(
                    wizard.step_label.text(),
                    i18n.tr("wizard.step_indicator", "pt-BR", current=1, total=5),
                )

                for expected_index in range(1, 5):
                    wizard.next_button.click()
                    qt_app.processEvents()
                    self.assertEqual(wizard.stack.currentIndex(), expected_index)
                    self.assertEqual(
                        wizard.step_label.text(),
                        i18n.tr(
                            "wizard.step_indicator",
                            "pt-BR",
                            current=expected_index + 1,
                            total=5,
                        ),
                    )
                    if expected_index == 3:
                        self.assertFalse(wizard.client_preview_edit.isVisible())
                        wizard.client_preview_toggle.click()
                        qt_app.processEvents()
                        self.assertTrue(wizard.client_preview_edit.isVisible())
                        preview_text = wizard.client_preview_edit.toPlainText()
                        self.assertIn("fl-studio", preview_text)
                        self.assertIn("PostFader Loop", preview_text)

                wizard.test_connection_button.click()
                _wait_for_workers(wizard, qt_app)
                self.assertEqual(
                    wizard.doctor_badge.text(),
                    i18n.tr("wizard.step5.connected_readonly", "pt-BR"),
                )
                self.assertEqual(wizard.doctor_badge.property("pill"), "ok")

                wizard.set_language("en")
                qt_app.processEvents()
                self.assertEqual(
                    wizard.step5_title_label.text(),
                    i18n.tr("wizard.step5.title", "en"),
                )
                self.assertEqual(
                    wizard.doctor_badge.text(),
                    i18n.tr("wizard.step5.connected_readonly", "en"),
                )
                self.assertEqual(
                    wizard.step1_title_label.text(),
                    i18n.tr("wizard.step1.title", "en"),
                )

                wizard.finish_button.click()
                qt_app.processEvents()
                self.assertEqual(completed_hits, [True])
            finally:
                wizard.close()
                qt_app.processEvents()

    def test_wizard_empty_midi_and_clients_manager_dialog(self) -> None:
        from fl_studio_mcp.gui.dashboard import DashboardWindow
        from fl_studio_mcp.gui.wizard import SetupWizardWindow

        qt_app = _ensure_qt_app()
        with tempfile.TemporaryDirectory(prefix="postfader-smoke-empty-midi-") as raw:
            root = Path(raw)
            empty_ctrl, _user_data = _make_hermetic_controller(root, midi_choices=())
            wizard = SetupWizardWindow(
                controller=empty_ctrl,
                language="en",
                settings_path=root / "gui-settings.json",
            )
            try:
                wizard.show()
                wizard.go_to_step(1)
                qt_app.processEvents()
                self.assertTrue(wizard.empty_midi_card.isVisible())
                self.assertFalse(wizard.next_button.isEnabled())
            finally:
                wizard.close()
                qt_app.processEvents()

            ctrl, user_data = _make_hermetic_controller(root)
            ctrl.deploy_bridge(user_data)
            dashboard = DashboardWindow(
                controller=ctrl,
                language="en",
                settings_path=root / "gui-settings.json",
            )
            try:
                dashboard.show()
                qt_app.processEvents()
                dialog = dashboard.build_clients_dialog()
                try:
                    dialog.show()
                    qt_app.processEvents()
                    dialog._connect_or_update("claude_desktop_standard")
                    _wait_for_workers(dialog, qt_app)
                    snapshot_after_connect = ctrl.inspect_dashboard(user_data_dir=user_data)
                    self.assertTrue(snapshot_after_connect.is_configured)
                    dialog._disconnect_client("claude_desktop_standard")
                    _wait_for_workers(dialog, qt_app)
                    snapshot_after_disconnect = ctrl.inspect_dashboard(user_data_dir=user_data)
                    self.assertFalse(snapshot_after_disconnect.is_configured)
                finally:
                    dialog.close()
                    qt_app.processEvents()
            finally:
                dashboard.close()
                qt_app.processEvents()

    def test_dashboard_renders_status_cards_and_update_check_button(self) -> None:
        from fl_studio_mcp.gui import i18n
        from fl_studio_mcp.gui.controller import UpdateCheckResult
        from fl_studio_mcp.gui.dashboard import DashboardWindow

        qt_app = _ensure_qt_app()
        with tempfile.TemporaryDirectory(prefix="postfader-smoke-dash-") as raw:
            root = Path(raw)
            update_result = UpdateCheckResult(
                status="update_available",
                current_version="12.0.3",
                latest_version="v12.1.0",
                release_url="https://github.com/Heus-Sueh/postfader-fl-studio-mcp/releases/tag/v12.1.0",
            )
            controller, user_data = _make_hermetic_controller(
                root,
                update_result=update_result,
            )
            controller.deploy_bridge(user_data)
            settings_path = root / "gui-settings.json"

            dashboard = DashboardWindow(
                controller=controller,
                language="pt-BR",
                settings_path=settings_path,
            )
            try:
                dashboard.show()
                qt_app.processEvents()
                self.assertEqual(
                    dashboard.bridge_card_title.text(),
                    i18n.tr("dashboard.card.bridge", "pt-BR"),
                )
                self.assertEqual(
                    dashboard.bridge_status_pill.text(),
                    i18n.tr("dashboard.card.bridge_current", "pt-BR"),
                )
                self.assertIn("PostFader Loop", dashboard.midi_detail_label.text())

                dashboard.set_language("en")
                qt_app.processEvents()
                self.assertEqual(
                    dashboard.title_label.text(),
                    i18n.tr("dashboard.title", "en"),
                )
                self.assertEqual(
                    dashboard.bridge_card_title.text(),
                    i18n.tr("dashboard.card.bridge", "en"),
                )
                self.assertEqual(i18n.load_language_preference(settings_path), "en")

                dashboard.set_language("pt-BR")
                qt_app.processEvents()
                self.assertEqual(
                    dashboard.title_label.text(),
                    i18n.tr("dashboard.title", "pt-BR"),
                )
                self.assertEqual(i18n.load_language_preference(settings_path), "pt-BR")

                dashboard.check_updates_button.click()
                _wait_for_workers(dashboard, qt_app)
                self.assertTrue(dashboard.update_banner.isVisible())
                self.assertIn("v12.1.0", dashboard.update_status_label.text())
                self.assertTrue(dashboard.open_release_button.isVisible())
            finally:
                dashboard.close()
                qt_app.processEvents()

    def test_app_smoke_exit_offscreen(self) -> None:
        from fl_studio_mcp.gui import app

        _ensure_qt_app()
        with tempfile.TemporaryDirectory(prefix="postfader-smoke-app-") as raw:
            root = Path(raw)
            controller, _user_data = _make_hermetic_controller(root)
            settings_path = root / "gui-settings.json"
            with (
                mock.patch.object(app, "resolve_install_root", return_value=root),
                mock.patch.object(app, "default_settings_path", return_value=settings_path),
                mock.patch.object(app, "GuiController", return_value=controller),
            ):
                exit_code = app.main(["--first-run", "--smoke-exit"])
            self.assertEqual(exit_code, 0)

    def test_window_coordinator_wizard_dashboard_roundtrip(self) -> None:
        from fl_studio_mcp.gui import app
        from fl_studio_mcp.gui.dashboard import DashboardWindow
        from fl_studio_mcp.gui.wizard import SetupWizardWindow

        qt_app = _ensure_qt_app()
        with tempfile.TemporaryDirectory(prefix="postfader-smoke-coord-") as raw:
            root = Path(raw)
            controller, _user_data = _make_hermetic_controller(root)
            settings_path = root / "gui-settings.json"
            coordinator = app._WindowCoordinator(
                controller=controller,
                language="pt-BR",
                settings_path=settings_path,
            )
            try:
                wizard = coordinator.show_wizard()
                qt_app.processEvents()
                self.assertIsInstance(wizard, SetupWizardWindow)
                en_idx = wizard.language_combo.findData("en")
                self.assertGreaterEqual(en_idx, 0)
                wizard.language_combo.setCurrentIndex(en_idx)
                qt_app.processEvents()
                self.assertEqual(coordinator.language, "en")

                wizard.finish_button.click()
                qt_app.processEvents()
                dashboard = coordinator.active_window
                self.assertIsInstance(dashboard, DashboardWindow)
                self.assertEqual(dashboard._language, "en")

                dashboard.rerun_wizard_button.click()
                qt_app.processEvents()
                self.assertIsInstance(coordinator.active_window, SetupWizardWindow)
            finally:
                if coordinator.active_window is not None:
                    coordinator.active_window.close()
                    qt_app.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)
