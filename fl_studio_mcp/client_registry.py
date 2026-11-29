"""Fail-closed Windows MCP client discovery, planning, and registration."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from . import codex_installer
from .client_config import (
    ClientConfigurationFacts,
    render_claude_json,
    render_codex_toml,
)
from .codex_installer import CodexRegistrationError, Runner


ClientKind = Literal[
    "claude_desktop_standard",
    "claude_desktop_msix",
    "cursor",
    "codex",
    "claude_code",
]
RegistrationState = Literal[
    "not_installed",
    "missing_config",
    "not_registered",
    "current",
    "upgradeable_postfader",
    "conflict",
    "invalid_json",
    "cli_available",
    "cli_unavailable",
]
PlanAction = Literal["create", "add", "update", "noop", "refuse", "manual"]
MutationStatus = Literal[
    "created",
    "added",
    "updated",
    "current",
    "removed",
    "refused",
    "manual",
]

_POSTFADER_ARGS = ["-m", "fl_studio_mcp.mcp_server"]
_WRITE_OPT_IN_ENV = "FL_BRIDGE_ENABLE_WRITES"


@dataclass(frozen=True)
class ClientTarget:
    client_id: str
    kind: ClientKind
    display_name: str
    config_path: Path | None
    detected: bool
    is_json_managed: bool
    cli_path: str | None = None


@dataclass(frozen=True)
class ClientRegistrationPlan:
    target: ClientTarget
    state: RegistrationState
    action: PlanAction
    preview: str
    reason: str | None = None
    manual_snippet: str = ""


@dataclass(frozen=True)
class ClientMutationResult:
    client_id: str
    status: MutationStatus
    changed: bool
    backup_path: Path | None = None
    reason: str | None = None
    manual_snippet: str = ""


def _resolve_windows_roots(
    *,
    appdata: Path | None,
    localappdata: Path | None,
    home: Path | None,
) -> tuple[Path, Path, Path]:
    resolved_home = home if home is not None else Path.home()
    if appdata is not None:
        resolved_appdata = appdata
    else:
        env_appdata = os.environ.get("APPDATA")
        resolved_appdata = (
            Path(env_appdata)
            if env_appdata
            else resolved_home / "AppData" / "Roaming"
        )
    if localappdata is not None:
        resolved_localappdata = localappdata
    else:
        env_localappdata = os.environ.get("LOCALAPPDATA")
        resolved_localappdata = (
            Path(env_localappdata)
            if env_localappdata
            else resolved_home / "AppData" / "Local"
        )
    return resolved_appdata, resolved_localappdata, resolved_home


def _is_real_dir(path: Path) -> bool:
    try:
        return not path.is_symlink() and path.is_dir()
    except OSError:
        return False


def _discover_claude_msix_dirs(localappdata: Path) -> list[Path]:
    packages_dir = localappdata / "Packages"
    if not _is_real_dir(packages_dir):
        return []
    discovered: list[Path] = []
    try:
        entries = sorted(packages_dir.iterdir(), key=lambda item: item.name)
    except OSError:
        return []
    for pkg in entries:
        if not pkg.name.startswith("Claude_") or not _is_real_dir(pkg):
            continue
        local_cache = pkg / "LocalCache"
        roaming = local_cache / "Roaming"
        claude_dir = roaming / "Claude"
        if (
            _is_real_dir(local_cache)
            and _is_real_dir(roaming)
            and _is_real_dir(claude_dir)
        ):
            discovered.append(claude_dir)
    return discovered


def discover_windows_clients(
    *,
    appdata: Path | None = None,
    localappdata: Path | None = None,
    home: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> tuple[ClientTarget, ...]:
    """Discover supported Windows MCP client locations and CLIs."""

    resolved_appdata, resolved_localappdata, resolved_home = _resolve_windows_roots(
        appdata=appdata,
        localappdata=localappdata,
        home=home,
    )

    targets: list[ClientTarget] = []

    std_dir = resolved_appdata / "Claude"
    targets.append(
        ClientTarget(
            client_id="claude_desktop_standard",
            kind="claude_desktop_standard",
            display_name="Claude Desktop",
            config_path=std_dir / "claude_desktop_config.json",
            detected=_is_real_dir(std_dir),
            is_json_managed=True,
        )
    )

    msix_dirs = _discover_claude_msix_dirs(resolved_localappdata)
    if not msix_dirs:
        targets.append(
            ClientTarget(
                client_id="claude_desktop_msix",
                kind="claude_desktop_msix",
                display_name="Claude Desktop (Microsoft Store)",
                config_path=None,
                detected=False,
                is_json_managed=True,
            )
        )
    else:
        for index, claude_dir in enumerate(msix_dirs):
            pkg_name = claude_dir.parents[2].name
            client_id = (
                "claude_desktop_msix"
                if len(msix_dirs) == 1
                else f"claude_desktop_msix:{pkg_name}"
            )
            display_name = (
                "Claude Desktop (Microsoft Store)"
                if index == 0 and len(msix_dirs) == 1
                else f"Claude Desktop (Microsoft Store: {pkg_name})"
            )
            targets.append(
                ClientTarget(
                    client_id=client_id,
                    kind="claude_desktop_msix",
                    display_name=display_name,
                    config_path=claude_dir / "claude_desktop_config.json",
                    detected=True,
                    is_json_managed=True,
                )
            )

    cursor_home_dir = resolved_home / ".cursor"
    cursor_appdata_dir = resolved_appdata / "Cursor"
    cursor_config = cursor_home_dir / "mcp.json"
    cursor_detected = (
        _is_real_dir(cursor_home_dir)
        or _is_real_dir(cursor_appdata_dir)
        or cursor_home_dir.is_symlink()
        or cursor_config.is_symlink()
    )
    targets.append(
        ClientTarget(
            client_id="cursor",
            kind="cursor",
            display_name="Cursor",
            config_path=cursor_config,
            detected=cursor_detected,
            is_json_managed=True,
        )
    )

    codex_cli = which("codex")
    targets.append(
        ClientTarget(
            client_id="codex",
            kind="codex",
            display_name="Codex",
            config_path=resolved_home / ".codex" / "config.toml",
            detected=codex_cli is not None,
            is_json_managed=False,
            cli_path=codex_cli,
        )
    )

    claude_cli = which("claude")
    targets.append(
        ClientTarget(
            client_id="claude_code",
            kind="claude_code",
            display_name="Claude Code",
            config_path=None,
            detected=claude_cli is not None,
            is_json_managed=False,
            cli_path=claude_cli,
        )
    )

    return tuple(targets)


def _validate_facts(facts: ClientConfigurationFacts) -> None:
    if not facts.server_name or not facts.server_name.strip():
        raise ValueError("server_name must not be empty")
    if any(key.upper() == _WRITE_OPT_IN_ENV for key in facts.environment):
        raise ValueError(
            "FL_BRIDGE_ENABLE_WRITES must never be present in MCP client configuration"
        )


def _expected_json_entry(facts: ClientConfigurationFacts) -> dict[str, Any]:
    return {
        "command": os.fspath(facts.interpreter),
        "args": list(_POSTFADER_ARGS),
        "cwd": os.fspath(facts.repository_root),
        "env": dict(facts.environment),
    }


def _is_postfader_entry(entry: object) -> bool:
    if not isinstance(entry, Mapping):
        return False
    if entry.get("args") != _POSTFADER_ARGS:
        return False
    env = entry.get("env")
    if env is None:
        return True
    if not isinstance(env, Mapping):
        return False
    return not any(
        isinstance(key, str) and key.upper() == _WRITE_OPT_IN_ENV for key in env
    )


def _load_json_object(
    config_path: Path,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read and strictly validate a JSON object config file.

    Returns ``(data, error_reason)``. ``data is None`` when the file does not
    exist (``error_reason is None``) or when validation failed (``error_reason``
    populated).
    """

    if config_path.is_symlink() or config_path.parent.is_symlink():
        return None, "refusing to read or modify a symlinked config path"
    if not os.path.lexists(config_path):
        return None, None
    if not config_path.is_file():
        return None, "config path exists but is not a regular file"
    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"could not read config file: {exc}"
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        return None, f"config file is not strict JSON: {exc.msg}"
    if not isinstance(parsed, dict):
        return None, "config root must be a JSON object"
    servers = parsed.get("mcpServers")
    if "mcpServers" in parsed and not isinstance(servers, dict):
        return None, "'mcpServers' must be a JSON object"
    return parsed, None


