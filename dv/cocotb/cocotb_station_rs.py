"""End-to-end acceptance down to the RS: accelerator UPLI -> station a (TL + DL + RS per port) -> 64B/66B
blocks through a PCS / channel model -> station b -> accelerator (tb_station_rs, rtl/top/ualink_station_rs).

The cocotb_station flow (random reads and writes both ways, reference memories, credit return, DL rule
checks), with rs_pl.RsPl in place of the DL-level PL model: the DLs see the RS's framing, link events and
data errors, the RS's AM / rate-matching Idle Flits and Remote Fault signaling."""
import os

import cocotb
from cocotb.triggers import FallingEdge

import cocotb_station as cs
from phy_pl import PmaPl
from rs_pl import RsPl, RsPlCfg

PHY = os.environ.get("PHY", "0") == "1"      # tb_station_phy: the link at the PMA, real PCS + FEC


async def run(dut, name, cfg, n_req=60, box=None, **kw):
    """box: a list that gets the PL model as soon as it exists (for scenario hooks)."""
    pl_box = [] if box is None else box

    def make_pl(d, rng):
        pl_box.append((PmaPl if PHY else RsPl)(d, cs.NP, cfg, rng, resil=bool(cs.RESIL)))
        return pl_box[0]
    ag, pl = await cs.run(dut, name, n_req, None, make_pl=make_pl, **kw)
    pl.end_check()
    return ag, pl


def link_states(dut):
    return {(s, p): int(getattr(dut, f"{s}_link_state").value) >> (2 * p) & 3 for s in "ab" for p in range(cs.NP)}


async def containment(dut, pl, uerr_hold=2000):
    """Error containment (DL 2.7.4.2) on every DL of station a, after the traffic: an egress error is
    injected; the DL flit carrying it goes out with an inverted CRC, a's DL goes to DL Idle with tx_dp_uerr
    seen by its RS, b's DL follows (Idle Flits), both come back up once uerr is released."""
    npl = pl.npl
    for p in range(cs.NP):
        pl.unchecked.add(("a", p))
    dut.a_dl_err_inject.value = (1 << cs.NP) - 1
    await FallingEdge(dut.clk)
    pl.step(link_states(dut))
    dut.a_dl_err_inject.value = 0
    seen_idle = {s: [False] * cs.NP for s in "ab"}
    fw_wait = {(s, p): 0 for s in "ab" for p in range(cs.NP)}
    bad_rx = [0] * cs.NP
    t_up = None
    for cyc in range(uerr_hold + 60000):
        await FallingEdge(dut.clk)
        ls = link_states(dut)
        pl.step(ls)
        evv = int(dut.b_dl_ev.value)
        for p in range(cs.NP):
            bad_rx[p] += evv >> (8 * p) & 1
        for s in "ab":
            fw = 0
            for p in range(cs.NP):
                if ls[(s, p)] == 1:
                    seen_idle[s][p] = True
                    fw_wait[(s, p)] += 1
                    if fw_wait[(s, p)] == 20:
                        fw |= 1 << p
                else:
                    fw_wait[(s, p)] = 0
            getattr(dut, f"{s}_dl_fw_enable").value = fw
        if all(all(v) for v in seen_idle.values()) and \
                all(int(getattr(dut, f"{s}_link_up").value) == (1 << cs.NP) - 1 for s in "ab"):
            t_up = cyc
            break
    assert t_up is not None, f"containment: links not back up; idle seen {seen_idle}, states {link_states(dut)}"
    uerr = int(dut.a_tx_uerr.value)
    assert uerr == (1 << npl) - 1, f"containment: tx_dp_uerr seen on PLs {uerr:#x}"
    assert int(dut.b_tx_uerr.value) == 0
    assert all(bad_rx), f"containment: b received no bad flit on some DL: {bad_rx}"
    assert t_up > uerr_hold, f"containment: back up after {t_up} cycles, before uerr was released"
    dut._log.info(f"containment: both DLs to DL Idle, b saw the bad CRC, links back up after {t_up} cycles")


@cocotb.test()
async def clean(dut):
    """Random reads and writes on every port, both ways, clean channel."""
    await run(dut, "rs_clean", RsPlCfg())


@cocotb.test()
async def rate_match(dut):
    """Idle blocks inserted between data flits and deleted from Idle / AM Flits on every link."""
    await run(dut, "rs_rate_match", RsPlCfg(p_ins=0.3, p_del=0.5, latency=3))


@cocotb.test()
async def lossy(dut):
    """FEC failures (Bad Flit events), miscorrections (CRC errors), bad sync headers in data flits
    (rx_pd_data_err), and rate matching: link level replay hides all of it."""
    await run(dut, "rs_lossy", RsPlCfg(p_fec=0.02, p_bad=0.03, p_hdr=0.02, p_ins=0.2, p_del=0.3, latency=4))


@cocotb.test()
async def local_fault(dut):
    """Local Fault ordered sets on one port of each station while traffic runs: the RS reports the fault,
    sends Remote Fault Flits back, the peer RS answers with Idle Flits; the links stay up."""
    await run(dut, "rs_local_fault", RsPlCfg(lf=[("b", cs.NP - 1, 400, 120), ("a", 0, 900, 30)]))


@cocotb.test()
async def contain(dut):
    """Error containment: after a clean run, an egress error on every DL of a (inverted CRC, DL Idle,
    tx_dp_uerr to the RS for the hold time), both sides to DL Idle, and back up."""
    ag, pl = await run(dut, "rs_contain", RsPlCfg(), n_req=20)
    await containment(dut, pl)


STRESS_REQ = int(os.environ.get("STRESS_REQ", "400"))


@cocotb.test()
async def stress(dut):
    """Two UALink nodes connected end to end (UPLI, TL, DL, RS, 64B/66B channel, and back), both
    accelerators issuing reads and writes back to back on every port in both directions at once (no
    issue gaps, immediate credit return), over an impaired channel: FEC failures, CRC errors, bad sync
    headers, rate matching, and short Local Faults on both sides. Every read returns the reference data,
    every write completes, all credits come home, no link resets, no RS / DL / TL / UPLI errors."""
    cfg = RsPlCfg(p_fec=0.01, p_bad=0.02, p_hdr=0.01, p_ins=0.2, p_del=0.3, latency=4,
                  lf=[("b", cs.NP - 1, 3000, 60), ("a", 0, 6000, 40), ("b", 0, 9000, 20)])
    ag, pl = await run(dut, "rs_stress", cfg, n_req=STRESS_REQ, max_cycles=3000000,
                       agent_kw=dict(gap=0.0, max_delay=1))
    st = pl.stats
    dut._log.info(f"rs_stress: {2 * cs.NP * STRESS_REQ} requests both ways at once over {cs.NP} ports; "
                  f"{st['data']} DL flits, {st['ctrl']} control flits on the wires")
    assert st["fec"] and st["bad"] and st["hdr"] and st["ins"] and st["dele"] and st["lf"]
