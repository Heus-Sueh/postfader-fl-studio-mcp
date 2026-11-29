#!/usr/bin/env python3
"""Build a self-contained embedded Windows Python runtime staging tree."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath


try:
    import tomllib  # pyright: ignore[reportMissingImports]
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib  # pyright: ignore[reportMissingImports]


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SVG_PATH = ROOT / "docs" / "assets" / "postfader-icon.svg"
ICON_SIZES = (16, 32, 48, 256)
DEFAULT_WINGET_PACKAGE_ID = "ZEROD4Y.PostFader"

PYTHON_STANDALONE_SPEC: dict[str, str] = {
    "tag": "20261124",
    "python_version": "3.12.16",
    "asset_name": "cpython-3.12.16+20261124-x86_64-pc-windows-msvc-install_only_stripped.tar.gz",
    "url": "https://github.com/astral-sh/python-build-standalone/releases/download/20261124/cpython-3.12.16%2B20261124-x86_64-pc-windows-msvc-install_only_stripped.tar.gz",
    "sha256": "96694b50dcfde13d56e40346ddaa552a9cd650290e9b933cecf83c1d82226960",
}

_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
def _pattern_str(*parts: str) -> str:
    return "".join(parts)


_HOST_LEAK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("absolute Linux home path", re.compile(_pattern_str("/", "home", r"/[^/\s]+/"))),
    ("absolute macOS home path", re.compile(_pattern_str("/", "Users", r"/[^/\s]+/"))),
    (
        "absolute Windows home path",
        re.compile(
            _pattern_str(r"[A-Za-z]:[\\/]+", "Users", r"[\\/]+[^\\/\s]+[\\/]+"),
            re.IGNORECASE,
        ),
    ),
    (
        "GitHub runner path",
        re.compile(r"[A-Za-z]:[\\/]+a[\\/]+[^\\/\s]+[\\/]+", re.IGNORECASE),
    ),
)

_ICO_RENDER_SCRIPT = """
import struct
import sys
from pathlib import Path
from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

svg_path = Path(sys.argv[1])
ico_path = Path(sys.argv[2])
sizes = (16, 32, 48, 256)

app = QGuiApplication.instance() or QGuiApplication([sys.argv[0]])
renderer = QSvgRenderer(str(svg_path))
if not renderer.isValid():
    raise SystemExit(f"invalid SVG icon: {svg_path}")

frames = []
for size in sizes:
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter)
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise SystemExit(f"failed to encode {size}x{size} PNG")
    frames.append((size, bytes(buffer.data())))
    buffer.close()

header = struct.pack("<HHH", 0, 1, len(frames))
offset = 6 + 16 * len(frames)
entries = bytearray()
payload = bytearray()
for size, png_bytes in frames:
    dim = 0 if size >= 256 else size
    entries.extend(
        struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png_bytes), offset)
    )
    payload.extend(png_bytes)
    offset += len(png_bytes)
