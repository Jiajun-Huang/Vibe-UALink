"""INC security (CS 8.6): sec_port as an accelerator port and as a switch port, against the Python model.

X is an accelerator, B another one protected end to end with X, S the switch between them.

  ROLE=acc     DUT = X's port; S's port and B are models:       X acc <a/d> DUT <t/r> [S port] <-> [B]
  ROLE=switch  DUT = S's port towards X; X and B are models:    S core <a/d> DUT <t/r> [X port]

Both ways at once: unicast X <-> B under the accelerators' keys, and collective traffic X <-> S under the INC
keys, with small thresholds (KeyDerive flows of both kinds) and one master key swap. Collective Requests name
IDs that are also accelerator IDs (GroupID = B's ID, replicas with SrcPhysAccID = B), so only ReqCmd /
RspTypeInfo / tags can tell the traffic apart (8.6.5).

Checked: every transaction arrives as it was sent; collective data is not in clear on the link; a switch port
hands unicast on bit for bit as it came, protected (8.6 "shall bypass the crypto engine"); after a tampered
collective the neighbour is isolated in both directions while unicast goes on (8.6.7); a KeyRoll with INC
KeyRoll set is dropped by an accelerator with an error (8.7).
"""
import os
import random

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly
from dataclasses import replace

from blk_sec_port import (MK, X, XP, Assembler, Injector, Src, bits, expect, rand_req, rd_upli, response_to, wr_upli)
from ualink.sec import fields as f
from ualink.sec.engine import ATTR_INC, SEC_TAG_BASE, IncLink, SecCfg, SecPort, Txn
from ualink_vip.block import BlockTest

ROLE = os.environ.get("ROLE", "acc")
SEED = int(os.environ.get("SEED", "1"))
B, BP = 7, 2                       # accelerator B: ID, port
S, SP = 7, 5                       # the switch: its ID may equal an accelerator's (8.6.1.1); port
INC_MK = [bytes(range(64, 96)), bytes(range(96, 128))]
FROM_X = (0x04, 0x26, 0x27, 0x33, 0x20)          # ReadReduce, Write[Full]Multicast, AtomicNRMulticast, BlockCollInvoke
FROM_S = (0x04, 0x26, 0x27, 0x33, 0x05, 0x23)    # their replicas, BlockRead, BlockWriteFull


class TaggedSrc(Src):
    """A Response source that also drives the switch port's "from an INC engine" pin."""

    def __init__(self, dut, name, rng, gap_p):
        self.inc = getattr(dut, f"{name}_inc")
        self.inc.value = 0
        super().__init__(dut, name, rng, gap_p)

    async def _run(self, dut):
        while True:
            await FallingEdge(dut.clk)
            if not self.q or self.rng.random() < self.gap_p:
                self.v.value = 0
                continue
            v, inc = self.q[0]
            self.v.value, self.d.value, self.inc.value = 1, v, int(inc)
            await ReadOnly()
            if bits(self.r):
                self.q.popleft()


class CoreInjector(Injector):
    def __init__(self, dut, pre, rng, gap_p=0.2):
        self.req, self.orig = Src(dut, f"{pre}_req", rng, gap_p), Src(dut, f"{pre}_orig", rng, gap_p)
        self.rd, self.wr = TaggedSrc(dut, f"{pre}_rd", rng, gap_p), TaggedSrc(dut, f"{pre}_wr", rng, gap_p)

    def push(self, t: Txn):
        if t.kind == "rdrsp":
            self.rd.q.extend((rd_upli(t.hdr, b), t.inc) for b in t.hdr.beats)
        elif t.kind == "wrrsp":
            self.wr.q.append((wr_upli(t.hdr), t.inc))
        else:
            super().push(t)


def inc_req(rng, cmds, src, dst, tag):
    t = rand_req(rng, src, dst, tag)
    cmd = rng.choice(cmds)
    nb = rng.randrange(4) if cmd in (0x26, 0x27) else 3 if cmd == 0x23 else 0
    vc = t.hdr.vc
    beats = [f.Beat(data=rng.getrandbits(512), byte_en=rng.getrandbits(64), offset=i, last=int(i == nb), vc=vc)
             for i in range(nb + 1)] if f.has_data(cmd) else []
    return Txn("req", replace(t.hdr, cmd=cmd, num_beats=nb), beats)


