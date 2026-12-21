"""ualink_pcs (RTL) looped back through the PMA / channel model (pma_ch.PmaLink), NPL PLs on the TDM
interfaces.

Python plays the RS: per PL a stream of Flit Code Sequences (random DL flits; Idle, PwrDn and Remote
Fault control flits; Start Flits every 16 codewords with AM / RAM markers and PL IDs). Checked:
  transmit  every codeword on the PMA side is bit-exact with the model (pcs_phy.PcsTx: scrambler with the
            Start Flit bypass, 256B/257B transcoder, AM overwrite with the marker, RS(544, 514) parity)
  receive   after alignment lock (any bit offset), every word to the RS equals what was sent: AM Flits for
            Start Flits, corrected codewords for up to 15 symbol errors, sync headers 00 for
            uncorrectable ones (and for the first block descrambled after one); Local Fault ordered sets
            only before lock and after loss of signal, then relock at a new offset
  status    lock, and the corrected / uncorrectable / symbol counters against the errors injected
"""
import os
import random
import zlib

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink_vip.pl.pma_channel import PmaLink
from ualink_vip.pl.words import pack_word, unpack_word
from ualink.pl.pcs_phy import AM_BLKS, PcsTx, cw_words
from ualink.pl.rs import AM_BLK, FLIT_BLOCKS, K_FAULT, K_IDLE, K_PWRDN, SEQ_LF, ctrl_flit, flit_blocks, os_blk

SEED = int(os.environ.get("SEED", "1"))
NPL = int(os.environ.get("NPL", "1"))
LF_BLK = os_blk(SEQ_LF)
START_EVERY = 16


def field(v, i, w):
    return (int(v) >> (i * w)) & ((1 << w) - 1)


class Lane:
    def __init__(self, q, rng, err):
        self.q = q
        self.rng = random.Random(rng.random())
        self.link = PmaLink(random.Random(rng.random()), latency=self.rng.randrange(4), err=err)
        self.tx = PcsTx()
        self.sent = []                   # (blocks, am) per codeword
        self.wi = 0
        self.cur = None
        self.cap = []                    # PMA words of the codeword being captured
        self.ncap = 0                    # codewords captured (compared)
        self.exp_cw = []                 # model codewords, by index
        self.sd = False
        self.pos = None                  # (codeword, word) expected next from the RX, None: not locked
        self.kmin = 0
        self.allow_lf = True
        self.segments = 0
        self.checked = []                # codewords fully checked

    def next_codeword(self):
        k = len(self.sent)
        r = self.rng
        if k % START_EVERY == 0:
            mark = 0 if k % (4 * START_EVERY) == 0 else r.choice([0xFF, 0x86, 0x0B])
            b, am = ctrl_flit(K_IDLE, start=True, mark=mark, plid=r.choice([None, 0, 1])), True
        else:
            kind = r.choice(["data"] * 6 + ["idle", "pwrdn", "fault"])
            if kind == "data":
                b = flit_blocks(bytes(r.getrandbits(8) for _ in range(640)))
            else:
                b = ctrl_flit({"idle": K_IDLE, "pwrdn": K_PWRDN, "fault": K_FAULT}[kind])
            am = False
        self.sent.append((b, am))
        self.exp_cw.append(self.tx.codeword(b, am))
        return b, am

    def expected(self, k):
        """The 80 blocks the RX should give for codeword k; None entries: only sync header 00 checked."""
        b, am = self.sent[k]
        n = self.link.injected[k]
        if n > 15:
            return [None] * FLIT_BLOCKS
        e = [AM_BLK] * AM_BLKS + b[AM_BLKS:] if am else list(b)
        if k and self.link.injected.get(k - 1, 0) > 15:
            f = AM_BLKS if am else 0             # first two blocks descrambled after an uncorrectable codeword
            e[f] = e[f + 1] = None
        return e

    def match(self, k, w, blks):
        if k not in self.link.injected:
            return False
        e = self.expected(k)[8 * w:8 * w + 8]
        return all((x[0] == 0) if y is None else x == y for x, y in zip(blks, e))

    def rx(self, dut, c, blks):
        lf = all(b == LF_BLK for b in blks)
        if self.pos is None:
            if lf:
                return
            target = self.link.k - 4
            cand = [k for k in range(self.kmin, self.link.k) if self.match(k, 0, blks)]
            assert cand, f"c{c} PL{self.q}: RX output after lock matches no codeword word 0 ({blks[:2]})"
            k = min(cand, key=lambda x: abs(x - target))
            self.pos, self.kmin, self.allow_lf = (k, 1), k + 1, False
            self.segments += 1
            dut._log.info(f"c{c} PL{self.q}: RX in step from codeword {k} (offset {self.link.off})")
            return
        if lf:
            assert self.allow_lf, f"c{c} PL{self.q}: Local Fault from the RX while locked (pos {self.pos})"
            self.pos = None
            return
        k, w = self.pos
        if not self.match(k, w, blks):
            e = self.expected(k)[8 * w:8 * w + 8]
            raise AssertionError(f"c{c} PL{self.q}: codeword {k} word {w} (injected {self.link.injected[k]}) "
                                 f"differs: got {[(s, hex(p)) for s, p in blks]} expected "
                                 f"{[None if x is None else (x[0], hex(x[1])) for x in e]}")
        if w == 9:
            self.checked.append(k)
            self.pos, self.kmin = (k + 1, 0), k + 1
        else:
            self.pos = (k, w + 1)


