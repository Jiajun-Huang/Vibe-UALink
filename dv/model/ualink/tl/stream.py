"""TL flit sequencing (spec 5.1.1, 5.1.2, 5.3): Tx sequencer and Rx decoder.

Both sides run the same role state machine, one 64-byte flit at a time:

  lower HF is a CONTROL slot when 0 or 1 data HFs are pending, otherwise DATA.
    * 1 pending -> "swap": the final data HF goes to the upper HF and the lower HF
      is the next control HF (so a non-NOP control HF is always in the lower HF).
  upper HF after a control HF is:
    * the swapped final data HF, else
    * the AuthTags HF when authentication is on and the control HF has requests/responses, else
    * the first data HF the control HF implies, else
    * a MANDATORY NOP (or a TL message).

TL messages (M0/M1 = 1) other than Data-Poisoned are inserted and delay the
sequence; a Data-Poisoned message replaces the data HF it stands for. Messages may
not take the place of a swapped final data HF or of an AuthTags HF.
"""
from __future__ import annotations

from collections import deque
from typing import Protocol

from .._gen import TlCmpReq, TlFcNop, TlMsg, TlUncReq
from .halfflit import (
    HF_BITS,
    POISON_MSG,
    ControlHF,
    DataHF,
    Flit,
    ProtocolError,
    Slot,
    TlMessage,
    pack_auth_tags,
    unpack_auth_tags,
)
from .items import ADDR_HI_SHIFT, TlReq, TlRsp
from .resources import REQ_LIMIT, RSP_LIMIT, AddrCache, CreditReturn, RateLimiter, decode_fc_fields

AUTH_MAX_ITEMS = 4


class ControlSource(Protocol):
    def next_control(self, flit: int, swap: bool) -> ControlHF | None: ...
    def idle(self) -> bool: ...


class ListSource:
    """Feeds a fixed list of control HFs (None = all-NOP control HF). Used to replay spec tables."""

    def __init__(self, ctrls: list[ControlHF | None]):
        self._q = deque(ctrls)

    def next_control(self, flit: int, swap: bool) -> ControlHF | None:
        return self._q.popleft() if self._q else None

    def idle(self) -> bool:
        return not self._q


def _check_auth(ctrl: ControlHF, swap: bool) -> None:
    n = len(ctrl.items())
    if n > AUTH_MAX_ITEMS:
        raise ProtocolError(f"auth mode: {n} requests/responses in one control HF (max 4)")
    if swap and n:
        raise ProtocolError("auth mode: a control HF sharing its flit with a swapped data HF "
                            "may only carry flow-control/NOP fields")


