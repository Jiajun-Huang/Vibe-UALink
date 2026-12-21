"""A VIP Completer (memory) that also serves what a switch sends for collectives (CS chapter 6): INC
replicas (ReadReduce, WriteMulticast, WriteFullMulticast, AtomicNRMulticast) answered with RspTypeInfo =
COLLECTIVE, and the Block Collective engine's BlockRead / BlockWriteFull answered with RspTypeInfo = BLOCK,
misbehaving in the regions CollWorld names. Install with a factory override of UpliCompleterDriver; the
CollWorld comes from ConfigDB "coll_world"."""
from __future__ import annotations

from cocotb.utils import get_sim_time
from pyuvm import ConfigDB

from ualink._gen import ReqCmd, UpliRdrsp, UpliWrrsp
from ualink.inc.reduce import beats_for

from ..upli.drivers import UpliCompleterDriver
from .world import (BAD, BAD_DE, BAD_STATUS, BAD_WR, BC_BAD_DE, BC_BAD_ST, BC_BAD_WR, BLOCK_RSP, COLLECTIVE, DE,
                    INC_CMDS, SIZES, ST, WB, atomic_add, bc_region)


class CollCompleterDriver(UpliCompleterDriver):
    def build_phase(self):
        super().build_phase()
        self.world = ConfigDB().get(self, "", "coll_world")
        for p, m in self.mem.items():
            self.world.mem[(self.cfg.my_id, p)] = m

    def make_response(self, p, h, beats):
        if h.cmd in INC_CMDS:
            return self.inc(p, h, beats)
        if h.cmd in (ReqCmd.BLOCK_READ, ReqCmd.BLOCK_WRITE_FULL):
            return self.block(p, h, beats)
        return super().make_response(p, h, beats)

    def common(self, h, rsp_type):
        return dict(port_id=0, auth_tag=0, src_phys_acc_id=self.cfg.my_id, dst_phys_acc_id=h.src_phys_acc_id,
                    tag=h.tag, rsp_type=rsp_type, vc=h.vc, pool=0)

    def inc(self, p, h, beats):
        me, mem, c = self.cfg.my_id, self.mem[p], self.common(h, COLLECTIVE)
        if h.cmd == ReqCmd.READ_REDUCE:
            bad = h.addr & ~0xFFFFF == BAD & ~0xFFFFF
            st = BAD_STATUS.get(me, 0) if bad else 0
            nb, line = beats_for(h.addr, h.len), h.addr & ~63
            return [UpliRdrsp(num_beats=nb - 1, data=mem.read(line + 64 * i), offset=i, last=int(i == nb - 1),
                              status=st, data_error=int(bad and me == BAD_DE and i == 0), **c) for i in range(nb)]
        bad_wr = h.addr & ~0xFFFFF == BAD_WR & ~0xFFFFF
        if bad_wr and me in BAD_STATUS:
            return UpliWrrsp(status=BAD_STATUS[me], **c)
        for i, b in enumerate(beats):
            if h.cmd == ReqCmd.ATOMIC_NR_MULTICAST:
                atomic_add(mem, h.addr + 64 * i, b.data, b.byte_en, SIZES[(h.attr >> 2) & 3])
            else:
                mem.write(h.addr + 64 * i, b.data, b.byte_en)
        return UpliWrrsp(status=0, **c)

    def block(self, p, h, beats):
        me, mem, c, w = self.cfg.my_id, self.mem[p], self.common(h, BLOCK_RSP), self.world
        rg = bc_region(h.src_phys_acc_id, h.addr)
        if h.cmd == ReqCmd.BLOCK_READ:
            st = 2 if rg == ST >> 32 and me == BC_BAD_ST else 0
            de = rg == DE >> 32 and me == BC_BAD_DE
            return [UpliRdrsp(num_beats=3, data=mem.read(h.addr + 64 * i), offset=i, last=int(i == 3), status=st,
                              data_error=int(de and i == 0), **c) for i in range(4)]
        fail = rg == WB >> 32 and me == BC_BAD_WR
        if not fail:
            for i, b in enumerate(beats):
                mem.write(h.addr + 64 * i, b.data, b.byte_en, poisoned=bool(b.error))
                w.err_line[(me, p)][h.addr + 64 * i] = b.error
        if h.src_phys_acc_id == me:
            w.st_seen[(me, p)].setdefault(h.addr, get_sim_time("ns"))
        return UpliWrrsp(status=3 if fail else 0, **c)
