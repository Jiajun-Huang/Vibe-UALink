"""UPLI VIP self-test (pyuvm): VIP Originator <-> VIP Completer on tb_upli_vip_b2b, no DUT.

Tests
  UpliSmokeTest      directed write + read-back on every port
  UpliRandTest       random reads / writes (whole-beat and doubleword-granular), small Completer buffers
  UpliPortCreditTest random traffic with different credit counts on every port and VC
                     (credit back-pressure)
  UpliAtomicTest     directed atomics with known results (ADD / SWAP / CAS, 4 and 8 B), then random ones
                     including unsupported kinds (TARGET_ABORT)
  UpliStressTest     N_STRESS requests of every supported kind (atomics, poisoned writes) against a slow,
                     out-of-order Completer with error responses, DataError and single-beat read responses
  UpliIsolateTest    the Completer sends ISOLATE mid-traffic: the Originator stops, CMPTOs everything,
                     the rest drains (CS 3.1.3)
  UpliNoCreditTest   negative: a factory-overridden Originator driver ignores credits (UPLI-CR-2)
  UpliBadDataTest    negative: a factory-overridden Completer corrupts read data (SB-DATA-1)
  UpliInjectTest     negative: INJECT=<name> picks one violation from INJECTIONS; the rule it names must
                     be reported. Run with CHK=0 so the SVA does not stop the simulation first.
Every test drives and checks parity. Environment: NUM_PORTS (1, 2, 4), SEED, N_REQ, N_STRESS, INJECT;
COV_DIR: where coverage is exported (<test>_np<N>_s<seed>_<prefix>.yml; negative tests export none).
"""
import os

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles
from pyuvm import ConfigDB, uvm_factory, uvm_sequence, uvm_test

from ualink._gen import ReqCmd, UpliWrrsp
from ualink_vip import UpliCfg
from ualink_vip.upli.items import UpliReqItem
from ualink_vip.cfg import COMPLETER, ORIGINATOR
from ualink_vip.env import UpliEnv
from ualink_vip.seq_lib import FULL_MIX, UpliAtomicCheckSeq, UpliRandRwSeq, UpliWriteReadSeq
from ualink_vip.sys.common import clear_factory_overrides
from ualink_vip.upli import UpliCompleterDriver, UpliOriginatorDriver
from ualink_vip.upli import rules
from vip_upli_injections import INJECTIONS

NP = int(os.environ.get("NUM_PORTS", "4"))
SEED = int(os.environ.get("SEED", "1"))
N_REQ = int(os.environ.get("N_REQ", "400"))
N_STRESS = int(os.environ.get("N_STRESS", "9000"))
INJECT = os.environ.get("INJECT", "")
ORIG_ID, COMP_ID = 7, 1


