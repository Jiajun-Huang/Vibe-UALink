"""Shared stimulus test suite for configurable layer-by-layer B2B verification.

The EXACT same stimulus (write/readback, mixed random reads/writes/WriteFull/partial/DW-granular,
and ADD/SWAP/CAS atomics in both directions A <-> B) runs unchanged across all 15 configurations:
  B2B_LAYER in {upli, tl, dl, rs, pl}  x  B2B_MODE in {vip2vip, vip2ip, ip2ip}
"""
from __future__ import annotations

import os

import cocotb
import pyuvm
from cocotb.triggers import gather
from pyuvm import ConfigDB, uvm_test

from ualink_vip.b2b import IDS, B2bEnv
from ualink_vip.seq_lib import UNICAST_MIX, UpliAtomicCheckSeq, UpliRandRwSeq, UpliWriteReadSeq
from ualink_vip.sys.common import clear_factory_overrides

LAYER = os.environ.get("B2B_LAYER", "upli")
MODE = os.environ.get("B2B_MODE", "vip2vip")
SEED = int(os.environ.get("SEED", "1"))


class B2bBaseTest(uvm_test):
    """Base test configuring B2bEnv from B2B_LAYER and B2B_MODE."""

    def build_phase(self):
        clear_factory_overrides()
        ConfigDB().set(self, "env*", "b2b_layer", LAYER)
        ConfigDB().set(self, "env*", "b2b_mode", MODE)
        ConfigDB().set(self, "env*", "b2b_seed", SEED)
        cov_tag = f"b2b_{LAYER}_{MODE}_{type(self).__name__}" if os.environ.get("COV_DIR") else None
        ConfigDB().set(None, "*", "cov_tag", cov_tag)
        self.env = B2bEnv("env", self)

    async def traffic(self):
        raise NotImplementedError

    async def run_phase(self):
        self.raise_objection()
        await self.env.wait_up()
        await self.traffic()
        await self.env.drain()
        self.drop_objection()


@pyuvm.test()
class B2bTrafficTest(B2bBaseTest):
    """Same bidirectional stimulus across all 5 layers and all 3 modes (vip2vip, vip2ip, ip2ip):
    1. Directed write + readback (all beat sizes 1..4)
    2. Mixed random reads, writes, WriteFull, partial DW-granular writes, and atomics
    3. Directed atomic ADD / SWAP / CAS read-modify-write verification
    """

    async def traffic(self):
        seq_a_wr = UpliWriteReadSeq("wr_a", num_ports=1, dst_id=IDS["b"], base=0x0000, seed=SEED)
        seq_b_wr = UpliWriteReadSeq("wr_b", num_ports=1, dst_id=IDS["a"], base=0x4000, seed=SEED + 1)
        await gather(
            seq_a_wr.start(self.env.agent("a_o").seqr),
            seq_b_wr.start(self.env.agent("b_o").seqr),
        )

        seq_a_mix = UpliRandRwSeq("mix_a", n=40, dst_ids=(IDS["b"],), cmds=UNICAST_MIX, seed=SEED + 10)
        seq_b_mix = UpliRandRwSeq("mix_b", n=40, dst_ids=(IDS["a"],), cmds=UNICAST_MIX, seed=SEED + 11)
        await gather(
            seq_a_mix.start(self.env.agent("a_o").seqr),
            seq_b_mix.start(self.env.agent("b_o").seqr),
        )

        seq_a_at = UpliAtomicCheckSeq("at_a", dst_id=IDS["b"], base=0x8000, seed=SEED + 20)
        seq_b_at = UpliAtomicCheckSeq("at_b", dst_id=IDS["a"], base=0xC000, seed=SEED + 21)
        await gather(
            seq_a_at.start(self.env.agent("a_o").seqr),
            seq_b_at.start(self.env.agent("b_o").seqr),
        )