def _create_backup(config_path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base_name = f"{config_path.name}.bak-{stamp}"
    backup_path = config_path.with_name(base_name)
    suffix_index = 1
    while os.path.lexists(backup_path):
        backup_path = config_path.with_name(f"{base_name}.{suffix_index}")
        suffix_index += 1
    shutil.copy2(config_path, backup_path)
    return backup_path


def _atomic_write_text(destination: Path, content: str) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=destination.parent,
            prefix=f".{destination.name}.tmp-",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, destination)
    except Exception:
        if tmp_path is not None and os.path.lexists(tmp_path):
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _plan_json_client(
    target: ClientTarget,
    facts: ClientConfigurationFacts,
) -> tuple[ClientRegistrationPlan, dict[str, Any] | None]:
    manual_snippet = render_claude_json(facts)
    if not target.detected or target.config_path is None:
        return (
            ClientRegistrationPlan(
                target=target,
                state="not_installed",
                action="refuse",
                preview=manual_snippet,
                reason=f"{target.display_name} was not detected",
                manual_snippet=manual_snippet,
            ),
            None,
        )

    data, error = _load_json_object(target.config_path)
    if error is not None:
        return (
            ClientRegistrationPlan(
                target=target,
                state="invalid_json",
                action="refuse",
                preview=manual_snippet,
                reason=error,
                manual_snippet=manual_snippet,
            ),
            None,
        )
    if data is None:
        return (
            ClientRegistrationPlan(
                target=target,
                state="missing_config",
                action="create",
                preview=manual_snippet,
                manual_snippet=manual_snippet,
            ),
            None,
        )

    raw_servers = data.get("mcpServers")
    servers: dict[str, Any] = raw_servers if isinstance(raw_servers, dict) else {}
    expected = _expected_json_entry(facts)
    if facts.server_name not in servers:
        preview_data = dict(data)
        preview_servers = dict(servers)
        preview_servers[facts.server_name] = expected
        preview_data["mcpServers"] = preview_servers
        return (
            ClientRegistrationPlan(
                target=target,
                state="not_registered",
                action="add",
                preview=json.dumps(preview_data, indent=2) + "\n",
                manual_snippet=manual_snippet,
            ),
            data,
        )

    existing = servers[facts.server_name]
    if existing == expected:
        return (
            ClientRegistrationPlan(
                target=target,
                state="current",
                action="noop",
                preview=json.dumps(data, indent=2) + "\n",
                manual_snippet=manual_snippet,
            ),
            data,
        )

    if _is_postfader_entry(existing):
        preview_data = dict(data)
        preview_servers = dict(servers)
        preview_servers[facts.server_name] = expected
        preview_data["mcpServers"] = preview_servers
        return (
            ClientRegistrationPlan(
                target=target,
                state="upgradeable_postfader",
                action="update",
                preview=json.dumps(preview_data, indent=2) + "\n",
                manual_snippet=manual_snippet,
            ),
            data,
        )

    return (
        ClientRegistrationPlan(
            target=target,
            state="conflict",
            action="refuse",
            preview=manual_snippet,
            reason=(
                f"existing '{facts.server_name}' entry in {target.config_path.name} "
                "is not a PostFader stdio server"
            ),
            manual_snippet=manual_snippet,
        ),
        data,
    )


