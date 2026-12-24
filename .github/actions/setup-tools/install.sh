#!/usr/bin/env bash
# CI only: installs the pinned tools. For a local setup use spec/scripts/setup_oss_tools.sh.
# To update a tool, change its URL and checksum here and rerun the workflow.
set -euo pipefail
OCS_URL=https://github.com/YosysHQ/oss-cad-suite-build/releases/download/2026-12-17/oss-cad-suite-linux-x64-20261217.tgz
OCS_SHA=a48b60a2752d74f87cca7369001ab3971df047d15a77b5320ff328db7abd9d0c
VERIBLE_URL=https://github.com/chipsalliance/verible/releases/download/v0.0-4318-g18044dc8/verible-v0.0-4318-g18044dc8-linux-static-x86_64.tar.gz
VERIBLE_SHA=b8a949679a10ee2f469c2966e251ff9e39c738938897691e92cbdedc89f7e88d

fetch() {  # $1=url  $2=sha256  $3=file
  curl -fsSL --retry 3 -o "$3" "$1"
  echo "$2  $3" | sha256sum -c -
}
tmp="$(mktemp -d)"
rm -rf tools .venv
mkdir -p tools/verible
fetch "$OCS_URL" "$OCS_SHA" "$tmp/ocs.tgz"
tar -xzf "$tmp/ocs.tgz" -C tools
fetch "$VERIBLE_URL" "$VERIBLE_SHA" "$tmp/verible.tgz"
tar -xzf "$tmp/verible.tgz" -C tools/verible --strip-components=1
rm -rf "$tmp"
/usr/bin/python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt -c .github/actions/setup-tools/constraints.txt
