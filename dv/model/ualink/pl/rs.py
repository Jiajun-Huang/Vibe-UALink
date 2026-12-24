"""Reconciliation Sublayer (DL/PL spec 3.2, 3.3.5, 3.3.7, 3.8, App. B; docs/spec_notes/rs_notes.md R1-R14).

A 64B/66B block is (sh, payload): sh = SH_DATA (0b01) or SH_CTRL (0b10) as drawn in Figure 3-2, any other
value marks a block the PCS could not deliver (R11); payload byte k (D_k, or the block type for k = 0 of a
control block) is payload bits [8k+7:8k], first to the wire.

RsTx  per-codeword decisions of the transmit RS: DL flit or which control flit, AM / RAM markers, rate
      matching, fault reaction, power down / RAM power up, group starts.
RsRx  the receive RS: data flit framing, control flit classification into App. B link events, link fault
      state machine (802.3 81.3.4 as modified by 3.2.6).
"""
from __future__ import annotations

SH_DATA, SH_CTRL = 0b01, 0b10
BT_IDLE, BT_START, BT_OS, BT_PWRDN = 0x1E, 0x78, 0x4B, 0xFF
SEQ_LF, SEQ_RF = 0x01, 0x02
FLIT_BLOCKS = 80
OK, LF, RF = 0, 1, 2                                  # link_fault
K_DATA, K_IDLE, K_FAULT, K_PWRDN = 0, 1, 2, 3         # transmitted Flit Code Sequence kinds
EV_NOP, EV_IDLE, EV_RF, EV_PWRDN, EV_AM0, EV_AM1, EV_AM, EV_BAD, EV_LF = 0, 1, 2, 3, 4, 5, 6, 0xE, 0xF
MIN_CTRL = 40                                         # shorter control runs are rate-matching idles (R9)
COL_MAX = 127


def byte7(b):
    return int.from_bytes(bytes([b]) * 7, "little")


IDLE_BLK = (SH_CTRL, BT_IDLE)                         # C0..C7 = /I/ (0x00)
PWRDN_BLK = (SH_CTRL, BT_PWRDN)


def os_blk(seq):
    """Sequence ordered set (R3): type 0x4B, D1 = D2 = 0, D3 = seq, O0 = 0."""
    return SH_CTRL, BT_OS | (seq << 24)


def start_blk(data56):
    return SH_CTRL, BT_START | (data56 << 8)


AM_BLK = start_blk(byte7(0xFF))                       # what the Rx PCS puts in the first n blocks (3.2.4.6)


def plid_blk(pl_id):
    return start_blk(pl_id << 48)                     # D7 = PL ID, D1..D6 = 0


def ctrl_flit(kind, start=False, mark=0, plid=None, seq=SEQ_RF):
    """80 control blocks (3.2.4, R4). kind: K_IDLE / K_FAULT (seq) / K_PWRDN."""
    base = {K_IDLE: IDLE_BLK, K_FAULT: os_blk(seq), K_PWRDN: PWRDN_BLK}[kind]
    b = [base] * FLIT_BLOCKS
    if start:
        b[0] = start_blk(byte7(mark))
        for i in range(1, 8):
            b[i] = start_blk(0)
        if plid is not None:
            b[FLIT_BLOCKS - 1] = plid_blk(plid)
    return b


def flit_blocks(flit: bytes):
    """DL flit -> 80 data blocks in sector order (2.3.6, R2)."""
    assert len(flit) == 640
    return [(SH_DATA, int.from_bytes(flit[8 * i:8 * i + 8], "little")) for i in range(FLIT_BLOCKS)]


def blocks_flit(blks) -> bytes:
    return b"".join(p.to_bytes(8, "little") for _, p in blks)


def beat_blocks(beat: int):
    """App. B beat ([511:504] first byte) -> 8 data blocks."""
    b = beat.to_bytes(64, "big")
    return [(SH_DATA, int.from_bytes(b[8 * m:8 * m + 8], "little")) for m in range(8)]


