"""Credit returns must leave while requests are sent (CS 2.7.8, 5.8, 9.5).

"Write Response beats and Read Response/Data beats shall not be blocked from making progress in returning to the
Originator" (2.7.8), and arbitration for TL sectors is starvation-free (9.5). The peer can only send responses
while it gets Response credits back, so a TL that streams requests must still send Flow Control Fields.

FcStarveTest     tl_tx alone: a stream of 64-byte WriteFulls, one Response CMD credit to return near its start.
"""
import os
import random

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink._gen import ReqCmd, UpliOrigdata, UpliReq
from ualink.tl import AddrCache, Flit, RxDecoder
from ualink_vip.block import BlockTest
from ualink_vip.tlflit.stim import ALL_BE, bits, drive_stream

LIMIT = 100            # flits a returned credit may wait: 20 times the four data flits between two control half-flits
SIZES = [int(x) for x in os.environ.get("SIZES", "200,800").split(",")]


async def fc_starve(dut, chk):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for n in SIZES:
        for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "fc_add", "cr_ret", "peer_shared_data"):
            getattr(dut, s).value = 0
        dut.flit_ready.value = 0
        dut.rst_n.value = 0
        await ClockCycles(dut.clk, 3)
        await FallingEdge(dut.clk)
        dut.rst_n.value = 1
        rng = random.Random(n)
        reqs = [UpliReq(port_id=0, asi=0, auth_tag=0, src_phys_acc_id=1, dst_phys_acc_id=5, tag=t, num_beats=0,
                        addr=0x7_0000_0000 + 64 * t, cmd=int(ReqCmd.WRITE_FULL), len=15, attr=0, meta_data=0, vc=0,
                        pool=0).pack() for t in range(n)]
        data = [UpliOrigdata(port_id=0, data=rng.getrandbits(512), byte_en=ALL_BE, offset=0, last=1, error=0, vc=0,
                             pool=0).pack() for _ in range(n)]
        cocotb.start_soon(drive_stream(dut.clk, dut.req_valid, dut.req_ready, dut.req, reqs))
        cocotb.start_soon(drive_stream(dut.clk, dut.orig_valid, dut.orig_ready, dut.orig, data))
        rx = RxDecoder(cache=AddrCache(rows=16))
        grant = sum(((7 if c < 2 else 31) << (c * 25)) for c in range(4))     # pool credits: never short
        dut.flit_ready.value = 1
        flits = 0
        given = sent = None
        init = 0
        for cyc in range(20 * n):
            await FallingEdge(dut.clk)
            dut.fc_add.value = grant if cyc % 8 == 0 else 0
            dut.cr_ret.value = 0
            if bits(dut.flit_valid):
                rx.push(Flit(bits(dut.flit), bool(bits(dut.flit_m0)), bool(bits(dut.flit_m1))))
                flits += 1
            got = sum(c.count for c in rx.credits if c.cls == "rsp_cmd")
            if given is None and len(rx.reqs) >= 40:              # the stream is running: a response was consumed
                dut.cr_ret.value = 1 << (5 * 2)                   # Response CMD, pool
                given, init = flits, got
            elif given is not None and sent is None and got > init:
                sent, at = flits, len(rx.reqs)
            if sent is not None and len(rx.reqs) == n:
                break
        assert sent is not None, "the credit was never returned"
        dut._log.info(f"stream of {n} writes: credit freed after {given} flits, returned after {sent}: waited "
                      f"{sent - given} flits, until request {at} of {n}")
        if sent - given > LIMIT:
            chk.fail("TL-FC-2", f"a Response credit waited {sent - given} flits, until request {at} of {n} was sent")


@pyuvm.test()
class FcStarveTest(BlockTest):
    BODY = staticmethod(fc_starve)
