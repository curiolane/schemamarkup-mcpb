#!/usr/bin/env python3
"""Generate server.json for the MCP Registry from built MCPB artifacts.

Usage:
  python3 scripts/gen-server-json.py --version 1.0.0
"""

import argparse
import hashlib
import json
import os
import sys

SCHEMA = "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
SERVER_NAME = "io.github.curiolane/schemamarkup-mcpb"
SERVER_TITLE = "Schema Markup"
# Must be <=100 characters:
SERVER_DESCRIPTION = "Validate and convert structured data (schema.org, JSON-LD, RDFa, Microdata)."

GITHUB_REPO = "curiolane/schemamarkup-mcpb"


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--version", required=True,
        help="MCPB release version without leading v, e.g. 1.0.0",
    )
    parser.add_argument(
        "--dist-dir", default="dist",
        help="Directory containing the built .mcpb files (default: dist/)",
    )
    parser.add_argument(
        "--out", default="server.json",
        help="Destination path for server.json (default: server.json)",
    )
    args = parser.parse_args()

    assert len(SERVER_DESCRIPTION) <= 100, (
        f"description is {len(SERVER_DESCRIPTION)} chars; limit is 100"
    )

    # Registry clients install one bundle. It selects and cache-downloads the
    # CLI for the machine it is running on. Platform-specific bundles are still
    # published as release assets, but they are not registry packages.
    bundle_name = f"schemamarkup-mcpb-{args.version}.mcpb"
    bundle_path = os.path.join(args.dist_dir, bundle_name)
    if not os.path.isfile(bundle_path):
        print(f"ERROR: expected bundle not found: {bundle_path}", file=sys.stderr)
        sys.exit(1)

    sha256 = sha256_file(bundle_path)
    identifier = (
        f"https://github.com/{GITHUB_REPO}"
        f"/releases/download/v{args.version}/{bundle_name}"
    )
    packages = [{
        "registryType": "mcpb",
        "identifier": identifier,
        "fileSha256": sha256,
        "transport": {"type": "stdio"},
    }]
    print(f"  {bundle_name}: {sha256}")

    server_json = {
        "$schema": SCHEMA,
        "name": SERVER_NAME,
        "title": SERVER_TITLE,
        "description": SERVER_DESCRIPTION,
        "repository": {
            "url": f"https://github.com/{GITHUB_REPO}",
            "source": "github",
        },
        "version": args.version,
        "packages": packages,
    }

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(server_json, f, indent=2, ensure_ascii=False)
        f.write("\n")

    size = os.path.getsize(args.out)
    assert size <= 128 * 1024, f"server.json is {size} bytes; 128 KiB limit"

    print(f"Generated {args.out} ({size} bytes, {len(packages)} packages)")


if __name__ == "__main__":
    main()
