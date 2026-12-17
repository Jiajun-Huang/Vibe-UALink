"""cocotb tests for rtl/tl/tl_rx.sv.

test_rx_vs_model: flits come from the general M2 packer (several requests per control
  HF, responses at any sector, FC fields, inserted TL messages, poison, swaps). The
  UPLI beats tl_rx produces must equal the Python RxDecoder's decode of the same flits.
test_rx_errors: illegal streams set the matching sticky error flag.
"""
import os
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from tl_stim import bits, rand_rdrsp, rand_req, rand_wrrsp
from ualink._gen import TlMsg
from ualink.tl import ControlHF, Flit, PackerConfig, RxDecoder, TlMessage, TlTxPacker, TxSequencer
from ualink.tl.halfflit import POISON_MSG
from ualink.tl.m4 import rdrsp_to_tl, req_to_tl, tl_to_upli_req, tl_to_upli_rsp, wrrsp_to_tl

SEED = int(os.environ.get("SEED", "1"))

ERR_NOP, ERR_FTYPE, ERR_CMP, ERR_POISON_CTRL, ERR_SWAP_MSG, ERR_RATE, ERR_POISON, ERR_CMD = range(8)
OUTS = ("req", "orig", "rdrsp", "wrrsp")


async def reset(dut, start_clock=True):
    if start_clock:  # once per test: cocotb stops a test's coroutines when it ends
        cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    dut.flit_valid.value = 0
    for o in OUTS:
        getattr(dut, f"{o}_ready").value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


class Sink:
    """Collects tl_rx outputs; each output's ready toggles randomly."""

    def __init__(self, dut, rng, ready_p=0.7):
        self.dut, self.rng, self.ready_p = dut, rng, ready_p
        self.got = {o: [] for o in OUTS}
        self.msgs: list[int] = []
        cocotb.start_soon(self._run())

    async def _run(self):
        dut = self.dut
        while True:
            await FallingEdge(dut.clk)
            if bits(dut.msg_valid):
                self.msgs.append(bits(dut.msg_hf))
            for o in OUTS:
                rdy = self.rng.random() < self.ready_p
                getattr(dut, f"{o}_ready").value = int(rdy)
                if rdy and bits(getattr(dut, f"{o}_valid")):
                    self.got[o].append(bits(getattr(dut, o)))


async def send_flits(dut, flits, rng=None, gap_p=0.0):
    i = 0
    while i < len(flits):
        await FallingEdge(dut.clk)
        if rng is not None and rng.random() < gap_p:
            dut.flit_valid.value = 0
            continue
        f = flits[i]
        dut.flit_valid.value = 1
        dut.flit.value = f.raw
        dut.flit_m0.value = int(f.m0)
        dut.flit_m1.value = int(f.m1)
        if bits(dut.flit_ready):
            i += 1
    await FallingEdge(dut.clk)
    dut.flit_valid.value = 0


async def drain(dut, cycles=200):
    await ClockCycles(dut.clk, cycles)


def expected_upli(rx: RxDecoder):
    exp = {o: [] for o in OUTS}
    for r in rx.reqs:
        hdr, beats = tl_to_upli_req(r)
        exp["req"].append(hdr.pack())
        exp["orig"] += [b.pack() for b in beats]
    for r in rx.rsps:
        u = tl_to_upli_rsp(r)
        if r.is_read:
            exp["rdrsp"] += [b.pack() for b in u]
        else:
            exp["wrrsp"].append(u.pack())
    return exp


