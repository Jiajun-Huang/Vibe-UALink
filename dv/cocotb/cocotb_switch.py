"""End-to-end through a switch: four accelerators, each a ualink_station with a UPLI agent, linked port by
port to a ualink_switch of four stations (CS chapter 9).

Accelerator a has Physical Accelerator ID IDS[a]; its port p is linked to port p of switch station
PERM[a]. Every switch port's Route Table (9.7) maps IDS[a] to (station PERM[a], port p): each port plane
p connects the accelerators' ports p. Every accelerator sends random reads and writes to every
accelerator, itself included (U-turn, 9.7.2), and some to IDs with no route, which the switch must drop
silently and count. Checked: read data against reference memories, requests and data unchanged end to
end, responses back at the right originator, every DL flit on every link rule-checked, drop counts, all
UPLI credits home, no error flags, no link down.

The bc tests add Block Collectives (6.3, dv/cocotb/bc_agent.py): per accelerator port a Submission Queue
program (allocation, refusals, Collectives of every kind, deallocation with and without drain-only,
termination), every status buffer against the Python model, every output line in every member memory.

The inc tests add In-Network Collectives (chapter 6, dv/cocotb/inc_agent.py): Accelerator IDs within the
radix, Accelerator ID registers and Group Tables programmed on every switch port, Collective Primitives
mixed into the ordinary traffic, results against the Python model, multicast data in every member memory.
"""
import os
import random
import zlib

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from bc_agent import AMASK, BcAgent, check_block
from dl_pl import PlCfg, StationPl
from inc_agent import IncAgent, check_multicast_memory, connect_inc
from upli_agent import Agent, connect

SEED = int(os.environ.get("SEED", "1"))
NP = int(os.environ.get("NUM_PORTS", "1"))
R2V = int(os.environ.get("DL_R2V", "3"))
NA = 4
PERM = [2, 0, 3, 1]
IDS = [7, 1, 12, 4]
IDS_INC = [3, 0, 2, 1]          # INC: Group Table masks name Accelerator IDs 0..radix-1 (6.2.1)
DEAD = [9, 200]                 # 9: no Route Table entry (deny); 200: beyond the table (RT_ENTRIES = 16)
CAPS_STATION = {k: (int(os.environ.get(f"UPLI_{k.upper()}_POOL", "2")), int(os.environ.get("UPLI_VC", "1")))
                for k in ("req", "orig", "rd", "wr")}
AGENT_CAPS = {"c_req": (3, 1), "c_orig": (6, 1), "o_rd": (6, 1), "o_wr": (3, 1)}


def field(v, i, w):
    return (v >> (i * w)) & ((1 << w) - 1)


def inc_groups(ids):
    """GroupID -> members. 9 stays invalid; 10 has one member."""
    return {5: set(ids), 6: {ids[0], ids[2]}, 7: {ids[1], ids[2], ids[3]}, 10: {ids[3]}}


async def cfg_write(dut, sig, values):
    for v in values:
        await FallingEdge(dut.clk)
        dut.__getattr__(f"cfg_{sig}_we").value = 1
        for k, x in v.items():
            dut.__getattr__(f"cfg_{k}").value = x
    await FallingEdge(dut.clk)
    dut.__getattr__(f"cfg_{sig}_we").value = 0


async def program_inc(dut, ids, groups):
    """Accelerator ID register of every switch port, and the same Group Table on every port."""
    await cfg_write(dut, "acc", [dict(acc_port=PERM[a] * NP + p, acc_id=ids[a]) for a in range(NA) for p in range(NP)])
    await cfg_write(dut, "gt", [dict(gt_port=g, gt_idx=gid, gt_valid=1, gt_mask=sum(1 << m for m in mem))
                                for g in range(4 * NP) for gid, mem in groups.items()])


async def program_routes(dut, ids):
    """All entries deny after reset; allow IDS[a] -> (PERM[a], p) on every port of plane p. One port also
    gets a wrong entry first, then the right one (a Route Table entry can be rewritten)."""
    writes = [(0, ids[1], 1, 3, 0)]
    for s in range(4):
        for p in range(NP):
            for a in range(NA):
                writes.append((s * NP + p, ids[a], 1, PERM[a], p))
    for g, idx, allow, st, port in writes:
        await FallingEdge(dut.clk)
        dut.cfg_rt_we.value = 1
        dut.cfg_rt_port.value = g
        dut.cfg_rt_idx.value = idx
        dut.cfg_rt_allow.value = allow
        dut.cfg_rt_station.value = st
        dut.cfg_rt_egress_port.value = port
    await FallingEdge(dut.clk)
    dut.cfg_rt_we.value = 0


BC_CBQ = 8                      # ualink_switch default


