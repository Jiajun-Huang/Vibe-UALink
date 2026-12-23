"""Random UPLI credit configurations (CS 2.5 - 2.8): 1 to 4 VCs, pool only, VC only, mixed.

The peer's credits are random per channel, per port and per VC: port 0 may get pool credits only while port 1
gets VC credits only. A configuration is legal when every VC in use can reach the credits of its largest
transfer (CS 2.6: a write needs the credits of all its beats before it starts).

OutReqRandTest  upli_out_req (station -> Completer): Req and OrigData
OutRspRandTest  upli_out_rsp (station -> Originator): RdRsp and WrRsp
InChanRandTest  upli_in_chan (accelerator -> station) with random POOL_BUFS / VC_BUFS / NUM_VC (parameters)

Checked: no beat without a credit of its class, port of the TDM phase, first OrigData beat with its Req and
the rest in the port's next slots, content and order per port, and that all traffic gets through.
"""
import os
import random
from collections import Counter, deque

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly

from ualink._gen import ReqCmd, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.upli.credit import POOL, parse_sv_bufs
from ualink_vip.block import BlockTest
from ualink_vip.tlflit.stim import ALL_BE, bits
from ualink_vip.upli.credit import decode, encode

SEED = int(os.environ.get("SEED", "1"))
NP = int(os.environ.get("NUM_PORTS", "4"))
N = int(os.environ.get("N_ITEMS", "150"))                  # transfers per port and channel
KINDS = ("pool", "vc", "mixed", "thin")


def port_credits(rng, vcs, need):
    """[VC0..VC3, pool] credits of one port and channel, enough for a transfer of `need` beats on each VC."""
    kind = os.environ.get("CREDIT_KIND") or rng.choice(KINDS)
    out = [0] * 5
    if kind != "vc":
        out[POOL] = rng.choice([need, need + 1, 3 * need])
    if kind == "mixed":                                    # neither class alone is enough when need > 1
        out[POOL] = rng.randint(1, need)
    for v in vcs:
        if kind == "vc":
            out[v] = rng.choice([need, need + 3])
        elif kind == "mixed":
            out[v] = max(0, need - out[POOL]) + rng.randint(0, 2)
        elif kind == "thin":
            out[v] = rng.randint(0, max(1, need - 1))
    return kind, out


class Peer:
    """Receiver of one channel, credits per port and VC. The initial release starts at a random time per port."""

    def __init__(self, rng, cap, delay):
        self.rng, self.cap, self.delay, self.c = rng, cap, delay, 0
        self.free = [Counter() for _ in range(4)]          # to return now
        self.later = [[] for _ in range(4)]                # (cycle, class)
        self.held = [[0] * 5 for _ in range(4)]            # credits the RTL holds
        self.start = [rng.randint(0, 20) for _ in range(4)]
        self.done = [False] * 4
        self.empty = Counter()
        for p in range(NP):
            self.free[p] = Counter({c: n for c, n in enumerate(cap[p]) if n})

    def beat(self, p, cls, what):
        assert self.held[p][cls] > 0, f"{what}: port {p} has no credit of class {cls}, holds {self.held[p]}"
        self.held[p][cls] -= 1
        if self.held[p][cls] == 0:
            self.empty[(p, cls)] += 1
        self.later[p].append((self.c + self.rng.randint(*self.delay), cls))

    def drive(self):
        groups = {}
        for p in range(NP):
            for e in [e for e in self.later[p] if e[0] <= self.c]:
                self.later[p].remove(e)
                self.free[p][e[1]] += 1
            ready = [c for c, n in self.free[p].items() if n]
            if self.c >= self.start[p] and ready:
                cls = self.rng.choice(ready)
                n = self.rng.randint(1, min(4, self.free[p][cls]))
                self.free[p][cls] -= n
                self.held[p][cls] += n
                groups[p] = (cls, n)
            elif self.c > self.start[p] and not self.done[p]:
                self.done[p] = True
        self.c += 1
        return encode(self.done, groups)

    def all_back(self):
        return all(self.held[p] == self.cap[p] for p in range(NP))


async def reset(dut, zero):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in zero:
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


def vec(items, width):
    """Per-port packed array from {port: value}."""
    return sum(v << (width * p) for p, v in items.items())


