"""A switch whose link to accelerator 0 goes down (CS 3.1.4.3, 9.7).

SwitchDropModeTest  the switch port has to stay in Drop Mode after a Link Down: accelerator 1 loses writes to 0 while
                    the link is down; what it sends after the link is back, before it knows about the loss (Isolation
                    Mode), must not reach 0 past the lost writes
SwitchIncDownTest   accelerator 1 sends Collective Primitives to a group with 0 while its link is down; those get no
                    Response. Accelerators 2 and 3 do not use that link: their unicast traffic and their Collectives,
                    in a group of their own, must complete
SwitchBcDownTest    the same with Block Collectives
"""
import os
import random

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

import ualink_vip.sys.switch as sw
from switch_tests import BASIC, SEED, SwitchTest
from ualink._gen import ReqCmd
from ualink_vip.checks import Checker
from ualink_vip.coll import BcSeq, IncSeq
from ualink_vip.env.ordering import domain
from ualink_vip.env.tap import Tap
from ualink_vip.seq_lib import UpliRandRwSeq
from ualink_vip.sys.station import regions
from ualink_vip.sys.switch import PERM

OUTAGE = 4000                       # cycles of Local Fault at the switch's receiver; the DL Up fault delay is 800
FOREVER = 1 << 40
WATCHDOG = 40000
FAULT = os.environ.get("NO_FAULT", "0") == "0"          # NO_FAULT=1: control run, the link stays up
OWN = 8                             # the group of accelerators 2 and 3


class DownTest(SwitchTest):
    SC = dict(orig_kw=dict(watchdog=WATCHDOG))

    async def start(self):
        dut, self.ctl = cocotb.top, self.env.ctl
        self.chk = Checker(self.logger, "test")
        cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
        await ClockCycles(dut.clk, 5)
        dut.rst_n.value = 1
        await self.until(lambda: self.ctl.configured and self.ctl.links_up(), 20000, "no link-up")

    async def until(self, cond, n, what):
        for _ in range(n):
            if cond():
                return
            await FallingEdge(cocotb.top.clk)
        raise AssertionError(what)

    def port0(self):
        """Both ends of the link of accelerator 0 are up."""
        return self.ctl.sig("a0", "link_up") & self.ctl.sig(f"s{PERM[0]}", "link_up") & 1

    async def link_down(self, slots=OUTAGE):
        self.fault = (f"s{PERM[0]}", 0, self.ctl.cyc + 20, slots)
        self.ctl.link.cfg.lf.append(self.fault)
        await self.until(lambda: not (self.ctl.sig("a0", "link_up") | self.ctl.sig(f"s{PERM[0]}", "link_up")) & 1,
                         OUTAGE, "the link did not go down")

    async def end_fault(self):
        """End a Local Fault that has no end of its own."""
        side, port, t0, _ = self.fault
        lf = self.ctl.link.cfg.lf
        lf[lf.index(self.fault)] = (side, port, t0, self.ctl.cyc - t0)
        await self.until(self.port0, 20000, "the link did not come back")

    def drv(self, k):
        return self.env.agent(f"a{k}_o").driver

    def open(self, k):
        return len(self.drv(k).q[0]) + len(self.drv(k).tags[0])

    def seqr(self, k):
        return self.env.originator(f"a{k}_o").seqr

    def end(self):
        assert not self.chk.errors, self.chk.errors[0]
        self.ctl.checked = True
        self.drop_objection()


@pyuvm.test()
class SwitchDropModeTest(DownTest):
    def connect_phase(self):
        super().connect_phase()
        self.env.order.skip = lambda it: True
        self.sent, self.got = [], []
        id1 = self.sc.ids[1]
        self.env.agent("a1_o").monitor.req_ap.connect(self.tap("sent_tap", self.sent.append))
        self.env.agent("a0_c").monitor.req_ap.connect(self.tap("got_tap", lambda r: r.src_id == id1 and self.got.append(r)))

    def tap(self, name, fn):
        return Tap(name, self, fn).analysis_export

    async def writes(self, tag, n=4):
        """n writes from 1 to 0, all in one ordering domain (one VC, one 256 B region)."""
        await UpliRandRwSeq(tag, n=n, dst_ids=(self.sc.ids[0],), base=regions(self.sc.ids[1])[0], lines=4, num_vc=1, port=0,
                            seed=SEED * 31 + len(self.sent), cmds=((ReqCmd.WRITE_FULL, 1),), dw=0.0).start(self.seqr(1))

    async def run_phase(self):
        self.raise_objection()
        await self.start()
        await self.writes("before")
        await self.until(lambda: not self.open(1), 5000, "writes over a good link did not complete")
        await self.link_down()
        await self.writes("lost")
        await ClockCycles(cocotb.top.clk, 500)
        await self.until(self.port0, 20000, "the link did not come back")
        await ClockCycles(cocotb.top.clk, 2000)
        await FallingEdge(cocotb.top.clk)
        assert len(self.got) == 4, f"{len(self.got) - 4} writes sent during the outage arrived: nothing was lost"
        await self.writes("after")
        await ClockCycles(cocotb.top.clk, 5000)
        await FallingEdge(cocotb.top.clk)
        assert self.drv(1).iso is None and len(self.sent) == 12, "Originator 1 in Isolation Mode too early for this test"
        assert len({domain(r, "region") for r in self.sent}) == 1
        late = len(self.got) - 4
        self.logger.info(f"writes sent {len(self.sent)}, arrived {len(self.got)}")
        if late:
            self.chk.fail("SYS-LINK-4", f"{late} later writes reached accelerator 0 past 4 lost ones of the same ordering "
                                        "domain, before their Originator was in Isolation Mode")
        self.end()


