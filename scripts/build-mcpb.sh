#!/bin/bash
# build-mcpb.sh — download CLI release artifacts from the canonical CDN and
# package each platform binary as an MCPB bundle. Also builds one
# platform-agnostic MCPB that downloads the matching CLI at runtime.
#
# Usage (local):
#   MCPB_VERSION=1.0.0 bash scripts/build-mcpb.sh
#
# Usage (CI — version is derived from the git tag):
#   MCPB_VERSION=1.0.0 bash scripts/build-mcpb.sh
#
# The CLI version is always read from the VERSION file at the repo root.
# MCPB_VERSION must be supplied; it is the version of this repository's
# release and is independent of the CLI version.
#
# The manifest template does not list tools. Once the CLI binary for this machine
# is extracted, the build speaks MCP to it and uses tools/list for the tools
# and long description in every bundle manifest.
#
# Output is written to dist/ (gitignored).

set -euo pipefail

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
REPO_DIR="$( cd "${SCRIPT_DIR}/.." && pwd )"

# ── Resolve versions ──────────────────────────────────────────────────────────

VERSION_LINE="$( head -1 "${REPO_DIR}/VERSION" )"
# "schemamarkup/1.202606.4" → "1.202606.4"
CLI_VERSION="${VERSION_LINE#schemamarkup/}"

MCPB_VERSION="${MCPB_VERSION:?MCPB_VERSION must be set (e.g. MCPB_VERSION=1.0.0)}"

echo "[build-mcpb] cli_version=${CLI_VERSION} mcpb_version=${MCPB_VERSION}"

# ── Setup output directory ────────────────────────────────────────────────────

DIST_DIR="${REPO_DIR}/dist"
rm -fr "${DIST_DIR}"
mkdir -p "${DIST_DIR}"

RELEASES_BASE="https://releases.curiolane.com/schemamarkup-cli/${CLI_VERSION}"

# ── Fetch and verify release metadata ────────────────────────────────────────
# metadata.json is published by the CLI release pipeline and contains SHA256
# checksums for every release artifact.

METADATA_URL="${RELEASES_BASE}/metadata.json"
METADATA_PATH="${DIST_DIR}/metadata.json"

echo "[build-mcpb] fetching ${METADATA_URL}"
curl -fsSL -o "${METADATA_PATH}" "${METADATA_URL}"

# Helper: extract the sha256 for a named file from metadata.json.
sha256_for_file () {
  python3 -c "
import json, sys
meta = json.load(open('${METADATA_PATH}'))
name = sys.argv[1]
for f in meta['files']:
    if f['file'] == name:
        print(f['sha256'])
        sys.exit(0)
sys.exit(1)
" "$1"
}

# ── Platform matrix ──────────────────────────────────────────────────────────

declare -A ARCHIVE_EXT=(
  [darwin-amd64]=zip
  [darwin-arm64]=zip
  [linux-amd64]=tar.gz
  [linux-arm64]=tar.gz
  [windows-amd64]=zip
)

declare -A BINARY_NAME=(
  [darwin-amd64]=schemamarkup
  [darwin-arm64]=schemamarkup
  [linux-amd64]=schemamarkup
  [linux-arm64]=schemamarkup
  [windows-amd64]=schemamarkup.exe
)

# Query tools from the CLI that can actually run here, then reuse that list
# for every bundle. The host platform is packaged first so the list exists
# before any manifest is written.
HOST_TARGET="$( python3 "${SCRIPT_DIR}/manifest_gen.py" host-target )" || exit 1
PLATFORMS=(darwin-amd64 darwin-arm64 linux-amd64 linux-arm64 windows-amd64)
HOST_IN_MATRIX=0
for OS_ARCH in "${PLATFORMS[@]}"; do
  if [ "${OS_ARCH}" = "${HOST_TARGET}" ]; then
    HOST_IN_MATRIX=1
  fi
done
if [ "${HOST_IN_MATRIX}" -ne 1 ]; then
  echo "[build-mcpb] host platform ${HOST_TARGET} is not in the release matrix" >&2
  exit 1
fi
ORDERED=("${HOST_TARGET}")
for OS_ARCH in "${PLATFORMS[@]}"; do
  if [ "${OS_ARCH}" != "${HOST_TARGET}" ]; then
    ORDERED+=("${OS_ARCH}")
  fi
done

TOOLS_PATH="${DIST_DIR}/mcp-tools.json"