# ============================================================================= Tx
class TxSequencer:
    def __init__(self, source: ControlSource, auth: bool = False,
                 messages: dict[int, TlMessage] | None = None):
        """messages: non-poison TL messages to insert, keyed by half-flit index (2*flit + upper)."""
        self.src = source
        self.auth = auth
        self.msgs = dict(messages or {})
        for m in self.msgs.values():
            if m.mtype == TlMsg.DATA_POISONED:
                raise ValueError("poisoning is requested per data beat, not as an inserted message")
        self.pending: deque[tuple[Slot, DataHF]] = deque()
        self.flit = 0

    def busy(self) -> bool:
        return bool(self.pending) or not self.src.idle() or any(i >= 2 * self.flit for i in self.msgs)

    def run(self, max_flits: int = 100_000) -> list[Flit]:
        out = []
        while self.busy():
            if len(out) >= max_flits:
                raise RuntimeError("sequencer did not drain")
            out.append(self.step())
        return out

    def _defer(self, idx: int) -> None:
        """A message may not sit where a swapped final data HF or an AuthTags HF goes: hold it one HF."""
        if idx in self.msgs:
            m = self.msgs.pop(idx)
            nxt = idx + 1
            while nxt in self.msgs:
                nxt += 1
            self.msgs[nxt] = m

    def _data(self, idx: int) -> tuple[int, bool, str]:
        """Next data HF for half-flit index idx: (payload, is_message, label)."""
        if idx in self.msgs:
            m = self.msgs.pop(idx)
            return m.pack(), True, f"MSG{m.mtype:#04x}"
        slot, d = self.pending.popleft()
        label = f"{slot.label}.{d.kind}" if slot.label else d.kind
        if d.poisoned:
            return POISON_MSG.pack(), True, f"POISON({label})"
        return d.value, False, label

    def step(self) -> Flit:
        lo_i, up_i = 2 * self.flit, 2 * self.flit + 1
        if len(self.pending) <= 1:                                  # lower = control slot
            swap = len(self.pending) == 1
            ctrl = None
            take = getattr(self.src, "take_message", None)
            src_msg = take() if take is not None and lo_i not in self.msgs else None
            if lo_i in self.msgs or src_msg is not None:            # message takes the control slot
                m = self.msgs.pop(lo_i) if src_msg is None else src_msg
                lower, m0, l_lab = m.pack(), True, f"MSG{m.mtype:#04x}"
            else:
                ctrl = self.src.next_control(self.flit, swap) or ControlHF()
                if self.auth:
                    _check_auth(ctrl, swap)
                lower, m0 = ctrl.pack(), False
                l_lab = "NOP" if lower == 0 else "C"
            if swap:
                self._defer(up_i)
                upper, m1, u_lab = self._data(up_i)
                if ctrl:
                    self.pending.extend(ctrl.data_hfs())
            elif ctrl and self.auth and ctrl.items():
                self._defer(up_i)
                upper, m1, u_lab = pack_auth_tags([s.auth_tag for s in ctrl.items()]), False, "AUTH"
                self.pending.extend(ctrl.data_hfs())
            else:
                if ctrl:
                    self.pending.extend(ctrl.data_hfs())
                if self.pending:
                    upper, m1, u_lab = self._data(up_i)
                elif up_i in self.msgs:
                    m = self.msgs.pop(up_i)
                    upper, m1, u_lab = m.pack(), True, f"MSG{m.mtype:#04x}"
                else:
                    upper, m1, u_lab = 0, False, "NOP"               # MANDATORY NOP
        else:                                                       # lower = data
            lower, m0, l_lab = self._data(lo_i)
            upper, m1, u_lab = self._data(up_i)
        self.flit += 1
        return Flit.of(lower, upper, m0, m1, (l_lab, u_lab))


