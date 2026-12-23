"""UALinkSec engine model: two accelerator ports exchanging random requests / responses through the
fabric (in order per stream, streams interleaved at random): plaintext arrives intact while the wire
carries ciphertext; KeyDerive flows under traffic; master key swap; poison; tampering stops the source."""
import random
from dataclasses import replace

import pytest

from ualink.sec import fields as f
from ualink.sec.engine import ATTR_INC, LNK, SEC_TAG_BASE, IncLink, SecCfg, SecPort, Txn, sec_tag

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
                   [replace(b, data=0) if b.poison else b for b in t.beats])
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


# ---------------------------------------------------------------- accelerator-switch link (CS 8.6)
SW, INC_MK = 900, [bytes(range(64, 96)), bytes(range(96, 128))]
INC_WRITE = next(c for c in f.INC_CMDS if f.has_data(c) and c != 0x2A)


def make_link(cfg, acc_port=3, sw_port=6):
    a = SecPort(A, acc_port, [B], MK, cfg, link=IncLink(SW, sw_port, INC_MK))
    s = SecPort(SW, sw_port, [], MK, cfg, link=IncLink(A, acc_port, INC_MK, switch=True))
    a.enable({B: 0})
    s.enable({})
    return a, s


def inc_req(tag, src=A, dst=1):
    beat = f.Beat(data=0x1234 << 400 | tag, byte_en=(1 << 64) - 1, offset=0, last=1, vc=0)
    return Txn("req", f.Req(src=src, dst=dst, tag=tag, num_beats=0, addr=0x4000, cmd=INC_WRITE, len=15, vc=0), [beat])


def pump(a, s, first):
    """Deliver messages between accelerator a and switch port s until none is left; -> what the switch core and
    the accelerator got."""
    got_s, got_a, q = [], [], [(s, w) for w in first]
    while q:
        dst, w = q.pop(0)
        up, back = dst.from_wire(w)
        (got_s if dst is s else got_a).extend(up)
        q += [(a if dst is s else s, x) for x in back]
    return got_s, got_a


@pytest.mark.parametrize("acc_port,sw_port", [(0, 0), (3, 6)])
def test_link_collectives(acc_port, sw_port):
    """8.6: collective traffic uses the INC keys and reaches the switch in clear; key rolls carry Attr[1] = 1
    towards the switch only (8.7); a unicast request passes the switch as it is."""
    a, s = make_link(SecCfg(threshold=5), acc_port, sw_port)
    for i in range(30):
        t = inc_req(i)
        wire = a.from_acc(t)
        assert wire[0].beats[0].data != t.beats[0].data and wire[0].hdr.auth_tag
        for w in wire[1:]:
            assert w.hdr.tag == sec_tag(20, 1) and w.hdr.attr & ATTR_INC and w.hdr.dst == SW
        got, _ = pump(a, s, wire)
        assert got == [expect(t)]
        r = Txn("wrrsp", f.Rsp(src=1, dst=A, tag=i, status=0, vc=0, rsp_type=1), inc=True)
        back = s.from_acc(r)
        assert back[0].hdr.auth_tag and not any(w.hdr.attr & ATTR_INC for w in back[1:])
        q = [(a, w) for w in back]
        up = []
        while q:
            dst, w = q.pop(0)
            x, y = dst.from_wire(w)
            up += x
            q += [(s if dst is a else a, z) for z in y]
        assert up == [Txn("wrrsp", replace(r.hdr, auth_tag=0))]
    assert a.stats["rolls"] >= 5 and s.stats["rolls"] >= 5 and a.stats["inc_err"] == 0
    assert a.tx[LNK].key == s.rx[LNK].key and s.tx[LNK].key == a.rx[LNK].key
    uni = a.from_acc(rand_req(random.Random(1), A, B, 100))
    assert s.from_wire(uni[0]) == ([uni[0]], []), "unicast must bypass the switch's engine"


def test_link_keys_depend_on_port_and_device_type():
    """8.6.1, 8.6.4: both directions, two ports and the end-to-end pair never share a key."""
    a, s = make_link(SecCfg())
    a2, _ = make_link(SecCfg(), acc_port=4)
    keys = {a.tx[LNK].key[0], s.tx[LNK].key[0], a2.tx[LNK].key[0], a.tx[B].key[0]}
    assert len(keys) == 4


def test_link_integrity_failure_isolates_neighbour():
    """8.6.7: after a tampered collective transaction nothing more is taken from or sent to the neighbour;
    unicast goes on."""
    a, s = make_link(SecCfg())
    w = a.from_acc(inc_req(1))[0]
    assert s.from_wire(replace(w, hdr=replace(w.hdr, vc=1))) == ([], [])
    assert s.rx[LNK].failed and s.stats["auth_fail"] == 1
    assert s.from_wire(a.from_acc(inc_req(2))[0]) == ([], [])
    assert s.from_acc(Txn("wrrsp", f.Rsp(src=1, dst=A, tag=1, rsp_type=1), inc=True)) == []
    uni = a.from_acc(rand_req(random.Random(2), A, B, 100))[0]
    assert s.from_wire(uni) == ([uni], [])


def test_inc_keyroll_at_accelerator():
    """8.7: an accelerator without INC security that receives a KeyRoll for an INC switch drops it and raises an
    error; with INC security on the message is not authentic (wrong device type): an integrity failure."""
    a, _ = make_link(SecCfg(threshold=1))
    roll = [w for w in a.from_acc(inc_req(1)) if w.hdr.tag >= SEC_TAG_BASE]
    assert len(roll) == 1
    plain, _ = make(SecCfg())
    assert plain.from_wire(roll[0]) == ([], []) and plain.stats["inc_err"] == 1 and not plain.stats["auth_fail"]
    other, _ = make_link(SecCfg())
    assert other.from_wire(roll[0]) == ([], []) and other.stats["inc_err"] == 0 and other.rx[LNK].failed
