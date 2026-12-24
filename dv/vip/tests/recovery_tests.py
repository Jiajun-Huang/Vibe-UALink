"""Traffic after a Link Down (CS 3.1.4.3: "intended to be recoverable without resetting the Accelerator or Switch").

Recovery as docs/csr.md and docs/spec_notes/ras_notes.md A7 describe it: the link is up again, a long quiet time
passes, firmware clears Drop Mode (CTRL.ras_clr), software takes the accelerators out of Isolation Mode. Tags are not
reused, so a late response cannot be taken for a new one. Then ordinary reads and writes run both ways.

RecoverBusyTest     the link fails while traffic runs; FAULT_AT / FAULT_SIDE: when, and at whose receiver;
                    TRAFFIC: rd / wr / mix. Multi-beat transfers are cut off: their beats must not show up in new ones
RecoverIdleTest     control: the link fails after the traffic has drained
RecoverContainTest  station a alone starts the outage (error containment, DL 2.7.4.2) while traffic runs
RecoverResilTest    Link Resiliency: both PLs of the DL fail while traffic runs
"""
import os

import cocotb
import pyuvm
from cocotb.triggers import ClockCycles, FallingEdge

from station_tests import BASIC, NP, RAS_CLR, SEED, TB, RasHook, StationTest, all_up, ras_stat, sig
from ualink._gen import ReqCmd
from ualink_vip.pl import RsPlCfg
from ualink_vip.seq_lib import UpliRandRwSeq
from ualink_vip.sys.station import regions

QUIET, N_AFTER, LIMIT = 6000, 40, 60000


class RecoverTest(StationTest):
    SC = dict(allow_resets=True, allow_drop=True, watchdog=20000 * NP)
    FAULT = (int(os.environ.get("FAULT_AT", "3600")), 600 if TB == "phy" else 1200)   # (first slot, slots)
    SIDE = os.environ.get("FAULT_SIDE", "b")          # the receiver with the Local Fault, port 0
    PLS = (0,)
    CMDS = {"mix": BASIC, "rd": ((ReqCmd.READ, 1),), "wr": ((ReqCmd.WRITE_FULL, 1),)}[os.environ.get("TRAFFIC", "mix")]

    def link_cfg(self):
        return RsPlCfg(lf=[(self.SIDE, q, *self.FAULT) for q in self.PLS])

    def scenario(self):
        self.ctl.hooks.append(RasHook())

    async def finish(self):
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
                                base=regions(self.sc.ids[s])[1], lines=24, num_vc=4, seed=SEED * 17 + i,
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