def setup(rng, chans, dut):
    vcs = [sorted(rng.sample(range(4), rng.randint(1, 4))) for _ in range(NP)]
    peers, log = {}, []
    for ch, need in chans.items():
        kc = [port_credits(rng, vcs[p], need) for p in range(NP)]
        peers[ch] = Peer(rng, [c for _, c in kc], rng.choice([(0, 3), (5, 40)]))
        log += [f"{ch}{p} {k} {c}" for p, (k, c) in enumerate(kc)]
    dut._log.info(f"SEED {SEED} NUM_PORTS {NP} VCs per port {vcs}; credits [VC0-3, pool]: " + "; ".join(log))
    return vcs, peers


class Feed:
    """valid / ready source for a per-port array input."""

    def __init__(self, dut, name, queues, rng, gap):
        self.v, self.r = getattr(dut, f"in_{name}_valid"), getattr(dut, f"in_{name}_ready")
        self.d, self.q, self.rng, self.gap = getattr(dut, f"in_{name}"), queues, rng, gap
        self.w = len(self.d) // NP
        self.on = [False] * NP

    def drive(self):
        for p in range(NP):
            self.on[p] = bool(self.q[p]) and (self.on[p] or self.rng.random() >= self.gap)
        self.v.value = vec({p: int(self.on[p]) for p in range(NP)}, 1)
        self.d.value = vec({p: self.q[p][0] for p in range(NP) if self.on[p]}, self.w)

    def take(self):
        r = bits(self.r)
        for p in range(NP):
            if self.on[p] and (r >> p) & 1:
                self.q[p].popleft()
                self.on[p] = False


async def out_req(dut, chk):
    rng = random.Random(SEED * 31 + 7)
    vcs, peers = setup(rng, {"req": 1, "orig": 4}, dut)
    await reset(dut, ("beat_en", "phase", "in_req_valid", "in_orig_valid", "cr_req", "cr_orig"))
    hdrs, beats = [], []
    for p in range(NP):
        hs, bs = [], []
        for i in range(N):
            vc = rng.choice(vcs[p])
            cmd = rng.choice([ReqCmd.READ, ReqCmd.WRITE, ReqCmd.WRITE_FULL])
            nb = rng.randint(1, 4)
            hs.append(UpliReq(port_id=0, asi=0, auth_tag=0, src_phys_acc_id=1, dst_phys_acc_id=2, tag=i,
                              num_beats=nb - 1, addr=rng.getrandbits(40) << 8, cmd=int(cmd), len=16 * nb - 1, attr=0,
                              meta_data=0, vc=vc, pool=0))
            if cmd != ReqCmd.READ:
                bs += [UpliOrigdata(port_id=0, data=rng.getrandbits(512), byte_en=ALL_BE, offset=j, last=int(j == nb - 1),
                                    error=0, vc=vc, pool=0) for j in range(nb)]
        hdrs.append(hs)
        beats.append(bs)
    feeds = [Feed(dut, "req", [deque(h.pack() for h in q) for q in hdrs], rng, 0.1),
             Feed(dut, "orig", [deque(b.pack() for b in q) for q in beats], rng, 0.1)]
    seen_h, seen_b, rem = [0] * NP, [0] * NP, [0] * NP
    last = cyc = 0
    while seen_h != [N] * NP or any(rem) or not all(p.all_back() for p in peers.values()):
        await FallingEdge(dut.clk)
        cyc += 1
        ph = cyc % NP
        dut.beat_en.value, dut.phase.value = 1, ph
        dut.cr_req.value, dut.cr_orig.value = peers["req"].drive(), peers["orig"].drive()
        for f in feeds:
            f.drive()
        await ReadOnly()
        for f in feeds:
            f.take()
        rv, ov = bits(dut.req_vld), bits(dut.orig_vld)
        if rv:
            r = UpliReq.unpack(bits(dut.req))
            assert r.port_id == ph, "Req outside the port's TDM slot"
            peers["req"].beat(ph, POOL if r.pool else r.vc, "Req")
            e = hdrs[ph][seen_h[ph]]
            e.port_id, e.pool = ph, r.pool
            assert r.pack() == e.pack(), f"port {ph} request {seen_h[ph]} changed or out of order"
            seen_h[ph] += 1
            if r.cmd != ReqCmd.READ:
                assert rem[ph] == 0, "write started inside another write's data (CS 2.7.8)"
                assert ov, "first OrigData beat not with its request (CS 2.7.8)"
                rem[ph] = r.num_beats + 1
            last = cyc
        if rem[ph]:
            assert ov, f"port {ph}: OrigData beats not contiguous (CS 2.7.8)"
        if ov:
            b = UpliOrigdata.unpack(bits(dut.orig))
            assert rem[ph] and b.port_id == ph, "OrigData beat without a request"
            peers["orig"].beat(ph, POOL if b.pool else b.vc, "OrigData")
            e = beats[ph][seen_b[ph]]
            e.port_id, e.pool = ph, b.pool
            assert b.pack() == e.pack(), f"port {ph} OrigData beat {seen_b[ph]} changed or out of order"
            seen_b[ph] += 1
            rem[ph] -= 1
        assert cyc - last < 2000, f"stuck: {seen_h} of {N} requests per port, credits held {peers['orig'].held}"
        assert bits(dut.err) == 0
    assert seen_b == [len(b) for b in beats]
    dut._log.info(f"{cyc} cycles; times a class ran out: req {dict(peers['req'].empty)} orig {dict(peers['orig'].empty)}")