async def run(dut, name, n_cw, err=None, power=None):
    """err(q, k) -> symbols hit in codeword k of PL q; power(q, k_rx) -> PMD on for PL q at the RX's k-th
    codeword time (None: always on)."""
    rng = random.Random(SEED * 7919 + zlib.crc32(name.encode()) + NPL)
    lanes = [Lane(q, rng, (lambda k, q=q: err(q, k)) if err else None) for q in range(NPL)]
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for n in ("pcs_tx_valid", "pcs_tx_port_id", "pcs_tx_blk", "pcs_tx_flit_start", "pcs_tx_am", "pma_rx_valid",
              "pma_rx_port_id", "pma_rx_data", "pma_rx_sd", "fec_cnt_clr"):
        getattr(dut, n).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 5)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    lock_at = {}
    for c in range(n_cw * 10 * NPL):
        await FallingEdge(dut.clk)
        # ---------------- outputs: answers to the previous cycle's inputs
        if int(dut.pma_tx_valid.value):
            L = lanes[int(dut.pma_tx_port_id.value)]
            w = int(dut.pma_tx_data.value)
            L.cap.append(w)
            if len(L.cap) == 10:
                exp = cw_words(L.exp_cw[L.ncap])
                assert L.cap == exp, f"c{c} PL{L.q}: transmitted codeword {L.ncap} differs from the model in " \
                    f"word {next(i for i in range(10) if L.cap[i] != exp[i])}"
                L.ncap += 1
                L.cap = []
            L.link.tx_word(w)
        if int(dut.pcs_rx_valid.value):
            L = lanes[int(dut.pcs_rx_port_id.value)]
            assert int(dut.pcs_rx_n.value) == 8
            L.rx(dut, c, unpack_word(int(dut.pcs_rx_blk.value)))
        lk = int(dut.pcs_lock.value)
        for L in lanes:
            if lk >> L.q & 1 and L.q not in lock_at:
                lock_at[L.q] = c
        # ---------------- inputs for this cycle: PL q's slot
        q = c % NPL
        L = lanes[q]
        if L.wi == 0:
            L.cur = L.next_codeword()
        b, am = L.cur
        dut.pcs_tx_valid.value = 1
        dut.pcs_tx_port_id.value = q
        dut.pcs_tx_blk.value = pack_word(b[8 * L.wi:8 * L.wi + 8])
        dut.pcs_tx_flit_start.value = int(L.wi == 0)
        dut.pcs_tx_am.value = int(L.wi == 0 and am)
        L.wi = (L.wi + 1) % 10
        if power:
            on = power(q, c // (10 * NPL))
            if not on and L.link.on:
                L.allow_lf = True
                dut._log.info(f"c{c} PL{q}: PMD off")
            L.link.power(on)
        w, sd = L.link.rx_word()
        L.sd = sd
        dut.pma_rx_valid.value = 1
        dut.pma_rx_port_id.value = q
        dut.pma_rx_data.value = w
        dut.pma_rx_sd.value = sum(int(x.sd) << x.q for x in lanes)
    # ---------------- end checks
    for L in lanes:
        assert L.ncap >= n_cw - 3, f"PL{L.q}: only {L.ncap} codewords transmitted"
        assert len(L.checked) >= n_cw // 2, f"PL{L.q}: only {len(L.checked)} codewords received and checked"
        inj = [L.link.injected[k] for k in L.checked]
        corr = sum(1 for n in inj if 0 < n <= 15)
        unc = sum(1 for n in inj if n > 15)
        sym = sum(n for n in inj if n <= 15)
        got = [field(getattr(dut, s).value, L.q, 32) for s in ("fec_corr_cw", "fec_uncorr_cw", "fec_corr_sym")]
        # codewords decoded but not sent on: the one in step and the confirmation window of every lock
        sl = 6 + 20 * (L.segments - 1)
        assert corr <= got[0] <= corr + sl and unc <= got[1] <= unc + sl and sym <= got[2] <= sym + 15 * sl, \
            f"PL{L.q}: counters corrected / uncorrectable / symbols {got}, checked codewords had {corr} / {unc} / {sym}"
        dut._log.info(f"{name} PL{L.q}: locked at c{lock_at.get(L.q)}, {L.ncap} codewords sent, "
                      f"{len(L.checked)} received and checked in {L.segments} lock segment(s); counters {got}; "
                      f"channel {L.link.stats}")
    return lanes


async def clean(dut):
    """Error-free channel at a random bit offset per PL: bit-exact transmit, lock, every block back."""
    lanes = await run(dut, "clean", 200)
    for L in lanes:
        assert L.segments == 1


def fec_errors(seed):
    """Mostly clean codewords, some with 1-15 symbol errors, a few uncorrectable (never two in a row)."""
    rng = random.Random(seed)
    last = {}

    def err(q, k):
        if k < 2:
            return 0
        r = rng.random()
        n = 0
        if r < 0.25:
            n = rng.randint(1, 15)
        elif r < 0.30 and last.get(q, 0) <= 15:
            n = rng.randint(16, 40)
        last[q] = n
        return n
    return err


async def fec(dut):
    """Symbol errors: up to 15 per codeword corrected (also in AM codewords), more flagged with sync
    headers 00; counters match the errors injected into the checked codewords."""
    lanes = await run(dut, "fec", 300, err=fec_errors(SEED))
    for L in lanes:
        assert L.segments == 1
        assert sum(1 for k in L.checked if L.link.injected[k] > 15) > 0


async def power(dut):
    """Loss of signal (PMD low power) on every PL twice, back at a new bit offset each time: Local Fault
    while down, relock, and in step again."""
    def pw(q, k):
        return not (60 + 7 * q <= k < 90 + 7 * q or 170 + 5 * q <= k < 185 + 5 * q)
    lanes = await run(dut, "power", 320, err=fec_errors(SEED + 1), power=pw)
    for L in lanes:
        assert L.segments == 3, f"PL{L.q}: {L.segments} lock segments"


# ---------------------------------------------------------------------- pyuvm tests
from ualink_vip.block import BlockTest  # noqa: E402


@pyuvm.test()
class CleanTest(BlockTest):
    BODY = staticmethod(clean)


@pyuvm.test()
class FecTest(BlockTest):
    BODY = staticmethod(fec)


@pyuvm.test()
class PowerTest(BlockTest):
    BODY = staticmethod(power)