def _run_cli(
    runner: Runner,
    arguments: list[str],
) -> subprocess.CompletedProcess[str]:
    return runner(
        arguments,
        check=False,
        capture_output=True,
        text=True,
    )


def _claude_code_payload(facts: ClientConfigurationFacts) -> dict[str, Any]:
    return _expected_json_entry(facts)


def _claude_code_matches_json(
    data: Mapping[str, Any],
    facts: ClientConfigurationFacts,
) -> bool:
    entry: Mapping[str, Any] = data
    transport = data.get("transport")
    if isinstance(transport, Mapping):
        entry = transport
    entry_type = entry.get("type")
    if entry_type not in (None, "stdio"):
        return False
    return (
        entry.get("command") == os.fspath(facts.interpreter)
        and entry.get("args") == _POSTFADER_ARGS
        and entry.get("env", {}) == facts.environment
        and entry.get("cwd") in (None, os.fspath(facts.repository_root))
    )


def _claude_code_matches_text(
    stdout: str,
    facts: ClientConfigurationFacts,
) -> bool:
    fields: dict[str, str] = {}
    env_values: dict[str, str] = {}
    in_env = False
    for raw_line in stdout.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if in_env:
            if (
                raw_line.startswith((" ", "\t"))
                and "=" in stripped
                and ":" not in stripped.split("=", 1)[0]
            ):
                key, value = stripped.split("=", 1)
                env_values[key.strip()] = value.strip()
                continue
            in_env = False
        if ":" not in stripped:
            continue
        label, value = stripped.split(":", 1)
        normalized = label.strip().lower()
        cleaned = value.strip()
        if normalized == "environment":
            in_env = True
            continue
        fields[normalized] = cleaned

    if "command" not in fields:
        return False
    entry_type = fields.get("type")
    if entry_type is not None and entry_type.lower() != "stdio":
        return False
    expected_args = " ".join(_POSTFADER_ARGS)
    if fields.get("args") != expected_args:
        return False
    if fields.get("command") != os.fspath(facts.interpreter):
        return False
    if "cwd" in fields and fields["cwd"] != os.fspath(facts.repository_root):
        return False
    return env_values == facts.environment


