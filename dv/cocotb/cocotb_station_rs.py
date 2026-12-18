"""End-to-end acceptance down to the RS: accelerator UPLI -> station a (TL + DL + RS per port) -> 64B/66B
blocks through a PCS / channel model -> station b -> accelerator (tb_station_rs, rtl/top/ualink_station_rs).

The cocotb_station flow (random reads and writes both ways, reference memories, credit return, DL rule
checks), with rs_pl.RsPl in place of the DL-level PL model: the DLs see the RS's framing, link events and
data errors, the RS's AM / rate-matching Idle Flits and Remote Fault signaling."""
import os

import cocotb

import cocotb_station as cs
from rs_pl import RsPl, RsPlCfg


async def run(dut, name, cfg, n_req=60, **kw):
    pl_box = []

    def make_pl(d, rng):
        pl_box.append(RsPl(d, cs.NP, cfg, rng))
        return pl_box[0]
    ag, pl = await cs.run(dut, name, n_req, None, make_pl=make_pl, **kw)
    pl.end_check()
    return ag, pl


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
