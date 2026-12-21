"""Building and running a VIP test bench from pytest (cocotb runner), shared by every test entry.

  SIM       simulator (default verilator)
  WAVES=1   FST waveform into build/<name>/dump.fst (Verilator --trace-fst, structs kept); open it with
            `make waves T=<name>` (Surfer)
  SEED      passed through to the test
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SIM = os.environ.get("SIM", "verilator")
WAVES = os.environ.get("WAVES", "0") not in ("", "0")


def wave_args():
    """Extra Verilator build arguments for FST waveforms (empty unless WAVES=1)."""
    return ["--trace-fst", "--trace-structs"] if WAVES and SIM == "verilator" else []


def pythonpath(*extra):
    return os.pathsep.join([str(ROOT / "dv/model"), str(ROOT / "dv/vip")] + [str(Path(p).resolve()) for p in extra])


def run(top, sources, module, name, params=None, env=None, testcase=None, test_dir=None, assertions=True,
        always=False):
    """Build `top` from `sources` into build/<name> and run the pyuvm / cocotb tests of `module`
    (found in test_dir; params also go to the test as environment variables)."""
    from cocotb_tools.runner import get_runner
    runner = get_runner(SIM)
    build_dir = ROOT / "build" / name
    params = dict(params or {})
    runner.build(sources=[str(s) for s in sources], hdl_toplevel=top, build_dir=build_dir, parameters=params,
                 build_args=(["--assert"] if assertions else []) + ["-Wno-PINCONNECTEMPTY"] + wave_args(),
                 always=always)
    path = pythonpath(*([test_dir] if test_dir else []))
    for d in reversed(path.split(os.pathsep)):     # the runner passes the parent's sys.path to the simulator
        if d not in sys.path:
            sys.path.insert(0, d)
    runner.test(hdl_toplevel=top, test_module=module, test_dir=build_dir, build_dir=build_dir, testcase=testcase,
                extra_env={"PYTHONPATH": path,
                           "SEED": os.environ.get("SEED", "1"),
                           **{k: str(v) for k, v in params.items()}, **{k: str(v) for k, v in (env or {}).items()}})
