"""TL half-flit building blocks (spec 5.1).

Bit conventions (see docs/spec_notes/tl_notes.md #4):
  * A 64-byte TL flit is a 512-bit int; lower half-flit = bits [255:0], upper = [511:256].
  * Sector s of a half-flit = bits [32*s+31 : 32*s].
  * An n-sector field starting at sector k occupies half-flit bits [32*(k+n)-1 : 32*k];
    its FTYPE is therefore in the top nibble of its highest sector.
  * Each half-flit carries a separate message-indicator bit (M0 lower, M1 upper).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .._gen import LEGAL_START_SECTORS, TL_FIELD_BY_FTYPE, Ftype, TlMsg
from ..bits import BitStruct

SECTOR_BITS = 32
HF_SECTORS = 8
HF_BITS = SECTOR_BITS * HF_SECTORS
HF_MASK = (1 << HF_BITS) - 1
SECTOR_MASK = (1 << SECTOR_BITS) - 1


class ProtocolError(Exception):
    """A TL flit stream violates a spec rule."""


# ----------------------------------------------------------------------------- data / message HFs
@dataclass
class DataHF:
    """One 32-byte data half-flit: write/read data, byte enables, or atomic operands."""
    kind: str                 # "D0".."D7", "OP0", "OP1", "BE"
    value: int = 0            # 256-bit payload (undefined when poisoned)
    poisoned: bool = False    # replaced on the wire by a Data-Poisoned message HF (5.3)


@dataclass(frozen=True)
class TlMessage:
    """TL Message half-flit (Table 5-4): low byte = type, upper 31 bytes = payload."""
    mtype: int
    payload: int = 0          # 248 bits

    def pack(self) -> int:
        return (self.payload << 8) | self.mtype

    @classmethod
    def unpack(cls, raw: int) -> TlMessage:
        return cls(raw & 0xFF, raw >> 8)


POISON_MSG = TlMessage(TlMsg.DATA_POISONED)


def pack_auth_tags(tags: list[int]) -> int:
    """AuthTags half-flit: up to four 8-byte tags, tag 0 in the lowest bytes; unused tags are 0."""
    if len(tags) > 4:
        raise ProtocolError("an AuthTags half-flit holds at most 4 tags")
    raw = 0
    for i, t in enumerate(tags):
        raw |= (t & ((1 << 64) - 1)) << (64 * i)
    return raw


def unpack_auth_tags(raw: int, n: int) -> list[int]:
    tags = [(raw >> (64 * i)) & ((1 << 64) - 1) for i in range(4)]
    if any(tags[n:]):
        raise ProtocolError("unused AuthTags must be zero")
    return tags[:n]


# ----------------------------------------------------------------------------- control HF
@dataclass
class Slot:
    """One field placed in a control half-flit, plus the data half-flits it implies."""
    sector: int                       # lowest sector the field occupies
    field: BitStruct                  # one of the generated Tl* field classes
    data: list[DataHF] = field(default_factory=list)
    auth_tag: int = 0
    label: str = ""                   # test/debug name, e.g. "Req0"
    item: Any = None                  # the TlReq / TlRsp this slot came from (Tx side)

    @property
    def sectors(self) -> int:
        return self.field.SECTORS

    @property
    def is_item(self) -> bool:
        """Request or response (as opposed to a flow-control field)."""
        return self.field.FTYPE != Ftype.FC_NOP


@dataclass
class ControlHF:
    slots: list[Slot] = field(default_factory=list)

    def validate(self) -> None:
        used = [False] * HF_SECTORS
        for s in self.slots:
            n = s.sectors
            if s.sector not in LEGAL_START_SECTORS[n]:
                raise ProtocolError(f"{n}-sector field may not start at sector {s.sector} (Table 5-2)")
            for i in range(s.sector, s.sector + n):
                if used[i]:
                    raise ProtocolError(f"sector {i} used twice")
                used[i] = True

    def ordered(self) -> list[Slot]:
        return sorted(self.slots, key=lambda s: s.sector)

    def items(self) -> list[Slot]:
        """Requests and responses, low sector first (this is also the AuthTag order)."""
        return [s for s in self.ordered() if s.is_item]

    def data_hfs(self) -> list[tuple[Slot, DataHF]]:
        """Data half-flits in wire order: owning fields in ascending sector order (5.1.1)."""
        return [(s, d) for s in self.ordered() for d in s.data]

    def is_nop(self) -> bool:
        return self.pack() == 0

    def pack(self) -> int:
        self.validate()
        raw = 0
        for s in self.slots:
            raw |= s.field.pack() << (SECTOR_BITS * s.sector)
        return raw

    @classmethod
    def unpack(cls, raw: int) -> ControlHF:
        """Parse from sector 7 downwards; the FTYPE nibble gives each field's size."""
        slots, s = [], HF_SECTORS - 1
        while s >= 0:
            ft = ((raw >> (SECTOR_BITS * s)) & SECTOR_MASK) >> 28
            fcls = TL_FIELD_BY_FTYPE.get(ft)
            if fcls is None:
                raise ProtocolError(f"illegal FTYPE {ft:#x} in sector {s}")
            n = fcls.SECTORS
            start = s - n + 1
            if start not in LEGAL_START_SECTORS[n]:
                raise ProtocolError(f"FTYPE {ft:#x} ({n} sectors) ending at sector {s} is misaligned")
            val = (raw >> (SECTOR_BITS * start)) & ((1 << (SECTOR_BITS * n)) - 1)
            if val:  # an all-zero sector is a NOP
                slots.append(Slot(start, fcls.unpack(val)))
            s = start - 1
        return cls(slots)


# ----------------------------------------------------------------------------- flit
@dataclass
class Flit:
    raw: int = 0                    # 512 bits
    m0: bool = False                # lower half-flit is a TL message
    m1: bool = False                # upper half-flit is a TL message
    labels: tuple[str, str] = field(default=("", ""), compare=False)  # debug only

    @property
    def lower(self) -> int:
        return self.raw & HF_MASK

    @property
    def upper(self) -> int:
        return self.raw >> HF_BITS

    @classmethod
    def of(cls, lower: int, upper: int, m0=False, m1=False, labels=("", "")) -> Flit:
        return cls(lower | (upper << HF_BITS), m0, m1, labels)
