"""PCS & RS(544,514) FEC transmit protocol checker at the 544-bit PMA interface (DL/PL 3.3, 3.4).

Checks every 544-bit PMA word transmitted by ualink_pcs (10 words = 5440 bits = one RS(544,514) codeword):
  PCS-TX-1  every transmitted 5440-bit codeword has zero RS(544,514) parity residual
  PCS-TX-2  every AM/RAM codeword matches all 20 lane marker patterns, B7 == ~B3, B3 == 0 (lanes 1..19), pad 0
  PCS-TX-3  every non-AM 257-bit block de-transcodes and descrambles into 4 valid 64B/66B blocks (fed to RsTxChecker)
  PCS-TX-4  pma_tx_port_id is in 0..npl-1 and advances in strict TDM round-robin order
"""
from __future__ import annotations

from ualink.pl import fec
from ualink.pl.pcs_phy import (
    AM_XBLKS,
    M58,
    MSG_BITS,
    WORD_BITS,
    XB,
    am_bits,
    detranscode,
    is_marker,
)
from ualink.pl.rs import AM_BLK, SH_CTRL, SH_DATA

from .coverage import PcsCoverage
from .rscheck import RsTxChecker

# Precomputed GF(2^10) generator multiples: _GEN_MUL[fb] = [mul(fb, GEN[1..30])] for fast codeword check
_GEN_MUL = [tuple(fec.mul(fb, fec.GEN[i + 1]) for i in range(fec.NPAR)) for fb in range(fec.Q)]
_MSG_MASK = (1 << MSG_BITS) - 1
_XB_MASK = (1 << XB) - 1
_AM_BITS_MASK = (1 << (XB * AM_XBLKS)) - 1


def rs544_valid(syms: list[int]) -> bool:
    """True iff the 544 10-bit symbols form a valid systematic RS(544,514) codeword."""
    rem = [0] * fec.NPAR
    for s in syms[:fec.K]:
        fb = s ^ rem[0]
        if fb:
            gm = _GEN_MUL[fb]
            rem = [rem[i + 1] ^ gm[i] for i in range(fec.NPAR - 1)] + [gm[fec.NPAR - 1]]
        else:
            rem = rem[1:] + [0]
    return rem == syms[fec.K:]


class PcsTxChecker:
    """Checks all NPL lanes of one ualink_pcs instance at the PMA TX interface."""

    def __init__(self, name, npl: int, chk, init_state: int = M58, dl_chk=None):
        self.name, self.npl, self.chk = name, npl, chk
        self.cov = PcsCoverage(name, npl=npl)
        self.words = {q: [] for q in range(npl)}
        self.st = {q: init_state for q in range(npl)}
        self.rs = {q: RsTxChecker(f"{name}_pl{q}", chk, dl_chk=dl_chk if q == 0 else None) for q in range(npl)}
        self.tdm_phase = None
        self._step = 0
        self.cws = {q: 0 for q in range(npl)}
        self.ams = {q: 0 for q in range(npl)}

    def word(self, port_id: int, word544: int, cycle: int | None = None):
        if cycle is None:
            cycle = self._step
            self._step += 1
        if port_id < 0 or port_id >= self.npl:
            self.chk.fail("PCS-TX-4", f"{self.name}: pma_tx_port_id {port_id} out of range 0..{self.npl - 1}", cycle)
            return
        phase = (cycle - port_id) % self.npl
        if self.tdm_phase is None:
            self.tdm_phase = phase
        elif phase != self.tdm_phase:
            want = (cycle - self.tdm_phase) % self.npl
            self.chk.fail("PCS-TX-4", f"{self.name}: pma_tx_port_id {port_id}, expected TDM slot {want}", cycle)

        buf = self.words[port_id]
        buf.append(word544)
        if len(buf) == 10:
            cw = 0
            for i, w in enumerate(buf):
                cw |= w << (WORD_BITS * i)
            buf.clear()
            self.check_codeword(port_id, cw)

    def check_codeword(self, q: int, cw: int):
        self.cws[q] += 1
        syms = fec.bits_to_syms(cw, fec.N)
        if not rs544_valid(syms):
            self.chk.fail("PCS-TX-1", f"{self.name} PL{q} cw {self.cws[q]}: invalid RS(544,514) FEC codeword")
            return

        msg = cw & _MSG_MASK
        am = is_marker(msg)
        self.cov.sample_cw(q, am)
        if am:
            self.ams[q] += 1
            marker = (msg >> 24) & 0xFF
            got_am = msg & _AM_BITS_MASK
            want_am = am_bits(marker)
            if got_am != want_am:
                self.chk.fail("PCS-TX-2", f"{self.name} PL{q} cw {self.cws[q]}: AM/RAM bits mismatch for marker "
                              f"{marker:#04x} (diff {(got_am ^ want_am):#x})")
            else:
                self.rs[q].cov.hit("rs", "am_marker", "AM" if marker == 0 else "RAM")

        blks = []
        st = self.st[q]
        for t in range(20):
            if am and t < AM_XBLKS:
                blks.extend([AM_BLK] * 4)
                continue
            xb = (msg >> (XB * t)) & _XB_MASK
            four, st = detranscode(xb, st)
            for j, (sh, _) in enumerate(four):
                if sh not in (SH_DATA, SH_CTRL):
                    self.chk.fail("PCS-TX-3", f"{self.name} PL{q} cw {self.cws[q]} xblk {t} blk {j}: "
                                  f"invalid 256b/257b transcode or control type (xb={xb:#x})")
                    self.st[q] = st
                    return
            blks.extend(four)
        self.st[q] = st
        self.rs[q].check_flit(blks, am=am, am_overwritten=am)
