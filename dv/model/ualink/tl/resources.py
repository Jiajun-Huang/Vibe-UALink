"""Shared TL bookkeeping: source rate limits (5.7), address caches (5.5/5.6), flow-control fields (5.8)."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .._gen import FcCmd, FcData, TlFcNop
from .halfflit import ProtocolError

# ----------------------------------------------------------------------------- 5.7 rate limits
REQ_LIMIT = 4
RSP_LIMIT = 8


class RateLimiter:
    """Outstanding-item window: the receiver retires one item per TL flit.

    allow(flit) must be called with non-decreasing flit indices. Reproduces the
    "Req Cnt" column of Tables 5-24 / 5-25.
    """

    def __init__(self, limit: int):
        self.limit = limit
        self.outstanding = 0
        self.flit = -1

    def allow(self, flit: int) -> int:
        if flit < self.flit:
            raise ValueError("flit index went backwards")
        self.outstanding = max(0, self.outstanding - (flit - self.flit))
        self.flit = flit
        return self.limit - self.outstanding

    def issue(self, flit: int, n: int) -> None:
        if n > self.allow(flit):
            raise ProtocolError(f"flit {flit}: {n} items exceed source rate limit (5.7)")
        self.outstanding += n


# ----------------------------------------------------------------------------- 5.5/5.6 address cache
class AddrCache:
    """Set-associative cache of ReqAddr[56:20]; one row per accelerator ID (up to 1024 rows, 4 ways).

    The Tx and Rx copies are kept in lockstep by CLOAD/CWAY on uncompressed requests.
    Methods take the accelerator ID that indexes the cache; a cache with fewer than
    1024 rows uses ID mod rows (both ends of a link must agree on the row count).
    """

    def __init__(self, rows: int = 1024, ways: int = 4):
        self.rows, self.ways = rows, ways
        self.tag: list[list[int | None]] = [[None] * ways for _ in range(rows)]
        self._next = [0] * rows

    def lookup(self, row: int, hi: int) -> int | None:
        row %= self.rows
        for w, t in enumerate(self.tag[row]):
            if t == hi:
                return w
        return None

    def victim(self, row: int) -> int:
        """Round-robin replacement (the Tx side chooses; the Rx side just follows CWAY)."""
        row %= self.rows
        w = self._next[row]
        self._next[row] = (w + 1) % self.ways
        return w

    def load(self, row: int, way: int, hi: int) -> None:
        self.tag[row % self.rows][way] = hi

    def get(self, row: int, way: int) -> int:
        row %= self.rows
        t = self.tag[row][way]
        if t is None:
            raise ProtocolError(f"compressed request hit an empty Rx address-cache entry (row {row}, way {way})")
        return t

    def clear(self) -> None:
        for row in self.tag:
            row[:] = [None] * self.ways


# ----------------------------------------------------------------------------- 5.8 flow control
CREDIT_CLASSES = ("req_cmd", "rsp_cmd", "req_data", "rsp_data")
_MAX = {"req_cmd": 7, "rsp_cmd": 7, "req_data": 31, "rsp_data": 31}
POOL = None  # credit key for pool credits; otherwise the VC number 0..3
CREDIT_KEYS = (POOL, 0, 1, 2, 3)


@dataclass(frozen=True)
class CreditReturn:
    cls: str
    vc: int | None      # None = pool credit
    count: int


class CreditReturnQueue:
    """Tx side: accumulates credits to return and turns them into FC fields.

    Rule (5.7/5.8): across all FC fields of one control HF, a given (class, pool/VC)
    may be non-zero in at most one field, so the receiver can OR them together.
    """

    def __init__(self):
        self.pending: dict[tuple[str, int | None], int] = defaultdict(int)

    def add(self, cls: str, vc: int | None, n: int) -> None:
        if cls not in CREDIT_CLASSES or vc not in CREDIT_KEYS:
            raise ValueError((cls, vc))
        self.pending[(cls, vc)] += n

    def __bool__(self) -> bool:
        return any(self.pending.values())

    def fields(self) -> int:
        """FC fields needed to return every waiting key once."""
        return max(sum(1 for vc in CREDIT_KEYS if self.pending.get((cls, vc))) for cls in CREDIT_CLASSES)

    def take_fields(self, max_fields: int) -> list[TlFcNop]:
        per_cls: dict[str, list[tuple[int | None, int]]] = {c: [] for c in CREDIT_CLASSES}
        for cls in CREDIT_CLASSES:                       # fixed key order: pool, then VC 0..3
            for vc in CREDIT_KEYS:
                n = self.pending.get((cls, vc), 0)
                if n:
                    per_cls[cls].append((vc, n))
        nfields = min(max_fields, max((len(v) for v in per_cls.values()), default=0))
        fields = []
        for i in range(nfields):
            kw = {}
            for cls, entries in per_cls.items():
                if i < len(entries):
                    vc, n = entries[i]
                    take = min(n, _MAX[cls])
                    self.pending[(cls, vc)] -= take
                    fmt = FcCmd if cls.endswith("cmd") else FcData
                    kw[cls] = fmt(t=0 if vc is POOL else 1, vc=0 if vc is POOL else vc, count=take).pack()
            fields.append(TlFcNop(**kw))
        return fields


def decode_fc_fields(fields: list[TlFcNop]) -> list[CreditReturn]:
    """Rx side: returns the credits carried by the FC fields of one control HF and checks 5.8's OR rule."""
    seen, out = set(), []
    for f in fields:
        for cls in CREDIT_CLASSES:
            raw = getattr(f, cls)
            fmt = FcCmd if cls.endswith("cmd") else FcData
            c = fmt.unpack(raw)
            if c.count == 0:
                continue
            key = (cls, None if c.t == 0 else c.vc)
            if key in seen:
                raise ProtocolError(f"credit class {key} non-zero in more than one FC field of a control HF")
            seen.add(key)
            out.append(CreditReturn(cls, key[1], c.count))
    return out


class TxCredits:
    """Credits the peer TL has granted to this Tx (5.8): per class, pool or per VC.

    An item uses one CMD credit plus one data credit per 64-byte beat, all of the same
    kind (data credits inherit Pool/VC from their request or response). A VC credit is
    preferred when the item's VC has enough; otherwise pool credits are used.
    """

    def __init__(self):
        self.cnt: dict[tuple[str, int | None], int] = defaultdict(int)

    def grant(self, cls: str, vc: int | None, n: int) -> None:
        if cls not in CREDIT_CLASSES or vc not in CREDIT_KEYS:
            raise ValueError((cls, vc))
        self.cnt[(cls, vc)] += n

    def grant_all(self, returns: list[CreditReturn]) -> None:
        for c in returns:
            self.grant(c.cls, c.vc, c.count)

    def choose(self, cmd_cls: str, data_cls: str, vc: int, beats: int) -> int | None:
        """TL POOL bit to use (0 = VC credit, 1 = pool credit), or None when blocked."""
        for key, pool in ((vc, 0), (POOL, 1)):
            if self.cnt[(cmd_cls, key)] >= 1 and self.cnt[(data_cls, key)] >= beats:
                return pool
        return None

    def take(self, cmd_cls: str, data_cls: str, vc: int, beats: int, pool: int) -> None:
        key = POOL if pool else vc
        self.cnt[(cmd_cls, key)] -= 1
        self.cnt[(data_cls, key)] -= beats
        if self.cnt[(cmd_cls, key)] < 0 or self.cnt[(data_cls, key)] < 0:
            raise ProtocolError("credit underflow")
