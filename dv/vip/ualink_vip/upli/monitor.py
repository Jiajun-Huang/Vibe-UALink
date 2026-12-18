"""UPLI monitor: passive, works on any interface (VIP <-> VIP, VIP <-> DUT, or DUT <-> DUT).

Every cycle it checks the connection handshake, credits and TDM (rules in checks.py), assembles beats into
transactions and publishes them:
  req_ap  UpliReqItem  each request once its OrigData is complete, in Req order per port
  rsp_ap  UpliRspItem  each complete response, with .req set to the request it answers
"""
from __future__ import annotations

from collections import deque

import cocotb
from pyuvm import ConfigDB, uvm_analysis_port, uvm_monitor

from ualink._gen import UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.upli.credit import POOL, CreditSenderModel

from ..checks import Checker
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


class UpliMonitor(uvm_monitor):
    def build_phase(self):
        self.cfg = ConfigDB().get(self, "", "cfg")
        self.req_ap = uvm_analysis_port("req_ap", self)
        self.rsp_ap = uvm_analysis_port("rsp_ap", self)
        self.chk = Checker(self.logger, f"UPLI {self.cfg.prefix}")
        self.credit = {ch: CreditSenderModel(init_hold=self.cfg.chk_init_hold) for ch in CHANNELS}
        self.tdm = {"req": TdmTracker(self.cfg.num_ports), "rd": TdmTracker(self.cfg.num_ports),
                    "wr": TdmTracker(self.cfg.num_ports)}
        self.hs_prev = (0, 0, 0, 0)
        self.pend = {p: deque() for p in range(4)}    # requests in Req order, waiting for OrigData
        self.outstanding = {}                         # (port, src id, tag) -> UpliReqItem
        self.rd_beats = {}                            # same key -> RdRsp beats so far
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

    # ------------------------------------------------------------------ one cycle
    def sample(self):
        v, c, ck = self.vif.get, self.c, self.chk
        hs = tuple(v(n) for n in HS)
        if self.cfg.checks:
            for n, a, b in zip(HS, self.hs_prev, hs):
                ck.expect(not (a and not b), "UPLI-CONN-1", f"{n} deasserted", c)
        self.hs_prev = hs
        orig_req, orig_ack, comp_req, comp_ack = hs
        full = all(hs)
        out_en = {"originator": orig_req and comp_ack, "completer": comp_req and orig_ack}

        beats = {}
        for ch, (vld, pay, crn, cls_, sender) in CHANNELS.items():
            beat = cls_.unpack(v(pay)) if v(vld) else None
            beats[ch] = beat
            bus = v(crn)
            if self.cfg.checks:
                self.check_credit(ch, beat, bus, full, out_en["completer" if sender == "originator" else "originator"])
        if self.cfg.checks:
            port = {ch: (b.port_id if b is not None else None) for ch, b in beats.items()}
            for e in self.tdm["req"].cycle(port["req"], port["orig"]):
                ck.fail("UPLI-TDM-1", f"Req/OrigData {e}", c)
            for ch in ("rd", "wr"):
                for e in self.tdm[ch].cycle(port[ch]):
                    ck.fail("UPLI-TDM-1", f"{ch} {e}", c)

        busy = beats["req"] is not None or beats["orig"] is not None
        if busy:
            self.run += 1
        elif self.run:
            if self.cov:
                self.cov.sample_run(self.run)
            self.run = 0

        if beats["req"] is not None:
            self.on_req(beats["req"])
        if beats["orig"] is not None:
            self.on_orig(beats["orig"])
        if beats["rd"] is not None:
            self.on_rd(beats["rd"])
        if beats["wr"] is not None:
            self.on_wr(beats["wr"])

    def check_credit(self, ch, beat, bus, full, receiver_out):
        """Credits for channel ch: returned by the receiver on bus, spent by beat."""
        c, ck, m = self.c, self.chk, self.credit[ch]
        idn, groups = decode(bus)
        if not receiver_out:
            ck.expect(not groups and not any(idn), "UPLI-CONN-3", f"{ch} credit return before connected", c)
        good = []
        for p, cls, n in groups:
            if ck.expect(1 <= n <= 4, "UPLI-CR-3", f"{ch} port {p}: {n} credits in one return", c):
                good.append((p, cls, n))
        b = None
        if self.cov and good:
            self.cov.sample_credit(ch, returns=[n for _, _, n in good])
        if beat is not None:
            p, cls = beat.port_id, POOL if beat.pool else beat.vc
            ok = ck.expect(full, "UPLI-CONN-2", f"{ch} beat before connected", c)
            ok = ok and ck.expect(m.init_complete[p], "UPLI-CR-1", f"{ch} beat on port {p} before credit init", c)
            ok = ok and ck.expect(m.cnt[p][cls] > 0, "UPLI-CR-2", f"{ch} beat on port {p} class {cls} without credit", c)
            b = (p, cls) if ok else None
        m.cycle(good, idn, b)
        if self.cov and b is not None:
            kind = "pool" if b[1] == POOL else "vc"
            self.cov.sample_credit(ch, used=kind, exhausted=kind if m.cnt[b[0]][b[1]] == 0 else None)

    # ------------------------------------------------------------------ transactions
    def on_req(self, h):
        it = UpliReqItem.from_wire(h, self.c)
        k = it.key()
        self.chk.expect(k not in self.outstanding, "UPLI-TAG-1", f"tag {h.tag} reused: {it}", self.c)
        self.outstanding[k] = it
        it.depth = self.depth[h.port_id]
        self.depth[h.port_id] += 1
        self.pend[h.port_id].append(it)
        self.publish_reqs(h.port_id)

    def on_orig(self, b):
        p = b.port_id
        it = next((x for x in self.pend[p] if len(x.beats) < x.data_beats), None)
        if not self.chk.expect(it is not None, "UPLI-DATA-1", f"OrigData on port {p} with no write waiting", self.c):
            return
        i = len(it.beats)
        self.chk.expect(b.offset == i and b.last == int(i == it.nb - 1), "UPLI-DATA-1",
                        f"beat {i} of {it}: Offset {b.offset} Last {b.last}", self.c)
        it.beats.append(b)
        if self.cov:
            self.cov.sample_wdata(it, b)
        self.publish_reqs(p)

    def publish_reqs(self, p):
        q = self.pend[p]
        while q and len(q[0].beats) == q[0].data_beats:
            self.n_req += 1
            it = q.popleft()
            if self.cov:
                self.cov.sample_req(it, "pool" if it.hdr.pool else "vc", it.depth)
            self.req_ap.write(it)

    def match(self, r, kind):
        k = (r.port_id, r.dst_phys_acc_id, r.tag)
        it = self.outstanding.get(k)
        if not self.chk.expect(it is not None, "UPLI-TAG-2", f"{kind} port {k[0]} for {k[1]} tag {k[2]}: "
                               "no such request outstanding", self.c):
            return None, k
        self.chk.expect((kind == "RdRsp") == (not has_data(it.cmd)), "UPLI-TAG-2", f"{kind} for {it}", self.c)
        return it, k

    def on_rd(self, b):
        it, k = self.match(b, "RdRsp")
        if it is None:
            return
        got = self.rd_beats.setdefault(k, [])
        i = len(got)
        self.chk.expect(b.offset == i and b.num_beats == it.nb - 1 and b.last == int(i == it.nb - 1),
                        "UPLI-DATA-2", f"beat {i} of {it}: Offset {b.offset} NumBeats {b.num_beats} Last {b.last}",
                        self.c)
        got.append(b)
        if b.last or len(got) == it.nb:
            del self.rd_beats[k]
            self.complete(k, UpliRspItem(req=it, rd=got, cycle=self.c))

    def on_wr(self, w):
        it, k = self.match(w, "WrRsp")
        if it is None:
            return
        self.complete(k, UpliRspItem(req=it, wr=w, cycle=self.c))

    def complete(self, k, r):
        it = r.req
        del self.outstanding[k]
        self.depth[it.port] -= 1
        if self.cov:
            # out of order: an older request on the same port is still waiting
            ooo = any(o.port == it.port and o.cycle < it.cycle for o in self.outstanding.values())
            self.cov.sample_rsp(r, ooo)
        self.n_rsp += 1
        self.rsp_ap.write(r)

    # ------------------------------------------------------------------ end of test
    def check_phase(self):
        assert not self.chk.errors, f"{len(self.chk.errors)} UPLI protocol errors, first: {self.chk.errors[0]}"

    def report_phase(self):
        self.logger.info(f"UPLI {self.cfg.prefix}: {self.n_req} requests, {self.n_rsp} responses, "
                         f"{len(self.outstanding)} outstanding, {len(self.chk.errors)} errors")