class _B2bTest(uvm_test):
    COMP_BUFS = {"req": (4, 1), "orig": (8, 1)}
    ORIG_BUFS = {"rd": (8, 1), "wr": (4, 1)}
    COMP_KW = {}                    # Completer knobs (UpliCfg fields)
    ORIG_KW = {}                    # Originator knobs
    COVERAGE = True                 # export coverage (not for negative tests)
    DRAIN_TIMEOUT = 200000

    def build_phase(self):
        orig = UpliCfg("u", role=ORIGINATOR, num_ports=NP, my_id=ORIG_ID, seed=SEED, parity=True,
                       rx_bufs=dict(self.ORIG_BUFS), **self.ORIG_KW)
        comp = UpliCfg("u", role=COMPLETER, num_ports=NP, my_id=COMP_ID, seed=SEED + 1000, parity=True,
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
        await self.drain()
        self.finish()
        self.drop_objection()

    async def drain(self):
        await self.env.drain(timeout=self.DRAIN_TIMEOUT)

    async def stimulus(self, seqr):
        raise NotImplementedError

    def finish(self):
        pass

    def monitors(self):
        return [a.monitor for a in self.env.agents]

    def final_phase(self):
        clear_factory_overrides()


@pyuvm.test()
class UpliSmokeTest(_B2bTest):
    async def stimulus(self, seqr):
        await UpliWriteReadSeq("wr_rd", num_ports=NP, dst_id=COMP_ID).start(seqr)


@pyuvm.test()
class UpliRandTest(_B2bTest):
    COMP_BUFS = {"req": (2, 1), "orig": (4, 0)}         # tight: the Originator waits for credits a lot
    ORIG_BUFS = {"rd": (4, 0), "wr": (4, 0)}            # and the Completer, on pool credits only

    async def stimulus(self, seqr):
        await UpliRandRwSeq("rw", n=N_REQ, dst_ids=(COMP_ID,), seed=SEED, dw=0.4).start(seqr)


@pyuvm.test()
class UpliMixedCreditTest(_B2bTest):
    """CS 2.6: 2 pool + 2 VC credits = 4 total per port/VC; 4-beat transfers must mix VC and pool credits."""
    COMP_BUFS = {"req": (1, 1), "orig": (2, 2)}
    ORIG_BUFS = {"rd": (2, 2), "wr": (1, 1)}

    async def stimulus(self, seqr):
        await UpliRandRwSeq("rw", n=N_REQ // 2, dst_ids=(COMP_ID,), seed=SEED, dw=0.3).start(seqr)


@pyuvm.test()
class UpliPortCreditTest(_B2bTest):
    """CS 2.6: credits are per port. Every port and VC has its own count (pool only, VC only, mixed)."""
    COMP_BUFS = {"req": [(0, (1, 2, 1, 4)), (1, 0), (2, (0, 4, 0, 1)), (5, (1, 0, 2, 0))],
                 "orig": [(0, (4, 4, 8, 5)), (4, 0), (2, (2, 3, 4, 6)), (9, (0, 1, 0, 2))]}
    ORIG_BUFS = {"rd": [(4, 0), (0, (4, 5, 6, 7)), (3, (1, 2, 4, 1)), (8, (0, 3, 0, 1))],
                 "wr": [(1, 0), (0, (1, 2, 4, 1)), (2, (0, 4, 0, 1)), (1, (3, 0, 0, 0))]}

    async def stimulus(self, seqr):
        await UpliRandRwSeq("rw", n=N_REQ, dst_ids=(COMP_ID,), seed=SEED, dw=0.3).start(seqr)


class _UpliAtomicMatrixSeq(uvm_sequence):
    """Directed sweep of all (add, swap, cas) x (1, 2, 4, 8) B atomics (1/2 B legally returns TARGET_ABORT)."""

    async def body(self):
        base = 0x4001_0000
        idx = 0
        for op_type in (0, 1, 2):
            for sz in (1, 2, 4, 8):
                attr = rules.atomic_attr(op_type, sz)
                ln = 15 if op_type == 2 else (1 if sz == 8 else 0)
                be = rules.ALL_BE if op_type == 2 else ((1 << max(sz, 4)) - 1)
                it = UpliReqItem(f"at_{op_type}_{sz}", cmd=ReqCmd.ATOMIC_R, addr=base + 256 * idx,
                                 vc=idx & 3, dst_id=COMP_ID, ln=ln, attr=attr,
                                 data=[0x0102_0304_0506_0708 + idx], byte_en=[be])
                idx += 1
                await self.start_item(it)
                await self.finish_item(it)


@pyuvm.test()
class UpliAtomicTest(_B2bTest):
    async def stimulus(self, seqr):
        await UpliAtomicCheckSeq("at", dst_id=COMP_ID, seed=SEED).start(seqr)
        await _UpliAtomicMatrixSeq("at_matrix").start(seqr)
        await UpliRandRwSeq("rw", n=N_REQ // 2, dst_ids=(COMP_ID,), seed=SEED, lines=8, cmds=FULL_MIX).start(seqr)

    def finish(self):
        sb = self.env.sb["u"][0]
        assert sb.n_atomic > 0, "no atomics answered"


@pyuvm.test()
class UpliStressTest(_B2bTest):
    COMP_BUFS = {"req": (16, 4), "orig": (16, 2)}
    ORIG_BUFS = {"rd": (16, 2), "wr": (8, 2)}
    COMP_KW = dict(rsp_latency=(0, 400), rsp_in_order=False, rsp_err=0.05, rd_data_err=0.03, rd_single_beat=0.2)

    async def stimulus(self, seqr):
        await UpliRandRwSeq("rw", n=N_STRESS, dst_ids=(COMP_ID,), seed=SEED, lines=64, cmds=FULL_MIX,
                            poison=0.02).start(seqr)


@pyuvm.test()
class UpliIsolateTest(_B2bTest):
    COMP_KW = dict(isolate_at=600, rsp_latency=(0, 60))

    async def stimulus(self, seqr):
        await UpliRandRwSeq("rw", n=N_REQ, dst_ids=(COMP_ID,), seed=SEED).start(seqr)

    def finish(self):
        drv = self.env.originator().driver
        assert drv.iso is not None and drv.cmpto > 0, "the Originator did not go into Isolation Mode"
        self.logger.info(f"Isolation Mode at c{drv.iso[1]}: {drv.cmpto} dummy CMPTO, {drv.issued} requests sent")


class _UpliAuthSeq(uvm_sequence):
    """Authenticated reads and writes carrying non-zero AuthTags across all ports and VCs."""

    async def body(self):
        base = 0x4000_0000
        for p in range(NP):
            a = base + 256 * p
            for it in (
                UpliReqItem("wr_auth", cmd=ReqCmd.WRITE_FULL, addr=a, nb=1, vc=p & 3, dst_id=COMP_ID,
                            data=[0xA5A5_5A5A_1234_5678 + p], byte_en=[rules.ALL_BE],
                            auth_tag=0x1111_0000 + p + 1),
                UpliReqItem("rd_auth", cmd=ReqCmd.READ, addr=a, nb=1, vc=p & 3, dst_id=COMP_ID,
                            auth_tag=0x2222_0000 + p + 1),
            ):
                await self.start_item(it)
                await self.finish_item(it)


@pyuvm.test()
class UpliAuthTrafficTest(_B2bTest):
    """Authenticated UPLI reads and writes with non-zero ReqAuthTag and RdRsp/WrRsp AuthTag."""
    ORIG_KW = dict(auth=True)
    COMP_KW = dict(auth=True)

    async def stimulus(self, seqr):
        await _UpliAuthSeq("auth_rw").start(seqr)


class _UpliMsgVdcSeq(uvm_sequence):
    """UPLI Write Messages (1 and 2 beats) and Vendor-Defined Commands (VDC_READ, VDC_WRITE, VDC_ATOMIC)."""

    async def body(self):
        async def go(it):
            await self.start_item(it)
            await self.finish_item(it)

        for nb in (1, 2):
            it = UpliReqItem("wmsg", cmd=ReqCmd.UPLI_WRITE_MSG, addr=0, nb=nb, vc=0, dst_id=COMP_ID,
                             data=[0xDEAD_BEEF + i for i in range(nb)], byte_en=[rules.ALL_BE] * nb)
            it.num_beats = nb - 1
            await go(it)

        await go(UpliReqItem("vdc_rd", cmd=8, addr=0, nb=1, vc=1, dst_id=COMP_ID))
        await go(UpliReqItem("vdc_wr", cmd=44, addr=0, nb=1, vc=2, dst_id=COMP_ID,
                             data=[0xCAFE_BABE], byte_en=[rules.ALL_BE]))
        await go(UpliReqItem("vdc_at", cmd=60, addr=0, nb=1, vc=3, dst_id=COMP_ID,
                             data=[0xFACE_FEED], byte_en=[rules.ALL_BE]))


@pyuvm.test()
class UpliMsgAndVdcTest(_B2bTest):
    """UPLI Write Message (CS 2.7.4) and Vendor-Defined Commands (Table 2-12) end-to-end handling."""
    COMP_KW = dict(rsp_errors_ok=True)

    async def stimulus(self, seqr):
        await _UpliMsgVdcSeq("msg_vdc").start(seqr)


class _ParityErrOrig(UpliOriginatorDriver):
    """Injects one control parity error (req) and one data parity error (orig)."""

    def build_phase(self):
        super().build_phase()
        self._did_ctl = False
        self._did_data = False

    def mutate_par(self, ch, v):
        if ch == "req" and v and not self._did_ctl:
            self._did_ctl = True
            return v ^ 0b010
        if ch == "orig" and v and not self._did_data:
            self._did_data = True
            return v ^ (1 << 5)
        return v


@pyuvm.test()
class UpliParityErrorTest(_B2bTest):
    """Verifies monitor detection of both control-path (UPLI-PAR-1) and data-path (UPLI-PAR-2) parity errors."""
    COVERAGE = True

    def build_phase(self):
        uvm_factory().set_type_override_by_type(UpliOriginatorDriver, _ParityErrOrig)
        super().build_phase()

    async def stimulus(self, seqr):
        await UpliRandRwSeq("rw_par", n=24, dst_ids=(COMP_ID,), seed=SEED).start(seqr)

    def extract_phase(self):
        errs = [e for m in self.monitors() for e in m.chk.errors]
        assert any("[UPLI-PAR-1]" in e for e in errs), f"UPLI-PAR-1 not observed: {errs[:3]}"
        assert any("[UPLI-PAR-2]" in e for e in errs), f"UPLI-PAR-2 not observed: {errs[:3]}"
        for m in self.monitors():
            m.chk.errors[:] = [e for e in m.chk.errors if "[UPLI-PAR-1]" not in e and "[UPLI-PAR-2]" not in e]


# ---------------------------------------------------------------------- negative tests
class _NegTest(_B2bTest):
    COVERAGE = False
    EXPECT = ""                     # rule ID that must be reported

    def errors(self):
        errs = [e for m in self.monitors() for e in m.chk.errors]
        sb = self.env.sb["u"][0]
        return errs + sb.chk.errors

    def extract_phase(self):
        """Runs before every check_phase: require the expected rule, then clear the expected errors."""
        for m in self.monitors():
            m.end_check()
            m.cfg.end_checks = False
        errs = self.errors()
        hits = [e for e in errs if f"[{self.EXPECT}]" in e]
        assert hits, f"{self.EXPECT} not reported; got {len(errs)} other errors: {errs[:3]}"
        self.logger.info(f"negative test: {len(hits)} x {self.EXPECT} reported as expected "
                         f"({len(errs) - len(hits)} other errors)")
        for m in self.monitors():
            m.chk.errors.clear()
        self.env.sb["u"][0].chk.errors.clear()


class GreedyOriginatorDriver(UpliOriginatorDriver):
    """Error injection: once credit init is done, sends whenever it likes, credits or not."""

    def build_phase(self):
        super().build_phase()
        for tx in self.tx.values():
            tx.pick = lambda port, vc, n=1, tx=tx: vc if tx.m.init_complete[port] else None
            tx.spend = lambda port, cls: None


@pyuvm.test()
class UpliNoCreditTest(_NegTest):
    COMP_BUFS = {"req": (1, 0), "orig": (4, 0)}
    EXPECT = "UPLI-CR-2"

    def build_phase(self):
        uvm_factory().set_type_override_by_type(UpliOriginatorDriver, GreedyOriginatorDriver)
        super().build_phase()

    async def stimulus(self, seqr):
        await UpliRandRwSeq("rw", n=40, dst_ids=(COMP_ID,), seed=SEED).start(seqr)

    async def drain(self):
        await ClockCycles(cocotb.top.clk, 2000)


class CorruptCompleterDriver(UpliCompleterDriver):
    """Error injection: every 5th read returns one flipped data bit."""

    def build_phase(self):
        super().build_phase()
        self.n = 0

    def make_response(self, p, hdr, beats):
        r = super().make_response(p, hdr, beats)
        if isinstance(r, list) and not r[0].status:
            self.n += 1
            if self.n % 5 == 0:
                r[0].data = ~r[0].data & ((1 << 512) - 1)
        return r


@pyuvm.test()
class UpliBadDataTest(_NegTest):
    EXPECT = "SB-DATA-1"

    def build_phase(self):
        uvm_factory().set_type_override_by_type(UpliCompleterDriver, CorruptCompleterDriver)
        super().build_phase()

    async def stimulus(self, seqr):
        await UpliRandRwSeq("rw", n=200, dst_ids=(COMP_ID,), seed=SEED, lines=8, dw=0.0).start(seqr)


# ---------------------------------------------------------------------- one violation per rule
class _Inject:
    """Mixin for the injecting drivers: mutate at most LIMIT eligible beats."""
    LIMIT = 3

    def hit(self):
        self.n_hit = getattr(self, "n_hit", 0) + 1
        return self.n_hit <= self.LIMIT


class InjOrig(_Inject, UpliOriginatorDriver):
    """Originator injections, selected by INJECT."""

    def build_phase(self):
        super().build_phase()
        self.hdr = {}                       # port -> last Req header driven
        if INJECT == "credit_leak":         # one RdRsp buffer is never freed: its credit never comes back
            rx, orig = self.rx["rd"], self.rx["rd"].beat
            rx.beat = lambda port, cls: None if self.hit() else orig(port, cls)
        if INJECT == "init_short":          # one initial RdRsp release of port 0 is left out
            self.rx["rd"].init_q[0].pop()
        if INJECT == "region_port":
            self.port_for = lambda it: self.rng.randrange(self.np)

    def mutate(self, ch, b):
        if b is None:
            return b
        if ch == "req":
            self.hdr[b.port_id] = b
            cmd = int(b.cmd)
            if INJECT == "addr_unaligned" and cmd == ReqCmd.READ and self.hit():
                b.addr |= 2
            elif INJECT == "cross_256" and cmd == ReqCmd.READ and self.hit():
                b.addr, b.len = (b.addr & ~255) | 192, 31
            elif INJECT == "numbeats_read" and cmd == ReqCmd.READ and self.hit():
                b.num_beats = 1
            elif INJECT == "bad_cmd" and cmd == ReqCmd.READ and self.hit():
                b.cmd = 0x01
            elif INJECT == "auth_tag" and self.hit():
                b.auth_tag = 1
            elif INJECT == "writefull_unaligned" and cmd == ReqCmd.WRITE_FULL and self.hit():
                b.addr += 4
            elif INJECT == "tdm_port" and self.np > 1 and self.c > 200 and not rules.has_data(cmd) and self.hit():
                b.port_id = (b.port_id + 1) % self.np
        elif ch == "orig":
            h = self.hdr.get(b.port_id)
            cmd = int(h.cmd) if h is not None else -1
            if INJECT == "writefull_be" and cmd == ReqCmd.WRITE_FULL and self.hit():
                b.byte_en ^= 1
            elif INJECT == "be_outside" and cmd == ReqCmd.WRITE and rules.range_be(h.addr, h.len, b.offset) \
                    != rules.ALL_BE and self.hit():
                b.byte_en = rules.ALL_BE
            elif INJECT == "atomic_be" and rules.data_kind(cmd) == "atomic" and self.hit():
                b.byte_en = 0x1
            elif INJECT == "orig_offset" and b.offset == 1 and self.hit():
                b.offset = 2
        return b

    def alloc_tag(self, p):
        if INJECT == "tag_reuse" and self.tags[p] and self.hit():
            return next(iter(self.tags[p]))         # a Tag still outstanding on this port
        return super().alloc_tag(p)

    def mutate_par(self, ch, v):
        if INJECT == "par_ctl" and ch == "req" and v and self.hit():
            return v ^ 0b010
        if INJECT == "par_data" and ch == "orig" and v and self.hit():
            return v ^ (1 << 5)
        if INJECT == "par_credit" and ch == "rd_cr" and self.hit():
            return v ^ 0b01
        return v

    def send(self, ch, beat, port, cls):
        if INJECT == "orig_late" and ch == "orig" and beat is not None and beat.offset == 1 and self.hit():
            self.rem[port].insert(0, (beat, cls))       # skip this slot: OrigData no longer contiguous
            beat = None
        super().send(ch, beat, port, cls)

    def issue(self, p, orig):
        if INJECT == "pipelined_write" and orig is not None and self.q[p] and rules.has_data(self.q[p][0].cmd):
            it = self.q[p][0]
            cr = self.tx["req"].pick(p, it.vc)
            co = self.tx["orig"].pick(p, it.vc, it.data_beats)
            if cr is not None and co is not None and self.hit():
                self.q[p].popleft()
                it.tag = self.alloc_tag(p)
                hdr, beats = it.to_wire()
                self.rem[p] += [(b, co) for b in beats]   # its data after the current write's
                self.issued += 1
                return (hdr, cr), orig
        return super().issue(p, orig)


class InjComp(_Inject, UpliCompleterDriver):
    """Completer injections, selected by INJECT."""

    def build_phase(self):
        super().build_phase()
        self.early = set()

    def mutate(self, ch, b):
        if b is None:
            return b
        if ch == "rd":
            if INJECT == "rd_offset" and b.offset == 1 and self.hit():
                b.offset = 0
            elif INJECT == "rd_last" and b.offset == 0 and b.num_beats > 0 and self.hit():
                b.last = 1
            elif INJECT == "bad_status" and self.hit():
                b.status = 5
        elif ch == "wr":
            if INJECT == "wrong_vc" and self.hit():
                b.vc ^= 1
            elif INJECT == "wrong_type" and self.hit():
                b.rsp_type ^= 2
            elif INJECT == "wrong_dst" and self.hit():
                b.dst_phys_acc_id ^= 1
            elif INJECT == "isolate_here" and self.hit():
                b.status = rules.ISOLATE
        return b

    def make_response(self, p, hdr, beats):
        if (p, hdr.tag) in self.early:
            self.early.discard((p, hdr.tag))
            super().make_response(p, hdr, beats)
            return None
        if INJECT == "drop_rsp" and not rules.has_data(hdr.cmd) and self.handled >= 10 and self.hit():
            return None
        return super().make_response(p, hdr, beats)

    def step(self):
        v = self.vif
        if INJECT == "early_wrrsp" and v.get("req_vld"):
            from ualink._gen import UpliReq
            h = UpliReq.unpack(v.get("req"))
            if rules.data_kind(h.cmd) == "write" and h.num_beats >= 1 and self.hit():
                self.early.add((h.port_id, h.tag))
                w = UpliWrrsp(port_id=0, auth_tag=0, src_phys_acc_id=h.dst_phys_acc_id,
                              dst_phys_acc_id=h.src_phys_acc_id, tag=h.tag, status=0, rsp_type=0, vc=h.vc, pool=0)
                self.wr_q[h.port_id].insert(0, [self.c, w])
        super().step()


@pyuvm.test()
class UpliInjectTest(_NegTest):
    DRAIN_TIMEOUT = 20000

    def build_phase(self):
        assert INJECT in INJECTIONS, f"INJECT={INJECT!r}: one of {sorted(INJECTIONS)}"
        self.EXPECT, okw, ckw, self.seq_kw = INJECTIONS[INJECT]
        # monitor-side knobs live in both cfgs (both agents' monitors check the interface)
        mon = {k: v for k, v in ckw.items() if k in ("isolate_ok", "rsp_timeout")}
        self.ORIG_KW = dict(okw, **mon)
        self.COMP_KW = ckw
        uvm_factory().set_type_override_by_type(UpliOriginatorDriver, InjOrig)
        uvm_factory().set_type_override_by_type(UpliCompleterDriver, InjComp)
        super().build_phase()

    async def stimulus(self, seqr):
        kw = dict(n=200, dst_ids=(COMP_ID,), seed=SEED)
        kw.update(self.seq_kw)
        if kw.get("cmds") == "full":
            kw["cmds"] = FULL_MIX
        await UpliRandRwSeq("rw", **kw).start(seqr)

    async def drain(self):
        try:
            await self.env.drain(timeout=self.DRAIN_TIMEOUT)
        except TimeoutError:                # some injections leave traffic stuck on purpose
            self.logger.info("traffic did not drain (expected for some injections)")
