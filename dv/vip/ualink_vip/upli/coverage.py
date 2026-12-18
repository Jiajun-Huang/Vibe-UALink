"""UPLI functional coverage (first cut: counted bins, reported at the end of the test).

TODO: move to cocotb-coverage (CoverPoint / CoverCross) and export the coverage database.
"""
from __future__ import annotations

from collections import Counter

from pyuvm import uvm_subscriber

from ualink._gen import ReqCmd

# bins: cmd x beats, port, vc x credit class
CMDS = (ReqCmd.READ, ReqCmd.WRITE, ReqCmd.WRITE_FULL)


class UpliCoverage(uvm_subscriber):
    def build_phase(self):
        self.hits = Counter()

    def write(self, it):
        h = it.hdr
        self.hits[("cmd_nb", int(it.cmd), it.nb)] += 1
        self.hits[("port", it.port)] += 1
        self.hits[("vc_cls", it.vc, "pool" if h.pool else "vc")] += 1

    def goals(self, num_ports, num_vc):
        g = {("cmd_nb", int(c), n) for c in CMDS for n in range(1, 5)}
        g |= {("port", p) for p in range(num_ports)}
        g |= {("vc_cls", v, k) for v in range(num_vc) for k in ("pool", "vc")}
        return g

    def report_phase(self):
        cfg = self.get_parent().cfg
        g = self.goals(cfg.num_ports, cfg.num_vc)
        hit = {k for k in g if self.hits[k]}
        miss = sorted(g - hit, key=str)
        self.logger.info(f"UPLI {cfg.prefix} coverage: {len(hit)}/{len(g)} bins"
                         + (f"; missed {miss[:8]}{' ...' if len(miss) > 8 else ''}" if miss else ""))
