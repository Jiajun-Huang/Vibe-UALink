"""A write Request with a control parity error at station a (CS 3.1.2, 3.1.4.2; ras_notes A5): the Request is dropped at
the boundary and Drop Mode begins; its data beats were good. No other write may ever arrive with that data.

LostReqDropTest     up to Drop Mode
LostReqClearTest    then firmware clears Drop Mode (ras_clr) and writes run again; the link stays up
LostReqResetTest    the same, with a link reset (CS 3.1.4.3) before firmware clears Drop Mode
NoLossResetTest     control: the link reset and the recovery without a lost Request
"""
import cocotb
import pyuvm
from cocotb.triggers import ClockCycles, FallingEdge

from accel_tests import AccelTest, Inject
from station_tests import NP, SEED, ReqCmd, all_up
from ualink_vip.apb import field, val
from ualink_vip.seq_lib import UpliRandRwSeq
from ualink_vip.sys.station import regions

WRITES = ((ReqCmd.WRITE, 1), (ReqCmd.WRITE_FULL, 1))
LIMIT = 60000


@pyuvm.test()
class LostReqDropTest(AccelTest):
    N = 300
    CMDS = WRITES
    SC = dict(allow_drop=True, allow_resets=True, watchdog=8000 * NP, cr4_skip={"a_o": ("req",), "b_o": ("req", "orig")})

    def scenario(self):
        self.ctl.hooks.append(Inject("a", 3300 * NP, 2))

    async def finish(self):
        v, _ = await self.fw["a"].rd("RAS_STATUS")
        assert field(v, "ras_ctl_err") == 1, f"no control error: RAS_STATUS {v:#x}"
        self.logger.info(f"Drop Mode; {len(self.chk.errors)} errors")
        assert not self.chk.errors, self.chk.errors[0]


@pyuvm.test()
class LostReqResetTest(LostReqDropTest):
    RESET = True

    async def finish(self):
        dut, link = cocotb.top, self.ctl.link
        if self.RESET:
            n0 = dict(link.resets)
            lk = link.link[("a", 0)]
            lk.lf.append((lk.t + 100, 1200))
            for _ in range(LIMIT):
                await FallingEdge(dut.clk)
                if all(link.resets[(s, 0)] > n0.get((s, 0), 0) for s in "ab") and all_up():
                    break
            else:
                raise AssertionError("no link reset, or the link did not come back")
        await ClockCycles(dut.clk, 6000)
        for s in "ab":
            await self.fw[s].wr("PAR_ERR", 0x7FFFF)
            await self.fw[s].wr("CTRL", val(ras_clr=1))
            v, _ = await self.fw[s].rd("RAS_STATUS")
            assert field(v, "ras_drop") == 0, f"{s}: RAS_STATUS {v:#x}"
        drv = {s: self.agent(f"{s}_o").driver for s in "ab"}
        for s in "ab":
            drv[s].iso = None
            self.agent(f"{s}_o").monitor.iso_cycle = None
        for i, s in enumerate("ab"):
            await UpliRandRwSeq(f"after_{s}", n=40, dst_ids=(self.sc.ids[self.env.peer(s)],),
                                base=regions(self.sc.ids[s])[1], lines=24, num_vc=4, seed=SEED * 17 + i,
                                cmds=WRITES).start(self.env.originator(f"{s}_o").seqr)
        for _ in range(LIMIT):
            await FallingEdge(dut.clk)
            if not any(d.q[p] or d.rem[p] or d.tags[p] for d in drv.values() for p in range(NP)):
                break
        await ClockCycles(dut.clk, 500)
        late = {s: d.iso for s, d in drv.items() if d.iso}
        if late:
            self.chk.fail("SYS-LINK-2", f"writes without a response after the recovery: {late}")
        assert not self.chk.errors, self.chk.errors[0]


@pyuvm.test()
class LostReqClearTest(LostReqResetTest):
    RESET = False


@pyuvm.test()
class NoLossResetTest(LostReqResetTest):
    def scenario(self):
        pass