ico_path.parent.mkdir(parents=True, exist_ok=True)
ico_path.write_bytes(header + bytes(entries) + bytes(payload))
"""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256(path: Path, expected_hex: str) -> None:
    """Verify that ``path`` matches ``expected_hex`` SHA-256 digest."""

    expected = expected_hex.strip().lower()
    if not _SHA256_HEX_RE.fullmatch(expected):
        raise ValueError(f"invalid expected SHA-256 hex digest: {expected_hex!r}")
    if not path.is_file():
        raise FileNotFoundError(f"file not found for SHA-256 verification: {path}")
    actual = _sha256_file(path)
    if actual != expected:
        raise ValueError(
            f"SHA-256 mismatch for {path.name}: expected {expected}, got {actual}"
        )


def _validate_repo_slug(repo: str) -> str:
    cleaned = repo.strip().rstrip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    if not _REPO_SLUG_RE.fullmatch(cleaned):
        raise ValueError(f"invalid GitHub repository slug: {repo!r}")
    owner, name = cleaned.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        raise ValueError(f"invalid GitHub repository slug: {repo!r}")
    return cleaned


def _project_metadata(root: Path = ROOT) -> tuple[str, str]:
    parsed = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    project = parsed.get("project", {})
    version = str(project.get("version", "")).strip()
    if not version:
        raise ValueError("pyproject.toml is missing project.version")
    repo_url = str(project.get("urls", {}).get("Repository", "")).strip()
    match = re.match(r"^https://github\.com/([^/]+/[^/]+?)(?:\.git|/)?$", repo_url)
    repo = _validate_repo_slug(match.group(1)) if match else "synopsys0/postfader-fl-studio-mcp"
    return version, repo


def write_install_manifest(
    staging_dir: Path,
    *,
    version: str,
    python_version: str,
    release_repository: str,
) -> Path:
    """Write ``install-manifest.json`` into ``staging_dir`` with no host paths."""

    cleaned_version = version.strip()
    cleaned_python = python_version.strip()
    if not cleaned_version:
        raise ValueError("manifest version must be non-empty")
    if not cleaned_python:
        raise ValueError("manifest python_version must be non-empty")
    cleaned_repo = _validate_repo_slug(release_repository)

    staging_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = staging_dir / "install-manifest.json"
    payload = {
        "layout_version": 1,
        "python_version": cleaned_python,
        "release_repository": cleaned_repo,
        "version": cleaned_version,
    }
    manifest_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest_path


def _validate_ico_file(ico_path: Path) -> None:
    if not ico_path.is_file():
        raise ValueError(f"generated ICO file is missing: {ico_path}")
    data = ico_path.read_bytes()
    if len(data) < 22:
        raise ValueError(f"generated ICO file is too small: {ico_path}")
    reserved, ico_type, count = struct.unpack("<HHH", data[:6])
    if reserved != 0 or ico_type != 1 or count < len(ICON_SIZES):
        raise ValueError(
            f"invalid ICO header in {ico_path}: reserved={reserved}, type={ico_type}, count={count}"
        )


def render_ico_from_svg(
    svg_path: Path,
    ico_path: Path,
    *,
    python_exe: Path,
) -> Path:
    """Render a multi-resolution Windows ``.ico`` from ``svg_path`` via staged PySide6."""

    if not svg_path.is_file():
        raise FileNotFoundError(f"SVG icon source not found: {svg_path}")
    if not python_exe.is_file():
        raise FileNotFoundError(f"staged Python executable not found: {python_exe}")

    ico_path.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env["PYTHONNOUSERSITE"] = "1"
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)

    completed = subprocess.run(
        [
            os.fspath(python_exe),
            "-I",
            "-B",
            "-X",
            "utf8",
            "-c",
            _ICO_RENDER_SCRIPT,
            os.fspath(svg_path),
            os.fspath(ico_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise RuntimeError(
            f"failed to render ICO from {svg_path} ({completed.returncode}): {detail}"
        )
    _validate_ico_file(ico_path)
    return ico_path


def _package_license_label(metadata: Mapping[str, object]) -> str:
    expression = metadata.get("license_expression")
    if isinstance(expression, str) and expression.strip():
        return expression.strip()
    license_name = metadata.get("license")
    if isinstance(license_name, str) and license_name.strip():
        first_line = license_name.strip().splitlines()[0].strip()
        return first_line[:120]
    return "See package distribution metadata"


def write_third_party_notices(
    staging_dir: Path,
    *,
    repo_root: Path,
    pip_inspection: Mapping[str, object],
) -> Path:
    """Copy ``LICENSE`` and ``NOTICE`` and write ``licenses/THIRD-PARTY-NOTICES.txt``."""

    license_src = repo_root / "LICENSE"
    notice_src = repo_root / "NOTICE"
    if not license_src.is_file():
        raise FileNotFoundError(f"LICENSE file not found: {license_src}")
    if not notice_src.is_file():
        raise FileNotFoundError(f"NOTICE file not found: {notice_src}")

    licenses_dir = staging_dir / "licenses"
    licenses_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(license_src, licenses_dir / "LICENSE")
    shutil.copyfile(notice_src, licenses_dir / "NOTICE")

    installed_raw = pip_inspection.get("installed", [])
    package_lines: list[str] = []
    if isinstance(installed_raw, list):
        records: list[tuple[str, str, str]] = []
        for entry in installed_raw:
            if not isinstance(entry, Mapping):
                continue
            metadata = entry.get("metadata")
            if not isinstance(metadata, Mapping):
                continue
            name = metadata.get("name")
            version = metadata.get("version")
            if not isinstance(name, str) or not isinstance(version, str):
                continue
            records.append((name.strip(), version.strip(), _package_license_label(metadata)))
        for name, version, lic in sorted(records, key=lambda item: item[0].casefold()):
            package_lines.append(f"- {name} {version} — License: {lic}")

    if not package_lines:
        package_lines.append("- (No installed Python packages recorded)")

    notices_text = "\n".join(
        [
            "PostFader Third-Party Software Notices",
            "======================================",
            "",
            "1. PostFader",
            "   Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).",
            "",
            "2. Embedded Python Runtime (python-build-standalone / CPython)",
            (
                f"   Includes CPython {PYTHON_STANDALONE_SPEC['python_version']} from "
                f"python-build-standalone ({PYTHON_STANDALONE_SPEC['tag']})."
            ),
            "   Licensed under the Python Software Foundation License Version 2 (PSF-2.0).",
            "",
            "3. PySide6 and Qt 6 Libraries (LGPLv3 Notice)",
            "   The PostFader GUI uses PySide6 and Qt 6 shared libraries licensed under the",
            "   GNU Lesser General Public License version 3 (LGPLv3).",
            "   Qt 6 and PySide6 libraries are dynamically linked as separate shared",
            "   libraries inside runtime\\Lib\\site-packages\\PySide6 so end users can",
            "   inspect, modify, or replace the LGPLv3 components.",
            "",
            "4. Bundled Python Packages",
            *package_lines,
            "",
        ]
    )
    notices_path = licenses_dir / "THIRD-PARTY-NOTICES.txt"
    notices_path.write_text(notices_text, encoding="utf-8")
    return notices_path


def _is_allowed_runtime_tests_dir(parts_folded: tuple[str, ...]) -> bool:
    if len(parts_folded) < 3 or parts_folded[0] != "runtime" or parts_folded[1] != "lib":
        return False
    if len(parts_folded) >= 4 and parts_folded[2] == "site-packages":
        return parts_folded[3] != "fl_studio_mcp"
    return True


def inspect_staging_hygiene(
    staging_dir: Path,
    *,
    forbidden_substrings: Sequence[str] = (),
) -> list[str]:
    """Validate required staging layout and verify no tests/repo/host leaks exist."""

    failures: list[str] = []
    if not staging_dir.is_dir():
        return [f"staging directory does not exist: {staging_dir}"]

    required_files = (
        "install-manifest.json",
        "assets/postfader.ico",
        "runtime/python.exe",
        "runtime/pythonw.exe",
        "licenses/LICENSE",
        "licenses/NOTICE",
        "licenses/THIRD-PARTY-NOTICES.txt",
    )
    for rel in required_files:
        candidate = staging_dir / rel
        if candidate.is_symlink():
            failures.append(f"required file must not be a symlink: {rel}")
        elif not candidate.is_file():
            failures.append(f"required staged file is missing: {rel}")

    manifest_path = staging_dir / "install-manifest.json"
    if manifest_path.is_file() and not manifest_path.is_symlink():
        try:
            manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            failures.append(f"install-manifest.json is invalid JSON: {error}")
        else:
            if not isinstance(manifest_data, dict):
                failures.append("install-manifest.json must contain a JSON object")
            elif manifest_data.get("layout_version") != 1:
                failures.append("install-manifest.json must have layout_version == 1")

    ico_path = staging_dir / "assets/postfader.ico"
    if ico_path.is_file() and not ico_path.is_symlink():
        try:
            _validate_ico_file(ico_path)
        except ValueError as error:
            failures.append(str(error))

    always_forbidden_dirs = {".git", ".github", ".private", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
    for current_root, dirnames, filenames in os.walk(staging_dir, followlinks=False):
        rel_root = Path(current_root).relative_to(staging_dir)
        for dirname in list(dirnames):
            dir_path = Path(current_root) / dirname
            if dir_path.is_symlink():
                failures.append(f"symbolic link directory in staging: {(rel_root / dirname).as_posix()}")
                continue
            folded = dirname.casefold()
            rel_parts_folded = tuple(part.casefold() for part in (rel_root / dirname).parts)
            if folded in always_forbidden_dirs:
                failures.append(f"forbidden directory in staging: {(rel_root / dirname).as_posix()}")
            elif folded == "tests" and not _is_allowed_runtime_tests_dir(rel_parts_folded):
                failures.append(f"forbidden tests directory in staging: {(rel_root / dirname).as_posix()}")
        for filename in filenames:
            file_path = Path(current_root) / filename
            if file_path.is_symlink():
                failures.append(f"symbolic link file in staging: {(rel_root / filename).as_posix()}")

    text_targets = [
        staging_dir / "install-manifest.json",
        staging_dir / "licenses" / "THIRD-PARTY-NOTICES.txt",
    ]
    cleaned_forbidden = [item for item in forbidden_substrings if item]
    for target in text_targets:
        if not target.is_file() or target.is_symlink():
            continue
        try:
            text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            failures.append(f"could not read {target.name} for hygiene check: {error}")
            continue
        rel_name = target.relative_to(staging_dir).as_posix()
        for forbidden in cleaned_forbidden:
            if forbidden in text or forbidden.replace("\\", "\\\\") in text:
                failures.append(f"forbidden host substring leaked in {rel_name}: {forbidden}")
        for label, pattern in _HOST_LEAK_PATTERNS:
            if pattern.search(text):
                failures.append(f"{label} leaked in {rel_name}")

    return failures


def _load_generate_sbom():
    path = Path(__file__).resolve().with_name("generate_sbom.py")
    spec = importlib.util.spec_from_file_location("postfader_generate_sbom", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load SBOM generator at {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _version_from_inspection(inspection_path: Path, project_name: str) -> str | None:
    payload = json.loads(inspection_path.read_text(encoding="utf-8"))
    installed = payload.get("installed", [])
    if not isinstance(installed, list):
        return None
    target = re.sub(r"[-_.]+", "-", project_name).lower()
    for item in installed:
        if not isinstance(item, Mapping):
            continue
        metadata = item.get("metadata")
        if not isinstance(metadata, Mapping):
            continue
        name = metadata.get("name")
        version = metadata.get("version")
        if isinstance(name, str) and isinstance(version, str):
            if re.sub(r"[-_.]+", "-", name).lower() == target:
                return version.strip()
    return None


def build_windows_installer_sbom(
    *,
    inspection_path: Path,
    output_path: Path,
    installer_artifacts: Sequence[Path],
    python_standalone_spec: Mapping[str, str],
) -> Path:
    """Build a CycloneDX 1.6 SBOM covering Python deps, embedded Python, and installer files."""

    generator = _load_generate_sbom()
    project_name = "postfader-fl-studio-mcp"
    inspected_version = _version_from_inspection(inspection_path, project_name)
    project_version = inspected_version or _project_metadata(ROOT)[0]

    bom = generator.generate_sbom(
        inspection_path,
        output_path,
        project_name=project_name,
        project_version=project_version,
        artifacts=list(installer_artifacts),
        root=ROOT,
    )

    py_version = python_standalone_spec["python_version"]
    tag = python_standalone_spec["tag"]
    asset_name = python_standalone_spec["asset_name"]
    url = python_standalone_spec["url"]
    py_sha256 = python_standalone_spec["sha256"].strip().lower()
    if not _SHA256_HEX_RE.fullmatch(py_sha256):
        raise ValueError(f"invalid python-build-standalone sha256: {py_sha256!r}")

    py_ref = f"pkg:generic/python-build-standalone@{py_version}%2B{tag}"
    runtime_component: dict[str, object] = {
        "type": "library",
        "bom-ref": py_ref,
        "name": "python-build-standalone",
        "version": f"{py_version}+{tag}",
        "purl": py_ref,
        "description": f"Embedded Windows Python {py_version} runtime ({asset_name})",
        "licenses": [{"expression": "PSF-2.0"}],
        "hashes": [{"alg": "SHA-256", "content": py_sha256}],
        "properties": [
            {"name": "postfader:asset-name", "value": asset_name},
            {"name": "postfader:release-tag", "value": tag},
            {"name": "postfader:download-url", "value": url},
        ],
    }

    components = bom.get("components")
    if not isinstance(components, list):
        raise AssertionError("CycloneDX components list was not initialized")
    components.append(runtime_component)
    bom["components"] = sorted(components, key=lambda item: str(item["bom-ref"]))

    dependencies = bom.get("dependencies")
    if isinstance(dependencies, list):
        project_ref = generator.package_ref(project_name, project_version)
        for dep in dependencies:
            if isinstance(dep, dict) and dep.get("ref") == project_ref:
                depends_on = dep.get("dependsOn")
                if isinstance(depends_on, list) and py_ref not in depends_on:
                    depends_on.append(py_ref)
                    depends_on.sort()
        dependencies.append({"ref": py_ref, "dependsOn": []})

    serial_seed = f"{bom['serialNumber']}|python-build-standalone@{py_version}+{tag}:{py_sha256}"
    bom["serialNumber"] = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, serial_seed)}"

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(bom, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return output_path


def render_winget_manifests(
    *,
    version: str,
    release_repository: str,
    installer_url: str,
    installer_sha256: str,
    output_dir: Path,
    package_identifier: str = DEFAULT_WINGET_PACKAGE_ID,
) -> tuple[Path, Path, Path]:
    """Render winget 1.6.0 version, defaultLocale, and installer YAML manifests."""

    cleaned_version = version.strip()
    if not cleaned_version or any(ch.isspace() for ch in cleaned_version):
        raise ValueError(f"winget version must be non-empty without whitespace: {version!r}")
    cleaned_repo = _validate_repo_slug(release_repository)
    cleaned_url = installer_url.strip()
    if not cleaned_url.startswith("https://") or any(ch.isspace() for ch in cleaned_url):
        raise ValueError(f"winget installer_url must be a clean HTTPS URL: {installer_url!r}")
    cleaned_sha = installer_sha256.strip().upper()
    if not _SHA256_HEX_RE.fullmatch(cleaned_sha):
        raise ValueError(f"winget installer_sha256 must be 64 hex chars: {installer_sha256!r}")
    cleaned_id = package_identifier.strip()
    if not cleaned_id or any(ch.isspace() for ch in cleaned_id):
        raise ValueError(f"invalid winget package_identifier: {package_identifier!r}")

    output_dir.mkdir(parents=True, exist_ok=True)
    version_path = output_dir / f"{cleaned_id}.yaml"
    locale_path = output_dir / f"{cleaned_id}.locale.en-US.yaml"
    installer_path = output_dir / f"{cleaned_id}.installer.yaml"

    repo_url = f"https://github.com/{cleaned_repo}"
    version_yaml = (
        f"PackageIdentifier: {cleaned_id}\n"
        f"PackageVersion: {cleaned_version}\n"
        "DefaultLocale: en-US\n"
        "ManifestType: version\n"
        "ManifestVersion: 1.6.0\n"
    )
    locale_yaml = (
        f"PackageIdentifier: {cleaned_id}\n"
        f"PackageVersion: {cleaned_version}\n"
        "PackageLocale: en-US\n"
        "Publisher: ZEROD4Y\n"
        f"PublisherUrl: {repo_url}\n"
        f"PublisherSupportUrl: {repo_url}/issues\n"
        "PackageName: PostFader\n"
        f"PackageUrl: {repo_url}\n"
        "License: Apache-2.0\n"
        f"LicenseUrl: {repo_url}/blob/main/LICENSE\n"
        "ShortDescription: FL Studio MCP server with guided setup wizard and maintenance center\n"
        "ManifestType: defaultLocale\n"
        "ManifestVersion: 1.6.0\n"
    )
    installer_yaml = (
        f"PackageIdentifier: {cleaned_id}\n"
        f"PackageVersion: {cleaned_version}\n"
        "InstallerLocale: en-US\n"
        "InstallerType: inno\n"
        "Scope: user\n"
        "InstallModes:\n"
        "  - interactive\n"
        "  - silent\n"
        "  - silentWithProgress\n"
        "UpgradeBehavior: install\n"
        "Installers:\n"
        "  - Architecture: x64\n"
        f"    InstallerUrl: {cleaned_url}\n"
        f"    InstallerSha256: {cleaned_sha}\n"
        "ManifestType: installer\n"
        "ManifestVersion: 1.6.0\n"
    )

    version_path.write_text(version_yaml, encoding="utf-8")
    locale_path.write_text(locale_yaml, encoding="utf-8")
    installer_path.write_text(installer_yaml, encoding="utf-8")
    return version_path, locale_path, installer_path


def safe_extract_tar_gz(archive_path: Path, dest_dir: Path) -> Path:
    """Safely extract ``archive_path`` into ``dest_dir``, rejecting links and traversals."""

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_root = dest_dir.resolve()
    with tarfile.open(archive_path, "r:gz") as archive:
        members = archive.getmembers()
        for member in members:
            if member.issym() or member.islnk() or member.isdev():
                raise ValueError(f"unsafe link or special tar member rejected: {member.name}")
            if not (member.isdir() or member.isfile()):
                raise ValueError(f"unsupported tar member type rejected: {member.name}")
            if member.name.startswith(("/", "\\")) or "\\" in member.name:
                raise ValueError(f"unsafe tar member path rejected: {member.name}")
            posix_path = PurePosixPath(member.name)
            if ".." in posix_path.parts or (
                posix_path.parts and ":" in posix_path.parts[0]
            ):
                raise ValueError(f"path traversal tar member rejected: {member.name}")
            target = (dest_root / Path(*posix_path.parts)).resolve()
            if target != dest_root and not target.is_relative_to(dest_root):
                raise ValueError(f"tar member escapes destination directory: {member.name}")
        use_data_filter = hasattr(tarfile, "data_filter")
        for member in members:
            if use_data_filter:
                archive.extract(member, dest_root, filter="data")
            else:
                archive.extract(member, dest_root)
    return dest_dir


def download_python_standalone(
    spec: Mapping[str, str],
    *,
    cache_dir: Path | None,
    download_dir: Path,
) -> Path:
    """Obtain and SHA-256-verify the pinned ``python-build-standalone`` tarball."""

    asset_name = spec["asset_name"]
    url = spec["url"]
    expected_sha256 = spec["sha256"]
    if cache_dir is not None:
        cached = cache_dir / asset_name
        if cached.is_file():
            verify_sha256(cached, expected_sha256)
            return cached

    if not url.startswith("https://"):
        raise ValueError(f"refusing non-HTTPS python-build-standalone URL: {url!r}")
    download_dir.mkdir(parents=True, exist_ok=True)
    target = download_dir / asset_name
    tmp_target = download_dir / f"{asset_name}.part"
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "PostFader-Windows-Runtime-Builder/1.0"},
    )
    with urllib.request.urlopen(request, timeout=120.0) as response:
        with tmp_target.open("wb") as handle:
            shutil.copyfileobj(response, handle, length=1024 * 1024)
    os.replace(tmp_target, target)
    verify_sha256(target, expected_sha256)
    return target


def _isolated_python_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONNOUSERSITE"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["FL_BRIDGE_SANDBOXED"] = "1"
    env["FL_BRIDGE_ENABLE_MIDI"] = "0"
    env["FL_BRIDGE_ENABLE_WRITES"] = "0"
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    return env


def _locate_wheel(wheel_dir: Path) -> Path:
    if not wheel_dir.is_dir():
        raise FileNotFoundError(f"wheel directory not found: {wheel_dir}")
    wheels = sorted(wheel_dir.glob("postfader_fl_studio_mcp-*.whl"))
    if not wheels:
        raise FileNotFoundError(f"no postfader_fl_studio_mcp wheel found in {wheel_dir}")
    if len(wheels) > 1:
        raise ValueError(f"expected exactly one wheel in {wheel_dir}, found {len(wheels)}")
    return wheels[0]


def _run_staged_smoke_checks(staging_dir: Path) -> None:
    runtime_dir = staging_dir / "runtime"
    python_exe = runtime_dir / "python.exe"
    doctor_exe = runtime_dir / "Scripts" / "postfader-doctor.exe"
    env = _isolated_python_env()

    commands: list[list[str]] = [
        [os.fspath(python_exe), "-I", "-B", "-X", "utf8", "-c", "import fl_studio_mcp.mcp_server"],
        (
            [os.fspath(doctor_exe), "--help"]
            if doctor_exe.is_file()
            else [os.fspath(python_exe), "-I", "-B", "-X", "utf8", "-m", "fl_studio_mcp.diagnostics", "--help"]
        ),
        [os.fspath(python_exe), "-I", "-B", "-X", "utf8", "-m", "fl_studio_mcp.gui", "--smoke-exit"],
    ]
    for command in commands:
        completed = subprocess.run(
            command,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()
            raise RuntimeError(
                f"staged runtime smoke command failed ({' '.join(command)}): {detail}"
            )


def build_windows_runtime(
    *,
    output_dir: Path,
    release_repository: str,
    wheel_dir: Path,
    cache_dir: Path | None = None,
    sbom_output: Path | None = None,
    installer_artifacts: Sequence[Path] = (),
    svg_path: Path = DEFAULT_SVG_PATH,
    repo_root: Path = ROOT,
    run_smoke: bool = True,
) -> Path:
    """Stage the complete embedded Windows runtime tree into ``output_dir``."""

    version, _ = _project_metadata(repo_root)
    cleaned_repo = _validate_repo_slug(release_repository)
    wheel_path = _locate_wheel(wheel_dir)

    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="postfader-win-stage-") as raw_tmp:
        tmp_root = Path(raw_tmp)
        archive_path = download_python_standalone(
            PYTHON_STANDALONE_SPEC,
            cache_dir=cache_dir,
            download_dir=tmp_root / "downloads",
        )
        extract_dir = tmp_root / "extracted"
        safe_extract_tar_gz(archive_path, extract_dir)
        extracted_python = extract_dir / "python"
        if not extracted_python.is_dir():
            raise ValueError(
                f"expected 'python/' root inside {PYTHON_STANDALONE_SPEC['asset_name']}"
            )
        runtime_dir = output_dir / "runtime"
        shutil.move(os.fspath(extracted_python), os.fspath(runtime_dir))

        python_exe = runtime_dir / "python.exe"
        if not python_exe.is_file():
            raise FileNotFoundError(f"staged python.exe not found at {python_exe}")

        env = _isolated_python_env()
        install_cmd = [
            os.fspath(python_exe),
            "-I",
            "-X",
            "utf8",
            "-m",
            "pip",
            "install",
            "--no-cache-dir",
            "--no-compile",
            "--no-warn-script-location",
            f"postfader-fl-studio-mcp[gui] @ {wheel_path.resolve().as_uri()}",
        ]
        installed = subprocess.run(
            install_cmd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if installed.returncode != 0:
            detail = (installed.stderr or installed.stdout).strip()
            raise RuntimeError(f"staged pip install failed: {detail}")

        inspect_cmd = [
            os.fspath(python_exe),
            "-I",
            "-B",
            "-X",
            "utf8",
            "-m",
            "pip",
            "inspect",
            "--local",
        ]
        inspected = subprocess.run(
            inspect_cmd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if inspected.returncode != 0:
            detail = (inspected.stderr or inspected.stdout).strip()
            raise RuntimeError(f"staged pip inspect failed: {detail}")

        inspection_path = tmp_root / "pip-inspect.json"
        inspection_path.write_text(inspected.stdout, encoding="utf-8")
        pip_inspection = json.loads(inspected.stdout)

        render_ico_from_svg(
            svg_path,
            output_dir / "assets" / "postfader.ico",
            python_exe=python_exe,
        )
        write_install_manifest(
            output_dir,
            version=version,
            python_version=PYTHON_STANDALONE_SPEC["python_version"],
            release_repository=cleaned_repo,
        )
        write_third_party_notices(
            output_dir,
            repo_root=repo_root,
            pip_inspection=pip_inspection,
        )

        forbidden = [
            os.fspath(repo_root),
            os.fspath(output_dir),
            os.fspath(tmp_root),
        ]
        for env_var in ("RUNNER_TEMP", "RUNNER_WORKSPACE", "GITHUB_WORKSPACE", "USERPROFILE", "HOME"):
            val = os.environ.get(env_var, "").strip()
            if val and len(val) > 3:
                forbidden.append(val)
        hygiene_failures = inspect_staging_hygiene(
            output_dir,
            forbidden_substrings=forbidden,
        )
        if hygiene_failures:
            raise ValueError(
                "staging hygiene verification failed: " + "; ".join(hygiene_failures)
            )

        if run_smoke:
            _run_staged_smoke_checks(output_dir)

        if sbom_output is not None:
            build_windows_installer_sbom(
                inspection_path=inspection_path,
                output_path=sbom_output,
                installer_artifacts=installer_artifacts,
                python_standalone_spec=PYTHON_STANDALONE_SPEC,
            )

    return output_dir


def main(argv: list[str] | None = None) -> int:
    _, default_repo = _project_metadata(ROOT)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "build" / "windows-runtime",
        help="Destination directory for the staged Windows runtime tree.",
    )
    parser.add_argument(
        "--repo",
        default=default_repo,
        help="GitHub owner/repo slug recorded in install-manifest.json.",
    )
    parser.add_argument(
        "--wheel-dir",
        type=Path,
        default=ROOT / "dist",
        help="Directory containing the built postfader_fl_studio_mcp wheel.",
    )
    parser.add_argument(
        "--skip-download-cache-dir",
        type=Path,
        default=None,
        help="Optional cache directory containing python-build-standalone tar.gz.",
    )
    parser.add_argument(
        "--sbom-output",
        type=Path,
        default=None,
        help="Optional output path for the CycloneDX 1.6 Windows installer SBOM.",
    )
    parser.add_argument(
        "--installer-artifacts",
        nargs="*",
        type=Path,
        default=(),
        help="Optional installer artifacts to include in the CycloneDX SBOM.",
    )
    parser.add_argument(
        "--skip-smoke",
        action="store_true",
        help="Skip executing staged runtime smoke checks (for cross-OS testing).",
    )
    args = parser.parse_args(argv)

    try:
        staged = build_windows_runtime(
            output_dir=args.output_dir,
            release_repository=args.repo,
            wheel_dir=args.wheel_dir,
            cache_dir=args.skip_download_cache_dir,
            sbom_output=args.sbom_output,
            installer_artifacts=args.installer_artifacts,
            run_smoke=not args.skip_smoke,
        )
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
        print(f"Windows runtime staging failed: {error}", file=sys.stderr)
        return 1

    print(f"Windows runtime staged: {staged}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
