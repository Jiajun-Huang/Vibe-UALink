"""Start of a TL link (CS 5.8): all initial credits, then Initial Credit Release Complete, then items.

"When the initial issuance of the Credits has been completed, an Initial Credit Release Complete TL Message Half-Flit
[...] shall be issued by the TL." "Once the initial Credits are completely issued, the TL may start issuing Requests,
Responses, or Data."

InitOrderTest    tl_tx alone, for a receiver of 32 Requests and Responses: at most 7 CMD credits fit in a Flow Control
                 Field, so the release takes 5 half-flits. The peer's credits are there from the start and Requests wait.
                 Response credits freed later (one every FREED cycles, 0: none) are not initial credits and must
                 not put the message off.
"""
import os

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink._gen import ReqCmd, TlMsg, UpliOrigdata, UpliReq
from ualink.tl import AddrCache, Flit, RxDecoder
from ualink_vip.block import BlockTest
from ualink_vip.tlflit.stim import ALL_BE, bits, drive_stream

FREED = int(os.environ.get("FREED", "0"))
N = 400


async def init_order(dut, chk):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "fc_add", "cr_ret", "peer_shared_data"):
        getattr(dut, s).value = 0
    dut.flit_ready.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    reqs = [UpliReq(port_id=0, asi=0, auth_tag=0, src_phys_acc_id=1, dst_phys_acc_id=5, tag=t, num_beats=0,
                    addr=0x7_0000_0000 + 64 * t, cmd=int(ReqCmd.WRITE_FULL), len=15, attr=0, meta_data=0, vc=0,
                    pool=0).pack() for t in range(N)]
    data = [UpliOrigdata(port_id=0, data=t + 1, byte_en=ALL_BE, offset=0, last=1, error=0, vc=0, pool=0).pack()
            for t in range(N)]
    cocotb.start_soon(drive_stream(dut.clk, dut.req_valid, dut.req_ready, dut.req, reqs))
    cocotb.start_soon(drive_stream(dut.clk, dut.orig_valid, dut.orig_ready, dut.orig, data))
    rx = RxDecoder(cache=AddrCache(rows=16))
    grant = sum(((7 if c < 2 else 31) << (c * 25)) for c in range(4))         # pool credits: never short
    dut.flit_ready.value = 1
    flits = freed = 0
    first = done = None
    for cyc in range(40 * N):
        await FallingEdge(dut.clk)
        if bits(dut.flit_valid):
            rx.push(Flit(bits(dut.flit), bool(bits(dut.flit_m0)), bool(bits(dut.flit_m1))))
            flits += 1
        dut.fc_add.value = grant if cyc % 8 == 0 else 0
        free = FREED and flits > 4 and cyc % FREED == 0 and len(rx.reqs) < N
        dut.cr_ret.value = 1 << (5 * 2) if free else 0                        # Response CMD, pool
        freed += bool(free)
        if first is None and rx.reqs:
            first = flits
        if done is None and any(int(m.mtype) == int(TlMsg.INIT_CREDIT_DONE) for _, m in rx.messages):
            done, before = flits, len(rx.reqs)
        if done and len(rx.reqs) == N:
            break
    assert done and len(rx.reqs) == N, f"message in flit {done}, {len(rx.reqs)} of {N} Requests sent"
    dut._log.info(f"first Request in flit {first}, Initial Credit Release Complete in flit {done}, after {before} "
                  f"Requests; {freed} credits freed meanwhile")
    if before:
        chk.fail("TL-INIT-1", f"{before} of {N} Requests went out before Initial Credit Release Complete (flit {done})")


@pyuvm.test()
class InitOrderTest(BlockTest):
    BODY = staticmethod(init_order)
