#!/usr/bin/env python3
"""Build MCPB manifests from a template and the CLI's live MCP tool list.

The checked-in manifest template describes the bundle. It does not list tools.
At build time this script starts the Schema Markup CLI for the machine running
the build (`schemamarkup mcp`) and copies `tools/list` into every manifest.
MCPB manifest tools only allow a name and an optional description, so protocol
fields such as inputSchema are dropped.
"""

import argparse
import json
import os
import platform
import select
import subprocess
import sys
import threading
import time

PROTOCOL_VERSION = "2025-06-18"
META_KEY = "app.schemamarkup"
PAGE_LIMIT = 50

# Archive member name for each CLI target published in metadata.json.
CLI_BINARIES = {
    "darwin-amd64": "schemamarkup",
    "darwin-arm64": "schemamarkup",
    "linux-amd64": "schemamarkup",
    "linux-arm64": "schemamarkup",
    "windows-amd64": "schemamarkup.exe",
}


class ManifestError(Exception):
    """The build cannot produce an honest manifest."""


class LineReader:
    """Read newline-delimited JSON from an unbuffered pipe."""

    def __init__(self, stream):
        self._fd = stream.fileno()
        self._buf = b""

    def readline(self, timeout):
        deadline = time.monotonic() + timeout
        while b"\n" not in self._buf:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ManifestError("timed out waiting for MCP response")
            readable, _, _ = select.select([self._fd], [], [], remaining)
            if not readable:
                raise ManifestError("timed out waiting for MCP response")
            chunk = os.read(self._fd, 65536)
            if not chunk:
                raise ManifestError("MCP server closed stdout")
            self._buf += chunk
        raw, self._buf = self._buf.split(b"\n", 1)
        raw = raw.rstrip(b"\r").strip()
        if not raw:
            return None
        try:
            message = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ManifestError(f"MCP server sent a non-JSON line: {exc}") from exc
        if not isinstance(message, dict):
            raise ManifestError("MCP server sent a non-object JSON line")
        return message


def host_target(system=None, machine=None):
    """Return the CLI target triple for the machine running the build."""
    system = system if system is not None else platform.system()
    machine = machine if machine is not None else platform.machine()
    os_name = {
        "darwin": "darwin",
        "linux": "linux",
    }.get(system.lower())
    arch = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
    }.get(machine.lower())
    if not os_name or not arch:
        raise ManifestError(
            "cannot query MCP tools on "
            f"{system}/{machine}; run the build on darwin or linux (amd64 or arm64)"
        )
    target = f"{os_name}-{arch}"
    if target not in CLI_BINARIES:
        raise ManifestError(f"no CLI binary mapping for {target}")
    return target


def manifest_tools(raw_tools):
    """Project MCP tool definitions onto the MCPB manifest tool schema."""
    if not isinstance(raw_tools, list) or not raw_tools:
        raise ManifestError("CLI MCP server returned no tools")
    seen = set()
    tools = []
    for tool in raw_tools:
        if not isinstance(tool, dict):
            raise ManifestError("MCP tool entry is not an object")
        name = tool.get("name")
        if (
            not isinstance(name, str)
            or not name
            or name != name.strip()
            or any(ord(char) < 32 for char in name)
        ):
            raise ManifestError(f"MCP tool has an invalid name: {name!r}")
        if name in seen:
            raise ManifestError(f"duplicate MCP tool name: {name}")
        seen.add(name)
        entry = {"name": name}
        if "description" in tool and tool["description"] is not None:
            description = tool["description"]
            if not isinstance(description, str):
                raise ManifestError(f"MCP tool {name} description is not a string")
            if description:
                entry["description"] = description
        tools.append(entry)
    return tools


def _send(proc, message):
    try:
        proc.stdin.write((json.dumps(message, separators=(",", ":")) + "\n").encode())
        proc.stdin.flush()
    except BrokenPipeError as exc:
        raise ManifestError("MCP server closed stdin") from exc


def _expect(reader, expect_id, timeout):
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ManifestError("timed out waiting for MCP response")
        message = reader.readline(remaining)
        if message is None or "id" not in message:
            continue
        if message["id"] != expect_id:
            raise ManifestError(f"unexpected MCP response id: {message['id']!r}")
        return message


def _rpc_failure(message, action):
    error = message.get("error")
    if isinstance(error, dict) and error.get("message"):
        detail = error["message"]
    else:
        detail = json.dumps(message, ensure_ascii=False)
    raise ManifestError(f"MCP {action} failed: {detail}")


