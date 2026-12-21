"""TL flit stream rule checker (CS chapter 5, 8.5), backed by ualink.tl.RxDecoder.

Checks every 64 B TL flit (512-bit payload + 2-bit message flags {m1, m0}) unpacked from a link:
half-flit role inference, swap rule, mandatory NOP, sector alignment, address-cache loads/hits,
request/response rate limits, flow-control OR rule, poison pairing, and AuthTags half-flits.
"""
from __future__ import annotations

from ualink.tl import AddrCache, Flit, ProtocolError, RxDecoder


class TlFlitChecker:
    """name: prefix for error messages; chk: ualink_vip Checker; auth: UALinkSec AuthTags active."""

    def __init__(self, name, chk, auth=False, rows=16):
        self.name, self.chk, self.auth, self.rows = name, chk, bool(auth), rows
        self.flits = 0
        self.active = True
        self._init_decoder()

    def _init_decoder(self):
        self.dec = RxDecoder(auth=self.auth, cache=AddrCache(rows=self.rows))

    def on_link_reset(self):
        """A link reset flushes in-flight DL flits while the station TL keeps its state (address cache,
        pending data HFs), so stream-level TL decoding stops checking after a mid-run link reset."""
        if self.flits > 0:
            self.active = False

    def flit(self, raw: int, m: int):
        if not self.active:
            return
        f = Flit(raw, bool(m & 1), bool((m >> 1) & 1))
        self.flits += 1
        try:
            self.dec.push(f)
        except ProtocolError as e:
            self.chk.fail("TL-FLIT-1", f"{self.name}: {e}")
            self.active = False
