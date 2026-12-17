"""640-byte DL flit codec (DL spec 2.3), flit headers (2.6.2), CRC (2.3.7, App. A), message DWords (2.4).

Byte order and the Figure 2-4 byte map come from spec/yaml/dl_flit.yaml through _gen.py.
"""
from __future__ import annotations

import zlib
from dataclasses import dataclass, field

from .._gen import (DL_CRC_POS, DL_FH_COMMAND, DL_FH_EXPLICIT, DL_FH_POS, DL_FLIT_BYTES, DL_MSG_FIELDS,
                    DL_MSG_TYPES, DL_SB_POS, DL_SECTORS, DL_SEGMENTS, DL_SH_FIELDS, DL_SH_POS, DlOp)

BEAT_BYTES = 64
BEATS = DL_FLIT_BYTES // BEAT_BYTES


class DlRuleError(Exception):
    """A DL flit breaks a DL spec rule."""


def get(v: int, bits: tuple[int, int]) -> int:
    hi, lo = bits
    return (v >> lo) & ((1 << (hi - lo + 1)) - 1)


def put(v: int, bits: tuple[int, int], x: int) -> int:
    hi, lo = bits
    m = (1 << (hi - lo + 1)) - 1
    if x & ~m:
        raise ValueError(f"value {x:#x} does not fit bits [{hi}:{lo}]")
    return (v & ~(m << lo)) | (x << lo)


def pack_fields(table: dict, **kv) -> int:
    v = 0
    for k, x in kv.items():
        v = put(v, table[k], x)
    return v


# ------------------------------------------------------------------ segment header (Table 2-2)
@dataclass(frozen=True)
class SegHdr:
    alt: bool = False
    flit0: bool = False
    msg0: int = 0       # bit 0 = M0 of TL Flit[0], bit 1 = M1 (dl_notes D5)
    flit1: bool = False
    msg1: int = 0

    def pack(self) -> int:
        return pack_fields(DL_SH_FIELDS, alt_sector=int(self.alt), flit0=int(self.flit0), msg0=self.msg0,
                           flit1=int(self.flit1), msg1=self.msg1)

    @staticmethod
    def unpack(v: int) -> SegHdr:
        if get(v, DL_SH_FIELDS["rsvd"]):
            raise DlRuleError(f"segment header {v:#04x}: reserved bit 1 set")
        f0, f1 = get(v, DL_SH_FIELDS["flit0"]), get(v, DL_SH_FIELDS["flit1"])
        m0, m1 = get(v, DL_SH_FIELDS["msg0"]), get(v, DL_SH_FIELDS["msg1"])
        if (not f0 and m0) or (not f1 and m1):
            raise DlRuleError(f"segment header {v:#04x}: message bits set without the TL flit")
        return SegHdr(bool(get(v, DL_SH_FIELDS["alt_sector"])), bool(f0), m0, bool(f1), m1)


# ------------------------------------------------------------------ flit header (Tables 2-16, 2-17)
@dataclass(frozen=True)
class FlitHdr:
    op: int
    payload: bool
    seq: int = 0          # explicit: flitSeqNo; command: flitSeqLo (3 bits)
    ack_req_seq: int = 0  # command only

    @property
    def explicit(self) -> bool:
        return self.op in (DlOp.ORG, DlOp.RPY)

    def pack(self) -> int:
        if self.explicit:
            return pack_fields(DL_FH_EXPLICIT, op=self.op, payload=int(self.payload), flit_seq=self.seq)
        return pack_fields(DL_FH_COMMAND, op=self.op, payload=int(self.payload),
                           ack_req_seq=self.ack_req_seq, flit_seq_lo=self.seq & 7)

    @staticmethod
    def unpack(v: int) -> FlitHdr:
        op, pl = get(v, DL_FH_EXPLICIT["op"]), bool(get(v, DL_FH_EXPLICIT["payload"]))
        if op in (DlOp.ORG, DlOp.RPY):
            return FlitHdr(op, pl, get(v, DL_FH_EXPLICIT["flit_seq"]))
        return FlitHdr(op, pl, get(v, DL_FH_COMMAND["flit_seq_lo"]), get(v, DL_FH_COMMAND["ack_req_seq"]))

    def reserved_op(self) -> bool:
        """2.6.2: op > 3 is reserved; a NOP flit may only use op 0 among the explicit codes."""
        return self.op > DlOp.REQ or (not self.payload and self.op == DlOp.RPY)


