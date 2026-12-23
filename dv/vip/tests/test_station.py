"""pytest entry for the two-station system tests (station_tests.py, accel_tests.py): one build per harness
and parameter set, the tests of each run in one simulation."""
from __future__ import annotations

import pytest

from ualink.upli.credit import port_capacity, sv_bufs

from port_bufs import tables
from srcs import STATION_PARAMS, TB, accel_src, phy_src, station_rs_src, station_src
from ualink_vip import sim

HERE = sim.Path(__file__).resolve().parent
TRAFFIC = ["StationCleanTest", "StationMixTest", "StationAtomicTest", "StationLossyTest", "StationLocalFaultTest"]


def run(top, srcs, module, name, tb, tests, env=None, **params):
    p = dict(STATION_PARAMS, **params)
    sim.run(top, srcs + [TB / f"{top}.sv"], module, name, params=p, env=dict(TB=tb, **(env or {})), testcase=tests, test_dir=HERE)


@pytest.mark.parametrize("np", [1, 2, 4])
def test_station(np):
    """DL-PL link model: traffic kinds, OOO/single-beat/poison/error stress, tight & mixed credits, replay, Local Fault."""
    run("tb_station_pair", station_src(), "station_tests", f"vip_station_np{np}", "pair",
        TRAFFIC + ["StationStressOooTest", "StationTightCreditTest", "StationMixedCreditTest"], NUM_PORTS=np)


PORT_BUFS = {       # per port: (pool, credits per VC); VC1 of Req has 1 / 2 / 4 / 0 credits on ports 0-3
    "REQ": [(1, (1, 1, 1, 1)), (0, (1, 2, 3, 1)), (2, (0, 4, 0, 1)), (3, (2, 0, 1, 0))],
    "ORIG": [(4, 0), (0, (4, 5, 6, 4)), (2, (2, 4, 3, 2)), (9, (0, 1, 0, 3))],
    "RD": [(0, (4, 4, 7, 5)), (4, 0), (3, (1, 2, 4, 1)), (12, (0, 0, 2, 0))],
    "WR": [(1, 0), (0, (1, 2, 4, 1)), (1, (0, 0, 3, 0)), (2, (4, 0, 0, 1))],
}


@pytest.mark.parametrize("np", [2, 4])
def test_station_port_credits(np):
    """Receive buffers that differ per port and per VC on all four inbound channels of both stations."""
    run("tb_station_pair", station_src(), "station_tests", f"vip_station_pcr_np{np}", "pair",
        ["StationPortCreditTest", "StationStressOooTest", "StationLossyTest"], NUM_PORTS=np,
        **{f"UPLI_{ch}_BUFS": sv_bufs(port_capacity(b, 4, np)) for ch, b in PORT_BUFS.items()})


@pytest.mark.parametrize("shape,np,seed", [("equal", 4, 1), ("uneven", 4, 2), ("uneven", 2, 3), ("split", 2, 4),
                                           ("split", 4, 5), ("limit", 1, 6), ("limit", 2, 7), ("limit", 4, 8)])
def test_station_random_port_credits(shape, np, seed):
    """Seeded random [port][class] tables on both stations and both accelerators."""
    run("tb_station_pair", station_src(), "station_tests", f"vip_station_rpc_{shape}{np}", "pair",
        ["StationRandPortCreditTest"], env=dict(SHAPE=shape, SEED=seed), NUM_PORTS=np, **tables(shape, seed))


def test_station_sec():
    """UALinkSec (enc + auth, small key-derivation threshold) on every port, configured through the pins."""
    run("tb_station_pair", station_src(), "station_tests", "vip_station_sec", "pair",
        ["StationCleanTest", "StationMixTest", "StationAtomicTest", "StationStressOooTest", "StationLossyTest"],
        NUM_PORTS=2, SEC=1)


def test_station_stress():
    """Back-to-back traffic both ways on every port over an impaired RS-level channel."""
    run("tb_station_rs", station_rs_src(), "station_tests", "vip_station_stress", "rs", ["StationStressTest"],
        NUM_PORTS=2)


@pytest.mark.parametrize("np", [1, 2, 4])
def test_station_rs(np):
    """Down to the RS (64B/66B channel): AM / rate matching, FEC failures, bad headers, Local Faults,
    error containment."""
    run("tb_station_rs", station_rs_src(), "station_tests", f"vip_station_rs_np{np}", "rs",
        TRAFFIC + ["StationRateMatchTest", "StationContainTest"], NUM_PORTS=np)


@pytest.mark.parametrize("np", [1, 2])
def test_station_resil(np):
    """Link Resiliency (each DL on two PLs): PL fault, Link Folding, recovery, width negotiation,
    containment."""
    run("tb_station_rs", station_rs_src(), "station_tests", f"vip_station_resil_np{np}", "resil",
        ["StationCleanTest", "StationLossyTest", "ResilPlFaultTest", "ResilFoldTest", "ResilRecoverTest",
         "ResilNegotiationTest", "StationContainTest"], NUM_PORTS=np, DL_RESIL=1)


@pytest.mark.parametrize("np", [1, 2, 4])
def test_station_phy(np):
    """Down to the PMA (real PCS + RS-FEC): bit offsets, symbol errors, loss of signal, containment, RAS
    (Link Down / Control Error into Drop Mode and Isolation Mode)."""
    run("tb_station_phy", phy_src(), "station_tests", f"vip_station_phy_np{np}", "phy",
        ["StationCleanTest", "StationFecTest", "StationLossyTest", "StationLosTest", "StationContainTest",
         "StationRasLinkDownTest", "StationRasCtlErrTest"], NUM_PORTS=np)


def test_station_phy_resil():
    """Link Resiliency and Link Folding over the real PCS: PMD power down / up relocks with RAMs."""
    run("tb_station_phy", phy_src(), "station_tests", "vip_station_phy_resil", "phy",
        ["StationCleanTest", "ResilPlFaultTest", "ResilFoldTest", "ResilRecoverTest", "StationContainTest"],
        NUM_PORTS=1, DL_RESIL=1)


@pytest.mark.parametrize("np", [1, 2, 4])
def test_accel(np):
    """ualink_accel managed by register-level firmware only: registers, parity poison, Drop Mode."""
    run("tb_accel", accel_src(), "accel_tests", f"vip_accel_np{np}", "accel",
        ["AccelTrafficTest", "AccelPoisonTest", "AccelCtlErrTest"], NUM_PORTS=np)


def test_accel_sec():
    """ualink_accel with UALinkSec configured through the registers."""
    run("tb_accel", accel_src(), "accel_tests", "vip_accel_sec", "accel", ["AccelSecTest"], NUM_PORTS=2, SEC=1)
