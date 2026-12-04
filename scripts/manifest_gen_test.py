#!/usr/bin/env python3
"""Tests for manifest generation from a live MCP tool list."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import manifest_gen

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SHA = "ab" * 32


def write_executable(path, source):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(source)
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)


class FakeMcp:
    """A stand-in for `schemamarkup mcp` that speaks newline-delimited JSON-RPC."""

    def __init__(self, directory, source):
        self.path = os.path.join(directory, "schemamarkup")
        write_executable(self.path, "#!/usr/bin/env python3\n" + textwrap.dedent(source))


class HostTargetTest(unittest.TestCase):
    def test_known_machines(self):
        self.assertEqual(manifest_gen.host_target("Linux", "x86_64"), "linux-amd64")
        self.assertEqual(manifest_gen.host_target("Linux", "aarch64"), "linux-arm64")
        self.assertEqual(manifest_gen.host_target("Darwin", "arm64"), "darwin-arm64")
        self.assertEqual(manifest_gen.host_target("Darwin", "x86_64"), "darwin-amd64")

    def test_unsupported_machine(self):
        with self.assertRaises(manifest_gen.ManifestError):
            manifest_gen.host_target("Linux", "i686")
        with self.assertRaises(manifest_gen.ManifestError):
            manifest_gen.host_target("Windows", "AMD64")


class ListToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_projects_tools_list_and_keeps_cli_order(self):
        fake = FakeMcp(self.tmp.name, """
            import json, sys
            assert sys.argv[1:] == ["mcp"]
            pages = {
                None: {
                    "tools": [{
                        "name": "convert_structured_data",
                        "description": "Convert document into an alternate RDF format.",
                        "inputSchema": {"type": "object"},
                        "annotations": {"readOnlyHint": False},
                    }],
                    "nextCursor": "page-2",
                },
                "page-2": {
                    "tools": [{
                        "name": "validate_structured_data",
                        "description": "Validate document and SEO compatibility.",
                    }],
                },
            }
            for line in sys.stdin:
                msg = json.loads(line)
                method = msg.get("method")
                if method == "initialize":
                    out = {"jsonrpc": "2.0", "id": msg["id"], "result": {
                        "protocolVersion": msg["params"]["protocolVersion"],
                        "capabilities": {"tools": {}},
                    }}
                elif method == "notifications/initialized":
                    continue
                elif method == "tools/list":
                    cursor = (msg.get("params") or {}).get("cursor")
                    out = {"jsonrpc": "2.0", "id": msg["id"], "result": pages[cursor]}
                else:
                    out = {"jsonrpc": "2.0", "id": msg.get("id"), "error": {
                        "code": -32601, "message": "unknown",
                    }}
                sys.stdout.write(json.dumps(out) + "\\n")
                sys.stdout.flush()
        """)
        tools = manifest_gen.list_mcp_tools(fake.path, timeout=5)
        self.assertEqual(tools, [
            {
                "name": "convert_structured_data",
                "description": "Convert document into an alternate RDF format.",
            },
            {
                "name": "validate_structured_data",
                "description": "Validate document and SEO compatibility.",
            },
        ])

    def test_skips_notifications_and_omits_empty_description(self):
        fake = FakeMcp(self.tmp.name, """
            import json, sys
            for line in sys.stdin:
                msg = json.loads(line)
                if msg.get("method") != "initialize":
                    continue
                sys.stdout.write(json.dumps({
                    "jsonrpc": "2.0", "method": "notifications/message", "params": {},
                }) + "\\n")
                sys.stdout.write("\\n")
                sys.stdout.write(json.dumps({
                    "jsonrpc": "2.0", "id": msg["id"], "result": {},
                }) + "\\n")
                sys.stdout.flush()
                break
            for line in sys.stdin:
                msg = json.loads(line)
                if msg.get("method") != "tools/list":
                    continue
                sys.stdout.write(json.dumps({
                    "jsonrpc": "2.0", "id": msg["id"],
                    "result": {"tools": [{"name": "only_name", "description": ""}]},
                }) + "\\n")
                sys.stdout.flush()
                break
        """)
        self.assertEqual(
            manifest_gen.list_mcp_tools(fake.path, timeout=5),
            [{"name": "only_name"}],
        )

    def test_reports_server_errors_and_stderr(self):
        fake = FakeMcp(self.tmp.name, """
            import json, sys
            sys.stderr.write("mcp failed to bind\\n")
            sys.stderr.flush()
            line = sys.stdin.readline()
            msg = json.loads(line)
            sys.stdout.write(json.dumps({
                "jsonrpc": "2.0", "id": msg.get("id"),
                "error": {"code": -32000, "message": "not ready"},
            }) + "\\n")
            sys.stdout.flush()
        """)
        with self.assertRaises(manifest_gen.ManifestError) as caught:
            manifest_gen.list_mcp_tools(fake.path, timeout=5)
        self.assertIn("not ready", str(caught.exception))
        self.assertIn("mcp failed to bind", str(caught.exception))

    def test_times_out_when_the_server_never_answers(self):
        fake = FakeMcp(self.tmp.name, """
            import time
            time.sleep(30)
        """)
        with self.assertRaises(manifest_gen.ManifestError) as caught:
            manifest_gen.list_mcp_tools(fake.path, timeout=0.3)
        self.assertIn("timed out", str(caught.exception))

    def test_rejects_duplicate_and_nameless_tools(self):
        with self.assertRaises(manifest_gen.ManifestError):
            manifest_gen.manifest_tools([
                {"name": "same", "description": "one"},
                {"name": "same", "description": "two"},
            ])
        with self.assertRaises(manifest_gen.ManifestError):
            manifest_gen.manifest_tools([{"description": "missing"}])
        with self.assertRaises(manifest_gen.ManifestError):
            manifest_gen.manifest_tools([])
        with self.assertRaises(manifest_gen.ManifestError):
            manifest_gen.manifest_tools([{"name": "bad", "description": 3}])


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tools = [
            {"name": "fetch", "description": "Fetch a URL."},
            {"name": "convert_structured_data", "description": "Convert."},
            {"name": "validate_structured_data", "description": "Validate."},
            {"name": "future_tool"},
        ]
        self.tools_path = os.path.join(self.tmp.name, "tools.json")
        manifest_gen.write_json(self.tools_path, self.tools)

    def test_template_does_not_hard_code_tools(self):
        path = os.path.join(SCRIPT_DIR, "manifest.json.tpl")
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        parsed = json.loads(text)
        self.assertNotIn("{{", text)
        self.assertNotIn("tools", parsed)
        self.assertNotIn("long_description", parsed)

    def assert_tool_descriptions(self, manifest):
        description = manifest["long_description"]
        for tool in self.tools:
            line = f"- **{tool['name']}**"
            if tool.get("description"):
                line += f" — {tool['description']}"
            self.assertIn(line, description.splitlines())
        self.assertEqual(description.count("\n- **"), len(self.tools))
        self.assertEqual(manifest["icon"], "favicon.png")

    def test_platform_manifest_uses_the_tool_list_and_binary(self):
        out = os.path.join(self.tmp.name, "manifest.json")
        code = manifest_gen.main([
            "platform",
            "--template", os.path.join(SCRIPT_DIR, "manifest.json.tpl"),
            "--out", out,
            "--version", "1.2.3",
            "--binary", "schemamarkup.exe",
            "--tools", self.tools_path,
        ])
        self.assertEqual(code, 0)
        with open(out, encoding="utf-8") as handle:
            text = handle.read()
        manifest = json.loads(text)
        self.assertEqual(manifest["version"], "1.2.3")
        self.assertEqual(manifest["server"]["entry_point"], "schemamarkup.exe")
        self.assertEqual(
            manifest["server"]["mcp_config"]["command"],
            "${__dirname}/schemamarkup.exe",
        )
        self.assertEqual(manifest["server"]["mcp_config"]["args"], ["mcp"])
        self.assertEqual(manifest["tools"], self.tools)
        self.assert_tool_descriptions(manifest)
        self.assertNotIn("On first launch", manifest["long_description"])
        self.assertEqual(manifest["server"]["type"], "binary")
        self.assertNotIn("runtimes", manifest["compatibility"])
        keys = list(manifest)
        self.assertLess(keys.index("server"), keys.index("tools"))
        self.assertLess(keys.index("tools"), keys.index("user_config"))
        self.assertEqual(manifest["user_config"]["api_token"]["sensitive"], True)
        self.assertTrue(text.endswith("\n"))

    def test_platform_render_rejects_manifest_only_fields_in_the_tool_file(self):
        dirty = os.path.join(self.tmp.name, "dirty.json")
        manifest_gen.write_json(dirty, [{
            "name": "convert_structured_data",
            "description": "Convert.",
            "inputSchema": {"type": "object"},
        }])
        code = manifest_gen.main([
            "platform",
            "--template", os.path.join(SCRIPT_DIR, "manifest.json.tpl"),
            "--out", os.path.join(self.tmp.name, "out.json"),
            "--version", "1.2.3",
            "--binary", "schemamarkup",
            "--tools", dirty,
        ])
        self.assertEqual(code, 1)

    def test_agnostic_manifest_embeds_artifacts_and_the_same_tools(self):
        metadata = {"files": []}
        for target, suffix in (
            ("darwin-amd64", "zip"),
            ("darwin-arm64", "zip"),
            ("linux-amd64", "tar.gz"),
            ("linux-arm64", "tar.gz"),
            ("windows-amd64", "zip"),
        ):
            name = f"schemamarkup-cli-9.9.9-{target}.{suffix}"
            metadata["files"].append({
                "file": name,
                "target": target,
                "sha256": SHA.upper(),
                "url": f"https://releases.example/v9.9.9/{name}",
            })
        metadata["files"].append({
            "file": "SHA256SUMS.txt",
            "target": "",
            "sha256": SHA,
            "url": "https://releases.example/SHA256SUMS.txt",
        })
        meta_path = os.path.join(self.tmp.name, "metadata.json")
        manifest_gen.write_json(meta_path, metadata)
        staging = os.path.join(self.tmp.name, "staging")
        os.mkdir(staging)
        code = manifest_gen.main([
            "agnostic",
            "--template", os.path.join(SCRIPT_DIR, "manifest.json.tpl"),
            "--package-template", os.path.join(SCRIPT_DIR, "launcher", "package.json.tpl"),
            "--staging", staging,
            "--version", "1.2.3",
            "--cli-version", "9.9.9",
            "--metadata", meta_path,
            "--tools", self.tools_path,
        ])
        self.assertEqual(code, 0)
        with open(os.path.join(staging, "manifest.json"), encoding="utf-8") as handle:
            manifest = json.load(handle)
        with open(os.path.join(staging, "package.json"), encoding="utf-8") as handle:
            package = json.load(handle)
        self.assertEqual(manifest["version"], "1.2.3")
        self.assertEqual(manifest["tools"], self.tools)
        self.assert_tool_descriptions(manifest)
        self.assertIn("On first launch", manifest["long_description"])
        self.assertEqual(manifest["compatibility"]["runtimes"], {"node": ">=18"})
        self.assertEqual(manifest["server"]["type"], "node")
        self.assertEqual(manifest["server"]["entry_point"], "index.js")
        self.assertEqual(manifest["server"]["mcp_config"]["command"], "node")
        self.assertEqual(manifest["server"]["mcp_config"]["args"], ["${__dirname}/index.js"])
        self.assertEqual(manifest["user_config"]["api_token"]["title"], "API Token")
        block = manifest["_meta"]["app.schemamarkup"]
        self.assertEqual(block["cliVersion"], "9.9.9")
        linux = block["artifacts"]["linux-amd64"]
        self.assertEqual(linux["sha256"], SHA)
        self.assertEqual(
            linux["path"],
            "schemamarkup-cli-9.9.9-linux-amd64/schemamarkup",
        )
        self.assertEqual(
            block["artifacts"]["windows-amd64"]["path"],
            "schemamarkup-cli-9.9.9-windows-amd64/schemamarkup.exe",
        )
        self.assertEqual(package["version"], "1.2.3")
        self.assertEqual(package["dependencies"], {})

        package_path = os.path.join(self.tmp.name, "package.json.tpl")
        manifest_gen.write_json(package_path, {"name": "x", "version": "0.0.0", "dependencies": {"leftpad": "1.0.0"}})
        with self.assertRaises(manifest_gen.ManifestError):
            manifest_gen.render_package(package_path, "1.2.3")

    def test_metadata_errors(self):
        def files_for(mutate=None):
            files = []
            for target in manifest_gen.CLI_BINARIES:
                name = f"cli-{target}.tar.gz"
                entry = {
                    "file": name,
                    "target": target,
                    "sha256": SHA,
                    "url": f"https://releases.example/{name}",
                }
                if mutate is not None and target == "linux-amd64":
                    entry = mutate(entry)
                files.append(entry)
            return files

        def artifacts(files):
            return manifest_gen.artifacts_from_metadata({"files": files})

        with self.assertRaises(manifest_gen.ManifestError) as caught:
            artifacts(files_for() + [files_for()[0]])
        self.assertIn("duplicate", str(caught.exception))
        with self.assertRaises(manifest_gen.ManifestError) as caught:
            artifacts([])
        self.assertIn("no CLI artifact", str(caught.exception))
        with self.assertRaises(manifest_gen.ManifestError) as caught:
            artifacts(files_for(lambda entry: dict(entry, sha256="abcd")))
        self.assertIn("invalid sha256", str(caught.exception))
        with self.assertRaises(manifest_gen.ManifestError) as caught:
            artifacts(files_for(lambda entry: dict(
                entry, url="http://releases.example/" + entry["file"],
            )))
        self.assertIn("unexpected artifact URL", str(caught.exception))
        with self.assertRaises(manifest_gen.ManifestError) as caught:
            artifacts(files_for(lambda entry: dict(
                entry,
                file="cli-linux-amd64.deb",
                url="https://releases.example/cli-linux-amd64.deb",
            )))
        self.assertIn("unsupported archive", str(caught.exception))


class CommandTest(unittest.TestCase):
    def test_host_target_prints_this_machine(self):
        proc = subprocess.run(
            [sys.executable, os.path.join(SCRIPT_DIR, "manifest_gen.py"), "host-target"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.stdout.strip(), manifest_gen.host_target())


if __name__ == "__main__":
    unittest.main()
