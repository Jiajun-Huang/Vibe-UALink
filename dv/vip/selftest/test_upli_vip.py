"""pytest entry for the UPLI VIP self-test: builds tb_upli_vip_b2b with Verilator (assertions on) and runs
the pyuvm tests in vip_upli_selftest.py."""
import os
from pathlib import Path

import pytest
from cocotb_tools.runner import get_runner

SIM = os.environ.get("SIM", "verilator")


def wave_args():
    """FST waveforms with WAVES=1 (same convention as dv/cocotb)."""
    return ["--trace-fst", "--trace-structs"] if os.environ.get("WAVES", "0") not in ("", "0") else []

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).parent

SOURCES = [
    ROOT / "rtl/common/ualink_pkg.sv",
    ROOT / "dv/sva/upli_conn_chk.sv",
    ROOT / "dv/sva/upli_credit_chk.sv",
    HERE / "tb_upli_vip_b2b.sv",
]


@pytest.mark.parametrize("name,chk,np,tests", [
    ("np4", 1, 4, ["UpliSmokeTest", "UpliRandTest", "UpliStressTest"]),
    ("np2", 1, 2, ["UpliSmokeTest", "UpliRandTest", "UpliStressTest"]),
    ("np1", 1, 1, ["UpliSmokeTest", "UpliRandTest", "UpliStressTest"]),
    ("neg", 0, 4, ["UpliNoCreditTest", "UpliBadDataTest"]),
])
def test_upli_vip(name, chk, np, tests):
    runner = get_runner(SIM)
    build_dir = ROOT / "build" / f"vip_upli_chk{chk}"
    runner.build(
        sources=SOURCES,
        hdl_toplevel="tb_upli_vip_b2b",
        build_dir=build_dir,
        parameters=dict(CHK=chk),
        build_args=["--assert", "-Wno-PINCONNECTEMPTY"] + wave_args(),
    )
    runner.test(
        hdl_toplevel="tb_upli_vip_b2b",
        test_module="vip_upli_selftest",
        test_dir=build_dir,
        build_dir=build_dir,
        testcase=tests,
        extra_env={"PYTHONPATH": os.pathsep.join([str(ROOT / "dv/model"), str(ROOT / "dv/vip"), str(HERE)]),
                   "NUM_PORTS": str(np), "SEED": os.environ.get("SEED", "1"),
                   "COV_DIR": os.environ.get("COV_DIR", str(ROOT / "build" / "cov"))},
    )
