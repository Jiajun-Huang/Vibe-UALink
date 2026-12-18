"""Sequences for the UPLI Originator driver."""
from __future__ import annotations

import random

from pyuvm import uvm_sequence

from ualink._gen import ReqCmd

from ..upli.items import ALL_BE, UpliReqItem

# command mix: (command, weight)
RW_MIX = ((ReqCmd.READ, 8), (ReqCmd.WRITE, 4), (ReqCmd.WRITE_FULL, 3), (ReqCmd.WRITE_MULTICAST, 1),
          (ReqCmd.WRITE_FULL_MULTICAST, 1))
BE_KINDS = ("all", "none", "single", "contig", "sparse")
HAS_BE = (ReqCmd.WRITE, ReqCmd.WRITE_MULTICAST)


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
    """n random reads / writes of 1..4 beats (mix: cmds), every ByteEnable pattern on commands that carry
    one, at a random 64 B chunk of a small window of lines per destination so reads often hit what was
    written. Requests never cross a 256 B boundary."""

    def __init__(self, name="upli_rand_rw", n=100, dst_ids=(1,), num_vc=4, lines=32, base=0x1_0000_0000,
                 seed=1, port=None, cmds=RW_MIX):
        super().__init__(name)
        self.n, self.dst_ids, self.num_vc, self.lines, self.base = n, dst_ids, num_vc, max(lines, 4), base
        self.rng, self.port = random.Random(seed), port
        self.cmds, self.weights = [c for c, _ in cmds], [w for _, w in cmds]

    async def body(self):
        r = self.rng
        for _ in range(self.n):
            cmd = r.choices(self.cmds, self.weights)[0]
            nb = r.randint(1, 4)
            chunk = r.randint(0, 4 - nb)
            addr = self.base + 256 * r.randrange(self.lines // 4) + 64 * chunk
            it = UpliReqItem("rw", cmd=cmd, addr=addr, nb=nb, vc=r.randrange(self.num_vc),
                             dst_id=r.choice(self.dst_ids), port=self.port)
            if cmd != ReqCmd.READ:
                it.data = [r.getrandbits(512) for _ in range(nb)]
                it.byte_en = [byte_enable(r, r.choice(BE_KINDS)) if cmd in HAS_BE else ALL_BE for _ in range(nb)]
            await self.start_item(it)
            await self.finish_item(it)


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


__all__ = ["UpliRandRwSeq", "UpliWriteReadSeq"]
