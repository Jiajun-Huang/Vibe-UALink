"""Building and running a VIP test bench from pytest (cocotb runner), shared by every test entry.

  SIM        simulator (default verilator)
  WAVES=1    FST waveform into build/<name>/dump.fst (Verilator --trace-fst, structs kept); open it with
             `make waves T=<name>` (Surfer)
  CODE_COV=1 Verilator RTL code coverage (--coverage: line + toggle + branch) into $COV_DIR/rtl_dat/<name>.dat
  SEED       passed through to the test
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[3]
SIM = os.environ.get("SIM", "verilator")
WAVES = os.environ.get("WAVES", "0") not in ("", "0")


def code_cov_enabled() -> bool:
    return os.environ.get("CODE_COV", "0") not in ("", "0") and SIM == "verilator"


def wave_args():
    """Extra Verilator build arguments for FST waveforms (empty unless WAVES=1)."""
    return ["--trace-fst", "--trace-structs"] if WAVES and SIM == "verilator" else []


def cov_build_args():
    """Extra Verilator build arguments for RTL code coverage (empty unless CODE_COV=1)."""
    return ["--coverage"] if code_cov_enabled() else []


def pythonpath(*extra):
    return os.pathsep.join([str(ROOT / "dv/model"), str(ROOT / "dv/vip")] + [str(Path(p).resolve()) for p in extra])


class SimFailure(Exception):
    """The simulation ran and tests in it failed (not a build error or a crash). failures: [(test, message)]."""

    def __init__(self, failures):
        super().__init__("; ".join(f"{name}: {msg.splitlines()[0] if msg else 'failed'}" for name, msg in failures))
        self.failures = failures


def failures(results_xml):
    """[(test, message)] of the failed tests in a cocotb results file; [] when there is none."""
    if not Path(results_xml).is_file():
        return []
    cases = ElementTree.parse(results_xml).getroot().iter("testcase")
    return [(c.get("name"), f.get("message") or "") for c in cases for f in (*c.iter("failure"), *c.iter("error"))]


def run(top, sources, module, name, params=None, env=None, testcase=None, test_dir=None, assertions=True,
        always=False, sva_stop=False):
    """Build `top` from `sources` into build/<name> and run the pyuvm / cocotb tests of `module`
    (found in test_dir; params also go to the test as environment variables). Failed tests raise SimFailure.
    sva_stop: so does an assertion that stops the simulator; its output then appears only at the end."""
    from cocotb_tools.runner import get_runner
    runner = get_runner(SIM)
    ccov = code_cov_enabled()
    build_dir = ROOT / "build" / (f"{name}_cov" if ccov else name)
    params = dict(params or {})
    runner.build(sources=[str(s) for s in sources], hdl_toplevel=top, build_dir=build_dir, parameters=params,
                 build_args=(["--assert"] if assertions else []) + ["-Wno-PINCONNECTEMPTY"] + wave_args()
                 + cov_build_args(),
                 always=always)
    path = pythonpath(*([test_dir] if test_dir else []))
    for d in reversed(path.split(os.pathsep)):     # the runner passes the parent's sys.path to the simulator
        if d not in sys.path:
            sys.path.insert(0, d)
    cov_dat = build_dir / "coverage.dat"
    if ccov and cov_dat.exists():
        cov_dat.unlink()
    results = build_dir / "results.xml"
    log = build_dir / "sim.log" if sva_stop else None
    try:
        runner.test(hdl_toplevel=top, results_xml=str(results), test_module=module, test_dir=build_dir,
                    build_dir=build_dir, testcase=testcase, log_file=log,
                    extra_env={"PYTHONPATH": path,
                               "SEED": os.environ.get("SEED", "1"),
                               **{k: str(v) for k, v in params.items()}, **{k: str(v) for k, v in (env or {}).items()}})
    except (SystemExit, RuntimeError) as e:
        failed = failures(results)
        if log:
            text = log.read_text(errors="replace")
            print(text)
            if stop := re.search(r"%Error:.*Assertion failed.*", text):      # name it instead of "ended prematurely"
                failed = [(name, stop[0] if "ended prematurely" in msg else msg) for name, msg in failed]
        if failed:
            raise SimFailure(failed) from e
        raise
    if ccov and cov_dat.exists():
        cov_dir = os.environ.get("COV_DIR")
        if cov_dir:
            dat_dir = Path(cov_dir) / "rtl_dat"
            dat_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(cov_dat, dat_dir / f"{name}.dat")
