#!/usr/bin/env python3
"""Validate built release artifacts without authenticating or publishing."""

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

from manifest_gen import CLI_BINARIES

REPOSITORY_URL = "https://github.com/curiolane/schemamarkup-mcpb"
SERVER_NAME = "io.github.curiolane/schemamarkup-mcpb"
SCHEMA_URL = "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"


def sha256_stream(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(65536), b""):
        digest.update(chunk)
    return digest.hexdigest()


def validate_release(dist, server_path):
    if server_path.stat().st_size > 128 * 1024:
        raise ValueError("server.json exceeds the registry's 128 KiB limit")
    server = json.loads(server_path.read_text(encoding="utf-8"))
    if not isinstance(server, dict):
        raise ValueError("server.json must be an object")
    if server.get("$schema") != SCHEMA_URL or server.get("name") != SERVER_NAME:
        raise ValueError("server.json has an unexpected schema or GitHub namespace")
    if server.get("repository") != {"url": REPOSITORY_URL, "source": "github"}:
        raise ValueError("server.json must identify the public GitHub repository")
    description = server.get("description")
    if not isinstance(description, str) or not 1 <= len(description) <= 100:
        raise ValueError("server.json description must be 1-100 characters")
    version = server.get("version")
    if not isinstance(version, str) or not re.fullmatch(
        r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
        r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?", version,
    ):
        raise ValueError("release version must be semantic versioning without a leading v")
    bundle_name = f"schemamarkup-mcpb-{version}.mcpb"
    expected_names = {bundle_name} | {
        f"schemamarkup-mcpb-{version}-{target}.mcpb" for target in CLI_BINARIES
    }
    bundles = sorted(dist.glob("*.mcpb"))
    if {bundle.name for bundle in bundles} != expected_names:
        raise ValueError("dist must contain exactly the six bundles for this version")
    checksums = {}
    for line in (dist / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (\S+)", line)
        if not match or match[2] in checksums:
            raise ValueError("SHA256SUMS.txt has an invalid or duplicate entry")
        checksums[match[2]] = match[1]
    if set(checksums) != expected_names:
        raise ValueError("SHA256SUMS.txt must list every release bundle exactly once")
    for bundle in bundles:
        with bundle.open("rb") as stream:
            if sha256_stream(stream) != checksums[bundle.name]:
                raise ValueError(f"{bundle.name}: SHA-256 does not match SHA256SUMS.txt")
    identifier = f"{REPOSITORY_URL}/releases/download/v{version}/{bundle_name}"
    if server.get("packages") != [{
        "registryType": "mcpb",
        "identifier": identifier,
        "fileSha256": checksums[bundle_name],
        "transport": {"type": "stdio"},
    }]:
        raise ValueError("registry package must reference the launcher URL and actual SHA-256")
    return server, bundles


def validate_bundle(bundle, version):
    # The official CLI validates a manifest and its adjacent files, not a ZIP.
    with tempfile.TemporaryDirectory(prefix="mcpb-validate-") as temporary:
        root = Path(temporary)
        with zipfile.ZipFile(bundle) as archive:
            seen = set()
            for member in archive.infolist():
                path = PurePosixPath(member.filename)
                mode = member.external_attr >> 16
                if (
                    path.is_absolute() or ".." in path.parts
                    or "\\" in member.filename or stat.S_ISLNK(mode)
                    or member.filename in seen
                ):
                    raise ValueError(f"{bundle.name}: unsafe or duplicate ZIP member")
                seen.add(member.filename)
                extracted = Path(archive.extract(member, root))
                if mode & 0o777:
                    extracted.chmod(mode & 0o777)
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("version") != version:
            raise ValueError(f"{bundle.name}: manifest version does not match server.json")
        print(f"[validate] {bundle.name}", flush=True)
        subprocess.run(["mcpb", "validate", str(root / "manifest.json")],
                       check=True, timeout=120)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist-dir", type=Path, default=Path("dist"))
    parser.add_argument("--published", action="store_true",
                        help="also download the public registry bundle and verify its SHA-256")
    args = parser.parse_args(argv)
    try:
        for tool in ("mcpb", "mcp-publisher"):
            if shutil.which(tool) is None:
                raise ValueError(f"{tool} is required; see README.md validation prerequisites")
        server_path = args.dist_dir / "server.json"
        server, bundles = validate_release(args.dist_dir, server_path)
        for bundle in bundles:
            validate_bundle(bundle, server["version"])
        if args.published:
            package = server["packages"][0]
            print(f"[validate] downloading {package['identifier']}", flush=True)
            with urllib.request.urlopen(package["identifier"], timeout=60) as response:
                if sha256_stream(response) != package["fileSha256"]:
                    raise ValueError("published bundle SHA-256 does not match server.json")
        subprocess.run(["mcp-publisher", "validate", str(server_path)],
                       check=True, timeout=120)
    except (ValueError, OSError, zipfile.BadZipFile,
            subprocess.SubprocessError) as exc:
        print(f"[validate] ERROR: {exc}", file=sys.stderr)
        return 1
    print("[validate] release artifacts and registry metadata passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