def _claude_code_entry_matches(
    stdout: str,
    facts: ClientConfigurationFacts,
) -> bool:
    text = stdout.strip()
    if not text:
        return False
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return _claude_code_matches_text(text, facts)
    if isinstance(parsed, Mapping):
        return _claude_code_matches_json(parsed, facts)
    return False


def _is_claude_not_found(completed: subprocess.CompletedProcess[str]) -> bool:
    detail = f"{completed.stderr or ''}\n{completed.stdout or ''}".lower()
    return any(
        marker in detail
        for marker in ("not found", "no mcp server", "does not exist")
    )


def _plan_codex(
    target: ClientTarget,
    facts: ClientConfigurationFacts,
    *,
    runner: Runner | None,
) -> ClientRegistrationPlan:
    codex_command = target.cli_path or "codex"
    planned = codex_installer.register_codex(
        facts,
        apply=False,
        codex_command=codex_command,
        runner=runner,
    )
    manual_toml = str(planned.get("manual_toml") or render_codex_toml(facts))
    preview = codex_installer.render_registration_plan(facts)
    if target.cli_path is None and runner is None:
        return ClientRegistrationPlan(
            target=target,
            state="cli_unavailable",
            action="manual",
            preview=preview,
            reason="Codex CLI was not found",
            manual_snippet=manual_toml,
        )
    return ClientRegistrationPlan(
        target=target,
        state="cli_available",
        action="add",
        preview=preview,
        manual_snippet=manual_toml,
    )


def _plan_claude_code(
    target: ClientTarget,
    facts: ClientConfigurationFacts,
    *,
    runner: Runner | None,
) -> ClientRegistrationPlan:
    manual_snippet = render_claude_json(facts)
    preview = json.dumps(_claude_code_payload(facts), indent=2, sort_keys=True) + "\n"
    if target.cli_path is None and runner is None:
        return ClientRegistrationPlan(
            target=target,
            state="cli_unavailable",
            action="manual",
            preview=preview,
            reason="Claude Code CLI was not found",
            manual_snippet=manual_snippet,
        )

    cli = target.cli_path or "claude"
    active_runner = runner if runner is not None else subprocess.run
    try:
        completed = _run_cli(active_runner, [cli, "mcp", "get", facts.server_name])
    except FileNotFoundError:
        return ClientRegistrationPlan(
            target=target,
            state="cli_unavailable",
            action="manual",
            preview=preview,
            reason="Claude Code CLI was not found",
            manual_snippet=manual_snippet,
        )
    except OSError as exc:
        return ClientRegistrationPlan(
            target=target,
            state="cli_unavailable",
            action="refuse",
            preview=preview,
            reason=f"could not run Claude Code CLI: {exc}",
            manual_snippet=manual_snippet,
        )

    if completed.returncode != 0:
        if _is_claude_not_found(completed):
            return ClientRegistrationPlan(
                target=target,
                state="not_registered",
                action="add",
                preview=preview,
                manual_snippet=manual_snippet,
            )
        detail = (
            completed.stderr or completed.stdout or "unknown Claude Code CLI error"
        ).strip()
        return ClientRegistrationPlan(
            target=target,
            state="conflict",
            action="refuse",
            preview=preview,
            reason=f"could not inspect existing Claude Code MCP servers: {detail}",
            manual_snippet=manual_snippet,
        )

    if _claude_code_entry_matches(completed.stdout, facts):
        return ClientRegistrationPlan(
            target=target,
            state="current",
            action="noop",
            preview=preview,
            manual_snippet=manual_snippet,
        )

    return ClientRegistrationPlan(
        target=target,
        state="conflict",
        action="refuse",
        preview=preview,
        reason=(
            f"an existing Claude Code MCP server named '{facts.server_name}' "
            "has different settings"
        ),
        manual_snippet=manual_snippet,
    )


