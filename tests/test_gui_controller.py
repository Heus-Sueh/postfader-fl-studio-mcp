"""Hermetic unit tests for the Qt-free GUI core (i18n, controller, updates)."""

from __future__ import annotations

import importlib
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


class GuiCoreTests(unittest.TestCase):
    def test_gui_core_imports_without_pyside6(self) -> None:
        import pkgutil

        blocked = {
            name: value
            for name, value in sys.modules.items()
            if name == "PySide6" or name.startswith("PySide6.")
        }
        reloaded: list[object] = []
        try:
            with mock.patch.dict(
                sys.modules,
                {
                    "PySide6": None,
                    "PySide6.QtCore": None,
                    "PySide6.QtGui": None,
                    "PySide6.QtWidgets": None,
                },
            ):
                gui_pkg = importlib.import_module("fl_studio_mcp.gui")
                importlib.reload(gui_pkg)
                for info in pkgutil.walk_packages(
                    gui_pkg.__path__, "fl_studio_mcp.gui."
                ):
                    if info.name.endswith(".__main__"):
                        continue
                    mod = importlib.import_module(info.name)
                    importlib.reload(mod)
                    reloaded.append(mod)
                i18n_mod = importlib.import_module("fl_studio_mcp.gui.i18n")
                controller_mod = importlib.import_module("fl_studio_mcp.gui.controller")
                cleanup_mod = importlib.import_module("fl_studio_mcp.gui.cleanup")
                self.assertTrue(hasattr(i18n_mod, "tr"))
                self.assertTrue(hasattr(controller_mod, "GuiController"))
                self.assertTrue(hasattr(cleanup_mod, "cleanup_clients"))
        finally:
            for key, value in blocked.items():
                sys.modules[key] = value
            for mod in reloaded:
                name = getattr(mod, "__name__", "")
                if name in sys.modules:
                    importlib.reload(sys.modules[name])

    def test_i18n_locale_detection_persistence_and_completeness(self) -> None:
        from fl_studio_mcp.gui import i18n

        self.assertEqual(i18n.detect_default_language("pt_BR"), "pt-BR")
        self.assertEqual(i18n.detect_default_language("pt-PT"), "pt-BR")
        self.assertEqual(i18n.detect_default_language("PT_BR.UTF-8"), "pt-BR")
        self.assertEqual(i18n.detect_default_language("Portuguese_Brazil"), "pt-BR")
        self.assertEqual(i18n.detect_default_language("Portuguese_Portugal"), "pt-BR")
        self.assertEqual(i18n.detect_default_language("en_US"), "en")
        self.assertEqual(i18n.detect_default_language("fr_FR"), "en")
        with mock.patch.object(i18n.os, "name", "posix"):
            with mock.patch.object(i18n.locale, "getlocale", return_value=("en_US", "UTF-8")):
                with mock.patch.dict(os.environ, {}, clear=True):
                    self.assertEqual(i18n.detect_default_language(None), "en")
            with mock.patch.object(
                i18n.locale, "getlocale", return_value=("Portuguese_Brazil", "1252")
            ):
                self.assertEqual(i18n.detect_default_language(None), "pt-BR")

        fake_kernel32 = mock.Mock()
        fake_kernel32.GetUserDefaultUILanguage.return_value = 0x0416
        fake_windll = mock.Mock(kernel32=fake_kernel32)
        with mock.patch.object(i18n.os, "name", "nt"):
            with mock.patch.object(i18n.ctypes, "windll", fake_windll, create=True):
                with mock.patch.object(
                    i18n.locale, "getlocale", return_value=("English_United States", "1252")
                ):
                    self.assertEqual(i18n.detect_default_language(None), "pt-BR")

        self.assertEqual(
            set(i18n.TRANSLATIONS["pt-BR"]),
            set(i18n.TRANSLATIONS["en"]),
        )
        self.assertEqual(
            set(i18n.DIAGNOSTIC_MESSAGES["pt-BR"]),
            set(i18n.DIAGNOSTIC_MESSAGES["en"]),
        )
        placeholder_re = re.compile(r"\{[A-Za-z0-9_]+\}")
        for key in i18n.TRANSLATIONS["en"]:
            self.assertEqual(
                set(placeholder_re.findall(i18n.TRANSLATIONS["en"][key])),
                set(placeholder_re.findall(i18n.TRANSLATIONS["pt-BR"][key])),
                msg=f"Placeholder mismatch for key {key!r}",
            )

        self.assertNotEqual(
            i18n.translate_diagnostic_code("missing_bridge", "fallback", "pt-BR"),
            "fallback",
        )
        self.assertNotEqual(
            i18n.translate_diagnostic_code("stale_bridge", "fallback", "en"),
            "fallback",
        )
        self.assertEqual(
            i18n.translate_diagnostic_code("unknown_code_xyz", "fallback text", "pt-BR"),
            "fallback text",
        )

        with tempfile.TemporaryDirectory(prefix="postfader-i18n-") as raw:
            settings_path = Path(raw) / "gui-settings.json"
            self.assertEqual(
                i18n.load_language_preference(settings_path, fallback_locale="pt_BR"),
                "pt-BR",
            )
            settings_path.write_text('{"other_setting": true}\n', encoding="utf-8")
            i18n.save_language_preference(settings_path, "en")
            self.assertEqual(
                i18n.load_language_preference(settings_path, fallback_locale="pt_BR"),
                "en",
            )
            saved = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertTrue(saved["other_setting"])
            i18n.save_language_preference(settings_path, "pt-BR")
            self.assertEqual(
                i18n.load_language_preference(settings_path, fallback_locale="en_US"),
                "pt-BR",
            )
            self.assertEqual(
                i18n.tr("wizard.step_indicator", "pt-BR", current=2, total=5),
                "Etapa 2 de 5",
            )

    def test_update_check_up_to_date_update_available_and_untrusted_url_rejected(self) -> None:
        from fl_studio_mcp.gui.controller import check_github_release

        repo = "Heus-Sueh/postfader-fl-studio-mcp"
        newer_payload = json.dumps(
            {
                "tag_name": "v12.1.0",
                "name": "PostFader v12.1.0",
                "html_url": f"https://github.com/{repo}/releases/tag/v12.1.0",
            }
        ).encode("utf-8")
        res_new = check_github_release(
            "12.0.3",
            repo,
            fetcher=lambda _url: newer_payload,
        )
        self.assertEqual(res_new.status, "update_available")
        self.assertEqual(res_new.latest_version, "v12.1.0")
        self.assertEqual(
            res_new.release_url,
            f"https://github.com/{repo}/releases/tag/v12.1.0",
        )

        same_payload = json.dumps(
            {
                "tag_name": "v12.0.3",
                "html_url": f"https://github.com/{repo}/releases/tag/v12.0.3",
            }
        ).encode("utf-8")
        res_same = check_github_release("12.0.3", repo, fetcher=lambda _url: same_payload)
        self.assertEqual(res_same.status, "up_to_date")

        older_payload = json.dumps(
            {
                "tag_name": "v12.0.2",
                "html_url": f"https://github.com/{repo}/releases/tag/v12.0.2",
            }
        ).encode("utf-8")
        res_older = check_github_release("12.0.3", repo, fetcher=lambda _url: older_payload)
        self.assertEqual(res_older.status, "up_to_date")

        def _offline(_url: str) -> bytes:
            raise OSError("network unreachable")

        res_offline = check_github_release("12.0.3", repo, fetcher=_offline)
        self.assertEqual(res_offline.status, "error")
        self.assertIsNone(res_offline.release_url)

        res_bad_json = check_github_release("12.0.3", repo, fetcher=lambda _url: b"{bad")
        self.assertEqual(res_bad_json.status, "error")
        self.assertIsNone(res_bad_json.release_url)

        for bad_url in (
            "javascript:alert(1)",
            "http://evil.example/releases/tag/v12.1.0",
            "https://github.com/other/repo/releases/tag/v12.1.0",
            f"https://github.com/{repo}/releases/../../other/repo",
            f"https://github.com/{repo}/releases/%2e%2e/other/repo",
            f"https://github.com/{repo}/releases/tag/%2E%2E%2Fother",
            f"https://github.com/{repo}/releases\\..\\other",
        ):
            evil_payload = json.dumps(
                {"tag_name": "v12.1.0", "html_url": bad_url}
            ).encode("utf-8")
            res_evil = check_github_release("12.0.3", repo, fetcher=lambda _url: evil_payload)
            self.assertEqual(res_evil.status, "error")
            self.assertIsNone(res_evil.release_url)

        res_bad_repo = check_github_release("12.0.3", "../evil", fetcher=lambda _url: newer_payload)
        self.assertEqual(res_bad_repo.status, "error")
        self.assertIsNone(res_bad_repo.release_url)

        captured_requests: list[tuple[object, float]] = []

        class _FakeResponse:
            def __enter__(self) -> "_FakeResponse":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def read(self) -> bytes:
                return newer_payload

        def _fake_urlopen(req: object, timeout: float = 0.0) -> _FakeResponse:
            captured_requests.append((req, timeout))
            return _FakeResponse()

        with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            res_default = check_github_release("12.0.3", repo)
        self.assertEqual(res_default.status, "update_available")
        self.assertEqual(len(captured_requests), 1)
        req_obj, req_timeout = captured_requests[0]
        self.assertEqual(req_timeout, 8.0)
        self.assertEqual(
            getattr(req_obj, "full_url"),
            f"https://api.github.com/repos/{repo}/releases/latest",
        )
        self.assertEqual(
            req_obj.get_header("User-agent"),  # type: ignore[union-attr]
            "PostFader/12.0.3",
        )

    def test_controller_deploy_bridge_blocks_when_fl_studio_running(self) -> None:
        from fl_studio_mcp import bridge_install, setup_wizard
        from fl_studio_mcp.gui.controller import GuiController

        with tempfile.TemporaryDirectory(prefix="postfader-gui-flrun-") as raw:
            root = Path(raw)
            user_data = root / "FL Data"
            (user_data / "Settings" / "Hardware").mkdir(parents=True)
            controller = GuiController(
                install_root=root,
                interpreter=Path(sys.executable),
                running_fl_probe=lambda: (4321,),
                platform_name="win32",
            )
            with self.assertRaises(setup_wizard.SetupError):
                controller.deploy_bridge(user_data)
            self.assertFalse(bridge_install.target_path(os.fspath(user_data)).exists())

    def test_controller_dashboard_snapshot_and_sanitized_report(self) -> None:
        from fl_studio_mcp.gui.controller import (
            GuiController,
            load_install_manifest,
            sanitize_diagnostic_report,
        )

        with tempfile.TemporaryDirectory(prefix="postfader-gui-dash-") as raw:
            root = Path(raw)
            fake_home = root / "profile"
            appdata = fake_home / "AppData" / "Roaming"
            localappdata = fake_home / "AppData" / "Local"
            (appdata / "Claude").mkdir(parents=True)
            user_data = fake_home / "Documents" / "Image-Line" / "FL Studio"
            (user_data / "Settings" / "Hardware").mkdir(parents=True)

            install_root = root / "app"
            install_root.mkdir(parents=True)
            (install_root / "install-manifest.json").write_text(
                json.dumps(
                    {
                        "version": "12.0.3",
                        "python_version": "3.12.9",
                        "release_repository": "Heus-Sueh/postfader-fl-studio-mcp",
                        "layout_version": 1,
                    }
                ),
                encoding="utf-8",
            )
            manifest = load_install_manifest(install_root)
            self.assertEqual(manifest.version, "12.0.3")
            self.assertEqual(manifest.release_repository, "Heus-Sueh/postfader-fl-studio-mcp")

            controller = GuiController(
                install_root=install_root,
                interpreter=Path(sys.executable),
                midi_probe=lambda: {"in": ["PostFader Loop"], "out": ["PostFader Loop"]},
                running_fl_probe=lambda: (),
                platform_name="win32",
                appdata=appdata,
                localappdata=localappdata,
                home=fake_home,
                which=lambda _name: None,
            )

            before = controller.inspect_dashboard(
                user_data_dir=user_data,
                midi_port="PostFader Loop",
            )
            self.assertEqual(before.version, "12.0.3")
            self.assertTrue(before.user_data_exists)
            self.assertEqual(before.bridge_status, "missing")
            self.assertFalse(before.fl_studio_running)
            self.assertEqual(before.midi_choices, ("PostFader Loop",))
            self.assertFalse(before.is_configured)

            deploy_res = controller.deploy_bridge(user_data)
            self.assertTrue(deploy_res["changed"])
            apply_res = controller.apply_clients(
                ["claude_desktop_standard"],
                user_data_dir=user_data,
                midi_port="PostFader Loop",
            )
            self.assertEqual(len(apply_res), 1)
            self.assertEqual(apply_res[0].status, "created")

            config_json = json.loads(
                (appdata / "Claude" / "claude_desktop_config.json").read_text(encoding="utf-8")
            )
            self.assertNotIn(
                "FL_BRIDGE_ENABLE_WRITES",
                config_json["mcpServers"]["fl-studio"]["env"],
            )

            after = controller.inspect_dashboard(user_data_dir=user_data)
            self.assertEqual(after.bridge_status, "current")
            self.assertTrue(after.is_configured)

            fallback_manifest = load_install_manifest(root / "nonexistent-root")
            self.assertEqual(fallback_manifest.release_repository, "synopsys0/postfader-fl-studio-mcp")

            doctor_calls: list[dict[str, object]] = []

            def _fake_doctor(**kwargs: object) -> dict[str, object]:
                doctor_calls.append(dict(kwargs))
                return {"overall": "pass", "live": {"status": "connected", "bridge_mode": "read_only"}}

            doctor_controller = GuiController(
                install_root=install_root,
                interpreter=Path(sys.executable),
                midi_probe=lambda: {"in": ["PostFader Loop"], "out": ["PostFader Loop"]},
                doctor_collector=_fake_doctor,
                running_fl_probe=lambda: (),
                platform_name="win32",
            )
            doctor_out = doctor_controller.run_doctor(
                user_data_dir=user_data,
                midi_port="PostFader Loop",
            )
            self.assertEqual(doctor_out["overall"], "pass")
            self.assertEqual(len(doctor_calls), 1)
            doctor_env = doctor_calls[0]["environ"]
            assert isinstance(doctor_env, dict)
            self.assertEqual(doctor_env["FL_BRIDGE_ENABLE_WRITES"], "0")
            self.assertEqual(doctor_env["FL_BRIDGE_MIDI_PORT"], "PostFader Loop")

            update_res = controller.check_updates(
                fetcher=lambda _url: json.dumps(
                    {
                        "tag_name": "v12.0.3",
                        "html_url": "https://github.com/Heus-Sueh/postfader-fl-studio-mcp/releases/tag/v12.0.3",
                    }
                ).encode("utf-8")
            )
            self.assertEqual(update_res.status, "up_to_date")

            unknown_apply = controller.apply_clients(
                ["missing_client"],
                user_data_dir=user_data,
                midi_port="PostFader Loop",
            )
            self.assertEqual(unknown_apply[0].status, "refused")
            self.assertEqual(controller.unregister_client("missing_client").status, "refused")

            unreg = controller.unregister_client("claude_desktop_standard")
            self.assertEqual(unreg.status, "removed")
            self.assertTrue(unreg.changed)

            raw_doctor = {
                "overall": "pass",
                "paths": {
                    "user_data_root": os.fspath(user_data),
                    "bridge_script": os.fspath(
                        user_data / "Settings" / "Hardware" / "Universal Bridge" / "device_UniversalBridge.py"
                    ),
                },
                "failures": [],
            }
            sanitized_text = sanitize_diagnostic_report(raw_doctor, home=fake_home)
            self.assertNotIn(os.fspath(fake_home), sanitized_text)
            self.assertIn("<USER_HOME>", sanitized_text)
            parsed = json.loads(sanitized_text)
            self.assertTrue(parsed["paths"]["user_data_root"].startswith("<USER_HOME>"))

    def test_run_doctor_syncs_and_restores_bridge_client_globals_sequentially(self) -> None:
        from fl_studio_mcp import bridge_client
        from fl_studio_mcp.gui.controller import GuiController

        with tempfile.TemporaryDirectory(prefix="postfader-doctor-sync-") as raw:
            root = Path(raw)
            dir_a = root / "FL A"
            dir_b = root / "FL B"
            (dir_a / "Settings" / "Hardware").mkdir(parents=True)
            (dir_b / "Settings" / "Hardware").mkdir(parents=True)

            seen: list[tuple[str | None, bool, list[str], dict[str, tuple[float, bool]], str | None]] = []

            def _collector(**_kwargs: object) -> dict[str, object]:
                client = bridge_client.BridgeClient(timeout=1)
                seen.append(
                    (
                        bridge_client.MIDI_PORT,
                        bridge_client.MIDI_ENABLED,
                        list(bridge_client.MAILBOX_CANDIDATES),
                        dict(bridge_client._MIDI_PREFLIGHT),
                        client.midi_port,
                    )
                )
                return {"overall": "pass"}

            controller = GuiController(
                install_root=root,
                interpreter=Path(sys.executable),
                doctor_collector=_collector,
                platform_name="win32",
            )

            orig_port = bridge_client.MIDI_PORT
            orig_enabled = bridge_client.MIDI_ENABLED
            orig_candidates = list(bridge_client.MAILBOX_CANDIDATES)
            orig_preflight = dict(bridge_client._MIDI_PREFLIGHT)
            try:
                with mock.patch.dict(
                    os.environ,
                    {"FL_BRIDGE_ENABLE_MIDI": "0"},
                    clear=False,
                ):
                    os.environ.pop("FL_BRIDGE_MIDI_PORT", None)
                    os.environ.pop("FL_STUDIO_USER_DATA_DIR", None)
                    expected_restored_port = bridge_client.midi_port_query()
                    bridge_client.MIDI_PORT = expected_restored_port
                    bridge_client.MIDI_ENABLED = False
                    bridge_client._MIDI_PREFLIGHT["stale"] = (1.0, True)

                    controller.run_doctor(user_data_dir=dir_a, midi_port="Port Alpha")
                    self.assertEqual(bridge_client.MIDI_PORT, expected_restored_port)
                    self.assertFalse(bridge_client.MIDI_ENABLED)

                    bridge_client._MIDI_PREFLIGHT["stale2"] = (2.0, False)
                    controller.run_doctor(user_data_dir=dir_b, midi_port="Port Beta")
                    self.assertEqual(bridge_client.MIDI_PORT, expected_restored_port)
                    self.assertFalse(bridge_client.MIDI_ENABLED)
            finally:
                bridge_client.MIDI_PORT = orig_port
                bridge_client.MIDI_ENABLED = orig_enabled
                bridge_client.MAILBOX_CANDIDATES = orig_candidates
                bridge_client._MIDI_PREFLIGHT.clear()
                bridge_client._MIDI_PREFLIGHT.update(orig_preflight)

            self.assertEqual(len(seen), 2)
            self.assertEqual(seen[0][0], "Port Alpha")
            self.assertTrue(seen[0][1])
            self.assertIn(
                os.fspath(dir_a / "Settings" / "Hardware" / "Universal Bridge"),
                seen[0][2],
            )
            self.assertEqual(seen[0][3], {})
            self.assertEqual(seen[0][4], "Port Alpha")

            self.assertEqual(seen[1][0], "Port Beta")
            self.assertTrue(seen[1][1])
            self.assertIn(
                os.fspath(dir_b / "Settings" / "Hardware" / "Universal Bridge"),
                seen[1][2],
            )
            self.assertEqual(seen[1][3], {})
            self.assertEqual(seen[1][4], "Port Beta")

    def test_preferred_midi_port_uses_registered_client_over_alphabetical_choice(self) -> None:
        from fl_studio_mcp.gui.controller import GuiController

        with tempfile.TemporaryDirectory(prefix="postfader-pref-port-") as raw:
            root = Path(raw)
            fake_home = root / "profile"
            appdata = fake_home / "AppData" / "Roaming"
            localappdata = fake_home / "AppData" / "Local"
            (appdata / "Claude").mkdir(parents=True)
            user_data = fake_home / "Documents" / "Image-Line" / "FL Studio"
            (user_data / "Settings" / "Hardware").mkdir(parents=True)

            controller = GuiController(
                install_root=root,
                interpreter=Path(sys.executable),
                midi_probe=lambda: {
                    "in": ["Alpha Port", "Zulu Port"],
                    "out": ["Alpha Port", "Zulu Port"],
                },
                running_fl_probe=lambda: (),
                platform_name="win32",
                appdata=appdata,
                localappdata=localappdata,
                home=fake_home,
                which=lambda _name: None,
            )
            controller.apply_clients(
                ["claude_desktop_standard"],
                user_data_dir=user_data,
                midi_port="Zulu Port",
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("FL_BRIDGE_MIDI_PORT", None)
                snap = controller.inspect_dashboard(user_data_dir=user_data)
                self.assertEqual(snap.midi_choices, ("Alpha Port", "Zulu Port"))
                self.assertEqual(controller.preferred_midi_port(snap), "Zulu Port")

    def test_inspect_dashboard_degrades_unreadable_bridge_safely(self) -> None:
        from fl_studio_mcp import bridge_install
        from fl_studio_mcp.gui.controller import GuiController

        with tempfile.TemporaryDirectory(prefix="postfader-unreadable-bridge-") as raw:
            root = Path(raw)
            fake_home = root / "profile"
            appdata = fake_home / "AppData" / "Roaming"
            localappdata = fake_home / "AppData" / "Local"
            user_data = fake_home / "Documents" / "Image-Line" / "FL Studio"
            (user_data / "Settings" / "Hardware").mkdir(parents=True)

            controller = GuiController(
                install_root=root,
                interpreter=Path(sys.executable),
                midi_probe=lambda: {"in": ["Loop"], "out": ["Loop"]},
                running_fl_probe=lambda: (),
                platform_name="win32",
                appdata=appdata,
                localappdata=localappdata,
                home=fake_home,
                which=lambda _name: None,
            )
            expected_target = bridge_install.target_path(os.fspath(user_data))
            with mock.patch.object(
                controller,
                "plan_bridge",
                side_effect=OSError("permission denied"),
            ):
                snap = controller.inspect_dashboard(user_data_dir=user_data)
            self.assertEqual(snap.bridge_status, "unreadable")
            self.assertEqual(snap.bridge_target, expected_target)
            self.assertFalse(snap.is_configured)


class GuiCleanupTests(unittest.TestCase):
    def test_cleanup_unregisters_postfader_json_clients_and_preserves_conflicts(self) -> None:
        from fl_studio_mcp.gui.cleanup import cleanup_clients

        with tempfile.TemporaryDirectory(prefix="postfader-cleanup-clients-") as raw:
            root = Path(raw)
            fake_home = root / "profile"
            appdata = fake_home / "AppData" / "Roaming"
            localappdata = fake_home / "AppData" / "Local"

            claude_std_dir = appdata / "Claude"
            claude_std_dir.mkdir(parents=True)
            claude_std_cfg = claude_std_dir / "claude_desktop_config.json"
            claude_std_cfg.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "fl-studio": {
                                "command": "python",
                                "args": ["-m", "fl_studio_mcp.mcp_server"],
                                "env": {"FL_BRIDGE_MIDI_PORT": "PostFader Loop"},
                            },
                            "keep-me": {"command": "node", "args": ["keep.js"]},
                        },
                        "theme": "dark",
                    }
                ),
                encoding="utf-8",
            )

            msix_claude_dir = (
                localappdata
                / "Packages"
                / "Claude_pzs8sxrjxfjjc"
                / "LocalCache"
                / "Roaming"
                / "Claude"
            )
            msix_claude_dir.mkdir(parents=True)
            msix_cfg = msix_claude_dir / "claude_desktop_config.json"
            conflict_payload = {
                "mcpServers": {
                    "fl-studio": {
                        "command": "npx",
                        "args": ["-y", "unrelated-fl-mcp"],
                    }
                }
            }
            msix_cfg.write_text(json.dumps(conflict_payload), encoding="utf-8")

            cursor_dir = fake_home / ".cursor"
            cursor_dir.mkdir(parents=True)
            cursor_cfg = cursor_dir / "mcp.json"
            cursor_cfg.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "fl-studio": {
                                "command": "python",
                                "args": ["-m", "fl_studio_mcp.mcp_server"],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )

            codex_dir = fake_home / ".codex"
            codex_dir.mkdir(parents=True)
            codex_cfg = codex_dir / "config.toml"
            codex_original = '[mcp_servers.fl-studio]\ncommand = "python"\n'
            codex_cfg.write_text(codex_original, encoding="utf-8")

            def _fake_which(name: str) -> str | None:
                if name in {"codex", "claude"}:
                    return f"/mock/bin/{name}"
                return None

            with mock.patch("shutil.which", side_effect=_fake_which):
                summary = cleanup_clients(
                    appdata=appdata,
                    localappdata=localappdata,
                    home=fake_home,
                )

            self.assertTrue(summary["changed"])
            removed = summary["removed"]
            assert isinstance(removed, list)
            self.assertEqual(set(removed), {"claude_desktop_standard", "cursor"})

            refused = summary["refused"]
            assert isinstance(refused, list)
            self.assertEqual(refused, ["claude_desktop_msix"])

            updated_std = json.loads(claude_std_cfg.read_text(encoding="utf-8"))
            self.assertNotIn("fl-studio", updated_std["mcpServers"])
            self.assertIn("keep-me", updated_std["mcpServers"])
            self.assertEqual(updated_std["theme"], "dark")
            self.assertTrue(
                list(claude_std_dir.glob("claude_desktop_config.json.bak-*"))
            )

            updated_cursor = json.loads(cursor_cfg.read_text(encoding="utf-8"))
            self.assertNotIn("fl-studio", updated_cursor["mcpServers"])
            self.assertTrue(list(cursor_dir.glob("mcp.json.bak-*")))

            self.assertEqual(
                json.loads(msix_cfg.read_text(encoding="utf-8")),
                conflict_payload,
            )
            self.assertFalse(list(msix_claude_dir.glob("claude_desktop_config.json.bak-*")))

            self.assertEqual(codex_cfg.read_text(encoding="utf-8"), codex_original)
            manual_clients = summary["manual_clients"]
            assert isinstance(manual_clients, list)
            manual_ids = {entry["client_id"] for entry in manual_clients}
            self.assertEqual(manual_ids, {"codex", "claude_code"})
            commands_by_id = {
                entry["client_id"]: entry["command"] for entry in manual_clients
            }
            self.assertIn("codex mcp remove", commands_by_id["codex"])
            self.assertIn("claude mcp remove", commands_by_id["claude_code"])

    def test_cleanup_remove_bridge_creates_backup_and_is_idempotent(self) -> None:
        from fl_studio_mcp.gui.cleanup import remove_bridge

        with tempfile.TemporaryDirectory(prefix="postfader-cleanup-bridge-") as raw:
            root = Path(raw)
            user_data = root / "FL Studio"
            bridge_dir = user_data / "Settings" / "Hardware" / "Universal Bridge"
            bridge_dir.mkdir(parents=True)
            bridge_file = bridge_dir / "device_UniversalBridge.py"
            bridge_file.write_text("# bridge script\n", encoding="utf-8")
            sibling_file = bridge_dir / "custom_notes.txt"
            sibling_file.write_text("keep me\n", encoding="utf-8")

            first = remove_bridge(user_data_dir=user_data)
            self.assertTrue(first["changed"])
            self.assertEqual(first["status"], "removed")
            self.assertFalse(bridge_file.exists())
            backups = list(bridge_dir.glob("device_UniversalBridge.py.bak-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), "# bridge script\n")
            self.assertEqual(sibling_file.read_text(encoding="utf-8"), "keep me\n")

            second = remove_bridge(user_data_dir=user_data)
            self.assertFalse(second["changed"])
            self.assertEqual(second["status"], "absent")
            self.assertIsNone(second["backup"])
            self.assertEqual(len(list(bridge_dir.glob("device_UniversalBridge.py.bak-*"))), 1)

            # Symlinked bridge target must be refused without touching target bytes
            real_file = root / "outside.py"
            real_file.write_text("# outside\n", encoding="utf-8")
            try:
                bridge_file.symlink_to(real_file)
                symlink_created = True
            except (OSError, NotImplementedError):
                bridge_file.write_text("# simulated symlink\n", encoding="utf-8")
                symlink_created = False

            if symlink_created:
                refused = remove_bridge(user_data_dir=user_data)
            else:
                real_is_symlink = Path.is_symlink

                def _fake_is_symlink(self_path: Path) -> bool:
                    return self_path == bridge_file or real_is_symlink(self_path)

                with mock.patch.object(Path, "is_symlink", _fake_is_symlink):
                    refused = remove_bridge(user_data_dir=user_data)

            self.assertFalse(refused["changed"])
            self.assertEqual(refused["status"], "refused")
            self.assertEqual(real_file.read_text(encoding="utf-8"), "# outside\n")

    def test_cleanup_cli_exits_zero_with_json_summary(self) -> None:
        import io
        from contextlib import redirect_stdout
        from fl_studio_mcp.gui import cleanup

        with tempfile.TemporaryDirectory(prefix="postfader-cleanup-cli-") as raw:
            root = Path(raw)
            fake_home = root / "profile"
            appdata = fake_home / "AppData" / "Roaming"
            localappdata = fake_home / "AppData" / "Local"
            (appdata / "Claude").mkdir(parents=True)
            cfg = appdata / "Claude" / "claude_desktop_config.json"
            cfg.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "fl-studio": {
                                "command": "python",
                                "args": ["-m", "fl_studio_mcp.mcp_server"],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )

            stdout = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "APPDATA": os.fspath(appdata),
                        "LOCALAPPDATA": os.fspath(localappdata),
                        "HOME": os.fspath(fake_home),
                        "USERPROFILE": os.fspath(fake_home),
                    },
                ),
                mock.patch("pathlib.Path.home", return_value=fake_home),
                mock.patch("shutil.which", return_value=None),
                redirect_stdout(stdout),
            ):
                exit_code = cleanup.main(["--unregister-clients", "--json"])

            self.assertEqual(exit_code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertIn("clients", payload)
            self.assertEqual(payload["clients"]["removed"], ["claude_desktop_standard"])
            self.assertTrue(payload["clients"]["changed"])
            updated = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertNotIn("fl-studio", updated["mcpServers"])

            user_data = fake_home / "Documents" / "Image-Line" / "FL Studio"
            bridge_dir = user_data / "Settings" / "Hardware" / "Universal Bridge"
            bridge_dir.mkdir(parents=True)
            bridge_file = bridge_dir / "device_UniversalBridge.py"
            bridge_file.write_text("# bridge\n", encoding="utf-8")

            stdout_bridge = io.StringIO()
            with redirect_stdout(stdout_bridge):
                bridge_exit = cleanup.main(
                    [
                        "--remove-bridge",
                        "--user-data-dir",
                        os.fspath(user_data),
                        "--json",
                    ]
                )
            self.assertEqual(bridge_exit, 0)
            bridge_payload = json.loads(stdout_bridge.getvalue())
            self.assertEqual(bridge_payload["bridge"]["status"], "removed")
            self.assertTrue(bridge_payload["bridge"]["changed"])
            self.assertFalse(bridge_file.exists())

            with mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(cleanup.main([]), 2)

    def test_cleanup_manual_notice_file_and_user_data_dir_validation(self) -> None:
        import io
        from contextlib import redirect_stdout
        from fl_studio_mcp.gui import cleanup
        from fl_studio_mcp.host_config import HostConfigurationError

        with tempfile.TemporaryDirectory(prefix="postfader-cleanup-notice-") as raw:
            root = Path(raw)
            fake_home = root / "profile"
            appdata = fake_home / "AppData" / "Roaming"
            localappdata = fake_home / "AppData" / "Local"
            (appdata / "Claude").mkdir(parents=True)
            cfg = appdata / "Claude" / "claude_desktop_config.json"
            original_cfg = {
                "mcpServers": {
                    "fl-studio": {
                        "command": "python",
                        "args": ["-m", "fl_studio_mcp.mcp_server"],
                    }
                }
            }
            cfg.write_text(json.dumps(original_cfg), encoding="utf-8")

            # Whitespace-only user_data_dir must raise HostConfigurationError in remove_bridge()
            with self.assertRaises(HostConfigurationError):
                cleanup.remove_bridge(user_data_dir=Path("   "))

            # Invalid --user-data-dir must fail BEFORE mutating client configs
            for bad_dir in ("relative/fl-studio", "   "):
                stdout_err = io.StringIO()
                with (
                    mock.patch.dict(
                        os.environ,
                        {
                            "APPDATA": os.fspath(appdata),
                            "LOCALAPPDATA": os.fspath(localappdata),
                            "HOME": os.fspath(fake_home),
                            "USERPROFILE": os.fspath(fake_home),
                        },
                    ),
                    mock.patch("pathlib.Path.home", return_value=fake_home),
                    mock.patch("shutil.which", return_value=None),
                    redirect_stdout(stdout_err),
                ):
                    rc = cleanup.main(
                        [
                            "--unregister-clients",
                            "--remove-bridge",
                            "--user-data-dir",
                            bad_dir,
                            "--json",
                        ]
                    )
                self.assertEqual(rc, 1)
                self.assertEqual(json.loads(cfg.read_text(encoding="utf-8")), original_cfg)

            # Empty manual_clients must NOT create --manual-notice-file
            absent_notice = root / "absent-notice.txt"
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "APPDATA": os.fspath(appdata),
                        "LOCALAPPDATA": os.fspath(localappdata),
                        "HOME": os.fspath(fake_home),
                        "USERPROFILE": os.fspath(fake_home),
                    },
                ),
                mock.patch("pathlib.Path.home", return_value=fake_home),
                mock.patch("shutil.which", return_value=None),
                redirect_stdout(io.StringIO()),
            ):
                rc_no_cli = cleanup.main(
                    [
                        "--unregister-clients",
                        "--manual-notice-file",
                        os.fspath(absent_notice),
                    ]
                )
            self.assertEqual(rc_no_cli, 0)
            self.assertFalse(absent_notice.exists())

            # Detected CLI clients must write exact removal commands to --manual-notice-file
            notice_file = root / "manual-notice.txt"
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "APPDATA": os.fspath(appdata),
                        "LOCALAPPDATA": os.fspath(localappdata),
                        "HOME": os.fspath(fake_home),
                        "USERPROFILE": os.fspath(fake_home),
                    },
                ),
                mock.patch("pathlib.Path.home", return_value=fake_home),
                mock.patch(
                    "shutil.which",
                    side_effect=lambda name: f"/mock/{name}" if name in {"codex", "claude"} else None,
                ),
                redirect_stdout(io.StringIO()),
            ):
                rc_cli = cleanup.main(
                    [
                        "--unregister-clients",
                        "--manual-notice-file",
                        os.fspath(notice_file),
                    ]
                )
            self.assertEqual(rc_cli, 0)
            self.assertTrue(notice_file.is_file())
            notice_text = notice_file.read_text(encoding="utf-8")
            self.assertIn("Codex", notice_text)
            self.assertIn("codex mcp remove fl-studio", notice_text)
            self.assertIn("Claude Code", notice_text)
            self.assertIn("claude mcp remove --scope user fl-studio", notice_text)

            # Symlinked --manual-notice-file must be refused
            symlink_target = root / "outside-target.txt"
            symlink_target.write_text("keep-me\n", encoding="utf-8")
            symlink_notice = root / "symlink-notice.txt"
            try:
                symlink_notice.symlink_to(symlink_target)
                symlink_created = True
            except (OSError, NotImplementedError):
                symlink_created = False

            if symlink_created:
                with (
                    mock.patch.dict(
                        os.environ,
                        {
                            "APPDATA": os.fspath(appdata),
                            "LOCALAPPDATA": os.fspath(localappdata),
                            "HOME": os.fspath(fake_home),
                            "USERPROFILE": os.fspath(fake_home),
                        },
                    ),
                    mock.patch("pathlib.Path.home", return_value=fake_home),
                    mock.patch("shutil.which", return_value="/mock/codex"),
                    redirect_stdout(io.StringIO()),
                ):
                    rc_sym = cleanup.main(
                        [
                            "--unregister-clients",
                            "--manual-notice-file",
                            os.fspath(symlink_notice),
                            "--json",
                        ]
                    )
                self.assertEqual(rc_sym, 1)
                self.assertEqual(symlink_target.read_text(encoding="utf-8"), "keep-me\n")

    def test_custom_user_data_dir_persists_across_controller_and_cleanup(self) -> None:
        from contextlib import redirect_stdout
        import io
        from fl_studio_mcp import bridge_install
        from fl_studio_mcp.gui import cleanup
        from fl_studio_mcp.gui.controller import GuiController
        from fl_studio_mcp.gui.i18n import (
            load_language_preference,
            load_saved_user_data_dir,
            save_language_preference,
            save_user_data_dir,
        )

        with tempfile.TemporaryDirectory(prefix="postfader-custom-userdata-") as raw:
            root = Path(raw)
            fake_home = root / "home"
            appdata = root / "appdata"
            localappdata = root / "localappdata"
            (appdata / "Claude").mkdir(parents=True)
            custom_fl = root / "custom-drive" / "FL Studio"
            (custom_fl / "Settings" / "Hardware").mkdir(parents=True)
            default_fl = fake_home / "Documents" / "Image-Line" / "FL Studio"
            (default_fl / "Settings" / "Hardware").mkdir(parents=True)
            settings_file = appdata / "PostFader" / "gui-settings.json"

            # 1. Settings persistence preserves language and rejects relative paths
            save_language_preference(settings_file, "pt-BR")
            with self.assertRaises(ValueError):
                save_user_data_dir(settings_file, Path("relative/FL Studio"))
            save_user_data_dir(settings_file, custom_fl)
            self.assertEqual(load_saved_user_data_dir(settings_file), custom_fl)
            self.assertEqual(load_language_preference(settings_file), "pt-BR")

            # 2. Controller deploy_bridge persists custom user_data_dir and inspect_dashboard uses it
            settings_file2 = appdata / "PostFader" / "gui-settings-2.json"
            controller = GuiController(
                install_root=root,
                interpreter=Path(sys.executable),
                midi_probe=lambda: {"in": ["LoopMIDI"], "out": ["LoopMIDI"]},
                running_fl_probe=lambda: (),
                platform_name="win32",
                appdata=appdata,
                localappdata=localappdata,
                home=fake_home,
                which=lambda _cmd: None,
                settings_path=settings_file2,
            )
            with mock.patch.dict(os.environ, {"FL_STUDIO_USER_DATA_DIR": ""}, clear=False):
                controller.deploy_bridge(custom_fl)
                self.assertEqual(load_saved_user_data_dir(settings_file2), custom_fl)
                controller.apply_clients(
                    ["claude_desktop_standard"],
                    user_data_dir=custom_fl,
                    midi_port="LoopMIDI",
                )
                snapshot = controller.inspect_dashboard()
                self.assertEqual(snapshot.user_data_dir, custom_fl)
                self.assertEqual(snapshot.bridge_status, "current")
                self.assertTrue(snapshot.is_configured)

            # 3. cleanup.main with --settings-file removes bridge from custom_fl (not default_fl)
            default_bridge = bridge_install.target_path(os.fspath(default_fl))
            default_bridge.parent.mkdir(parents=True, exist_ok=True)
            default_bridge.write_text("# default untouched\n", encoding="utf-8")
            custom_bridge = bridge_install.target_path(os.fspath(custom_fl))
            self.assertTrue(custom_bridge.is_file())

            stdout_buf = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "FL_STUDIO_USER_DATA_DIR": "",
                        "APPDATA": os.fspath(appdata),
                        "LOCALAPPDATA": os.fspath(localappdata),
                        "HOME": os.fspath(fake_home),
                        "USERPROFILE": os.fspath(fake_home),
                    },
                    clear=False,
                ),
                mock.patch("pathlib.Path.home", return_value=fake_home),
                mock.patch("shutil.which", return_value=None),
                redirect_stdout(stdout_buf),
            ):
                rc = cleanup.main(
                    [
                        "--unregister-clients",
                        "--remove-bridge",
                        "--settings-file",
                        os.fspath(settings_file2),
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            payload = json.loads(stdout_buf.getvalue())
            self.assertEqual(payload["bridge"]["status"], "removed")
            self.assertEqual(Path(payload["bridge"]["target"]), custom_bridge)
            self.assertFalse(custom_bridge.exists())
            self.assertTrue(default_bridge.is_file())

            # 4. Fallback: when settings file lacks user_data_dir, cleanup infers it from
            #    registered Claude config BEFORE unregistering clients
            bridge_install.deploy(os.fspath(custom_fl))
            controller.apply_clients(
                ["claude_desktop_standard"],
                user_data_dir=custom_fl,
                midi_port="LoopMIDI",
            )
            empty_settings = appdata / "PostFader" / "missing-settings.json"
            stdout_buf2 = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "FL_STUDIO_USER_DATA_DIR": "",
                        "APPDATA": os.fspath(appdata),
                        "LOCALAPPDATA": os.fspath(localappdata),
                        "HOME": os.fspath(fake_home),
                        "USERPROFILE": os.fspath(fake_home),
                    },
                    clear=False,
                ),
                mock.patch("pathlib.Path.home", return_value=fake_home),
                mock.patch("shutil.which", return_value=None),
                redirect_stdout(stdout_buf2),
            ):
                rc2 = cleanup.main(
                    [
                        "--unregister-clients",
                        "--remove-bridge",
                        "--settings-file",
                        os.fspath(empty_settings),
                        "--json",
                    ]
                )
            self.assertEqual(rc2, 0)
            payload2 = json.loads(stdout_buf2.getvalue())
            self.assertEqual(payload2["bridge"]["status"], "removed")
            self.assertEqual(Path(payload2["bridge"]["target"]), custom_bridge)
            self.assertFalse(custom_bridge.exists())
            self.assertIn("claude_desktop_standard", payload2["clients"]["removed"])


