"""sec_port (RTL UALinkSec engine of accelerator X's port) against the Python model (ualink.sec.engine).

X talks to two peer accelerators B and C, each a model SecPort. Both ways at once:
  * X's accelerator issues requests (a_*); sec_port protects them (t_*); the model peer checks / decrypts
    them, completes them and protects the response, which goes back into sec_port (r_*) and must reach X's
    accelerator (d_*) as the peer sent it;
  * the peers issue requests the same way the other direction; X's accelerator completes them.
The KeyDerive flows run under this traffic in both directions (small threshold), including a master key
swap; the protected wire format is the model's, bit for bit (any difference fails the model's tag check or
the plaintext compare). Variants: enc+auth, auth+PCRC, enc only, and a tampered transaction (integrity
failure: the source is stopped, the other peer goes on).
"""
import os
import random
from collections import deque
from dataclasses import replace

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly

from ualink._gen import UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.sec import fields as f
from ualink.sec.engine import SEC_TAG_BASE, SecCfg, SecPort, Txn

X, XP = 3, 1                       # X: accelerator ID, port number
PEERS = [(7, 2), (9, 0)]           # (ID, port number) of B and C = cfg_peer_id / cfg_peer_port [0], [1]
MK = [bytes(range(32)), bytes(range(32, 64))]
SEED = int(os.environ.get("SEED", "1"))


def bits(s) -> int:
    return int(s.value)


# ---------------------------------------------------------------- UPLI <-> model transactions
def req_upli(r: f.Req) -> int:
    return UpliReq(port_id=0, asi=r.asi, auth_tag=r.auth_tag, src_phys_acc_id=r.src, dst_phys_acc_id=r.dst,
                   tag=r.tag, num_beats=r.num_beats, addr=r.addr, cmd=r.cmd, len=r.len, attr=r.attr,
                   meta_data=r.meta, vc=r.vc, pool=0).pack()


def orig_upli(b: f.Beat) -> int:
    return UpliOrigdata(port_id=0, data=b.data, byte_en=b.byte_en, offset=b.offset, last=b.last, error=b.poison,
                        vc=b.vc, pool=0).pack()


def rd_upli(r: f.Rsp, b: f.Beat) -> int:
    return UpliRdrsp(port_id=0, auth_tag=r.auth_tag, src_phys_acc_id=r.src, dst_phys_acc_id=r.dst, tag=r.tag,
                     num_beats=r.num_beats, data=b.data, status=r.status, offset=b.offset, last=b.last,
                     data_error=b.poison, rsp_type=r.rsp_type, vc=r.vc, pool=0).pack()


def wr_upli(r: f.Rsp) -> int:
    return UpliWrrsp(port_id=0, auth_tag=r.auth_tag, src_phys_acc_id=r.src, dst_phys_acc_id=r.dst, tag=r.tag,
                     status=r.status, rsp_type=r.rsp_type, vc=r.vc, pool=0).pack()


def req_model(v: int) -> f.Req:
    u = UpliReq.unpack(v)
    return f.Req(asi=u.asi, src=u.src_phys_acc_id, dst=u.dst_phys_acc_id, tag=u.tag, num_beats=u.num_beats,
                 addr=u.addr, cmd=u.cmd, len=u.len, attr=u.attr, meta=u.meta_data, vc=u.vc, auth_tag=u.auth_tag)


def orig_model(v: int) -> f.Beat:
    u = UpliOrigdata.unpack(v)
    return f.Beat(data=u.data, byte_en=u.byte_en, offset=u.offset, last=u.last, vc=u.vc, poison=u.error)


def rd_model(beats: list[int]) -> f.Rsp:
    us = [UpliRdrsp.unpack(v) for v in beats]
    u = us[0]
    return f.Rsp(src=u.src_phys_acc_id, dst=u.dst_phys_acc_id, tag=u.tag, num_beats=u.num_beats, status=u.status,
                 vc=u.vc, auth_tag=u.auth_tag, rsp_type=u.rsp_type,
                 beats=[f.Beat(data=b.data, offset=b.offset, last=b.last, poison=b.data_error) for b in us])


