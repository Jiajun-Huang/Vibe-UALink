"""Two-station system tests (pyuvm): VIP accelerators on both UPLI sides of both stations (StationEnv),
random traffic both ways on every port at once, over a link model chosen by TB:

  pair   tb_station_pair   DL-PL interface (StationPl)
  rs     tb_station_rs     RS-PCS interface, 64B/66B (RsPl)
  resil  tb_station_rs     DL_RESIL = 1: each DL on two PLs (RsPl, resil)
  phy    tb_station_phy    PMA interface, real PCS + RS-FEC (PmaPl); PHY_RESIL = 1 with DL_RESIL = 1
  accel  tb_accel          ualink_accel (station + PCS + FEC + UPLI parity + APB registers), register-level
                           firmware only (accel_tests.py)

Every test checks every UPLI rule on all four interfaces, read data against what was written (per interface
scoreboard), every request arriving unchanged at the accelerator it names in 2.7.9 order, every DL flit each
DL transmits (DL-TX-*), and at the end the stations' status (SYS-*). Scenarios run as generators stepped
once per cycle by the station control (Flow), or after the traffic (finish).

Environment: NUM_PORTS, SEED, N_REQ (requests per accelerator; 0: the test's own), TB, SEC, DL_R2V,
STRESS_REQ.
"""
from __future__ import annotations

import os
import random

from functools import partial

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge
from pyuvm import ConfigDB, uvm_test

from port_bufs import NEED, rand_port_bufs
from ualink._gen import ReqCmd
from ualink.dl.flit import DlFlit
from ualink.pl.rs import SH_DATA
from ualink.upli.credit import parse_sv_bufs
from ualink_vip.checks import Checker
from ualink_vip.pl import PlCfg, PmaPl, RsPl, RsPlCfg, StationPl
from ualink_vip.seq_lib import FULL_MIX, RW_MIX, UpliRandRwSeq
from ualink_vip.sys.station import StationCfg, StationEnv, regions, sub_states

NP = int(os.environ.get("NUM_PORTS", "2"))
SEED = int(os.environ.get("SEED", "1"))
N_REQ = int(os.environ.get("N_REQ", "0"))
TB = os.environ.get("TB", "pair")
SEC = os.environ.get("SEC", "0") == "1"
R2V = int(os.environ.get("DL_R2V", "3"))
RESIL = TB == "resil" or os.environ.get("DL_RESIL", "0") == "1"
PHY = TB in ("phy", "accel")
STRESS_REQ = int(os.environ.get("STRESS_REQ", "400"))
ALL = (1 << NP) - 1
BASIC = ((ReqCmd.READ, 2), (ReqCmd.WRITE, 1), (ReqCmd.WRITE_FULL, 1))


def dut_bufs():
    """The stations' receive buffers per channel, from the build parameters (srcs.STATION_PARAMS)."""
    out = {}
    for ch in ("REQ", "ORIG", "RD", "WR"):
        if table := os.environ.get(f"UPLI_{ch}_BUFS"):
            out[ch.lower()] = [(r[4], tuple(r[:4])) for r in parse_sv_bufs(table)]
        elif pool := os.environ.get(f"UPLI_{ch}_POOL"):
            n = int(os.environ.get("UPLI_NUM_VC", "4"))
            out[ch.lower()] = (int(pool), tuple(int(os.environ["UPLI_VC"]) if v < n else 0 for v in range(4)))
    return out


def link_factory(cfg):
    if TB == "pair":
        return lambda dut, rng, chk: StationPl(dut, NP, R2V, cfg, rng, chk, auth=SEC)
    if TB in ("rs", "resil"):
        return lambda dut, rng, chk: RsPl(dut, NP, cfg, rng, chk, resil=RESIL, auth=SEC)
    if TB == "phy":
        return lambda dut, rng, chk: PmaPl(dut, NP, cfg, rng, chk, resil=RESIL, auth=SEC)
    raise ValueError(TB)


def sig(s, n):
    return int(getattr(cocotb.top, f"{s}_{n}").value)


def link_states():
    return {(s, p): sig(s, "link_state") >> (2 * p) & 3 for s in "ab" for p in range(NP)}


def all_up():
    return all(sig(s, "link_up") == ALL for s in "ab")


# ---------------------------------------------------------------------------------------------- scenarios
class Flow:
    """A scenario generator stepped once per cycle by the station control (a hook)."""

    def __init__(self, gen):
        self.gen, self.done, self.error = gen, False, None

    def __call__(self, cyc):
        if not self.done:
            try:
                next(self.gen)
            except StopIteration:
                self.done = True
            except AssertionError as e:
                self.error, self.done = e, True


def wait(cond, n, what):
    for _ in range(n):
        if cond():
            return
        yield
    raise AssertionError(f"timeout waiting for {what}")


def pause(n):
    for _ in range(n):
        yield