def plan_client_registration(
    target: ClientTarget,
    facts: ClientConfigurationFacts,
    *,
    runner: Runner | None = None,
) -> ClientRegistrationPlan:
    """Inspect a client target and return a fail-closed registration plan."""

    _validate_facts(facts)
    if target.is_json_managed:
        plan, _data = _plan_json_client(target, facts)
        return plan
    if target.kind == "codex":
        return _plan_codex(target, facts, runner=runner)
    if target.kind == "claude_code":
        return _plan_claude_code(target, facts, runner=runner)
    raise ValueError(f"unsupported client kind: {target.kind!r}")


def _apply_json_client(
    target: ClientTarget,
    facts: ClientConfigurationFacts,
) -> ClientMutationResult:
    plan, existing_data = _plan_json_client(target, facts)
    if plan.action == "noop":
        return ClientMutationResult(
            client_id=target.client_id,
            status="current",
            changed=False,
            reason=plan.reason,
            manual_snippet=plan.manual_snippet,
        )
    if plan.action in ("refuse", "manual"):
        status: MutationStatus = "manual" if plan.action == "manual" else "refused"
        return ClientMutationResult(
            client_id=target.client_id,
            status=status,
            changed=False,
            reason=plan.reason,
            manual_snippet=plan.manual_snippet,
        )

    assert target.config_path is not None
    if plan.action == "create":
        _atomic_write_text(target.config_path, render_claude_json(facts))
        return ClientMutationResult(
            client_id=target.client_id,
            status="created",
            changed=True,
            backup_path=None,
            manual_snippet=plan.manual_snippet,
        )

    assert existing_data is not None
    backup_path = _create_backup(target.config_path)
    updated_data = dict(existing_data)
    existing_servers = updated_data.get("mcpServers") or {}
    updated_servers = dict(existing_servers)
    updated_servers[facts.server_name] = _expected_json_entry(facts)
    updated_data["mcpServers"] = updated_servers
    _atomic_write_text(target.config_path, json.dumps(updated_data, indent=2) + "\n")

    return ClientMutationResult(
        client_id=target.client_id,
        status="added" if plan.action == "add" else "updated",
        changed=True,
        backup_path=backup_path,
        manual_snippet=plan.manual_snippet,
    )


def _apply_codex(
    target: ClientTarget,
    facts: ClientConfigurationFacts,
    *,
    runner: Runner | None,
) -> ClientMutationResult:
    fallback = render_codex_toml(facts)
    if target.cli_path is None and runner is None:
        return ClientMutationResult(
            client_id=target.client_id,
            status="manual",
            changed=False,
            reason="Codex CLI was not found",
            manual_snippet=fallback,
        )
    codex_command = target.cli_path or "codex"
    try:
        outcome = codex_installer.register_codex(
            facts,
            apply=True,
            codex_command=codex_command,
            runner=runner,
        )
    except CodexRegistrationError as exc:
        return ClientMutationResult(
            client_id=target.client_id,
            status="refused",
            changed=False,
            reason=str(exc),
            manual_snippet=fallback,
        )

    raw_status = outcome.get("status")
    manual_snippet = str(outcome.get("manual_toml") or fallback)
    reason_value = outcome.get("reason")
    reason = str(reason_value) if reason_value is not None else None
    if raw_status == "added":
        return ClientMutationResult(
            client_id=target.client_id,
            status="added",
            changed=True,
            manual_snippet=manual_snippet,
        )
    if raw_status == "current":
        return ClientMutationResult(
            client_id=target.client_id,
            status="current",
            changed=False,
            manual_snippet=manual_snippet,
        )
    if raw_status == "manual":
        return ClientMutationResult(
            client_id=target.client_id,
            status="manual",
            changed=False,
            reason=reason,
            manual_snippet=manual_snippet,
        )
    return ClientMutationResult(
        client_id=target.client_id,
        status="refused",
        changed=False,
        reason=reason or "Codex registration refused",
        manual_snippet=manual_snippet,
    )


