# Enable the vibe_ualink toolchain:  source env.sh
# All dependencies live inside the repo: tools/ (EDA tools) and .venv/ (Python); nothing goes in $HOME.
VIBE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export VIBE_ROOT
export PATH="$VIBE_ROOT/tools/surfer:$VIBE_ROOT/tools/verible/bin:$VIBE_ROOT/tools/oss-cad-suite/bin:$PATH"
export PIP_CACHE_DIR="$VIBE_ROOT/tools/.pip-cache"
# Not inherited: another environment's PYTHONPATH (e.g. other venvs' site-packages) would shadow .venv.
if [ -n "${PYTHONPATH:-}" ] && [ "$PYTHONPATH" != "$VIBE_ROOT/dv/model" ]; then
  echo "env.sh: dropping inherited PYTHONPATH=$PYTHONPATH" >&2
fi
unset PYTHONHOME
export PYTHONPATH="$VIBE_ROOT/dv/model"
if [ -f "$VIBE_ROOT/.venv/bin/activate" ]; then
  # shellcheck disable=SC1091
  source "$VIBE_ROOT/.venv/bin/activate"
fi
