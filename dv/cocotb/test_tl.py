"""pytest entry for the TL RTL: tl_tx vs the model, tl_rx, and accelerator loopback."""
import os
from pathlib import Path

from cocotb_tools.runner import get_runner

ROOT = Path(__file__).resolve().parents[2]
SIM = os.environ.get("SIM", "verilator")
HERE = Path(__file__).parent

COMMON = [ROOT / "rtl/common/ualink_pkg.sv", ROOT / "rtl/common/ualink_fifo.sv",
          ROOT / "rtl/common/ualink_mfifo.sv"]
TB_DEPTHS = dict(REQ_DEPTH=32, ORIG_DEPTH=64, RSP_DEPTH=32, RD_DEPTH=64)


def run(top, sources, module, params, name):
    runner = get_runner(SIM)
    build_dir = ROOT / "build" / name
    runner.build(sources=COMMON + sources, hdl_toplevel=top, build_dir=build_dir, parameters=params,
                 build_args=["--assert", "-Wno-PINCONNECTEMPTY"], always=True)
    runner.test(hdl_toplevel=top, test_module=module, test_dir=HERE, build_dir=build_dir,
                extra_env={"PYTHONPATH": os.pathsep.join([str(ROOT / "dv/model"), str(HERE)]),
                           "SEED": os.environ.get("SEED", "1")})


def test_tl_tx():
    run("tl_tx", [ROOT / "rtl/tl/tl_tx.sv"], "cocotb_tl_tx", TB_DEPTHS, "tl_tx")


def test_tl_rx():
    run("tl_rx", [ROOT / "rtl/tl/tl_rx.sv"], "cocotb_tl_rx", {}, "tl_rx")


def test_tl_loopback():
    run("tb_tl_loop", [ROOT / "rtl/tl/tl_tx.sv", ROOT / "rtl/tl/tl_rx.sv", ROOT / "rtl/tl/ualink_tl.sv",
                       HERE / "tb/tb_tl_loop.sv"],
        "cocotb_tl_loop", {}, "tl_loop")
