"""Hermetic unit tests for the Windows embedded runtime builder and SVG icon."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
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


if __name__ == "__main__":
    unittest.main()
