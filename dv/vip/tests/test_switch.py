"""pytest entry for the switch system tests (switch_tests.py)."""
from __future__ import annotations

import pytest

from srcs import STATION_PARAMS, TB, switch_src
from ualink_vip import sim
from ualink_vip.known import known_failure

HERE = sim.Path(__file__).resolve().parent


def run(np, tests, sec=False, **kw):
    tag = f"vip_switch_sec_np{np}" if sec else f"vip_switch_np{np}"
    sim.run("tb_switch_sys", switch_src() + [TB / "tb_switch_sys.sv"], "switch_tests", tag,
            params=dict(STATION_PARAMS, NUM_PORTS=np, RT_ENTRIES=16, SEC=int(sec)), testcase=tests, test_dir=HERE,
            **kw)


@pytest.mark.parametrize("np", [1, 2, 4])
def test_switch(np):
    """All-to-all traffic, mix/atomics, OOO/poison stress, hot spot, impaired links, drop counters."""
    run(np, ["SwitchCleanTest", "SwitchMixAtomicTest", "SwitchStressTest", "SwitchHotspotTest", "SwitchLossyTest"])


def test_switch_stress_single_beat_np1():
    """The stress with single-beat Read Responses mixed in, one port per station."""
    run(1, ["SwitchStressOooTest"])


@pytest.mark.parametrize("np", [2, 4])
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


def test_switch_inc_sec():
    """INC security (CS 8.6): Collective Primitives next to end-to-end protected unicast (bifurcated 2-port links)."""
    run(2, ["SwitchIncSecTest"], sec=True)


def test_switch_bc_sec():
    """INC security (CS 8.6): Block Collectives (standard + vendor CTYPEs) and Primitives."""
    run(1, ["SwitchBcSecTest"], sec=True)


@known_failure(69, r"SYS-LINK-5")
def test_switch_bc_link_down():
    """CS 3.1.4.3: Block Collectives of accelerators that do not use the dead link complete."""
    sim.run("tb_switch_sys", switch_src() + [TB / "tb_switch_sys.sv"], "switch_down_tests", "vip_switch_bc_down",
            params=dict(STATION_PARAMS, NUM_PORTS=1, RT_ENTRIES=16), testcase=["SwitchBcDownTest"], test_dir=HERE)
