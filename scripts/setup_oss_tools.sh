#!/usr/bin/env bash
# 安装免费开源 EDA 工具链: OSS CAD Suite + Verible + Python venv(cocotb)
# 全部装在仓库内 (tools/ 和 .venv/), 不往 home 写东西。
# 用法: bash scripts/setup_oss_tools.sh     然后: source env.sh
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PREFIX="${1:-$REPO_ROOT/tools}"
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64)  OCS_ARCH=linux-x64;   VERIBLE_ARCH=linux-static-x86_64 ;;
  aarch64) OCS_ARCH=linux-arm64; VERIBLE_ARCH=linux-static-arm64 ;;
  *) echo "不支持的架构: $ARCH"; exit 1 ;;
esac

mkdir -p "$PREFIX"

echo "==> [1/4] 系统依赖"
if command -v apt-get >/dev/null; then
  sudo apt-get update
  sudo apt-get install -y git make curl xz-utils python3 python3-venv python3-pip
elif command -v dnf >/dev/null; then
  sudo dnf install -y git make curl xz python3 python3-pip
fi

latest_asset() {  # $1=owner/repo  $2=文件名匹配串
  curl -fsSL "https://api.github.com/repos/$1/releases/latest" \
    | grep -o '"browser_download_url": *"[^"]*"' | cut -d'"' -f4 | grep "$2" | head -1
}

echo "==> [2/4] OSS CAD Suite (Verilator / Yosys / SBY / iverilog / GTKWave)"
if [ ! -d "$PREFIX/oss-cad-suite" ]; then
  url="$(latest_asset YosysHQ/oss-cad-suite-build "oss-cad-suite-${OCS_ARCH}-.*\.tgz$")"
  echo "    下载 $url"
  curl -fL "$url" | tar -xz -C "$PREFIX"
else
  echo "    已存在，跳过"
fi

echo "==> [3/4] Verible"
if [ ! -d "$PREFIX/verible" ]; then
  url="$(latest_asset chipsalliance/verible "${VERIBLE_ARCH}\.tar\.gz$")"
  echo "    下载 $url"
  mkdir -p "$PREFIX/verible"
  curl -fL "$url" | tar -xz -C "$PREFIX/verible" --strip-components=1
else
  echo "    已存在，跳过"
fi

echo "==> [4/4] Python venv + cocotb"
export PIP_CACHE_DIR="$PREFIX/.pip-cache"   # pip 缓存也留在仓库内
[ -d "$REPO_ROOT/.venv" ] || python3 -m venv "$REPO_ROOT/.venv"
for i in 1 2 3; do  # 网络抖动时重试
  "$REPO_ROOT/.venv/bin/pip" install -r "$REPO_ROOT/requirements.txt" && break
  [ "$i" = 3 ] && { echo "pip 安装失败"; exit 1; }
  echo "    pip 失败，重试 ($i/3)"; sleep 5
done

echo
echo "完成。执行:  source $REPO_ROOT/env.sh && make check-env"
