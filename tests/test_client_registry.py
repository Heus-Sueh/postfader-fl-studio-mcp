"""Focused tests for the fail-closed Windows MCP client registry."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from fl_studio_mcp import client_config, client_registry, codex_installer


def _facts(root: Path) -> client_config.ClientConfigurationFacts:
    return client_config.configuration_facts(
        repository_root=root,
        interpreter=root / ".venv" / "Scripts" / "python.exe",
        user_data_dir=root / "FL Data",
        transport="automatic",
        platform_name="win32",
    )


def _completed(
    arguments: list[str],
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(arguments, returncode, stdout, stderr)


def _codex_server(
    facts: client_config.ClientConfigurationFacts,
    *,
    command: str | None = None,
) -> dict[str, object]:
    return {
        "name": facts.server_name,
        "enabled": True,
        "transport": {
            "type": "stdio",
            "command": command or os.fspath(facts.interpreter),
            "args": ["-m", "fl_studio_mcp.mcp_server"],
            "env": dict(facts.environment),
            "env_vars": [],
            "cwd": os.fspath(facts.repository_root),
        },
    }


@contextmanager
def _symlink_or_mock(
    path: Path,
    target: Path,
    *,
    target_is_directory: bool = False,
):
    """Create a real symlink when permitted, or simulate one on unprivileged Windows."""
    try:
        path.symlink_to(target, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError):
        if target_is_directory:
            (path / "LocalCache" / "Roaming" / "Claude").mkdir(
                parents=True, exist_ok=True
            )
        else:
            path.write_bytes(b'{"mcpServers": {}}\n')
        real_is_symlink = Path.is_symlink

        def _fake_is_symlink(self_path: Path) -> bool:
            return self_path == path or real_is_symlink(self_path)

        with mock.patch.object(Path, "is_symlink", _fake_is_symlink):
            yield
    else:
        yield


class ClientRegistryTests(unittest.TestCase):
    def test_discover_claude_desktop_standard_and_msix_both_listed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="postfader-discover-") as raw:
            base = Path(raw)
            appdata = base / "AppData" / "Roaming"
            localappdata = base / "AppData" / "Local"
            home = base / "Profile"

            (appdata / "Claude").mkdir(parents=True)
            msix_claude = (
                localappdata
                / "Packages"
                / "Claude_abc123"
                / "LocalCache"
                / "Roaming"
                / "Claude"
            )
            msix_claude.mkdir(parents=True)

            # A symlinked MSIX package must be ignored (both real symlinks and
            # the unprivileged-Windows fallback).
            symlink_target = base / "Claude_symlink_target"
            (symlink_target / "LocalCache" / "Roaming" / "Claude").mkdir(parents=True)
            symlink_pkg = localappdata / "Packages" / "Claude_symlink"
            fallback_pkg = localappdata / "Packages" / "Claude_symlink_fallback"
            with _symlink_or_mock(
                symlink_pkg, symlink_target, target_is_directory=True
            ):
                with mock.patch.object(
                    Path,
                    "symlink_to",
                    side_effect=OSError(
                        1314, "A required privilege is not held by the client"
                    ),
                ):
                    with _symlink_or_mock(
                        fallback_pkg, symlink_target, target_is_directory=True
                    ):
                        targets = client_registry.discover_windows_clients(
                            appdata=appdata,
                            localappdata=localappdata,
                            home=home,
                            which=lambda _name: None,
                        )

        by_kind: dict[str, list[client_registry.ClientTarget]] = {}
        for target in targets:
            by_kind.setdefault(target.kind, []).append(target)

        self.assertIn("claude_desktop_standard", by_kind)
        self.assertIn("claude_desktop_msix", by_kind)

        std = by_kind["claude_desktop_standard"][0]
        self.assertTrue(std.detected)
        self.assertTrue(std.is_json_managed)
        self.assertEqual(std.config_path, appdata / "Claude" / "claude_desktop_config.json")

        msix_targets = by_kind["claude_desktop_msix"]
        self.assertEqual(len(msix_targets), 1)
        msix = msix_targets[0]
        self.assertTrue(msix.detected)
        self.assertTrue(msix.is_json_managed)
        self.assertEqual(msix.config_path, msix_claude / "claude_desktop_config.json")

    def test_json_client_states_missing_not_registered_current_upgradeable_conflict_invalid(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="postfader-states-") as raw:
            root = Path(raw)
            facts = _facts(root / "repo")
            config_path = root / "Claude" / "claude_desktop_config.json"
            config_path.parent.mkdir(parents=True)
            target = client_registry.ClientTarget(
                client_id="claude_desktop_standard",
                kind="claude_desktop_standard",
                display_name="Claude Desktop",
                config_path=config_path,
                detected=True,
                is_json_managed=True,
            )

            # 1. Missing file -> missing_config / create
            plan = client_registry.plan_client_registration(target, facts)
            self.assertEqual(plan.state, "missing_config")
            self.assertEqual(plan.action, "create")

            # 2. Valid JSON with another server -> not_registered / add
            config_path.write_text(
                json.dumps({"mcpServers": {"other": {"command": "x"}}}),
                encoding="utf-8",
            )
            plan = client_registry.plan_client_registration(target, facts)
            self.assertEqual(plan.state, "not_registered")
            self.assertEqual(plan.action, "add")

            # 3. Identical entry -> current / noop
            config_path.write_text(
                client_config.render_claude_json(facts),
                encoding="utf-8",
            )
            plan = client_registry.plan_client_registration(target, facts)
            self.assertEqual(plan.state, "current")
            self.assertEqual(plan.action, "noop")

            # 4. Older PostFader entry -> upgradeable_postfader / update
            older_entry = {
                "mcpServers": {
                    "fl-studio": {
                        "command": os.fspath(root / "old-venv" / "python.exe"),
                        "args": ["-m", "fl_studio_mcp.mcp_server"],
                        "env": {"FL_STUDIO_USER_DATA_DIR": os.fspath(root / "FL Data")},
                    }
                }
            }
            config_path.write_text(json.dumps(older_entry), encoding="utf-8")
            plan = client_registry.plan_client_registration(target, facts)
            self.assertEqual(plan.state, "upgradeable_postfader")
            self.assertEqual(plan.action, "update")

            # 5. Unrelated server under fl-studio -> conflict / refuse
            conflict_entry = {
                "mcpServers": {
                    "fl-studio": {
                        "command": "npx",
                        "args": ["-y", "some-other-fl-server"],
                    }
                }
            }
            config_path.write_text(json.dumps(conflict_entry), encoding="utf-8")
            plan = client_registry.plan_client_registration(target, facts)
            self.assertEqual(plan.state, "conflict")
            self.assertEqual(plan.action, "refuse")

            # 5b. PostFader-shaped entry with FL_BRIDGE_ENABLE_WRITES -> conflict / refuse
            write_entry = {
                "mcpServers": {
                    "fl-studio": {
                        "command": os.fspath(facts.interpreter),
                        "args": ["-m", "fl_studio_mcp.mcp_server"],
                        "env": {"FL_BRIDGE_ENABLE_WRITES": "1"},
                    }
                }
            }
            config_path.write_text(json.dumps(write_entry), encoding="utf-8")
            plan = client_registry.plan_client_registration(target, facts)
            self.assertEqual(plan.state, "conflict")
            self.assertEqual(plan.action, "refuse")

            # 6a. Corrupt JSON -> invalid_json / refuse and bytes unchanged
            corrupt_bytes = b"{not valid json"
            config_path.write_bytes(corrupt_bytes)
            plan = client_registry.plan_client_registration(target, facts)
            self.assertEqual(plan.state, "invalid_json")
            self.assertEqual(plan.action, "refuse")
            result = client_registry.apply_client_registration(target, facts)
            self.assertEqual(result.status, "refused")
            self.assertFalse(result.changed)
            self.assertEqual(config_path.read_bytes(), corrupt_bytes)

            # 6b. JSONC with comments -> invalid_json / refuse and bytes unchanged
            jsonc_bytes = b'{\n  // comment\n  "mcpServers": {}\n}\n'
            config_path.write_bytes(jsonc_bytes)
            plan = client_registry.plan_client_registration(target, facts)
            self.assertEqual(plan.state, "invalid_json")
            self.assertEqual(plan.action, "refuse")
            result = client_registry.apply_client_registration(target, facts)
            self.assertEqual(result.status, "refused")
            self.assertFalse(result.changed)
            self.assertEqual(config_path.read_bytes(), jsonc_bytes)

            # 6c. Symlink -> invalid_json / refuse and symlink target bytes unchanged
            real_target = root / "real_target.json"
            real_target.write_bytes(b'{"mcpServers": {}}\n')
            config_path.unlink()
            with _symlink_or_mock(config_path, real_target):
                plan = client_registry.plan_client_registration(target, facts)
                self.assertEqual(plan.state, "invalid_json")
                self.assertEqual(plan.action, "refuse")
                result = client_registry.apply_client_registration(target, facts)
                self.assertEqual(result.status, "refused")
                self.assertFalse(result.changed)
                self.assertTrue(config_path.is_symlink())
                self.assertEqual(real_target.read_bytes(), b'{"mcpServers": {}}\n')

            # 6d. Simulated unprivileged Windows symlink fallback (OSError on symlink_to)
            if config_path.is_symlink() or config_path.exists():
                config_path.unlink()
            with mock.patch.object(
                Path,
                "symlink_to",
                side_effect=OSError(1314, "A required privilege is not held by the client"),
            ):
                with _symlink_or_mock(config_path, real_target):
                    plan = client_registry.plan_client_registration(target, facts)
                    self.assertEqual(plan.state, "invalid_json")
                    self.assertEqual(plan.action, "refuse")
                    result = client_registry.apply_client_registration(target, facts)
                    self.assertEqual(result.status, "refused")
                    self.assertFalse(result.changed)
                    self.assertTrue(config_path.is_symlink())

    def test_apply_json_preserves_other_servers_creates_backup_and_refuses_write_env(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="postfader-apply-") as raw:
            root = Path(raw)
            facts = _facts(root / "repo")
            config_path = root / ".cursor" / "mcp.json"
            config_path.parent.mkdir(parents=True)
            original_payload = {
                "mcpServers": {
                    "other": {"command": "x", "args": ["--flag"], "env": {"FOO": "bar"}}
                },
                "theme": "dark",
            }
            original_bytes = json.dumps(original_payload).encode("utf-8")
            config_path.write_bytes(original_bytes)

            target = client_registry.ClientTarget(
                client_id="cursor",
                kind="cursor",
                display_name="Cursor",
                config_path=config_path,
                detected=True,
                is_json_managed=True,
            )

            add_result = client_registry.apply_client_registration(target, facts)
            self.assertEqual(add_result.status, "added")
            self.assertTrue(add_result.changed)
            self.assertIsNotNone(add_result.backup_path)
            assert add_result.backup_path is not None
            self.assertTrue(add_result.backup_path.is_file())
            self.assertIn(".bak-", add_result.backup_path.name)
            self.assertEqual(add_result.backup_path.read_bytes(), original_bytes)

            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["theme"], "dark")
            self.assertEqual(saved["mcpServers"]["other"], original_payload["mcpServers"]["other"])
            self.assertEqual(saved["mcpServers"]["fl-studio"]["command"], os.fspath(facts.interpreter))
            self.assertNotIn(
                "FL_BRIDGE_ENABLE_WRITES",
                saved["mcpServers"]["fl-studio"]["env"],
            )

            # Update path also preserves "other" and creates a backup.
            newer_facts = client_config.configuration_facts(
                repository_root=root / "repo-v2",
                interpreter=root / "repo-v2" / ".venv" / "Scripts" / "python.exe",
                user_data_dir=root / "FL Data",
                transport="automatic",
                platform_name="win32",
            )
            before_update_bytes = config_path.read_bytes()
            update_result = client_registry.apply_client_registration(target, newer_facts)
            self.assertEqual(update_result.status, "updated")
            self.assertTrue(update_result.changed)
            assert update_result.backup_path is not None
            self.assertEqual(update_result.backup_path.read_bytes(), before_update_bytes)
            updated = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(
                updated["mcpServers"]["other"],
                original_payload["mcpServers"]["other"],
            )
            self.assertEqual(
                updated["mcpServers"]["fl-studio"]["command"],
                os.fspath(newer_facts.interpreter),
            )

            # Refuses any ClientConfigurationFacts containing FL_BRIDGE_ENABLE_WRITES.
            unsafe_facts = client_config.ClientConfigurationFacts(
                server_name=facts.server_name,
                repository_root=facts.repository_root,
                interpreter=facts.interpreter,
                environment={**facts.environment, "FL_BRIDGE_ENABLE_WRITES": "1"},
                transport=facts.transport,
            )
            with self.assertRaises(ValueError):
                client_registry.apply_client_registration(target, unsafe_facts)
            with self.assertRaises(ValueError):
                client_registry.plan_client_registration(target, unsafe_facts)

    def test_unregister_json_client_removes_only_postfader_entry_and_refuses_conflict(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="postfader-unreg-") as raw:
            root = Path(raw)
            facts = _facts(root / "repo")
            config_path = root / "Claude" / "claude_desktop_config.json"
            config_path.parent.mkdir(parents=True)

            initial = {
                "mcpServers": {
                    "other": {"command": "x"},
                    "fl-studio": {
                        "command": os.fspath(facts.interpreter),
                        "args": ["-m", "fl_studio_mcp.mcp_server"],
                        "cwd": os.fspath(facts.repository_root),
                        "env": dict(facts.environment),
                    },
                }
            }
            initial_bytes = json.dumps(initial).encode("utf-8")
            config_path.write_bytes(initial_bytes)

            target = client_registry.ClientTarget(
                client_id="claude_desktop_standard",
                kind="claude_desktop_standard",
                display_name="Claude Desktop",
                config_path=config_path,
                detected=True,
                is_json_managed=True,
            )

            removed = client_registry.unregister_json_client(target)
            self.assertEqual(removed.status, "removed")
            self.assertTrue(removed.changed)
            assert removed.backup_path is not None
            self.assertEqual(removed.backup_path.read_bytes(), initial_bytes)

            after = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(after["mcpServers"], {"other": {"command": "x"}})

            # Non-PostFader fl-studio entry is refused and file remains untouched.
            conflict = {
                "mcpServers": {
                    "other": {"command": "x"},
                    "fl-studio": {"command": "node", "args": ["custom.js"]},
                }
            }
            conflict_bytes = json.dumps(conflict).encode("utf-8")
            config_path.write_bytes(conflict_bytes)
            refused = client_registry.unregister_json_client(target)
            self.assertEqual(refused.status, "refused")
            self.assertFalse(refused.changed)
            self.assertIsNone(refused.backup_path)
            self.assertEqual(config_path.read_bytes(), conflict_bytes)

    def test_codex_delegates_to_codex_installer_and_claude_code_uses_scope_user(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="postfader-cli-") as raw:
            root = Path(raw)
            facts = _facts(root / "repo")

            codex_target = client_registry.ClientTarget(
                client_id="codex",
                kind="codex",
                display_name="Codex",
                config_path=root / ".codex" / "config.toml",
                detected=True,
                is_json_managed=False,
                cli_path="codex",
            )

            # Codex delegates to codex_installer.register_codex (add-only).
            codex_calls: list[tuple[list[str], dict[str, object]]] = []
            codex_responses = [
                _completed([], stdout="[]"),
                _completed([]),
                _completed([], stdout=json.dumps([_codex_server(facts)])),
            ]

            def codex_runner(arguments: list[str], **kwargs: object):
                codex_calls.append((arguments, kwargs))
                return codex_responses.pop(0)

            with mock.patch.object(
                codex_installer,
                "register_codex",
                wraps=codex_installer.register_codex,
            ) as wrapped_register:
                codex_plan = client_registry.plan_client_registration(
                    codex_target, facts, runner=codex_runner
                )
                self.assertEqual(codex_plan.state, "cli_available")
                self.assertEqual(codex_plan.action, "add")

                codex_added = client_registry.apply_client_registration(
                    codex_target, facts, runner=codex_runner
                )
                self.assertEqual(codex_added.status, "added")
                self.assertTrue(codex_added.changed)
                self.assertEqual(wrapped_register.call_count, 2)

            # Codex conflict is refused.
            conflict_server = _codex_server(facts, command="/other/python")
            conflict_result = client_registry.apply_client_registration(
                codex_target,
                facts,
                runner=lambda args, **_kw: _completed(
                    args, stdout=json.dumps([conflict_server])
                ),
            )
            self.assertEqual(conflict_result.status, "refused")
            self.assertFalse(conflict_result.changed)

            # Claude Code uses ["claude", "mcp", "add-json", "--scope", "user", "fl-studio", <json>]
            claude_target = client_registry.ClientTarget(
                client_id="claude_code",
                kind="claude_code",
                display_name="Claude Code",
                config_path=None,
                detected=True,
                is_json_managed=False,
                cli_path="claude",
            )
            cc_calls: list[tuple[list[str], dict[str, object]]] = []
            cc_responses = [
                _completed([], returncode=1, stderr="No MCP server found with name: fl-studio"),
                _completed([], returncode=0, stdout="Added stdio MCP server fl-studio"),
            ]

            def cc_runner(arguments: list[str], **kwargs: object):
                cc_calls.append((arguments, kwargs))
                return cc_responses.pop(0)

            cc_added = client_registry.apply_client_registration(
                claude_target, facts, runner=cc_runner
            )
            self.assertEqual(cc_added.status, "added")
            self.assertTrue(cc_added.changed)
            self.assertEqual(len(cc_calls), 2)
            self.assertEqual(cc_calls[0][0], ["claude", "mcp", "get", "fl-studio"])
            add_argv, add_kwargs = cc_calls[1]
            self.assertEqual(
                add_argv[:6],
                ["claude", "mcp", "add-json", "--scope", "user", "fl-studio"],
            )
            self.assertEqual(len(add_argv), 7)
            self.assertTrue(all("shell" not in kw for _args, kw in cc_calls))
            parsed_payload = json.loads(add_argv[6])
            self.assertEqual(parsed_payload["command"], os.fspath(facts.interpreter))
            self.assertEqual(parsed_payload["args"], ["-m", "fl_studio_mcp.mcp_server"])
            self.assertEqual(parsed_payload["cwd"], os.fspath(facts.repository_root))
            self.assertEqual(parsed_payload["env"], facts.environment)
            self.assertNotIn("FL_BRIDGE_ENABLE_WRITES", parsed_payload["env"])

            # Claude Code refuses when `claude mcp get fl-studio` reports a differing entry.
            differing_calls: list[list[str]] = []

            def differing_runner(arguments: list[str], **_kwargs: object):
                differing_calls.append(arguments)
                return _completed(
                    arguments,
                    returncode=0,
                    stdout=json.dumps({"command": "other-python", "args": []}),
                )

            cc_plan = client_registry.plan_client_registration(
                claude_target, facts, runner=differing_runner
            )
            self.assertEqual(cc_plan.state, "conflict")
            self.assertEqual(cc_plan.action, "refuse")

            cc_refused = client_registry.apply_client_registration(
                claude_target, facts, runner=differing_runner
            )
            self.assertEqual(cc_refused.status, "refused")
            self.assertFalse(cc_refused.changed)
            self.assertEqual(len(differing_calls), 2)

    def test_apply_create_current_and_cli_unavailable_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory(prefix="postfader-edge-") as raw:
            root = Path(raw)
            facts = _facts(root / "repo")
            config_path = root / "Claude" / "claude_desktop_config.json"
            config_path.parent.mkdir(parents=True)
            target = client_registry.ClientTarget(
                client_id="claude_desktop_standard",
                kind="claude_desktop_standard",
                display_name="Claude Desktop",
                config_path=config_path,
                detected=True,
                is_json_managed=True,
            )

            created = client_registry.apply_client_registration(target, facts)
            self.assertEqual(created.status, "created")
            self.assertTrue(created.changed)
            self.assertIsNone(created.backup_path)
            self.assertTrue(config_path.is_file())

            current = client_registry.apply_client_registration(target, facts)
            self.assertEqual(current.status, "current")
            self.assertFalse(current.changed)
            self.assertIsNone(current.backup_path)

            # Unavailable CLIs report cli_unavailable / manual.
            missing_codex = client_registry.ClientTarget(
                client_id="codex",
                kind="codex",
                display_name="Codex",
                config_path=root / ".codex" / "config.toml",
                detected=False,
                is_json_managed=False,
                cli_path=None,
            )
            codex_plan = client_registry.plan_client_registration(missing_codex, facts)
            self.assertEqual(codex_plan.state, "cli_unavailable")
            self.assertEqual(codex_plan.action, "manual")
            self.assertIn("[mcp_servers.fl-studio]", codex_plan.manual_snippet)
            codex_manual = client_registry.apply_client_registration(missing_codex, facts)
            self.assertEqual(codex_manual.status, "manual")
            self.assertFalse(codex_manual.changed)

            missing_cc = client_registry.ClientTarget(
                client_id="claude_code",
                kind="claude_code",
                display_name="Claude Code",
                config_path=None,
                detected=False,
                is_json_managed=False,
                cli_path=None,
            )
            cc_plan = client_registry.plan_client_registration(missing_cc, facts)
            self.assertEqual(cc_plan.state, "cli_unavailable")
            self.assertEqual(cc_plan.action, "manual")
            cc_manual = client_registry.apply_client_registration(missing_cc, facts)
            self.assertEqual(cc_manual.status, "manual")
            self.assertFalse(cc_manual.changed)

            # Claude Code matching text output is current / noop.
            present_cc = client_registry.ClientTarget(
                client_id="claude_code",
                kind="claude_code",
                display_name="Claude Code",
                config_path=None,
                detected=True,
                is_json_managed=False,
                cli_path="claude",
            )
            text_output = (
                "fl-studio:\n"
                "  Scope: User config\n"
                "  Type: stdio\n"
                f"  Command: {os.fspath(facts.interpreter)}\n"
                "  Args: -m fl_studio_mcp.mcp_server\n"
                "  Environment:\n"
                f"    FL_STUDIO_USER_DATA_DIR={facts.environment['FL_STUDIO_USER_DATA_DIR']}\n"
            )
            cc_current_plan = client_registry.plan_client_registration(
                present_cc,
                facts,
                runner=lambda args, **_kw: _completed(args, stdout=text_output),
            )
            self.assertEqual(cc_current_plan.state, "current")
            self.assertEqual(cc_current_plan.action, "noop")

            # Unregistering non-JSON client refuses; missing config is current.
            non_json_unreg = client_registry.unregister_json_client(present_cc)
            self.assertEqual(non_json_unreg.status, "refused")
            self.assertFalse(non_json_unreg.changed)

            missing_json_target = client_registry.ClientTarget(
                client_id="cursor",
                kind="cursor",
                display_name="Cursor",
                config_path=root / ".cursor" / "mcp.json",
                detected=False,
                is_json_managed=True,
            )
            missing_unreg = client_registry.unregister_json_client(missing_json_target)
            self.assertEqual(missing_unreg.status, "current")
            self.assertFalse(missing_unreg.changed)

    def test_discover_windows_clients_cursor_clis_multi_msix_and_case_guards(self) -> None:
        with tempfile.TemporaryDirectory(prefix="postfader-discover-ext-") as raw:
            base = Path(raw)
            appdata = base / "AppData" / "Roaming"
            localappdata = base / "AppData" / "Local"
            home = base / "Profile"
            home.mkdir(parents=True)

            # Cursor detected via AppData\Roaming\Cursor even without ~/.cursor
            (appdata / "Cursor").mkdir(parents=True)

            # Two distinct Claude_* MSIX packages -> disambiguated client_id & display_name
            for pkg_name in ("Claude_pkgA", "Claude_pkgB"):
                (
                    localappdata / "Packages" / pkg_name / "LocalCache" / "Roaming" / "Claude"
                ).mkdir(parents=True)

            targets = client_registry.discover_windows_clients(
                appdata=appdata,
                localappdata=localappdata,
                home=home,
                which=lambda name: f"C:\\Tools\\{name}.exe" if name in {"codex", "claude"} else None,
            )

        by_id = {target.client_id: target for target in targets}
        self.assertIn("cursor", by_id)
        self.assertTrue(by_id["cursor"].detected)
        self.assertEqual(by_id["cursor"].config_path, home / ".cursor" / "mcp.json")

        self.assertIn("codex", by_id)
        self.assertTrue(by_id["codex"].detected)
        self.assertEqual(by_id["codex"].cli_path, "C:\\Tools\\codex.exe")

        self.assertIn("claude_code", by_id)
        self.assertTrue(by_id["claude_code"].detected)
        self.assertEqual(by_id["claude_code"].cli_path, "C:\\Tools\\claude.exe")

        self.assertIn("claude_desktop_msix:Claude_pkgA", by_id)
        self.assertIn("claude_desktop_msix:Claude_pkgB", by_id)
        self.assertIn("Claude_pkgA", by_id["claude_desktop_msix:Claude_pkgA"].display_name)
        self.assertIn("Claude_pkgB", by_id["claude_desktop_msix:Claude_pkgB"].display_name)

        # Case-insensitive FL_BRIDGE_ENABLE_WRITES guard in _validate_facts and _is_postfader_entry
        facts = _facts(base / "repo")
        lower_write_facts = client_config.ClientConfigurationFacts(
            server_name=facts.server_name,
            repository_root=facts.repository_root,
            interpreter=facts.interpreter,
            environment={**facts.environment, "fl_bridge_enable_writes": "1"},
            transport=facts.transport,
        )
        with self.assertRaises(ValueError):
            client_registry._validate_facts(lower_write_facts)
        self.assertFalse(
            client_registry._is_postfader_entry(
                {
                    "args": ["-m", "fl_studio_mcp.mcp_server"],
                    "env": {"fl_bridge_enable_writes": "1"},
                }
            )
        )

        # _claude_code_matches_text stops env parsing on subsequent indented `Field: val=1` lines
        text_with_trailing_field = (
            "fl-studio:\n"
            "  Scope: User config\n"
            "  Type: stdio\n"
            f"  Command: {os.fspath(facts.interpreter)}\n"
            "  Args: -m fl_studio_mcp.mcp_server\n"
            "  Environment:\n"
            f"    FL_STUDIO_USER_DATA_DIR={facts.environment['FL_STUDIO_USER_DATA_DIR']}\n"
            "  Status: connected=true\n"
        )
        self.assertTrue(
            client_registry._claude_code_matches_text(text_with_trailing_field, facts)
        )

        # _is_real_dir catches OSError and returns False
        with mock.patch.object(Path, "is_symlink", side_effect=OSError("access denied")):
            self.assertFalse(client_registry._is_real_dir(base))


if __name__ == "__main__":
    unittest.main(verbosity=2)