class StationTest(uvm_test):
    """Subclasses set the class attributes; scenario() returns a generator for Flow (or None); finish()
    runs after the traffic has drained."""
    N = 60                          # requests per accelerator
    CMDS = BASIC
    DW = 0.0                        # doubleword-granular requests
    POISON = 0.0                    # chance of poisoning a write OrigData beat
    SC = {}                         # StationCfg fields
    MAX_CYCLES = 400000
    NUM_VC = 4                      # VCs the requests use
    EARLY_END_CHECK = False         # check the stations' status before finish() (it disturbs them)

    def link_cfg(self):
        return PlCfg() if TB == "pair" else RsPlCfg()

    def make_link(self):
        return link_factory(self.link_cfg())

    def build_phase(self):
        cocotb.top.rst_n.value = 0              # before any component looks at the DUT (tests share a sim)
        kw = dict(np=NP, sec=SEC, seed=SEED, resil=RESIL, start_at=1000 if SEC else 0,
                  dut_bufs=dut_bufs())
        kw.update(self.SC)
        self.sc = StationCfg(link=self.make_link(), **kw)
        ConfigDB().set(None, "*", "station_cfg", self.sc)
        cov_tag = f"st_{TB}_np{NP}_sec{int(SEC)}_{type(self).__name__}" if os.environ.get("COV_DIR") else None
        ConfigDB().set(None, "*", "cov_tag", cov_tag)
        self.env = StationEnv("env", self)
        self.chk = Checker(self.logger, "test")

    async def run_phase(self):
        self.raise_objection()
        dut = cocotb.top
        cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
        await ClockCycles(dut.clk, 5)
        dut.rst_n.value = 1
        self.ctl = self.env.ctl
        gen = self.scenario()
        flow = Flow(gen) if gen is not None else None
        if flow:
            self.ctl.hooks.append(flow)
        if self.sc.start_at:
            await ClockCycles(dut.clk, self.sc.start_at)
        seqs = [cocotb.start_soon(seq.start(self.env.originator(f"{s}_o").seqr)) for s, seq in self.traffic()]
        for t in seqs:
            await t
        await self.env.drain(timeout=self.MAX_CYCLES)
        await FallingEdge(dut.clk)                  # finish() drives pins at falling edges, as the hooks do
        while not self.ctl.hooks_done():
            await FallingEdge(dut.clk)
        if flow and flow.error:
            raise flow.error
        if self.EARLY_END_CHECK:
            self.ctl.end_check()
        await self.finish()
        if not self.ctl.checked:
            self.ctl.end_check()
        self.drop_objection()

    def scenario(self):
        return None

    def traffic(self):
        """(station, request sequence) pairs that run at the same time."""
        for i, s in enumerate("ab"):
            yield s, UpliRandRwSeq(f"rw_{s}", n=N_REQ or self.N, dst_ids=(self.sc.ids[self.env.peer(s)],),
                                   base=regions(self.sc.ids[s])[0], lines=24, num_vc=self.NUM_VC, seed=SEED * 13 + i,
                                   cmds=self.CMDS, dw=self.DW, poison=self.POISON)

    async def finish(self):
        pass

    def agent(self, prefix):
        return self.env.agent(prefix)

    def check_phase(self):
        assert not self.chk.errors, self.chk.errors[0]


# ---------------------------------------------------------------------------------------------- traffic
@pyuvm.test()
class StationCleanTest(StationTest):
    """Clean channel (lane skew between PLs with Link Resiliency or at the PMA)."""

    def link_cfg(self):
        if TB == "pair":
            return PlCfg()
        return RsPlCfg(skew={1: 3, 2: 1} if RESIL else ({1: 2, 3: 1} if PHY else {}))

    async def finish(self):
        link = self.ctl.link
        if RESIL:
            for k, n in link.pl_flits.items():
                if n <= 100:
                    self.chk.fail("SYS-LINK-1", f"PL {k} carried only {n} DL flits")
        if TB == "phy":
            cnt = fec_ok(self, link)
            if any(c != (0, 0, 0) for c in cnt.values()):
                self.chk.fail("SYS-ERR-1", f"FEC counters {cnt} on a clean channel")
            for s in "ab":
                if sig(s, "pcs_lock") != (1 << link.npl) - 1:
                    self.chk.fail("SYS-LINK-1", f"{s}: pcs_lock {sig(s, 'pcs_lock'):#x}")


@pyuvm.test()
class StationMixTest(StationTest):
    """Every read / write kind the VIP makes: partial writes (sparse byte enables), multicast writes,
    doubleword-granular starts and lengths."""
    N = 120
    CMDS = RW_MIX
    DW = 0.3


@pyuvm.test()
class StationAtomicTest(StationTest):
    """Atomics through the stations, executed by the VIP memory (results checked)."""
    N = 120
    CMDS = FULL_MIX
    SC = dict(rsp_errors_ok=True)           # unsupported atomic kinds: the memory answers TARGET_ABORT

    async def finish(self):
        if not sum(sb.n_atomic for sb, _ in self.env.sb.values()):
            self.chk.fail("SB-DATA-1", "no atomic answered")