for OS_ARCH in "${ORDERED[@]}"; do
  EXT="${ARCHIVE_EXT[${OS_ARCH}]}"
  BINARY="${BINARY_NAME[${OS_ARCH}]}"

  ARCHIVE_NAME="schemamarkup-cli-${CLI_VERSION}-${OS_ARCH}.${EXT}"
  ARCHIVE_URL="${RELEASES_BASE}/${ARCHIVE_NAME}"
  ARCHIVE_PATH="${DIST_DIR}/${ARCHIVE_NAME}"

  # ── Download ────────────────────────────────────────────────────────────────
  echo "[build-mcpb] downloading ${ARCHIVE_NAME}"
  curl -fsSL -o "${ARCHIVE_PATH}" "${ARCHIVE_URL}"

  # ── Verify SHA256 against metadata.json ────────────────────────────────────
  EXPECTED="$( sha256_for_file "${ARCHIVE_NAME}" )"
  ACTUAL="$( sha256sum "${ARCHIVE_PATH}" | awk '{print $1}' )"
  if [ "${EXPECTED}" != "${ACTUAL}" ]; then
    echo "[build-mcpb] SHA256 mismatch for ${ARCHIVE_NAME}" >&2
    echo "  expected: ${EXPECTED}" >&2
    echo "  actual:   ${ACTUAL}" >&2
    exit 1
  fi
  echo "[build-mcpb] verified ${ARCHIVE_NAME} (${ACTUAL})"

  # ── Extract binary from archive ─────────────────────────────────────────────
  ARCHIVE_BASE="schemamarkup-cli-${CLI_VERSION}-${OS_ARCH}"
  BINARY_TMP="${DIST_DIR}/${BINARY}.${OS_ARCH}"

  if [ "${EXT}" = "zip" ]; then
    unzip -p "${ARCHIVE_PATH}" "${ARCHIVE_BASE}/${BINARY}" > "${BINARY_TMP}"
  else
    tar -xzf "${ARCHIVE_PATH}" -O "${ARCHIVE_BASE}/${BINARY}" > "${BINARY_TMP}"
  fi
  chmod +x "${BINARY_TMP}"

  if [ "${OS_ARCH}" = "${HOST_TARGET}" ]; then
    python3 "${SCRIPT_DIR}/manifest_gen.py" tools \
      --binary "${BINARY_TMP}" \
      --out "${TOOLS_PATH}"
  fi
  if [ ! -s "${TOOLS_PATH}" ]; then
    echo "[build-mcpb] MCP tool list was not generated" >&2
    exit 1
  fi

  # ── Build MCPB bundle ───────────────────────────────────────────────────────
  MCPB_NAME="schemamarkup-mcpb-${MCPB_VERSION}-${OS_ARCH}"
  STAGING="${DIST_DIR}/${MCPB_NAME}"
  mkdir -p "${STAGING}"

  cp "${BINARY_TMP}" "${STAGING}/${BINARY}"
  cp "${REPO_DIR}/favicon.png" "${STAGING}/favicon.png"

  python3 "${SCRIPT_DIR}/manifest_gen.py" platform \
    --template "${SCRIPT_DIR}/manifest.json.tpl" \
    --out "${STAGING}/manifest.json" \
    --version "${MCPB_VERSION}" \
    --binary "${BINARY}" \
    --tools "${TOOLS_PATH}"

  pushd "${STAGING}" > /dev/null
  zip -9jr "${DIST_DIR}/${MCPB_NAME}.mcpb" .
  popd > /dev/null

  rm -fr "${STAGING}" "${BINARY_TMP}" "${ARCHIVE_PATH}"

  echo "[build-mcpb] built ${MCPB_NAME}.mcpb"
done

# ── Platform-agnostic MCPB ────────────────────────────────────────────────────
# A Node entry point with no npm dependencies. manifest.json carries the CLI
# artifact URLs and SHA256 checksums verified above, plus the same MCP tool
# list written into the platform bundles. At runtime the entry point picks
# the artifact for the current process and cache-downloads it.

AGNOSTIC_NAME="schemamarkup-mcpb-${MCPB_VERSION}"
AGNOSTIC_STAGING="${DIST_DIR}/${AGNOSTIC_NAME}"
mkdir -p "${AGNOSTIC_STAGING}"
cp "${SCRIPT_DIR}/launcher/index.js" "${AGNOSTIC_STAGING}/index.js"
cp "${REPO_DIR}/favicon.png" "${AGNOSTIC_STAGING}/favicon.png"

python3 "${SCRIPT_DIR}/manifest_gen.py" agnostic \
  --template "${SCRIPT_DIR}/manifest.json.tpl" \
  --package-template "${SCRIPT_DIR}/launcher/package.json.tpl" \
  --staging "${AGNOSTIC_STAGING}" \
  --version "${MCPB_VERSION}" \
  --cli-version "${CLI_VERSION}" \
  --metadata "${METADATA_PATH}" \
  --tools "${TOOLS_PATH}"

pushd "${AGNOSTIC_STAGING}" > /dev/null
zip -9r "${DIST_DIR}/${AGNOSTIC_NAME}.mcpb" .
popd > /dev/null
rm -fr "${AGNOSTIC_STAGING}"

AGNOSTIC_BYTES="$( wc -c < "${DIST_DIR}/${AGNOSTIC_NAME}.mcpb" | tr -d ' ' )"
if [ "${AGNOSTIC_BYTES}" -gt 200000 ]; then
  echo "[build-mcpb] ${AGNOSTIC_NAME}.mcpb is ${AGNOSTIC_BYTES} bytes; expected a small launcher" >&2
  exit 1
fi
echo "[build-mcpb] built ${AGNOSTIC_NAME}.mcpb (${AGNOSTIC_BYTES} bytes)"

rm -f "${TOOLS_PATH}"

# ── Checksums ─────────────────────────────────────────────────────────────────

pushd "${DIST_DIR}" > /dev/null
sha256sum *.mcpb > SHA256SUMS.txt
popd > /dev/null

echo "[build-mcpb] done: $( ls -1 "${DIST_DIR}"/*.mcpb | wc -l | tr -d ' ' ) bundles in dist/"
