"""Quantitative bandwidth and protocol efficiency tests across the UALink stack.

Runs sustained, back-to-back saturated traffic (zero VIP gap, zero credit delay, generous credits)
on B2bEnv and measures steady-state efficiency at every layer:
  - UPLI / cycle throughput   useful payload bytes / (elapsed_cycles * 64 B)
  - TL packing efficiency     useful payload bytes / (delta_tl_flits * 64 B)
  - DL framing efficiency     (delta_tl_flits * 64 B) / (delta_dl_flits * 640 B)
  - PL / PMA wire efficiency  useful payload bytes / (delta_pma_cws * 680 B)   [5440b RS(544,514) cw]

Workloads:
  EffWrite256Test   sustained 256 B WriteFull bursts (4 beats/req, address-cache hits)
  EffWrite64Test    sustained 64 B WriteFull bursts (1 beat/req, stresses header compression)
  EffRead256Test    sustained 256 B Read bursts (4 beats/rsp, reverse data-path efficiency)
  EffBidir256Test   full-duplex simultaneous 256 B WriteFull A->B and B->A
"""
from __future__ import annotations

import os
import random

import cocotb
import pyuvm
from cocotb.triggers import FallingEdge, gather
from pyuvm import ConfigDB, uvm_sequence, uvm_test

from ualink._gen import ReqCmd
from ualink_vip.b2b import IDS, B2bEnv
from ualink_vip.sys.common import clear_factory_overrides
from ualink_vip.upli.items import ALL_BE, UpliReqItem

LAYER = os.environ.get("EFF_LAYER", "pl")
MODE = os.environ.get("EFF_MODE", "ip2ip")
SEED = int(os.environ.get("SEED", "1"))
AM_PERIOD = int(os.environ.get("RS_AM_PERIOD", "256"))
RM_PERIOD = int(os.environ.get("RS_RM_PERIOD", "128"))
TL_REQ_Q = int(os.environ.get("TL_REQ_Q", "32"))
TL_RSP_Q = int(os.environ.get("TL_RSP_Q", "32"))
TL_REQ_DATA = int(os.environ.get("TL_REQ_DATA", "128"))
TL_RSP_DATA = int(os.environ.get("TL_RSP_DATA", "128"))

# Minimum efficiency floors (payload_B / wire_B or payload_B / (cycles * 64B)) grounded in UALink 2.0
# framing ceilings and link BDP (TL_REQ_Q=32, TL_REQ_DATA=128):
#   - UPLI: ~97% saturated on all burst sizes
#   - TL:   ~85-95% on 256 B (compressed req + 4 data beats), ~50-67% on 64 B, ~60-88% on bidir (+ WrRsp/FC)
#   - DL:   628/640 = 98.1% frame ceiling; sustained >= 70% on 256 B bursts (and >= 30% on CMD-BDP-limited 64 B)
#   - PMA:  RS(544,514) 94.5% x 256/257 x DL x TL -> >= 55% wire efficiency on sustained 256 B bursts
MIN_EFF = {
    # (workload, layer): (min_upli_cyc_eff, min_tl_eff, min_dl_eff, min_wire_eff)
    ("wr256", "upli"): (0.90, None, None, None),
    ("wr256", "tl"):   (0.82, 0.84, None, None),
    ("wr256", "dl"):   (0.65, 0.80, 0.72, None),
    ("wr256", "pl"):   (0.60, 0.80, 0.65, 0.55),
    ("wr64",  "upli"): (0.90, None, None, None),
    ("wr64",  "tl"):   (0.45, 0.50, None, None),
    ("wr64",  "dl"):   (0.18, 0.60, 0.28, None),
    ("wr64",  "pl"):   (0.17, 0.60, 0.25, 0.16),
    ("rd256", "upli"): (0.90, None, None, None),
    ("rd256", "tl"):   (0.85, 0.90, None, None),
    ("rd256", "dl"):   (0.65, 0.88, 0.68, None),
    ("rd256", "pl"):   (0.60, 0.85, 0.65, 0.55),
    ("bidir", "upli"): (0.90, None, None, None),
    ("bidir", "tl"):   (0.80, 0.82, None, None),
    ("bidir", "dl"):   (0.50, 0.60, 0.72, None),
    ("bidir", "pl"):   (0.40, 0.50, 0.48, 0.38),
}


