"""Responses must keep returning during a long one-way write stream (CS 2.7.8), two RTL TLs back to back.

VIP accelerator a writes 64-byte lines to accelerator b as fast as its credits allow; b answers every write within
a few cycles. The test measures how long the Originator waits between two Write Responses.
"""
import os

import cocotb
import pyuvm
from cocotb.triggers import FallingEdge

from efficiency_tests import BurstStreamSeq, EffBaseTest
from ualink._gen import ReqCmd
from ualink_vip.b2b import IDS
from ualink_vip.checks import Checker

LIMIT = 200                                    # cycles


@pyuvm.test()
class ResponseProgressTest(EffBaseTest):
    WORKLOAD = "wr64"

    async def measure(self):
        chk = Checker(self.logger, "system")
        top, n = cocotb.top, int(os.environ.get("N_WRITES", "600"))
        seq = cocotb.start_soon(BurstStreamSeq("run", ReqCmd.WRITE_FULL, nb=1, n=n, dst_id=IDS["b"]).start(
            self.env.agent("a_o").seqr))
        reqs = rsps = cyc = last = 0
        worst = (0, 0, 0)
        while rsps < n:
            await FallingEdge(top.clk)
            cyc += 1
            reqs += int(top.a_o_req_vld.value)
            if reqs <= rsps:
                last = cyc
            if int(top.a_o_wr_vld.value):
                rsps += 1
                worst = max(worst, (cyc - last, rsps, reqs))
                last = cyc
            assert cyc < 50 * n
        await seq
        self.logger.info(f"{n} writes in {cyc} cycles; longest wait for the next Write Response {worst[0]} cycles, "
                         f"before response {worst[1]}, with {worst[2]} writes issued")
        if worst[0] > LIMIT:
            chk.fail("TL-FC-2", f"no Write Response for {worst[0]} cycles with {worst[2] - worst[1] + 1} writes "
                     f"outstanding: b holds the responses and gets no Response credits back")
        self.errors = chk.errors

    def check_phase(self):
        assert not self.errors, self.errors[0]