async def out_rsp(dut, chk):
    rng = random.Random(SEED * 37 + 11)
    vcs, peers = setup(rng, {"rd": 4, "wr": 1}, dut)
    await reset(dut, ("beat_en", "phase", "in_rd_valid", "in_wr_valid", "cr_rd", "cr_wr"))
    rds, wrs = [], []
    for p in range(NP):
        rs, ws = [], []
        for i in range(N):
            vc, nb, single = rng.choice(vcs[p]), rng.randint(1, 4), rng.random() < 0.3
            rs += [UpliRdrsp(port_id=0, auth_tag=0, src_phys_acc_id=1, dst_phys_acc_id=2, tag=i, status=0, rsp_type=0, vc=vc,
                             pool=0, num_beats=0 if single else nb - 1, data=rng.getrandbits(512), offset=j,
                             last=int(j == nb - 1), data_error=0) for j in range(nb)]
            ws.append(UpliWrrsp(port_id=0, auth_tag=0, src_phys_acc_id=1, dst_phys_acc_id=2, tag=i, status=0, rsp_type=0,
                                vc=rng.choice(vcs[p]), pool=0))
        rds.append(rs)
        wrs.append(ws)
    feeds = [Feed(dut, "rd", [deque(b.pack() for b in q) for q in rds], rng, 0.1),
             Feed(dut, "wr", [deque(b.pack() for b in q) for q in wrs], rng, 0.1)]
    seen = {"rd": [0] * NP, "wr": [0] * NP}
    exp = {"rd": rds, "wr": wrs}
    rem = [0] * NP
    last = {"rd": 0, "wr": 0}
    cyc = 0

    def finished(ch):
        return seen[ch] == [len(q) for q in exp[ch]]

    while not (finished("rd") and finished("wr") and all(p.all_back() for p in peers.values())):
        await FallingEdge(dut.clk)
        cyc += 1
        ph = cyc % NP
        dut.beat_en.value, dut.phase.value = 1, ph
        dut.cr_rd.value, dut.cr_wr.value = peers["rd"].drive(), peers["wr"].drive()
        for f in feeds:
            f.drive()
        await ReadOnly()
        for f in feeds:
            f.take()
        if rem[ph]:
            assert bits(dut.rd_vld), f"port {ph}: RdRsp group not contiguous (CS 2.7.8)"
        for ch, cls in (("rd", UpliRdrsp), ("wr", UpliWrrsp)):
            if not bits(getattr(dut, f"{ch}_vld")):
                continue
            b = cls.unpack(bits(getattr(dut, ch)))
            assert b.port_id == ph, f"{ch} outside the port's TDM slot"
            peers[ch].beat(ph, POOL if b.pool else b.vc, ch)
            e = exp[ch][ph][seen[ch][ph]]
            e.port_id, e.pool = ph, b.pool
            assert b.pack() == e.pack(), f"port {ph} {ch} beat {seen[ch][ph]} changed or out of order"
            seen[ch][ph] += 1
            last[ch] = cyc
            if ch == "rd":
                rem[ph] = rem[ph] - 1 if rem[ph] else b.num_beats
        for ch in last:
            assert finished(ch) or cyc - last[ch] < 2000, f"{ch} stuck: {seen[ch]}, credits held {peers[ch].held}"
        assert bits(dut.err) == 0
    dut._log.info(f"{cyc} cycles; times a class ran out: rd {dict(peers['rd'].empty)} wr {dict(peers['wr'].empty)}")