class BurstStreamSeq(uvm_sequence):
    """Generates `n` back-to-back requests of fixed command and beat count within one 20-bit address page."""

    def __init__(self, name, cmd, nb: int, n: int, dst_id: int, base: int = 0x10_0000, seed: int = 1):
        super().__init__(name)
        self.cmd, self.nb, self.n, self.dst_id, self.base = cmd, nb, n, dst_id, base
        self.rng = random.Random(seed)

    async def body(self):
        is_wr = self.cmd == ReqCmd.WRITE_FULL
        for i in range(self.n):
            addr = self.base + ((i * 64 * self.nb) & 0xFF00)
            kw = dict(cmd=self.cmd, addr=addr, nb=self.nb, dst_id=self.dst_id, vc=i & 3, port=0)
            if is_wr:
                kw["data"] = [self.rng.getrandbits(512) for _ in range(self.nb)]
                kw["byte_en"] = [ALL_BE] * self.nb
            it = UpliReqItem("eff", **kw)
            await self.start_item(it)
            await self.finish_item(it)


class EffBaseTest(uvm_test):
    """Configures B2bEnv with generous credits and zero artificial VIP stalls to measure true efficiency."""

    WORKLOAD = ""

    def build_phase(self):
        clear_factory_overrides()
        ConfigDB().set(self, "env*", "b2b_layer", LAYER)
        ConfigDB().set(self, "env*", "b2b_mode", MODE)
        ConfigDB().set(self, "env*", "b2b_seed", SEED)
        ConfigDB().set(self, "env*", "b2b_am", AM_PERIOD)
        ConfigDB().set(self, "env*", "b2b_rm", RM_PERIOD)
        ConfigDB().set(self, "env*", "b2b_group", 2)
        ConfigDB().set(self, "env*", "b2b_tl_credits", dict(
            req_q=TL_REQ_Q, rsp_q=TL_RSP_Q, req_data=TL_REQ_DATA, rsp_data=TL_RSP_DATA,
        ))
        ConfigDB().set(self, "env*", "b2b_upli_bufs", dict(
            req_pool=16, orig_pool=32, rd_pool=32, wr_pool=16, vc_bufs=4,
        ))
        ConfigDB().set(self, "env*", "b2b_sc", dict(
            rsp_latency=(1, 1),
            credit_delay=(0, 0),
            gap=0.0,
            orig_bufs={"rd": (32, 4), "wr": (16, 4)},
            comp_bufs={"req": (16, 4), "orig": (32, 4)},
        ))
        self.env = B2bEnv("env", self)

    async def _wait_active_done(self):
        """Wait until all active requests complete with 1-cycle precision (no 50-cycle drain idle tail)."""
        clk = cocotb.top.clk
        while any(a.monitor.outstanding or not a.idle() for a in self.env.agents):
            await FallingEdge(clk)

    def _snapshot(self):
        st = self.env.ctl.stats
        return (
            self.env.ctl.c,
            dict(st["tl_flits"]),
            dict(st["dl_flits"]),
            dict(st["dl_payload"]),
            dict(st["pma_cws"]),
        )

    def _check_efficiency(self, payload_bytes: int, s0, s1, data_side: str):
        c0, tl0, dl0, dp0, cw0 = s0
        c1, tl1, dl1, dp1, cw1 = s1
        cycles = max(1, c1 - c0)
        upli_eff = payload_bytes / (cycles * 64.0)

        d_tl = tl1[data_side] - tl0[data_side]
        d_dl = dl1[data_side] - dl0[data_side]
        d_dp = dp1[data_side] - dp0[data_side]
        d_cw = cw1[data_side] - cw0[data_side]

        tl_eff = (payload_bytes / (d_tl * 64.0)) if d_tl > 0 else None
        dl_eff = ((d_tl * 64.0) / (d_dl * 640.0)) if d_dl > 0 else None
        dl_pay_ratio = (d_dp / d_dl) if d_dl > 0 else None
        wire_eff = (payload_bytes / (d_cw * 680.0)) if d_cw > 0 else None

        fmt = lambda x: f"{100.0 * x:.1f}%" if x is not None else "n/a"  # noqa: E731
        self.logger.info(
            f"EFF [{self.WORKLOAD} {LAYER}/{MODE}] payload={payload_bytes} B cycles={cycles} "
            f"({payload_bytes / cycles:.2f} B/cyc, UPLI={fmt(upli_eff)}) | "
            f"TL={fmt(tl_eff)} ({d_tl} flits) | DL={fmt(dl_eff)} (payload_flits={fmt(dl_pay_ratio)}, {d_dl} flits) | "
            f"PMA_WIRE={fmt(wire_eff)} ({d_cw} cws)"
        )

        min_upli, min_tl, min_dl, min_wire = MIN_EFF[(self.WORKLOAD, LAYER)]
        assert upli_eff >= min_upli, f"{self.WORKLOAD} {LAYER}/{MODE}: UPLI eff {upli_eff:.3f} < {min_upli}"
        if min_tl is not None:
            assert tl_eff is not None and tl_eff >= min_tl, \
                f"{self.WORKLOAD} {LAYER}/{MODE}: TL eff {tl_eff} < {min_tl}"
        if min_dl is not None:
            assert dl_eff is not None and dl_eff >= min_dl, \
                f"{self.WORKLOAD} {LAYER}/{MODE}: DL eff {dl_eff} < {min_dl}"
        if min_wire is not None:
            assert wire_eff is not None and wire_eff >= min_wire, \
                f"{self.WORKLOAD} {LAYER}/{MODE}: PMA wire eff {wire_eff} < {min_wire}"

    async def measure(self):
        raise NotImplementedError

    async def run_phase(self):
        self.raise_objection()
        await self.env.wait_up()
        await self.measure()
        await self.env.drain()
        self.drop_objection()


