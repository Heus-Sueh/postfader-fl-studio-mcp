"""Hermetic unit tests for the Windows embedded runtime builder and SVG icon."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import re
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
sys.path.insert(0, os.fspath(ROOT))


def load_builder():
    path = SCRIPTS_DIR / "build_windows_runtime.py"
    spec = importlib.util.spec_from_file_location("postfader_build_windows_runtime", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_public_tree_checker():
    path = SCRIPTS_DIR / "check_public_tree.py"
    spec = importlib.util.spec_from_file_location("postfader_check_public_tree", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _minimal_ico_bytes(sizes: tuple[int, ...] = (16, 32, 48, 256)) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = bytearray()
    payload = bytearray()
    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    for size in sizes:
        dim = 0 if size >= 256 else size
        entries.extend(
            struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(fake_png), offset)
        )
        payload.extend(fake_png)
        offset += len(fake_png)
    return header + bytes(entries) + bytes(payload)


def _make_clean_staging_tree(staging_dir: Path, builder) -> None:
    (staging_dir / "runtime").mkdir(parents=True, exist_ok=True)
    (staging_dir / "runtime" / "python.exe").write_bytes(b"MZ")
    (staging_dir / "runtime" / "pythonw.exe").write_bytes(b"MZ")
    (staging_dir / "assets").mkdir(parents=True, exist_ok=True)
    (staging_dir / "assets" / "postfader.ico").write_bytes(_minimal_ico_bytes())
    builder.write_install_manifest(
        staging_dir,
        version="12.0.3",
        python_version="3.12.16",
        release_repository="Heus-Sueh/postfader-fl-studio-mcp",
    )
    builder.write_third_party_notices(
        staging_dir,
        repo_root=ROOT,
        pip_inspection={
            "installed": [
                {
                    "metadata": {
                        "name": "postfader-fl-studio-mcp",
                        "version": "12.0.3",
                        "license_expression": "Apache-2.0",
                    }
                },
                {
                    "metadata": {
                        "name": "PySide6-Essentials",
                        "version": "6.8.1",
                        "license": "LGPL-3.0-only",
                    }
                },
            ]
        },
    )


class WindowsRuntimeBuilderTests(unittest.TestCase):
    def test_python_standalone_spec_is_pinned(self) -> None:
        builder = load_builder()
        spec = builder.PYTHON_STANDALONE_SPEC
        self.assertEqual(
            set(spec),
            {"tag", "python_version", "asset_name", "url", "sha256"},
        )
        self.assertTrue(spec["python_version"].startswith("3.12."))
        self.assertTrue(spec["url"].startswith("https://github.com/astral-sh/python-build-standalone/"))
        self.assertIn("x86_64-pc-windows-msvc-install_only_stripped.tar.gz", spec["asset_name"])
        self.assertEqual(len(spec["sha256"]), 64)

    def test_verify_sha256_accepts_match_and_rejects_tamper(self) -> None:
        builder = load_builder()
        with tempfile.TemporaryDirectory(prefix="postfader-sha256-") as raw:
            target = Path(raw) / "runtime.tar.gz"
            original = b"postfader-windows-runtime-payload"
            target.write_bytes(original)
            expected = hashlib.sha256(original).hexdigest()

            builder.verify_sha256(target, expected)
            builder.verify_sha256(target, expected.upper())

            tampered = bytearray(original)
            tampered[0] ^= 0x01
            target.write_bytes(bytes(tampered))
            with self.assertRaises(ValueError):
                builder.verify_sha256(target, expected)

    def test_install_manifest_and_staging_hygiene(self) -> None:
        builder = load_builder()
        with tempfile.TemporaryDirectory(prefix="postfader-staging-") as raw:
            staging = Path(raw) / "staging"
            staging.mkdir()
            _make_clean_staging_tree(staging, builder)

            manifest_path = staging / "install-manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["layout_version"], 1)
            self.assertEqual(manifest["version"], "12.0.3")
            self.assertEqual(manifest["python_version"], "3.12.16")
            self.assertEqual(
                manifest["release_repository"],
                "Heus-Sueh/postfader-fl-studio-mcp",
            )
            self.assertEqual(builder.inspect_staging_hygiene(staging), [])

            # CPython stdlib and third-party site-packages tests/ directories are allowed,
            # while top-level, runtime/tests, and fl_studio_mcp/tests must fail hygiene.
            stdlib_tests = staging / "runtime" / "Lib" / "lib2to3" / "tests"
            stdlib_tests.mkdir(parents=True)
            third_party_tests = staging / "runtime" / "Lib" / "site-packages" / "other_pkg" / "tests"
            third_party_tests.mkdir(parents=True)
            self.assertEqual(builder.inspect_staging_hygiene(staging), [])

            fl_tests = staging / "runtime" / "Lib" / "site-packages" / "fl_studio_mcp" / "tests"
            fl_tests.mkdir(parents=True)
            failures_fl_tests = builder.inspect_staging_hygiene(staging)
            self.assertTrue(
                any("fl_studio_mcp/tests" in item for item in failures_fl_tests),
                msg=failures_fl_tests,
            )
            fl_tests.rmdir()
            fl_tests.parent.rmdir()

            # Injecting tests/ must fail hygiene.
            (staging / "tests").mkdir()
            (staging / "tests" / "test_leak.py").write_text("x = 1\n", encoding="utf-8")
            failures_with_tests = builder.inspect_staging_hygiene(staging)
            self.assertTrue(
                any("tests" in item for item in failures_with_tests),
                msg=failures_with_tests,
            )

            # Remove tests/ and inject a runner path into install-manifest.json.
            (staging / "tests" / "test_leak.py").unlink()
            (staging / "tests").rmdir()
            leaked = dict(manifest)
            leaked["build_root"] = r"D:\a\postfader\runner\work"
            manifest_path.write_text(json.dumps(leaked), encoding="utf-8")
            failures_with_leak = builder.inspect_staging_hygiene(
                staging,
                forbidden_substrings=(r"D:\a\postfader",),
            )
            self.assertTrue(failures_with_leak)

            # Backslash-escaped forbidden substring without matching _HOST_LEAK_PATTERNS
            leaked_escaped = dict(manifest)
            leaked_escaped["build_root"] = r"X:\custom_secret_root\work"
            manifest_path.write_text(json.dumps(leaked_escaped), encoding="utf-8")
            failures_escaped = builder.inspect_staging_hygiene(
                staging,
                forbidden_substrings=(r"X:\custom_secret_root",),
            )
            self.assertTrue(
                any("custom_secret_root" in item for item in failures_escaped),
                msg=failures_escaped,
            )

            # Missing runtime/pythonw.exe must fail hygiene
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            (staging / "runtime" / "pythonw.exe").unlink()
            failures_no_pythonw = builder.inspect_staging_hygiene(staging)
            self.assertTrue(
                any("runtime/pythonw.exe" in item for item in failures_no_pythonw),
                msg=failures_no_pythonw,
            )

    def test_third_party_notices_copies_license_notice_and_avoids_host_paths(self) -> None:
        builder = load_builder()
        with tempfile.TemporaryDirectory(prefix="postfader-notices-") as raw:
            staging = Path(raw) / "staging"
            staging.mkdir()
            leaked_direct_url = "file://" + "/".join(("", "home", "runner", "work", "repo"))
            notices_path = builder.write_third_party_notices(
                staging,
                repo_root=ROOT,
                pip_inspection={
                    "installed": [
                        {
                            "metadata": {
                                "name": "postfader-fl-studio-mcp",
                                "version": "12.0.3",
                                "license_expression": "Apache-2.0",
                            },
                            "direct_url": {"url": leaked_direct_url},
                        },
                        {
                            "metadata": {
                                "name": "PySide6-Essentials",
                                "version": "6.8.1",
                                "license": "LGPL-3.0-only",
                            }
                        },
                    ]
                },
            )
            self.assertTrue((staging / "licenses" / "LICENSE").is_file())
            self.assertTrue((staging / "licenses" / "NOTICE").is_file())
            text = notices_path.read_text(encoding="utf-8")
            self.assertIn("PSF", text)
            self.assertIn("LGPLv3", text)
            self.assertIn("PySide6", text)
            self.assertNotIn("/".join(("", "home", "runner")), text)

    def test_safe_extract_tar_gz_rejects_traversal_and_symlinks(self) -> None:
        builder = load_builder()
        with tempfile.TemporaryDirectory(prefix="postfader-tar-") as raw:
            root = Path(raw)

            traversal_tar = root / "traversal.tar.gz"
            with tarfile.open(traversal_tar, "w:gz") as tf:
                info = tarfile.TarInfo("../escape.txt")
                payload = b"bad"
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            with self.assertRaises(ValueError):
                builder.safe_extract_tar_gz(traversal_tar, root / "out1")

            symlink_tar = root / "symlink.tar.gz"
            with tarfile.open(symlink_tar, "w:gz") as tf:
                info = tarfile.TarInfo("python/link")
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tf.addfile(info)
            with self.assertRaises(ValueError):
                builder.safe_extract_tar_gz(symlink_tar, root / "out2")

    def test_render_ico_from_svg_invokes_python_exe_and_validates_ico_header(self) -> None:
        builder = load_builder()
        with tempfile.TemporaryDirectory(prefix="postfader-ico-") as raw:
            root = Path(raw)
            svg_path = root / "icon.svg"
            svg_path.write_text("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 256 256'/>", encoding="utf-8")
            ico_path = root / "assets" / "postfader.ico"
            fake_python = root / "runtime" / "python.exe"
            fake_python.parent.mkdir(parents=True)
            fake_python.write_bytes(b"MZ")

            def fake_run(cmd, **kwargs):
                out_arg = Path(cmd[-1])
                out_arg.parent.mkdir(parents=True, exist_ok=True)
                out_arg.write_bytes(_minimal_ico_bytes())
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch.object(builder.subprocess, "run", side_effect=fake_run) as mocked:
                result = builder.render_ico_from_svg(
                    svg_path,
                    ico_path,
                    python_exe=fake_python,
                )
            self.assertEqual(result, ico_path)
            self.assertTrue(ico_path.is_file())
            self.assertEqual(mocked.call_count, 1)
            invoked_cmd = mocked.call_args.args[0]
            self.assertEqual(invoked_cmd[1:5], ["-I", "-B", "-X", "utf8"])
            self.assertEqual(mocked.call_args.kwargs.get("encoding"), "utf-8")
            raw_ico = ico_path.read_bytes()
            reserved, ico_type, count = struct.unpack("<HHH", raw_ico[:6])
            self.assertEqual((reserved, ico_type, count), (0, 1, 4))

    def test_windows_sbom_includes_python_standalone_and_installer_artifact(self) -> None:
        builder = load_builder()
        with tempfile.TemporaryDirectory(prefix="postfader-win-sbom-") as raw:
            root = Path(raw)
            exe = root / "PostFader-Setup-v12.0.3-win-x64.exe"
            exe.write_bytes(b"MZ-fake-inno-setup-installer")
            expected_exe_sha = hashlib.sha256(exe.read_bytes()).hexdigest()

            inspection = root / "pip-inspect.json"
            inspection.write_text(
                json.dumps(
                    {
                        "installed": [
                            {
                                "metadata": {
                                    "name": "postfader-fl-studio-mcp",
                                    "version": "12.0.3",
                                    "license_expression": "Apache-2.0",
                                    "requires_dist": ["PySide6-Essentials>=6.8"],
                                },
                                "requested": True,
                            },
                            {
                                "metadata": {
                                    "name": "PySide6-Essentials",
                                    "version": "6.8.1",
                                    "license": "LGPL-3.0-only",
                                    "requires_dist": [],
                                },
                                "requested": False,
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            output = root / "PostFader-v12.0.3-Windows-Installer-SBOM.cdx.json"
            result = builder.build_windows_installer_sbom(
                inspection_path=inspection,
                output_path=output,
                installer_artifacts=[exe],
                python_standalone_spec=builder.PYTHON_STANDALONE_SPEC,
            )
            self.assertEqual(result, output)
            bom = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(bom["bomFormat"], "CycloneDX")
            self.assertEqual(bom["specVersion"], "1.6")

            components = bom["components"]
            by_name = {item["name"]: item for item in components}
            self.assertIn("python-build-standalone", by_name)
            py_component = by_name["python-build-standalone"]
            self.assertEqual(
                py_component["hashes"],
                [
                    {
                        "alg": "SHA-256",
                        "content": builder.PYTHON_STANDALONE_SPEC["sha256"],
                    }
                ],
            )
            self.assertIn(exe.name, by_name)
            exe_component = by_name[exe.name]
            self.assertEqual(exe_component["type"], "file")
            self.assertEqual(
                exe_component["hashes"],
                [{"alg": "SHA-256", "content": expected_exe_sha}],
            )

    def test_winget_manifests_parameterize_repo_and_sha256(self) -> None:
        builder = load_builder()
        with tempfile.TemporaryDirectory(prefix="postfader-winget-") as raw:
            out_dir = Path(raw) / "winget"
            repo = "Heus-Sueh/postfader-fl-studio-mcp"
            version = "12.0.3"
            url = (
                f"https://github.com/{repo}/releases/download/v{version}/"
                f"PostFader-Setup-v{version}-win-x64.exe"
            )
            digest_lower = "a" * 64
            version_yaml, locale_yaml, installer_yaml = builder.render_winget_manifests(
                version=version,
                release_repository=repo,
                installer_url=url,
                installer_sha256=digest_lower,
                output_dir=out_dir,
            )
            for path in (version_yaml, locale_yaml, installer_yaml):
                self.assertTrue(path.is_file())
                content = path.read_text(encoding="utf-8")
                self.assertIn(f"PackageVersion: {version}", content)

            locale_text = locale_yaml.read_text(encoding="utf-8")
            self.assertIn(f"https://github.com/{repo}", locale_text)

            installer_text = installer_yaml.read_text(encoding="utf-8")
            self.assertIn(f"InstallerUrl: {url}", installer_text)
            self.assertIn(f"InstallerSha256: {digest_lower.upper()}", installer_text)
            self.assertIn("Scope: user", installer_text)

            with self.assertRaises(ValueError):
                builder.render_winget_manifests(
                    version="12.0.3\nInjectedKey: bad",
                    release_repository=repo,
                    installer_url=url,
                    installer_sha256=digest_lower,
                    output_dir=out_dir,
                )

    def test_postfader_icon_svg_is_valid_utf8_text_passing_public_tree(self) -> None:
        svg_path = ROOT / "docs" / "assets" / "postfader-icon.svg"
        self.assertTrue(svg_path.is_file(), msg=f"missing SVG icon: {svg_path}")
        raw_bytes = svg_path.read_bytes()
        self.assertNotIn(b"\0", raw_bytes)
        text = raw_bytes.decode("utf-8")
        root_elem = ET.fromstring(text)
        self.assertTrue(root_elem.tag.endswith("svg"))
        self.assertEqual(root_elem.attrib.get("viewBox"), "0 0 256 256")

        checker = load_public_tree_checker()
        failures = checker.check_file(Path("docs/assets/postfader-icon.svg"))
        self.assertEqual(failures, [])

    @staticmethod
    def _parse_iss_sections(text: str) -> dict[str, list[str]]:
        sections: dict[str, list[str]] = {"": []}
        current = ""
        for raw_line in text.splitlines():
            stripped = raw_line.strip()
            if not stripped or stripped.startswith(";"):
                continue
            if stripped.startswith("[") and stripped.endswith("]") and "=" not in stripped:
                current = stripped[1:-1].strip()
                sections.setdefault(current, [])
            else:
                sections[current].append(stripped)
        return sections

    @staticmethod
    def _parse_kv_lines(lines: list[str]) -> dict[str, str]:
        result: dict[str, str] = {}
        for line in lines:
            if "=" in line:
                key, value = line.split("=", 1)
                result[key.strip()] = value.strip()
        return result

    def test_inno_setup_script_enforces_per_user_languages_and_safe_launch(self) -> None:
        iss_rel = Path("installer/windows/postfader.iss")
        iss_path = ROOT / iss_rel
        self.assertTrue(iss_path.is_file(), msg=f"missing Inno Setup script: {iss_path}")

        raw_bytes = iss_path.read_bytes()
        self.assertNotIn(b"\0", raw_bytes)
        self.assertFalse(
            raw_bytes.startswith(b"\xef\xbb\xbf"),
            msg="postfader.iss should be UTF-8 without BOM",
        )
        text = raw_bytes.decode("utf-8")

        checker = load_public_tree_checker()
        self.assertEqual(checker.check_file(iss_rel), [])

        sections = self._parse_iss_sections(text)
        for required_section in (
            "Setup",
            "Languages",
            "CustomMessages",
            "Files",
            "Icons",
            "Run",
            "UninstallDelete",
            "Code",
        ):
            self.assertIn(required_section, sections)

        for define_name in ("MyAppVersion", "MyStagingDir", "MyRepoSlug", "MyOutputDir"):
            self.assertIn(f"#ifndef {define_name}", text)

        setup = self._parse_kv_lines(sections["Setup"])
        self.assertTrue(setup.get("AppId", "").startswith("{{"))
        self.assertIn("8E7B4F2C-5D91-4B6A-A31C-9F02E61D4C8A", setup.get("AppId", ""))
        self.assertEqual(setup.get("PrivilegesRequired"), "lowest")
        self.assertEqual(setup.get("DefaultDirName"), r"{localappdata}\PostFader")
        self.assertEqual(setup.get("ArchitecturesAllowed"), "x64compatible")
        self.assertEqual(setup.get("ArchitecturesInstallIn64BitMode"), "x64compatible")
        self.assertEqual(setup.get("CloseApplications"), "yes")
        self.assertEqual(setup.get("RestartApplications"), "no")
        self.assertEqual(setup.get("DisableProgramGroupPage"), "yes")
        self.assertEqual(setup.get("SolidCompression"), "yes")
        self.assertEqual(setup.get("Compression"), "lzma2/max")
        self.assertEqual(setup.get("WizardStyle"), "modern")
        self.assertEqual(
            setup.get("OutputBaseFilename"),
            "PostFader-Setup-v{#MyAppVersion}-win-x64",
        )

        languages_text = "\n".join(sections["Languages"])
        self.assertIn(r"compiler:Languages\BrazilianPortuguese.isl", languages_text)
        self.assertIn("compiler:Default.isl", languages_text)

        custom_messages = self._parse_kv_lines(sections["CustomMessages"])
        for msg_key in (
            "LaunchSetup",
            "FlRunningWarning",
            "CleanupClientsPrompt",
            "CleanupBridgePrompt",
            "CleanupManualClientsHeader",
        ):
            self.assertIn(f"ptbr.{msg_key}", custom_messages)
            self.assertIn(f"en.{msg_key}", custom_messages)

        icons_text = "\n".join(sections["Icons"])
        self.assertIn(r"{app}\runtime\pythonw.exe", icons_text)
        self.assertIn("-m fl_studio_mcp.gui", icons_text)
        self.assertIn(r"{app}\assets\postfader.ico", icons_text)

        run_text = "\n".join(sections["Run"])
        self.assertIn(r"{app}\runtime\pythonw.exe", run_text)
        self.assertIn("-m fl_studio_mcp.gui --first-run", run_text)
        self.assertIn("nowait postinstall skipifsilent", run_text)

        uninstall_delete_text = "\n".join(sections["UninstallDelete"])
        self.assertIn(r"{app}\runtime", uninstall_delete_text)

        code_text = "\n".join(sections["Code"])
        self.assertIn("InitializeSetup", code_text)
        self.assertIn("FL64.exe", code_text)
        self.assertIn("FL.exe", code_text)
        self.assertIn("WizardSilent", code_text)
        self.assertIn("CurUninstallStepChanged", code_text)
        self.assertIn("usUninstall", code_text)
        self.assertIn("not UninstallSilent", code_text)
        self.assertIn(r"runtime\python.exe", code_text)
        self.assertIn("-I -B -m fl_studio_mcp.gui.cleanup", code_text)
        self.assertIn("--unregister-clients", code_text)
        self.assertIn("--manual-notice-file", code_text)
        self.assertIn("LoadStringFromFile", code_text)
        self.assertIn("--remove-bridge", code_text)
        self.assertIn("--settings-file", code_text)
        self.assertIn(r"{userappdata}\PostFader\gui-settings.json", code_text)

    def test_windows_installer_workflow_is_isolated_from_release_yml(self) -> None:
        wf_rel = Path(".github/workflows/windows-installer.yml")
        wf_path = ROOT / wf_rel
        self.assertTrue(wf_path.is_file(), msg=f"missing workflow: {wf_path}")

        text = wf_path.read_text(encoding="utf-8")
        checker = load_public_tree_checker()
        self.assertEqual(checker.check_file(wf_rel), [])

        # Every `uses:` action must be pinned to a 40-char commit SHA.
        uses_lines = [
            line.strip()
            for line in text.splitlines()
            if re.match(r"^\s*(?:-\s*)?uses:\s+", line)
        ]
        self.assertTrue(uses_lines)
        pinned_re = re.compile(r"uses:\s+[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}\b")
        for line in uses_lines:
            self.assertRegex(line, pinned_re, msg=f"action not pinned by 40-char SHA: {line}")

        # No code-signing tools or actions in v1.
        lowered = text.lower()
        for forbidden in ("signtool", "signpath", "trusted-signing", "azure/login", ".pfx"):
            self.assertNotIn(forbidden, lowered, msg=f"unexpected signing reference: {forbidden}")

        # Required trigger paths and events.
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("pull_request:", text)
        for required_path in (
            "fl_studio_mcp/client_registry.py",
            "fl_studio_mcp/gui/**",
            "installer/**",
            "scripts/build_windows_runtime.py",
            "docs/assets/postfader-icon.svg",
            ".github/workflows/windows-installer.yml",
        ):
            self.assertIn(required_path, text)
        self.assertIn('"v*"', text)

        # Split into build-and-smoke and publish-windows-installer jobs.
        self.assertIn("build-and-smoke:", text)
        self.assertIn("publish-windows-installer:", text)
        build_section, publish_section = text.split("publish-windows-installer:", 1)

        self.assertIn("runs-on: windows-latest", build_section)
        for required_check in (
            "scripts/check_public_tree.py",
            "ruff check fl_studio_mcp scripts",
            "pyright --project pyrightconfig.json",
            "scripts/run_safe_tests.py",
            ".[test,gui]",
            "QT_QPA_PLATFORM",
            "tests/test_gui_smoke.py",
            "scripts/build_windows_runtime.py",
            "postfader.iss",
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "postfader-doctor",
            "--smoke-exit",
            "unins000.exe",
            "build_windows_installer_sbom",
            "render_winget_manifests",
            "Windows-Installer-SBOM.cdx.json",
            "Windows-Installer-SHA256SUMS.txt",
            '"-X", "utf8", "-m", "pip", "inspect", "--local"',
        ):
            self.assertIn(required_check, build_section)

        # SBOM must be generated after iscc compiles the .exe so the .exe hash is bound.
        iscc_pos = build_section.find("postfader.iss")
        sbom_pos = build_section.find("build_windows_installer_sbom")
        self.assertGreater(sbom_pos, iscc_pos)

        # Multi-line pwsh install/test steps must enforce native-command failure and verify PySide6.
        self.assertIn("Install build, test, and static quality tools (without PySide6)", build_section)
        self.assertIn("Install GUI extra and run headless PySide6 smoke tests", build_section)
        dev_step, rest_after_dev = build_section.split(
            "Install build, test, and static quality tools (without PySide6)", 1
        )
        del dev_step
        dev_block, _after_dev = rest_after_dev.split("- name: Run Ruff lint", 1)
        _before_gui, rest_from_gui = build_section.split(
            "Install GUI extra and run headless PySide6 smoke tests", 1
        )
        gui_block, _rest = rest_from_gui.split("- name: Build wheel", 1)
        for block_name, block in (("dev_install", dev_block), ("gui_smoke", gui_block)):
            self.assertIn("shell: pwsh", block, msg=block_name)
            self.assertIn("$ErrorActionPreference = 'Stop'", block, msg=block_name)
            self.assertIn(
                "$PSNativeCommandUseErrorActionPreference = $true",
                block,
                msg=block_name,
            )
        self.assertIn('python -c "import PySide6"', gui_block)

        # Publish job must run on ubuntu-latest, enforce tag version guard, attest, and upload only 3 assets.
        self.assertIn("runs-on: ubuntu-latest", publish_section)
        self.assertIn("needs: [build-and-smoke]", publish_section)
        self.assertIn("startsWith(github.ref, 'refs/tags/v')", publish_section)
        self.assertIn("contents: write", publish_section)
        self.assertIn("id-token: write", publish_section)
        self.assertIn("attestations: write", publish_section)
        self.assertIn("GITHUB_REF_NAME", publish_section)
        self.assertIn("actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6", publish_section)
        self.assertIn("gh release upload", publish_section)
        self.assertIn("--clobber", publish_section)
        self.assertIn("gh release create", publish_section)

        # Never clobber release.yml's generic SBOM or SHA256SUMS filenames.
        sbom_or_sum_names = re.findall(
            r"PostFader-[^\"'\s/]*-(?:SBOM\.cdx\.json|SHA256SUMS\.txt)",
            text,
        )
        self.assertTrue(sbom_or_sum_names)
        for filename in sbom_or_sum_names:
            self.assertIn("Windows-Installer-", filename)
        release_text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertNotIn("Windows-Installer-", release_text)
        self.assertNotIn("postfader.iss", release_text)


if __name__ == "__main__":
    unittest.main()