@pyuvm.test()
class StationStressOooTest(StationTest):
    """Full command mix (partial DW writes, atomics, poisoned writes) against a slow, out-of-order
    Completer with error responses, DataError, and single-beat read responses."""
    N = 120
    CMDS = FULL_MIX
    DW = 0.35
    POISON = 0.04
    SC = dict(
        rsp_errors_ok=True,
        poison_ok=True,
        comp_kw=dict(rsp_latency=(0, 80), rsp_in_order=False, rsp_err=0.05, rd_data_err=0.04, rd_single_beat=0.25),
    )

    async def finish(self):
        if not sum(sb.n_atomic for sb, _ in self.env.sb.values()):
            self.chk.fail("SB-DATA-1", "no atomic answered")
        if not sum(sb.n_err_rsp for sb, _ in self.env.sb.values()):
            self.chk.fail("SB-RSP-1", "no error or poisoned response exercised")


@pyuvm.test()
class StationTightCreditTest(StationTest):
    """Pool-only tight credit budgets on every UPLI channel with DW writes and single-beat read responses."""
    N = 120
    CMDS = RW_MIX
    DW = 0.3
    SC = dict(
        orig_bufs={"rd": (4, 0), "wr": (1, 0)},
        comp_bufs={"req": (1, 0), "orig": (4, 0)},
        comp_kw=dict(rsp_latency=(0, 30), rsp_in_order=False, rd_single_beat=0.25),
    )


@pyuvm.test()
class StationMixedCreditTest(StationTest):
    """CS 2.6: 2 pool + 2 VC credits = 4 total per port/VC; multi-beat transfers must mix VC and pool credits
    across beats instead of deadlocking when neither class alone holds 4 credits."""
    N = 80
    CMDS = RW_MIX
    DW = 0.3
    MAX_CYCLES = 40000
    SC = dict(
        orig_bufs={"rd": (2, 2), "wr": (1, 1)},
        comp_bufs={"req": (1, 1), "orig": (2, 2)},
    )


def rand_bufs(rng, need, num_vc):
    """(pool credits, credits per VC) of one channel: pool only, VC only or both; each VC reaches `need`."""
    kind = rng.choice(("pool", "vc", "mixed"))
    if kind == "pool":
        return rng.randint(need, need + 3), 0
    if kind == "vc":
        return 0, rng.randint(need, need + 2)
    pool = rng.randint(1, need + 1)
    return pool, max(1, need - pool) + rng.randint(0, 1)


@pyuvm.test()
class StationRandCreditTest(StationTest):
    """CS 2.6: UPLI_NUM_VC VCs in use, and random pool-only / VC-only / mixed accelerator credits per channel.
    The station's own credits are the UPLI_*_POOL / UPLI_VC parameters."""
    N = 150
    CMDS = RW_MIX
    DW = 0.2
    NUM_VC = int(os.environ.get("UPLI_NUM_VC", "4"))
    MAX_CYCLES = 100000

    def build_phase(self):
        rng = random.Random(SEED * 101 + self.NUM_VC)
        bufs = {ch: rand_bufs(rng, need, self.NUM_VC) for ch, need in (("rd", 4), ("wr", 1), ("req", 1), ("orig", 4))}
        self.SC = dict(orig_bufs={c: bufs[c] for c in ("rd", "wr")}, comp_bufs={c: bufs[c] for c in ("req", "orig")},
                       orig_kw=dict(num_vc=self.NUM_VC), max_delay=rng.choice([0, 6, 40]),
                       comp_kw=dict(num_vc=self.NUM_VC, rsp_latency=(0, 30), rsp_in_order=False))
        self.logger.info(f"SEED {SEED} NUM_VC {self.NUM_VC} accelerator buffers (pool, per VC): {bufs}")
        super().build_phase()


@pyuvm.test()
class StationPortCreditTest(StationTest):
    """CS 2.6: credits are per port, and counts need not be equal across ports or VCs. The accelerators release
    a different set on every port (pool only, VC only, mixed, one-VC-heavy) and the stations do too
    (test_station_port_credits); full mix both ways on every port at once."""
    N = 150
    CMDS = FULL_MIX
    DW = 0.3
    MAX_CYCLES = 60000
    SC = dict(
        rsp_errors_ok=True,             # unsupported atomic kinds: TARGET_ABORT
        orig_bufs={"rd": [(4, 0), (0, (4, 5, 6, 7)), (3, (1, 2, 4, 1)), (8, (0, 3, 0, 1))],
                   "wr": [(1, 0), (0, (1, 2, 4, 1)), (2, (0, 4, 0, 1)), (1, (3, 0, 0, 0))]},
        comp_bufs={"req": [(0, (1, 2, 1, 4)), (1, 0), (2, (0, 4, 0, 1)), (5, (1, 0, 2, 0))],
                   "orig": [(0, (4, 4, 8, 5)), (4, 0), (2, (2, 3, 4, 6)), (9, (0, 1, 0, 2))]},
        comp_kw=dict(rsp_latency=(0, 30), rsp_in_order=False, rd_single_beat=0.25),
    )