def blocks_beat(blks) -> int:
    return int.from_bytes(b"".join(p.to_bytes(8, "little") for _, p in blks), "big")


# ---------------------------------------------------------------------------------------------- transmit
class RsTx:
    """Transmit RS of one port, one decide() per codeword (Flit Code Sequence) boundary (R5-R8).

    am_period / ram_period / rm_period in codewords (3.2.7, 3.3.7 Table 3-5, 3.3.5); group = FEC codeword
    interleave. Inputs of decide(): DL active (tx_dp_active), PwrDn command, uerr, the port's link_fault
    (RsRx), whether an Idle Flit was received since the last decision, link resiliency, PL ID."""

    def __init__(self, am_period=4096, ram_period=32, rm_period=1024, group=4, ram_en=True):
        assert am_period % ram_period == 0 and am_period % rm_period == 0
        self.am, self.ram, self.rm, self.group, self.ram_en = am_period, ram_period, rm_period, group, ram_en
        self.cw = 0
        self.mode = "am"                  # am | ram_wait | ram_count | ram_gap
        self.pwr = False
        self.idle_seen = False
        self.cnt = 0
        self.grp_data = False             # the current codeword group already has a DL flit

    def decide(self, active, pwrdn=False, uerr=False, link_fault=OK, idle_rx=False, resil=False, pl_id=0):
        cw, am, ram = self.cw, self.am, self.ram
        if pwrdn:
            self.pwr, self.mode = True, "am"
        elif self.pwr:
            self.pwr = False
            if self.ram_en:
                self.mode, self.idle_seen = "ram_wait", False
        elif idle_rx:
            self.idle_seen = True
        mark = None
        if self.mode == "am":
            if cw % am == 0:
                mark = 0x00
        elif self.mode == "ram_wait":
            if cw % ram == 0:
                r = (am - cw % am) // ram                       # RAM periods to the next AM slot, 1..am/ram
                if self.idle_seen and r % 8 == 6:
                    self.cnt = r if r > 7 else r + am // ram
                    self.mode = "ram_count"
                    mark = self.cnt
                else:
                    mark = 0xFF
        elif self.mode == "ram_count":
            if cw % ram == 0:
                self.cnt -= 1
                mark = self.cnt
                if self.cnt % 8 == 0:
                    self.mode = "ram_gap"
        elif cw % am == 0:                                      # ram_gap: AMs from the next AM slot
            self.mode, mark = "am", 0x00
        start = mark is not None
        if self.pwr:
            kind = K_PWRDN
        elif uerr or link_fault == RF:
            kind = K_IDLE
        elif link_fault == LF:
            kind = K_FAULT
        elif start or cw % self.rm == 0:
            kind = K_IDLE
        elif active and self.mode in ("am", "ram_gap"):
            kind = K_DATA
        else:
            kind = K_IDLE
        plid = pl_id if start and (resil or kind == K_PWRDN) else None
        if cw % self.group == 0:
            self.grp_data = False
        grp_start = kind == K_DATA and not self.grp_data
        self.grp_data |= kind == K_DATA
        self.cw = (cw + 1) % am
        return dict(kind=kind, start=start, mark=mark or 0, plid=plid, grp_start=grp_start, cw=cw)


def tx_flit(d, flit=None):
    """The 80 blocks of one decision (flit: the DL flit for K_DATA)."""
    if d["kind"] == K_DATA:
        return flit_blocks(flit)
    return ctrl_flit(d["kind"], d["start"], d["mark"], d["plid"])


# ---------------------------------------------------------------------------------------------- receive
def classify(sh, p):
    """-> idle | lf | rf | pwrdn | am | start | other"""
    if sh != SH_CTRL:
        return "other"
    if p == BT_IDLE:
        return "idle"
    if p == os_blk(SEQ_LF)[1]:
        return "lf"
    if p == os_blk(SEQ_RF)[1]:
        return "rf"
    if p == BT_PWRDN:
        return "pwrdn"
    if p == AM_BLK[1]:
        return "am"
    if p & 0xFF == BT_START:
        return "start"
    return "other"