def wr_model(v: int) -> f.Rsp:
    u = UpliWrrsp.unpack(v)
    return f.Rsp(src=u.src_phys_acc_id, dst=u.dst_phys_acc_id, tag=u.tag, status=u.status, vc=u.vc,
                 auth_tag=u.auth_tag, rsp_type=u.rsp_type)


def n_req_beats(r: f.Req) -> int:
    return r.num_beats + 1 if f.has_data(r.cmd) else 0


def n_rd_beats(num_beats: int) -> int:
    return num_beats + 1


# ---------------------------------------------------------------- valid / ready drivers
class Src:
    """valid/ready source fed from a deque (ready may depend on valid: sampled once settled)."""

    def __init__(self, dut, name, rng, gap_p):
        self.v, self.r, self.d = getattr(dut, f"{name}_v"), getattr(dut, f"{name}_r"), getattr(dut, name)
        self.rng, self.gap_p, self.q = rng, gap_p, deque()
        self.v.value = 0
        cocotb.start_soon(self._run(dut))

    async def _run(self, dut):
        while True:
            await FallingEdge(dut.clk)
            if not self.q or self.rng.random() < self.gap_p:
                self.v.value = 0
                continue
            self.v.value = 1
            self.d.value = self.q[0]
            await ReadOnly()
            if bits(self.r):
                self.q.popleft()


class Sink:
    def __init__(self, dut, name, rng, ready_p, on_beat):
        self.v, self.r, self.d = getattr(dut, f"{name}_v"), getattr(dut, f"{name}_r"), getattr(dut, name)
        self.rng, self.ready_p, self.on_beat = rng, ready_p, on_beat
        self.r.value = 0
        cocotb.start_soon(self._run(dut))

    async def _run(self, dut):
        while True:
            await FallingEdge(dut.clk)
            self.r.value = int(self.rng.random() < self.ready_p)
            await ReadOnly()
            if bits(self.r) and bits(self.v):
                self.on_beat(bits(self.d))


class Assembler:
    """Collects one direction's UPLI beats (req + orig, rd, wr) into model transactions."""

    def __init__(self, dut, pre, rng, on_txn):
        self.reqs, self.origs, self.rds = deque(), deque(), []
        self.on_txn = on_txn
        Sink(dut, f"{pre}_req", rng, 0.8, lambda v: (self.reqs.append(req_model(v)), self._req()))
        Sink(dut, f"{pre}_orig", rng, 0.8, lambda v: (self.origs.append(orig_model(v)), self._req()))
        Sink(dut, f"{pre}_rd", rng, 0.8, self._rd)
        Sink(dut, f"{pre}_wr", rng, 0.8, lambda v: self.on_txn(Txn("wrrsp", wr_model(v))))

    def _req(self):
        while self.reqs and len(self.origs) >= n_req_beats(self.reqs[0]):
            r = self.reqs.popleft()
            beats = [self.origs.popleft() for _ in range(n_req_beats(r))]
            self.on_txn(Txn("req", r, beats))

    def _rd(self, v):
        self.rds.append(v)
        if len(self.rds) == n_rd_beats(UpliRdrsp.unpack(self.rds[0]).num_beats):
            beats, self.rds = self.rds, []
            self.on_txn(Txn("rdrsp", rd_model(beats)))


class Injector:
    """Pushes model transactions onto one direction's UPLI inputs (req + orig, rd, wr)."""

    def __init__(self, dut, pre, rng, gap_p=0.2):
        self.req, self.orig = Src(dut, f"{pre}_req", rng, gap_p), Src(dut, f"{pre}_orig", rng, gap_p)
        self.rd, self.wr = Src(dut, f"{pre}_rd", rng, gap_p), Src(dut, f"{pre}_wr", rng, gap_p)

    def push(self, t: Txn):
        if t.kind == "req":
            self.req.q.append(req_upli(t.hdr))
            self.orig.q.extend(orig_upli(b) for b in t.beats)
        elif t.kind == "rdrsp":
            self.rd.q.extend(rd_upli(t.hdr, b) for b in t.hdr.beats)
        else:
            self.wr.q.append(wr_upli(t.hdr))

    def idle(self) -> bool:
        return not (self.req.q or self.orig.q or self.rd.q or self.wr.q)


