#!/usr/bin/env bash
# Full-stack VIP functional coverage regression across UPLI, TL, SEC, DL, RS, PCS, INC, BC, and APB/CSR.
#   bash dv/vip/cov_regress.sh [seeds]   (default 1; pass --full for multi-port & SEC/switch sweeps)
# Produces build/cov/merged.yml and build/cov/report.md.
set -euo pipefail
cd "$(dirname "$0")/../.."
source env.sh >/dev/null
FULL=0
SEEDS=1
for arg in "$@"; do
  if [[ "$arg" == "--full" ]]; then
    FULL=1
  else
    SEEDS="$arg"
  fi
done
export COV_DIR="$PWD/build/cov"
rm -rf "$COV_DIR"
mkdir -p "$COV_DIR"

for s in $(seq 1 "$SEEDS"); do
  echo "== UPLI selftest (seed $s)"
  SEED=$s python3 -m pytest -q -p no:cacheprovider dv/vip/selftest -k "test_upli_vip and not neg and not inject"
done

echo "== APB3 CSR register suite"
python3 -m pytest -q -p no:cacheprovider dv/vip/tests/test_apb_csr.py

echo "== B2B PL/RS/DL/TL/UPLI (ip2ip)"
python3 -m pytest -q -p no:cacheprovider "dv/vip/tests/test_b2b.py::test_layer_b2b[ip2ip-pl]"

echo "== Two-station UALinkSec + Resiliency + Accel (PMA/PCS/RS/DL/TL/SEC/APB)"
python3 -m pytest -q -p no:cacheprovider \
  dv/vip/tests/test_station.py::test_station_sec \
  "dv/vip/tests/test_station.py::test_station_resil[1]" \
  "dv/vip/tests/test_station.py::test_accel[1]"

echo "== Switch INC + Block Collectives"
python3 -m pytest -q -p no:cacheprovider \
  "dv/vip/tests/test_switch.py::test_switch_inc[1]" \
  "dv/vip/tests/test_switch.py::test_switch_bc[1]"

if [[ "$FULL" == "1" ]]; then
  echo "== Full multi-port station & switch sweeps"
  python3 -m pytest -q -p no:cacheprovider \
    "dv/vip/tests/test_station.py::test_station[4]" \
    "dv/vip/tests/test_station.py::test_station_phy[2]" \
    dv/vip/tests/test_station.py::test_accel_sec
  python3 -m pytest -q -p no:cacheprovider "dv/vip/tests/test_switch.py::test_switch[2]"
fi

PYTHONPATH="dv/model:dv/vip" python3 -m ualink_vip.covreport "$COV_DIR"/*.yml \
  --merged "$COV_DIR/merged.yml" --md "$COV_DIR/report.md"
echo "report: $COV_DIR/report.md"
