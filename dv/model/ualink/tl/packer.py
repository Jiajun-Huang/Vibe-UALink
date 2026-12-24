"""Greedy TL Tx packer: builds one control HF per control slot from request/response queues.

Implements the Tx-side rules a real TL must obey:
  * requests stay in order and are placed low sector -> high sector (5.6.2)
  * source rate limits: <= 4 outstanding requests, <= 8 responses (5.7)
  * compressed requests only on a Tx address-cache hit; CLOAD=1 on compressible commands (5.6)
  * compressed responses for OKAY status (Tables 5-36/5-39)
  * auth mode: <= 4 items per control HF, none in a swap position (5.1.1)
  * flow-control fields obey the one-non-zero-per-credit-class rule (5.8)
  * optional backoff caps (5.10)
  * credit returns do not starve behind a stream of items (2.7.8, 9.5)
  * optional TL credit gating (5.8) and the Initial Credit Release Complete message

The M5 RTL (rtl/tl/tl_tx.sv) implements this packer with rsp_in_order=True,
rsp_backlog=8, fc_low = half of the advertised credits, credits from TxCredits and
send_init=True.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .._gen import LEGAL_START_SECTORS, REQ_CMD_TO_CMP_CMD, TlMsg
from .halfflit import HF_SECTORS, ControlHF, Slot, TlMessage
from .items import ADDR_HI_SHIFT, TlReq, TlRsp
from .resources import REQ_LIMIT, RSP_LIMIT, AddrCache, CreditReturnQueue, RateLimiter, TxCredits
from .stream import AUTH_MAX_ITEMS


@dataclass
class PackerConfig:
    auth: bool = False
    index_by: str = "dst"           # "dst" on accelerators, "src" on switches (5.5)
    use_addr_cache: bool = True     # False = backoff mode "disable compressed address caches"
    compress_rsp: bool = True
    max_unc_req: int = 2            # 5.10 backoff caps per control HF
    max_cmp_req: int = 4
    max_unc_rsp: int = 4
    max_cmp_rsp: int = 8
    max_fc: int = 8
    rsp_reserve: int = 2            # sectors kept free for pending responses (avoids starvation)
    rsp_backlog: int = 0            # > 0: with this many responses waiting, keep one more sector for them
    rsp_in_order: bool = False      # True: stop at the first response that cannot be placed (no skipping),
                                    # and keep read responses (data) in ascending sectors, so their data
                                    # leaves in arrival order (one in-order read-data FIFO in the RTL)
    fc_wait: int = 4                # credits still waiting after this many control HFs get their sectors first
    # class -> pool credits waiting from which one sector is kept for them (tl_tx: half of its INIT_* parameters)
    fc_low: dict = field(default_factory=lambda: {"req_cmd": 4, "rsp_cmd": 4, "req_data": 8, "rsp_data": 8})
    send_init: bool = False         # send Initial Credit Release Complete after the initial credits, before any item
    init_hfs: int = 2               # control HFs the initial credits take (tl_tx INIT_* defaults: 8 CMD, 7 per HF)


class _Sectors:
    def __init__(self):
        self.used = [False] * HF_SECTORS

    def place(self, n: int, min_start: int = 0) -> int | None:
        for start in LEGAL_START_SECTORS[n]:
            if start >= min_start and not any(self.used[start:start + n]):
                self.used[start:start + n] = [True] * n
                return start
        return None

    def free(self) -> int:
        return self.used.count(False)


class TlTxPacker:
    def __init__(self, cfg: PackerConfig | None = None, cache: AddrCache | None = None,
                 tx_credits: TxCredits | None = None):
        self.cfg = cfg or PackerConfig()
        self.cache = cache or AddrCache()
        self.tx_credits = tx_credits      # None: unlimited, items keep their POOL bit
        self.init_pending = self.cfg.send_init
        self.init_left = self.cfg.init_hfs
        self.reqs: deque[TlReq] = deque()
        self.rsps: deque[TlRsp] = deque()
        self.credits = CreditReturnQueue()
        self.fc_age = 0                   # control HFs since credits wait that none of them returned in full
        self.lim_req = RateLimiter(REQ_LIMIT)
        self.lim_rsp = RateLimiter(RSP_LIMIT)
        self._n = 0

    # ---- producer side
    def push_req(self, r: TlReq) -> None:
        r.check()
        self.reqs.append(r)

    def push_rsp(self, r: TlRsp) -> None:
        r.check()
        self.rsps.append(r)

    def idle(self) -> bool:
        return not self.reqs and not self.rsps and not self.credits and not self.init_pending

    def take_message(self) -> TlMessage | None:
        """A TL message for this control slot (the sequencer asks before next_control)."""
        if self.init_pending and (not self.credits or self.init_left == 0):    # not held up by credits freed since
            self.init_pending = False
            return TlMessage(TlMsg.INIT_CREDIT_DONE)   # payload bit 0 = 0: no Shared Data Buffer mode
        return None

    def _credit(self, item: TlReq | TlRsp) -> int | None:
        """POOL bit the item will be sent with, or None when the peer has not granted enough credits."""
        if self.tx_credits is None:
            return item.pool
        if isinstance(item, TlReq):
            return self.tx_credits.choose("req_cmd", "req_data", item.vc, item.beats)
        return self.tx_credits.choose("rsp_cmd", "rsp_data", item.vc, item.beats)

    def _spend(self, item: TlReq | TlRsp, pool: int) -> None:
        item.pool = pool
        if self.tx_credits is not None:
            cls = ("req_cmd", "req_data") if isinstance(item, TlReq) else ("rsp_cmd", "rsp_data")
            self.tx_credits.take(*cls, item.vc, item.beats, pool)

    # ---- ControlSource
    def _row(self, r: TlReq) -> int:
        return r.dst if self.cfg.index_by == "dst" else r.src

    def _req_slot(self, r: TlReq) -> tuple[int, callable]:
        """Choose compressed vs uncompressed; returns (sectors, make_field) without touching state."""
        cfg = self.cfg
        hi = r.addr >> ADDR_HI_SHIFT
        if cfg.use_addr_cache and r.compressible():
            way = self.cache.lookup(self._row(r), hi)
            if way is not None:
                return 2, lambda: r.to_cmp_field(way)
        if cfg.use_addr_cache and r.cmd in REQ_CMD_TO_CMP_CMD:
            def make():
                way = self.cache.victim(self._row(r))
                self.cache.load(self._row(r), way, hi)     # load before issue; Rx follows CLOAD/CWAY
                return r.to_unc_field(cload=1, cway=way)
            return 4, make
        return 4, lambda: r.to_unc_field()

    def next_control(self, flit: int, swap: bool) -> ControlHF | None:
        cfg = self.cfg
        allow_req = self.lim_req.allow(flit)
        allow_rsp = self.lim_rsp.allow(flit)
        item_cap = AUTH_MAX_ITEMS if cfg.auth else 99
        if (cfg.auth and swap) or self.init_pending:     # no item before Initial Credit Release Complete (5.8)
            allow_req = allow_rsp = 0
        sec = _Sectors()
        slots: list[Slot] = []
        n_unc_req = n_cmp_req = n_unc_rsp = n_cmp_rsp = 0

        # requests: in order, ascending sectors
        min_start = 0
        want = cfg.rsp_reserve + (1 if cfg.rsp_backlog and len(self.rsps) >= cfg.rsp_backlog else 0)
        reserve = min(want, len(self.rsps), allow_rsp)
        fc_full = min(self.credits.fields(), cfg.max_fc)     # FC fields that return every waiting key once
        fc_rsv = 0
        if any(self.credits.pending.get((c, None), 0) >= n for c, n in cfg.fc_low.items()):
            fc_rsv = 1
        if self.fc_age >= cfg.fc_wait:
            fc_rsv = fc_full
        while self.reqs and len(slots) < min(allow_req, item_cap - reserve):
            r = self.reqs[0]
            n, make = self._req_slot(r)
            if (n == 4 and n_unc_req >= cfg.max_unc_req) or (n == 2 and n_cmp_req >= cfg.max_cmp_req):
                break
            if sec.free() - n < reserve + fc_rsv:
                break
            pool = self._credit(r)
            if pool is None:
                break
            pos = sec.place(n, min_start)
            if pos is None:
                break
            self.reqs.popleft()
            self._spend(r, pool)
            slots.append(Slot(pos, make(), r.data_hfs(), r.auth_tag, f"Req{self._n}", r))
            self._n += 1
            min_start = pos + n
            n_unc_req += n == 4
            n_cmp_req += n == 2
        nreq = len(slots)

        # responses: any order, any free aligned position; try 1-sector ones into gaps
        skipped: deque[TlRsp] = deque()
        rd_min = 0                     # rsp_in_order: next read response goes above the previous one
        while self.rsps and (len(slots) - nreq) < allow_rsp and len(slots) < item_cap:
            r = self.rsps.popleft()
            cmp_ = cfg.compress_rsp and r.compressible()
            n = 1 if cmp_ else 2
            pool = self._credit(r)
            if pool is None or (cmp_ and n_cmp_rsp >= cfg.max_cmp_rsp) or (not cmp_ and n_unc_rsp >= cfg.max_unc_rsp):
                skipped.append(r)
                if cfg.rsp_in_order:
                    break
                continue
            pos = sec.place(n, rd_min if cfg.rsp_in_order and r.is_read else 0) if sec.free() - n >= fc_rsv else None
            if pos is None:
                skipped.append(r)
                if sec.free() <= fc_rsv or cfg.rsp_in_order:
                    break
                continue
            self._spend(r, pool)
            if r.is_read:
                rd_min = pos + 1
            f = r.to_cmp_field() if cmp_ else r.to_unc_field()
            slots.append(Slot(pos, f, r.data_hfs(), r.auth_tag, f"Rsp{self._n}", r))
            self._n += 1
            n_cmp_rsp += cmp_
            n_unc_rsp += not cmp_
        self.rsps.extendleft(reversed(skipped))

        # flow control into whatever is left
        if self.init_pending and self.credits:
            self.init_left = max(0, self.init_left - 1)
        nf = min(sec.free(), fc_full)
        if slots or nf:
            self.fc_age = 0 if nf == fc_full else min(self.fc_age + 1, cfg.fc_wait)
        if nf:
            for f in self.credits.take_fields(nf):
                slots.append(Slot(sec.place(1), f, label="FC"))

        self.lim_req.issue(flit, nreq)
        self.lim_rsp.issue(flit, len([s for s in slots if s.is_item]) - nreq)
        return ControlHF(slots) if slots else None
