"""UPLI credit flow control (CS 2.6) for the drivers.

Credit bus (upli_credit_t, 28 bits): InitDone[4] | Vld[4] | Pool[4] | VC[4][2] | Num[4][2] (Num = n-1).
Classes: 0..3 = that VC's credits, 4 = pool (ualink.upli.credit, the reference model the monitor uses).
"""
from __future__ import annotations

from ualink.upli.credit import POOL, CreditError, CreditSenderModel, port_capacity


def encode(init_done, groups) -> int:
    """init_done: 4 bools; groups: {port: (cls, n)} with 1 <= n <= 4."""
    vld = pool = vc = num = 0
    for p, (cls, n) in groups.items():
        assert 1 <= n <= 4
        vld |= 1 << p
        if cls == POOL:
            pool |= 1 << p
        else:
            vc |= cls << (2 * p)
        num |= (n - 1) << (2 * p)
    idn = sum(1 << p for p, d in enumerate(init_done) if d)
    return (idn << 24) | (vld << 20) | (pool << 16) | (vc << 8) | num


def decode(v):
    """-> (init_done[4], [(port, cls, n)])"""
    idn, vld, pool, vc, num = (v >> 24) & 15, (v >> 20) & 15, (v >> 16) & 15, (v >> 8) & 255, v & 255
    groups = []
    for p in range(4):
        if (vld >> p) & 1:
            cls = POOL if (pool >> p) & 1 else (vc >> (2 * p)) & 3
            groups.append((p, cls, ((num >> (2 * p)) & 3) + 1))
    return [bool((idn >> p) & 1) for p in range(4)], groups


class CreditTx:
    """Credits the peer released to us for one channel we send on."""

    def __init__(self, init_hold):
        self.m = CreditSenderModel(init_hold=init_hold)

    def sample(self, bus):
        idn, groups = decode(bus)
        try:
            self.m.cycle(groups, idn, None)
        except CreditError:
            pass                # a bad return from the peer: the monitor reports it (UPLI-CR-3)

    def pick(self, port, vc, n=1):
        """Credit class for n beats of VC vc on port: the VC's credits first, else pool; None if neither."""
        for cls in (vc, POOL):
            if self.m.can_send(port, cls, n):
                return cls
        return None

    def pick_beats(self, port, vc, n):
        """Per-beat credit classes for an n-beat transfer (CS 2.6: each beat carries its own Pool bit).

        Spends VC credits first, then pool credits for remaining beats; returns None if fewer than n total
        credits are available or init is not complete."""
        if n == 1:
            c = self.pick(port, vc, 1)
            return [c] if c is not None else None
        if not self.m.init_complete[port]:
            return None
        have_vc = min(self.m.cnt[port][vc], n)
        need_pool = n - have_vc
        if self.m.cnt[port][POOL] < need_pool:
            return None
        return [vc] * have_vc + [POOL] * need_pool

    def spend(self, port, cls):
        assert self.m.cnt[port][cls] > 0
        self.m.cnt[port][cls] -= 1


class CreditRx:
    """Our receive buffers for one channel the peer sends on: initial release, then return after use.
    bufs: see port_capacity (counts may differ per port and per VC)."""

    def __init__(self, num_ports, bufs, num_vc, rng, delay):
        self.np, self.rng, self.delay = num_ports, rng, delay
        cap = port_capacity(bufs, num_vc, num_ports)
        self.init_q = {p: [] for p in range(num_ports)}
        for p in range(num_ports):
            for cls, n in enumerate(cap[p]):
                while n > 0:
                    self.init_q[p].append((cls, min(4, n)))
                    n -= min(4, n)
        self.init_done = [False] * 4
        self.granted = [[0] * 5 for _ in range(4)]
        self.frees = {p: [] for p in range(num_ports)}      # [cycle the buffer is free again, cls]
        self.c = 0

    def beat(self, port, cls):
        """The peer used one of our buffers (the monitor reports a missing credit; here we just track)."""
        self.granted[port][cls] = max(0, self.granted[port][cls] - 1)
        self.frees[port].append([self.c + self.rng.randint(*self.delay), cls])

    def drive(self, enabled) -> int:
        """Credit-bus value for this cycle."""
        groups = {}
        if enabled:
            for p in range(self.np):
                if self.init_q[p]:
                    groups[p] = self.init_q[p].pop(0)
                elif not self.init_done[p]:
                    self.init_done[p] = True
                else:
                    ready = [f for f in self.frees[p] if f[0] <= self.c]
                    if ready:
                        cls = ready[0][1]
                        take = [f for f in ready if f[1] == cls][:4]
                        for f in take:
                            self.frees[p].remove(f)
                        groups[p] = (cls, len(take))
            for p, (cls, n) in groups.items():
                self.granted[p][cls] += n
        self.c += 1
        return encode(self.init_done, groups)

    def idle(self):
        return all(not self.frees[p] and not self.init_q[p] for p in range(self.np))
