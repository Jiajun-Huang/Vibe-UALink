"""pytest entry for the UPLI VIP self-test: builds tb_upli_vip_b2b with Verilator (assertions on) and runs
the pyuvm tests in vip_upli_selftest.py. test_upli_vip_inject runs one injected violation per rule (CHK=0)."""
import os
from pathlib import Path

import pytest

from ualink_vip import sim
from vip_upli_injections import INJECT_NAMES

ROOT = sim.ROOT
HERE = Path(__file__).parent

SOURCES = [
    ROOT / "rtl/common/ualink_pkg.sv",
    ROOT / "dv/sva/upli_conn_chk.sv",
    ROOT / "dv/sva/upli_credit_chk.sv",
    ROOT / "dv/sva/upli_if_chk.sv",
    HERE / "tb_upli_vip_b2b.sv",
]

POSITIVE = ["UpliSmokeTest", "UpliRandTest", "UpliMixedCreditTest", "UpliPortCreditTest", "UpliAtomicTest",
            "UpliIsolateTest",
            "UpliAuthTrafficTest", "UpliMsgAndVdcTest", "UpliStressTest"]


@pytest.mark.parametrize("name,chk,np,tests", [
    ("np4", 1, 4, POSITIVE),
    ("np2", 1, 2, POSITIVE),
    ("np1", 1, 1, POSITIVE),
    ("parity_err", 0, 4, ["UpliParityErrorTest"]),
    ("neg", 0, 4, ["UpliNoCreditTest", "UpliBadDataTest"]),
])
def test_upli_vip(name, chk, np, tests):
    run(chk, np, tests)


@pytest.mark.parametrize("inject", INJECT_NAMES)
def test_upli_vip_inject(inject):
    run(0, 4, ["UpliInjectTest"], INJECT=inject)


def run(chk, np, tests, **env):
    sim.run(
        "tb_upli_vip_b2b",
        SOURCES,
        "vip_upli_selftest",
        f"vip_upli_chk{chk}",
        params=dict(CHK=chk),
        env=dict(NUM_PORTS=np, COV_DIR=os.environ.get("COV_DIR", str(ROOT / "build" / "cov")), **env),
        testcase=tests,
        test_dir=HERE,
    )