async def run(dut, name, n_req, pl_cfg, max_cycles=600000, dst=None, n_inc=0, bc=False):
    rng = random.Random(SEED * 7919 + zlib.crc32(name.encode()) + NP)
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    issued = {}
    acc = [f"a{a}" for a in range(NA)]
    ids, dead = (IDS_INC, []) if n_inc or bc else (IDS, DEAD)
    groups = inc_groups(ids)
    dst = dst or ids * 4 + dead
    if bc:
        ctx = set()
        ag = [BcAgent(dut, acc[a], ids[a], dst, NP, n_req, AGENT_CAPS, random.Random(rng.random()), issued,
                      groups, n_inc, ctx, BC_CBQ) for a in range(NA)]
        connect_inc(ag)
    elif n_inc:
        ag = [IncAgent(dut, acc[a], ids[a], dst, NP, n_req, AGENT_CAPS, random.Random(rng.random()), issued,
                       groups, n_inc) for a in range(NA)]
        connect_inc(ag)
    else:
        ag = [Agent(dut, acc[a], ids[a], dst, NP, n_req, AGENT_CAPS, random.Random(rng.random()), issued,
                    dead_ids=dead) for a in range(NA)]
        connect(ag)
    pl = StationPl(dut, NP, R2V, pl_cfg, random.Random(rng.random()),
                   pairs=[(acc[a], f"s{PERM[a]}") for a in range(NA)])
    for a in ag:
        a.reset_outputs()
    for s in pl.sides:
        for n in ("tx_pd_ready", "tx_pd_flit_start", "tx_pd_group_start", "tx_pd_port_id", "rx_pd_valid",
                  "rx_pd_flit_start", "rx_pd_data_err", "rx_pd_data", "rx_pd_link_event", "rx_pd_port_id",
                  "dl_fw_enable"):
            getattr(dut, f"{s}_{n}").value = 0
    dut.cfg_rt_we.value = 0
    dut.cfg_gt_we.value = 0
    dut.cfg_acc_we.value = 0
    dut.cfg_bc_amask.value = AMASK if bc else 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 5)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    await program_routes(dut, ids)
    if n_inc or bc:
        await program_inc(dut, ids, groups)

    fw_wait = {(s, p): 0 for s in pl.sides for p in range(NP)}
    ev = {(s, p): [0] * 8 for s in pl.sides for p in range(NP)}
    up_at = None
    for cyc in range(max_cycles):
        await FallingEdge(dut.clk)
        ls = {}
        for i, s in enumerate(pl.sides):
            st = int(getattr(dut, f"{s}_link_state").value)
            evv = int(getattr(dut, f"{s}_dl_ev").value)
            fw = 0
            for p in range(NP):
                ls[(s, p)] = field(st, p, 2)
                e = field(evv, p, 8)
                for k in range(8):
                    ev[(s, p)][k] += (e >> k) & 1
                if ls[(s, p)] == 1:
                    fw_wait[(s, p)] += 1
                    if fw_wait[(s, p)] == 20 + 3 * p + 2 * i:
                        fw |= 1 << p
                else:
                    fw_wait[(s, p)] = 0
            getattr(dut, f"{s}_dl_fw_enable").value = fw
        pl.step(ls)
        for a in ag:
            a.step()
        if up_at is None and all(int(getattr(dut, f"{s}_link_up").value) == (1 << NP) - 1 for s in pl.sides):
            up_at = cyc
        if all(a.finished() for a in ag):
            break
    else:
        raise AssertionError(f"{name}: timeout; done {[(a.s, a.done, a.n_exp, a.handled, a.n_in) for a in ag]}")
    for _ in range(400):
        await FallingEdge(dut.clk)
        pl.step(ls)
        for a in ag:
            a.step()

    n_dead = sum(a.sent_to.get((d, p), 0) for a in ag for d in dead for p in range(NP))
    drops_q = [field(int(dut.drop_req_cnt.value), g, 16) for g in range(4 * NP)]
    drops_r = [field(int(dut.drop_rsp_cnt.value), g, 16) for g in range(4 * NP)]
    for k, c in pl.chk.items():
        dut._log.info(f"{name} {k}: tx flits {c.flits} (payload {c.payload}, replayed {c.replayed}), "
                      f"tl flits {c.tl_count}, bad rx {ev[k][0]}, replays {ev[k][1]}")
    dut._log.info(f"{name}: NUM_PORTS {NP}, {n_req} requests per accelerator port, {n_dead} to IDs with no route, "
                  f"link up at {up_at}, done at {cyc}; dropped per switch port {drops_q}; channel {pl.stats}")
    assert sum(drops_q) == n_dead, f"switch dropped {sum(drops_q)} requests, {n_dead} had no route"
    assert sum(drops_r) == 0, f"switch dropped responses {drops_r}"
    if n_inc:
        n_ok, n_ab = sum(a.n_ok for a in ag), sum(a.n_abort for a in ag)
        lines = check_multicast_memory(ag)
        dut._log.info(f"{name}: {n_ok} Collectives completed, {n_ab} refused, {lines} multicast lines checked")
        assert int(dut.inc_coll_cnt.value) == n_ok and int(dut.inc_abort_cnt.value) == n_ab
        assert int(dut.inc_stray_cnt.value) == 0
    if bc:
        n_st, n_lines, n_ok, n_fail = check_block(ag)
        dut._log.info(f"{name}: {n_st} status buffers checked ({n_ok} Collectives completed, {n_fail} refused, "
                      f"failed or terminated), {n_lines} output lines checked")
        assert (int(dut.bc_coll_cnt.value), int(dut.bc_fail_cnt.value)) == (n_ok, n_fail), \
            f"switch counts {int(dut.bc_coll_cnt.value)} / {int(dut.bc_fail_cnt.value)}"
        assert int(dut.bc_stray_cnt.value) == 0
    assert int(dut.sw_tl_err.value) == 0, "switch tl_err"
    for s in pl.sides:
        for p in range(NP):
            assert ev[(s, p)][3:] == [0] * 5, f"{s}{p}: DL error events {ev[(s, p)]}"
            assert pl.resets[(s, p)] == 0, f"{s}{p}: link went down"
    for a in ag:
        assert int(getattr(dut, f"{a.s}_upli_err").value) == 0, f"{a.s}: upli_err"
        assert int(getattr(dut, f"{a.s}_tl_err").value) == 0, f"{a.s}: tl_err"
        st = getattr(dut, f"u_{a.s}")
        for ch, (pool, vc) in CAPS_STATION.items():
            t = a.tx[f"o_{ch}" if ch in ("req", "orig") else f"c_{ch}"]
            for p in range(NP):
                assert t.cnt[p] == [vc] * 4 + [pool], f"{a.s} {ch} port {p}: agent holds {t.cnt[p]}"
        senders = {"c_req": st.u_out_req.u_cs_req, "c_orig": st.u_out_req.u_cs_orig,
                   "o_rd": st.u_out_rsp.u_cs_rd, "o_wr": st.u_out_rsp.u_cs_wr}
        for ch, snd in senders.items():
            pool_c, vc_c = int(snd.pool_cnt.value), int(snd.vc_cnt.value)
            assert a.rx[ch].idle()
            for p in range(NP):
                got = [field(vc_c, 4 * p + v, 8) for v in range(4)] + [field(pool_c, p, 8)]
                assert got == a.rx[ch].cap, f"{a.s} station {ch} port {p}: holds {got}, released {a.rx[ch].cap}"


