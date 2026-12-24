"""Credit returns of one VC must not wait for the other VCs (CS 2.7.8, 5.8, 9.5).

tl_tx alone, sending 64-byte Writes to scattered addresses and some Write Responses. The peer uses every Response CMD credit it gets back, on the
pool and on the four VCs alike, and the local Rx frees it a few cycles later. Every Half-Flit has sectors left for Flow
Control Fields, but fewer than there are kinds of credits to return.
"""
import os
import random

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink._gen import ReqCmd, UpliOrigdata, UpliReq, UpliWrrsp
from ualink.tl import AddrCache, Flit, RxDecoder
from ualink_vip.block import BlockTest
from ualink_vip.tlflit.stim import ALL_BE, bits, drive_stream

LIMIT = 100            # flits a freed credit may wait
FLITS = int(os.environ.get("FLITS", "600"))
KEYS = [None, 0, 1, 2, 3]
DELAY = 6              # cycles from a credit's return to the peer using it and the local Rx freeing it again


async def fc_vc(dut, chk):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "fc_add", "cr_ret", "peer_shared_data"):
        getattr(dut, s).value = 0
    dut.flit_ready.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    rng = random.Random(1)
    n = 4 * FLITS
    reqs = [UpliReq(port_id=0, asi=0, auth_tag=0, src_phys_acc_id=1, dst_phys_acc_id=5, tag=t % 2048, num_beats=0,
                    addr=rng.getrandbits(40) << 8, cmd=int(ReqCmd.WRITE_FULL), len=15, attr=0, meta_data=0, vc=t % 4,
                    pool=0).pack() for t in range(n)]
    data = [UpliOrigdata(port_id=0, data=rng.getrandbits(512), byte_en=ALL_BE, offset=0, last=1, error=0, vc=t % 4,
                         pool=0).pack() for t in range(n)]
    rsps = [UpliWrrsp(tag=t % 2048, vc=t % 4).pack() for t in range(n)]
    cocotb.start_soon(drive_stream(dut.clk, dut.req_valid, dut.req_ready, dut.req, reqs))
    cocotb.start_soon(drive_stream(dut.clk, dut.wrrsp_valid, dut.wrrsp_ready, dut.wrrsp, rsps, rng,
                                   gap_p=0.6))
    cocotb.start_soon(drive_stream(dut.clk, dut.orig_valid, dut.orig_ready, dut.orig, data))
    rx = RxDecoder(cache=AddrCache(rows=16))
    grant = sum(((7 if c < 2 else 31) << (c * 25)) for c in range(4))     # pool credits: never short
    dut.flit_ready.value = 1
    flits = cyc = seen = 0
    free = {k: 16 for k in KEYS}                 # credits to free: the peer used 16 of each kind
    later = []                                   # (cycle, key, count)
    owed = {k: 0 for k in KEYS}
    since = {k: 0 for k in KEYS}                 # flits when the key was last served, or had nothing owed
    worst = {k: 0 for k in KEYS}
    total = {k: 0 for k in KEYS}
    owed[None] = None                            # the pool also carries the initial credits: owed is not tracked
    while flits < FLITS:
        await FallingEdge(dut.clk)
        cyc += 1
        dut.fc_add.value = grant if cyc % 8 == 0 else 0
        if bits(dut.flit_valid):
            rx.push(Flit(bits(dut.flit), bool(bits(dut.flit_m0)), bool(bits(dut.flit_m1))))
            flits += 1
        for c in rx.credits[seen:]:
            if c.cls == "rsp_cmd":
                total[c.vc] += c.count
                since[c.vc] = flits
                later.append((cyc + DELAY, c.vc, c.count))
                if c.vc is not None:
                    owed[c.vc] -= c.count
        seen = len(rx.credits)
        for x in [x for x in later if x[0] <= cyc]:
            later.remove(x)
            free[x[1]] += x[2]
        ret = 0
        for i, k in enumerate(KEYS):
            if k is not None and owed[k] == 0:
                since[k] = flits
            worst[k] = max(worst[k], flits - since[k])
            m = min(free[k], 1)                      # one Response of each kind leaves the Rx per cycle
            free[k] -= m
            ret |= m << (2 * (5 + i))            # Response CMD is class 1 of cr_ret[class][key]
            if k is not None:
                owed[k] += m
        dut.cr_ret.value = ret
    name = {None: "pool", **{v: f"VC{v}" for v in range(4)}}
    dut._log.info(f"{flits} flits, {len(rx.reqs)} requests; Response CMD credits returned: "
                  + ", ".join(f"{name[k]} {total[k]}" for k in KEYS) + "; longest wait in flits: "
                  + ", ".join(f"{name[k]} {worst[k]}" for k in KEYS))
    late = [f"{name[k]} waited {worst[k]} flits" for k in KEYS if worst[k] > LIMIT]
    if late:
        chk.fail("TL-FC-2", f"Response credits held back while other kinds were returned: {', '.join(late)}")


@pyuvm.test()
class FcVcTest(BlockTest):
    BODY = staticmethod(fc_vc)