# ------------------------------------------------------------------ CRC (2.3.7, App. A, dl_notes D1)
def crc(b: bytes | bytearray) -> int:
    """CRC over a 640-byte flit whose CRC bytes are zero: the IEEE 802.3 FCS value (zlib CRC-32)."""
    return zlib.crc32(bytes(b)) & 0xFFFFFFFF


# ------------------------------------------------------------------ flit
@dataclass
class DlFlit:
    hdr: FlitHdr
    sh: list[int] = field(default_factory=lambda: [0] * len(DL_SEGMENTS))
    sectors: list[int] = field(default_factory=lambda: [0] * DL_SECTORS)   # 32-bit payload sectors

    def to_bytes(self, bad_crc: bool = False) -> bytearray:
        b = bytearray(DL_FLIT_BYTES)
        for s, v in enumerate(self.sectors):
            for y in range(4):
                b[DL_SB_POS[4 * s + y]] = (v >> (8 * y)) & 0xFF
        for i, v in enumerate(self.sh):
            b[DL_SH_POS[i]] = v
        h = self.hdr.pack()
        for i in range(3):
            b[DL_FH_POS[i]] = (h >> (8 * i)) & 0xFF
        c = crc(b) ^ (0xFFFFFFFF if bad_crc else 0)
        for i in range(4):
            b[DL_CRC_POS[i]] = (c >> (8 * i)) & 0xFF
        return b

    @staticmethod
    def from_bytes(b: bytes | bytearray) -> tuple[DlFlit, bool]:
        """Returns the decoded flit and whether its CRC is good."""
        b = bytearray(b)
        got = sum(b[DL_CRC_POS[i]] << (8 * i) for i in range(4))
        for p in DL_CRC_POS:
            b[p] = 0
        ok = crc(b) == got
        sectors = [sum(b[DL_SB_POS[4 * s + y]] << (8 * y) for y in range(4)) for s in range(DL_SECTORS)]
        h = sum(b[DL_FH_POS[i]] << (8 * i) for i in range(3))
        return DlFlit(FlitHdr.unpack(h), [b[p] for p in DL_SH_POS], sectors), ok


def beats(b: bytes | bytearray) -> list[int]:
    """Split a flit into ten 512-bit DL-PL beats; the first wire byte is data[511:504] (App. B)."""
    return [int.from_bytes(b[64 * k:64 * k + 64], "big") for k in range(BEATS)]


def from_beats(bs: list[int]) -> bytearray:
    return bytearray(b"".join(x.to_bytes(64, "big") for x in bs))


# ------------------------------------------------------------------ TL flit <-> sectors (2.3.5, dl_notes D4)
def tl_to_sectors(v: int) -> list[int]:
    return [(v >> (32 * k)) & 0xFFFFFFFF for k in range(16)]


def sectors_to_tl(s: list[int]) -> int:
    return sum(x << (32 * k) for k, x in enumerate(s))


# ------------------------------------------------------------------ DL message DWords (2.4)
def msg(name: str, **kv) -> int:
    mclass, mtype = DL_MSG_TYPES[name]
    return pack_fields(DL_MSG_FIELDS, mclass=mclass, mtype=mtype, **kv)


def msg_type(dw: int) -> str | None:
    key = (get(dw, DL_MSG_FIELDS["mclass"]), get(dw, DL_MSG_FIELDS["mtype"]))
    for n, (c, t) in DL_MSG_TYPES.items():
        if (c, t) == key:
            return n
    return None


def msg_field(dw: int, name: str) -> int:
    return get(dw, DL_MSG_FIELDS[name])
