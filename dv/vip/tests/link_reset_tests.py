"""Link reset with traffic in flight (CS 3.1.3, 3.1.4.3, ras_notes A11), beyond recovery_tests.py.

LinkResetSweepTest   one Local Fault at one side's receiver: LF_SIDE, LF_LEN (slots; from a glitch to longer than the
                     DL Up fault delay) and LF_AT (start slot, so that bursts are cut in different places). Either both
                     sides reset the link or neither does; nothing is lost if neither; traffic runs again after it
LinkResetSecTest     UALinkSec on, Drop Mode off: after the reset traffic without new keys either passes the
                     integrity check or is reported, wrong data is never accepted; with new master keys all is well
LinkResetSwitchTest  the link of accelerator 0 to the switch fails: accelerators 2 and 3 lose nothing and see no
                     error while 0 and 1 keep sending through the same crossbars; then 0 comes back
"""
import os

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

import ualink_vip.sys.station as st_mod
from ualink_vip.pl import PlCfg, RsPlCfg
from ualink_vip.seq_lib import UpliRandRwSeq
from ualink_vip.sys.station import regions, sec_cfg, sec_stat
from ualink_vip.sys.switch import NA, PERM

if os.environ.get("TB") == "switch":
    from switch_tests import BASIC, NP, SEED, SwitchTest as Base
    RecoverTest = StationTest = Base
else:
    from recovery_tests import LIMIT, RecoverTest
    from station_tests import BASIC, NP, SEED, StationTest, all_up

LF = (os.environ.get("LF_SIDE", "b"), int(os.environ.get("LF_LEN", "600")), int(os.environ.get("LF_AT", "3600")))


def reopen(agent):
    """Software takes the Originator out of Isolation Mode."""
    agent.driver.iso = None
    agent.monitor.iso_cycle = None


def open_tags(agent):
    d = agent.driver
    return sum(len(d.q[p]) + len(d.tags[p]) for p in range(NP))


if os.environ.get("TB") != "switch":
    @pyuvm.test()
    class LinkResetSweepTest(RecoverTest):
        N = 400

        def link_cfg(self):
            side, n, at = LF
            return RsPlCfg(lf=[(side, 0, at, n)])

        async def finish(self):
            r = self.ctl.link.resets
            self.logger.info(f"Local Fault {LF}: link resets {dict(r)}, "
                             f"open {[len(self.agent(s + '_o').monitor.abandoned) for s in 'ab']}")
            if r[("a", 0)] != r[("b", 0)]:
                self.chk.fail("SYS-LINK-2", f"only one side reset the link: {dict(r)}")
            if not r[("a", 0)]:
                iso = {s: self.agent(f"{s}_o").driver.iso for s in "ab"}
                if any(iso.values()):
                    self.chk.fail("SYS-LINK-2", f"no link reset, but Isolation Mode {iso}")
                return
            await super().finish()

    @pyuvm.test()
    class LinkResetSecTest(StationTest):
        N = 400
        SC = dict(allow_resets=True, allow_drop=True, watchdog=20000 * NP)

        def link_cfg(self):
            return PlCfg(lf=[("b", 0, 3600, 1200)])

        async def traffic(self, tag, region):
            """Returns the requests left open per side."""
            ags = {s: self.agent(f"{s}_o") for s in "ab"}
            for a in ags.values():
                reopen(a)
            for i, s in enumerate("ab"):
                await UpliRandRwSeq(f"{tag}_{s}", n=40, dst_ids=(self.sc.ids[self.env.peer(s)],),
                                    base=regions(self.sc.ids[s])[region], lines=24, num_vc=4, seed=SEED * 19 + i,
                                    cmds=BASIC).start(self.env.originator(f"{s}_o").seqr)
            for _ in range(LIMIT):
                await FallingEdge(cocotb.top.clk)
                if not any(open_tags(a) for a in ags.values()):
                    break
            await ClockCycles(cocotb.top.clk, 500)
            await FallingEdge(cocotb.top.clk)
            return {s: a.driver.iso for s, a in ags.items()}

        async def finish(self):
            dut = cocotb.top
            assert all_up() and self.ctl.link.resets[("a", 0)] == self.ctl.link.resets[("b", 0)] == 1
            late = await self.traffic("old_keys", 1)
            stat = {s: sec_stat(dut, s) for s in "ab"}
            bad = sum(stat[s]["auth_fail"][p] + stat[s]["failed"][p] for s in "ab" for p in range(NP))
            self.logger.info(f"old keys: timed out {late}, UALinkSec {stat}")
            if any(late.values()) and not bad:
                self.chk.fail("SYS-SEC-2", f"requests without a response and no integrity failure reported: {stat}")
            if not bad:
                self.chk.fail("SYS-SEC-2", "packets were lost, but no integrity failure")
            # new master keys at both ends, UALinkSec off in between
            for s in "ab":
                getattr(dut, f"{s}_sec_cfg").value = 0
            await ClockCycles(dut.clk, 50)
            await FallingEdge(dut.clk)
            old = st_mod.SEC_MK
            st_mod.SEC_MK = [bytes(range(50, 82)), bytes(range(150, 182))]
            for start in (1, 0):
                for s in "ab":
                    getattr(dut, f"{s}_sec_cfg").value = sec_cfg(1, start, self.sc.ids[s],
                                                                 self.sc.ids[self.env.peer(s)])
                await FallingEdge(dut.clk)
            st_mod.SEC_MK = old
            await ClockCycles(dut.clk, 1000)
            late = await self.traffic("new_keys", 2)
            if any(late.values()):
                self.chk.fail("SYS-SEC-2", f"requests without a response after the rekey: {late}, "
                                           f"{ {s: sec_stat(dut, s) for s in 'ab'} }")
            assert not self.chk.errors, self.chk.errors[0]      # end_check() then looks at the UALinkSec status
