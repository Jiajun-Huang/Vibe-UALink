"""UPLI credit flow-control reference model (spec 2.6), cycle-based.

Class index: 0..3 = VC credit for that VC, 4 = pool credit (UPLI polarity: Pool = 1 means pool).
"""
from __future__ import annotations

from dataclasses import dataclass, field

POOL = 4
NUM_PORTS = 4
NUM_CLASSES = 5


def cls_of(pool: int, vc: int) -> int:
    return POOL if pool else vc


class CreditError(Exception):
    """A UPLI credit rule was broken."""


@dataclass
class CreditSenderModel:
    """What the sender side of a channel knows: credits per (port, class) and init status."""

    init_hold: int = 4
    cnt: list[list[int]] = field(default_factory=lambda: [[0] * NUM_CLASSES for _ in range(NUM_PORTS)])
    hold: list[int] = field(default_factory=lambda: [0] * NUM_PORTS)
    init_complete: list[bool] = field(default_factory=lambda: [False] * NUM_PORTS)

    def reset(self) -> None:
        self.__init__(self.init_hold)

    def can_send(self, port: int, cls: int, n: int = 1) -> bool:
        return self.init_complete[port] and self.cnt[port][cls] >= n

    def cycle(self, returns: list[tuple[int, int, int]], init_done: list[bool],
              beat: tuple[int, int] | None) -> None:
        """Advance one clock. returns: (port, cls, n) credit groups seen this cycle;
        beat: (port, cls) issued this cycle or None."""
        for p, c, n in returns:          # a credit returned at this edge may be spent at it (upli_credit_sender)
            if not 1 <= n <= 4:
                raise CreditError("a credit return carries 1..4 credits")
            self.cnt[p][c] += n
        if beat is not None:
            p, c = beat
            if not self.init_complete[p]:
                raise CreditError(f"beat on port {p} before initial credit release completed")
            if self.cnt[p][c] == 0:
                raise CreditError(f"beat on port {p} class {c} without a credit")
            self.cnt[p][c] -= 1
        for p in range(NUM_PORTS):
            if self.init_complete[p]:
                continue
            if init_done[p]:
                self.hold[p] += 1
                if self.hold[p] >= self.init_hold:
                    self.init_complete[p] = True
            else:
                self.hold[p] = 0


def capacity(pool_bufs: int, vc_bufs: int, num_vc: int) -> list[int]:
    """Receiver buffer count per class for one port."""
    return [vc_bufs if v < num_vc else 0 for v in range(4)] + [pool_bufs]


def port_capacity(bufs, num_vc: int = 4, num_ports: int = NUM_PORTS) -> list[list[int]]:
    """Receive buffers of one channel as [port][class]. bufs is one entry (a tuple) for every port, or a list
    with an entry per port; an entry is (pool, vc) with vc one count for VCs 0..num_vc-1 or four counts.
    Ports >= num_ports have none."""
    ports = bufs if isinstance(bufs, list) else [bufs] * num_ports
    if len(ports) < num_ports:
        raise ValueError(f"{len(ports)} entries for {num_ports} ports")
    out = [[0] * NUM_CLASSES for _ in range(NUM_PORTS)]
    for p in range(num_ports):
        pool, vc = ports[p]
        if isinstance(vc, int):
            out[p] = capacity(pool, vc, num_vc)
        elif len(vc) == 4:
            out[p] = [*vc, pool]
        else:
            raise ValueError(f"port {p}: {len(vc)} VC counts")
    return out


def sv_bufs(cap: list[list[int]]) -> str:
    """A [port][class] table as a SystemVerilog upli_bufs_t literal (upli_cfg_pkg), for a parameter."""
    v = sum(n << (16 * (NUM_CLASSES * p + c)) for p, row in enumerate(cap) for c, n in enumerate(row))
    return f"320'h{v:080x}"


def parse_sv_bufs(text: str) -> list[list[int]]:
    """The inverse of sv_bufs."""
    v = int(text.split("'h")[1], 16)
    return [[(v >> (16 * (NUM_CLASSES * p + c))) & 0xFFFF for c in range(NUM_CLASSES)] for p in range(NUM_PORTS)]
