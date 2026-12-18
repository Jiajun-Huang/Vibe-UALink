"""UPLI VIP self-test (pyuvm): VIP Originator <-> VIP Completer on tb_upli_vip_b2b, no DUT.

Tests
  UpliSmokeTest      directed write + read-back on every port
  UpliRandTest       random reads / writes, small Completer buffers (credit back-pressure)
  UpliStressTest     N_STRESS requests against a slow, out-of-order Completer with error responses:
                     deep outstanding queues, Tag wrap, every response status
  UpliNoCreditTest   negative: a factory-overridden Originator driver ignores credits; the monitor must
                     report UPLI-CR-2 (run with CHK=0 so the SVA does not stop the simulation first)
  UpliBadDataTest    negative: a factory-overridden Completer corrupts read data; the scoreboard must
                     report SB-DATA-1
Environment: NUM_PORTS (1, 2, 4), SEED, N_REQ, N_STRESS; COV_DIR: where coverage is exported
(<test>_np<N>_s<seed>_<prefix>.yml; the negative tests export none).
"""
import os

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles
from pyuvm import ConfigDB, uvm_factory, uvm_test

from ualink_vip import UpliCfg
from ualink_vip.cfg import COMPLETER, ORIGINATOR
from ualink_vip.env import UpliEnv
from ualink_vip.seq_lib import UpliRandRwSeq, UpliWriteReadSeq
from ualink_vip.upli import UpliCompleterDriver, UpliOriginatorDriver

NP = int(os.environ.get("NUM_PORTS", "4"))
SEED = int(os.environ.get("SEED", "1"))
N_REQ = int(os.environ.get("N_REQ", "400"))
N_STRESS = int(os.environ.get("N_STRESS", "9000"))
ORIG_ID, COMP_ID = 7, 1


class _B2bTest(uvm_test):
    COMP_BUFS = {"req": (4, 1), "orig": (8, 1)}
    ORIG_BUFS = {"rd": (8, 1), "wr": (4, 1)}
    COMP_KW = {}                    # Completer knobs (UpliCfg fields)
    COVERAGE = True                 # export coverage (not for negative tests)

    def build_phase(self):
        orig = UpliCfg("u", role=ORIGINATOR, num_ports=NP, my_id=ORIG_ID, seed=SEED, rx_bufs=dict(self.ORIG_BUFS))
        comp = UpliCfg("u", role=COMPLETER, num_ports=NP, my_id=COMP_ID, seed=SEED + 1000,
                       rx_bufs=dict(self.COMP_BUFS), **self.COMP_KW)
        ConfigDB().set(None, "*", "upli_cfgs", [orig, comp])
        ConfigDB().set(None, "*", "cov_tag", f"{type(self).__name__}_np{NP}_s{SEED}" if self.COVERAGE else None)
        self.env = UpliEnv("env", self)

    async def run_phase(self):
        self.raise_objection()
        dut = cocotb.top
        cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
        dut.rst_n.value = 0
        await ClockCycles(dut.clk, 5)
        dut.rst_n.value = 1
        await self.stimulus(self.env.originator().seqr)
        await self.env.drain()
        self.finish()
        self.drop_objection()

    async def stimulus(self, seqr):
        raise NotImplementedError

    def finish(self):
        pass


@pyuvm.test()
class UpliSmokeTest(_B2bTest):
    async def stimulus(self, seqr):
        await UpliWriteReadSeq("wr_rd", num_ports=NP, dst_id=COMP_ID).start(seqr)


@pyuvm.test()
class UpliRandTest(_B2bTest):
    COMP_BUFS = {"req": (2, 1), "orig": (4, 0)}         # tight: the Originator waits for credits a lot
    ORIG_BUFS = {"rd": (4, 0), "wr": (4, 0)}            # and the Completer, on pool credits only

    async def stimulus(self, seqr):
        await UpliRandRwSeq("rw", n=N_REQ, dst_ids=(COMP_ID,), seed=SEED).start(seqr)


@pyuvm.test()
class UpliStressTest(_B2bTest):
    COMP_BUFS = {"req": (16, 4), "orig": (16, 2)}
    ORIG_BUFS = {"rd": (16, 2), "wr": (8, 2)}
    COMP_KW = dict(rsp_latency=(0, 400), rsp_in_order=False, rsp_err=0.05, rd_data_err=0.03)

    async def stimulus(self, seqr):
        await UpliRandRwSeq("rw", n=N_STRESS, dst_ids=(COMP_ID,), seed=SEED, lines=64).start(seqr)


class GreedyOriginatorDriver(UpliOriginatorDriver):
    """Error injection: once credit init is done, sends whenever it likes, credits or not."""

    def build_phase(self):
        super().build_phase()
        for tx in self.tx.values():
            tx.pick = lambda port, vc, n=1, tx=tx: vc if tx.m.init_complete[port] else None
            tx.spend = lambda port, cls: None


@pyuvm.test()
class UpliNoCreditTest(_B2bTest):
    COMP_BUFS = {"req": (1, 0), "orig": (4, 0)}
    COVERAGE = False

    def build_phase(self):
        uvm_factory().set_type_override_by_type(UpliOriginatorDriver, GreedyOriginatorDriver)
        super().build_phase()

    async def stimulus(self, seqr):
        await UpliRandRwSeq("rw", n=40, dst_ids=(COMP_ID,), seed=SEED).start(seqr)

    def finish(self):
        mon = self.env.agents[0].monitor
        hits = [e for e in mon.chk.errors if "[UPLI-CR-2]" in e]
        assert hits, "the monitor did not catch beats sent without credits"
        self.logger.info(f"negative test: monitor reported {len(hits)} x UPLI-CR-2 as expected")
        for a in self.env.agents:                          # expected errors: do not fail check_phase
            a.monitor.chk.errors.clear()


class CorruptCompleterDriver(UpliCompleterDriver):
    """Error injection: every 5th read returns one flipped data bit."""

    n = 0

    def make_response(self, p, hdr, beats):
        r = super().make_response(p, hdr, beats)
        if isinstance(r, list):
            CorruptCompleterDriver.n += 1
            if CorruptCompleterDriver.n % 5 == 0:
                r[-1].data ^= 1 << 100
        return r


@pyuvm.test()
class UpliBadDataTest(_B2bTest):
    COVERAGE = False

    def build_phase(self):
        uvm_factory().set_type_override_by_type(UpliCompleterDriver, CorruptCompleterDriver)
        super().build_phase()

    async def stimulus(self, seqr):
        await UpliRandRwSeq("rw", n=200, dst_ids=(COMP_ID,), seed=SEED, lines=8).start(seqr)

    def finish(self):
        sb = self.env.sb["u"][0]
        assert sb.chk.errors, "the scoreboard did not catch corrupted read data"
        self.logger.info(f"negative test: scoreboard reported {len(sb.chk.errors)} x SB-DATA-1 as expected")
        sb.chk.errors.clear()
