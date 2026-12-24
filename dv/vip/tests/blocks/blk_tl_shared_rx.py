"""Shared Data Buffer mode, receive side (CS 5.8): the advertised pool data credits must fit as either kind."""
import os
import random

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink._gen import ReqCmd, TlMsg, UpliOrigdata, UpliRdrsp, UpliReq
from ualink.tl import AddrCache, Flit, PackerConfig, RxDecoder, TlTxPacker, TxCredits, TxSequencer
from ualink.tl.upli import rdrsp_to_tl, req_to_tl
from ualink_vip.block import BlockTest
from ualink_vip.tlflit.stim import ALL_BE, bits

SEED = int(os.environ.get("SEED", "1"))
ROWS = 16


async def start(dut, zero):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in zero:
        getattr(dut, s).value = 0


async def reset(dut):
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


async def shared_buffer_rx(dut, chk, writes=False):
    """CS 5.8: in Shared Data Buffer mode the Pool Credits issued for Request Data may be used for Response Data. A
    TL that advertises the mode must hold that much of either kind."""
    await start(dut, ("tx_req_valid", "tx_orig_valid", "tx_rdrsp_valid", "tx_wrrsp_valid", "rx_req_ready",
                      "rx_orig_ready", "rx_rdrsp_ready", "rx_wrrsp_ready", "tx_flit_ready", "rx_flit_valid"))
    await reset(dut)
    dut.tx_flit_ready.value = 1
    rx = RxDecoder(cache=AddrCache(rows=ROWS))
    for _ in range(40):
        await FallingEdge(dut.clk)
        if bits(dut.tx_flit_valid):
            rx.push(Flit(bits(dut.tx_flit), bool(bits(dut.tx_flit_m0)), bool(bits(dut.tx_flit_m1))))
    init = [m for _, m in rx.messages if m.mtype == TlMsg.INIT_CREDIT_DONE]
    assert len(init) == 1 and init[0].payload & 1, "Shared Data Buffer mode not advertised"
    cr = {c: sum(x.count for x in rx.credits if x.cls == c) for c in ("req_cmd", "rsp_cmd", "req_data", "rsp_data")}
    cmd, data = ("req_cmd", "req_data") if writes else ("rsp_cmd", "rsp_data")
    tx_cr = TxCredits()
    tx_cr.grant(cmd, None, cr[cmd])
    tx_cr.grant(data, None, cr["rsp_data"] + cr["req_data"])
    n = min(cr[cmd], (cr["rsp_data"] + cr["req_data"]) // 4)
    p = TlTxPacker(PackerConfig(), AddrCache(rows=ROWS), tx_cr)
    rng = random.Random(SEED)
    sent = []
    for t in range(n):
        if writes:
            hdr = UpliReq(port_id=0, asi=0, auth_tag=0, src_phys_acc_id=1, dst_phys_acc_id=5, tag=t, num_beats=3,
                          addr=0x7_0000_0000 + 256 * t, cmd=int(ReqCmd.WRITE_FULL), len=63, attr=0, meta_data=0, vc=0,
                          pool=0)
            beats = [UpliOrigdata(port_id=0, data=rng.getrandbits(512), byte_en=ALL_BE, offset=i, last=int(i == 3),
                                  error=0, vc=0, pool=0) for i in range(4)]
            sent += [b.data for b in beats]
            p.push_req(req_to_tl(hdr, beats))
            continue
        beats = [UpliRdrsp(port_id=0, auth_tag=0, src_phys_acc_id=0, dst_phys_acc_id=1, tag=t, status=0, rsp_type=0,
                           vc=0, pool=0, num_beats=3, data=rng.getrandbits(512), offset=i, last=int(i == 3),
                           data_error=0) for i in range(4)]
        sent += [b.data for b in beats]
        p.push_rsp(rdrsp_to_tl(beats))
    for f in TxSequencer(p).run():                                   # the UPLI side is busy meanwhile
        dut.rx_flit_valid.value = 1
        dut.rx_flit.value = f.raw
        dut.rx_flit_m0.value, dut.rx_flit_m1.value = int(f.m0), int(f.m1)
        await FallingEdge(dut.clk)
    dut.rx_flit_valid.value = 0
    await ClockCycles(dut.clk, 6)
    got = []
    for _ in range(len(sent) + 40):
        await FallingEdge(dut.clk)
        dut.rx_rdrsp_ready.value = dut.rx_orig_ready.value = dut.rx_req_ready.value = 1
        if writes and bits(dut.rx_orig_valid):
            got.append(UpliOrigdata.unpack(bits(dut.rx_orig)).data)
        if not writes and bits(dut.rx_rdrsp_valid):
            got.append(UpliRdrsp.unpack(bits(dut.rx_rdrsp)).data)
    what = "write requests" if writes else "read responses"
    good = sum(a == b for a, b in zip(got, sent))
    dut._log.info(f"credits {cr}; {n} {what}, {len(sent)} beats sent, {len(got)} out, {good} correct, "
                  f"err {bits(dut.err):#x}")
    if got != sent or bits(dut.err):
        chk.fail("TL-SHARED-1", f"advertised data credits {cr['req_data']} + {cr['rsp_data']}, all used for "
                 f"{what}: {len(sent)} beats sent, {good} correct ones forwarded, err {bits(dut.err):#x}")


@pyuvm.test()
class SharedBufferRxTest(BlockTest):
    BODY = staticmethod(shared_buffer_rx)


async def shared_buffer_rx_writes(dut, chk):
    await shared_buffer_rx(dut, chk, writes=True)


@pyuvm.test()
class SharedBufferRxWritesTest(BlockTest):
    BODY = staticmethod(shared_buffer_rx_writes)
