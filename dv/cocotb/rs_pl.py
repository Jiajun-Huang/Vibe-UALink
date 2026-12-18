"""Link between two ualink_station_rs at the RS-PCS interface (tb_station_rs): per PL and direction a
PCS / channel model (ualink.pl.pcs.PcsLink: AM Flits, FEC failures, miscorrections, bad sync headers,
Local Fault windows, Idle insertion / deletion, PMD power down). Same interface as dl_pl.StationPl for
cocotb_station.run; every DL flit a station transmits is still rule-checked with the DL model (TxChecker).

With Link Resiliency (resil) DL d owns PLs 2d and 2d+1: PL q of station a is linked to PL q of station b,
and the DL flits of both PLs go to the DL's rule checker in the order they start (the order the receiver
restores). A PL's link is down while the PMD at either end is in low power (pl_off, Link Folding).
Subclasses replace the channel (make_link / channel) and where the DL-PL interface is (station): phy_pl."""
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
        self.lf = []              # [(station whose receiver faults, PL, start word, words)]
        self.skew = {}            # PL -> extra latency in words (lane skew)
        self.late_max = None      # rate matching: most blocks overdue (PcsLink; None: its default bound)
        self.__dict__.update(kv)


class RsPl:
    def __init__(self, dut, np: int, cfg: RsPlCfg, rng, resil=False):
        self.dut, self.np, self.cfg, self.resil = dut, np, cfg, resil
        self.npl = 2 * np if resil else np
        self.peer = {"a": "b", "b": "a"}
        keys = [(s, q) for s in "ab" for q in range(self.npl)]
        # link (s, q): station s PL q transmits, the peer's PL q receives
        self.link = {(s, q): self.make_link(s, q, cfg, random.Random(rng.random())) for s, q in keys}
        dls = [(s, p) for s in "ab" for p in range(np)]
        self.chk = {k: TxChecker(f"{k[0]}{k[1]}") for k in dls}
        self.cap = {k: None for k in keys}
        self.order = {k: [] for k in dls}                  # PLs of the DL's flits in progress, by start
        self.done = {k: {} for k in dls}
        self.pl_flits = {k: 0 for k in keys}               # DL flits started per PL
        self.prev_state = {k: 0 for k in dls}
        self.pend_reset = {k: False for k in dls}         # a DL went down: the next flit it starts is new
        self.cap_reset = {k: False for k in keys}
        self.resets = {k: 0 for k in dls}
        self.unchecked = set()                             # DLs whose flits are not rule-checked (uerr)
        self.c = 0
        self.debug = bool(int(os.environ.get("RS_DEBUG", "0")))
        self.trace = {}

    def make_link(self, s, q, cfg, rng):
        return PcsLink(rng, latency=cfg.latency + cfg.skew.get(q, 0), p_fec=cfg.p_fec, p_bad=cfg.p_bad,
                       p_hdr=cfg.p_hdr, p_ins=cfg.p_ins, p_del=cfg.p_del, late_max=cfg.late_max,
                       lf=[(t0, n) for side, port, t0, n in cfg.lf if side == self.peer[s] and port == q])

    def station(self, s):
        """The module with station s's DL-PL interface (tx_dp_*)."""
        return getattr(self.dut, f"u_{s}")

    def tdm_slot(self):
        """The PL whose word the channel carries this cycle (the RS TDM counter, the same in both)."""
        return int(self.sig("a", "pcs_tx_port_id").value)

    def dl_of(self, q):
        return q // 2 if self.resil else q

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
                for q in range(self.npl):
                    v = (link_state[(s, self.dl_of(q))], (lf >> (2 * q)) & 3)
                    if self.trace.get((s, q)) != v:
                        self.dut._log.info(f"c{self.c} {s} PL{q}: link_state {v[0]} rs_link_fault {v[1]}")
                        self.trace[(s, q)] = v
        q = self.tdm_slot()
        off = {s: int(self.sig(s, "pl_off").value) for s in "ab"}
        for s in "ab":
            for p in range(self.np):
                st = link_state[(s, p)]
                if st in (0, 1) and self.prev_state[(s, p)] >= 2:
                    self.resets[(s, p)] += 1
                    self.pend_reset[(s, p)] = True
                self.prev_state[(s, p)] = st
            # DL flits for the rule checker, per DL in the order they start
            st_ = self.station(s)
            if int(st_.tx_dp_valid.value):
                pq = int(st_.tx_dp_port_id.value)
                ck, dk = (s, pq), (s, self.dl_of(pq))
                if int(st_.tx_dp_flit_start.value):
                    assert self.cap[ck] is None, f"{ck}: flit start inside a flit"
                    self.cap[ck] = []
                    self.cap_reset[ck], self.pend_reset[dk] = self.pend_reset[dk], False
                    self.order[dk].append(ck)
                    self.pl_flits[ck] += 1
                assert self.cap[ck] is not None, f"{ck}: beat outside a flit"
                self.cap[ck].append(int(st_.tx_dp_data.value))
                if len(self.cap[ck]) == 10:
                    self.done[dk][ck] = (from_beats(self.cap[ck]), self.cap_reset[ck])
                    self.cap[ck] = None
                    while self.order[dk] and self.order[dk][0] in self.done[dk]:
                        f, rst = self.done[dk].pop(self.order[dk].pop(0))
                        if rst:
                            self.chk[dk].reset()
                        if dk not in self.unchecked:
                            self.chk[dk].flit(f)
            self.channel(s, q, not (off[s] >> q & 1) and not (off[self.peer[s]] >> q & 1))
        self.c += 1

    def channel(self, s, q, on):
        """PL q from station s to its peer, this word time (q: the RS TDM slot)."""
        l = self.link[(s, q)]
        l.power(on)
        r = self.peer[s]
        blks = l.rx_word()
        self.sig(r, "pcs_rx_valid").value = 1
        self.sig(r, "pcs_rx_port_id").value = q
        self.sig(r, "pcs_rx_n").value = len(blks)
        self.sig(r, "pcs_rx_blk").value = pack_word(blks + [(0, 0)] * (8 - len(blks)))
        if int(self.sig(s, "pcs_tx_valid").value):
            l.tx_word(unpack_word(int(self.sig(s, "pcs_tx_blk").value)), int(self.sig(s, "pcs_tx_flit_start").value),
                      int(self.sig(s, "pcs_tx_am").value))
        else:
            l.tx_word(None, False, False)

    def end_check(self):
        for s in "ab":
            assert int(self.sig(s, "rs_err").value) == 0, f"{s}: rs_err {self.sig(s, 'rs_err').value}"
            if self.resil:
                assert int(self.sig(s, "dl_res_err").value) == 0, f"{s}: dl_res_err {self.sig(s, 'dl_res_err').value}"
