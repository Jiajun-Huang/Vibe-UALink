#!/usr/bin/env bash
# Full-stack VIP functional (+ optional RTL code) coverage regression with VCS URG-style HTML report.
#   bash dv/vip/cov_regress.sh [seeds] [--full] [--rtl]
#   CODE_COV=1 bash dv/vip/cov_regress.sh   (same as --rtl: also builds Verilator --coverage + genhtml)
# Produces:
#   build/cov/html/index.html   interactive VCS URG-style HTML dashboard (+ build/cov/html/rtl/ if --rtl)
#   build/cov/report.md         Markdown summary
#   build/cov/merged.yml        merged YAML database
set -euo pipefail
cd "$(dirname "$0")/../.."
source env.sh >/dev/null
FULL=0
SEEDS=1
RTL_COV=${CODE_COV:-0}
for arg in "$@"; do
  if [[ "$arg" == "--full" ]]; then
    FULL=1
  elif [[ "$arg" == "--rtl" ]]; then
    RTL_COV=1
  else
    SEEDS="$arg"
  fi
done
export CODE_COV="$RTL_COV"
export COV_DIR="$PWD/build/cov"
rm -rf "$COV_DIR"
mkdir -p "$COV_DIR"

for s in $(seq 1 "$SEEDS"); do
  echo "== UPLI selftest (seed $s)"
  SEED=$s python3 -m pytest -q -p no:cacheprovider dv/vip/selftest -k "test_upli_vip and not neg and not inject"
done

echo "== APB3 CSR register suite"
python3 -m pytest -q -p no:cacheprovider dv/vip/tests/test_apb_csr.py

echo "== Per-port, per-VC UPLI credits (two stations)"
python3 -m pytest -q -p no:cacheprovider "dv/vip/tests/test_station.py::test_station_port_credits[2]"

echo "== B2B PL/RS/DL/TL/UPLI (ip2ip)"
python3 -m pytest -q -p no:cacheprovider "dv/vip/tests/test_b2b.py::test_layer_b2b[ip2ip-pl]"

echo "== Two-station UALinkSec + Resiliency + Accel (PMA/PCS/RS/DL/TL/SEC/APB)"
python3 -m pytest -q -p no:cacheprovider \
  dv/vip/tests/test_station.py::test_station_sec \
  "dv/vip/tests/test_station.py::test_station_resil[1]" \
  "dv/vip/tests/test_station.py::test_accel[1]" \
  dv/vip/tests/test_station.py::test_accel_sec

echo "== Directed TL/SEC/DL block tests (FC per-VC, single-beat Block Rsp, Shared Data, NOP pair, AUTH packing, DL messages)"
python3 -m pytest -q -p no:cacheprovider \
  dv/vip/tests/test_blocks.py::test_tl_per_vc_flow_control \
  dv/vip/tests/test_blocks.py::test_tl_single_beat_block_rsp \
  dv/vip/tests/test_blocks.py::test_tl_shared_data_init \
  dv/vip/tests/test_blocks.py::test_tl_nop_message_pair \
  "dv/vip/tests/test_blocks.py::test_tl_rx_sectors[0-dst]" \
  "dv/vip/tests/test_blocks.py::test_tl_rx_sectors[1-dst]" \
  dv/vip/tests/test_blocks.py::test_tl_auth_multi_slot_pack \
  dv/vip/tests/test_blocks.py::test_dl_basic_message_exchange \
  dv/vip/tests/test_blocks.py::test_dl_rx_noop_uart_pending

echo "== Switch INC + Block Collectives"
python3 -m pytest -q -p no:cacheprovider \
  "dv/vip/tests/test_switch.py::test_switch_inc[1]" \
  "dv/vip/tests/test_switch.py::test_switch_bc[1]" \
  dv/vip/tests/test_switch.py::test_switch_inc_sec

if [[ "$FULL" == "1" ]]; then
  echo "== Full multi-port station & switch sweeps"
  python3 -m pytest -q -p no:cacheprovider \
    "dv/vip/tests/test_station.py::test_station[4]" \
    "dv/vip/tests/test_station.py::test_station_phy[2]" \
    dv/vip/tests/test_station.py::test_accel_sec
  python3 -m pytest -q -p no:cacheprovider "dv/vip/tests/test_switch.py::test_switch[2]"
fi

RTL_ARGS=()
if [[ "$RTL_COV" != "0" ]] && compgen -G "$COV_DIR/rtl_dat/*.dat" >/dev/null; then
  echo "== Merging Verilator RTL code coverage (verilator_coverage + lcov + genhtml)"
  verilator_coverage --write-info "$COV_DIR/rtl_raw.info" "$COV_DIR"/rtl_dat/*.dat
  lcov --quiet --extract "$COV_DIR/rtl_raw.info" "*/rtl/*" --output-file "$COV_DIR/rtl.info" \
    --ignore-errors unused,empty
  mkdir -p "$COV_DIR/html/rtl"
  genhtml --quiet "$COV_DIR/rtl.info" --output-directory "$COV_DIR/html/rtl" \
    --title "UALink 2.0 RTL Code Coverage" --prefix "$PWD" --legend \
    --ignore-errors source,corrupt || true
  RTL_ARGS=(--rtl-info "$COV_DIR/rtl.info" --rtl-html-rel "rtl/index.html")
fi

PYTHONPATH="dv/model:dv/vip" python3 -m ualink_vip.covreport "$COV_DIR"/*.yml \
  --merged "$COV_DIR/merged.yml" --md "$COV_DIR/report.md" --html "$COV_DIR/html" "${RTL_ARGS[@]}"
echo "markdown: $COV_DIR/report.md"
echo "html:     $COV_DIR/html/index.html"
