"""Sequences for the UPLI Originator driver.

Every request they make is legal (CS 2.7, 2.8): doubleword-aligned, within one 256 B region, ByteEnables
inside the request's range, WriteFull on whole 64 B beats, atomics on whole elements within one 64 B line.
"""
from __future__ import annotations

import random

from pyuvm import uvm_sequence

from ualink._gen import ReqCmd

from ..upli import rules
from ..upli.items import ALL_BE, UpliReqItem

# command mix: (command, weight)
RW_MIX = ((ReqCmd.READ, 8), (ReqCmd.WRITE, 4), (ReqCmd.WRITE_FULL, 3), (ReqCmd.WRITE_MULTICAST, 1),
          (ReqCmd.WRITE_FULL_MULTICAST, 1))
FULL_MIX = RW_MIX + ((ReqCmd.ATOMIC_R, 2), (ReqCmd.ATOMIC_NR, 2), (ReqCmd.ATOMIC_NR_MULTICAST, 1))
UNICAST_MIX = ((ReqCmd.READ, 8), (ReqCmd.WRITE, 4), (ReqCmd.WRITE_FULL, 3),
               (ReqCmd.ATOMIC_R, 2), (ReqCmd.ATOMIC_NR, 2))
BE_KINDS = ("all", "none", "single", "contig", "sparse")
HAS_BE = (ReqCmd.WRITE, ReqCmd.WRITE_MULTICAST)
# atomics the VIP Completer supports, (OpType, OpSize bytes), plus some it rejects (TARGET_ABORT)
ATOMIC_KINDS = ((0, 4), (0, 8), (1, 4), (1, 8), (2, 4), (2, 8), (3, 4), (0, 2), (1, 1))


def byte_enable(rng, kind):
    """A 64-bit ByteEnable of the given pattern."""
    if kind == "all":
        return ALL_BE
    if kind == "none":
        return 0
    if kind == "single":
        return 1 << rng.randrange(64)
    if kind == "contig":
        lo = rng.randrange(64)
        hi = rng.randrange(lo + 1, 65)
        return ((1 << hi) - 1) & ~((1 << lo) - 1)
    while True:                                   # sparse: at least two separate runs
        be = rng.getrandbits(64)
        low = be & -be
        if be and (be + low) & be:
            return be


