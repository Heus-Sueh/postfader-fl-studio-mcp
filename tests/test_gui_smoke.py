"""Headless PySide6 smoke tests and worker-detachment lifecycle tests."""

from __future__ import annotations

import importlib
import os
import sys
import tempfile
import threading
import time
import types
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
    doctor_collector: object | None = None,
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
        doctor_collector=(
            _fake_doctor if doctor_collector is None else doctor_collector  # type: ignore[arg-type]
        ),
        running_fl_probe=lambda: (),
        platform_name="win32",
        appdata=appdata,
        localappdata=localappdata,
        home=fake_home,
        which=lambda _name: None,
        settings_path=root / "gui-settings.json",
    )
    return controller, user_data


class GuiHelperLifecycleTests(unittest.TestCase):
    def test_start_and_detach_tracked_workers_without_owner_parenting(self) -> None:
        class _FakeSignal:
            def __init__(self) -> None:
                self._slots: list[object] = []

            def connect(self, slot: object) -> None:
                self._slots.append(slot)

            def disconnect(self, slot: object) -> None:
                if slot not in self._slots:
                    raise RuntimeError("not connected")
                self._slots.remove(slot)

            def emit(self, *args: object) -> None:
                for slot in list(self._slots):
                    slot(*args)  # type: ignore[operator]

        created_workers: list["_FakeTaskWorker"] = []

        class _FakeTaskWorker:
            def __init__(self, fn, parent=None) -> None:
                self.fn = fn
                self.parent = parent
                self.succeeded = _FakeSignal()
                self.failed = _FakeSignal()
                self.finished = _FakeSignal()
                self.running = False
                self.deleted = False
                self.wait_calls: list[int] = []
                created_workers.append(self)

            def start(self) -> None:
                self.running = True

            def isRunning(self) -> bool:
                return self.running

            def wait(self, timeout_ms: int) -> bool:
                self.wait_calls.append(timeout_ms)
                self.running = False
                return True

            def deleteLater(self) -> None:
                self.deleted = True

            def finish_with_value(self, value: object) -> None:
                self.running = False
                self.succeeded.emit(value)
                self.finished.emit()

        if _HAS_PYSIDE6:
            helpers = importlib.import_module("fl_studio_mcp.gui._ui_helpers")
            self._exercise_worker_detachment(helpers, _FakeTaskWorker)
            return

        fake_qtwidgets = types.ModuleType("PySide6.QtWidgets")
        fake_qtwidgets.QComboBox = object  # type: ignore[attr-defined]
        fake_qtwidgets.QWidget = object  # type: ignore[attr-defined]
        fake_pyside6 = types.ModuleType("PySide6")
        fake_pyside6.QtWidgets = fake_qtwidgets  # type: ignore[attr-defined]

        saved_modules = {
            name: sys.modules.get(name)
            for name in ("PySide6", "PySide6.QtWidgets", "fl_studio_mcp.gui._ui_helpers")
        }
        try:
            sys.modules["PySide6"] = fake_pyside6
            sys.modules["PySide6.QtWidgets"] = fake_qtwidgets
            sys.modules.pop("fl_studio_mcp.gui._ui_helpers", None)
            helpers = importlib.import_module("fl_studio_mcp.gui._ui_helpers")
            self._exercise_worker_detachment(helpers, _FakeTaskWorker)
        finally:
            for name, original in saved_modules.items():
                if original is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = original

    def _exercise_worker_detachment(self, helpers: object, fake_worker_cls: type) -> None:
        with mock.patch.object(helpers, "TaskWorker", fake_worker_cls):
            owner_workers: set[object] = set()
            closing = False
            results: list[object] = []
            finished_hits: list[bool] = []

            worker = helpers.start_tracked_worker(  # type: ignore[attr-defined]
                object(),
                owner_workers,
                lambda: closing,
                lambda: "ok",
                on_success=results.append,
                on_error=lambda _e: None,
                on_finished=lambda: finished_hits.append(True),
            )
            self.assertIsNone(worker.parent)
            self.assertIn(worker, owner_workers)
            self.assertIn(worker, helpers._LIVE_WORKERS)  # type: ignore[attr-defined]

            # Simulate closing owner while worker is still running
            closing = True
            helpers.detach_tracked_workers(owner_workers)  # type: ignore[attr-defined]
            self.assertEqual(owner_workers, set())
            self.assertIn(worker, helpers._LIVE_WORKERS)  # type: ignore[attr-defined]

            # Late completion must not call detached owner slots, but must free global state
            worker.finish_with_value("late-result")
            self.assertEqual(results, [])
            self.assertEqual(finished_hits, [])
            self.assertTrue(worker.deleted)
            self.assertNotIn(worker, helpers._LIVE_WORKERS)  # type: ignore[attr-defined]

            # Process-exit wait drains any still-running live worker
            worker2 = helpers.start_tracked_worker(  # type: ignore[attr-defined]
                object(),
                owner_workers,
                lambda: False,
                lambda: "ok2",
                on_success=results.append,
                on_error=lambda _e: None,
            )
            self.assertTrue(worker2.isRunning())
            helpers.wait_for_live_workers(timeout_ms=12000)  # type: ignore[attr-defined]
            self.assertEqual(worker2.wait_calls, [12000])
            self.assertEqual(helpers._LIVE_WORKERS, set())  # type: ignore[attr-defined]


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

    def test_wizard_step1_path_validation_deploy_guard_and_safe_close_with_slow_worker(self) -> None:
        from fl_studio_mcp.gui._ui_helpers import wait_for_live_workers
        from fl_studio_mcp.gui.wizard import SetupWizardWindow

        qt_app = _ensure_qt_app()
        with tempfile.TemporaryDirectory(prefix="postfader-smoke-guards-") as raw:
            root = Path(raw)
            deploy_started = threading.Event()
            deploy_release = threading.Event()
            doctor_started = threading.Event()
            doctor_release = threading.Event()

            def _slow_doctor(**_kwargs: object) -> dict[str, object]:
                doctor_started.set()
                doctor_release.wait(timeout=5.0)
                return {
                    "overall": "pass",
                    "live": {
                        "status": "connected",
                        "bridge_mode": "read_only",
                        "verified_writes_enabled": False,
                        "read_only_bridge": True,
                    },
                    "failures": [],
                }

            controller, user_data = _make_hermetic_controller(
                root,
                doctor_collector=_slow_doctor,
            )
            real_deploy = controller.deploy_bridge

            def _slow_deploy(target_dir: Path) -> dict[str, object]:
                deploy_started.set()
                deploy_release.wait(timeout=5.0)
                return real_deploy(target_dir)

            controller.deploy_bridge = _slow_deploy  # type: ignore[method-assign]

            wizard = SetupWizardWindow(
                controller=controller,
                language="en",
                settings_path=root / "gui-settings.json",
            )
            try:
                wizard.show()
                qt_app.processEvents()

                # Relative path must disable Next on Step 1
                wizard.user_data_edit.setText("relative/fl-studio")
                qt_app.processEvents()
                self.assertFalse(wizard.next_button.isEnabled())

                # Calling _copy_other_client_config with relative path must not raise
                wizard.go_to_step(3)
                qt_app.processEvents()
                wizard._copy_other_client_config()
                self.assertTrue(bool(wizard.clients_feedback_label.text()))

                # Restore valid absolute path and verify Step 3 button stays disabled while worker runs
                wizard.go_to_step(0)
                wizard.user_data_edit.setText(os.fspath(user_data))
                qt_app.processEvents()
                self.assertTrue(wizard.next_button.isEnabled())

                wizard.go_to_step(2)
                qt_app.processEvents()
                self.assertTrue(wizard.install_bridge_button.isEnabled())
                wizard.install_bridge_button.click()
                self.assertTrue(deploy_started.wait(timeout=2.0))
                self.assertFalse(wizard.install_bridge_button.isEnabled())
                wizard.set_language("pt-BR")
                qt_app.processEvents()
                self.assertFalse(wizard.install_bridge_button.isEnabled())
                deploy_release.set()
                _wait_for_workers(wizard, qt_app)
                self.assertEqual(wizard.bridge_status_pill.property("pill"), "ok")

                # Close while slow doctor worker is blocked -> must detach without hanging
                wizard.go_to_step(4)
                wizard.test_connection_button.click()
                self.assertTrue(doctor_started.wait(timeout=2.0))
                wizard.close()
                qt_app.processEvents()
                self.assertFalse(wizard.has_running_workers())
                self.assertIsNone(wizard._last_doctor_report)
            finally:
                deploy_release.set()
                doctor_release.set()
                wait_for_live_workers(timeout_ms=5000)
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
            ctrl.apply_clients(
                ["claude_desktop_standard"],
                user_data_dir=user_data,
                midi_port="PostFader Loop",
            )

            # Even with NO MIDI ports detected, disconnecting in dialog must refresh row state
            no_midi_ctrl, _ = _make_hermetic_controller(root, midi_choices=())
            dashboard = DashboardWindow(
                controller=no_midi_ctrl,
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
                    self.assertEqual(
                        next(
                            p.state
                            for p in dialog._plans
                            if p.target.client_id == "claude_desktop_standard"
                        ),
                        "current",
                    )
                    dialog._disconnect_client("claude_desktop_standard")
                    _wait_for_workers(dialog, qt_app)
                    self.assertEqual(
                        next(
                            p.state
                            for p in dialog._plans
                            if p.target.client_id == "claude_desktop_standard"
                        ),
                        "not_registered",
                    )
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

    def test_dashboard_doctor_guard_and_clients_dialog_mutating_lock(self) -> None:
        from fl_studio_mcp.gui._ui_helpers import wait_for_live_workers
        from fl_studio_mcp.gui.dashboard import DashboardWindow
        from fl_studio_mcp.gui.wizard import SetupWizardWindow

        qt_app = _ensure_qt_app()
        with tempfile.TemporaryDirectory(prefix="postfader-smoke-locks-") as raw:
            root = Path(raw)
            doctor_started = threading.Event()
            doctor_release = threading.Event()
            doctor_calls = 0

            def _slow_doctor(**_kwargs: object) -> dict[str, object]:
                nonlocal doctor_calls
                doctor_calls += 1
                doctor_started.set()
                doctor_release.wait(timeout=5.0)
                return {"overall": "pass", "live": {"status": "connected", "bridge_mode": "read_only", "verified_writes_enabled": False, "read_only_bridge": True}, "failures": []}

            controller, user_data = _make_hermetic_controller(
                root, doctor_collector=_slow_doctor
            )
            controller.deploy_bridge(user_data)
            snap = controller.inspect_dashboard(user_data_dir=user_data)
            with mock.patch.object(
                controller,
                "inspect_dashboard",
                side_effect=AssertionError("initial_snapshot should skip startup inspect"),
            ):
                wiz = SetupWizardWindow(
                    controller=controller,
                    language="en",
                    settings_path=root / "gui-settings.json",
                    initial_snapshot=snap,
                )
                wiz.close()
                qt_app.processEvents()
                dashboard = DashboardWindow(
                    controller=controller,
                    language="en",
                    settings_path=root / "gui-settings.json",
                    initial_snapshot=snap,
                )

            try:
                dashboard.show()
                qt_app.processEvents()
                dashboard._doctor_error = "stale error"
                dashboard._run_doctor()
                self.assertTrue(doctor_started.wait(timeout=2.0))
                self.assertFalse(dashboard.run_doctor_button.isEnabled())
                self.assertFalse(dashboard.export_diagnostics_button.isEnabled())
                self.assertIsNone(dashboard._doctor_error)
                # Concurrent calls must be ignored
                dashboard._run_doctor()
                dashboard._export_diagnostics()
                doctor_release.set()
                _wait_for_workers(dashboard, qt_app)
                self.assertEqual(doctor_calls, 1)
                self.assertTrue(dashboard.run_doctor_button.isEnabled())
                self.assertTrue(dashboard.export_diagnostics_button.isEnabled())

                # ClientsManagerDialog disables combo and buttons during mutation
                mutate_started = threading.Event()
                mutate_release = threading.Event()
                real_apply = controller.apply_clients

                def _slow_apply(*args: object, **kwargs: object):
                    mutate_started.set()
                    mutate_release.wait(timeout=5.0)
                    return real_apply(*args, **kwargs)  # type: ignore[arg-type]

                controller.apply_clients = _slow_apply  # type: ignore[method-assign]
                dialog = dashboard.build_clients_dialog()
                try:
                    dialog.show()
                    qt_app.processEvents()
                    dialog._connect_or_update("claude_desktop_standard")
                    self.assertTrue(mutate_started.wait(timeout=2.0))
                    self.assertTrue(dialog._mutating)
                    self.assertFalse(dialog.midi_combo.isEnabled())
                    mutate_release.set()
                    _wait_for_workers(dialog, qt_app)
                    self.assertFalse(dialog._mutating)
                    self.assertTrue(dialog.midi_combo.isEnabled())
                finally:
                    mutate_release.set()
                    dialog.close()
                    qt_app.processEvents()
            finally:
                doctor_release.set()
                dashboard.close()
                wait_for_live_workers(timeout_ms=5000)
                qt_app.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)
