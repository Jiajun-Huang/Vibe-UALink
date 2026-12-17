# 启用 vibe_ualink 工具链:  source env.sh
# 所有依赖都在仓库内: tools/ (EDA 工具) 和 .venv/ (Python), 不往 home 里放东西。
VIBE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export VIBE_ROOT
export PATH="$VIBE_ROOT/tools/verible/bin:$VIBE_ROOT/tools/oss-cad-suite/bin:$PATH"
export PIP_CACHE_DIR="$VIBE_ROOT/tools/.pip-cache"
export PYTHONPATH="$VIBE_ROOT/dv/model${PYTHONPATH:+:$PYTHONPATH}"
if [ -f "$VIBE_ROOT/.venv/bin/activate" ]; then
  # shellcheck disable=SC1091
  source "$VIBE_ROOT/.venv/bin/activate"
fi