@pyuvm.test()
class StationRandPortCreditTest(StationTest):
    """CS 2.6: random credits per port and per VC on the accelerators; the stations' own tables are random build
    parameters (test_station_random_port_credits). Traffic on every VC, both ways, on every port."""
    N = 200
    CMDS = FULL_MIX
    DW = 0.2
    MAX_CYCLES = 100000

    def build_phase(self):
        rng = random.Random(SEED * 977 + NP)
        shape = os.environ["SHAPE"]
        bufs = {ch: rand_port_bufs(rng, shape, n) for ch, n in NEED.items()}
        self.SC = dict(rsp_errors_ok=True, max_delay=rng.choice([0, 6, 40]),
                       orig_bufs={c: bufs[c] for c in ("rd", "wr")}, comp_bufs={c: bufs[c] for c in ("req", "orig")},
                       comp_kw=dict(rsp_latency=(0, 30), rsp_in_order=False, rd_single_beat=0.25))
        self.logger.info(f"SEED {SEED} {shape} NUM_PORTS {NP}: stations {dut_bufs()}, accelerators {bufs}")
        super().build_phase()


@pyuvm.test()
class StationVcSubsetTest(StationTest):
    """CS 2.6: a port may leave VCs without buffers. Each port carries its own set of VCs on all four channels
    (test_station_vc_subsets); traffic uses exactly those, both ways, and all of it completes."""
    N = 100                         # per port and direction
    CMDS = FULL_MIX
    DW = 0.2
    MAX_CYCLES = 100000
    SC = dict(rsp_errors_ok=True, comp_kw=dict(rsp_latency=(0, 30), rsp_in_order=False))

    def vcs(self, p):
        """The VCs that every channel of port p can carry."""
        return [v for v in range(4) if all(b[p][0] or b[p][1][v] for b in dut_bufs().values())]

    def traffic(self):
        for p in range(NP):
            self.logger.info(f"port {p}: VCs {self.vcs(p)}")
            for i, s in enumerate("ab"):
                yield s, UpliRandRwSeq(f"rw_{s}{p}", n=self.N, dst_ids=(self.sc.ids[self.env.peer(s)],),
                                       base=regions(self.sc.ids[s])[0] + 0x10000 * p, lines=24, num_vc=self.vcs(p),
                                       seed=SEED * 13 + 8 * p + i, port=p, cmds=self.CMDS, dw=self.DW)


@pyuvm.test()
class StationLossyTest(StationTest):
    """Bad flits (CRC), uncorrectable FEC, bad sync headers, lost flits, rate matching (RS); corrected and
    uncorrectable codewords (PMA): link level replay hides all of it."""
    N = 120

    def link_cfg(self):
        if TB == "pair":
            return PlCfg(p_bad=0.03, p_fec=0.02, p_drop=0.02, latency=3)
        if TB == "phy":
            return RsPlCfg(p_sym=0.2, p_fec=0.03, latency=2)
        if RESIL:
            return RsPlCfg(p_fec=0.01, p_bad=0.02, p_hdr=0.01, p_ins=0.2, p_del=0.3, latency=3, skew={0: 2},
                           late_max=16)
        return RsPlCfg(p_fec=0.02, p_bad=0.03, p_hdr=0.02, p_ins=0.2, p_del=0.3, latency=4)

    async def finish(self):
        if TB == "phy":
            fec_ok(self, self.ctl.link, need_corr=True, need_unc=True)
        st = self.ctl.link.stats
        if not any(st.get(k) for k in ("bad", "fec", "drop", "err_cw")):
            self.chk.fail("SYS-LINK-1", f"no impairment happened: {st}")


@pyuvm.test()
class StationLocalFaultTest(StationTest):
    """Local Faults on one port of each station while traffic runs: Remote Fault back, Idle Flits; the
    links stay up."""
    N = 100

    def link_cfg(self):
        if TB == "pair":
            return PlCfg(lf=[("b", NP - 1, 400, 30)])
        return RsPlCfg(lf=[("b", NP - 1, 400, 120), ("a", 0, 900, 30)])


@pyuvm.test()
class StationRateMatchTest(StationTest):
    """RS: Idle blocks inserted between data flits and deleted from Idle / AM Flits on every link."""

    def link_cfg(self):
        return RsPlCfg(p_ins=0.3, p_del=0.5, latency=3)


