#!/usr/bin/env bash
# Install the free open-source EDA toolchain: OSS CAD Suite (Verilator, slang, Yosys + yosys-slang, SBY)
# + Surfer + Verible + Python venv (cocotb)
# Everything goes inside the repo (tools/ and .venv/); nothing is written to $HOME.
# Usage: bash scripts/setup_oss_tools.sh     then: source env.sh
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PREFIX="${1:-$REPO_ROOT/tools}"
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64)  OCS_ARCH=linux-x64;   VERIBLE_ARCH=linux-static-x86_64 ;;
  aarch64) OCS_ARCH=linux-arm64; VERIBLE_ARCH=linux-static-arm64 ;;
  *) echo "unsupported architecture: $ARCH"; exit 1 ;;
esac

mkdir -p "$PREFIX"

echo "==> [1/5] system packages"
if command -v apt-get >/dev/null; then
  sudo apt-get update
  sudo apt-get install -y git make curl xz-utils unzip python3 python3-venv python3-pip
elif command -v dnf >/dev/null; then
  sudo dnf install -y git make curl xz unzip python3 python3-pip
fi

latest_asset() {  # $1=owner/repo  $2=file-name pattern
  curl -fsSL "https://api.github.com/repos/$1/releases/latest" \
    | grep -o '"browser_download_url": *"[^"]*"' | cut -d'"' -f4 | grep "$2" | head -1
}

echo "==> [2/5] OSS CAD Suite (Verilator / slang / Yosys + yosys-slang / SBY / iverilog / GTKWave)"
if [ ! -d "$PREFIX/oss-cad-suite" ]; then
  url="$(latest_asset YosysHQ/oss-cad-suite-build "oss-cad-suite-${OCS_ARCH}-.*\.tgz$")"
  echo "    downloading $url"
  curl -fL "$url" | tar -xz -C "$PREFIX"
else
  echo "    already present, skipping"
fi

echo "==> [3/5] Surfer (waveform viewer)"
# OSS CAD Suite bundles Surfer too, but that build can need a newer glibc than the host
# (e.g. GLIBC_2.43 on Ubuntu 24.04), so take the upstream build of main (links from
# https://docs.surfer-project.org/book/#installation); env.sh puts it first in PATH.
# If the generic Linux build does not run on this host, fall back to the Rocky Linux (older glibc) build.
SURFER_URL=https://gitlab.com/api/v4/projects/42073614/jobs/artifacts/main/raw
install_surfer() {  # $1=zip name  $2=CI job
  local tmp; tmp="$(mktemp -d)"
  curl -fL -o "$tmp/surfer.zip" "$SURFER_URL/$1?job=$2" || { rm -rf "$tmp"; return 1; }
  unzip -q "$tmp/surfer.zip" -d "$tmp/x"
  mkdir -p "$PREFIX/surfer"
  install -m 755 "$(find "$tmp/x" -type f -name surfer | head -1)" "$PREFIX/surfer/surfer"
  rm -rf "$tmp"
  "$PREFIX/surfer/surfer" --version >/dev/null 2>&1
}
if ! "$PREFIX/surfer/surfer" --version >/dev/null 2>&1; then
  case "$ARCH" in
    x86_64)  install_surfer surfer_linux.zip linux_build || install_surfer surfer_linux_rocky.zip rocky_build ;;
    aarch64) install_surfer surfer_linux.zip linux_arm64_build ;;
  esac || { rm -rf "$PREFIX/surfer"; echo "    WARNING: no upstream Surfer build runs here; use the Windows / OSS CAD Suite one"; }
else
  echo "    already present, skipping"
fi

echo "==> [4/5] Verible"
if [ ! -d "$PREFIX/verible" ]; then
  url="$(latest_asset chipsalliance/verible "${VERIBLE_ARCH}\.tar\.gz$")"
  echo "    downloading $url"
  mkdir -p "$PREFIX/verible"
  curl -fL "$url" | tar -xz -C "$PREFIX/verible" --strip-components=1
else
  echo "    already present, skipping"
fi

echo "==> [5/5] Python venv + cocotb"
export PIP_CACHE_DIR="$PREFIX/.pip-cache"   # keep the pip cache inside the repo too
# Another environment's PYTHONPATH (e.g. some other venv's site-packages) would make the venv's pip
# import that pip instead of its own.
unset PYTHONPATH PYTHONHOME
[ -d "$REPO_ROOT/.venv" ] || python3 -m venv "$REPO_ROOT/.venv"
for i in 1 2 3; do  # retry on flaky network
  "$REPO_ROOT/.venv/bin/pip" install -r "$REPO_ROOT/requirements.txt" && break
  [ "$i" = 3 ] && { echo "pip install failed"; exit 1; }
  echo "    pip failed, retrying ($i/3)"; sleep 5
done

echo
echo "Done. Next:  source $REPO_ROOT/env.sh && make check-env"