def _apply_claude_code(
    target: ClientTarget,
    facts: ClientConfigurationFacts,
    *,
    runner: Runner | None,
) -> ClientMutationResult:
    plan = _plan_claude_code(target, facts, runner=runner)
    if plan.action == "noop":
        return ClientMutationResult(
            client_id=target.client_id,
            status="current",
            changed=False,
            manual_snippet=plan.manual_snippet,
        )
    if plan.action == "manual":
        return ClientMutationResult(
            client_id=target.client_id,
            status="manual",
            changed=False,
            reason=plan.reason,
            manual_snippet=plan.manual_snippet,
        )
    if plan.action == "refuse":
        return ClientMutationResult(
            client_id=target.client_id,
            status="refused",
            changed=False,
            reason=plan.reason,
            manual_snippet=plan.manual_snippet,
        )

    cli = target.cli_path or "claude"
    active_runner = runner if runner is not None else subprocess.run
    payload_json = json.dumps(_claude_code_payload(facts), sort_keys=True)
    argv = [
        cli,
        "mcp",
        "add-json",
        "--scope",
        "user",
        facts.server_name,
        payload_json,
    ]
    try:
        completed = _run_cli(active_runner, argv)
    except FileNotFoundError:
        return ClientMutationResult(
            client_id=target.client_id,
            status="manual",
            changed=False,
            reason="Claude Code CLI was not found",
            manual_snippet=plan.manual_snippet,
        )
    except OSError as exc:
        return ClientMutationResult(
            client_id=target.client_id,
            status="refused",
            changed=False,
            reason=f"could not run Claude Code CLI: {exc}",
            manual_snippet=plan.manual_snippet,
        )

    if completed.returncode != 0:
        detail = (
            completed.stderr or completed.stdout or "unknown Claude Code CLI error"
        ).strip()
        return ClientMutationResult(
            client_id=target.client_id,
            status="refused",
            changed=False,
            reason=f"Claude Code MCP registration failed: {detail}",
            manual_snippet=plan.manual_snippet,
        )

    return ClientMutationResult(
        client_id=target.client_id,
        status="added",
        changed=True,
        manual_snippet=plan.manual_snippet,
    )


def apply_client_registration(
    target: ClientTarget,
    facts: ClientConfigurationFacts,
    *,
    runner: Runner | None = None,
) -> ClientMutationResult:
    """Apply a fail-closed MCP registration to one client target."""

    _validate_facts(facts)
    if target.is_json_managed:
        return _apply_json_client(target, facts)
    if target.kind == "codex":
        return _apply_codex(target, facts, runner=runner)
    if target.kind == "claude_code":
        return _apply_claude_code(target, facts, runner=runner)
    raise ValueError(f"unsupported client kind: {target.kind!r}")


def unregister_json_client(
    target: ClientTarget,
    *,
    server_name: str = "fl-studio",
) -> ClientMutationResult:
    """Remove a PostFader-owned MCP entry from a JSON-managed client config."""

    if not target.is_json_managed or target.config_path is None:
        return ClientMutationResult(
            client_id=target.client_id,
            status="refused",
            changed=False,
            reason="client is not JSON-managed",
        )

    data, error = _load_json_object(target.config_path)
    if error is not None:
        return ClientMutationResult(
            client_id=target.client_id,
            status="refused",
            changed=False,
            reason=error,
        )
    if data is None:
        return ClientMutationResult(
            client_id=target.client_id,
            status="current",
            changed=False,
            reason="config file does not exist",
        )

    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or server_name not in servers:
        return ClientMutationResult(
            client_id=target.client_id,
            status="current",
            changed=False,
        )

    existing = servers[server_name]
    if not _is_postfader_entry(existing):
        return ClientMutationResult(
            client_id=target.client_id,
            status="refused",
            changed=False,
            reason=(
                f"existing '{server_name}' entry in {target.config_path.name} "
                "is not owned by PostFader"
            ),
        )

    backup_path = _create_backup(target.config_path)
    updated_data = dict(data)
    updated_servers = dict(servers)
    del updated_servers[server_name]
    updated_data["mcpServers"] = updated_servers
    _atomic_write_text(target.config_path, json.dumps(updated_data, indent=2) + "\n")

    return ClientMutationResult(
        client_id=target.client_id,
        status="removed",
        changed=True,
        backup_path=backup_path,
    )
