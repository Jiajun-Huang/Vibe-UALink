"""upli_in_chan with receive buffers that differ per port and per VC (CS 2.6): every port takes exactly its own
buffer count without overflow, keeps beat order, and gets every credit back."""
import os
import random

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink.upli.credit import POOL, parse_sv_bufs
from ualink_vip.block import BlockTest

NP = int(os.environ["NUM_PORTS"])
CAP = parse_sv_bufs(os.environ["BUFS"])
W = 64


def returns(dut):
    vld, pool, vc, num = (int(getattr(dut, f"cr_{n}").value) for n in ("vld", "pool", "vc", "num"))
    return [(p, POOL if pool >> p & 1 else vc >> 2 * p & 3, (num >> 2 * p & 3) + 1) for p in range(4) if vld >> p & 1]


async def port_bufs(dut):
    rng = random.Random(int(os.environ.get("SEED", 1)))
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("rst_n", "credit_en", "beat_vld", "beat_port", "beat_vc", "beat_pool", "beat_data", "out_ready"):
        getattr(dut, s).value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = dut.credit_en.value = 1
    have = [[0] * 5 for _ in range(4)]

    async def tick():
        await FallingEdge(dut.clk)
        for p, c, n in returns(dut):
            have[p][c] += n
        assert int(dut.err.value) == 0

    for _ in range(40):
        await tick()
    want = [CAP[p] if p < NP else [0] * 5 for p in range(4)]
    assert have == want, f"initial release {have}, buffers {want}"
    assert int(dut.cr_init_done.value) == (1 << NP) - 1

    for _ in range(4):
        # fill every buffer of every port, nothing drained
        beats = [(p, c) for p in range(NP) for c in range(5) for _ in range(CAP[p][c])]
        rng.shuffle(beats)
        q = {p: [] for p in range(NP)}
        for p, c in beats:
            d = rng.getrandbits(W)
            have[p][c] -= 1
            q[p].append(d)
            dut.beat_vld.value, dut.beat_port.value, dut.beat_data.value = 1, p, d
            dut.beat_pool.value, dut.beat_vc.value = int(c == POOL), rng.randrange(4) if c == POOL else c
            await tick()
        dut.beat_vld.value = 0
        assert have == [[0] * 5 for _ in range(4)], f"credits left or returned early: {have}"
        # drain at random; a port returns only its own credits
        for _ in range(600):
            v, d = int(dut.out_valid.value), int(dut.out_data.value)
            rdy = rng.getrandbits(NP)
            for p in range(NP):
                assert bool(v >> p & 1) == bool(q[p]), f"port {p}: {len(q[p])} beats left"
                if v & rdy & (1 << p):
                    assert d >> (W * p) & ((1 << W) - 1) == q[p].pop(0), f"port {p}: wrong beat"
            dut.out_ready.value = rdy
            await tick()
            if not any(q.values()):
                break
        dut.out_ready.value = 0
        for _ in range(30):
            await tick()
        assert have == want, f"after draining: {have}, buffers {want}"


@pyuvm.test()
class UpliInChanPortBufsTest(BlockTest):
    BODY = staticmethod(port_bufs)