class RsRx:
    """Receive RS of one port, block by block (R9-R12). Outputs, in order: out = [("flit", bytes, err) |
    ("ev", code)]; link_fault after every block; idle_pulses counts Idle Flit events (for RsTx)."""

    def __init__(self, resil=False):
        self.resil = resil
        self.mode = "none"                # none | data | ctrl
        self.blks = []
        self.err = False
        self.ch = None
        self.out = []
        # link fault state machine
        self.fs, self.link_fault, self.last_seq, self.seq_cnt, self.col_cnt = "init", OK, None, 0, 0
        self.plid_seen = False

    def close_chunk(self):
        c, self.ch = self.ch, None
        base = c["base"]
        if c["am"]:
            if base == "other":
                ev = EV_BAD
            elif self.resil and c["plid"] in (0, 1):
                ev = EV_AM0 + c["plid"]
                if self.link_fault == LF:
                    self.plid_seen = True
            else:
                ev = EV_AM
        elif base == "other":
            ev = EV_BAD
        elif c["len"] < MIN_CTRL or base in (None, "lf"):
            ev = None
        else:
            ev = {"idle": EV_IDLE, "rf": EV_RF, "pwrdn": EV_PWRDN}[base]
        if ev is not None:
            self.out.append(("ev", ev))

    def fault_sm(self, k, in_am):
        seq = {"lf": LF, "rf": RF}.get(k)
        if seq is not None:
            if self.fs != "init" and seq == self.last_seq:
                self.col_cnt = 0                                # every sequence restarts the column count
                if self.fs == "count":
                    self.seq_cnt += 1
                    if self.seq_cnt >= 3:
                        self.fs, self.link_fault, self.plid_seen = "fault", seq, False
            else:                                               # NEW_TYPE
                self.fs, self.last_seq, self.seq_cnt, self.col_cnt = "count", seq, 0, 0
        elif not in_am:
            if self.col_cnt <= COL_MAX:
                self.col_cnt += 1
            if self.col_cnt > COL_MAX and self.fs != "init":
                if self.link_fault == LF and self.resil and not self.plid_seen:
                    self.fs, self.last_seq, self.seq_cnt = "fault", LF, 0
                else:
                    self.fs, self.link_fault, self.last_seq, self.seq_cnt, self.col_cnt = "init", OK, None, 0, 0

    def block(self, sh, p):
        k = classify(sh, p)
        if self.mode == "data":
            self.blks.append((sh, p if sh == SH_DATA else 0))
            self.err |= sh != SH_DATA
            self.fault_sm(k if sh != SH_DATA else "data", False)
            if len(self.blks) == FLIT_BLOCKS:
                self.out.append(("flit", blocks_flit(self.blks), self.err))
                self.mode = "none"
            return
        if sh == SH_DATA:
            if self.mode == "ctrl":
                self.close_chunk()
            self.mode, self.blks, self.err = "data", [(sh, p)], False
            self.fault_sm("data", False)
            return
        if self.mode == "ctrl":
            # a chunk is one kind of control block, with Start / AM markers (R9): another kind ends it
            c = self.ch
            if k == "am" and c["last"] != "am" or k not in ("am", "start") and c["base"] not in (None, k):
                self.close_chunk()
                self.mode = "none"
        if self.mode != "ctrl":
            self.mode = "ctrl"
            self.ch = dict(len=0, base=None, am=k == "am", plid=None, last=None)
        c = self.ch
        c["len"] += 1
        if k not in ("am", "start") and c["base"] is None:
            c["base"] = k
        c["last"] = k
        c["plid"] = (p >> 56) if k == "start" and (p >> 8) & ((1 << 48) - 1) == 0 else None
        self.fault_sm(k, c["am"])
        if c["len"] == FLIT_BLOCKS:
            self.close_chunk()
            self.mode = "none"

    def blocks(self, blks):
        for sh, p in blks:
            self.block(sh, p)