@pyuvm.test()
class EffWrite256Test(EffBaseTest):
    """Sustained 256 B WriteFull stream (4 beats/req) measuring UPLI, TL, DL, and PMA wire efficiency."""

    WORKLOAD = "wr256"

    async def measure(self):
        # Warm up address cache & pipeline
        await BurstStreamSeq("warm", ReqCmd.WRITE_FULL, nb=4, n=4, dst_id=IDS["b"], seed=SEED).start(
            self.env.agent("a_o").seqr
        )
        await self._wait_active_done()
        n = 128
        s0 = self._snapshot()
        await BurstStreamSeq("run", ReqCmd.WRITE_FULL, nb=4, n=n, dst_id=IDS["b"], seed=SEED + 1).start(
            self.env.agent("a_o").seqr
        )
        await self._wait_active_done()
        s1 = self._snapshot()
        self._check_efficiency(n * 256, s0, s1, data_side="a")


@pyuvm.test()
class EffWrite64Test(EffBaseTest):
    """Sustained 64 B WriteFull stream (1 beat/req) stressing TL header compression efficiency."""

    WORKLOAD = "wr64"

    async def measure(self):
        await BurstStreamSeq("warm", ReqCmd.WRITE_FULL, nb=1, n=4, dst_id=IDS["b"], seed=SEED).start(
            self.env.agent("a_o").seqr
        )
        await self._wait_active_done()
        n = 128
        s0 = self._snapshot()
        await BurstStreamSeq("run", ReqCmd.WRITE_FULL, nb=1, n=n, dst_id=IDS["b"], seed=SEED + 2).start(
            self.env.agent("a_o").seqr
        )
        await self._wait_active_done()
        s1 = self._snapshot()
        self._check_efficiency(n * 64, s0, s1, data_side="a")


@pyuvm.test()
class EffRead256Test(EffBaseTest):
    """Sustained 256 B Read stream (4 beats/rsp) measuring reverse-path read data efficiency."""

    WORKLOAD = "rd256"

    async def measure(self):
        # Pre-populate lines and warm up address cache
        await BurstStreamSeq("prep", ReqCmd.WRITE_FULL, nb=4, n=8, dst_id=IDS["b"], seed=SEED).start(
            self.env.agent("a_o").seqr
        )
        await self._wait_active_done()
        n = 128
        s0 = self._snapshot()
        await BurstStreamSeq("run", ReqCmd.READ, nb=4, n=n, dst_id=IDS["b"], seed=SEED + 3).start(
            self.env.agent("a_o").seqr
        )
        await self._wait_active_done()
        s1 = self._snapshot()
        # Read data returns from side B -> side A
        self._check_efficiency(n * 256, s0, s1, data_side="b")


@pyuvm.test()
class EffBidir256Test(EffBaseTest):
    """Full-duplex simultaneous 256 B WriteFull streams A->B and B->A."""

    WORKLOAD = "bidir"

    async def measure(self):
        await gather(
            BurstStreamSeq("wa", ReqCmd.WRITE_FULL, nb=4, n=4, dst_id=IDS["b"], base=0x10_0000, seed=SEED).start(
                self.env.agent("a_o").seqr
            ),
            BurstStreamSeq("wb", ReqCmd.WRITE_FULL, nb=4, n=4, dst_id=IDS["a"], base=0x20_0000, seed=SEED + 1).start(
                self.env.agent("b_o").seqr
            ),
        )
        await self._wait_active_done()
        n = 128
        s0 = self._snapshot()
        await gather(
            BurstStreamSeq("ra", ReqCmd.WRITE_FULL, nb=4, n=n, dst_id=IDS["b"], base=0x10_0000, seed=SEED + 4).start(
                self.env.agent("a_o").seqr
            ),
            BurstStreamSeq("rb", ReqCmd.WRITE_FULL, nb=4, n=n, dst_id=IDS["a"], base=0x20_0000, seed=SEED + 5).start(
                self.env.agent("b_o").seqr
            ),
        )
        await self._wait_active_done()
        s1 = self._snapshot()
        self._check_efficiency(n * 256, s0, s1, data_side="a")
        self._check_efficiency(n * 256, s0, s1, data_side="b")
