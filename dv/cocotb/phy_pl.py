"""Link between two ualink_station_phy at the PMA interface (tb_station_phy): per PL and direction a PMA /
SerDes / channel model (pma_ch.PmaLink: random bit offset, symbol errors, loss of signal, PMD power down),
so the real PCS + RS-FEC (ualink_pcs) runs at both ends. Everything else as rs_pl.RsPl: DL flits are
captured at each station's DL-PL interface and rule-checked per DL.

Configuration (RsPlCfg fields used): latency / skew (words), lf (loss of signal windows: (station whose
receiver loses the signal, PL, start word, words)), p_sym (a codeword gets 1-15 symbol errors: corrected),
p_fec (a codeword gets 16-40 symbol errors: uncorrectable, never two in a row so lock holds).
"""
from __future__ import annotations

from pma_ch import PmaLink
from rs_pl import RsPl


class PmaPl(RsPl):
    in_pins = ("pma_rx_valid", "pma_rx_port_id", "pma_rx_data", "pma_rx_sd")   # driven here, reset to 0

    def make_link(self, s, q, cfg, rng):
        p_sym, p_fec = getattr(cfg, "p_sym", 0.0), cfg.p_fec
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
        link.lf = link.los              # the names scenario code uses with the 64B/66B model (PcsLink)
        link.words = link.t = 0
        return link

    def station(self, s):
        return getattr(self.dut, f"u_{s}").u_rs

    def tdm_slot(self):
        return self.c % self.npl

    def channel(self, s, q, on):
        r = self.peer[s]
        if int(self.sig(s, "pma_tx_valid").value):
            self.link[(s, int(self.sig(s, "pma_tx_port_id").value))].tx_word(int(self.sig(s, "pma_tx_data").value))
        l = self.link[(s, q)]
        t = l.words
        l.words = l.t = t + 1
        l.power(on and not any(t0 <= t < t0 + n for t0, n in l.los))
        w, sd = l.rx_word()
        self.sig(r, "pma_rx_valid").value = 1
        self.sig(r, "pma_rx_port_id").value = q
        self.sig(r, "pma_rx_data").value = w
        if not hasattr(self, "sd"):
            self.sd = {k: 0 for k in self.link}
        self.sd[(r, q)] = int(sd)
        self.sig(r, "pma_rx_sd").value = sum(self.sd[(r, x)] << x for x in range(self.npl))

    def step(self, link_state):
        if self.debug:                  # RS_DEBUG: PCS lock and uncorrectable codewords per PL
            for s in "ab":
                lk = int(self.sig(s, "pcs_lock").value)
                un = int(self.sig(s, "fec_uncorr_cw").value)
                for q in range(self.npl):
                    v = ((lk >> q) & 1, (un >> (32 * q)) & 0xFFFFFFFF)
                    old = self.trace.get(("pcs", s, q))
                    if old is None or old[0] != v[0]:
                        self.dut._log.info(f"c{self.c} {s} PL{q}: pcs_lock {v[0]}, uncorrectable so far {v[1]}")
                    elif v[1] - old[1] and q == self.npl - 1:
                        self.dut._log.info(f"c{self.c} {s} PL{q}: uncorrectable {v[1]}")
                    self.trace[("pcs", s, q)] = v
        super().step(link_state)

    def fec_counts(self):
        """Per station: summed (corrected, uncorrectable, symbols) over its PLs."""
        out = {}
        for s in "ab":
            v = [int(self.sig(s, n).value) for n in ("fec_corr_cw", "fec_uncorr_cw", "fec_corr_sym")]
            out[s] = tuple(sum((x >> (32 * q)) & 0xFFFFFFFF for q in range(self.npl)) for x in v)
        return out

    def end_check(self):
        super().end_check()
        self.dut._log.info(f"PCS FEC counters (corrected, uncorrectable, symbols): {self.fec_counts()}")