class NoRefused(random.Random):
    """IncSeq without the Requests a switch has to refuse."""
    def choices(self, population, weights=None, **kw):
        if "bad" in population:
            weights = [0 if x == "bad" else w for x, w in zip(population, weights)]
        return super().choices(population, weights, **kw)


class CollDownTest(DownTest):
    BC_ON = False

    def build_phase(self):
        self.N_INC, self.BC = 1, self.BC_ON         # collective agents; the traffic is made here
        groups = sw.inc_groups
        sw.inc_groups = lambda ids: {**groups(ids), OWN: {ids[2], ids[3]}}
        try:
            super().build_phase()
            self.groups = sw.inc_groups(self.sc.ids)
        finally:
            self.restore = groups

    def coll_seq(self, k, gid, n, seed):
        w, me = self.env.world, self.sc.ids[k]
        if self.BC_ON:
            q = BcSeq(f"bc{k}", w, me, 0, seed)
            program = q.program

            def one_group():
                every, w.groups = w.groups, {gid: self.groups[gid]}
                try:
                    return program()
                finally:
                    w.groups = every
            q.program = one_group
            return q
        q = IncSeq(f"inc{k}", w, me, 0, n, seed)
        q.rng, gen = NoRefused(seed), q.gen
        q.gen = lambda mine, others, singles: gen([gid], others, singles)
        return q

    def done(self, k):
        if self.open(k):
            return False
        if not self.BC_ON:
            return True
        key = (self.sc.ids[k], 0)
        return all(c["addr"] in self.env.world.st_seen[key] for c in self.env.world.checks[key])

    def sent_to_0(self):
        """The engine hands a Request for accelerator 0 to the crossbar."""
        eng = cocotb.top.u_sw.u_bc if self.BC_ON else cocotb.top.u_sw.u_inc
        return int(eng.rq_out_valid.value) and int(eng.rq_out_ready.value) and int(eng.rq_out_dst.value) == PERM[0]

    async def run_phase(self):
        self.raise_objection()
        try:
            await self.start()
        finally:
            sw.inc_groups = self.restore
        dut = cocotb.top
        if FAULT:
            await self.link_down(FOREVER)
        cocotb.start_soon(self.coll_seq(1, 5, 4, SEED * 7).start(self.seqr(1)))
        if FAULT:                                       # the outage lasts until a Request of the engine is lost in it
            await self.until(self.sent_to_0, 20000, "the engine sent nothing to accelerator 0")
            assert not self.port0(), "the link is up"
            self.logger.info(f"first Request of the engine to accelerator 0 at cycle {self.ctl.cyc}, link down")
            await ClockCycles(dut.clk, 500)
            await FallingEdge(dut.clk)
            await self.end_fault()
            self.logger.info(f"link up again at cycle {self.ctl.cyc}")
        await ClockCycles(dut.clk, 1500)
        await FallingEdge(dut.clk)
        assert not FAULT or self.open(1) or not self.done(1), "accelerator 1 got its Responses: nothing was lost"
        ids, tasks = self.sc.ids, []
        for k in (2, 3):
            tasks += [cocotb.start_soon(q.start(self.seqr(k))) for q in (
                self.coll_seq(k, OWN, 10, SEED * 7 + k),
                UpliRandRwSeq(f"rw{k}", n=60, dst_ids=(ids[2], ids[3]), base=regions(ids[k])[0], lines=32, port=0,
                              seed=SEED * 11 + k, cmds=BASIC))]
        for _ in range(self.LIMIT):
            await FallingEdge(dut.clk)
            if all(t.done() for t in tasks) and self.done(2) and self.done(3):
                break
        await ClockCycles(dut.clk, 1000)                # the last credits come home
        await FallingEdge(dut.clk)
        left, iso = {k: self.open(k) for k in (2, 3)}, {k: self.drv(k).iso for k in (2, 3)}
        self.logger.info(f"open {left}, isolated {iso}; link 0 up again {bool(self.port0())}")
        if not (self.done(2) and self.done(3)) or any(iso.values()):
            self.chk.fail("SYS-LINK-5", f"Collectives of accelerators 2 and 3 do not complete after a Link Down of "
                                        f"accelerator 0: open requests {left}, Isolation Mode {iso}")
        elif self.BC_ON:                            # the outcomes of 2 and 3; what 1 lost is not checked
            self.env.world.checks.pop((ids[1], 0), None)
            self.env.coll.check_block()
        self.env.coll.stats = dict(skip=True)
        self.end()


@pyuvm.test()
class SwitchIncDownTest(CollDownTest):
    LIMIT = 30000


@pyuvm.test()
class SwitchBcDownTest(CollDownTest):
    BC_ON, LIMIT = True, 90000
    SC = dict(orig_kw=dict(watchdog=120000))
