"""pytest entry for the switch system tests (switch_tests.py)."""
from __future__ import annotations

import pytest

from srcs import STATION_PARAMS, TB, switch_src
from ualink_vip import sim

HERE = sim.Path(__file__).resolve().parent


def run(np, tests):
    sim.run("tb_switch_sys", switch_src() + [TB / "tb_switch_sys.sv"], "switch_tests", f"vip_switch_np{np}",
            params=dict(STATION_PARAMS, NUM_PORTS=np, RT_ENTRIES=16), testcase=tests, test_dir=HERE)


@pytest.mark.parametrize("np", [1, 2, 4])
def test_switch(np):
    """All-to-all traffic, mix/atomics, OOO/single-beat/poison stress, hot spot, impaired links, drop counters."""
    run(np, ["SwitchCleanTest", "SwitchMixAtomicTest", "SwitchStressOooTest", "SwitchHotspotTest", "SwitchLossyTest"])


@pytest.mark.parametrize("np", [1, 2])
def test_switch_inc(np):
    """In-Network Collectives (chapter 6) next to ordinary traffic, clean and impaired links."""
    run(np, ["SwitchIncTest", "SwitchIncLossyTest"])


@pytest.mark.parametrize("np", [1, 2])
def test_switch_bc(np):
    """Block Collectives (6.3) next to ordinary traffic and Collective Primitives."""
    run(np, ["SwitchBcTest", "SwitchBcLossyTest"])
