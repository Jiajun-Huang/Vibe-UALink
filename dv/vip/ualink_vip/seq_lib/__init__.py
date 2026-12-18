"""Sequences for the UPLI Originator driver."""
from __future__ import annotations

import random

from pyuvm import uvm_sequence

from ualink._gen import ReqCmd

from ..upli.items import ALL_BE, UpliReqItem


class UpliRandRwSeq(uvm_sequence):
    """n random reads / writes (Read, Write with random byte enables, WriteFull) of 1..4 beats, to a small
    window of lines per destination so reads often hit what was written."""

    def __init__(self, name="upli_rand_rw", n=100, dst_ids=(1,), num_vc=4, lines=32, base=0x1_0000_0000,
                 seed=1, port=None):
        super().__init__(name)
        self.n, self.dst_ids, self.num_vc, self.lines, self.base = n, dst_ids, num_vc, lines, base
        self.rng, self.port = random.Random(seed), port

    async def body(self):
        r = self.rng
        for _ in range(self.n):
            cmd = r.choice([ReqCmd.READ, ReqCmd.READ, ReqCmd.WRITE, ReqCmd.WRITE_FULL])
            nb = r.randint(1, 4)
            addr = self.base + 64 * r.randrange(0, self.lines - nb + 1)
            it = UpliReqItem("rw", cmd=cmd, addr=addr, nb=nb, vc=r.randrange(self.num_vc),
                             dst_id=r.choice(self.dst_ids), port=self.port)
            if cmd != ReqCmd.READ:
                it.data = [r.getrandbits(512) for _ in range(nb)]
                it.byte_en = [r.getrandbits(64) if cmd == ReqCmd.WRITE else ALL_BE for _ in range(nb)]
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
