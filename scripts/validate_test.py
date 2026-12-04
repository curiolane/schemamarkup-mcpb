#!/usr/bin/env python3
"""Tests for release consistency checks and validator orchestration."""

import io
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

import validate

SCRIPT_DIR = Path(__file__).resolve().parent


class ValidationTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.dist = Path(self.temporary.name)
        self.version = "1.2.3"
        for target, binary in {**validate.CLI_BINARIES, "": "index.js"}.items():
            suffix = f"-{target}" if target else ""
            bundle = self.dist / f"schemamarkup-mcpb-{self.version}{suffix}.mcpb"
            with zipfile.ZipFile(bundle, "w") as archive:
                member = zipfile.ZipInfo(binary)
                member.external_attr = (stat.S_IFREG | 0o755) << 16
                archive.writestr(member, b"test entry point")
                archive.writestr("manifest.json", json.dumps({"version": self.version}))
        self.write_checksums()
        self.server_path = self.dist / "server.json"
        subprocess.run([
            sys.executable, str(SCRIPT_DIR / "gen-server-json.py"),
            "--version", self.version, "--dist-dir", str(self.dist),
            "--out", str(self.server_path),
        ], check=True, capture_output=True)
        self.server = json.loads(self.server_path.read_text())

    def write_checksums(self):
        lines = []
        for bundle in sorted(self.dist.glob("*.mcpb")):
            with bundle.open("rb") as stream:
                lines.append(f"{validate.sha256_stream(stream)}  {bundle.name}\n")
        (self.dist / "SHA256SUMS.txt").write_text("".join(lines))

    def save_server(self):
        self.server_path.write_text(json.dumps(self.server))

    def test_generated_metadata_matches_artifacts(self):
        server, bundles = validate.validate_release(self.dist, self.server_path)
        self.assertEqual(server, self.server)
        self.assertEqual(len(bundles), 6)

    def test_detects_tampering_even_if_checksum_file_is_updated(self):
        bundle = next(self.dist.glob("*-linux-arm64.mcpb"))
        with bundle.open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            validate.validate_release(self.dist, self.server_path)
        launcher = self.dist / f"schemamarkup-mcpb-{self.version}.mcpb"
        with launcher.open("ab") as stream:
            stream.write(b"changed")
        self.write_checksums()
        with self.assertRaisesRegex(ValueError, "actual SHA-256"):
            validate.validate_release(self.dist, self.server_path)

    def test_rejects_wrong_namespace_url_and_oversized_description(self):
        original = json.dumps(self.server)
        for mutate in (
            lambda server: server.update(name="io.github.other/schemamarkup-mcpb"),
            lambda server: server.update(description="a" * 101),
            lambda server: server["packages"][0].update(
                identifier="https://example.com/launcher.mcpb"),
        ):
            with self.subTest(mutate=mutate):
                self.server = json.loads(original)
                mutate(self.server)
                self.save_server()
                with self.assertRaises(ValueError):
                    validate.validate_release(self.dist, self.server_path)
        self.server = json.loads(original)
        self.server["description"] = "a" * 100
        self.save_server()
        validate.validate_release(self.dist, self.server_path)
        self.server_path.write_text(" " * (128 * 1024 + 1))
        with self.assertRaisesRegex(ValueError, "128 KiB"):
            validate.validate_release(self.dist, self.server_path)

    def test_rejects_missing_bundle_and_incomplete_checksums(self):
        checksums = self.dist / "SHA256SUMS.txt"
        original = checksums.read_text()
        checksums.write_text("\n".join(original.splitlines()[1:]) + "\n")
        with self.assertRaisesRegex(ValueError, "every release bundle"):
            validate.validate_release(self.dist, self.server_path)
        checksums.write_text(original)
        next(self.dist.glob("*-linux-arm64.mcpb")).unlink()
        with self.assertRaisesRegex(ValueError, "six bundles"):
            validate.validate_release(self.dist, self.server_path)

    def test_manifest_validation_preserves_entry_point_permissions_and_cleans_up(self):
        bundle = next(self.dist.glob("*-linux-arm64.mcpb"))
        manifests = []

        def check_files(command, **kwargs):
            self.assertEqual(command[:2], ["mcpb", "validate"])
            manifest = Path(command[2])
            manifests.append(manifest)
            self.assertTrue(manifest.is_file())
            self.assertTrue((manifest.parent / "schemamarkup").stat().st_mode & 0o111)

        with mock.patch.object(validate.subprocess, "run", side_effect=check_files):
            validate.validate_bundle(bundle, self.version)
        self.assertFalse(manifests[0].parent.exists())
        with self.assertRaisesRegex(ValueError, "manifest version"):
            validate.validate_bundle(bundle, "9.9.9")

    def test_rejects_unsafe_zip_members(self):
        bundle = next(self.dist.glob("*-linux-arm64.mcpb"))
        with zipfile.ZipFile(bundle, "a") as archive:
            archive.writestr("../escaped", "unsafe")
        with self.assertRaisesRegex(ValueError, "unsafe"):
            validate.validate_bundle(bundle, self.version)
        self.assertFalse((self.dist.parent / "escaped").exists())

    def test_publisher_failure_and_published_checksum_failure_are_errors(self):
        arguments = ["--dist-dir", str(self.dist)]
        with (
            mock.patch.object(validate.shutil, "which", return_value="/test/tool"),
            mock.patch.object(validate, "validate_bundle"),
            mock.patch.object(validate.subprocess, "run") as runner,
        ):
            runner.side_effect = subprocess.CalledProcessError(1, "mcp-publisher")
            self.assertEqual(validate.main(arguments), 1)
            runner.assert_called_once_with(
                ["mcp-publisher", "validate", str(self.server_path)],
                check=True, timeout=120,
            )
            runner.reset_mock(side_effect=True)
            with mock.patch.object(validate.urllib.request, "urlopen",
                                   return_value=io.BytesIO(b"wrong published bundle")):
                self.assertEqual(validate.main(arguments + ["--published"]), 1)
                runner.assert_not_called()
            launcher = self.dist / f"schemamarkup-mcpb-{self.version}.mcpb"
            with mock.patch.object(validate.urllib.request, "urlopen",
                                   return_value=io.BytesIO(launcher.read_bytes())):
                self.assertEqual(validate.main(arguments + ["--published"]), 0)


if __name__ == "__main__":
    unittest.main()