@cocotb.test()
async def clean(dut):
    """All-to-all random reads and writes through the switch, error-free links."""
    await run(dut, "clean", 40, PlCfg())


@cocotb.test()
async def hotspot(dut):
    """Every accelerator sends only to accelerator 2: one egress per plane takes all the requests (arbitration
    fairness, packet locking, TL credit back-pressure through the switch), all responses leave it."""
    await run(dut, "hotspot", 40, PlCfg(), dst=[IDS[2]])


@cocotb.test()
async def inc(dut):
    """Collective Primitives (ReadReduce with every ReduceOp/DataType and RoundMode, WriteMulticast,
    WriteFullMulticast, AtomicNRMulticast, refused ones) mixed with ordinary traffic."""
    await run(dut, "inc", 20, PlCfg(), n_inc=40)


@cocotb.test()
async def inc_lossy(dut):
    """The same over links with CRC errors, FEC failures and lost flits."""
    await run(dut, "inc_lossy", 10, PlCfg(p_bad=0.03, p_fec=0.02, p_drop=0.02, latency=4, group=2), n_inc=25)


@cocotb.test()
async def bc(dut):
    """Block Collectives (Submission Queues, BROADCAST / REDUCE / ALL-REDUCE, strided, every ReduceOp and
    RoundMode, address masking, read / write / data errors, deallocation, termination) with ordinary
    traffic."""
    await run(dut, "bc", 20, PlCfg(), bc=True, max_cycles=1500000)


@cocotb.test()
async def bc_lossy(dut):
    """The same over impaired links, with Collective Primitives mixed in."""
    await run(dut, "bc_lossy", 10, PlCfg(p_bad=0.03, p_fec=0.02, p_drop=0.02, latency=4, group=2), bc=True,
              n_inc=10, max_cycles=1500000)


@cocotb.test()
async def lossy(dut):
    """The same with CRC errors, FEC failures and lost DL flits on every link."""
    await run(dut, "lossy", 40, PlCfg(p_bad=0.03, p_fec=0.02, p_drop=0.02, latency=4, group=2))
