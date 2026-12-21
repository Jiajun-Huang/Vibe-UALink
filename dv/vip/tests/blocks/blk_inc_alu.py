"""inc_pkg::inc_alu (RTL) against the Python INC model, bit for bit.

For every legal ReduceOp/DataType and RoundMode: random element sequences over 2-6 Ranks, folded through the
RTL lane function (INIT, STEP per Rank, FINAL) and through ualink.inc.reduce.reduce_elems. Inputs are biased
to special values: subnormals, the overflow boundary, NaNs (quiet and signalling), infinities, signed zeros.
"""
import os
import random

import cocotb
import pyuvm
from cocotb.triggers import Timer

from ualink.inc.fp import FORMATS
from ualink.inc.reduce import ROUND_MODES, STEP_FINAL, decode_ropdt, legal, rand8, reduce_elems

SEED = int(os.environ.get("SEED", "1"))
N_PER = int(os.environ.get("INC_VECTORS", "300"))


def rnd_elem(rng, op):
    n = 8 * op.isz
    if op.fin is None or rng.random() < 0.2:
        c = rng.random()
        if c < 0.2:
            return rng.choice([0, (1 << n) - 1, 1 << (n - 1), (1 << (n - 1)) - 1])
        return rng.getrandbits(n)
    f = op.fin
    s = rng.getrandbits(1)
    top = (1 << f.ebits) - 1
    c = rng.random()
    if c < 0.12:
        e = 0
    elif c < 0.2:
        e = top
    elif c < 0.35:
        e = rng.choice([top - 1, top - 2])
    elif c < 0.5:
        e = rng.choice([1, 2, f.bias - 1, f.bias, f.bias + 1])
    else:
        e = rng.randrange(top + 1)
    m = rng.getrandbits(f.mbits) if rng.random() < 0.8 else rng.choice([0, 1, (1 << f.mbits) - 1])
    return (s << (f.width - 1)) | (e << f.mbits) | m


async def alu(dut, fn, a, x, r8):
    dut.fn.value = fn
    dut.a.value = a
    dut.x.value = x
    dut.r8.value = r8
    await Timer(1, "ns")
    return int(dut.y.value)


async def every_op_and_mode(dut):
    rng = random.Random(SEED)
    checked = 0
    for code in range(128):
        op = decode_ropdt(code)
        for rm in range(8):
            dut.ropdt.value = code
            dut.rm.value = rm
            await Timer(1, "ns")
            assert int(dut.legal.value) == int(legal(code, rm)), f"legal({code:#x}, {rm})"
            if not legal(code, rm):
                continue
            assert (int(dut.isz.value), int(dut.osz.value)) == (op.isz, op.osz), f"sizes of {code:#x}"
            for _ in range(N_PER if rm in (0, 7) else N_PER // 3):
                ranks = rng.randint(2, 6)
                xs = [rnd_elem(rng, op) for _ in range(ranks)]
                seed, elem = rng.getrandbits(8), rng.getrandbits(8)
                want = reduce_elems(op, xs, rm, seed, elem)
                acc = await alu(dut, 0, 0, xs[0], 0)
                for i, x in enumerate(xs[1:], start=1):
                    acc = await alu(dut, 1, acc, x, rand8(seed, elem, i))
                got = await alu(dut, 2, acc, 0, rand8(seed, elem, STEP_FINAL))
                assert got == want, (f"ROPDT {code:#04x} RoundMode {rm} seed {seed} elem {elem}: "
                                     f"inputs {[hex(x) for x in xs]} -> RTL {got:#x}, model {want:#x}")
                checked += 1
    dut._log.info(f"{checked} reductions bit-exact against the model")


# ---------------------------------------------------------------------- pyuvm tests
from ualink_vip.block import BlockTest  # noqa: E402


@pyuvm.test()
class EveryOpAndModeTest(BlockTest):
    BODY = staticmethod(every_op_and_mode)