async def in_chan(dut, chk):
    """The RTL is the receiver: it must release exactly POOL_BUFS + VC_BUFS credits per VC and take every beat."""
    rng = random.Random(SEED * 41 + 13)
    if "BUFS" in os.environ:                                # a [port][class] table
        cap = parse_sv_bufs(os.environ["BUFS"])[:NP]
    else:
        pool, vcb, nvc = (int(os.environ[k]) for k in ("POOL_BUFS", "VC_BUFS", "NUM_VC"))
        cap = [[vcb if v < nvc else 0 for v in range(4)] + [pool]] * NP
    vcs = [[v for v in range(4) if c[v] or c[POOL]] for c in cap]
    dut._log.info(f"SEED {SEED} NUM_PORTS {NP} credits [VC0-3, pool] per port {cap}")
    await reset(dut, ("credit_en", "beat_vld", "out_ready"))
    held, released = [[0] * 5 for _ in range(4)], [[0] * 5 for _ in range(4)]
    todo = [deque((rng.choice(vcs[p]), rng.getrandbits(32)) for _ in range(4 * N)) for p in range(NP)]
    sent, got = [[] for _ in range(NP)], [[] for _ in range(NP)]
    done = [False] * 4
    ran_out = [set() for _ in range(NP)]                    # credit classes used up at some time
    last = cyc = 0
    stall = 0
    while any(todo) or got != sent or held[:NP] != cap:
        await FallingEdge(dut.clk)
        cyc += 1
        dut.credit_en.value = 1
        idn, groups = decode((bits(dut.cr_init_done) << 24) | (bits(dut.cr_vld) << 20) | (bits(dut.cr_pool) << 16)
                             | (bits(dut.cr_vc) << 8) | bits(dut.cr_num))
        for p, cls, n in groups:
            assert p < NP and held[p][cls] + n <= cap[p][cls], f"port {p}: too many credits of class {cls}"
            held[p][cls] += n
            if not done[p]:
                released[p][cls] += n
        for p in range(NP):
            if idn[p] and not done[p]:
                done[p] = True
                assert released[p] == cap[p], f"port {p}: {released[p]} released at CreditInitDone, {cap[p]} exist"
        p = cyc % NP
        dut.beat_vld.value = 0
        if done[p] and todo[p]:
            # any VC with a credit may go first, so that one empty class does not keep the others from running out
            i = next((i for i, (v, _) in enumerate(todo[p]) if held[p][v] or held[p][POOL]), None)
            if i is not None and rng.random() < 0.95:
                vc, data = todo[p][i]
                c = rng.choice([c for c in (vc, POOL) if held[p][c]])
                held[p][c] -= 1
                del todo[p][i]
                sent[p].append(data)
                dut.beat_vld.value, dut.beat_port.value = 1, p
                dut.beat_vc.value, dut.beat_pool.value = vc, int(c == POOL)
                dut.beat_data.value = data
                last = cyc
        ran_out[p] |= {c for c in range(5) if done[p] and cap[p][c] and not held[p][c]}
        if rng.random() < 0.01:
            stall = rng.randint(20, 120)                    # long enough to use up every credit
        stall = max(0, stall - 1)
        rdy = 0 if stall else rng.getrandbits(NP)
        dut.out_ready.value = rdy
        await ReadOnly()
        v, d = bits(dut.out_valid), bits(dut.out_data)
        w = len(dut.out_data) // NP
        for q in range(NP):
            if (v & rdy) >> q & 1:
                got[q].append((d >> (w * q)) & ((1 << w) - 1))
                assert got[q][-1] == sent[q][len(got[q]) - 1], f"port {q}: beat {len(got[q]) - 1} wrong"
                last = cyc
        assert cyc - last < 1000, f"stuck: credits held {held}"
        assert bits(dut.err) == 0
    want = [{c for c in range(5) if row[c]} for row in cap]
    assert ran_out == want, f"credit classes that ran out, per port: {ran_out}, expected {want}"
    dut._log.info(f"{cyc} cycles, {sum(map(len, got))} beats; every credit class ran out on every port")


@pyuvm.test()
class OutReqRandTest(BlockTest):
    BODY = staticmethod(out_req)


@pyuvm.test()
class OutRspRandTest(BlockTest):
    BODY = staticmethod(out_rsp)


@pyuvm.test()
class InChanRandTest(BlockTest):
    BODY = staticmethod(in_chan)
