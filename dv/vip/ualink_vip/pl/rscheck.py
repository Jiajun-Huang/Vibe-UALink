"""Reconciliation Sublayer (RS) 64B/66B transmit protocol checker (DL/PL 3.2, 3.3.7).

Checks every 8-block word transmitted at the RS -> PCS interface (10 words = 80 blocks = one Flit Code
Sequence), or an already-reassembled 80-block Flit Code Sequence recovered by PcsTxChecker:
  RS-TX-1   every 64B/66B block has a legal sync header (01 data or 10 control)
  RS-TX-2   every control block uses a defined UALink block type (IDLE / START / OS(LF|RF) / PWRDN)
  RS-TX-3   every 80-block Flit Code Sequence aligns on 10-word boundaries and never mixes data and control
  RS-TX-4   pcs_tx_am matches Start Flit header blocks (0..7) and never asserts on a data flit
"""
from __future__ import annotations

from ualink.pl.rs import (
    BT_START,
    FLIT_BLOCKS,
    SH_CTRL,
    SH_DATA,
    blocks_flit,
    byte7,
    classify,
)

from .coverage import RsCoverage

VALID_CTRL = {"idle", "lf", "rf", "pwrdn", "am", "start"}


class RsTxChecker:
    """name: prefix for error messages; chk: ualink_vip Checker."""

    def __init__(self, name, chk, dl_chk=None):
        self.name, self.chk, self.dl_chk = name, chk, dl_chk
        self.cov = RsCoverage(name)
        self.buf = []
        self.flit_am = False
        self.started = False
        self.flits = 0
        self.data_flits = 0
        self.ctrl_flits = 0
        self.am_flits = 0

    def word(self, blks, flit_start: bool, am: bool):
        """Check one 8-block word from pcs_tx_blk with pcs_tx_flit_start and pcs_tx_am."""
        if len(blks) != 8:
            self.chk.fail("RS-TX-3", f"{self.name}: expected 8 blocks per word, got {len(blks)}")
            return
        if flit_start:
            if self.started and self.buf:
                self.chk.fail("RS-TX-3", f"{self.name}: pcs_tx_flit_start after {len(self.buf)} blocks (expected 80)")
                self.buf = []
            self.started = True
            self.flit_am = bool(am)
        elif not self.started:
            self.chk.fail("RS-TX-3", f"{self.name}: word transmitted before first pcs_tx_flit_start")
            return
        elif am != self.flit_am:
            # pcs_tx_am may only be sampled on word 0, or held across the flit; flag if it rises mid-flit
            if am and not self.flit_am:
                self.chk.fail("RS-TX-4", f"{self.name}: pcs_tx_am asserted mid-flit at block {len(self.buf)}")
        self.buf.extend(blks)
        if len(self.buf) == FLIT_BLOCKS:
            flit, self.buf = self.buf, []
            self.check_flit(flit, self.flit_am)
        elif len(self.buf) > FLIT_BLOCKS:
            self.chk.fail("RS-TX-3", f"{self.name}: Flit Code Sequence exceeded 80 blocks without pcs_tx_flit_start")
            self.buf = []

    def check_flit(self, blks, am: bool, am_overwritten: bool = False):
        """Validate one complete 80-block Flit Code Sequence.

        am_overwritten: True when recovered from PCS/PMA where blocks 0..19 of an AM codeword were
        replaced by AM_BLK (so blocks 0..19 are skipped for Start-header byte check).
        """
        if len(blks) != FLIT_BLOCKS:
            self.chk.fail("RS-TX-3", f"{self.name}: flit has {len(blks)} blocks, expected {FLIT_BLOCKS}")
            return
        self.flits += 1
        n_data = n_ctrl = 0
        for i, (sh, p) in enumerate(blks):
            if sh not in (SH_DATA, SH_CTRL):
                self.chk.fail("RS-TX-1", f"{self.name}: flit {self.flits} block {i} invalid sync header {sh:#04b}")
                return
            if sh == SH_DATA:
                n_data += 1
            else:
                n_ctrl += 1
                kind = classify(sh, p)
                if kind not in VALID_CTRL:
                    self.chk.fail("RS-TX-2", f"{self.name}: flit {self.flits} block {i} illegal control block "
                                  f"type {p & 0xFF:#04x} payload {p:#018x}")
                    return

        if n_data and n_ctrl:
            self.chk.fail("RS-TX-3", f"{self.name}: flit {self.flits} mixes {n_data} data and {n_ctrl} control blocks")
            return

        if n_data == FLIT_BLOCKS:
            self.data_flits += 1
            self.cov.sample_data()
            if am:
                self.chk.fail("RS-TX-4", f"{self.name}: flit {self.flits} asserts am on a data flit")
            elif self.dl_chk is not None:
                self.dl_chk.flit(bytearray(blocks_flit(blks)))
            return

        # Control flit (80 control blocks)
        self.ctrl_flits += 1
        marker = None
        if am:
            self.am_flits += 1
            if not am_overwritten:
                self._check_start_header(blks)
                marker = (blks[0][1] >> 8) & 0xFF
            body_start = 20 if am_overwritten else 8
        else:
            if blks[0][1] & 0xFF == BT_START:
                self.chk.fail("RS-TX-4", f"{self.name}: flit {self.flits} starts with BT_START without am flag")
            body_start = 0

        # Body blocks (optional PL-ID Start block allowed at block 79 when am=True)
        body_end = FLIT_BLOCKS - 1 if (am and (blks[FLIT_BLOCKS - 1][1] & 0xFF) == BT_START) else FLIT_BLOCKS
        if body_end < FLIT_BLOCKS:
            p79 = blks[FLIT_BLOCKS - 1][1]
            if (p79 >> 8) & ((1 << 48) - 1) != 0:
                self.chk.fail("RS-TX-2", f"{self.name}: flit {self.flits} block 79 PL-ID block has non-zero D1..D6 "
                              f"{p79:#018x}")
        kinds = {classify(sh, p) for sh, p in blks[body_start:body_end]}
        if len(kinds) != 1 or not kinds.issubset({"idle", "lf", "rf", "pwrdn"}):
            self.chk.fail("RS-TX-2", f"{self.name}: flit {self.flits} invalid control body block kinds {sorted(kinds)}")
        else:
            self.cov.sample_ctrl(next(iter(kinds)), am=am, has_plid=(body_end < FLIT_BLOCKS), marker=marker)

    def _check_start_header(self, blks):
        for i in range(8):
            if (blks[i][1] & 0xFF) != BT_START:
                self.chk.fail("RS-TX-4", f"{self.name}: AM flit {self.flits} block {i} is not BT_START "
                              f"({blks[i][1] & 0xFF:#04x})")
                return
        mark = (blks[0][1] >> 8) & 0xFF
        if (blks[0][1] >> 8) != byte7(mark):
            self.chk.fail("RS-TX-4", f"{self.name}: AM flit {self.flits} block 0 marker bytes inconsistent "
                          f"{blks[0][1]:#018x}")
        for i in range(1, 8):
            if (blks[i][1] >> 8) != 0:
                self.chk.fail("RS-TX-4", f"{self.name}: AM flit {self.flits} block {i} Start payload non-zero "
                              f"{blks[i][1]:#018x}")
                return
