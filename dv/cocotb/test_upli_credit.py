"""pytest entry: builds tb_upli_credit with Verilator (assertions on) and runs cocotb_upli_credit."""
import os
from pathlib import Path

import pytest
from cocotb_tools.runner import get_runner
from sim_opts import SIM, wave_args

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).parent

SOURCES = [
    ROOT / "rtl/upli/upli_conn.sv",
    ROOT / "rtl/upli/upli_credit_sender.sv",
    ROOT / "rtl/upli/upli_credit_receiver.sv",
    ROOT / "rtl/upli/upli_tdm.sv",
    ROOT / "dv/sva/upli_conn_chk.sv",
    ROOT / "dv/sva/upli_credit_chk.sv",
    HERE / "tb/tb_upli_credit.sv",
]

BASE = dict(POOL_BUFS=6, VC_BUFS=2, NUM_VC=3, CNT_W=8, INIT_HOLD=3, COMP_WAIT=1)


@pytest.mark.parametrize("name,params", [
    ("chk", dict(BASE, CHK=1)),                                       # all tests, protocol checkers on
    ("nowait", dict(BASE, CHK=1, COMP_WAIT=0, POOL_BUFS=9, VC_BUFS=1, NUM_VC=4, INIT_HOLD=2)),
    ("nochk", dict(BASE, CHK=0)),                                     # negative test only
])
def test_upli_credit(name, params):
    runner = get_runner(SIM)
    build_dir = ROOT / "build" / f"upli_credit_{name}"
    runner.build(
        sources=SOURCES,
        hdl_toplevel="tb_upli_credit",
        build_dir=build_dir,
        parameters=params,
        build_args=["--assert", "-Wno-PINCONNECTEMPTY"] + wave_args(),
        always=True,
    )
    runner.test(
        hdl_toplevel="tb_upli_credit",
        test_module="cocotb_upli_credit",
        test_dir=build_dir,
        build_dir=build_dir,
        testcase=["test_beat_without_credit"] if name == "nochk" else None,
        extra_env={"PYTHONPATH": os.pathsep.join([str(ROOT / "dv/model"), str(HERE)]),
                   **{k: str(v) for k, v in params.items()}},
    )
