"""UPLI monitor: passive, works on any interface (VIP <-> VIP, VIP <-> DUT, or DUT <-> DUT).

Every cycle it checks the protocol (rule IDs in checks.py, pure rules in rules.py), assembles beats into
transactions and publishes them:
  req_ap  UpliReqItem  each request once its OrigData is complete, in Req order per port
  rsp_ap  UpliRspItem  each complete response, with .req set to the request it answers
Responses to requests outstanding when the Originator went into Isolation Mode are accepted and published
(the Originator discards them; CS 3.1.3), but no longer time out.
"""
from __future__ import annotations

from collections import deque

import cocotb
from pyuvm import ConfigDB, uvm_analysis_port, uvm_monitor

from ualink._gen import ReqCmd, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.upli.credit import POOL, CreditSenderModel, port_capacity

from ..cfg import COMPLETER, ORIGINATOR
from ..checks import Checker
from . import rules
from .credit import decode
from .items import UpliReqItem, UpliRspItem, has_data
from .tdm import TdmTracker
from .vif import UpliVif

HS = ("orig_clk_req", "orig_clk_ack", "comp_clk_req", "comp_clk_ack")
# channel -> (beat valid, payload, credit bus, payload class, sender)
CHANNELS = {
    "req": ("req_vld", "req", "req_cr", UpliReq, "originator"),
    "orig": ("orig_vld", "orig", "orig_cr", UpliOrigdata, "originator"),
    "rd": ("rd_vld", "rd", "rd_cr", UpliRdrsp, "completer"),
    "wr": ("wr_vld", "wr", "wr_cr", UpliWrrsp, "completer"),
}
PAR_GEN = {"req": rules.req_par, "orig": rules.orig_par, "rd": rules.rd_par, "wr": rules.wr_par}
DATA_PAR_BITS = {"req": 0, "orig": ~0b11, "rd": ~0b11, "wr": 0}   # data / ByteEn parity bits (UPLI Data Errors)


