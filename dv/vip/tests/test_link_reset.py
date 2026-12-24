"""pytest entry for link_reset_tests.py: link resets with traffic in flight (CS 3.1.3, 3.1.4.3)."""
from __future__ import annotations

import pytest

from srcs import STATION_PARAMS, TB, station_rs_src, station_src, switch_src
from test_station import PORT_BUFS
from ualink.upli.credit import port_capacity, sv_bufs
from ualink_vip import sim

HERE = sim.Path(__file__).resolve().parent

# The harness has DL_FAULT_DELAY = 800 and DL_LF_HOLD = 600 cycles; NUM_PORTS = 1, so a slot is a cycle
SWEEP = {
    "short": [("b", n, 3600) for n in (1, 80, 590, 610, 780, 795)],
    "limit_b": [("b", n, 3600) for n in (800, 805, 810, 820, 840, 1500)],
    "limit_a": [("a", n, 3600) for n in (795, 800, 805, 820)],
    "bursts": [("ab"[i % 2], 900, 3000 + 137 * i) for i in range(8)],
}


@pytest.mark.parametrize("group", SWEEP)
def test_link_reset_sweep(group):
    """Outages at one side, short, around the fault delay and long; bursts cut in different places."""
    for side, length, at in SWEEP[group]:
        sim.run("tb_station_rs", station_rs_src() + [TB / "tb_station_rs.sv"], "link_reset_tests", "vip_link_reset_" + group,
                params=dict(STATION_PARAMS, NUM_PORTS=1),
                env=dict(TB="rs", LF_SIDE=side, LF_LEN=length, LF_AT=at), testcase=["LinkResetSweepTest"], test_dir=HERE)


def test_link_reset_sec():
    """No silent resume with UALinkSec: old keys are reported, new master keys work."""
    sim.run("tb_station_pair", station_src() + [TB / "tb_station_pair.sv"], "link_reset_tests", "vip_link_reset_sec",
            params=dict(STATION_PARAMS, NUM_PORTS=1, SEC=1), env=dict(TB="pair", SEC=1), testcase=["LinkResetSecTest"],
            test_dir=HERE)


def test_link_reset_port_credits():
    """Credits per port and VC (UPLI_*_BUFS) over a link reset of one port."""
    params = {**STATION_PARAMS, "NUM_PORTS": 4,
              **{f"UPLI_{ch}_BUFS": sv_bufs(port_capacity(b, 4, 4)) for ch, b in PORT_BUFS.items()}}
    sim.run("tb_station_pair", station_src() + [TB / "tb_station_pair.sv"], "link_reset_tests", "vip_link_reset_port_cr",
            params=params, env=dict(TB="pair"), testcase=["LinkResetPortCreditTest"], test_dir=HERE)


def test_link_reset_switch():
    """A dead link does not disturb the other ports of the switch."""
    sim.run("tb_switch_sys", switch_src() + [TB / "tb_switch_sys.sv"], "link_reset_tests", "vip_link_reset_switch",
            params=dict(STATION_PARAMS, NUM_PORTS=1, RT_ENTRIES=16), env=dict(TB="switch"),
            testcase=["LinkResetSwitchTest"], test_dir=HERE)


def test_link_reset_switch_sec():
    """INC security (CS 8.6) of one switch port over a Link Down: the port next to it is not disturbed."""
    sim.run("tb_switch_sys", switch_src() + [TB / "tb_switch_sys.sv"], "link_reset_tests", "vip_link_reset_switch_sec",
            params=dict(STATION_PARAMS, NUM_PORTS=2, RT_ENTRIES=16, SEC=1), env=dict(TB="switch", NUM_PORTS=2, SEC=1),
            testcase=["LinkResetSwitchSecTest"], test_dir=HERE)