@pyuvm.test()
class StationFecTest(StationTest):
    """PMA: a third of the codewords with 1-15 symbol errors: all corrected, no replay."""

    def link_cfg(self):
        return RsPlCfg(p_sym=0.35, latency=3)

    async def finish(self):
        fec_ok(self, self.ctl.link, need_corr=True)
        for k, c in self.ctl.link.chk.items():
            if c.replayed:
                self.chk.fail("SYS-ERR-1", f"{k}: {c.replayed} replays on a fully corrected channel")


@pyuvm.test()
class StationStressTest(StationTest):
    """Both accelerators issue back to back on every port in both directions at once (no gaps, immediate
    credit return) over an impaired channel: FEC failures, CRC errors, bad sync headers, rate matching and
    short Local Faults on both sides."""
    N = STRESS_REQ
    CMDS = RW_MIX
    DW = 0.2
    SC = dict(gap=0.0, max_delay=1)
    MAX_CYCLES = 3000000

    def link_cfg(self):
        if TB == "pair":
            return PlCfg(p_bad=0.02, p_fec=0.01, p_drop=0.01, latency=4, lf=[("b", NP - 1, 3000, 30)])
        return RsPlCfg(p_fec=0.01, p_bad=0.02, p_hdr=0.01, p_ins=0.2, p_del=0.3, latency=4,
                       lf=[("b", NP - 1, 3000, 60), ("a", 0, 6000, 40), ("b", 0, 9000, 20)])


# ---------------------------------------------------------------------------------------------- PHY helpers
def fec_ok(test, link, need_corr=False, need_unc=False):
    cnt, ch = link.fec_counts(), link.stats
    for s in "ab":
        corr, unc, sym = cnt[s]
        if not (sym >= corr and (corr > 0 or not need_corr) and (unc > 0 or not need_unc)):
            test.chk.fail("SYS-ERR-1", f"{s}: FEC counters {cnt[s]}, channel {ch}")
    if sum(c[0] for c in cnt.values()) > ch["err_cw"] or sum(c[1] for c in cnt.values()) > ch["err_cw"]:
        test.chk.fail("SYS-ERR-1", f"FEC counters {cnt} beyond the channel {ch}")
    return cnt


# ---------------------------------------------------------------------------------------------- after traffic
@pyuvm.test()
class StationContainTest(StationTest):
    """Error containment (DL 2.7.4.2) on every DL of station a after the traffic: the flit carrying the
    egress error goes out with an inverted CRC, a's DLs go to DL Idle with tx_dp_uerr to the RS, b's DLs
    follow, both come back up once uerr is released."""
    N = 20
    SC = dict(allow_resets=True)
    EARLY_END_CHECK = True

    async def finish(self, uerr_hold=2000):
        dut, link = cocotb.top, self.ctl.link
        for p in range(NP):
            link.unchecked.add(("a", p))
        ev0 = [self.ctl.ev[("b", p)][0] for p in range(NP)]
        dut.a_dl_err_inject.value = ALL
        await FallingEdge(dut.clk)
        dut.a_dl_err_inject.value = 0
        seen_idle, t_up = set(), None
        for cyc in range(uerr_hold + 60000):
            await FallingEdge(dut.clk)
            ls = link_states()
            seen_idle |= {k for k, v in ls.items() if v == 1}
            if len(seen_idle) == 2 * NP and all_up():
                t_up = cyc
                break
        bad_rx = [self.ctl.ev[("b", p)][0] - ev0[p] for p in range(NP)]
        if t_up is None:
            self.chk.fail("SYS-LINK-1", f"containment: links not back up; idle seen {seen_idle}, {link_states()}")
        elif t_up <= uerr_hold:
            self.chk.fail("SYS-LINK-1", f"containment: back up after {t_up} cycles, before uerr was released")
        if sig("a", "tx_uerr") != (1 << link.npl) - 1 or sig("b", "tx_uerr"):
            self.chk.fail("SYS-ERR-1", f"containment: tx_dp_uerr a {sig('a', 'tx_uerr'):#x} b {sig('b', 'tx_uerr'):#x}")
        if not all(bad_rx):
            self.chk.fail("SYS-ERR-1", f"containment: b received no bad flit on some DL: {bad_rx}")
        self.logger.info(f"containment: DL Idle both sides, b saw bad CRCs {bad_rx}, back up after {t_up} cycles")