# ---------------------------------------------------------------- traffic
def rand_req(rng, src, dst, tag):
    cmd = rng.choice([0x03, 0x28, 0x29, 0x32])          # Read, Write, WriteFull, AtomicNR
    nb = rng.randrange(4) if cmd in (0x28, 0x29) else 0
    vc = rng.randrange(4)
    r = f.Req(asi=rng.randrange(4), src=src, dst=dst, tag=tag, num_beats=nb, addr=rng.getrandbits(55) << 2,
              cmd=cmd, len=rng.randrange(64), attr=rng.randrange(256), meta=rng.randrange(256), vc=vc)
    beats = []
    if f.has_data(cmd):
        for i in range(nb + 1):
            beats.append(f.Beat(data=rng.getrandbits(512), byte_en=rng.getrandbits(64), offset=i,
                                last=int(i == nb), vc=vc, poison=int(rng.random() < 0.05)))
    return Txn("req", r, beats)


def response_to(rng, r: f.Req) -> Txn:
    if r.cmd == 0x03:
        nb = rng.randrange(4)
        beats = [f.Beat(data=rng.getrandbits(512), offset=i, last=int(i == nb)) for i in range(nb + 1)]
        return Txn("rdrsp", f.Rsp(src=r.dst, dst=r.src, tag=r.tag, num_beats=nb, status=0, vc=rng.randrange(4),
                                  beats=beats))
    return Txn("wrrsp", f.Rsp(src=r.dst, dst=r.src, tag=r.tag, status=rng.choice([0, 0, 2]), vc=rng.randrange(4)))


def expect(t: Txn) -> Txn:
    """What the far accelerator must see: the original, poisoned beats zeroed (8.5.5)."""
    if t.kind == "req":
        return Txn("req", replace(t.hdr, auth_tag=0),
                   [replace(b, data=0) if b.poison else b for b in t.beats])
    return Txn(t.kind, replace(t.hdr, auth_tag=0))


def key(t: Txn):
    """(originator, tag, kind) of a transaction: requests by their source, responses by their destination."""
    return (t.hdr.src, t.hdr.tag, "req") if t.kind == "req" else (t.hdr.dst, t.hdr.tag, "rsp")