class UpliRandRwSeq(uvm_sequence):
    """n random requests (mix: cmds) to a small window of lines per destination, so reads often hit what
    was written. dw: chance of a doubleword-granular start / length (else whole 64 B beats); poison: chance
    of a poisoned write beat. num_vc: VCs 0..num_vc-1, or a list of VCs. Atomics: see make_atomic."""

    def __init__(self, name="upli_rand_rw", n=100, dst_ids=(1,), num_vc=4, lines=32, base=0x1_0000_0000,
                 seed=1, port=None, cmds=RW_MIX, dw=0.3, poison=0.0):
        super().__init__(name)
        self.n, self.dst_ids, self.lines, self.base = n, dst_ids, max(lines, 4), base
        self.vcs = range(num_vc) if isinstance(num_vc, int) else num_vc
        self.rng, self.port, self.dw, self.poison = random.Random(seed), port, dw, poison
        self.cmds, self.weights = [c for c, _ in cmds], [w for _, w in cmds]

    def region(self):
        return self.base + 256 * self.rng.randrange(self.lines // 4)

    async def body(self):
        r = self.rng
        for _ in range(self.n):
            cmd = r.choices(self.cmds, self.weights)[0]
            it = UpliReqItem("rq", cmd=cmd, vc=r.choice(self.vcs), dst_id=r.choice(self.dst_ids),
                             port=self.port)
            if rules.data_kind(cmd) == "atomic":
                self.make_atomic(it)
            else:
                self.make_rw(it)
            await self.start_item(it)
            await self.finish_item(it)

    def make_rw(self, it):
        r, reg = self.rng, self.region()
        if it.cmd in rules.FULL_CMDS or r.random() >= self.dw:
            nb = r.randint(1, 4)
            it.addr, it.ln = reg + 64 * r.randint(0, 4 - nb), 16 * nb - 1
        else:                                     # any doubleword range inside the region
            a, b = sorted(r.sample(range(65), 2))
            it.addr, it.ln = reg + 4 * a, b - a - 1
        nb = rules.beats_for(it.addr, it.ln)
        if it.cmd == ReqCmd.READ:
            it.attr = (r.randrange(1, 16) << 4 | r.randrange(1, 16)) if r.random() < 0.3 else 0xFF
            return
        it.data = [r.getrandbits(512) for _ in range(nb)]
        if it.cmd in HAS_BE:
            it.byte_en = [byte_enable(r, r.choice(BE_KINDS)) & rules.range_be(it.addr, it.ln, i) for i in range(nb)]
        else:
            it.byte_en = [ALL_BE] * nb
        it.poison = [int(r.random() < self.poison) for _ in range(nb)]

    def make_atomic(self, it):
        """Single operand: elements at a random aligned spot of one line. CAS (OpType 2): two 32 B operands
        (ReqLen 15) at a 32 B-aligned address."""
        r = self.rng
        optype, size = r.choice(ATOMIC_KINDS)
        it.attr = rules.atomic_attr(optype, size)
        g = 8 if size == 8 else 4
        line = self.region() + 64 * r.randrange(4)
        if optype == 2:
            it.addr, it.ln = line + 32 * r.randrange(2), 15
            be = 0
            for j in range(0, 32, g):
                if r.random() < 0.7:
                    be |= ((1 << g) - 1) << j
            it.byte_en = [be | (be << 32)]
        else:
            a, b = sorted(r.sample(range(64 // g + 1), 2))
            it.addr, it.ln = line + g * a, (g * (b - a)) // 4 - 1
            be = 0
            for k in range(a, b):
                if r.random() < 0.7:
                    be |= ((1 << g) - 1) << (g * k)
            it.byte_en = [be]
        it.data = [r.getrandbits(512)]
        it.poison = [int(r.random() < self.poison)]


class UpliWriteReadSeq(uvm_sequence):
    """Directed: a full write then a read of the same lines on every port (smoke test)."""

    def __init__(self, name="upli_wr_rd", num_ports=4, dst_id=1, base=0x2_0000_0000, seed=2):
        super().__init__(name)
        self.np, self.dst, self.base, self.rng = num_ports, dst_id, base, random.Random(seed)

    async def body(self):
        for p in range(self.np):
            addr = self.base + 0x1000 * p
            w = UpliReqItem("wr", cmd=ReqCmd.WRITE_FULL, addr=addr, nb=4, dst_id=self.dst, port=p,
                            data=[self.rng.getrandbits(512) for _ in range(4)])
            await self.start_item(w)
            await self.finish_item(w)
            r = UpliReqItem("rd", cmd=ReqCmd.READ, addr=addr, nb=4, dst_id=self.dst, port=p)
            await self.start_item(r)
            await self.finish_item(r)


class UpliAtomicCheckSeq(uvm_sequence):
    """Directed atomics with a known result: write a line, ADD / SWAP / CAS on it, read it back."""

    def __init__(self, name="upli_atomic_chk", dst_id=1, base=0x3_0000_0000, seed=3):
        super().__init__(name)
        self.dst, self.base, self.rng = dst_id, base, random.Random(seed)

    async def send(self, **kw):
        it = UpliReqItem("at", dst_id=self.dst, **kw)
        await self.start_item(it)
        await self.finish_item(it)

    async def body(self):
        r = self.rng
        for k, (optype, size) in enumerate(((0, 4), (0, 8), (1, 4), (1, 8), (2, 4), (2, 8))):
            line = self.base + 256 * k
            await self.send(cmd=ReqCmd.WRITE_FULL, addr=line, nb=1, data=[r.getrandbits(512)])
            if optype == 2:
                await self.send(cmd=ReqCmd.ATOMIC_R, addr=line + 32, ln=15, attr=rules.atomic_attr(2, size),
                                data=[r.getrandbits(512)], byte_en=[ALL_BE])
            else:
                await self.send(cmd=ReqCmd.ATOMIC_R, addr=line, ln=15, attr=rules.atomic_attr(optype, size),
                                data=[r.getrandbits(512)], byte_en=[ALL_BE])
            await self.send(cmd=ReqCmd.ATOMIC_NR, addr=line, ln=15, attr=rules.atomic_attr(0 if optype == 2 else optype, size),
                            data=[r.getrandbits(512)], byte_en=[ALL_BE])
            await self.send(cmd=ReqCmd.READ, addr=line, nb=1)


__all__ = ["UpliRandRwSeq", "UpliWriteReadSeq", "UpliAtomicCheckSeq", "RW_MIX", "FULL_MIX"]