@pyuvm.test()
class StationLosTest(StationTest):
    """PMA: loss of signal on PL 0 of b's receiver after the traffic: b's PCS loses lock, both DL 0 go down
    after the fault delay, the signal returns at a new bit offset, the PCS relocks, firmware re-enables the
    DLs and the links come back; no other DL goes down."""
    N = 20
    SC = dict(allow_resets=True)
    EARLY_END_CHECK = True

    async def finish(self):
        dut, link = cocotb.top, self.ctl.link
        lk = link.link[("a", 0)]
        lk.los.append((lk.words + 10, 600))
        down, t_up, lock_lost = set(), None, False
        for cyc in range(80000):
            await FallingEdge(dut.clk)
            lock_lost |= not sig("b", "pcs_lock") & 1
            down |= {k for k, v in link_states().items() if v < 2}
            if ("a", 0) in down and ("b", 0) in down and all_up():
                t_up = cyc
                break
        if not lock_lost:
            self.chk.fail("SYS-LINK-1", "b's PCS kept lock without a signal")
        if t_up is None or lk.stats["off"] != 1 or sig("b", "pcs_lock") != (1 << link.npl) - 1:
            self.chk.fail("SYS-LINK-1", f"links not back: down {down}, {link_states()}, off {lk.stats['off']}")
        if not down <= {("a", 0), ("b", 0)}:
            self.chk.fail("SYS-LINK-1", f"other DLs went down: {down}")
        self.logger.info(f"loss of signal: lock lost, DL 0 down both sides, relocked and up after {t_up} cycles")


# ---------------------------------------------------------------------------------------------- RAS (CS 3.1)
RAS_EN, RAS_CLR, RAS_DATA_AS_CTL, RAS_CTL_ERR = 32, 16, 8, 4
RAS_FIELDS = [("drop", 4), ("link_down", 4), ("iso_sent", 4), ("ctl_err", 1), ("poison", 1), ("first_vld", 1),
              ("first_type", 1), ("first_port", 2), ("drop_cnt", 32), ("poison_cnt", 32)]


def ras_stat(s):
    v, out = sig(s, "ras_stat"), {}
    for name, w in reversed(RAS_FIELDS):
        out[name] = v & ((1 << w) - 1)
        v >>= w
    return out


class RasHook:
    """Drop Mode enabled in both stations from cycle 1; with ctl_err_at, one UPLI Control Error pulse at
    station a at that cycle."""

    def __init__(self, ctl_err_at=None):
        self.t, self.done = ctl_err_at, ctl_err_at is None

    def __call__(self, cyc):
        dut = cocotb.top
        if cyc == 1:
            dut.a_ras_ctl.value = dut.b_ras_ctl.value = RAS_EN
        if cyc == self.t:
            dut.a_ras_ctl.value = RAS_EN | RAS_CTL_ERR
        if self.t is not None and cyc == self.t + 1:
            dut.a_ras_ctl.value = RAS_EN
            self.done = True


@pyuvm.test()
class StationRasLinkDownTest(StationTest):
    """Link Down with traffic in flight and Drop Mode enabled: both TLs drop all ports and send ISOLATE to
    their Originator; both Originators enter Isolation Mode and complete everything outstanding with dummy
    CMPTOs; every credit still comes home. Firmware then clears Drop Mode and the log."""
    N = 400
    SC = dict(allow_resets=True, allow_drop=True, watchdog=20000 * NP)

    def link_cfg(self):
        return RsPlCfg(lf=[("b", 0, 3600, 600)])

    def scenario(self):
        self.ctl.hooks.append(RasHook())

    async def finish(self):
        dut = cocotb.top
        for s in "ab":
            r, drv = ras_stat(s), self.agent(f"{s}_o").driver
            self.logger.info(f"{s}: RAS {r}; Originator {drv.iso}, dummy CMPTO {drv.cmpto}")
            if not (r["drop"] == ALL and r["link_down"] & 1 and r["iso_sent"] == 1 and not r["ctl_err"]
                    and r["first_vld"] and r["first_type"] == 0 and r["first_port"] == 0):
                self.chk.fail("SYS-ERR-1", f"{s}: RAS status after Link Down {r}")
            if drv.iso is None or drv.iso[0] != "ISOLATE" or not drv.cmpto:
                self.chk.fail("UPLI-ISO-1", f"{s}: Originator {drv.iso}, {drv.cmpto} CMPTO")
        dut.a_ras_ctl.value = RAS_CLR
        await FallingEdge(dut.clk)
        dut.a_ras_ctl.value = 0
        await FallingEdge(dut.clk)
        r = ras_stat("a")
        if r["drop"] or r["first_vld"] or r["drop_cnt"]:
            self.chk.fail("SYS-ERR-1", f"a: RAS not cleared {r}")


@pyuvm.test()
class StationRasCtlErrTest(StationTest):
    """A UPLI Control Error at station a: a's TL drops all ports (no ISOLATE: the link is fine); requests
    to and from a go unanswered, both Originators' watchdogs expire into Isolation Mode. Station b stays
    out of Drop Mode; the links stay up. b's last requests wait in b's UPLI buffers (their credits stay out)."""
    N = 400
    SC = dict(allow_drop=True, watchdog=8000 * NP, cr4_skip={"b_o": ("req", "orig")})

    def scenario(self):
        self.ctl.hooks.append(RasHook(ctl_err_at=3600 * NP))

    async def finish(self):
        ra, rb = ras_stat("a"), ras_stat("b")
        for s in "ab":
            drv = self.agent(f"{s}_o").driver
            self.logger.info(f"{s}: RAS {ras_stat(s)}; Originator {drv.iso}, dummy CMPTO {drv.cmpto}")
            if drv.iso is None or drv.iso[0] != "watchdog":
                self.chk.fail("UPLI-ISO-1", f"{s}: Originator {drv.iso}")
        if not (ra["drop"] == ALL and ra["ctl_err"] and ra["iso_sent"] == 0 and ra["first_type"] == 1
                and ra["drop_cnt"] > 0):
            self.chk.fail("SYS-ERR-1", f"a: RAS status after a Control Error {ra}")
        if rb["drop"] or rb["first_vld"]:
            self.chk.fail("SYS-ERR-1", f"b: RAS status {rb}")
        if not all_up():
            self.chk.fail("SYS-LINK-1", "a link went down")


