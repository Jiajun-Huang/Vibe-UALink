"""Link models between two stations, stepped once per cycle at the falling edge by the station control
component (ualink_vip.sys.station). Each captures every DL flit a station transmits at its DL-PL interface
and rule-checks it per DL (DlTxChecker), and carries the traffic to the peer station with impairments.

  StationPl  at the DL-PL interface (App. B TDM over NUM_PORTS ports, one beat per cycle): latency, CRC /
             FEC errors, lost flits, Local Faults.                                    (tb_station_pair)
  RsPl       at the RS-PCS interface (64B/66B words, ualink.pl.pcs.PcsLink): AM Flits, FEC failures,
             miscorrections, bad sync headers, Local Faults, Idle insertion / deletion, PMD power down;
             with Link Resiliency (resil) DL d owns PLs 2d and 2d+1.                   (tb_station_rs)
  PmaPl      at the PMA word interface (pma_channel.PmaLink): bit offsets, symbol errors, loss of signal,
             so the real PCS + RS-FEC runs at both ends.                     (tb_station_phy, tb_accel)

Interface: step(link_state) with link_state[(station, port)] = DL link state; chk (per-DL DlTxChecker),
resets[(station, port)], stats; in_pins / cfg_pins: pins the model drives / the configuration pins the
station control clears; end_check(fail): status pins of the PL blocks.
"""
from __future__ import annotations

import heapq
import random

from ualink.dl.flit import beats, from_beats
from ualink.pl.pcs import PcsLink

from ..dl import DlTxChecker
from ..tlflit import TlFlitChecker
from .pcscheck import PcsTxChecker
from .pma_channel import PmaLink
from .rscheck import RsTxChecker
from .words import pack_word, unpack_word

EV_IDLE, EV_RF, EV_BAD, EV_LF = 0x1, 0x2, 0xE, 0xF
DL_PL_IN = ("tx_pd_ready", "tx_pd_flit_start", "tx_pd_group_start", "tx_pd_port_id", "rx_pd_valid",
            "rx_pd_flit_start", "rx_pd_data_err", "rx_pd_data", "rx_pd_link_event", "rx_pd_port_id")


class PlCfg:
    def __init__(self, **kv):
        self.latency = 2          # flit slots on the wire (per port)
        self.group = 4
        self.p_bad = 0.0
        self.p_fec = 0.0
        self.p_drop = 0.0
        self.lf = []              # [(station whose receiver faults, port, start slot, slots)]
        self.__dict__.update(kv)


