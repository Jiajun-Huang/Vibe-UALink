"""Memory-consistency scoreboard for one UPLI interface, DUT-independent.

It needs no knowledge of the Completer's memory: it keeps, per (destination, port, 64 B line), the bits it
knows (written by a request it saw, or returned by an earlier read) and checks every read against them.
Requests are applied in the order the monitor publishes them (Req order per port), so a read sees every
write issued before it on its port. Unknown bits are learned from the first read that returns them.
"""
from __future__ import annotations

from pyuvm import uvm_component, uvm_subscriber

from ..checks import Checker
from ..upli.items import has_data

FULL = (1 << 512) - 1


def be_mask(be):
    m = 0
    for i in range(64):
        if (be >> i) & 1:
            m |= 0xFF << (8 * i)
    return m


class _Tap(uvm_subscriber):
    def __init__(self, name, parent, fn):
        super().__init__(name, parent)
        self.fn = fn

    def write(self, t):
        self.fn(t)


class UpliScoreboard(uvm_component):
    """Connect a monitor's req_ap to .req_export and rsp_ap to .rsp_export."""

    def build_phase(self):
        self.req_tap = _Tap("req_tap", self, self.on_req)
        self.rsp_tap = _Tap("rsp_tap", self, self.on_rsp)
        self.chk = Checker(self.logger, "scoreboard")
        self.lines = {}                 # (dst, port, addr) -> [value, known-bit mask]
        self.n_rd = self.n_wr = self.n_err_rsp = 0

    @property
    def req_export(self):
        return self.req_tap.analysis_export

    @property
    def rsp_export(self):
        return self.rsp_tap.analysis_export

    def line(self, it, i):
        return self.lines.setdefault((it.dst_id, it.port, it.addr + 64 * i), [0, 0])

    def on_req(self, it):
        if has_data(it.cmd):
            for i, b in enumerate(it.beats):
                ln = self.line(it, i)
                m = be_mask(b.byte_en)
                ln[0] = (ln[0] & ~m) | (b.data & m)
                ln[1] |= m
        else:
            it.expect = [tuple(self.line(it, i)) for i in range(it.nb)]
        if it.rsp is not None:
            self.check(it.rsp)

    def on_rsp(self, r):
        r.req.rsp = r
        if not has_data(r.req.cmd) and r.req.expect is None:
            return                      # response before the request was published: checked in on_req
        self.check(r)

    def check(self, r):
        it = r.req
        if r.status or any(b.data_error for b in r.rd):
            self.n_err_rsp += 1
            return
        if r.wr is not None:
            self.n_wr += 1
            return
        self.n_rd += 1
        for i, b in enumerate(r.rd):
            val, mask = it.expect[i]
            self.chk.expect((b.data ^ val) & mask == 0, "SB-DATA-1",
                            f"{it} beat {i}: bits {((b.data ^ val) & mask):#x} differ")
            ln = self.line(it, i)
            ln[0] |= b.data & ~ln[1]
            ln[1] = FULL

    def check_phase(self):
        assert not self.chk.errors, f"{len(self.chk.errors)} scoreboard errors, first: {self.chk.errors[0]}"

    def report_phase(self):
        self.logger.info(f"scoreboard: {self.n_rd} reads checked, {self.n_wr} writes acknowledged, "
                         f"{self.n_err_rsp} error responses, {len(self.chk.errors)} mismatches")
