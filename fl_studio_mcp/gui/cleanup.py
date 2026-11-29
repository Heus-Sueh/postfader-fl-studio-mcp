"""Safe uninstall cleanup helper for JSON MCP clients and the FL Studio bridge."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path

from ..bridge_install import BRIDGE_FILENAME, CONTROLLER_DIR_NAME, target_path
from ..client_registry import (
    ClientTarget,
    _atomic_write_text,
    _is_postfader_entry,
    _load_json_object,
    discover_windows_clients,
    unregister_json_client,
)
from ..host_config import (
    FL_STUDIO_USER_DATA_ENV,
    HostConfigurationError,
    fl_studio_user_data_dir,
)
from .i18n import default_settings_path, load_saved_user_data_dir


def _manual_client_entry(target: ClientTarget) -> dict[str, object]:
    if target.kind == "codex":
        command = "codex mcp remove fl-studio"
        instructions = (
            "Run 'codex mcp remove fl-studio' (or remove the fl-studio "
            "entry from ~/.codex/config.toml)."
        )
    else:
        command = "claude mcp remove --scope user fl-studio"
        instructions = (
            "Run 'claude mcp remove --scope user fl-studio' "
            "(or 'claude mcp remove fl-studio')."
        )
    return {
        "client_id": target.client_id,
        "display_name": target.display_name,
        "cli_path": target.cli_path,
        "config_path": os.fspath(target.config_path)
        if target.config_path is not None
        else None,
        "command": command,
        "instructions": instructions,
    }


def cleanup_clients(
    *,
    appdata: Path | None = None,
    localappdata: Path | None = None,
    home: Path | None = None,
) -> dict[str, object]:
    """Unregister PostFader JSON MCP entries and report CLI-managed clients."""

    targets = discover_windows_clients(
        appdata=appdata,
        localappdata=localappdata,
        home=home,
        which=shutil.which,
    )
    client_results: list[dict[str, object]] = []
    removed: list[str] = []
    refused: list[str] = []
    manual_clients: list[dict[str, object]] = []

    for target in targets:
        if target.is_json_managed:
            if target.config_path is None:
                client_results.append(
                    {
                        "client_id": target.client_id,
                        "display_name": target.display_name,
                        "config_path": None,
                        "status": "not_detected",
                        "changed": False,
                        "backup_path": None,
                        "reason": None,
                    }
                )
                continue

            result = unregister_json_client(target, server_name="fl-studio")
            entry: dict[str, object] = {
                "client_id": target.client_id,
                "display_name": target.display_name,
                "config_path": os.fspath(target.config_path),
                "status": result.status,
                "changed": result.changed,
                "backup_path": os.fspath(result.backup_path)
                if result.backup_path is not None
                else None,
                "reason": result.reason,
            }
            client_results.append(entry)
            if result.status == "removed":
                removed.append(target.client_id)
            elif result.status == "refused":
                refused.append(target.client_id)
        elif target.detected:
            manual_clients.append(_manual_client_entry(target))

    return {
        "clients": client_results,
        "removed": removed,
        "refused": refused,
        "manual_clients": manual_clients,
        "changed": any(bool(item["changed"]) for item in client_results),
    }


def _create_bridge_backup(target: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base_name = f"{target.name}.bak-{stamp}"
    backup_path = target.with_name(base_name)
    suffix_index = 1
    while os.path.lexists(backup_path):
        backup_path = target.with_name(f"{base_name}.{suffix_index}")
        suffix_index += 1
    shutil.copy2(target, backup_path)
    return backup_path


def _infer_registered_user_data_dir(
    targets: Sequence[ClientTarget],
) -> Path | None:
    for target in targets:
        if not target.is_json_managed or target.config_path is None:
            continue
        data, error = _load_json_object(target.config_path)
        if error is not None or data is None:
            continue
        servers = data.get("mcpServers")
        if not isinstance(servers, Mapping):
            continue
        entry = servers.get("fl-studio")
        if not _is_postfader_entry(entry) or not isinstance(entry, Mapping):
            continue
        env = entry.get("env")
        if isinstance(env, Mapping):
            raw = env.get(FL_STUDIO_USER_DATA_ENV)
            if isinstance(raw, str) and raw.strip():
                candidate = Path(raw.strip())
                if candidate.is_absolute():
                    return candidate
    return None


def resolve_cleanup_user_data_dir(
    *,
    user_data_dir: Path | None = None,
    settings_path: Path | None = None,
    appdata: Path | None = None,
    localappdata: Path | None = None,
    home: Path | None = None,
) -> Path:
    """Resolve FL Studio user-data folder for cleanup with saved-custom support."""

    if user_data_dir is not None:
        raw_dir = os.fspath(user_data_dir)
        if not raw_dir.strip():
            raise HostConfigurationError("user_data_dir must not be empty")
        return fl_studio_user_data_dir(raw_dir)
    if os.environ.get(FL_STUDIO_USER_DATA_ENV, "").strip():
        return fl_studio_user_data_dir(None)
    effective_settings = (
        settings_path if settings_path is not None else default_settings_path()
    )
    saved = load_saved_user_data_dir(effective_settings)
    if saved is not None:
        return fl_studio_user_data_dir(os.fspath(saved))
    inferred = _infer_registered_user_data_dir(
        discover_windows_clients(
            appdata=appdata,
            localappdata=localappdata,
            home=home,
        )
    )
    if inferred is not None:
        return fl_studio_user_data_dir(os.fspath(inferred))
    return fl_studio_user_data_dir(None)


def remove_bridge(
    *,
    user_data_dir: Path | None = None,
    settings_path: Path | None = None,
) -> dict[str, object]:
    """Back up and remove ``device_UniversalBridge.py`` if present."""

    resolved_root = resolve_cleanup_user_data_dir(
        user_data_dir=user_data_dir,
        settings_path=settings_path,
    )
    target = target_path(os.fspath(resolved_root))

    expected_tail = ("Settings", "Hardware", CONTROLLER_DIR_NAME, BRIDGE_FILENAME)
    if target.parts[-4:] != expected_tail:
        return {
            "target": os.fspath(target),
            "status": "refused",
            "changed": False,
            "backup": None,
            "reason": (
                "refusing to remove path outside "
                "Settings/Hardware/Universal Bridge/device_UniversalBridge.py"
            ),
        }

    checked_ancestors = (
        target,
        target.parent,
        target.parent.parent,
        target.parent.parent.parent,
        target.parent.parent.parent.parent,
    )
    if any(path.is_symlink() for path in checked_ancestors):
        return {
            "target": os.fspath(target),
            "status": "refused",
            "changed": False,
            "backup": None,
            "reason": "refusing to remove a symlinked bridge path",
        }

    if not os.path.lexists(target):
        return {
            "target": os.fspath(target),
            "status": "absent",
            "changed": False,
            "backup": None,
            "reason": None,
        }

    if not target.is_file():
        return {
            "target": os.fspath(target),
            "status": "refused",
            "changed": False,
            "backup": None,
            "reason": "bridge target exists but is not a regular file",
        }

    backup_path = _create_bridge_backup(target)
    target.unlink()
    return {
        "target": os.fspath(target),
        "status": "removed",
        "changed": True,
        "backup": os.fspath(backup_path),
        "reason": None,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m fl_studio_mcp.gui.cleanup",
        description=(
            "Safely unregister PostFader JSON MCP client entries and/or "
            "remove the FL Studio Universal Bridge script with backup."
        ),
    )
    parser.add_argument(
        "--unregister-clients",
        action="store_true",
        help="Remove PostFader-owned entries from JSON-managed MCP client configs",
    )
    parser.add_argument(
        "--remove-bridge",
        action="store_true",
        help="Back up and remove FL Studio's device_UniversalBridge.py",
    )
    parser.add_argument(
        "--user-data-dir",
        default=None,
        metavar="PATH",
        help="FL Studio user-data folder override",
    )
    parser.add_argument(
        "--settings-file",
        default=None,
        metavar="PATH",
        help="Path to gui-settings.json for persisted custom user_data_dir lookup",
    )
    parser.add_argument(
        "--manual-notice-file",
        default=None,
        metavar="PATH",
        help="Write manual removal instructions for detected CLI clients to PATH",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit a machine-readable JSON summary on stdout",
    )
    return parser


def _write_manual_notice(
    notice_path: Path, manual_clients: Sequence[Mapping[str, object]]
) -> None:
    if notice_path.is_symlink() or notice_path.parent.is_symlink():
        raise OSError("refusing to write manual notice to a symlinked path")
    if os.path.lexists(notice_path) and not notice_path.is_file():
        raise OSError("manual notice path exists but is not a regular file")
    lines = [
        "PostFader does not automatically edit CLI-managed AI client configs.",
        "Run these commands manually to remove the 'fl-studio' MCP server:",
        "",
    ]
    for item in manual_clients:
        display_name = item.get("display_name") or item.get("client_id") or "CLI client"
        command = item.get("command") or ""
        lines.append(f"- {display_name}: {command}")
    _atomic_write_text(notice_path, "\n".join(lines) + "\n")


def _print_text_summary(summary: dict[str, object]) -> None:
    clients_obj = summary.get("clients")
    if isinstance(clients_obj, dict):
        removed = clients_obj.get("removed", [])
        refused = clients_obj.get("refused", [])
        manual = clients_obj.get("manual_clients", [])
        if removed:
            print(f"Unregistered PostFader from: {', '.join(str(x) for x in removed)}")
        else:
            print("No PostFader JSON client entries needed removal.")
        if refused:
            print(
                "Preserved conflicting or unreadable configs: "
                + ", ".join(str(x) for x in refused)
            )
        if isinstance(manual, list) and manual:
            print("Manual removal required for CLI-managed clients:")
            for item in manual:
                if isinstance(item, dict):
                    print(f"  - {item.get('display_name')}: {item.get('command')}")

    bridge_obj = summary.get("bridge")
    if isinstance(bridge_obj, dict):
        status = bridge_obj.get("status")
        if status == "removed":
            print(
                f"Removed bridge {bridge_obj.get('target')} "
                f"(backup: {bridge_obj.get('backup')})"
            )
        elif status == "absent":
            print(f"Bridge script not present at {bridge_obj.get('target')}")
        else:
            print(
                f"Bridge cleanup skipped ({status}): {bridge_obj.get('reason')}"
            )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for optional uninstaller cleanup."""

    args = _build_parser().parse_args(argv)
    if not args.unregister_clients and not args.remove_bridge:
        print(
            "error: specify --unregister-clients and/or --remove-bridge",
            file=sys.stderr,
        )
        return 2

    summary: dict[str, object] = {}
    try:
        resolved_dir: Path | None = None
        settings_file: Path | None = None
        if args.settings_file is not None:
            if not args.settings_file.strip():
                raise HostConfigurationError("--settings-file must not be empty")
            settings_file = Path(args.settings_file)
        if args.remove_bridge:
            if args.user_data_dir is not None and not args.user_data_dir.strip():
                raise HostConfigurationError("--user-data-dir must not be empty")
            explicit_dir = (
                Path(args.user_data_dir) if args.user_data_dir is not None else None
            )
            resolved_dir = resolve_cleanup_user_data_dir(
                user_data_dir=explicit_dir,
                settings_path=settings_file,
            )
        elif args.user_data_dir is not None:
            if not args.user_data_dir.strip():
                raise HostConfigurationError("--user-data-dir must not be empty")
            fl_studio_user_data_dir(args.user_data_dir)

        notice_path: Path | None = None
        if args.manual_notice_file is not None:
            if not args.manual_notice_file.strip():
                raise HostConfigurationError("--manual-notice-file must not be empty")
            notice_path = Path(args.manual_notice_file)
            if notice_path.is_symlink() or notice_path.parent.is_symlink():
                raise OSError("refusing to write manual notice to a symlinked path")

        if args.unregister_clients:
            clients_summary = cleanup_clients()
            summary["clients"] = clients_summary
            if notice_path is not None:
                manual = clients_summary.get("manual_clients")
                if isinstance(manual, list) and manual:
                    _write_manual_notice(notice_path, manual)
        if args.remove_bridge:
            summary["bridge"] = remove_bridge(user_data_dir=resolved_dir)
    except (HostConfigurationError, OSError) as exc:
        if args.as_json:
            print(json.dumps({"error": str(exc)}, indent=2))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps(summary, indent=2))
    else:
        _print_text_summary(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
