"""Traffic after a Link Down (CS 3.1.4.3: "intended to be recoverable without resetting the Accelerator or Switch").

Recovery as docs/csr.md and docs/spec_notes/ras_notes.md A7 describe it: the link is up again, a long quiet time
passes, firmware clears Drop Mode (CTRL.ras_clr), software takes the accelerators out of Isolation Mode. Tags are not
reused, so a late response cannot be taken for a new one. Then ordinary reads and writes run both ways.

RecoverBusyTest     the link fails while traffic runs
RecoverIdleTest     control: the link fails after the traffic has drained
RecoverContainTest  station a alone starts the outage (error containment, DL 2.7.4.2) while traffic runs
RecoverResilTest    Link Resiliency: both PLs of the DL fail while traffic runs
RecoverPortsTest    2 or 4 ports, credits different per port and VC: the links of the first and the last port are down
                    at the same time, at different sides; the other links stay up
RecoverAgainTest    four outages with traffic in flight, a recovery after each; the last one strikes again
                    before firmware has cleared Drop Mode
OnePlDownTest       Link Resiliency, one PL fails with Drop Mode enabled: no link reset, no Drop Mode, nothing lost
LateLinkTest        requests issued before the first link-up wait for the link; nothing is lost
"""
import os

import cocotb
import pyuvm
from cocotb.triggers import ClockCycles, FallingEdge

from station_tests import (BASIC, NP, RAS_CLR, RAS_EN, SEED, TB, RasHook, ResilPlFaultTest, StationPortCreditTest, StationTest,
                           all_up, ras_stat, sig,
                           sub_states)
from ualink_vip.pl import RsPlCfg
from ualink_vip.seq_lib import UpliRandRwSeq
from ualink_vip.sys.station import regions

QUIET, N_AFTER, LIMIT = 6000, 40, 60000


class RecoverTest(StationTest):
    SC = dict(allow_resets=True, allow_drop=True, watchdog=20000 * NP)
    FAULT = (3600, 600 if TB == "phy" else 1200)      # (first slot, slots)
    PLS = (0,)                                        # Local Fault at b's receivers

    def link_cfg(self):
        return RsPlCfg(lf=[("b", q, *self.FAULT) for q in self.PLS])

    def scenario(self):
        self.ctl.hooks.append(RasHook())

    async def finish(self):
        await self.recover(1)

    async def recover(self, region):
        dut = cocotb.top
        for _ in range(LIMIT):                        # the fault has happened and the link is back
            await FallingEdge(dut.clk)
            if all_up() and all(ras_stat(s)["link_down"] for s in "ab"):
                break
        else:
            raise AssertionError("no Link Down, or the link did not come back")
        await ClockCycles(dut.clk, QUIET)
        await FallingEdge(dut.clk)
        self.logger.info(f"link back up; tl_err a {sig('a', 'tl_err'):#x} b {sig('b', 'tl_err'):#x}")
        dut.a_ras_ctl.value = dut.b_ras_ctl.value = RAS_CLR
        await FallingEdge(dut.clk)
        dut.a_ras_ctl.value = dut.b_ras_ctl.value = 0
        await ClockCycles(dut.clk, 200)
        assert not any(ras_stat(s)["drop"] for s in "ab")
        drv = {s: self.agent(f"{s}_o").driver for s in "ab"}
        for s in "ab":
            drv[s].iso = None
            self.agent(f"{s}_o").monitor.iso_cycle = None
        for i, s in enumerate("ab"):
            await UpliRandRwSeq(f"after_{s}", n=N_AFTER, dst_ids=(self.sc.ids[self.env.peer(s)],),
                                base=regions(self.sc.ids[s])[region], lines=24, num_vc=4, seed=SEED * 17 + i + 2 * region,
                                cmds=BASIC).start(self.env.originator(f"{s}_o").seqr)
        for cyc in range(LIMIT):
            await FallingEdge(dut.clk)
            if not any(d.q[p] or d.rem[p] or d.tags[p] for d in drv.values() for p in range(NP)):
                break
        await ClockCycles(dut.clk, 500)                   # the last credits come home
        await FallingEdge(dut.clk)
        left = {s: sum(len(d.q[p]) + len(d.tags[p]) for p in range(NP)) for s, d in drv.items()}
        err = {s: sig(s, "tl_err") for s in "ab"}
        self.logger.info(f"after recovery: {N_AFTER} requests per side, not completed {left}, tl_err "
                         f"{ {s: hex(v) for s, v in err.items()} }, {cyc} cycles, isolated "
                         f"{ {s: d.iso for s, d in drv.items()} }")
        late = [s for s, d in drv.items() if d.iso]           # the watchdog ends what gets no response
        if any(left.values()) or late:
            self.chk.fail("SYS-LINK-2", f"new requests without a response after the recovery: Originators timed out "
                                        f"{late}, open {left}")
        if any(err.values()):
            self.chk.fail("SYS-LINK-2", f"tl_err {err} after the recovery")
        # stop here: requests stuck in the station would also fail the credit checks at the end
        assert not self.chk.errors, self.chk.errors[0]


@pyuvm.test()
class RecoverBusyTest(RecoverTest):
    N = 400


@pyuvm.test()
class RecoverIdleTest(RecoverTest):
    N = 10
    FAULT = (9000, 600)


@pyuvm.test()
class RecoverContainTest(RecoverTest):
    N = 400
    PLS = ()

    def scenario(self):
        super().scenario()
        self.ctl.hooks.append(self.contain)

    def contain(self, cyc):
        """The flit with the error goes out with an inverted CRC; a's DL goes to DL Idle, b's follows (four Idles)."""
        if cyc in (self.FAULT[0], self.FAULT[0] + 1):
            self.ctl.link.unchecked.add(("a", 0))
            cocotb.top.a_dl_err_inject.value = int(cyc == self.FAULT[0])


