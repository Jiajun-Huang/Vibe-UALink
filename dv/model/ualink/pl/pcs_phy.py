"""PCS below the RS, one PL (DL/PL 3.3, 3.4; docs/spec_notes/pcs_notes.md P1-P10): the reference model of
rtl/pl/pcs_tx_lane.sv and pcs_rx_lane.sv.

Transmit, per Flit Code Sequence (80 64B/66B blocks = one RS(544, 514) codeword):
  scramble   the 64-bit payloads with 1 + x^39 + x^58 (self-synchronizing, 802.3 82.2.5); the first 20
             blocks of a Start Flit Code Sequence bypass it without advancing it (3.4.2.1)
  transcode  4 blocks -> one 257-bit block (802.3 91.5.2.5, P2)
  AM         on a Start Flit Code Sequence the first five 257-bit blocks are overwritten by the alignment
             markers, the marker byte of the Start Flit (am_next_count) XOR'd into lane 0 (3.3.7, P4)
  FEC        RS(544, 514) encode (fec.py); 5440 bits, bit 0 first on the wire
Receive, per codeword: FEC decode; if uncorrectable every block gets sync header 00 (R11); else an AM
codeword (marker found after the FEC) gives AM_BLK in the 20 overwritten blocks and the descrambler skips
them; the other blocks are de-transcoded and descrambled. The first two blocks descrambled after an
uncorrectable codeword also get sync header 00: the first one's keystream comes from uncorrected bits, and
a control block's restored type nibble then feeds the second one's keystream (P8).
"""
from __future__ import annotations

from . import fec
from .rs import AM_BLK, FLIT_BLOCKS, SH_CTRL, SH_DATA

CW_BITS = fec.N * 10                    # 5440
MSG_BITS = fec.K * 10                   # 5140 = 20 x 257
XB = 257
AM_XBLKS = 5                            # 257-bit blocks overwritten by the markers (100G, 3.4.2.3)
AM_BLKS = 4 * AM_XBLKS                  # 64B/66B blocks (20)
WORD_BITS = CW_BITS // 10               # 544 bits per PMA word (10 words per codeword)

# 802.3 Table 82-3 lane markers M0, M1, M2 (M4..M6 are their complements), as transcribed (P4)
AM_M = [(0xC1, 0x68, 0x21), (0x9D, 0x71, 0x8E), (0x59, 0x4B, 0xE8), (0x4D, 0x95, 0x7B), (0xF5, 0x07, 0x09),
        (0xDD, 0x14, 0xC2), (0x9A, 0x4A, 0x26), (0x7B, 0x45, 0x66), (0xA0, 0x24, 0x76), (0x68, 0xC9, 0xFB),
        (0xFD, 0x6C, 0x99), (0xB9, 0x91, 0x55), (0x5C, 0xB9, 0xB2), (0x1A, 0xF8, 0xBD), (0x83, 0xC7, 0xCA),
        (0x35, 0x36, 0xCD), (0xC4, 0x31, 0x4C), (0xAD, 0xD6, 0xB7), (0x5F, 0x66, 0x2A), (0xC0, 0xF0, 0xE5)]

# low nibble of a valid 802.3 control block type -> its high nibble (the transcoder drops the high nibble)
_TYPES = (0x1E, 0x2D, 0x33, 0x4B, 0x55, 0x66, 0x78, 0x87, 0x99, 0xAA, 0xB4, 0xCC, 0xD2, 0xE1, 0xFF)
HI_NIB = {t & 0xF: t >> 4 for t in _TYPES}
M64 = (1 << 64) - 1
M58 = (1 << 58) - 1


def am_bits(marker: int) -> int:
    """The 1285 alignment-marker bits (P4): lane l at [64l +: 64] = M0 M1 M2 B3 M4 M5 M6 B7 (byte k at
    [8k +: 8]), B3 = marker for lane 0 else 0, B7 = ~B3; bits [1284:1280] = 0."""
    v = 0
    for l, (m0, m1, m2) in enumerate(AM_M):
        b3 = marker if l == 0 else 0
        by = [m0, m1, m2, b3, m0 ^ 0xFF, m1 ^ 0xFF, m2 ^ 0xFF, b3 ^ 0xFF]
        v |= int.from_bytes(bytes(by), "little") << (64 * l)
    return v


# compare mask for marker detection: the M bytes of lanes 0 and 1 (not B3 / B7), within the first 128 bits
SEARCH_BITS = 128
SEARCH_MASK = 0
for _l in range(2):
    for _k in (0, 1, 2, 4, 5, 6):
        SEARCH_MASK |= 0xFF << (64 * _l + 8 * _k)
SEARCH_PAT = am_bits(0) & SEARCH_MASK
# after the FEC: the M bytes of all 20 lanes
POST_MASK = 0
for _l in range(20):
    for _k in (0, 1, 2, 4, 5, 6):
        POST_MASK |= 0xFF << (64 * _l + 8 * _k)
POST_PAT = am_bits(0) & POST_MASK


def scramble(state: int, payload: int):
    """-> (scrambled payload, new state). state bit k = the scrambled bit sent 58 - k bits ago... i.e.
    h[0] oldest .. h[57] newest; out_i = p_i ^ h[19 + i] ^ h[i] over h = {out, state}."""
    h = state
    for i in range(64):
        o = ((payload >> i) ^ (h >> (19 + i)) ^ (h >> i)) & 1
        h |= o << (58 + i)
    return h >> 58, h >> 64 & M58