def list_mcp_tools(binary, timeout=15):
    """Run `binary mcp` and return the manifest tool list from tools/list."""
    proc = subprocess.Popen(
        [binary, "mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    stderr_chunks = []

    def drain():
        try:
            stderr_chunks.append(proc.stderr.read())
        except OSError as exc:
            stderr_chunks.append(str(exc).encode())

    thread = threading.Thread(target=drain, daemon=True)
    thread.start()
    reader = LineReader(proc.stdout)
    try:
        try:
            return _collect_tools(proc, reader, timeout)
        except ManifestError as exc:
            detail = _stderr_text(proc, thread, stderr_chunks)
            if detail and detail not in str(exc):
                raise ManifestError(f"{exc}\n{detail}") from exc
            raise
    finally:
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        thread.join(timeout=1)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()


def _stderr_text(proc, thread, chunks):
    if proc.poll() is None:
        proc.kill()
    thread.join(timeout=1)
    text = b"".join(chunks).decode("utf-8", errors="replace").strip()
    return text


def _collect_tools(proc, reader, timeout):
    _send(proc, {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "schemamarkup-mcpb", "version": "0.0.0"},
        },
    })
    initialized = _expect(reader, 1, timeout)
    if "error" in initialized:
        _rpc_failure(initialized, "initialize")
    _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

    raw = []
    cursor = None
    for page in range(PAGE_LIMIT):
        params = {}
        if cursor:
            params["cursor"] = cursor
        request_id = page + 2
        _send(proc, {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/list",
            "params": params,
        })
        response = _expect(reader, request_id, timeout)
        if "error" in response:
            _rpc_failure(response, "tools/list")
        result = response.get("result")
        if not isinstance(result, dict):
            raise ManifestError("tools/list result is missing")
        batch = result.get("tools", [])
        if not isinstance(batch, list):
            raise ManifestError("tools/list tools is not an array")
        raw.extend(batch)
        cursor = result.get("nextCursor") or None
        if not cursor:
            return manifest_tools(raw)
    raise ManifestError(f"tools/list did not finish within {PAGE_LIMIT} pages")


def load_tools(path):
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, list):
        raise ManifestError(f"{path} is not a JSON array")
    for tool in data:
        if not isinstance(tool, dict):
            raise ManifestError(f"{path} has a tool entry that is not an object")
        extra = set(tool) - {"name", "description"}
        if extra:
            fields = ", ".join(sorted(extra))
            raise ManifestError(
                f"{path} has tool fields the manifest cannot carry: {fields}"
            )
    try:
        return manifest_tools(data)
    except ManifestError as exc:
        raise ManifestError(f"{path}: {exc}") from exc


def place_tools(manifest, tools):
    """Insert tools immediately before user_config, replacing any template copy."""
    placed = {}
    inserted = False
    for key, value in manifest.items():
        if key == "tools":
            continue
        if key == "user_config" and not inserted:
            placed["tools"] = tools
            inserted = True
        placed[key] = value
    if not inserted:
        placed["tools"] = tools
    return placed


def long_description(tools, launcher=False):
    lines = ["The Schema Markup MCP server provides these tools:", ""]
    for tool in tools:
        description = tool.get("description")
        lines.append(f"- **{tool['name']}**" + (f" — {description}" if description else ""))
    lines.extend(["", "Once enabled, configure a Developer API Access Token if you will be using any optional, paid features."])
    if launcher:
        lines.extend([
            "",
            "On first launch this bundle downloads the Schema Markup CLI for the current platform and caches it for later runs.",
        ])
    return "\n".join(lines)


def _require_text(value, label):
    if not isinstance(value, str) or not value or value != value.strip():
        raise ManifestError(f"{label} must be a non-empty string")
    return value


def render_platform(template_path, version, binary, tools):
    version = _require_text(version, "version")
    binary = _require_text(binary, "binary")
    if any(char in binary for char in "/\\") or binary in (".", ".."):
        raise ManifestError(f"invalid binary name: {binary}")
    manifest = _load_json(template_path)
    server = manifest.get("server")
    config = server.get("mcp_config") if isinstance(server, dict) else None
    if not isinstance(config, dict):
        raise ManifestError("manifest template is missing server.mcp_config")
    manifest["version"] = version
    manifest["long_description"] = long_description(tools)
    server["entry_point"] = binary
    config["command"] = "${__dirname}/" + binary
    config["args"] = ["mcp"]
    return place_tools(manifest, tools)