# ---------------------------------------------------------------------------------------------- Link Resiliency
FULL, PL0, PL1 = 0b0000, 0b0001, 0b1001
UP, PWRDN = 3, 4
RESIL_N = 300


def cur(s, p):
    return sig(s, "lw_cur") >> (4 * p) & 0xF


def request(s, tgt, prio=0, ports=None):
    dut = cocotb.top
    ports = range(NP) if ports is None else ports
    getattr(dut, f"{s}_lw_tgt").value = sum(tgt << (4 * p) for p in range(NP))
    getattr(dut, f"{s}_lw_prio").value = sum(prio << p for p in ports)
    getattr(dut, f"{s}_lw_req").value = sum(1 << p for p in ports)
    yield
    getattr(dut, f"{s}_lw_req").value = 0
    getattr(dut, f"{s}_lw_prio").value = 0


def at_width(w):
    """Both stations, every DL at link width w: the sub machines Up / PwrDn and the PMD off accordingly."""
    want = {FULL: [UP, UP], PL0: [UP, PWRDN], PL1: [PWRDN, UP]}[w]
    off = 0
    for p in range(NP):
        if w != FULL:
            off |= 1 << (2 * p + (1 if w == PL0 else 0))
    return all(sub_states(cocotb.top, s, p) == want and cur(s, p) == w for s in "ab" for p in range(NP)) and \
        all(sig(s, "pl_off") == off for s in "ab")


def change(log, s, w, prio=0):
    yield from request(s, w, prio)
    yield from wait(lambda: at_width(w), 60000, f"width {w:04b} after {s}'s request")
    log.info(f"width {w:04b} reached ({s} requested{', priority' if prio else ''})")


@pyuvm.test()
class ResilPlFaultTest(StationTest):
    """A long Local Fault on PL B of DL 0 (b's receiver) while traffic runs: PL B's sub machine goes to
    DL Fault, the DL stays up on PL A, PL B comes back (firmware enable) and the DL uses both again."""
    N = RESIL_N
    SC = dict(gap=0.3)

    def link_cfg(self):
        return RsPlCfg(lf=[("b", 1, 7000 if PHY else 3000, 2600 * NP)])

    def scenario(self):
        def gen():
            yield from wait(all_up, 100000, "link up")
            yield from wait(lambda: sub_states(cocotb.top, "b", 0)[1] != UP, 60000, "PL B of b0 leaving DL Up")
            self.logger.info(f"b0 sub states after the fault {sub_states(cocotb.top, 'b', 0)}")
            yield from wait(lambda: sub_states(cocotb.top, "b", 0) == [UP, UP] and
                            sub_states(cocotb.top, "a", 0) == [UP, UP], 100000, "PL B back in DL Up")
            yield from pause(3000)
        return gen()


@pyuvm.test()
class ResilFoldTest(StationTest):
    """Link Folding with traffic running: a folds to PL0 (PL B powers down on both sides, PMDs off), a
    unfolds, b folds to PL1, b unfolds. No DL reset, nothing lost."""
    N = RESIL_N
    SC = dict(gap=0.3)

    def link_cfg(self):
        return RsPlCfg(skew={1: 2})

    def scenario(self):
        def gen():
            yield from wait(all_up, 100000, "link up")
            for s, w in (("a", PL0), ("a", FULL), ("b", PL1), ("b", FULL)):
                yield from pause(3000)
                yield from change(self.logger, s, w)
            yield from pause(3000)
        return gen()

    async def finish(self):
        st = self.ctl.link.stats
        if st["off"] < 4 * NP:
            self.chk.fail("SYS-LINK-1", f"PMD power-downs {st['off']}")


@pyuvm.test()
class ResilRecoverTest(StationTest):
    """Link Folding Recovery: folded to PL0, a short Local Fault on PL A: both sides power PL B up again,
    PL B comes up while PL A is still in DL Up; full width again without a DL reset."""
    N = RESIL_N
    SC = dict(gap=0.3)

    def scenario(self):
        def gen():
            yield from wait(all_up, 100000, "link up")
            yield from pause(1500)
            yield from change(self.logger, "a", PL0)
            yield from pause(1000)
            link = self.ctl.link
            t0 = link.c
            for p in range(NP):                     # a -> b on PL A: b's receiver sees a Local Fault
                lk = link.link[("a", 2 * p)]
                lk.lf.append((lk.t + 10, 60))
            yield from wait(lambda: at_width(FULL), 60000, "full width after the recovery")
            self.logger.info(f"recovered to full width {link.c - t0} cycles after the fault")
            yield from pause(3000)
        return gen()