class StationPl:
    """PL model between pairs of stations (App. B, TDM over np ports; one beat per cycle).

    Port p owns the cycles c with c % np == p; its k-th slot is cycle k * np + p. A DL flit per 10 slots
    while the DL is active (Idle / Remote Fault control flits otherwise), delivered to the same port of the
    other station. to_switch: the sides that are accelerators on a switch with INC security (CS 8.6)."""
    in_pins = DL_PL_IN
    cfg_pins = ()

    def __init__(self, dut, np: int, r2v: int, cfg: PlCfg, rng, chk, pairs=(("a", "b"),), auth=False,
                 to_switch=()):
        self.dut, self.np, self.r2v, self.cfg, self.rng, self.ck = dut, np, r2v, cfg, rng, chk
        self.peer = {}
        for x, y in pairs:
            self.peer[x], self.peer[y] = y, x
        self.sides = tuple(self.peer)
        keys = [(s, p) for s in self.sides for p in range(np)]
        self.chk = {k: DlTxChecker(f"{k[0]}{k[1]}", chk, tl_chk=TlFlitChecker(
            f"{k[0]}{k[1]}", chk, auth=auth, to_switch=k[0] in to_switch)) for k in keys}
        self.active = {k: 0 for k in keys}
        self.tx_on = {k: False for k in keys}
        self.nflit = {k: 0 for k in keys}
        self.starts = {k: [] for k in keys}          # start slots of requested flits, oldest first
        self.cap = {k: None for k in keys}
        self.wire = {k: [] for k in keys}            # towards the same port of the peer
        self.rx_sched = {k: {} for k in keys}        # slot -> (start, beat)
        self.rx_post = {k: {} for k in keys}         # slot -> (data_err, event)
        self.rf_seen = {k: -100 for k in keys}
        self.prev_state = {k: 0 for k in keys}
        self.pend_reset = {k: False for k in keys}
        self.marks = {k: [] for k in keys}
        self.resets = {k: 0 for k in keys}
        self.stats = {k: 0 for k in ("bad", "fec", "drop", "lost_lf", "ctrl", "data")}
        self.c = 0

    def sig(self, s, name):
        return getattr(self.dut, f"{s}_{name}")

    def in_lf(self, s, p, k):
        return any(side == s and port == p and t0 <= k < t0 + n for side, port, t0, n in self.cfg.lf)

    def step(self, link_state):
        np, c = self.np, self.c
        p, k = c % np, c // np
        for s in self.sides:
            q = self.peer[s]
            key = (s, p)
            for pp in range(np):                     # link resets: flits started after them restart the checker
                st = link_state[(s, pp)]
                if st in (0, 1) and self.prev_state[(s, pp)] >= 2:
                    self.resets[(s, pp)] += 1
                    self.pend_reset[(s, pp)] = True
                self.prev_state[(s, pp)] = st
            dq = int(self.sig(s, "tx_dp_port_id").value)      # tx_dp_active comes in the slot of tx_dp_port_id
            if dq < np:
                self.active[(s, dq)] = int(self.sig(s, "tx_dp_active").value)
            if int(self.sig(s, "tx_dp_valid").value):        # capture DL beats
                ck = (s, dq)
                if int(self.sig(s, "tx_dp_flit_start").value):
                    if self.cap[ck] is not None:
                        self.ck.fail("DLPL-1", f"{ck}: flit start inside a flit")
                    self.cap[ck] = (self.starts[ck].pop(0) if self.starts[ck] else k, [])
                if self.cap[ck] is None:
                    self.ck.fail("DLPL-1", f"{ck}: beat outside a flit")
                else:
                    self.cap[ck][1].append(int(self.sig(s, "tx_dp_data").value))
                    if len(self.cap[ck][1]) == 10:
                        b = from_beats(self.cap[ck][1])
                        if self.marks[ck] and self.marks[ck].pop(0):
                            self.chk[ck].reset()
                        self.chk[ck].flit(b)
                        self.push(ck, self.cap[ck][0], "data", b)
                        self.cap[ck] = None
            first = grp = False                      # Tx PL request for port p of station s
            if k % 10 == 0:
                if self.in_lf(s, p, k):
                    kind = EV_RF
                elif k - self.rf_seen[key] <= 2:
                    kind = EV_IDLE
                elif self.active[key]:
                    kind = None
                else:
                    kind = EV_IDLE
                self.tx_on[key] = kind is None
                if kind is not None:
                    self.push(key, k, kind, None)
                else:
                    first = True
                    grp = self.nflit[key] % self.cfg.group == 0
                    self.nflit[key] += 1
                    self.starts[key].append(k)
                    self.marks[key].append(self.pend_reset[key])
                    self.pend_reset[key] = False
            self.sig(s, "tx_pd_port_id").value = p
            self.sig(s, "tx_pd_ready").value = int(self.tx_on[key])
            self.sig(s, "tx_pd_flit_start").value = int(first)
            self.sig(s, "tx_pd_group_start").value = int(grp)
            if k % 10 == 0:                          # deliver port p of s -> port p of q
                self.deliver(key, (q, p), k)
            rk = (q, p)
            sch = self.rx_sched[rk].pop(k, None)
            post = self.rx_post[rk].pop(k, (0, 0))
            lf = self.in_lf(q, p, k)
            self.sig(q, "rx_pd_port_id").value = p
            self.sig(q, "rx_pd_valid").value = int(sch is not None and not lf)
            self.sig(q, "rx_pd_flit_start").value = int(sch is not None and sch[0])
            self.sig(q, "rx_pd_data").value = sch[1] if sch is not None else 0
            self.sig(q, "rx_pd_data_err").value = post[0]
            self.sig(q, "rx_pd_link_event").value = EV_LF if lf else post[1]
            if post[1] == EV_RF and not lf:
                self.rf_seen[rk] = k
        self.c += 1

    def push(self, key, start, kind, data):
        ready = start + 10 + (self.r2v + self.np - 1) // self.np + 1 + self.cfg.latency
        heapq.heappush(self.wire[key], (start, ready, kind, data))

    def deliver(self, src, dst, k):
        w = self.wire[src]
        if not w or w[0][1] > k:
            return
        _, _, kind, data = heapq.heappop(w)
        s, p = dst
        if self.in_lf(s, p, k) or any(side == s and port == p and k <= t0 < k + 11
                                      for side, port, t0, _ in self.cfg.lf):
            self.stats["lost_lf"] += 1
            return
        if kind != "data":
            self.stats["ctrl"] += 1
            self.rx_post[dst][k + 10] = (0, kind)
            return
        self.stats["data"] += 1
        r = self.rng.random()
        err = 0
        if r < self.cfg.p_drop:
            self.stats["drop"] += 1
            self.rx_post[dst][k + 10] = (0, EV_BAD)
            return
        if r < self.cfg.p_drop + self.cfg.p_bad:
            self.stats["bad"] += 1
            data = bytearray(data)
            data[self.rng.randrange(640)] ^= 1 << self.rng.randrange(8)
        elif r < self.cfg.p_drop + self.cfg.p_bad + self.cfg.p_fec:
            self.stats["fec"] += 1
            err = 1
        for i, x in enumerate(beats(data)):
            self.rx_sched[dst][k + i] = (i == 0, x)
        self.rx_post[dst][k + 10] = (err, 0)

    def end_check(self, fail):
        for c in self.chk.values():
            c.end_check()

    def export_cov(self, tag: str | None):
        if not tag:
            return
        for c in self.chk.values():
            c.cov.export(tag)
            if c.tl_chk is not None:
                c.tl_chk.cov.export(tag)