def artifacts_from_metadata(meta):
    if not isinstance(meta, dict) or not isinstance(meta.get("files"), list):
        raise ManifestError("metadata.json is missing a files array")
    by_target = {}
    for entry in meta["files"]:
        if not isinstance(entry, dict):
            raise ManifestError("metadata.json files entry is not an object")
        target = entry.get("target") or ""
        if target not in CLI_BINARIES:
            continue
        if target in by_target:
            raise ManifestError(f"duplicate CLI artifact for {target}")
        by_target[target] = entry

    artifacts = {}
    for target, binary in CLI_BINARIES.items():
        entry = by_target.get(target)
        if entry is None:
            raise ManifestError(f"metadata.json has no CLI artifact for {target}")
        name = entry.get("file")
        if not isinstance(name, str) or not name:
            raise ManifestError(f"metadata.json entry for {target} is missing file")
        if name.endswith(".tar.gz"):
            base = name[: -len(".tar.gz")]
        elif name.endswith(".zip"):
            base = name[: -len(".zip")]
        else:
            raise ManifestError(f"unsupported archive type: {name}")
        sha = str(entry.get("sha256", "")).strip().lower()
        if len(sha) != 64 or any(char not in "0123456789abcdef" for char in sha):
            raise ManifestError(f"invalid sha256 for {name}")
        url = entry.get("url")
        if (
            not isinstance(url, str)
            or not url.startswith("https://")
            or not url.endswith("/" + name)
        ):
            raise ManifestError(f"unexpected artifact URL for {name}: {url}")
        artifacts[target] = {
            "url": url,
            "sha256": sha,
            "path": f"{base}/{binary}",
        }
    return artifacts


def render_agnostic(template_path, version, cli_version, metadata, tools):
    version = _require_text(version, "version")
    cli_version = _require_text(cli_version, "cli version")
    manifest = _load_json(template_path)
    server = manifest.get("server")
    config = server.get("mcp_config") if isinstance(server, dict) else None
    if not isinstance(config, dict):
        raise ManifestError("manifest template is missing server.mcp_config")
    manifest["version"] = version
    manifest["long_description"] = long_description(tools, launcher=True)
    manifest["compatibility"]["runtimes"] = {"node": ">=18"}
    server["type"] = "node"
    server["entry_point"] = "index.js"
    config["command"] = "node"
    config["args"] = ["${__dirname}/index.js"]
    manifest["user_config"]["api_token"]["title"] = "API Token"
    manifest.setdefault("_meta", {})[META_KEY] = {
        "cliVersion": cli_version,
        "artifacts": artifacts_from_metadata(metadata),
    }
    return place_tools(manifest, tools)


def render_package(template_path, version):
    version = _require_text(version, "version")
    package = _load_json(template_path)
    package["version"] = version
    if package.get("dependencies"):
        raise ManifestError("agnostic package.json must have no dependencies")
    return package


def write_json(path, data):
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def _load_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _cmd_tools(args):
    tools = list_mcp_tools(args.binary)
    write_json(args.out, tools)
    names = ", ".join(tool["name"] for tool in tools)
    print(f"[build-mcpb] mcp tools: {names}", file=sys.stderr)


def _cmd_host_target(_args):
    print(host_target())


def _cmd_platform(args):
    tools = load_tools(args.tools)
    manifest = render_platform(args.template, args.version, args.binary, tools)
    write_json(args.out, manifest)


def _cmd_agnostic(args):
    tools = load_tools(args.tools)
    metadata = _load_json(args.metadata)
    manifest = render_agnostic(
        args.template, args.version, args.cli_version, metadata, tools,
    )
    write_json(os.path.join(args.staging, "manifest.json"), manifest)
    package = render_package(args.package_template, args.version)
    write_json(os.path.join(args.staging, "package.json"), package)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    host = sub.add_parser("host-target", help="print the CLI target for this machine")
    host.set_defaults(func=_cmd_host_target)

    tools = sub.add_parser("tools", help="write the CLI MCP tool list as JSON")
    tools.add_argument("--binary", required=True, help="path to the schemamarkup binary")
    tools.add_argument("--out", required=True, help="destination JSON path")
    tools.set_defaults(func=_cmd_tools)

    platform = sub.add_parser("platform", help="write a platform bundle manifest")
    platform.add_argument("--template", required=True)
    platform.add_argument("--out", required=True)
    platform.add_argument("--version", required=True)
    platform.add_argument("--binary", required=True)
    platform.add_argument("--tools", required=True, help="JSON file from the tools command")
    platform.set_defaults(func=_cmd_platform)

    agnostic = sub.add_parser("agnostic", help="write the platform-agnostic bundle metadata")
    agnostic.add_argument("--template", required=True)
    agnostic.add_argument("--package-template", required=True)
    agnostic.add_argument("--staging", required=True)
    agnostic.add_argument("--version", required=True)
    agnostic.add_argument("--cli-version", required=True)
    agnostic.add_argument("--metadata", required=True)
    agnostic.add_argument("--tools", required=True)
    agnostic.set_defaults(func=_cmd_agnostic)

    args = parser.parse_args(argv)
    try:
        args.func(args)
    except ManifestError as exc:
        print(f"[build-mcpb] {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"[build-mcpb] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
