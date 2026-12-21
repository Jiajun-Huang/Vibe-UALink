"""PMA / SerDes / channel model for one PL in one direction, at the 544-bit PMA word interface of
ualink_pcs (10 words per RS(544, 514) codeword, bit 0 first on the wire). Call tx_word and rx_word once
per word time of the PL.

  offset   the receiver's word boundary is `off` bits late (random 0..543, new after every power up, as a
           deserializer comes out of CDR lock at any bit)
  errors   err(k) -> number of symbols hit in transmitted codeword k (distinct symbols, random nonzero
           error values); injected[k] records it
  power    off (either end's PMD in low power, or a broken link): the receiver gets zeros and no signal
           detect; after power on, `relock` more words without signal detect
  latency  words, on top of the codeword the model collects before it injects errors
The transmitter's first valid word is word 0 of a codeword (pcs_tx_lane), so codewords count from it.
"""
from __future__ import annotations

from collections import deque

from ualink.pl.pcs_phy import WORD_BITS

MW = (1 << WORD_BITS) - 1


class PmaLink:
    def __init__(self, rng, latency=2, err=None, relock=8):
        self.rng, self.latency, self.err, self.relock = rng, latency, err, relock
        self.on, self.dead = True, 0
        self.off = rng.randrange(WORD_BITS)
        self.out = deque()               # words on the wire
        self.started = False
        self.cw = []                     # words of the codeword being collected
        self.k = 0                       # transmitted codeword index
        self.injected = {}               # codeword index -> symbols hit
        self.prev = 0
        self.stats = dict(cw=0, err_cw=0, err_sym=0, off=0)

    def power(self, on):
        if on != self.on:
            self.on = on
            if on:
                self.dead = self.relock
                self.off = self.rng.randrange(WORD_BITS)
            else:
                self.stats["off"] += 1

    def tx_word(self, w):
        """One transmitted word time (w None: the PCS sent nothing)."""
        if w is None:
            return
        self.cw.append(w)
        if len(self.cw) < 10:
            return
        n = self.err(self.k) if self.err else 0
        v = 0
        for i, x in enumerate(self.cw):
            v |= x << (WORD_BITS * i)
        if n:
            for s in self.rng.sample(range(WORD_BITS), n):
                v ^= self.rng.randrange(1, 1024) << (10 * s)
            self.stats["err_cw"] += 1
            self.stats["err_sym"] += n
        self.injected[self.k] = n
        self.stats["cw"] += 1
        self.k += 1
        self.cw = []
        self.out.extend(v >> (WORD_BITS * i) & MW for i in range(10))

    def rx_word(self):
        """-> (word, signal detect) for the receiver this word time."""
        if not self.started and len(self.out) > self.latency:
            self.started = True
        cur = self.out.popleft() if self.started and self.out else 0
        if not self.on or self.dead:
            if self.on:
                self.dead -= 1
            self.prev = cur
            return 0, False
        w = ((self.prev >> (WORD_BITS - self.off)) | (cur << self.off)) & MW if self.off else cur
        self.prev = cur
        return w, True
