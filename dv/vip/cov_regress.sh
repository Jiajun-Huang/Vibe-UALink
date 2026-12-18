#!/usr/bin/env bash
# VIP coverage regression: the self-test at NUM_PORTS 1/2/4 over several seeds, then one merged report.
#   bash dv/vip/cov_regress.sh [seeds]        (default 4) -> build/cov/report.md, build/cov/merged.yml
set -euo pipefail
cd "$(dirname "$0")/../.."
source env.sh >/dev/null
SEEDS=${1:-4}
export COV_DIR="$PWD/build/cov"
rm -rf "$COV_DIR"
for s in $(seq 1 "$SEEDS"); do
  echo "== seed $s"
  SEED=$s python -m pytest -q -p no:cacheprovider dv/vip/selftest -k "test_upli_vip and not neg and not inject"
done
PYTHONPATH="dv/model:dv/vip" python -m ualink_vip.covreport "$COV_DIR"/*.yml \
  --merged "$COV_DIR/merged.yml" --md "$COV_DIR/report.md"
echo "report: $COV_DIR/report.md"