class UpliMonitor(uvm_monitor):
    def build_phase(self):
        self.cfg = ConfigDB().get(self, "", "cfg")
        np = self.cfg.num_ports
        self.np = np
        self.req_ap = uvm_analysis_port("req_ap", self)
        self.rsp_ap = uvm_analysis_port("rsp_ap", self)
        self.chk = Checker(self.logger, f"UPLI {self.cfg.prefix}")
        self.credit = {ch: CreditSenderModel(init_hold=self.cfg.chk_init_hold) for ch in CHANNELS}
        self.init_cr = {ch: [[0] * 5 for _ in range(4)] for ch in CHANNELS}   # initial credit release
        self.tdm = {"req": TdmTracker(np), "rd": TdmTracker(np), "wr": TdmTracker(np)}
        self.hs_prev = (0, 0, 0, 0)
        self.connected = False
        self.pend = {p: deque() for p in range(4)}    # requests in Req order, waiting for OrigData
        self.wr_pend = [None] * 4                     # per port: [item, cycle of its next OrigData beat]
        self.outstanding = {}                         # (port, src id, tag) -> UpliReqItem
        self.abandoned = {}                           # outstanding when the Originator isolated
        self.rd_state = {}                            # key -> RdRsp assembly state
        self.region = {}                              # (dst, 256 B region) -> port
        self.iso_cycle = None
        self.depth = [0] * 4                          # outstanding requests per port
        self.run = 0                                  # consecutive cycles with a Req or OrigData beat
        self.cov = None                               # UpliCoverage, set by the agent when collecting
        self.c = 0
        self.n_req = self.n_rsp = 0

    async def run_phase(self):
        self.vif = UpliVif(cocotb.top, self.cfg)
        await self.vif.wait_reset_done()
        while True:
            self.sample()
            self.c += 1
            await self.vif.edge()

    def fail(self, rule, msg):
        if self.cfg.checks:
            self.chk.fail(rule, msg, self.c)

    def expect(self, cond, rule, msg):
        if not cond:
            self.fail(rule, msg)
        return cond

    # ------------------------------------------------------------------ one cycle
    def sample(self):
        v, c = self.vif.get, self.c
        hs = tuple(v(n) for n in HS)
        for n, a, b in zip(HS, self.hs_prev, hs):
            self.expect(not (a and not b), "UPLI-CONN-1", f"{n} deasserted")
        self.hs_prev = hs
        orig_req, orig_ack, comp_req, comp_ack = hs
        full = all(hs)
        self.connected = self.connected or full
        out_en = {"originator": orig_req and comp_ack, "completer": comp_req and orig_ack}

        beats = {}
        for ch, (vld, pay, crn, cls_, sender) in CHANNELS.items():
            beat = cls_.unpack(v(pay)) if v(vld) else None
            beats[ch] = beat
            bus = v(crn)
            if self.cfg.parity:
                self.check_parity(ch, beat, bus)
            self.check_credit(ch, beat, bus, full, out_en["completer" if sender == "originator" else "originator"])
        port = {ch: (b.port_id if b is not None else None) for ch, b in beats.items()}
        for e in self.tdm["req"].cycle(port["req"], port["orig"]):
            self.fail("UPLI-TDM-1", f"Req/OrigData {e}")
        for ch in ("rd", "wr"):
            for e in self.tdm[ch].cycle(port[ch]):
                self.fail("UPLI-TDM-1", f"{ch} {e}")

        busy = beats["req"] is not None or beats["orig"] is not None
        if busy:
            self.run += 1
        elif self.run:
            if self.cov:
                self.cov.sample_run(self.run)
            self.run = 0

        for p in range(4):                            # a write's OrigData slot went by empty
            w = self.wr_pend[p]
            if w is not None and w[1] is not None and w[1] < c:
                self.fail("UPLI-DATA-1", f"OrigData beat {len(w[0].beats)} of {w[0]} missing in its slot")
                w[1] = None
        if beats["req"] is not None:
            self.on_req(beats["req"], beats["orig"])
        if beats["orig"] is not None:
            self.on_orig(beats["orig"])
        if beats["rd"] is not None:
            self.on_rd(beats["rd"])
        if beats["wr"] is not None:
            self.on_wr(beats["wr"])
        if self.cfg.rsp_timeout and c % 64 == 0:
            for it in self.outstanding.values():
                if not getattr(it, "timed_out", False) and c - it.cycle > self.cfg.rsp_timeout:
                    it.timed_out = True
                    self.fail("UPLI-TO-1", f"no response after {c - it.cycle} cycles: {it}")

    def check_parity(self, ch, beat, bus):
        p, vld = self.vif.get(f"{ch}_par"), beat is not None
        res = "clean"
        if (p & 1) != int(vld):
            res = "ctl_err"
            self.fail("UPLI-PAR-1", f"{ch} Vld parity")
        elif vld:
            diff = p ^ PAR_GEN[ch](beat, True)
            if diff & ~DATA_PAR_BITS[ch] & ~1:
                res = "ctl_err"
                self.fail("UPLI-PAR-1", f"{ch} control parity {p:#x}")
            if diff & DATA_PAR_BITS[ch]:
                res = "data_err"
                self.fail("UPLI-PAR-2", f"{ch} data parity {p:#x}")
        if self.cov and (vld or res != "clean"):
            self.cov.sample_parity(ch, res)
        cp = self.vif.get(f"{ch}_cr_par")
        cr_bad = cp != rules.credit_par(bus)
        if cr_bad:
            self.fail("UPLI-PAR-1", f"{ch} credit-return parity {cp:#x}")
        if self.cov and (bus or cr_bad):
            self.cov.sample_parity("credit", "ctl_err" if cr_bad else "clean")

    def check_credit(self, ch, beat, bus, full, receiver_out):
        """Credits for channel ch: returned by the receiver on bus, spent by beat."""
        m = self.credit[ch]
        idn, groups = decode(bus)
        if not receiver_out:
            self.expect(not groups and not any(idn), "UPLI-CONN-3", f"{ch} credit return before connected")
        good = []
        for p, cls, n in groups:
            if self.expect(1 <= n <= 4, "UPLI-CR-3", f"{ch} port {p}: {n} credits in one return"):
                good.append((p, cls, n))
                if not m.init_complete[p]:
                    self.init_cr[ch][p][cls] += n
        if self.cov and good:
            self.cov.sample_credit(ch, returns=[n for _, _, n in good])
        b = None
        if beat is not None:
            p, cls = beat.port_id, POOL if beat.pool else beat.vc
            ok = self.expect(full, "UPLI-CONN-2", f"{ch} beat before connected")
            ok = ok and self.expect(m.init_complete[p], "UPLI-CR-1", f"{ch} beat on port {p} before credit init")
            # a credit returned in the same sample counts: the sender may spend it at the edge it arrives
            # (upli_credit_sender), and a credit the VIP returns is sampled here one edge after the DUT saw it
            now = sum(n for q, k, n in good if (q, k) == (p, cls))
            ok = ok and self.expect(m.cnt[p][cls] + now > 0, "UPLI-CR-2",
                                    f"{ch} beat on port {p} class {cls} without credit")
            b = (p, cls) if ok else None
        m.cycle(good, idn, b)
        if self.cov and b is not None:
            kind = "pool" if b[1] == POOL else "vc"
            self.cov.sample_credit(ch, used=kind, exhausted=kind if m.cnt[b[0]][b[1]] == 0 else None)

    # ------------------------------------------------------------------ requests
    def on_req(self, h, orig):
        c, p = self.c, h.port_id
        it = UpliReqItem.from_wire(h, c)
        if self.cfg.role == ORIGINATOR and h.cmd == ReqCmd.READ_REDUCE:
            it.src_field, it.src_id = h.src_phys_acc_id, self.cfg.my_id    # SrcPhysAccID carries the ROPDT
        for rule, msg in rules.req_errors(h, auth=self.cfg.auth):
            self.fail(rule, f"{msg}: {it}")
        if self.iso_cycle is not None and c > self.iso_cycle + self.cfg.iso_latency:
            self.fail("UPLI-ISO-1", f"request {c - self.iso_cycle} cycles after ISOLATE: {it}")
        if self.cfg.region_port and rules.has_address(h.cmd):
            r = (h.dst_phys_acc_id, h.addr >> 8)
            q = self.region.setdefault(r, p)
            self.expect(q == p, "UPLI-PORT-1", f"256 B region {h.addr >> 8 << 8:#x} on port {p}, before on {q}")
        if self.cfg.role == COMPLETER and self.cfg.check_route:
            self.expect(h.dst_phys_acc_id == self.cfg.my_id or h.dst_phys_acc_id in self.cfg.member_of,
                        "UPLI-ROUTE-1",
                        f"request for accelerator {h.dst_phys_acc_id} at Completer {self.cfg.my_id}: {it}")
        k = it.key()
        if h.dst_phys_acc_id not in self.cfg.no_rsp_ids:
            self.expect(k not in self.outstanding, "UPLI-TAG-1", f"tag {h.tag} reused: {it}")
            self.outstanding[k] = it
        it.depth = self.depth[p]
        self.depth[p] += 1
        self.pend[p].append(it)
        if has_data(h.cmd):
            self.expect(self.wr_pend[p] is None, "UPLI-DATA-3",
                        f"{it} while OrigData of {self.wr_pend[p] and self.wr_pend[p][0]} is incomplete")
            self.expect(orig is not None and orig.port_id == p, "UPLI-DATA-1", f"first OrigData not with the Req: {it}")
            self.wr_pend[p] = [it, c]
        self.publish_reqs(p)

    def on_orig(self, b):
        c, p = self.c, b.port_id
        w = self.wr_pend[p]
        if not self.expect(w is not None, "UPLI-DATA-1", f"OrigData on port {p} with no write waiting"):
            return
        it = w[0]
        i = len(it.beats)
        self.expect(w[1] is None or w[1] == c, "UPLI-DATA-1", f"OrigData beat {i} of {it} not on the port's next slot")
        self.expect(b.offset == i and b.last == int(i == it.data_beats - 1), "UPLI-DATA-1",
                    f"beat {i} of {it}: Offset {b.offset} Last {b.last}")
        for rule, msg in rules.orig_be_errors(it.hdr, i, b.byte_en):
            self.fail(rule, f"{msg}: {it}")
        it.beats.append(b)
        if self.cov:
            self.cov.sample_wdata(it, b)
        if len(it.beats) >= it.data_beats:
            it.data_done = c
            self.wr_pend[p] = None
        else:
            w[1] = c + self.np
        self.publish_reqs(p)

    def publish_reqs(self, p):
        q = self.pend[p]
        while q and len(q[0].beats) >= q[0].data_beats:
            self.n_req += 1
            it = q.popleft()
            if self.cov:
                self.cov.sample_req(it, "pool" if it.hdr.pool else "vc", it.depth)
            self.req_ap.write(it)

    # ------------------------------------------------------------------ responses
    def match(self, r, kind):
        """-> (item, key, abandoned) or (None, key, False)."""
        k = (r.port_id, r.dst_phys_acc_id, r.tag)
        it = self.outstanding.get(k)
        if it is None and k in self.abandoned:
            return self.abandoned[k], k, True
        if not self.expect(it is not None, "UPLI-TAG-2", f"{kind} port {k[0]} for {k[1]} tag {k[2]}: "
                           "no such request outstanding"):
            return None, k, False
        ch = rules.rsp_channel(it.cmd)
        self.expect(ch == "either" or (ch == "read") == (kind == "RdRsp"), "UPLI-TAG-2", f"{kind} for {it}")
        self.expect(r.vc == it.vc, "UPLI-RSP-2", f"{kind} VC {r.vc} for {it}")
        if kind == "RdRsp" or r.status != rules.ISOLATE:
            self.expect(r.rsp_type == rules.rsp_type(it.cmd), "UPLI-RSP-4", f"{kind} type {r.rsp_type} for {it}")
        return it, k, False

    def on_rd(self, b):
        it, k, gone = self.match(b, "RdRsp")
        if it is None:
            return
        err = rules.rd_status_error(b.status, it.cmd)
        if err:
            self.fail(err[0], f"{err[1]}: {it}")
        st = self.rd_state.get(k)
        if st is None:
            n = it.rsp_beats or b.num_beats + 1
            single = b.num_beats == 0 and n > 1
            st = self.rd_state[k] = {"n": n, "single": single, "first": self.c, "beats": {}}
        n, got, i = st["n"], st["beats"], len(st["beats"])
        if st["single"]:
            ok = self.expect(b.num_beats == 0 and b.offset < n and b.offset not in got, "UPLI-DATA-2",
                             f"single-beat RdRsp Offset {b.offset} NumBeats {b.num_beats} of {it}")
        else:
            ok = self.expect(b.offset == i and b.num_beats == n - 1 and self.c == st["first"] + i * self.np,
                             "UPLI-DATA-2", f"multi-beat RdRsp beat {i}: Offset {b.offset} NumBeats {b.num_beats} "
                             f"{'not contiguous ' if self.c != st['first'] + i * self.np else ''}of {it}")
        self.expect(b.last == int(i == n - 1), "UPLI-DATA-2", f"RdRsp beat {i} of {n}: Last {b.last} of {it}")
        if ok:
            got[b.offset] = b
        if i == n - 1 or b.last:
            del self.rd_state[k]
            self.complete(k, UpliRspItem(req=it, rd=list(got.values()), cycle=self.c, single=st["single"]), gone)

    def on_wr(self, w):
        if w.status == rules.ISOLATE:
            self.expect(self.cfg.isolate_ok, "UPLI-RSP-1", "ISOLATE where it is not allowed")
            if self.iso_cycle is None:
                self.iso_cycle = self.c
                self.abandoned.update(self.outstanding)
                for it in self.outstanding.values():
                    self.depth[it.port] -= 1
                self.outstanding.clear()
                if self.cov:
                    self.cov.sample_iso()
            return
        it, k, gone = self.match(w, "WrRsp")
        if it is None:
            return
        err = rules.wr_status_error(w.status, it.cmd)
        if err:
            self.fail(err[0], f"{err[1]}: {it}")
        if has_data(it.cmd):
            self.expect(it.data_done is not None and self.c > it.data_done, "UPLI-RSP-3",
                        f"WrRsp before the cycle after the last OrigData beat of {it}")
        self.complete(k, UpliRspItem(req=it, wr=w, cycle=self.c), gone)

    def complete(self, k, r, gone=False):
        it = r.req
        r.abandoned = gone
        if gone:
            del self.abandoned[k]
        else:
            del self.outstanding[k]
            self.depth[it.port] -= 1
            if self.cov:
                ooo = any(o.port == it.port and o.cycle < it.cycle for o in self.outstanding.values())
                self.cov.sample_rsp(r, ooo)
        self.n_rsp += 1
        self.rsp_ap.write(r)

    # ------------------------------------------------------------------ end of test
    def own_bufs(self):
        """Receive buffers of the side an active agent plays."""
        rx = ("rd", "wr") if self.cfg.role == ORIGINATOR else ("req", "orig")
        return {ch: self.cfg.rx_bufs[ch] for ch in rx if ch in self.cfg.rx_bufs} if self.cfg.active else {}

    def end_check(self):
        """UPLI-CR-4: every credit back where the initial release put it; UPLI-CR-5: that release was exactly the
        receive buffers, per port and class."""
        if not (self.cfg.end_checks and self.connected):
            return
        for ch, bufs in {**self.own_bufs(), **self.cfg.exp_bufs}.items():
            want = port_capacity(bufs, self.cfg.num_vc, self.np)
            for p in range(4):
                if self.init_cr[ch][p] != want[p]:
                    self.fail("UPLI-CR-5", f"{ch} port {p}: initial credits {self.init_cr[ch][p]} "
                              f"[VC0..3, pool], receive buffers {want[p]}")
        if self.cov:
            for ch in CHANNELS:
                self.cov.sample_init_credit(ch, self.init_cr[ch][:self.np])
        for ch, m in self.credit.items():
            if ch in self.cfg.cr4_skip:
                continue
            for p in range(self.np):
                for cls in range(5):
                    if m.cnt[p][cls] != self.init_cr[ch][p][cls]:
                        self.fail("UPLI-CR-4", f"{ch} port {p} class {cls}: {m.cnt[p][cls]} credits at the end, "
                                  f"{self.init_cr[ch][p][cls]} released initially")

    def check_phase(self):
        self.end_check()
        assert not self.chk.errors, f"{len(self.chk.errors)} UPLI protocol errors, first: {self.chk.errors[0]}"

    def report_phase(self):
        self.logger.info(f"UPLI {self.cfg.prefix}: {self.n_req} requests, {self.n_rsp} responses, "
                         f"{len(self.outstanding)} outstanding, {len(self.chk.errors)} errors"
                         + (f", isolated at c{self.iso_cycle}" if self.iso_cycle is not None else ""))