@cocotb.test()
async def test_rx_vs_model(dut):
    rng = random.Random(SEED + 7)
    await reset(dut)
    sink = Sink(dut, rng)
    packer = TlTxPacker(PackerConfig(use_addr_cache=False, compress_rsp=False))
    reqs = [rand_req(rng) for _ in range(250)]
    rsps = [("rd", rand_rdrsp(rng)) for _ in range(150)] + [("wr", rand_wrrsp(rng)) for _ in range(150)]
    rng.shuffle(rsps)
    for r in reqs:
        packer.push_req(req_to_tl(r.hdr, r.beats))
    for kind, r in rsps:
        packer.push_rsp(rdrsp_to_tl(r) if kind == "rd" else wrrsp_to_tl(r))
    for _ in range(60):  # credit returns become FC fields (tl_rx parses and ignores them in M4)
        cls = rng.choice(["req_cmd", "rsp_cmd", "req_data", "rsp_data"])
        packer.credits.add(cls, rng.choice([None, 0, 1, 2, 3]), rng.randint(1, 4))
    msgs = {i: TlMessage(rng.choice([TlMsg.NOP, TlMsg.INIT_CREDIT_DONE]), rng.getrandbits(248))
            for i in rng.sample(range(2, 1200), 40)}
    seq = TxSequencer(packer, messages=msgs)
    flits = seq.run()
    rx = RxDecoder().feed(flits)
    assert rx.drained()
    exp = expected_upli(rx)
    assert len(exp["req"]) == len(reqs) and len(exp["wrrsp"]) == 150

    await send_flits(dut, flits, rng, gap_p=0.2)
    await drain(dut)
    assert bits(dut.err) == 0, f"err = {bits(dut.err):#04x}"
    for o in OUTS:
        g, e = sink.got[o], exp[o]
        for i, (a, b) in enumerate(zip(g, e)):
            assert a == b, f"{o} #{i}: rtl {a:#x}\n  model {b:#x}"
        assert len(g) == len(e), f"{o}: {len(g)} from RTL, {len(e)} expected"
    assert sink.msgs == [m.pack() for _, m in rx.messages]
    n_poison = sum(f.m0 + f.m1 for f in flits) - len(rx.messages)
    dut._log.info(f"{len(flits)} flits -> {len(exp['req'])} req, {len(exp['orig'])} OrigData, "
                  f"{len(exp['rdrsp'])} RdRsp beats, {len(exp['wrrsp'])} WrRsp, {len(sink.msgs)} messages, "
                  f"{n_poison} poisoned HFs")


# ----------------------------------------------------------------------------- negative tests
def _ctrl(*fields: tuple[int, int]) -> int:
    """Control HF from (start sector, packed field) pairs."""
    raw = 0
    for start, f in fields:
        raw |= f << (32 * start)
    return raw


def _read_field(rng):
    while True:
        r = rand_req(rng, poison_p=0)
        if not r.beats:
            return req_to_tl(r.hdr, r.beats).to_unc_field().pack()


async def expect_err(dut, flits, bit, name):
    await reset(dut, start_clock=False)
    await send_flits(dut, flits)
    await drain(dut, 30)
    err = bits(dut.err)
    assert err == 1 << bit, f"{name}: err = {err:#04x}, only bit {bit} expected"
    dut._log.info(f"{name}: err = {err:#04x}")


@cocotb.test()
async def test_rx_errors(dut):
    rng = random.Random(SEED + 9)
    await reset(dut)
    Sink(dut, random.Random(0), ready_p=1.0)
    rd = _read_field(rng)
    await expect_err(dut, [Flit.of(_ctrl((4, rd)), rng.getrandbits(256))], ERR_NOP, "upper HF not a NOP")
    await expect_err(dut, [Flit.of(0xF << 252, 0)], ERR_FTYPE, "illegal FTYPE")
    await expect_err(dut, [Flit.of(_ctrl((3, rd)) & ((1 << 256) - 1), 0)], ERR_FTYPE, "misaligned request")
    await expect_err(dut, [Flit.of(_ctrl((0, (0x3 << 60) | 1)), 0)], ERR_CMP, "compressed request")
    await expect_err(dut, [Flit.of(POISON_MSG.pack(), 0, m0=True)], ERR_POISON_CTRL, "poison in control slot")
    await expect_err(dut, [Flit.of(_ctrl((0, rd), (4, rd)), 0)] * 4, ERR_RATE, "request rate limit")
    # a 1-beat read response, its final data HF swapped, displaced by a message
    rsp = rdrsp_to_tl(rand_rdrsp(random.Random(3), poison_p=0)[:1])
    rsp.numbeats, rsp.single, rsp.offset, rsp.last, rsp.data = 0, False, 0, 1, [5]
    first = Flit.of(_ctrl((0, rsp.to_unc_field().pack())), 5)
    swapped = Flit.of(0, TlMessage(TlMsg.NOP).pack(), m1=True)
    await expect_err(dut, [first, swapped], ERR_SWAP_MSG, "message in the swap position")
    # a beat poisoned in one half only
    await expect_err(dut, [first, Flit.of(0, POISON_MSG.pack(), m1=True), Flit.of(0, 0)], ERR_POISON,
                     "half-poisoned beat")
