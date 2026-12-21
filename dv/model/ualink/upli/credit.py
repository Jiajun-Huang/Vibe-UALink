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