@pyuvm.test()
class RecoverResilTest(RecoverTest):
    N = 400
    PLS = (0, 1)
    FAULT = (3600, 8000)


@pyuvm.test()
class RecoverNopTest(RecoverTest):
    """PL 1 fails and comes back; PL 0 leaves DL Up while PL 1 is still in DL NOP. That ends the link: PL 1 goes back to
    DL Idle (DL 2.7.1.3, #23), and the next link is a new one."""
    N = 600
    PL0_AT = 4630 + int(os.environ.get("PL0_LATER", "40"))    # slot of PL 0's fault; its fault delay ends in the DL NOP

    def link_cfg(self):
        return RsPlCfg(lf=[("b", 1, 3000, 2600), ("b", 0, self.PL0_AT, 6000)])

    def scenario(self):
        super().scenario()
        self.seen = set()

        def look(cyc):
            for s in "ab":
                pl0, pl1 = sub_states(cocotb.top, s, 0)
                if pl0 < 2 and pl1 == 2:                      # DL Fault or DL Idle, DL NOP
                    self.seen.add(s)
        self.ctl.hooks.append(look)

    async def finish(self):
        assert self.seen, "PL 1 was never in DL NOP when PL 0 went down"
        await super().finish()


@pyuvm.test()
class RecoverPortsTest(RecoverTest):
    N = 150 * NP
    SC = dict(RecoverTest.SC, **{k: StationPortCreditTest.SC[k] for k in ("orig_bufs", "comp_bufs")})

    def link_cfg(self):
        return RsPlCfg(lf=[("b", 0, 1200, 1600), ("a", NP - 1, 1500, 1600)])

    async def finish(self):
        await super().finish()
        r = {k: n for k, n in self.ctl.link.resets.items() if n}
        want = {(s, p): 1 for s in "ab" for p in (0, NP - 1)}
        assert r == want, f"link resets {r}, expected {want}"


@pyuvm.test()
class RecoverAgainTest(RecoverTest):
    N = 400

    async def finish(self):
        dut, link = cocotb.top, self.ctl.link
        for k in range(1, 5):
            if k == 4:                                # down again, Drop Mode still on
                await self.wait_resets(4)
                self.fault("a", 300)
                await self.wait_resets(5)
            await self.recover(k)
            if k == 4:
                break
            dut.a_ras_ctl.value = dut.b_ras_ctl.value = RAS_EN
            tasks = [cocotb.start_soon(UpliRandRwSeq(
                f"load{k}_{s}", n=200, dst_ids=(self.sc.ids[self.env.peer(s)],), base=regions(self.sc.ids[s])[k],
                lines=24, num_vc=4, seed=SEED * 29 + 2 * k + i, cmds=BASIC).start(self.env.originator(f"{s}_o").seqr))
                for i, s in enumerate("ab")]
            self.fault("ab"[k % 2], 700 + 211 * k)
            for t in tasks:
                await t
        self.logger.info(f"link resets {dict(link.resets)}")
        assert {link.resets[(s, 0)] for s in "ab"} == {5}, f"link resets {dict(link.resets)}, 5 expected"

    def fault(self, side, delay):
        """A Local Fault at the receiver of side, delay slots from now."""
        lk = self.ctl.link.link[(self.env.peer(side), 0)]
        lk.lf.append((lk.t + delay, 1200))

    async def wait_resets(self, n):
        for _ in range(LIMIT):
            await FallingEdge(cocotb.top.clk)
            if all(self.ctl.link.resets[(s, 0)] >= n for s in "ab") and all_up():
                return
        raise AssertionError(f"no outage {n}: {dict(self.ctl.link.resets)}")


@pyuvm.test()
class OnePlDownTest(ResilPlFaultTest):
    def scenario(self):
        self.ctl.hooks.append(RasHook())
        return super().scenario()

    async def finish(self):
        ras, iso = {s: ras_stat(s) for s in "ab"}, {s: self.agent(f"{s}_o").driver.iso for s in "ab"}
        if any(self.ctl.link.resets.values()) or any(iso.values()) or any(r["drop"] or r["link_down"] for r in ras.values()):
            self.chk.fail("SYS-LINK-1", f"one PL down: resets {dict(self.ctl.link.resets)}, RAS {ras}, isolated {iso}")


@pyuvm.test()
class LateLinkTest(StationTest):
    """Local Fault at b on every port from the start, longer than the DL Up fault delay."""
    N = 60 * NP
    SLOTS = 6000
    SC = dict(allow_resets=True)                      # a goes to DL NOP and back to DL Fault, never to DL Up

    def link_cfg(self):
        return RsPlCfg(lf=[("b", p, 0, self.SLOTS) for p in range(NP)])

    def scenario(self):
        self.ctl.hooks.append(RasHook())
        self.early = None

        def look(cyc):
            if cyc == self.SLOTS // 2:
                self.early = {s: len(self.agent(f"{s}_o").driver.tags[0]) for s in "ab"}, all_up()
        self.ctl.hooks.append(look)

    async def finish(self):
        ras, iso = {s: ras_stat(s) for s in "ab"}, {s: self.agent(f"{s}_o").driver.iso for s in "ab"}
        self.logger.info(f"requests open in the middle of the fault, links up: {self.early}; RAS {ras}")
        assert all(self.early[0].values()) and not self.early[1], f"no requests before the link-up: {self.early}"
        if any(iso.values()) or any(r["drop"] or r["link_down"] for r in ras.values()):
            self.chk.fail("SYS-LINK-2", f"before the first link-up: RAS {ras}, isolated {iso}")
