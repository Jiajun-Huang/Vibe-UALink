"""Random per-port, per-VC UPLI receive buffers (CS 2.6), and an independent check of which tables are legal."""
from __future__ import annotations

import random

from ualink.upli.credit import port_capacity, sv_bufs

NEED = {"req": 1, "orig": 4, "rd": 4, "wr": 1}        # credits of the largest transfer of a channel (2.7.8)


def rand_port_bufs(rng, shape, need):
    """Random credits of one channel, an entry (pool, (vc0..vc3)) per port; pool + VC >= need for every VC.
    shape: equal (every port alike), uneven, split (pool only on even ports, VC only on odd ones), limit (every
    VC of every port at exactly `need`)."""
    def port(kind):
        if kind == "pool":
            return need + (0 if shape == "limit" else rng.randint(0, 5)), (0, 0, 0, 0)
        pool = 0 if kind == "vc" else rng.randint(1, need)
        if shape == "limit":
            return pool, (need - pool,) * 4
        return pool, tuple(need - pool + rng.choice([0, 0, 1, 4]) for _ in range(4))

    kinds = [rng.choice(("pool", "vc", "mixed")) for _ in range(4)]
    if shape == "split":
        kinds = ["pool", "vc"] * 2
    return [port(kinds[0])] * 4 if shape == "equal" else [port(k) for k in kinds]


def tables(shape, seed):
    """Build parameters: one random table per inbound channel of the station."""
    rng = random.Random(seed * 1013)
    return {f"UPLI_{ch.upper()}_BUFS": sv_bufs(port_capacity(rand_port_bufs(rng, shape, n))) for ch, n in NEED.items()}


def legal(row, need, num_vc=4):
    """CS 2.6: VC credits exist for the VCs "supported by the Receive side VC buffers", pool credits serve any VC in
    use (0..num_vc-1). A port may leave a VC out; a VC it supports needs credits for its largest transfer, and one VC must work."""
    supported = [v for v in range(4) if row[v] or (row[4] and v < num_vc)]
    return bool(supported) and all(row[v] + row[4] >= need for v in supported)
