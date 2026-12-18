"""End-to-end request ordering (CS 2.7.9), for a DUT between two UPLI interfaces (or a fabric model).

Feed it every request entering the system (ingress) and every request leaving it (egress), e.g. the req_ap
of the monitors on both sides. Requests are matched by content (command, address, length, attributes,
data), not by Tag, which changes hop by hop. Ordering domains, per mode:
  "region"  (non-SO, default)  source, destination, VC and 256 B region
  "vc"      (SOL)              source, destination and VC
  "all"     (SO)               source and destination
Inside a domain egress must follow ingress order (UPLI-ORD-1). A request that leaves without having
entered, or never leaves (checked at the end, unless allow_drop), is also reported.
"""
from __future__ import annotations

from collections import defaultdict, deque

from pyuvm import uvm_component

from ..checks import Checker
from .scoreboard import _Tap


def signature(it):
    return (int(it.cmd), it.addr, it.ln, it.attr, tuple(b.data for b in it.beats),
            tuple(b.byte_en for b in it.beats))


def domain(it, mode):
    base = (it.src_id, it.dst_id)
    if mode == "all":
        return base
    if mode == "vc":
        return base + (it.vc,)
    return base + (it.vc, it.addr >> 8)


class OrderTracker:
    """Simulator-free core: ingress(it) / egress(it) return a list of (rule, message)."""

    def __init__(self, mode="region"):
        assert mode in ("region", "vc", "all"), mode
        self.mode = mode
        self.q = defaultdict(deque)                 # domain -> signatures in ingress order

    def ingress(self, it):
        self.q[domain(it, self.mode)].append((signature(it), str(it)))
        return []

    def egress(self, it):
        q, sig = self.q[domain(it, self.mode)], signature(it)
        for i, (s, name) in enumerate(q):
            if s == sig:
                del q[i]
                if i:
                    return [("UPLI-ORD-1", f"{it} overtook {i} earlier request(s) of its domain, first {q[0][1]}")]
                return []
        return [("UPLI-ORD-1", f"{it} left without having entered")]

    def leftover(self):
        return [("UPLI-ORD-1", f"{name} never left") for q in self.q.values() for _, name in q]


class UpliOrderChecker(uvm_component):
    """Connect the ingress monitor's req_ap to .ingress_export and the egress one's to .egress_export."""

    def __init__(self, name, parent, mode="region", allow_drop=False):
        super().__init__(name, parent)
        self.mode, self.allow_drop = mode, allow_drop

    def build_phase(self):
        self.core = OrderTracker(self.mode)
        self.chk = Checker(self.logger, "ordering")
        self.in_tap = _Tap("in_tap", self, lambda it: self.report(self.core.ingress(it)))
        self.out_tap = _Tap("out_tap", self, lambda it: self.report(self.core.egress(it)))

    @property
    def ingress_export(self):
        return self.in_tap.analysis_export

    @property
    def egress_export(self):
        return self.out_tap.analysis_export

    def report(self, errs):
        for rule, msg in errs:
            self.chk.fail(rule, msg)

    def check_phase(self):
        if not self.allow_drop:
            self.report(self.core.leftover())
        assert not self.chk.errors, f"{len(self.chk.errors)} ordering errors, first: {self.chk.errors[0]}"