def descramble(state: int, s: int):
    h = state | (s << 58)
    d = (s ^ (h >> 19) ^ h) & M64
    return d, h >> 64 & M58


def transcode(blks) -> int:
    """4 (sh, payload) blocks -> 257 bits (P2)."""
    data = [sh == SH_DATA for sh, _ in blks]
    if all(data):
        v = 1
        for j, (_, p) in enumerate(blks):
            v |= p << (1 + 64 * j)
        return v
    v = sum(1 << (1 + j) for j in range(4) if data[j])
    fc = data.index(False)
    pos = 5
    for j, (_, p) in enumerate(blks):
        if j == fc:
            v |= (p & 0xF) << pos
            v |= (p >> 8) << (pos + 4)
            pos += 60
        else:
            v |= p << pos
            pos += 64
    assert pos == XB
    return v


def keystream8(state: int) -> int:
    """The scrambler's next 8 keystream bits (they depend on earlier scrambled bits only)."""
    return sum((((state >> (19 + i)) ^ (state >> i)) & 1) << i for i in range(8))


def detranscode(v: int, state: int = None):
    """257 bits -> (4 blocks, descrambler state) (P2). With state (the descrambler state before these
    blocks) the payloads are scrambled ones and are returned descrambled; the high nibble of the first
    control block's type is restored from its descrambled low nibble and re-scrambled with the keystream
    (bits 4-7 depend on earlier bits only). state None: unscrambled payloads. Invalid encodings give sync
    header 00."""
    scr = state is not None
    st = state if scr else 0
    out = []
    if v & 1:
        raw = [(SH_DATA, v >> (1 + 64 * j) & M64, False) for j in range(4)]
    else:
        hdr = v >> 1 & 0xF
        bad = hdr == 0xF
        fc = None if bad else next(j for j in range(4) if not hdr >> j & 1)
        raw, pos = [], 5
        for j in range(4):
            if j == fc:
                raw.append((SH_CTRL, (v >> pos & 0xF) | (v >> (pos + 4) & ((1 << 56) - 1)) << 8, True))
                pos += 60
            else:
                sh = 0 if bad else (SH_DATA if hdr >> j & 1 else SH_CTRL)
                raw.append((sh, v >> pos & M64, False))
                pos += 64
    for sh, p, fc in raw:
        if fc:
            ks = keystream8(st) if scr else 0
            lo = (p ^ ks) & 0xF
            if lo in HI_NIB:
                p |= ((HI_NIB[lo] << 4) ^ (ks & 0xF0))
            else:
                sh = 0
        if scr:
            p, st = descramble(st, p)
        out.append((sh, p))
    return out, st


class PcsTx:
    def __init__(self, state=M58):
        self.st = state

    def codeword(self, blks, am: bool) -> int:
        """80 blocks (am: a Start Flit Code Sequence) -> 5440 codeword bits."""
        assert len(blks) == FLIT_BLOCKS
        sb = []
        for i, (sh, p) in enumerate(blks):
            if am and i < AM_BLKS:
                sb.append((sh, p))
            else:
                s, self.st = scramble(self.st, p)
                sb.append((sh, s))
        msg = 0
        for t in range(20):
            msg |= transcode(sb[4 * t:4 * t + 4]) << (XB * t)
        if am:
            marker = blks[0][1] >> 8 & 0xFF            # the Start Flit's marker byte (R4)
            mask = (1 << (XB * AM_XBLKS)) - 1
            msg = (msg & ~mask) | am_bits(marker)
        cw = fec.encode(fec.bits_to_syms(msg, fec.K))
        return fec.syms_to_bits(cw)


def is_marker(msg: int) -> bool:
    return msg & POST_MASK == POST_PAT


class PcsRx:
    def __init__(self, state=0):
        self.st = state
        self.taint = 0
        self.stats = dict(cw=0, corrected=0, sym=0, uncorr=0, am=0)

    def codeword(self, cw: int):
        """5440 received bits -> (80 blocks, info)."""
        self.stats["cw"] += 1
        syms, n = fec.decode(fec.bits_to_syms(cw, fec.N))
        info = dict(n_err=n, am=False, marker=None)
        if n is None:
            self.stats["uncorr"] += 1
            raw = cw
        else:
            if n:
                self.stats["corrected"] += 1
                self.stats["sym"] += n
            raw = fec.syms_to_bits(syms)
        msg = raw & ((1 << MSG_BITS) - 1)
        am = n is not None and is_marker(msg)
        res = []
        for t in range(20):
            if am and t < AM_XBLKS:
                res.extend([AM_BLK] * 4)               # bypass: the descrambler does not advance
                continue
            b, self.st = detranscode(msg >> (XB * t) & ((1 << XB) - 1), self.st)
            if n is None:
                b = [(0, p) for _, p in b]
            for i in range(min(self.taint, 4)):
                b[i] = (0, b[i][1])
            self.taint = max(0, self.taint - 4)
            res.extend(b)
        if n is None:
            self.taint = 2
        if am:
            self.stats["am"] += 1
            info.update(am=True, marker=msg >> 24 & 0xFF)
        return res, info


def cw_words(cw: int):
    return [cw >> (WORD_BITS * w) & ((1 << WORD_BITS) - 1) for w in range(10)]
