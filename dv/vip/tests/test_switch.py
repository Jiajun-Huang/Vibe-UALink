"""pytest entry for the switch system tests (switch_tests.py)."""
from __future__ import annotations

import pytest

from srcs import STATION_PARAMS, TB, switch_src
from ualink_vip import sim
from ualink_vip.known import known_failure

HERE = sim.Path(__file__).resolve().parent


def run(np, tests, **kw):
    sim.run("tb_switch_sys", switch_src() + [TB / "tb_switch_sys.sv"], "switch_tests", f"vip_switch_np{np}",
            params=dict(STATION_PARAMS, NUM_PORTS=np, RT_ENTRIES=16), testcase=tests, test_dir=HERE, **kw)


@pytest.mark.parametrize("np", [1, 2, 4])
def test_switch(np):
    """All-to-all traffic, mix/atomics, OOO/poison stress, hot spot, impaired links, drop counters."""
    run(np, ["SwitchCleanTest", "SwitchMixAtomicTest", "SwitchStressTest", "SwitchHotspotTest", "SwitchLossyTest"])


@pytest.mark.parametrize("np", [2, 4])
@known_failure(20, r"a_lock_dst")
def test_switch_single_beat(np):
    """Only reads with single-beat Read Responses (CS 2.7.8), more than one port per station."""
    run(np, ["SwitchSingleBeatTest"], sva_stop=True)


def test_switch_stress_single_beat_np1():
    """The stress with single-beat Read Responses mixed in, one port per station."""
    run(1, ["SwitchSingleBeatTest", "SwitchStressOooTest"])


@pytest.mark.parametrize("np", [2, 4])
@known_failure(20, r"a_lock_dst")
def test_switch_stress_single_beat(np):
    """The same with more ports."""
    run(np, ["SwitchStressOooTest"], sva_stop=True)


@pytest.mark.parametrize("np", [1, 2])
def test_switch_inc(np):
    """In-Network Collectives (chapter 6) next to ordinary traffic, clean and impaired links."""
    run(np, ["SwitchIncTest", "SwitchIncLossyTest"])


@pytest.mark.parametrize("np", [1, 2])
def test_switch_bc(np):
    """Block Collectives (6.3) next to ordinary traffic and Collective Primitives."""
    run(np, ["SwitchBcTest", "SwitchBcLossyTest"])