class RsPlCfg:
    def __init__(self, **kv):
        self.latency = 2          # words
        self.p_fec = self.p_bad = self.p_hdr = self.p_ins = self.p_del = 0.0
        self.p_sym = 0.0          # PmaPl: codewords with correctable symbol errors
        self.lf = []              # [(station whose receiver faults, PL, start word, words)]
        self.skew = {}            # PL -> extra latency in words (lane skew)
        self.late_max = None      # rate matching: most blocks overdue (PcsLink; None: its default bound)
        self.__dict__.update(kv)


class RsPl:
    """Link between two ualink_station_rs at the RS-PCS interface: per PL and direction a PcsLink. With Link
    Resiliency the DL flits of both PLs of a DL go to its rule checker in the order they start (the order
    the receiver restores). A PL's link is down while the PMD at either end is in low power (pl_off)."""
    in_pins = ("pcs_rx_valid", "pcs_rx_port_id", "pcs_rx_n", "pcs_rx_blk")
    R2V = 3                                                # DL_R2V of the benches with an RS
    cfg_pins = ("dl_err_inject", "lw_req", "lw_tgt", "lw_prio", "lw_lock_clr", "ras_ctl", "cfg_recover_en")

    def __init__(self, dut, np: int, cfg: RsPlCfg, rng, chk, resil=False, auth=False):
        self.dut, self.np, self.cfg, self.resil, self.ck = dut, np, cfg, resil, chk
        self.npl = 2 * np if resil else np
        self.peer = {"a": "b", "b": "a"}
        keys = [(s, q) for s in "ab" for q in range(self.npl)]
        self.link = {(s, q): self.make_link(s, q, cfg, random.Random(rng.random())) for s, q in keys}
        dls = [(s, p) for s in "ab" for p in range(np)]
        self.chk = {k: DlTxChecker(f"{k[0]}{k[1]}", chk, tl_chk=TlFlitChecker(f"{k[0]}{k[1]}", chk, auth=auth))
                    for k in dls}
        self.rs_chk = {k: RsTxChecker(f"{k[0]}{k[1]}", chk) for k in keys}
        self.cap = {k: None for k in keys}
        self.order = {k: [] for k in dls}                  # PLs of the DL's flits in progress, by start
        self.done = {k: {} for k in dls}
        self.pl_flits = {k: 0 for k in keys}               # DL flits started per PL
        self.prev_state = {k: 0 for k in dls}
        self.pend_reset = {k: None for k in dls}          # cycle a DL went down: the next flit it starts is new
        self.cap_reset = {k: False for k in keys}
        self.resets = {k: 0 for k in dls}
        self.unchecked = set()                             # DLs whose flits are not rule-checked (uerr)
        self.c = 0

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
        for lk in self.link.values():
            for k, v in lk.stats.items():
                tot[k] = tot.get(k, 0) + v
        return tot

    def sig(self, s, name):
        return getattr(self.dut, f"{s}_{name}")

    def step(self, link_state):
        q = self.tdm_slot()
        off = {s: int(self.sig(s, "pl_off").value) for s in "ab"}
        for s in "ab":
            for p in range(self.np):
                st = link_state[(s, p)]
                if st in (0, 1) and self.prev_state[(s, p)] >= 2:
                    self.resets[(s, p)] += 1
                    self.pend_reset[(s, p)] = self.c
                self.prev_state[(s, p)] = st
            st_ = self.station(s)                    # DL flits for the rule checker, per DL in start order
            if int(st_.tx_dp_valid.value):
                pq = int(st_.tx_dp_port_id.value)
                ck, dk = (s, pq), (s, self.dl_of(pq))
                if int(st_.tx_dp_flit_start.value):
                    if self.cap[ck] is not None:
                        self.ck.fail("DLPL-1", f"{ck}: flit start inside a flit")
                    self.cap[ck] = []
                    # tx_dp_* is R2V cycles behind the DL: a flit from before the reset may still come out
                    t0 = self.pend_reset[dk]
                    self.cap_reset[ck] = t0 is not None and self.c >= t0 + self.R2V
                    if self.cap_reset[ck]:
                        self.pend_reset[dk] = None
                    self.order[dk].append(ck)
                    self.pl_flits[ck] += 1
                if self.cap[ck] is None:
                    self.ck.fail("DLPL-1", f"{ck}: beat outside a flit")
                else:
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
        lk = self.link[(s, q)]
        lk.power(on)
        r = self.peer[s]
        blks = lk.rx_word()
        self.sig(r, "pcs_rx_valid").value = 1
        self.sig(r, "pcs_rx_port_id").value = q
        self.sig(r, "pcs_rx_n").value = len(blks)
        self.sig(r, "pcs_rx_blk").value = pack_word(blks + [(0, 0)] * (8 - len(blks)))
        if int(self.sig(s, "pcs_tx_valid").value):
            tx_blks = unpack_word(int(self.sig(s, "pcs_tx_blk").value))
            fs = bool(int(self.sig(s, "pcs_tx_flit_start").value))
            am = bool(int(self.sig(s, "pcs_tx_am").value))
            self.rs_chk[(s, q)].word(tx_blks, fs, am)
            lk.tx_word(tx_blks, fs, am)
        else:
            lk.tx_word(None, False, False)

    def end_check(self, fail):
        for c in self.chk.values():
            c.end_check()
        for s in "ab":
            if int(self.sig(s, "rs_err").value):
                fail("SYS-ERR-1", f"{s}: rs_err {self.sig(s, 'rs_err').value}")
            if self.resil and int(self.sig(s, "dl_res_err").value):
                fail("SYS-ERR-1", f"{s}: dl_res_err {self.sig(s, 'dl_res_err').value}")

    def export_cov(self, tag: str | None):
        if not tag:
            return
        for c in self.chk.values():
            c.cov.export(tag)
            if c.tl_chk is not None:
                c.tl_chk.cov.export(tag)
        for rc in self.rs_chk.values():
            rc.cov.export(tag)


