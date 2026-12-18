"""pytest entry: builds ualink_pkg + the probe with Verilator and runs cocotb_pkg_probe."""
import os
from pathlib import Path

from cocotb_tools.runner import get_runner
from sim_opts import SIM, wave_args

ROOT = Path(__file__).resolve().parents[2]


def test_pkg_probe():
    runner = get_runner(SIM)
    build_dir = ROOT / "build" / "pkg_probe"
    runner.build(
        sources=[ROOT / "rtl/common/ualink_pkg.sv", ROOT / "dv/cocotb/gen/ualink_pkg_probe.sv"],
        hdl_toplevel="ualink_pkg_probe",
        build_dir=build_dir,
        build_args=wave_args(),
        always=True,
    )
    runner.test(
        hdl_toplevel="ualink_pkg_probe",
        test_module="cocotb_pkg_probe",
        test_dir=build_dir,
        build_dir=build_dir,
        extra_env={"PYTHONPATH": os.pathsep.join([str(ROOT / "dv/model"), str(Path(__file__).parent)])},
    )