# ============================================================================= Rx
class RxDecoder:
    """Decodes a TL flit stream back into requests, responses, credits and messages.

    Raises ProtocolError on any sequencing / field / rate-limit violation.
    """

    def __init__(self, auth: bool = False, index_by: str = "dst", check_rate: bool = True,
                 cache: AddrCache | None = None):
        self.auth = auth
        self.index_by = index_by
        self.cache = cache or AddrCache()
        self.lim_req = RateLimiter(REQ_LIMIT) if check_rate else None
        self.lim_rsp = RateLimiter(RSP_LIMIT) if check_rate else None
        self.pending: deque[tuple[dict, str]] = deque()   # (open item, data kind placeholder)
        self.open: deque[dict] = deque()                  # items awaiting data, in wire order
        self.reqs: list[TlReq] = []
        self.rsps: list[TlRsp] = []
        self.credits: list[CreditReturn] = []
        self.messages: list[tuple[int, TlMessage]] = []
        self.controls: list[ControlHF] = []
        self.flit = 0

    # ---- helpers
    def _row(self, f) -> int:
        return f.dstaccid if self.index_by == "dst" else f.srcaccid

    def _accept_control(self, raw: int) -> list[dict]:
        ctrl = ControlHF.unpack(raw)
        self.controls.append(ctrl)
        nreq = nrsp = 0
        new = []
        fc = []
        for s in ctrl.ordered():
            f = s.field
            if isinstance(f, TlFcNop):
                fc.append(f)
                continue
            if isinstance(f, (TlUncReq, TlCmpReq)):
                nreq += 1
                addr_hi = None
                if isinstance(f, TlUncReq) and f.cload:            # load Rx cache in request order (5.6.2)
                    self.cache.load(self._row(f), f.cway, (f.addr << 2) >> ADDR_HI_SHIFT)
                elif isinstance(f, TlCmpReq):
                    addr_hi = self.cache.get(self._row(f), f.cway)
                ndata = TlReq.data_hf_count(f)
                new.append({"kind": "req", "field": f, "addr_hi": addr_hi, "data": [], "need": ndata, "tag": 0})
            else:
                nrsp += 1
                new.append({"kind": "rsp", "field": f, "data": [], "need": TlRsp.data_hf_count(f), "tag": 0})
        self.credits += decode_fc_fields(fc)
        if self.lim_req:
            self.lim_req.issue(self.flit, nreq)
            self.lim_rsp.issue(self.flit, nrsp)
        return new

    def _take_data(self, raw: int, is_msg: bool, idx: int) -> None:
        if is_msg:
            m = TlMessage.unpack(raw)
            if m.mtype != TlMsg.DATA_POISONED:
                self.messages.append((idx, m))        # inserted message: delays the data sequence
                return
            item, _ = self.pending.popleft()
            item["data"].append(DataHF("", 0, True))
            return
        item, _ = self.pending.popleft()
        item["data"].append(DataHF("", raw))

    def _enqueue(self, items: list[dict]) -> None:
        self.open.extend(items)
        for it in items:
            self.pending.extend((it, "") for _ in range(it["need"]))

    def _retire(self) -> None:
        while self.open and len(self.open[0]["data"]) == self.open[0]["need"]:
            it = self.open.popleft()
            if it["kind"] == "req":
                r = TlReq.from_field(it["field"], it["data"], it["addr_hi"])
                r.auth_tag = it["tag"]
                self.reqs.append(r)
            else:
                r = TlRsp.from_field(it["field"], it["data"])
                r.auth_tag = it["tag"]
                self.rsps.append(r)

    # ---- main entry
    def push(self, flit: Flit) -> None:
        lo, up = flit.lower, flit.upper
        lo_i, up_i = 2 * self.flit, 2 * self.flit + 1
        if len(self.pending) <= 1:                                  # lower = control slot
            swap = len(self.pending) == 1
            new: list[dict] = []
            if flit.m0:
                m = TlMessage.unpack(lo)
                if m.mtype == TlMsg.DATA_POISONED:
                    raise ProtocolError(f"flit {self.flit}: Data-Poisoned message in a control slot")
                self.messages.append((lo_i, m))
            else:
                new = self._accept_control(lo)
                if self.auth:
                    n = len(new)
                    if n > AUTH_MAX_ITEMS or (swap and n):
                        raise ProtocolError(f"flit {self.flit}: auth-mode control HF rule violated")
            if swap:
                if flit.m1 and TlMessage.unpack(up).mtype != TlMsg.DATA_POISONED:
                    raise ProtocolError(f"flit {self.flit}: message displaced the swapped final data HF")
                self._take_data(up, flit.m1, up_i)
                self._enqueue(new)
            elif self.auth and new:
                if flit.m1:
                    raise ProtocolError(f"flit {self.flit}: AuthTags HF expected, got a message")
                for it, tag in zip(new, unpack_auth_tags(up, len(new))):
                    it["tag"] = tag
                self._enqueue(new)
            else:
                self._enqueue(new)
                if self.pending:
                    self._take_data(up, flit.m1, up_i)
                elif flit.m1:
                    self.messages.append((up_i, TlMessage.unpack(up)))
                elif up != 0:
                    raise ProtocolError(f"flit {self.flit}: upper HF must be a MANDATORY NOP")
        else:                                                       # lower = data
            self._take_data(lo, flit.m0, lo_i)
            self._take_data(up, flit.m1, up_i)
        self._retire()
        self.flit += 1

    def feed(self, flits: list[Flit]) -> RxDecoder:
        for f in flits:
            self.push(f)
        return self

    def drained(self) -> bool:
        return not self.pending and not self.open


def efficiency(flits: list[Flit]) -> float:
    """Data bytes / total bytes, as in spec 5.4 (byte enables and auth tags count as overhead)."""
    data = sum(1 for f in flits for lab in f.labels if ".D" in lab or ".OP" in lab or lab.startswith("D"))
    return data * (HF_BITS // 8) / (len(flits) * 64) if flits else 0.0