else:
    @pyuvm.test()
    class LinkResetSwitchTest(Base):
        """Traffic: 0 and 1 send to everybody, 2 and 3 to 1, 2 and 3. Local Fault at the switch's receiver of link 0."""
        N = 400
        AT, LEN = 4000, 1200
        SC = dict(orig_kw=dict(watchdog=20000))
        MAX_CYCLES = 100000
        PL = dict(lf=[(f"s{PERM[0]}", 0, AT, LEN)])

        def connect_phase(self):
            super().connect_phase()
            # what goes over link 0 may be lost, and later requests overtake it; the rest arrives completely and in order
            order, id0 = self.env.order, self.sc.ids[0]
            skip = order.skip
            order.skip = lambda it: skip(it) or id0 in (it.src_id, it.dst_id)

        async def traffic(self, tag, dst, n, region, first=False):
            env, ids = self.env, self.sc.ids
            tasks = [cocotb.start_soon(UpliRandRwSeq(
                f"{tag}{k}{p}", n=n, dst_ids=tuple(ids[d] for d in dst[k]), base=regions(ids[k])[region + p], lines=32,
                seed=SEED * 1013 + 97 * k + p + region, port=p, cmds=BASIC).start(env.originator(f"a{k}_o").seqr))
                for k in range(NA) for p in range(NP)]
            for t in tasks:
                await t
            if first:
                await env.drain(timeout=self.MAX_CYCLES)
            else:                       # the monitors still hold the requests that were lost with the link
                for _ in range(self.MAX_CYCLES):
                    await FallingEdge(cocotb.top.clk)
                    if not any(open_tags(env.agent(f"a{k}_o")) for k in range(NA)):
                        break
                self.logger.info(f"open {[open_tags(env.agent(f'a{k}_o')) for k in range(NA)]}")
            await ClockCycles(cocotb.top.clk, 1000)

        async def run_phase(self):
            self.raise_objection()
            dut, env = cocotb.top, self.env
            cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
            await ClockCycles(dut.clk, 5)
            dut.rst_n.value = 1
            while not (env.ctl.configured and env.ctl.links_up()):
                await FallingEdge(dut.clk)
            every, live = range(NA), (1, 2, 3)
            await self.traffic("t", {0: every, 1: every, 2: live, 3: live}, self.N, 0, first=True)
            res = env.ctl.link.resets
            dead = {("a0", 0), (f"s{PERM[0]}", 0)}
            iso = {k: env.agent(f"a{k}_o").driver.iso for k in every}
            self.logger.info(f"link resets {dict(res)}; isolated {iso}")
            assert all(n == (1 if k in dead else 0) for k, n in res.items()), f"link resets {dict(res)}"
            assert iso[0] and iso[1], "accelerators 0 and 1 lost nothing: the fault came too late"
            assert not iso[2] and not iso[3], f"neighbour accelerators timed out: {iso}"
            for _ in range(20000):
                await FallingEdge(dut.clk)
                if env.ctl.sig("a0", "link_up") & 1 and env.ctl.sig(f"s{PERM[0]}", "link_up") & 1:
                    break
            await ClockCycles(dut.clk, 3000)
            for k in every:
                reopen(env.agent(f"a{k}_o"))
            await self.traffic("r", {k: every for k in every}, 30, NP)
            iso = {k: env.agent(f"a{k}_o").driver.iso for k in every}
            assert not any(iso.values()), f"after the recovery: {iso}"
            assert not int(dut.sw_tl_err.value), f"switch tl_err {int(dut.sw_tl_err.value):#x}"
            assert not any(env.ctl.sig(f"a{k}", "tl_err") or env.ctl.sig(f"a{k}", "upli_err") for k in every)
            env.ctl.checked = True
            self.drop_objection()