class GuiPackagingAndEntryTests(unittest.TestCase):
    def test_gui_app_main_reports_missing_pyside6_cleanly(self) -> None:
        import io
        from contextlib import redirect_stderr
        from fl_studio_mcp.gui import app

        blocked = {
            name: value
            for name, value in sys.modules.items()
            if name == "PySide6" or name.startswith("PySide6.")
        }
        stderr = io.StringIO()
        try:
            with (
                mock.patch.dict(
                    sys.modules,
                    {
                        "PySide6": None,
                        "PySide6.QtCore": None,
                        "PySide6.QtGui": None,
                        "PySide6.QtWidgets": None,
                    },
                ),
                redirect_stderr(stderr),
            ):
                exit_code = app.main([])
        finally:
            for key, value in blocked.items():
                sys.modules[key] = value

        self.assertEqual(exit_code, 1)
        message = stderr.getvalue()
        self.assertIn("postfader-fl-studio-mcp[gui]", message)
        self.assertNotIn("Traceback", message)

    def test_theme_palette_and_workers_without_pyside6(self) -> None:
        from fl_studio_mcp.gui import theme

        for hex_color in (
            "#0d1117",
            "#161b22",
            "#1f2633",
            "#30363d",
            "#ffa53a",
            "#ff5c6c",
            "#2fd17a",
            "#ffd23f",
            "#9aa4b2",
            "#f4f6f9",
        ):
            self.assertIn(hex_color, theme.DARK_STYLESHEET)

        workers_mod = importlib.import_module("fl_studio_mcp.gui.workers")
        try:
            with mock.patch.dict(
                sys.modules,
                {"PySide6": None, "PySide6.QtCore": None},
            ):
                importlib.reload(workers_mod)
                with self.assertRaises(RuntimeError) as ctx:
                    workers_mod.TaskWorker(lambda: 42)
                self.assertIn("postfader-fl-studio-mcp[gui]", str(ctx.exception))
        finally:
            importlib.reload(workers_mod)

    def test_gui_app_main_dispatches_wizard_and_dashboard_with_mock_qt(self) -> None:
        import types
        from fl_studio_mcp.gui import app
        from fl_studio_mcp.gui.controller import DashboardSnapshot

        class _FakeQApplication:
            _instance: "_FakeQApplication | None" = None

            def __init__(self, argv: list[str]) -> None:
                self.argv = argv
                self.app_name = ""
                self.stylesheet = ""
                self.icon = None
                self.exec_calls = 0
                _FakeQApplication._instance = self

            @classmethod
            def instance(cls) -> "_FakeQApplication | None":
                return cls._instance

            def setApplicationName(self, name: str) -> None:
                self.app_name = name

            def setStyleSheet(self, qss: str) -> None:
                self.stylesheet = qss

            def setWindowIcon(self, icon: object) -> None:
                self.icon = icon

            def quit(self) -> None:
                return None

            def exec(self) -> int:
                self.exec_calls += 1
                return 0

        timer_calls: list[tuple[int, object]] = []

        class _FakeQTimer:
            @staticmethod
            def singleShot(msec: int, slot: object) -> None:
                timer_calls.append((msec, slot))

        class _FakeQIcon:
            def __init__(self, path: str) -> None:
                self.path = path

        fake_qtcore = types.ModuleType("PySide6.QtCore")
        fake_qtcore.QTimer = _FakeQTimer  # type: ignore[attr-defined]
        fake_qtgui = types.ModuleType("PySide6.QtGui")
        fake_qtgui.QIcon = _FakeQIcon  # type: ignore[attr-defined]
        fake_qtwidgets = types.ModuleType("PySide6.QtWidgets")
        fake_qtwidgets.QApplication = _FakeQApplication  # type: ignore[attr-defined]
        fake_pyside6 = types.ModuleType("PySide6")
        fake_pyside6.QtCore = fake_qtcore  # type: ignore[attr-defined]
        fake_pyside6.QtGui = fake_qtgui  # type: ignore[attr-defined]
        fake_pyside6.QtWidgets = fake_qtwidgets  # type: ignore[attr-defined]

        created_windows: list[tuple[str, dict[str, object]]] = []

        class _FakeWizard:
            def __init__(self, **kwargs: object) -> None:
                self.shown = False
                created_windows.append(("wizard", kwargs))

            def show(self) -> None:
                self.shown = True

        class _FakeDashboard:
            def __init__(self, **kwargs: object) -> None:
                self.shown = False
                created_windows.append(("dashboard", kwargs))

            def show(self) -> None:
                self.shown = True

        fake_wizard_mod = types.ModuleType("fl_studio_mcp.gui.wizard")
        fake_wizard_mod.SetupWizardWindow = _FakeWizard  # type: ignore[attr-defined]
        fake_dashboard_mod = types.ModuleType("fl_studio_mcp.gui.dashboard")
        fake_dashboard_mod.DashboardWindow = _FakeDashboard  # type: ignore[attr-defined]

        with tempfile.TemporaryDirectory(prefix="postfader-gui-app-") as raw:
            root = Path(raw)
            (root / "assets").mkdir()
            icon_file = root / "assets" / "postfader.ico"
            icon_file.write_text("fake-ico", encoding="utf-8")
            settings_file = root / "gui-settings.json"

            fake_snapshot_unconfigured = DashboardSnapshot(
                version="12.0.3",
                user_data_dir=root,
                user_data_exists=True,
                bridge_status="missing",
                bridge_target=root / "device_UniversalBridge.py",
                fl_studio_running=False,
                midi_choices=(),
                clients=(),
                is_configured=False,
            )
            fake_snapshot_configured = DashboardSnapshot(
                version="12.0.3",
                user_data_dir=root,
                user_data_exists=True,
                bridge_status="current",
                bridge_target=root / "device_UniversalBridge.py",
                fl_studio_running=False,
                midi_choices=("Loop",),
                clients=(),
                is_configured=True,
            )

            fake_controller = mock.Mock()
            fake_controller.inspect_dashboard.side_effect = [
                fake_snapshot_unconfigured,
                fake_snapshot_configured,
                fake_snapshot_configured,
            ]

            with (
                mock.patch.dict(
                    sys.modules,
                    {
                        "PySide6": fake_pyside6,
                        "PySide6.QtCore": fake_qtcore,
                        "PySide6.QtGui": fake_qtgui,
                        "PySide6.QtWidgets": fake_qtwidgets,
                        "fl_studio_mcp.gui.wizard": fake_wizard_mod,
                        "fl_studio_mcp.gui.dashboard": fake_dashboard_mod,
                    },
                ),
                mock.patch.object(app, "resolve_install_root", return_value=root),
                mock.patch.object(app, "default_settings_path", return_value=settings_file),
                mock.patch.object(app, "GuiController", return_value=fake_controller),
            ):
                rc1 = app.main(["--lang", "pt-BR", "--smoke-exit"])
                rc2 = app.main(["--lang", "en"])
                rc3 = app.main(["--first-run", "--lang", "en"])

            self.assertEqual((rc1, rc2, rc3), (0, 0, 0))
            self.assertEqual([kind for kind, _ in created_windows], ["wizard", "dashboard", "wizard"])
            self.assertEqual(created_windows[0][1]["language"], "pt-BR")
            self.assertEqual(created_windows[1][1]["language"], "en")
            self.assertEqual(len(timer_calls), 1)
            self.assertEqual(timer_calls[0][0], 50)
            qt_app = _FakeQApplication.instance()
            assert qt_app is not None
            self.assertEqual(qt_app.app_name, "PostFader")
            self.assertIn("#0d1117", qt_app.stylesheet)
            self.assertIsNotNone(qt_app.icon)
            self.assertEqual(qt_app.icon.path, os.fspath(icon_file))

    def test_pyproject_declares_optional_gui_extra_without_core_pyside6(self) -> None:
        try:
            import tomllib
        except ModuleNotFoundError:  # Python 3.10
            import tomli as tomllib

        repo_root = Path(__file__).resolve().parents[1]
        pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))

        core_deps = pyproject["project"]["dependencies"]
        self.assertFalse(
            any("PySide6" in dep for dep in core_deps),
            f"PySide6 must not be a core dependency: {core_deps!r}",
        )

        optional_gui = pyproject["project"]["optional-dependencies"]["gui"]
        self.assertTrue(
            any(dep.startswith("PySide6-Essentials") for dep in optional_gui),
            f"Expected PySide6-Essentials in [project.optional-dependencies].gui: {optional_gui!r}",
        )

        packages = pyproject["tool"]["setuptools"]["packages"]
        self.assertIn("fl_studio_mcp.gui", packages)


if __name__ == "__main__":
    unittest.main(verbosity=2)
