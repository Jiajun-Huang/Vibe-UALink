"""cocotb tests for rtl/tl/tl_tx.sv against the M2/M4 Python model.

test_tx_vs_model: batches are preloaded with flit_ready low (tl_tx decides nothing
  while the DL holds it off), then drained; every flit must equal the model's
  TxSequencer(M4Packer) output, bit for bit including M0/M1.
test_tx_streaming: inputs and flit_ready toggle randomly; the flit stream must decode
  (RxDecoder, rate limits checked) back to the same requests and responses, in order
  per stream.
"""
import os
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from tl_stim import bits, drive_stream, rand_rdrsp, rand_req, rand_wrrsp
from ualink.tl import Flit, RxDecoder, TxSequencer
from ualink.tl.m4 import M4Packer, rdrsp_to_tl, req_to_tl, tl_to_upli_req, tl_to_upli_rsp, wrrsp_to_tl

SEED = int(os.environ.get("SEED", "1"))


async def reset(dut):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "flit_ready"):
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


def gen_batch(rng, nreq, nrd, nwr):
    reqs = [rand_req(rng) for _ in range(nreq)]
    rds = [rand_rdrsp(rng) for _ in range(nrd)]
    wrs = [rand_wrrsp(rng) for _ in range(nwr)]
    return reqs, rds, wrs


def start_drivers(dut, reqs, rds, wrs, rng=None, gap_p=0.0):
    return [
        cocotb.start_soon(drive_stream(dut.clk, dut.req_valid, dut.req_ready, dut.req,
                                       [r.hdr.pack() for r in reqs], rng, gap_p)),
        cocotb.start_soon(drive_stream(dut.clk, dut.orig_valid, dut.orig_ready, dut.orig,
                                       [b.pack() for r in reqs for b in r.beats], rng, gap_p)),
        cocotb.start_soon(drive_stream(dut.clk, dut.rdrsp_valid, dut.rdrsp_ready, dut.rdrsp,
                                       [b.pack() for r in rds for b in r], rng, gap_p)),
        cocotb.start_soon(drive_stream(dut.clk, dut.wrrsp_valid, dut.wrrsp_ready, dut.wrrsp,
                                       [w.pack() for w in wrs], rng, gap_p)),
    ]


class FlitMonitor:
    """Drives flit_ready (randomly when ready_p < 1) and collects accepted flits."""

    def __init__(self, dut, rng, ready_p=1.0):
        self.dut, self.rng, self.ready_p = dut, rng, ready_p
        self.flits: list[Flit] = []
        self.enabled = False
        self.idle = 0
        cocotb.start_soon(self._run())

    async def _run(self):
        dut = self.dut
        while True:
            await FallingEdge(dut.clk)
            rdy = self.enabled and self.rng.random() < self.ready_p
            dut.flit_ready.value = int(rdy)
            if rdy and bits(dut.flit_valid):
                self.flits.append(Flit(bits(dut.flit), bool(bits(dut.flit_m0)), bool(bits(dut.flit_m1))))
                self.idle = 0
            else:
                self.idle += 1

    async def wait_quiet(self, cycles=40, limit=20000):
        for _ in range(limit):
            await FallingEdge(self.dut.clk)
            if self.idle >= cycles:
                return
        raise AssertionError("flit stream never went quiet")


def show(f: Flit) -> str:
    return f"m0={int(f.m0)} m1={int(f.m1)} lo={f.lower:064x}\n          up={f.upper:064x}"


@cocotb.test()
async def test_tx_vs_model(dut):
    rng = random.Random(SEED)
    await reset(dut)
    mon = FlitMonitor(dut, rng, ready_p=0.7)
    packer = M4Packer()
    seq = TxSequencer(packer)
    rx = RxDecoder()
    total = 0
    for batch in range(40):
        reqs, rds, wrs = gen_batch(rng, rng.randint(0, 10), rng.randint(0, 8), rng.randint(0, 8))
        mon.enabled = False
        await FallingEdge(dut.clk)
        for d in start_drivers(dut, reqs, rds, wrs):
            await d
        for r in reqs:
            packer.push_req(req_to_tl(r.hdr, r.beats))
        for r in rds:
            packer.push_rsp(rdrsp_to_tl(r))
        for w in wrs:
            packer.push_rsp(wrrsp_to_tl(w))
        exp = seq.run()
        mon.flits.clear()
        mon.idle = 0
        mon.enabled = True
        await mon.wait_quiet()
        got = list(mon.flits)
        for i, (g, e) in enumerate(zip(got, exp)):
            assert g == e, f"batch {batch} flit {i} ({e.labels}):\n  rtl   {show(g)}\n  model {show(e)}"
        assert len(got) == len(exp), f"batch {batch}: {len(got)} flits from RTL, {len(exp)} from the model"
        rx.feed(got)
        total += len(got)
    assert rx.drained()
    dut._log.info(f"{total} flits matched the model; {len(rx.reqs)} requests, {len(rx.rsps)} responses")


@cocotb.test()
async def test_tx_streaming(dut):
    rng = random.Random(SEED + 100)
    await reset(dut)
    mon = FlitMonitor(dut, rng, ready_p=0.6)
    mon.enabled = True
    reqs, rds, wrs = gen_batch(rng, 300, 200, 200)
    for d in start_drivers(dut, reqs, rds, wrs, rng, gap_p=0.3):
        await d
    await mon.wait_quiet()
    rx = RxDecoder()
    rx.feed(mon.flits)
    assert rx.drained()
    exp_req = [tl_to_upli_req(req_to_tl(r.hdr, r.beats)) for r in reqs]
    got_req = [tl_to_upli_req(r) for r in rx.reqs]
    assert got_req == exp_req
    rd_got = [tl_to_upli_rsp(r) for r in rx.rsps if r.is_read]
    wr_got = [tl_to_upli_rsp(r) for r in rx.rsps if not r.is_read]
    assert rd_got == [tl_to_upli_rsp(rdrsp_to_tl(r)) for r in rds]
    assert wr_got == [tl_to_upli_rsp(wrrsp_to_tl(w)) for w in wrs]
    dut._log.info(f"{len(mon.flits)} flits, {len(reqs)} requests, {len(rds) + len(wrs)} responses")