async def run(dut, cfg: SecCfg, n: int, swap_at: int | None = None, tamper_at: int | None = None):
    rng = random.Random(SEED)
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    dut.rst_n.value = 0
    dut.en.value = 0
    dut.start.value = 0
    dut.swap_req.value = 0
    for s in ("cfg_inc_en", "cfg_inc_id", "cfg_inc_port", "cfg_inc_master", "a_rd_inc", "a_wr_inc"):
        getattr(dut, s).value = 0
    dut.cfg_swap_delay.value = 0
    dut.cfg_swap_timeout.value = 0
    dut.cfg_enc.value = int(cfg.enc)
    dut.cfg_auth.value = int(cfg.auth)
    dut.cfg_pcrc.value = int(cfg.pcrc)
    dut.cfg_threshold.value = cfg.threshold
    dut.cfg_acc_id.value = X
    dut.cfg_port_num.value = XP
    dut.cfg_peer_en.value = 0b11
    dut.cfg_peer_id.value = PEERS[0][0] | (PEERS[1][0] << 10)
    dut.cfg_peer_port.value = PEERS[0][1] | (PEERS[1][1] << 10)
    dut.cfg_master.value = int.from_bytes(MK[0], "big") | (int.from_bytes(MK[1], "big") << 256)

    peers = {pid: SecPort(pid, pport, [X], MK, cfg) for pid, pport in PEERS}
    for p in peers.values():
        p.enable({X: XP})
    inj = Injector(dut, "r", rng)                      # protected, into X's port
    x_acc = Injector(dut, "a", rng)                    # X's accelerator
    expected: dict = {}                                # key -> expected plaintext at the far accelerator
    seen = {"x": 0, "peer": 0}
    stats = {"wire_ct": 0}
    stopped: set[int] = set()

    def from_x_wire(t: Txn):                           # sec_port output -> model peer
        p = peers[t.hdr.dst]
        if t.kind == "req" and t.hdr.tag < SEC_TAG_BASE and cfg.enc and t.beats:
            sent = expected[key(t)]
            if any(b.data != s.data for b, s in zip(t.beats, sent.beats) if not s.poison):
                stats["wire_ct"] += 1
        to_acc, to_wire = p.from_wire(t)
        for w in to_wire:
            inj.push(w)
        for a in to_acc:
            exp = expected.pop(key(a))
            assert a == exp, f"peer {t.hdr.dst} got\n  {a}\nexpected\n  {exp}"
            seen["peer"] += 1
            if a.kind == "req":                        # the peer completes X's request
                rsp = response_to(rng, a.hdr)
                expected[key(rsp)] = expect(rsp)
                for w in p.from_acc(rsp):
                    inj.push(w)

    def to_x_acc(t: Txn):                              # sec_port output -> X's accelerator
        exp = expected.pop(key(t))
        assert t == exp, f"X got\n  {t}\nexpected\n  {exp}"
        seen["x"] += 1
        if t.kind == "req":                            # X completes the peer's request
            rsp = response_to(rng, t.hdr)
            expected[key(rsp)] = expect(rsp)
            x_acc.push(rsp)

    Assembler(dut, "t", rng, from_x_wire)
    Assembler(dut, "d", rng, to_x_acc)

    await ClockCycles(dut.clk, 3)
    dut.rst_n.value = 1
    dut.en.value = 1
    await FallingEdge(dut.clk)
    dut.start.value = 1
    await FallingEdge(dut.clk)
    dut.start.value = 0
    for _ in range(5000):
        await FallingEdge(dut.clk)
        if bits(dut.ready):
            break
    assert bits(dut.ready), "initial key derivation did not finish"

    tags = {X: 0, PEERS[0][0]: 0, PEERS[1][0]: 0}
    x_to_c: set[int] = set()
    issued = 0
    for cyc in range(400_000):
        await FallingEdge(dut.clk)
        if tamper_at is None and bits(dut.st_auth_fail):
            raise AssertionError(f"cycle {cyc}: RTL integrity failure; rx_stage {bits(dut.rx_stage):#x} "
                                 f"rx_nxt_swap {bits(dut.rx_nxt_swap):#x} rx_ctr {bits(dut.rx_ctr):#x}; models rx "
                                 f"{ {pid: [(d.stage, d.ctr) for d in p.rx.values()] for pid, p in peers.items()} } tx "
                                 f"{ {pid: [(d.stage, d.ctr) for d in p.tx.values()] for pid, p in peers.items()} }")
        live = sum(1 for k in expected if not (stopped and k[0] == X and k[2] == "rsp" and k[1] in x_to_c))
        if issued < n and live < 24 and rng.random() < 0.3:
            issued += 1
            if rng.random() < 0.5:                     # X -> a peer
                dst = rng.choice(PEERS)[0]
                t = rand_req(rng, X, dst, tags[X])
                if dst == PEERS[1][0]:
                    x_to_c.add(t.hdr.tag)
                tags[X] += 1
                expected[key(t)] = expect(t)
                x_acc.push(t)
            else:                                      # a peer -> X
                src = rng.choice(PEERS)[0]
                if src in stopped:
                    continue
                t = rand_req(rng, src, X, tags[src])
                tags[src] += 1
                prot = peers[src].from_acc(t)
                if tamper_at is not None and issued >= tamper_at and src == PEERS[1][0] and not stopped:
                    stopped.add(src)                   # flip a bit of the protected request: X must reject it
                    bad = prot[0]
                    bad.hdr = replace(bad.hdr, addr=bad.hdr.addr ^ (1 << 30))
                    dut._log.info("tampered request tag %d from %d", t.hdr.tag, src)
                else:
                    expected[key(t)] = expect(t)
                for w in prot:
                    inj.push(w)
            if swap_at is not None and issued == swap_at:
                dut._log.info("master key swap at transaction %d", issued)
                for p in peers.values():
                    p.request_swap()
                dut.swap_req.value = 1
                await FallingEdge(dut.clk)
                dut.swap_req.value = 0
        if issued >= n and not expected and inj.idle() and x_acc.idle():
            break
        if tamper_at is not None and stopped and issued >= n and inj.idle() and x_acc.idle():
            # C's responses to X are dropped once C is stopped: wait for everything else only
            if all(k[0] == X and k[2] == "rsp" and k[1] in x_to_c for k in expected):
                break
    else:
        dbg = {n: hex(bits(getattr(dut, n))) for n in ("ri_s_q", "ti_s_q", "rx_stage", "tx_stage", "rx_nxt_v", "tx_nxt_v",
                                                      "rx_nxt_swap", "tx_nxt_swap", "jf", "kj_v_q", "swap_pend",
                                                      "r_req_v", "r_req_r", "rq_ok", "ra_sel")}
        mdl = {pid: ({k: (d.stage, d.epoch, d.ctr, len(d.held)) for k, d in p.rx.items()},
                     {k: (d.stage, d.epoch, d.ctr, d.used) for k, d in p.tx.items()}) for pid, p in peers.items()}
        dut._log.info("RTL %s", dbg)
        dut._log.info("models rx/tx %s; injector queues %s; seen %s", mdl,
                      [len(x.q) for x in (inj.req, inj.orig, inj.rd, inj.wr)], seen)
        dut._log.info("X ctr tx %s rx %s", hex(bits(dut.tx_ctr)), hex(bits(dut.rx_ctr)))
        raise AssertionError(f"traffic did not finish: {len(expected)} outstanding, e.g. {list(expected)[:4]}")

    for _ in range(200):
        await FallingEdge(dut.clk)
    rolls = {pid: p.stats["rolls"] for pid, p in peers.items()}
    dut._log.info("%d transactions in %d cycles; X->peers %d, peers->X %d; flows: X %d, peers %s; swaps X %d; "
                  "encrypted on the wire %d", issued, cyc, seen["peer"], seen["x"], bits(dut.st_rolls), rolls,
                  bits(dut.st_swaps), stats["wire_ct"])
    for pid, p in peers.items():
        assert p.stats["auth_fail"] == 0, f"model peer {pid}: integrity failures {p.events}"
    if tamper_at is None:
        assert bits(dut.st_auth_fail) == 0 and bits(dut.st_failed) == 0
        assert bits(dut.st_rolls) >= 2 and all(r >= 2 for r in rolls.values()), "too few KeyDerive flows"
    else:
        assert bits(dut.st_auth_fail) == 1 and bits(dut.st_failed) == 0b10, "C must be stopped, B not"
    if swap_at is not None:
        assert bits(dut.st_swaps) == 1 and all(p.stats["swaps"] == 1 for p in peers.values())
    if cfg.enc:
        assert stats["wire_ct"] > 0
    assert bits(dut.st_err) == 0


