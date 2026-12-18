"""PCS + channel model at the 64B/66B interface, one direction of one port (DL/PL 3.2.4.6, 3.3, R11, R13).

The transmit RS hands over words of 8 blocks with flit_start / am sidebands. Each codeword (Flit Code
Sequence, 80 blocks) reaches the receive RS after `latency` words, with what the PCS pair does to it:
  am     the Rx PCS turns a Start Flit into an AM Flit: its first n_am blocks become 0x78 / all 0xFF
  fec    an uncorrectable codeword: every block's sync header invalid (0b00)
  bad    a codeword the FEC corrected wrongly: one payload bit of a data block flipped (the DL CRC sees it)
  hdr    one block of a data codeword (not the first) delivered with an invalid sync header
  lf     slots in a local-fault window: the PCS sends Local Fault ordered sets instead
  ins    rate matching: 1-4 Idle blocks inserted after a data codeword
  dele   rate matching: 1-4 Idle blocks deleted from an Idle or AM Flit (not its markers, not its last block)
  off    the PMD at either end is in low power (Link Folding): nothing crosses; the receive PCS has no lock
         and sends Local Fault ordered sets, also for `relock` words after the power comes back
The receive side gets up to 8 blocks per word (fewer after a deletion).
"""
from __future__ import annotations

from collections import deque

from .rs import AM_BLK, FLIT_BLOCKS, IDLE_BLK, SEQ_LF, SH_CTRL, SH_DATA, os_blk


class PcsLink:
    def __init__(self, rng, n_am=16, latency=2, p_fec=0.0, p_bad=0.0, p_hdr=0.0, p_ins=0.0, p_del=0.0, lf=(),
                 relock=40, late_max=None):
        self.rng, self.n_am, self.latency = rng, n_am, latency
        self.on, self.relock, self.dead = True, relock, 0
        # rate matching bound: None -> at most 3 codewords queued; else at most late_max Idle blocks
        # inserted and not yet deleted again (the extra delay: lanes of one link drift little apart)
        self.late_max, self.extra = late_max, 0
        self.p_fec, self.p_bad, self.p_hdr, self.p_ins, self.p_del = p_fec, p_bad, p_hdr, p_ins, p_del
        self.lf = list(lf)                    # [(start word, words)]
        self.cur = None
        self.q = deque()                      # (ready word, block)
        self.t = 0
        self.stats = dict(cw=0, data=0, ctrl=0, fec=0, bad=0, hdr=0, ins=0, dele=0, lf=0, off=0)
        self.fate = []                        # per data codeword: ok | fec | bad | lf

    def in_lf(self, t):
        return any(t0 <= t < t0 + n for t0, n in self.lf)

    def power(self, on):
        """PMD power of the link (both ends' state combined by the caller)."""
        if on != self.on:
            self.on = on
            self.q.clear()
            if on:
                self.dead = self.relock
            else:
                self.stats["off"] += 1

    def tx_word(self, blks, flit_start, am):
        """One transmit word (call once per word time of this port, also with blks=None when idle)."""
        t = self.t
        self.t += 1
        if blks is None:
            return
        if flit_start:
            assert self.cur is None or not self.cur[0], "flit start inside a codeword"
            self.cur = ([], am)
        assert self.cur is not None, "word outside a codeword"
        self.cur[0].extend(blks)
        if len(self.cur[0]) == FLIT_BLOCKS:
            cw, am = self.cur
            self.cur = None
            self.codeword(cw, am, t)

    def codeword(self, cw, am, t):
        rng, s = self.rng, self.stats
        s["cw"] += 1
        data = all(sh == SH_DATA for sh, _ in cw)
        s["data" if data else "ctrl"] += 1
        if am:
            cw = [AM_BLK] * self.n_am + cw[self.n_am:]
        fate = "ok"
        if self.in_lf(t):
            s["lf"] += 1
            fate = "lf"
            cw = [os_blk(SEQ_LF)] * FLIT_BLOCKS
        else:
            r = rng.random()
            if r < self.p_fec:
                s["fec"] += 1
                fate = "fec"
                cw = [(0b00, p) for _, p in cw]
            elif r < self.p_fec + self.p_bad and data:
                s["bad"] += 1
                fate = "bad"
                i = rng.randrange(FLIT_BLOCKS)
                cw = list(cw)
                cw[i] = (SH_DATA, cw[i][1] ^ (1 << rng.randrange(64)))
            elif r < self.p_fec + self.p_bad + self.p_hdr and data:
                s["hdr"] += 1
                fate = "hdr"
                i = rng.randrange(1, FLIT_BLOCKS)
                cw = list(cw)
                cw[i] = (0b11, cw[i][1])
            elif not data and rng.random() < self.p_del:
                idle = [i for i in range((self.n_am if am else 0), FLIT_BLOCKS - 1) if cw[i] == IDLE_BLK]
                k = min(rng.randint(1, 4), len(idle))
                if k:
                    s["dele"] += k
                    self.extra = max(0, self.extra - k)
                    drop = set(idle[-k:])
                    cw = [b for i, b in enumerate(cw) if i not in drop]
        if not self.on or self.dead:
            return                                # lost: the PMD is off or the receiver not yet locked
        if data:
            self.fate.append(fate)
        ready = t + self.latency
        for b in cw:
            self.q.append((ready, b))
        if self.late_max is None:
            room = 4 if len(self.q) < 3 * FLIT_BLOCKS else 0
        else:
            room = self.late_max - self.extra
        if data and rng.random() < self.p_ins and room > 0:
            k = min(rng.randint(1, 4), room)
            s["ins"] += k
            self.extra += k
            for _ in range(k):
                self.q.append((ready, IDLE_BLK))

    def rx_word(self):
        """Up to 8 blocks for the receive RS (call once per word time, after tx_word)."""
        if not self.on or self.dead:
            self.dead = max(0, self.dead - 1) if self.on else 0
            return [os_blk(SEQ_LF)] * 8
        out = []
        while self.q and len(out) < 8 and self.q[0][0] < self.t:
            out.append(self.q.popleft()[1])
        return out
