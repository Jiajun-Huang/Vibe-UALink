"""Flit-time DL endpoint and a two-endpoint lossy link, to run the DL protocol end to end in Python.

One call of DlEndpoint.tx() is one flit time on the PL. Link states follow DL 2.7.1 from DL NOP on
(the PL model starts both sides there); DL Fault/Idle are exercised by the RTL tests.
"""
from __future__ import annotations

import random
from collections import deque
from dataclasses import dataclass, field

from .flit import DlFlit, FlitHdr
from .llr import Llr, LlrConfig
from .msg import DlMsgService
from .packer import DlPacker, DlUnpacker


@dataclass
class DlEndpoint:
    cfg: LlrConfig = field(default_factory=LlrConfig)
    name: str = "dl"
    state: str = "NOP"
    nops_sent: int = 0
    good_in_row: int = 0
    tl_q: deque = field(default_factory=deque)          # TL flits (value, msg bits) to send
    tl_out: list = field(default_factory=list)          # TL flits delivered to the TL
    msgs: DlMsgService = field(default_factory=DlMsgService)

    def __post_init__(self) -> None:
        self.llr = Llr(self.cfg)
        self.packer = DlPacker()
        self.unpacker = DlUnpacker()
        self.sent_flits = 0

    def tx(self, new_group: bool) -> bytearray:
        stream = None
        if self.state == "UP" and self.llr.can_accept() and not (self.llr.tx_replay):
            q = self.tl_q if self.msgs.tx_channel_open(0) else deque()
            if self.packer.pending(q, self.msgs.out):
                sh, sec, _ = self.packer.build(q, self.msgs.out)
                stream = (sh, sec)
        hdr, payload, _ = self.llr.tx_flit(new_group, stream)
        if self.state == "NOP":
            self.nops_sent += 1
        f = DlFlit(hdr) if payload is None else DlFlit(hdr, list(payload[0]), list(payload[1]))
        self.sent_flits += 1
        return f.to_bytes()

    def rx(self, b: bytearray | None) -> None:
        if b is None:
            ok, f = False, None
        else:
            f, ok = DlFlit.from_bytes(b)
        self.good_in_row = self.good_in_row + 1 if ok else 0
        if self.state == "NOP" and self.nops_sent >= 10 and self.good_in_row >= 2:
            self.state = "UP"
            if not self.msgs.online[0] and self.msgs.await_conf is None:
                self.msgs.request_channel(0)
        enq = self.llr.rx_flit(f.hdr if f else None, ok)
        if enq:
            flits, msgs = self.unpacker.unpack(f.sh, f.sectors)
            for dw in msgs:
                self.msgs.rx(dw)
            if self.msgs.rx_channel_open(0):
                self.tl_out += flits


@dataclass
class LossyLink:
    """Two endpoints, a fixed latency in flit times and random flit corruption / loss."""
    a: DlEndpoint
    b: DlEndpoint
    latency: int = 4
    group: int = 4
    p_bad_crc: float = 0.0
    p_lost: float = 0.0
    rng: random.Random = field(default_factory=lambda: random.Random(1))

    def __post_init__(self) -> None:
        self.ab: deque = deque([None] * self.latency)
        self.ba: deque = deque([None] * self.latency)
        self.t = 0

    def _channel(self, b: bytearray) -> bytearray | None:
        r = self.rng.random()
        if r < self.p_lost:
            return None
        if r < self.p_lost + self.p_bad_crc:
            b = bytearray(b)
            b[self.rng.randrange(len(b))] ^= 1 << self.rng.randrange(8)
        return b

    def step(self) -> None:
        g = self.t % self.group == 0
        self.ab.append(self._channel(self.a.tx(g)))
        self.ba.append(self._channel(self.b.tx(g)))
        x, y = self.ab.popleft(), self.ba.popleft()
        if self.t >= self.latency:
            self.b.rx(x)
            self.a.rx(y)
        self.t += 1

    def run(self, flits: int) -> None:
        for _ in range(flits):
            self.step()