class PmaPl(RsPl):
    """Link between two ualink_station_phy at the PMA interface. RsPlCfg fields used: latency / skew (words),
    lf (loss of signal windows), p_sym (a codeword gets 1-15 symbol errors: corrected), p_fec (16-40:
    uncorrectable, never two in a row so lock holds)."""
    in_pins = ("pma_rx_valid", "pma_rx_port_id", "pma_rx_data", "pma_rx_sd")

    def __init__(self, dut, np: int, cfg: RsPlCfg, rng, chk, resil=False, auth=False):
        super().__init__(dut, np, cfg, rng, chk, resil=resil, auth=auth)
        self.sd = {k: 0 for k in self.link}
        self.pcs_chk = {s: PcsTxChecker(s, self.npl, chk) for s in "ab"}

    def make_link(self, s, q, cfg, rng):
        p_sym, p_fec = cfg.p_sym, cfg.p_fec
        last = [0]

        def err(k):
            if k < 4:
                return 0
            r, n = rng.random(), 0
            if r < p_fec and last[0] <= 15:
                n = rng.randint(16, 40)
            elif r < p_fec + p_sym:
                n = rng.randint(1, 15)
            last[0] = n
            return n
        link = PmaLink(rng, latency=cfg.latency + cfg.skew.get(q, 0), err=err)
        link.los = [(t0, n) for side, port, t0, n in cfg.lf if side == self.peer[s] and port == q]
        link.lf = link.los              # the name scenarios use with the 64B/66B model (PcsLink)
        link.words = link.t = 0
        return link

    def station(self, s):
        return getattr(self.dut, f"u_{s}").u_rs

    def tdm_slot(self):
        return self.c % self.npl

    def channel(self, s, q, on):
        r = self.peer[s]
        if int(self.sig(s, "pma_tx_valid").value):
            pid = int(self.sig(s, "pma_tx_port_id").value)
            w_tx = int(self.sig(s, "pma_tx_data").value)
            self.pcs_chk[s].word(pid, w_tx, cycle=self.c)
            self.link[(s, pid)].tx_word(w_tx)
        lk = self.link[(s, q)]
        t = lk.words
        lk.words = lk.t = t + 1
        lk.power(on and not any(t0 <= t < t0 + n for t0, n in lk.los))
        w, sd = lk.rx_word()
        self.sig(r, "pma_rx_valid").value = 1
        self.sig(r, "pma_rx_port_id").value = q
        self.sig(r, "pma_rx_data").value = w
        self.sd[(r, q)] = int(sd)
        self.sig(r, "pma_rx_sd").value = sum(self.sd[(r, x)] << x for x in range(self.npl))

    def fec_counts(self):
        """Per station: summed (corrected, uncorrectable, symbols) over its PLs."""
        out = {}
        for s in "ab":
            v = [int(self.sig(s, n).value) for n in ("fec_corr_cw", "fec_uncorr_cw", "fec_corr_sym")]
            out[s] = tuple(sum((x >> (32 * q)) & 0xFFFFFFFF for q in range(self.npl)) for x in v)
        return out

    def export_cov(self, tag: str | None):
        if not tag:
            return
        super().export_cov(tag)
        for pc in self.pcs_chk.values():
            pc.cov.export(tag)
            for rc in pc.rs.values():
                rc.cov.export(tag)