@pyuvm.test()
class ResilReplayRateTest(StationTest):
    """DL 2.6.6.11: DL flits created at a folded width are replayed at the folded rate after the link is at full
    width again: half the width, so every other DL flit is a NOP. A channel of LATENCY words holds some flits;
    a bad one among them just as the unfold completes makes a replay them at full width."""
    N = 1000
    CMDS = ((ReqCmd.WRITE_FULL, 1),)
    LATENCY = 60

    def link_cfg(self):
        return RsPlCfg(latency=self.LATENCY)

    def scenario(self):
        self.tx = []                                # DL flits of a.0 in order: (replay of a folded flit, width)
        folded = {}

        def flit(b, dlc, orig):
            n = dlc.payload
            orig(b)
            w = cur("a", 0)
            pay = DlFlit.from_bytes(b)[0].hdr.payload
            if pay and dlc.payload != n:
                folded[dlc.cur] = w != FULL         # first transmission
                self.tx.append((False, w))
            else:
                self.tx.append((bool(pay) and folded.get(dlc.cur, False), w))

        def gen():
            link = self.ctl.link
            dlc = link.chk[("a", 0)]
            dlc.flit = partial(flit, dlc=dlc, orig=dlc.flit)
            yield from wait(all_up, 100000, "link up")
            yield from pause(1500)
            yield from change(self.logger, "a", PL0)
            yield from pause(3000)
            yield from request("a", FULL)
            yield from wait(lambda: cur("a", 0) == FULL, 60000, "full width")
            q = link.link[("a", 0)].q                       # on the wire of PL A, sent at the folded width
            n = next(i for i, (_, blk) in enumerate(q) if blk[0] == SH_DATA)
            q[n] = (q[n][0], (SH_DATA, q[n][1][1] ^ 1))
            yield from wait(lambda: at_width(FULL), 60000, "full width on both sides")
            yield from pause(3000)
        return gen()

    async def finish(self):
        full = [r for r, w in self.tx if w == FULL]
        n = sum(full)
        pairs = sum(x and y for (x, wx), (y, wy) in zip(self.tx, self.tx[1:]) if wx == wy == FULL)
        self.logger.info(f"{n} flits created at the folded width were replayed at full width, {pairs} of them right "
                         "after another one")
        assert n >= 4, f"only {n} flits created at the folded width were replayed at full width"
        if pairs:
            self.chk.fail("DL-RESIL-2", f"{pairs} of {n} flits created at the folded width were replayed at full "
                                        "width without a NOP before them")


@pyuvm.test()
class ResilNegotiationTest(StationTest):
    """Width requests: conflicting requests (a: PL0, b: PL1 at once -> PL0 wins, b NACKed); a priority fold
    sets the soft lockout on both sides; an unfold without priority is NACKed until b's firmware clears the
    lockout; then the unfold succeeds."""
    N = RESIL_N
    SC = dict(gap=0.3)

    def scenario(self):
        dut, nacks = cocotb.top, {"a": 0, "b": 0}

        def count():
            for s in "ab":
                nacks[s] += bin(sig(s, "lw_nack")).count("1")

        def gen():
            yield from wait(all_up, 100000, "link up")
            yield from pause(1500)
            dut.a_lw_tgt.value = sum(PL0 << (4 * p) for p in range(NP))
            dut.b_lw_tgt.value = sum(PL1 << (4 * p) for p in range(NP))
            dut.a_lw_req.value = dut.b_lw_req.value = ALL
            yield
            dut.a_lw_req.value = dut.b_lw_req.value = 0
            yield from wait(lambda: (count(), at_width(PL0))[1], 60000, "PL0 after the conflict")
            assert nacks["b"] == NP and nacks["a"] == 0, f"conflict: NACKs {nacks}"
            yield from pause(2000)
            yield from change(self.logger, "a", FULL)
            yield from pause(2000)
            yield from change(self.logger, "a", PL1, prio=1)
            assert all(sig(s, "lw_lock") == ALL for s in "ab"), "soft lockout not set"
            yield from pause(2000)
            n0 = nacks["a"]
            yield from request("a", FULL)
            yield from wait(lambda: (count(), nacks["a"] == n0 + NP)[1], 20000, "unfold NACKed under the lockout")
            assert at_width(PL1)
            dut.b_lw_lock_clr.value = ALL
            yield
            dut.b_lw_lock_clr.value = 0
            yield from change(self.logger, "a", FULL)
            yield from pause(3000)
        return gen()
