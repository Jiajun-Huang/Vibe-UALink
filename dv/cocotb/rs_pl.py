"""Link between two ualink_station_rs at the RS-PCS interface (tb_station_rs): per port and direction a
PCS / channel model (ualink.pl.pcs.PcsLink: AM Flits, FEC failures, miscorrections, bad sync headers,
Local Fault windows, Idle insertion / deletion). Same interface as dl_pl.StationPl for cocotb_station.run;
every DL flit a station transmits is still rule-checked with the DL model (TxChecker)."""
from __future__ import annotations

import os
import random

from dl_pl import TxChecker
from rs_pcs import pack_word, unpack_word
from ualink.dl.flit import from_beats
from ualink.pl.pcs import PcsLink


class RsPlCfg:
    def __init__(self, **kv):
        self.latency = 2          # words
        self.p_fec = self.p_bad = self.p_hdr = self.p_ins = self.p_del = 0.0
        self.lf = []              # [(station whose receiver faults, port, start slot, slots)]
        self.__dict__.update(kv)


class RsPl:
    def __init__(self, dut, np: int, cfg: RsPlCfg, rng):
        self.dut, self.np, self.cfg = dut, np, cfg
        self.peer = {"a": "b", "b": "a"}
        keys = [(s, p) for s in "ab" for p in range(np)]
        # link (s, p): station s port p transmits, peer port p receives
        self.link = {(s, p): PcsLink(random.Random(rng.random()), latency=cfg.latency, p_fec=cfg.p_fec,
                                     p_bad=cfg.p_bad, p_hdr=cfg.p_hdr, p_ins=cfg.p_ins, p_del=cfg.p_del,
                                     lf=[(t0, n) for side, port, t0, n in cfg.lf
                                         if side == self.peer[s] and port == p])
                     for s, p in keys}
        self.chk = {k: TxChecker(f"{k[0]}{k[1]}") for k in keys}
        self.cap = {k: None for k in keys}
        self.prev_state = {k: 0 for k in keys}
        self.pend_reset = {k: False for k in keys}
        self.resets = {k: 0 for k in keys}
        self.c = 0
        self.debug = bool(int(os.environ.get("RS_DEBUG", "0")))
        self.trace = {}

    @property
    def stats(self):
        tot = {}
        for l in self.link.values():
            for k, v in l.stats.items():
                tot[k] = tot.get(k, 0) + v
        return tot

    def sig(self, s, name):
        return getattr(self.dut, f"{s}_{name}")

    def step(self, link_state):
        """One cycle at the falling edge (the RS outputs come from registers)."""
        if self.debug:
            for s in "ab":
                lf = int(self.sig(s, "rs_link_fault").value)
                for pp in range(self.np):
                    v = (link_state[(s, pp)], (lf >> (2 * pp)) & 3)
                    if self.trace.get((s, pp)) != v:
                        self.dut._log.info(f"c{self.c} {s}{pp}: link_state {v[0]} rs_link_fault {v[1]}")
                        self.trace[(s, pp)] = v
        p = int(self.sig("a", "pcs_tx_port_id").value)          # the RS TDM counter (same in both)
        for s in "ab":
            for pp in range(self.np):
                st = link_state[(s, pp)]
                if st in (0, 1) and self.prev_state[(s, pp)] >= 2:
                    self.resets[(s, pp)] += 1
                    self.pend_reset[(s, pp)] = True
                self.prev_state[(s, pp)] = st
            # DL flits for the rule checker
            st_ = getattr(self.dut, f"u_{s}")
            if int(st_.tx_dp_valid.value):
                ck = (s, int(st_.tx_dp_port_id.value))
                if int(st_.tx_dp_flit_start.value):
                    assert self.cap[ck] is None, f"{ck}: flit start inside a flit"
                    self.cap[ck] = []
                assert self.cap[ck] is not None, f"{ck}: beat outside a flit"
                self.cap[ck].append(int(st_.tx_dp_data.value))
                if len(self.cap[ck]) == 10:
                    if self.pend_reset[ck]:
                        self.chk[ck].reset()
                        self.pend_reset[ck] = False
                    self.chk[ck].flit(from_beats(self.cap[ck]))
                    self.cap[ck] = None
            # port p: s -> peer
            l = self.link[(s, p)]
            q = self.peer[s]
            blks = l.rx_word()
            self.sig(q, "pcs_rx_valid").value = 1
            self.sig(q, "pcs_rx_port_id").value = p
            self.sig(q, "pcs_rx_n").value = len(blks)
            self.sig(q, "pcs_rx_blk").value = pack_word(blks + [(0, 0)] * (8 - len(blks)))
            if int(self.sig(s, "pcs_tx_valid").value):
                l.tx_word(unpack_word(int(self.sig(s, "pcs_tx_blk").value)), int(self.sig(s, "pcs_tx_flit_start").value),
                          int(self.sig(s, "pcs_tx_am").value))
            else:
                l.tx_word(None, False, False)
        self.c += 1

    def end_check(self):
        for s in "ab":
            assert int(self.sig(s, "rs_err").value) == 0, f"{s}: rs_err {self.sig(s, 'rs_err').value}"