async def enc_auth(dut):
    """Encryption + authentication, key rolls in both directions, a master key swap."""
    await run(dut, SecCfg(enc=True, auth=True, threshold=7), n=500, swap_at=250)


async def auth_pcrc(dut):
    """Authentication only, with PCRC."""
    await run(dut, SecCfg(enc=False, auth=True, pcrc=True, threshold=9), n=250)


async def enc_only(dut):
    """Encryption without authentication."""
    await run(dut, SecCfg(enc=True, auth=False, threshold=9), n=250)


async def tamper(dut):
    """A modified request from C: integrity failure, C stopped, B goes on."""
    await run(dut, SecCfg(enc=True, auth=True, threshold=11), n=200, tamper_at=60)


# ---------------------------------------------------------------------- pyuvm tests
from ualink_vip.block import BlockTest  # noqa: E402


@pyuvm.test()
class EncAuthTest(BlockTest):
    BODY = staticmethod(enc_auth)


@pyuvm.test()
class AuthPcrcTest(BlockTest):
    BODY = staticmethod(auth_pcrc)


@pyuvm.test()
class EncOnlyTest(BlockTest):
    BODY = staticmethod(enc_only)


@pyuvm.test()
class TamperTest(BlockTest):
    BODY = staticmethod(tamper)