def inc_response(rng, r: f.Req, rsp_type: int) -> Txn:
    t = response_to(rng, replace(r, cmd=0x03 if r.cmd in (0x04, 0x05) else 0x28))
    t.hdr.rsp_type = rsp_type
    return t


def same(a: Txn, b: Txn) -> bool:
    return a == b


class ClearLink:
    """The switch port with INC security off: everything passes as it is."""
    stats = {"auth_fail": 0, "rolls": 2, "swaps": 1}
    events: list = []

    def from_acc(self, t):
        return [t]

    def from_wire(self, t):
        return [t], []

    def request_swap(self):
        pass


async def run(dut, cfg: SecCfg, n: int, swap_at=None, tamper_at=None, bad_keyroll_at=None, inc_en=True):
    rng = random.Random(SEED * 1000 + n)
    acc = ROLE == "acc"
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    me, my_port = (X, XP) if acc else (S, SP)
    nb_id, nb_port = (S, SP) if acc else (X, XP)
    zero = ("en", "start", "swap_req", "cfg_swap_delay", "cfg_swap_timeout", "cfg_peer_en", "cfg_peer_id",
            "cfg_peer_port", "cfg_master", "a_rd_inc", "a_wr_inc")
    for s in zero:
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    dut.cfg_enc.value, dut.cfg_auth.value, dut.cfg_pcrc.value = int(cfg.enc), int(cfg.auth), int(cfg.pcrc)
    dut.cfg_threshold.value = cfg.threshold
    dut.cfg_acc_id.value, dut.cfg_port_num.value = me, my_port
    if acc:
        dut.cfg_peer_en.value, dut.cfg_peer_id.value, dut.cfg_peer_port.value = 0b01, B, BP
        dut.cfg_master.value = int.from_bytes(MK[1], "big") << 256 | int.from_bytes(MK[0], "big")
    dut.cfg_inc_en.value = int(inc_en)
    dut.cfg_inc_id.value, dut.cfg_inc_port.value = nb_id, nb_port
    dut.cfg_inc_master.value = int.from_bytes(INC_MK[1], "big") << 256 | int.from_bytes(INC_MK[0], "big")

    b = SecPort(B, BP, [X], MK, cfg)
    b.enable({X: XP})
    if not inc_en:
        nbr = ClearLink()
    elif acc:
        nbr = SecPort(S, SP, [], [], cfg, link=IncLink(X, XP, INC_MK, switch=True))
        nbr.enable({})
    else:
        nbr = SecPort(X, XP, [B], MK, cfg, link=IncLink(S, SP, INC_MK))
        nbr.enable({B: BP})
    models = (b, nbr)

    r_inj, a_inj = Injector(dut, "r", rng), CoreInjector(dut, "a", rng)
    want = {}                      # (receiver, class, tag, kind) -> transaction, in clear
    n_seen = {"uni": 0, "inc": 0}
    wire = {"inc_ct": 0, "bypass": 0}
    passing: list[Txn] = []        # ROLE=switch: unicast on its way through the DUT, X -> core
    st = {"failed": False, "after": 0}

    def cls(t: Txn) -> str:
        """The test's own bookkeeping: unicast tags are below 0x300, collective ones above."""
        return "uni" if t.hdr.tag < 0x300 else "inc"

    def post(rcv: str, t: Txn):
        k = (rcv, cls(t), t.hdr.tag, t.kind == "req")
        assert k not in want, k
        want[k] = expect(t)

    def arrive(rcv: str, t: Txn):
        k = (rcv, cls(t), t.hdr.tag, t.kind == "req")
        if st["failed"] and k[1] == "inc":
            return                 # was already past the check when the neighbour was isolated
        assert k in want, f"{rcv} got an unexpected {t}"
        exp = want.pop(k)
        assert same(t, exp), f"{rcv} got\n  {t}\nexpected\n  {exp}"
        n_seen[cls(t)] += 1

    # ---- the three parties: X's accelerator, S's INC engine, B
    def to_link(ts):               # models -> DUT, over the link
        for t in ts:
            r_inj.push(t)

    def x_send(t: Txn):
        if acc:
            a_inj.push(t)
        else:
            out = nbr.from_acc(t)
            passing.extend(o for o in out if is_e2e(o))
            to_link(out)

    def is_e2e(t: Txn) -> bool:    # unicast X <-> B, the accelerators' own KeyDerive messages included
        if t.kind == "req":
            return t.hdr.cmd not in f.INC_CMDS and not (t.hdr.cmd == f.WRITE_MSG and 0x7C1 <= t.hdr.tag <= 0x7C3)
        return t.hdr.rsp_type == 0 and not 0x7C1 <= t.hdr.tag <= 0x7C3 and cls(t) == "uni" or 0x7FD <= t.hdr.tag

    def core_send(t: Txn, engine: bool):      # S's core -> X
        t.inc = engine
        if acc:
            to_link(nbr.from_acc(t))
        else:
            a_inj.push(t)

    def b_out(ts):
        for t in ts:
            core_send(t, False)

    def b_send(t: Txn):
        b_out(b.from_acc(t))

    def b_in(t: Txn):              # S's core delivers a protected unicast transaction to B
        to_acc, to_wire = b.from_wire(t)
        b_out(to_wire)
        for u in to_acc:
            arrive("B", u)
            if u.kind == "req":
                rsp = response_to(rng, u.hdr)
                post("X", rsp)
                b_send(rsp)

    def core_in(t: Txn):           # a transaction from X in S's core
        if is_e2e(t):
            b_in(t)
            return
        arrive("S", t)
        if t.kind == "req":
            rsp = inc_response(rng, t.hdr, 0 if t.hdr.cmd == 0x20 else 2)      # as sw_bc / sw_inc answer
            if not st["failed"]:
                post("X", rsp)
            core_send(rsp, True)

    def x_in(t: Txn):              # X's accelerator receives
        arrive("X", t)
        if t.kind == "req":
            if cls(t) == "inc":
                rsp = inc_response(rng, t.hdr, 3 if t.hdr.cmd in (0x05, 0x23) else 2)
                if not st["failed"]:
                    post("S", rsp)
            else:
                rsp = response_to(rng, t.hdr)
                post("B", rsp)
            x_send(rsp)

    # ---- the DUT's outputs
    def on_t(t: Txn):
        if not is_e2e(t):
            assert st["after"] <= 0, f"8.6.7: sent to an isolated neighbour: {t}"
            k = ("S" if acc else "X", cls(t), t.hdr.tag, t.kind == "req")
            if t.hdr.tag < SEC_TAG_BASE and k in want and cfg.enc and inc_en:
                a_, b_ = (t.beats, want[k].beats) if t.kind == "req" else (t.hdr.beats, want[k].hdr.beats)
                assert all(p.data != q.data for p, q in zip(a_, b_) if not q.poison), "collective data in clear"
                wire["inc_ct"] += len(a_)
        to_acc, to_wire = nbr.from_wire(t)
        to_link(to_wire)
        if not acc:
            passing.extend(o for o in to_wire if is_e2e(o))
        for u in to_acc:
            (core_in if acc else x_in)(u)

    def on_d(t: Txn):
        if acc:
            x_in(t)
            return
        if is_e2e(t):              # bypass: exactly what X put on the link, tag included
            i = next((i for i, p in enumerate(passing) if p.kind == t.kind), None)
            assert i is not None and same(passing[i], t), f"8.6: unicast changed in the switch port\n {t}"
            passing.pop(i)
            wire["bypass"] += 1
        core_in(t)

    Assembler(dut, "t", rng, on_t)
    Assembler(dut, "d", rng, on_d)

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

    tag = {"XB": 0, "BX": 0x100, "XS": 0x300, "SX": 0x500}
    base = dict(tag)
    issued = quiet = 0
    for cyc in range(200_000):
        await FallingEdge(dut.clk)
        if st["failed"]:
            st["after"] += 1
        elif bits(dut.st_inc_failed):
            assert tamper_at is not None and issued >= tamper_at, "integrity failure on the link"
            st["failed"] = True
            st["after"] = -60                      # what left the DUT's queues before the failure
            st["uni"] = n_seen["uni"]
            for k in [k for k in want if k[1] == "inc"]:
                del want[k]
        if issued < n and len(want) < 20 and rng.random() < 0.3:
            issued += 1
            who = rng.choice(("XB", "BX", "XS", "SX"))
            tg = base[who] + (tag[who] - base[who]) % 0x100
            tag[who] += 1
            if st["failed"] and who in ("XS", "SX"):
                if (who == "XS") == acc:           # the DUT's side keeps trying: nothing may come out (on_t)
                    (x_send if acc else lambda t: core_send(t, True))(
                        inc_req(rng, FROM_X if acc else FROM_S, X, 9, tg))
            elif who == "XB":
                t = rand_req(rng, X, B, tg)
                post("B", t)
                x_send(t)
            elif who == "BX":
                t = rand_req(rng, B, X, tg)
                post("X", t)
                b_send(t)
            elif who == "XS":
                t = inc_req(rng, FROM_X, X, B, tg)            # GroupID = B's ID
                post("S", t)
                x_send(t)
            else:
                t = inc_req(rng, FROM_S, B, X, tg)            # a replica for a Requester B
                post("X", t)
                core_send(t, True)
            if swap_at is not None and issued == swap_at:
                for m in models:
                    m.request_swap()
                dut.swap_req.value = 1
                await FallingEdge(dut.clk)
                dut.swap_req.value = 0
            if bad_keyroll_at is not None and issued == bad_keyroll_at:
                r = f.Req(src=B, dst=X, tag=0x2F0, cmd=f.WRITE_MSG, meta=1, attr=ATTR_INC)
                b_send(Txn("req", r, [f.Beat(byte_en=(1 << 64) - 1, last=1)]))
            if tamper_at is not None and issued == tamper_at:
                # a collective Request with one address bit flipped on the link: the DUT must reject it
                src = X if not acc else B
                t = inc_req(rng, (0x26,), src, 9 if not acc else X, 0x6F0)
                out = nbr.from_acc(Txn("req", t.hdr, t.beats))
                out[0].hdr = replace(out[0].hdr, addr=out[0].hdr.addr ^ (1 << 30))
                to_link(out)
        idle = r_inj.idle() and a_inj.idle() and not want
        quiet = quiet + 1 if issued >= n and idle else 0
        if quiet > 300:
            break
    else:
        dbg = {k: hex(bits(getattr(dut, k))) for k in ("ri_s_q", "ti_s_q", "rx_stage", "tx_stage", "jf", "rx_failed")}
        raise AssertionError(f"traffic did not finish: {dbg}, {len(want)} outstanding, e.g. {list(want)[:4]}")

    dut._log.info("%s: %d issued in %d cycles, seen %s, wire %s, flows %d, swaps %d", ROLE, issued, cyc, n_seen, wire,
                  bits(dut.st_rolls), bits(dut.st_swaps))
    err = bits(dut.st_err)
    if tamper_at is None:
        assert bits(dut.st_auth_fail) == 0 and all(m.stats["auth_fail"] == 0 for m in models), \
            [m.events for m in models]
        assert bits(dut.st_rolls) >= (4 if acc and inc_en else 2) and (wire["inc_ct"] > 20 or not inc_en), "too few flows or collectives"
        assert min(m.stats["rolls"] for m in models) >= 2
        assert acc or wire["bypass"] > 20
        assert swap_at is None or (bits(dut.st_swaps) == 1 and all(m.stats["swaps"] == 1 for m in models))
    else:
        assert st["failed"] and bits(dut.st_auth_fail) == 1 and bits(dut.st_failed) == 0
        assert n_seen["uni"] > st["uni"] + 20, "8.6.7: unicast must go on"
    assert err == (0b100 if bad_keyroll_at is not None else 0), f"st_err {err:#b}"
    if bad_keyroll_at is not None:
        assert ("X", "uni", 0x2F0, True) not in want


@pyuvm.test()
class SecIncTest(BlockTest):
    """Mixed unicast and collective traffic, KeyDerive flows, a master key swap; enc + auth + PCRC."""
    BODY = staticmethod(lambda dut: run(dut, SecCfg(True, True, True, threshold=8), 400, swap_at=150))


@pyuvm.test()
class SecIncTamperTest(BlockTest):
    """8.6.7: the DUT finds a tampered collective: neighbour isolated, unicast unaffected."""
    BODY = staticmethod(lambda dut: run(dut, SecCfg(threshold=16), 300, tamper_at=100))


@pyuvm.test(skip=ROLE != "acc")
class SecIncOffTest(BlockTest):
    """INC security is optional (8.6.2): with it off, collectives pass in clear next to protected unicast."""
    BODY = staticmethod(lambda dut: run(dut, SecCfg(threshold=8), 200, inc_en=False))


@pyuvm.test(skip=ROLE != "acc")
class SecIncKeyRollTest(BlockTest):
    """8.7: an accelerator drops a KeyRoll that carries INC KeyRoll = 1 and flags it."""
    BODY = staticmethod(lambda dut: run(dut, SecCfg(threshold=16), 120, bad_keyroll_at=50))
