"""Qt-free orchestration controller, manifest loader, update check, and sanitization."""

from __future__ import annotations

import importlib.metadata
import json
import os
import platform
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .. import (
    __version__,
    bridge_install,
    client_config,
    client_registry,
    diagnostics,
    setup_wizard,
)
from ..client_config import ClientConfigurationFacts
from ..client_registry import ClientMutationResult, ClientRegistrationPlan
from ..host_config import (
    FL_BRIDGE_MIDI_PORT_ENV,
    FL_STUDIO_USER_DATA_ENV,
    fl_studio_user_data_selection,
    midi_port_query,
    platform_family,
)
from ..setup_wizard import DoctorCollector, MidiInventory, MidiProbe, SetupError
from .i18n import load_saved_user_data_dir, save_user_data_dir


try:
    import tomllib  # pyright: ignore[reportMissingImports]
except ModuleNotFoundError:
    tomllib = None


_DEFAULT_RELEASE_REPOSITORY = "synopsys0/postfader-fl-studio-mcp"
_REPO_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_GITHUB_REPO_URL_PATTERN = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"
)
_SEMVER_PATTERN = re.compile(
    r"^[vV]?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)
_TOML_REPO_URL_PATTERN = re.compile(
    r'^\s*Repository\s*=\s*"https://github\.com/([^"/]+/[^"/\s]+?)(?:\.git|/)?"\s*$',
    re.MULTILINE,
)


@dataclass(frozen=True)
class InstallManifest:
    version: str
    python_version: str
    release_repository: str
    layout_version: int


@dataclass(frozen=True)
class UpdateCheckResult:
    status: Literal["up_to_date", "update_available", "error"]
    current_version: str
    latest_version: str | None = None
    release_url: str | None = None
    summary: str = ""
    error: str | None = None


@dataclass(frozen=True)
class DashboardSnapshot:
    version: str
    user_data_dir: Path
    user_data_exists: bool
    bridge_status: str
    bridge_target: Path
    fl_studio_running: bool
    midi_choices: tuple[str, ...]
    clients: tuple[ClientRegistrationPlan, ...]
    is_configured: bool


def _fallback_package_version() -> str:
    try:
        return importlib.metadata.version("postfader-fl-studio-mcp")
    except importlib.metadata.PackageNotFoundError:
        return __version__


def _valid_repo_slug(slug: str | None) -> str | None:
    if not slug:
        return None
    cleaned = slug.strip().rstrip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    if not _REPO_NAME_PATTERN.fullmatch(cleaned):
        return None
    owner, name = cleaned.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        return None
    return cleaned


def _fallback_release_repository() -> str:
    pyproject_path = Path(__file__).resolve().parents[2] / "pyproject.toml"
    if pyproject_path.is_file() and not pyproject_path.is_symlink():
        try:
            text = pyproject_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = ""
        if text:
            if tomllib is not None:
                try:
                    parsed = tomllib.loads(text)
                    urls = parsed.get("project", {}).get("urls", {})
                    repo_url = urls.get("Repository", "")
                    match = _GITHUB_REPO_URL_PATTERN.match(str(repo_url).strip())
                    if match:
                        slug = _valid_repo_slug(match.group(1))
                        if slug:
                            return slug
                except Exception:
                    pass
            match = _TOML_REPO_URL_PATTERN.search(text)
            if match:
                slug = _valid_repo_slug(match.group(1))
                if slug:
                    return slug
    return _DEFAULT_RELEASE_REPOSITORY


def load_install_manifest(install_root: Path | None = None) -> InstallManifest:
    """Read ``install-manifest.json`` when present, else fall back to package metadata."""

    fallback_version = _fallback_package_version()
    fallback_python = platform.python_version()
    fallback_repo = _fallback_release_repository()

    candidate_root = install_root
    if candidate_root is None:
        prefix_parent = Path(sys.prefix).parent
        if (prefix_parent / "install-manifest.json").is_file():
            candidate_root = prefix_parent

    if candidate_root is not None:
        manifest_path = candidate_root / "install-manifest.json"
        if not manifest_path.is_symlink() and manifest_path.is_file():
            try:
                parsed = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                parsed = None
            if isinstance(parsed, dict):
                version = parsed.get("version")
                py_version = parsed.get("python_version")
                repo = parsed.get("release_repository")
                layout_raw = parsed.get("layout_version")
                resolved_version = (
                    version.strip()
                    if isinstance(version, str) and version.strip()
                    else fallback_version
                )
                resolved_python = (
                    py_version.strip()
                    if isinstance(py_version, str) and py_version.strip()
                    else fallback_python
                )
                resolved_repo = (
                    _valid_repo_slug(repo) if isinstance(repo, str) else None
                ) or fallback_repo
                resolved_layout = (
                    layout_raw
                    if isinstance(layout_raw, int) and not isinstance(layout_raw, bool)
                    else 1
                )
                return InstallManifest(
                    version=resolved_version,
                    python_version=resolved_python,
                    release_repository=resolved_repo,
                    layout_version=resolved_layout,
                )

    return InstallManifest(
        version=fallback_version,
        python_version=fallback_python,
        release_repository=fallback_repo,
        layout_version=1,
    )


def _parse_semver(
    value: str,
) -> tuple[tuple[int, int, int], int, tuple[tuple[int, int | str], ...]] | None:
    match = _SEMVER_PATTERN.fullmatch(value.strip())
    if not match:
        return None
    core = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    prerelease = match.group(4)
    if prerelease is None:
        return core, 1, ()
    parts: list[tuple[int, int | str]] = []
    for segment in prerelease.split("."):
        if segment.isdigit():
            parts.append((0, int(segment)))
        else:
            parts.append((1, segment))
    return core, 0, tuple(parts)


def _is_trusted_release_url(url: object, release_repository: str) -> bool:
    if not isinstance(url, str) or not url:
        return False
    if any(ch.isspace() for ch in url) or "\\" in url:
        return False
    expected_prefix = f"https://github.com/{release_repository}/releases/"
    if not url.startswith(expected_prefix):
        return False
    parsed = urllib.parse.urlsplit(url)
    unquoted_path = urllib.parse.unquote(parsed.path)
    return (
        parsed.scheme == "https"
        and parsed.netloc == "github.com"
        and parsed.path.startswith(f"/{release_repository}/releases/")
        and "\\" not in unquoted_path
        and ".." not in unquoted_path.replace("\\", "/").split("/")
    )


def _default_release_fetcher(url: str, *, user_agent: str) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(request, timeout=8.0) as response:
        return response.read()


def check_github_release(
    current_version: str,
    release_repository: str,
    *,
    fetcher: Callable[[str], bytes] | None = None,
) -> UpdateCheckResult:
    """Check GitHub Releases on demand and validate returned release URLs."""

    repo_slug = _valid_repo_slug(release_repository)
    if repo_slug is None:
        return UpdateCheckResult(
            status="error",
            current_version=current_version,
            release_url=None,
            error="invalid release repository identifier",
        )

    current_parsed = _parse_semver(current_version)
    if current_parsed is None:
        return UpdateCheckResult(
            status="error",
            current_version=current_version,
            release_url=None,
            error=f"unrecognized current version: {current_version!r}",
        )

    api_url = f"https://api.github.com/repos/{repo_slug}/releases/latest"
    try:
        if fetcher is None:
            raw_bytes = _default_release_fetcher(
                api_url,
                user_agent=f"PostFader/{current_version}",
            )
        else:
            raw_bytes = fetcher(api_url)
    except Exception as exc:
        return UpdateCheckResult(
            status="error",
            current_version=current_version,
            release_url=None,
            error=str(exc) or exc.__class__.__name__,
        )

    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return UpdateCheckResult(
            status="error",
            current_version=current_version,
            release_url=None,
            error=f"invalid JSON from release API: {exc}",
        )

    if not isinstance(payload, dict):
        return UpdateCheckResult(
            status="error",
            current_version=current_version,
            release_url=None,
            error="release API response must be a JSON object",
        )

    tag_name = payload.get("tag_name")
    html_url = payload.get("html_url")
    if not isinstance(tag_name, str) or not tag_name.strip():
        return UpdateCheckResult(
            status="error",
            current_version=current_version,
            release_url=None,
            error="release response missing tag_name",
        )
    latest_parsed = _parse_semver(tag_name)
    if latest_parsed is None:
        return UpdateCheckResult(
            status="error",
            current_version=current_version,
            release_url=None,
            error=f"release tag is not valid semver: {tag_name!r}",
        )
    if not _is_trusted_release_url(html_url, repo_slug):
        return UpdateCheckResult(
            status="error",
            current_version=current_version,
            release_url=None,
            error="release html_url did not match trusted GitHub releases prefix",
        )

    assert isinstance(html_url, str)
    raw_summary = payload.get("name") or payload.get("body") or ""
    summary = str(raw_summary).strip().splitlines()[0][:240] if str(raw_summary).strip() else ""
    status: Literal["up_to_date", "update_available"] = (
        "update_available" if latest_parsed > current_parsed else "up_to_date"
    )
    return UpdateCheckResult(
        status=status,
        current_version=current_version,
        latest_version=tag_name.strip(),
        release_url=html_url,
        summary=summary,
    )


def _home_variants(home: Path) -> tuple[re.Pattern[str], ...]:
    raw_variants = {
        os.fspath(home),
        home.as_posix(),
        os.fspath(home).replace("/", "\\"),
    }
    patterns: list[re.Pattern[str]] = []
    for variant in sorted(raw_variants, key=len, reverse=True):
        if not variant or variant in {"/", "\\"}:
            continue
        flags = re.IGNORECASE if re.match(r"^[A-Za-z]:", variant) else 0
        patterns.append(re.compile(re.escape(variant), flags))
    return tuple(patterns)


def _redact_value(value: object, patterns: tuple[re.Pattern[str], ...]) -> object:
    if isinstance(value, Path):
        value = os.fspath(value)
    if isinstance(value, str):
        redacted = value
        for pattern in patterns:
            redacted = pattern.sub("<USER_HOME>", redacted)
        return redacted
    if isinstance(value, Mapping):
        return {
            str(_redact_value(k, patterns)): _redact_value(v, patterns)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact_value(item, patterns) for item in value]
    return value


def sanitize_diagnostic_report(
    doctor: Mapping[str, object],
    *,
    home: Path | None = None,
) -> str:
    """Serialize doctor evidence to JSON with user home paths redacted."""

    resolved_home = Path.home() if home is None else home
    patterns = _home_variants(resolved_home)
    sanitized = _redact_value(dict(doctor), patterns)
    return json.dumps(sanitized, indent=2, sort_keys=True) + "\n"


def _sync_bridge_client_globals() -> None:
    bridge_mod: Any = sys.modules.get("fl_studio_mcp.bridge_client")
    if bridge_mod is None:
        return
    bridge_mod.MIDI_PORT = bridge_mod.midi_port_query()
    bridge_mod.MIDI_ENABLED = (
        os.environ.get("FL_BRIDGE_ENABLE_MIDI", "").strip() == "1"
    )
    bridge_mod.MAILBOX_CANDIDATES = bridge_mod._mailbox_candidates()
    bridge_mod._MIDI_PREFLIGHT.clear()


@contextmanager
def _doctor_environment(user_data_dir: Path, midi_port: str):
    updates = {
        "FL_BRIDGE_ENABLE_MIDI": "1",
        "FL_BRIDGE_ENABLE_WRITES": "0",
        FL_BRIDGE_MIDI_PORT_ENV: midi_port,
        FL_STUDIO_USER_DATA_ENV: os.fspath(user_data_dir),
    }
    previous = {key: os.environ.get(key) for key in updates}
    try:
        os.environ.update(updates)
        _sync_bridge_client_globals()
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _sync_bridge_client_globals()


class GuiController:
    """Pure-Python orchestration layer shared by the Setup Wizard and Dashboard."""

    def __init__(
        self,
        *,
        install_root: Path | None = None,
        interpreter: Path | None = None,
        midi_probe: MidiProbe | None = None,
        doctor_collector: DoctorCollector | None = None,
        running_fl_probe: Callable[[], tuple[int, ...]] | None = None,
        platform_name: str | None = None,
        repository_root: Path | None = None,
        appdata: Path | None = None,
        localappdata: Path | None = None,
        home: Path | None = None,
        which: Callable[[str], str | None] | None = None,
        client_runner: Any | None = None,
        settings_path: Path | None = None,
    ) -> None:
        self.install_root = install_root
        self.settings_path = settings_path
        self.manifest = load_install_manifest(install_root)
        if interpreter is not None:
            self.interpreter = interpreter
        elif (
            install_root is not None
            and (install_root / "runtime" / "python.exe").is_file()
        ):
            self.interpreter = install_root / "runtime" / "python.exe"
        else:
            self.interpreter = Path(sys.executable)
        self.repository_root = (
            repository_root
            if repository_root is not None
            else Path(__file__).resolve().parents[2]
        )
        self.midi_probe = midi_probe
        self.doctor_collector = doctor_collector
        self.running_fl_probe = running_fl_probe
        self.platform_name = platform_name
        self.appdata = appdata
        self.localappdata = localappdata
        self.home = home
        self.which = which
        self.client_runner = client_runner

    def _discover_clients(self) -> tuple[client_registry.ClientTarget, ...]:
        return client_registry.discover_windows_clients(
            appdata=self.appdata,
            localappdata=self.localappdata,
            home=self.home,
            which=shutil.which if self.which is None else self.which,
        )

    def running_fl_pids(self) -> tuple[int, ...]:
        """Return currently running FL Studio process IDs when detectable."""

        if self.running_fl_probe is not None:
            return tuple(int(pid) for pid in self.running_fl_probe())
        if platform_family(self.platform_name) == "windows":
            return setup_wizard._windows_running_fl_studio_process_ids()
        return ()

    def _running_fl_pids(self) -> tuple[int, ...]:
        return self.running_fl_pids()

    def _infer_registered_env_value(
        self,
        targets: Sequence[client_registry.ClientTarget],
        env_key: str,
    ) -> str | None:
        for target in targets:
            if not target.is_json_managed or target.config_path is None:
                continue
            data, error = client_registry._load_json_object(target.config_path)
            if error is not None or data is None:
                continue
            servers = data.get("mcpServers")
            if not isinstance(servers, Mapping):
                continue
            entry = servers.get("fl-studio")
            if not client_registry._is_postfader_entry(entry) or not isinstance(
                entry, Mapping
            ):
                continue
            env = entry.get("env")
            if isinstance(env, Mapping):
                value = env.get(env_key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None

    def _infer_registered_midi_port(
        self,
        targets: Sequence[client_registry.ClientTarget],
    ) -> str | None:
        return self._infer_registered_env_value(targets, FL_BRIDGE_MIDI_PORT_ENV)

    def _infer_registered_user_data_dir(
        self,
        targets: Sequence[client_registry.ClientTarget],
    ) -> Path | None:
        raw = self._infer_registered_env_value(targets, FL_STUDIO_USER_DATA_ENV)
        if raw is None:
            return None
        candidate = Path(raw)
        return candidate if candidate.is_absolute() else None

    def _persist_user_data_dir(self, user_data_dir: Path) -> None:
        if self.settings_path is None:
            return
        try:
            save_user_data_dir(self.settings_path, Path(user_data_dir))
        except (OSError, ValueError):
            pass

    def build_facts(
        self,
        *,
        user_data_dir: Path,
        midi_port: str,
    ) -> ClientConfigurationFacts:
        """Build read-only MCP configuration facts for the selected MIDI port."""

        return client_config.configuration_facts(
            repository_root=self.repository_root,
            interpreter=self.interpreter,
            user_data_dir=user_data_dir,
            transport="midi",
            midi_port=midi_port,
            server_name="fl-studio",
            platform_name=self.platform_name,
        )

    def _build_dashboard_facts(
        self,
        *,
        user_data_dir: Path,
        midi_port: str | None,
        midi_choices: tuple[str, ...],
        targets: Sequence[client_registry.ClientTarget],
    ) -> ClientConfigurationFacts:
        resolved_port = midi_port.strip() if midi_port and midi_port.strip() else None
        env_port = midi_port_query(platform_name=self.platform_name)
        if resolved_port is None and env_port and (
            not midi_choices or env_port in midi_choices
        ):
            resolved_port = env_port
        if resolved_port is None:
            registered_port = self._infer_registered_midi_port(targets)
            if registered_port is not None and (
                not midi_choices or registered_port in midi_choices
            ):
                resolved_port = registered_port
            elif midi_choices:
                resolved_port = midi_choices[0]
            elif env_port:
                resolved_port = env_port
        if resolved_port is not None:
            return self.build_facts(user_data_dir=user_data_dir, midi_port=resolved_port)
        return client_config.configuration_facts(
            repository_root=self.repository_root,
            interpreter=self.interpreter,
            user_data_dir=user_data_dir,
            transport="automatic",
            server_name="fl-studio",
            platform_name=self.platform_name,
        )

    def preferred_midi_port(self, snapshot: DashboardSnapshot) -> str:
        """Select the preferred MIDI port from env, registered clients, or choices."""

        env_port = midi_port_query(platform_name=self.platform_name)
        if env_port and (not snapshot.midi_choices or env_port in snapshot.midi_choices):
            return env_port
        targets = tuple(plan.target for plan in snapshot.clients)
        registered_port = self._infer_registered_midi_port(targets)
        if registered_port and (
            not snapshot.midi_choices or registered_port in snapshot.midi_choices
        ):
            return registered_port
        if snapshot.midi_choices:
            return snapshot.midi_choices[0]
        return env_port or ""

    def inspect_dashboard(
        self,
        *,
        user_data_dir: Path | None = None,
        midi_port: str | None = None,
    ) -> DashboardSnapshot:
        """Collect current FL Studio, bridge, MIDI, and MCP client status."""

        targets = self._discover_clients()
        if user_data_dir is not None:
            resolved_user_data = Path(user_data_dir)
        else:
            env_user_data = os.environ.get(FL_STUDIO_USER_DATA_ENV, "").strip()
            saved_user_data = (
                load_saved_user_data_dir(self.settings_path)
                if not env_user_data and self.settings_path is not None
                else None
            )
            inferred_user_data = (
                self._infer_registered_user_data_dir(targets)
                if not env_user_data and saved_user_data is None
                else None
            )
            if saved_user_data is not None:
                resolved_user_data = saved_user_data
            elif inferred_user_data is not None:
                resolved_user_data = inferred_user_data
            else:
                resolved_user_data = fl_studio_user_data_selection(
                    platform_name=self.platform_name,
                    home=self.home,
                ).path
        bridge_target = bridge_install.target_path(os.fspath(resolved_user_data))
        try:
            bridge_plan = self.plan_bridge(resolved_user_data)
            bridge_status = str(bridge_plan["status"])
        except (SetupError, bridge_install.BridgeInstallError, OSError):
            bridge_status = "unreadable"

        try:
            fl_running = bool(self.running_fl_pids())
        except SetupError:
            fl_running = False

        try:
            midi_choices = tuple(choice.name for choice in self.inventory_midi().choices)
        except SetupError:
            midi_choices = ()

        facts = self._build_dashboard_facts(
            user_data_dir=resolved_user_data,
            midi_port=midi_port,
            midi_choices=midi_choices,
            targets=targets,
        )
        clients = tuple(
            client_registry.plan_client_registration(
                target,
                facts,
                runner=self.client_runner,
            )
            for target in targets
        )
        is_configured = bridge_status == "current" and any(
            plan.state == "current" for plan in clients
        )
        return DashboardSnapshot(
            version=self.manifest.version,
            user_data_dir=resolved_user_data,
            user_data_exists=resolved_user_data.is_dir(),
            bridge_status=bridge_status,
            bridge_target=bridge_target,
            fl_studio_running=fl_running,
            midi_choices=midi_choices,
            clients=clients,
            is_configured=is_configured,
        )

    def inventory_midi(self) -> MidiInventory:
        """Enumerate exact bidirectional MIDI endpoints without installing drivers."""

        return setup_wizard.inventory_midi_endpoints(self.midi_probe)

    def plan_bridge(self, user_data_dir: Path) -> dict[str, object]:
        """Inspect whether the packaged FL Studio bridge is missing, stale, or current."""

        return setup_wizard._bridge_plan(user_data_dir)

    def deploy_bridge(self, user_data_dir: Path) -> dict[str, object]:
        """Deploy the packaged bridge, refusing if FL Studio is currently running."""

        running_pids = self.running_fl_pids()
        if running_pids:
            raise SetupError(
                "FL Studio is running (PID(s): %s). Close FL Studio before "
                "installing or updating Universal Bridge."
                % ", ".join(str(pid) for pid in running_pids)
            )
        plan = self.plan_bridge(user_data_dir)
        if plan["action"] == "blocked":
            raise SetupError(
                "FL Studio's Hardware folder was not found at %s; launch FL Studio "
                "once so it creates the folder, then retry."
                % bridge_install.hardware_dir(os.fspath(user_data_dir))
            )
        outcome = dict(bridge_install.deploy(os.fspath(user_data_dir)))
        self._persist_user_data_dir(user_data_dir)
        return outcome

    def plan_clients(
        self,
        *,
        user_data_dir: Path,
        midi_port: str,
    ) -> tuple[ClientRegistrationPlan, ...]:
        """Return fail-closed registration plans for all discovered MCP clients."""

        facts = self.build_facts(user_data_dir=user_data_dir, midi_port=midi_port)
        targets = self._discover_clients()
        return tuple(
            client_registry.plan_client_registration(
                target,
                facts,
                runner=self.client_runner,
            )
            for target in targets
        )

    def apply_clients(
        self,
        client_ids: Sequence[str],
        *,
        user_data_dir: Path,
        midi_port: str,
    ) -> tuple[ClientMutationResult, ...]:
        """Apply fail-closed MCP registration to the requested client IDs."""

        facts = self.build_facts(user_data_dir=user_data_dir, midi_port=midi_port)
        targets_by_id = {
            target.client_id: target for target in self._discover_clients()
        }
        results: list[ClientMutationResult] = []
        for client_id in client_ids:
            target = targets_by_id.get(client_id)
            if target is None:
                results.append(
                    ClientMutationResult(
                        client_id=client_id,
                        status="refused",
                        changed=False,
                        reason=f"unknown client_id: {client_id}",
                    )
                )
                continue
            results.append(
                client_registry.apply_client_registration(
                    target,
                    facts,
                    runner=self.client_runner,
                )
            )
        if any(
            item.status in ("created", "added", "updated", "current")
            for item in results
        ):
            self._persist_user_data_dir(user_data_dir)
        return tuple(results)

    def unregister_client(self, client_id: str) -> ClientMutationResult:
        """Remove PostFader's entry from one JSON-managed MCP client."""

        targets_by_id = {
            target.client_id: target for target in self._discover_clients()
        }
        target = targets_by_id.get(client_id)
        if target is None:
            return ClientMutationResult(
                client_id=client_id,
                status="refused",
                changed=False,
                reason=f"unknown client_id: {client_id}",
            )
        return client_registry.unregister_json_client(target, server_name="fl-studio")

    def run_doctor(
        self,
        *,
        user_data_dir: Path,
        midi_port: str,
    ) -> dict[str, object]:
        """Run ``diagnostics.collect_evidence`` in read-only mode for the selected port."""

        collector = (
            diagnostics.collect_evidence
            if self.doctor_collector is None
            else self.doctor_collector
        )
        with _doctor_environment(user_data_dir, midi_port):
            return collector(
                user_data_dir=user_data_dir,
                platform_name=self.platform_name,
                environ=dict(os.environ),
                midi_port=midi_port,
                midi_probe=self.midi_probe,
            )

    def check_updates(
        self,
        *,
        fetcher: Callable[[str], bytes] | None = None,
    ) -> UpdateCheckResult:
        """Check GitHub Releases on demand for the manifest's repository."""

        return check_github_release(
            self.manifest.version,
            self.manifest.release_repository,
            fetcher=fetcher,
        )
