"""UALinkSec engine model: two accelerator ports exchanging random requests / responses through the
fabric (in order per stream, streams interleaved at random): plaintext arrives intact while the wire
carries ciphertext; KeyDerive flows under traffic; master key swap; poison; tampering stops the source."""
import random
from dataclasses import replace

import pytest

from ualink.sec import fields as f
from ualink.sec.engine import SEC_TAG_BASE, SecCfg, SecPort, Txn

A, B = 5, 9
MK = [bytes(range(32)), bytes(range(32, 64))]


def make(cfg, a_port=3, b_port=7):
    a = SecPort(A, a_port, [B], MK, cfg)
    b = SecPort(B, b_port, [A], MK, cfg)
    a.enable({B: b_port})
    b.enable({A: a_port})
    return a, b


def rand_req(rng, src, dst, tag):
    cmd = rng.choice([0x03, 0x28, 0x29, 0x32])          # Read, Write, WriteFull, AtomicNR
    nb = rng.randrange(4) if cmd in (0x28, 0x29) else 0
    r = f.Req(asi=rng.randrange(4), src=src, dst=dst, tag=tag, num_beats=nb, addr=rng.getrandbits(55) << 2,
              cmd=cmd, len=rng.randrange(64), attr=rng.randrange(256), meta=rng.randrange(256), vc=0)
    beats = []
    if f.has_data(cmd):
        for i in range(nb + 1):
            beats.append(f.Beat(data=rng.getrandbits(512), byte_en=rng.getrandbits(64), offset=i,
                                last=int(i == nb), vc=0, poison=int(rng.random() < 0.05)))
    return Txn("req", r, beats)


def response_to(rng, t):
    r = t.hdr
    if r.cmd == 0x03:
        beats = [f.Beat(data=rng.getrandbits(512), offset=i, last=int(i == 1)) for i in range(2)]
        return Txn("rdrsp", f.Rsp(src=r.dst, dst=r.src, tag=r.tag, num_beats=1, status=0, vc=0, beats=beats))
    return Txn("wrrsp", f.Rsp(src=r.dst, dst=r.src, tag=r.tag, status=rng.choice([0, 0, 2]), vc=0))


def expect(t):
    """What the far accelerator must see: the original, poisoned beats zeroed (8.5.5)."""
    if t.kind == "req":
        return Txn("req", replace(t.hdr, auth_tag=0),
                   [replace(b, data=0, byte_en=0) if b.poison else b for b in t.beats])
    if t.kind == "rdrsp":
        return Txn("rdrsp", replace(t.hdr, auth_tag=0))
    return Txn("wrrsp", replace(t.hdr, auth_tag=0))


class Fabric:
    """Per (source, stream) FIFOs; delivery picks a non-empty FIFO at random."""

    def __init__(self, rng):
        self.q, self.rng = {}, rng

    def push(self, src, t):
        s = {"req": 0, "rdrsp": 1, "wrrsp": 2}[t.kind]
        self.q.setdefault((src, s), []).append(t)

    def pop(self):
        keys = [k for k, v in self.q.items() if v]
        if not keys:
            return None
        k = self.rng.choice(keys)
        return k[0], self.q[k].pop(0)


def run(cfg, n=400, seed=1, swap_at=None, tamper_at=None):
    rng = random.Random(seed)
    a, b = make(cfg)
    ports = {A: a, B: b}
    fab = Fabric(rng)
    sent = {A: [], B: []}         # expected at the destination, in order per kind
    got = {A: [], B: []}
    tags = {A: 0, B: 0}
    pending = []                  # requests delivered, response still to send
    issued = 0
    wire_plain = 0
    tampered = False
    while issued < n or pending or any(fab.q.values()):
        if issued < n and rng.random() < 0.3:
            src = rng.choice([A, B])
            dst = B if src == A else A
            t = rand_req(rng, src, dst, tags[src] % 0x700)
            tags[src] += 1
            issued += 1
            sent[dst].append(expect(t))
            for w in ports[src].from_acc(t):
                if w.kind == "req" and w.hdr.tag < SEC_TAG_BASE and w.beats:
                    wire_plain += any(x.data == y.data for x, y in zip(w.beats, t.beats) if not x.poison)
                fab.push(src, w)
            if swap_at is not None and issued == swap_at:
                a.request_swap()
                b.request_swap()
        elif pending and rng.random() < 0.5:
            dst, t = pending.pop(rng.randrange(len(pending)))
            rsp = response_to(rng, t)
            sent[rsp.hdr.dst].append(expect(rsp))
            for w in ports[dst].from_acc(rsp):
                fab.push(dst, w)
        else:
            x = fab.pop()
            if x is None:
                continue
            src, w = x
            dst = B if src == A else A
            if tamper_at is not None and not tampered and ports[dst].stats["dec"] == tamper_at:
                w = replace(w, hdr=replace(w.hdr, vc=w.hdr.vc ^ 1))     # an authenticated field
                tampered = True
            to_acc, to_wire = ports[dst].from_wire(w)
            for t in to_acc:
                got[dst].append(t)
                if t.kind == "req":
                    pending.append((dst, t))
            for t in to_wire:
                fab.push(dst, t)
    return a, b, sent, got, wire_plain


def same_keys(a, b):
    """Both ends of each direction agree on every stream's key and IV counter, flows finished."""
    for tx, rx, peer_rx, peer_tx in ((a, b, B, A), (b, a, A, B)):
        t, r = tx.tx[peer_rx], rx.rx[peer_tx]
        assert t.key == r.key and t.ctr == r.ctr and t.epoch == r.epoch and t.mk == r.mk, (t, r)


def check(sent, got):
    for s in (A, B):
        for kind in ("req", "rdrsp", "wrrsp"):
            exp = [t for t in sent[s] if t.kind == kind]
            act = [t for t in got[s] if t.kind == kind]
            assert act == exp, f"{s} {kind}: {len(act)} delivered, {len(exp)} sent"


@pytest.mark.parametrize("auth,pcrc", [(False, False), (True, False), (True, True)])
def test_traffic(auth, pcrc):
    a, b, sent, got, plain = run(SecCfg(enc=True, auth=auth, pcrc=pcrc), n=200)
    check(sent, got)
    assert plain == 0, "data went out in clear"
    assert a.stats["rolls"] == b.stats["rolls"] == 0


def test_key_derivation_under_traffic():
    a, b, sent, got, _ = run(SecCfg(threshold=10), n=600, seed=2)
    check(sent, got)
    same_keys(a, b)
    assert a.stats["rolls"] >= 5 and b.stats["rolls"] >= 5, (a.stats, b.stats)
    assert a.tx[B].epoch >= 5 and b.rx[A].epoch >= a.tx[B].epoch - 1


def test_master_key_swap():
    a, b, sent, got, _ = run(SecCfg(threshold=15), n=600, seed=3, swap_at=150)
    check(sent, got)
    same_keys(a, b)
    assert a.stats["swaps"] == 1 and b.stats["swaps"] == 1
    assert a.tx[B].mk == 1 and b.rx[A].mk == 1 and b.tx[A].mk == 1 and a.rx[B].mk == 1


def test_integrity_failure_stops_source():
    a, b, sent, got, _ = run(SecCfg(), n=200, seed=4, tamper_at=30)
    failed = [p for p in (a, b) if p.stats["auth_fail"]]
    assert len(failed) == 1 and failed[0].events[0].startswith("integrity failure")
    p = failed[0]
    peer = B if p is a else A
    assert p.rx[peer].failed
    delivered = len(got[p.id])
    assert delivered <= 31, delivered
