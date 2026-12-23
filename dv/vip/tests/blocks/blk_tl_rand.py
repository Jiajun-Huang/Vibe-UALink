"""Randomised-configuration tests for tl_tx and tl_rx: credit mixes, queue sizes, stalls (CS 5.1, 5.5-5.8, 5.10).

Every test takes its configuration from SEED, logs it, and runs the same traffic generator. Peer credits are
random per class, VC and pool: pool only, VC only, mixed, and "thin" (the VC has CMD credits but too few data
credits for some items). A configuration is legal when each credit class can carry its largest item.

TxRandTest (tl_tx): an independent decoder follows the flits. It checks the credit ledger (no item without a
  granted credit of its own kind, CS 5.8), the content and order of every item, the address cache, the 5.7
  limits, the AuthTags, the returned credits, and that everything gets through.
RxRandTest (tl_rx): a model peer uses exactly the credits tl_rx advertises, back to back, against long stalls of
  the UPLI side. Checks the items, no error flag, and every credit back to its class / VC / pool.
RxFullTest (tl_rx): every queue filled to exactly DEPTH with the UPLI side stopped, then released while the
  peer spends each returned credit at once, so that queues are pushed and popped while full.
"""
import os
import random
from collections import Counter, defaultdict

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink._gen import TlMsg
from ualink.tl import AddrCache, Flit, PackerConfig, RxDecoder, TlMessage, TlTxPacker, TxCredits, TxSequencer
from ualink.tl.resources import CREDIT_CLASSES, CREDIT_KEYS
from ualink.tl.upli import rdrsp_to_tl, req_to_tl, tl_to_upli_req, tl_to_upli_rsp, wrrsp_to_tl
from ualink_vip.block import BlockTest
from ualink_vip.tlflit.stim import bits, drive_stream, rand_req_m5, rand_rsp_m5

SEED = int(os.environ.get("SEED", "1"))
N = int(os.environ.get("N_ITEMS", "300"))
P = {k: int(os.environ.get(k, d)) for k, d in dict(
    ROW_BITS=4, AUTH=0, CACHE_BY_SRC=0, REQ_Q=8, RSP_Q=8, REQ_DATA=16, RSP_DATA=16, INIT_REQ_CMD=8, INIT_RSP_CMD=8,
    INIT_REQ_DATA=16, INIT_RSP_DATA=16, MAX_UNC_REQ=2, MAX_CMP_REQ=4, MAX_UNC_RSP=4, MAX_CMP_RSP=8, MAX_FC=8,
    USE_ADDR_CACHE=1).items()}
AUTH, ROWS = bool(P["AUTH"]), 1 << P["ROW_BITS"]
INDEX_BY = "src" if P["CACHE_BY_SRC"] else "dst"
KINDS = ("pool", "vc", "mixed", "thin")


# ----------------------------------------------------------------------------------------- configuration
def split_credits(rng, kind, cmd, data, vcs):
    """{key: (cmd credits, data credits)} for one direction, at most cmd / data in total. key None = pool.

    Written per VC, for one TL. A per-port configuration is one call of this function per port."""
    out = {k: [0, 0] for k in CREDIT_KEYS}
    if kind == "pool":
        out[None] = [cmd, data]
    elif kind == "vc":
        for i, v in enumerate(vcs):
            out[v] = [cmd // len(vcs) + (i < cmd % len(vcs)), data // len(vcs) + (i < data % len(vcs))]
    else:
        cl, dl = cmd - 1, data - 4                         # one CMD and four data credits stay in the pool
        for v in vcs:
            c = rng.randint(0, cl)
            d = rng.randint(0, min(dl, 3 if kind == "thin" else dl))
            out[v] = [c, d]
            cl, dl = cl - c, dl - d
        out[None] = [1 + cl, 4 + dl]
    return out


def pick_kind(rng, cmd, data, vcs, forced):
    kinds = [k for k in KINDS if k != "vc" or (cmd >= len(vcs) and data >= 4 * len(vcs))]
    return forced if forced in kinds else rng.choice(kinds)


def credit_config(rng, sizes):
    """Random legal credits: ({(class, key): n}, VCs in use, kinds)."""
    vcs = sorted(rng.sample(range(4), rng.randint(1, 4)))
    forced = os.environ.get("CREDIT_KIND", "")
    cr, kinds = {}, {}
    for c in ("req", "rsp"):
        cmd, data = sizes[f"{c}_cmd"], sizes[f"{c}_data"]
        if forced == "vc":                                  # as many VCs as the buffers can serve
            vcs = vcs[:max(1, min(cmd, data // 4))]
        kinds[c] = pick_kind(rng, cmd, data, vcs, forced)
    for c in ("req", "rsp"):
        s = split_credits(rng, kinds[c], sizes[f"{c}_cmd"], sizes[f"{c}_data"], vcs)
        for k, (a, b) in s.items():
            cr[(f"{c}_cmd", k)], cr[(f"{c}_data", k)] = a, b
    return cr, vcs, kinds


# ----------------------------------------------------------------------------------------- traffic
def gen_items(rng, n, vcs):
    """(requests, responses) at UPLI level, on the VCs in use, with AuthTags when AUTH."""
    reqs, rsps = [], []
    for _ in range(n):
        r = rand_req_m5(rng, cmp_p=0.85)
        r.hdr.vc = rng.choice(vcs)
        if P["CACHE_BY_SRC"]:
            r.hdr.src_phys_acc_id = rng.choice([5, 21, 9, 700])
        elif rng.random() < 0.3:
            r.hdr.dst_phys_acc_id = rng.choice([5 + ROWS & 0x3FF, 1023, 0])
        r.hdr.auth_tag = rng.getrandbits(64) if AUTH else 0
        for b in r.beats:
            b.vc = r.hdr.vc
        reqs.append(r)
        kind, s = rand_rsp_m5(rng)
        vc, at = rng.choice(vcs), rng.getrandbits(64) if AUTH else 0
        for b in (s if kind == "rd" else [s]):
            b.vc, b.auth_tag = vc, at
        rsps.append((kind, s))
    return reqs, rsps


def tl_req(r):
    t = req_to_tl(r.hdr, r.beats)
    t.auth_tag = r.hdr.auth_tag
    return t


def tl_rsp(kind, s):
    t = rdrsp_to_tl(s) if kind == "rd" else wrrsp_to_tl(s)
    t.auth_tag = s[0].auth_tag if kind == "rd" else s.auth_tag
    return t


def upli_req(t):
    hdr, beats = tl_to_upli_req(t)
    hdr.auth_tag = t.auth_tag
    return [hdr.pack()] + [b.pack() for b in beats]


def upli_rsp(t):
    """Packed UPLI beats of a response; compressed ones carry no SrcAccID (Table 5-30: driven 0)."""
    u = tl_to_upli_rsp(t)
    for b in (u if isinstance(u, list) else [u]):
        b.auth_tag = t.auth_tag
        if b.status == 0:
            b.src_phys_acc_id = 0
    return [b.pack() for b in u] if isinstance(u, list) else [u.pack()]


def pack_cr(d, width):
    v = 0
    for (cls, key), n in d.items():
        v |= n << ((CREDIT_CLASSES.index(cls) * 5 + CREDIT_KEYS.index(key)) * width)
    return v


def unpack_cr(v, width):
    return {(cls, k): n for c, cls in enumerate(CREDIT_CLASSES) for i, k in enumerate(CREDIT_KEYS)
            if (n := (v >> ((c * 5 + i) * width)) & ((1 << width) - 1))}


async def reset(dut, zero):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in zero:
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


TX_IN = ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "flit_ready", "fc_add", "cr_ret", "peer_shared_data")


# ============================================================================================ tl_tx
class Ledger:
    """Credits the peer granted and tl_tx has not used yet; an item without one is a violation (CS 5.8)."""

    def __init__(self, chk):
        self.chk, self.avail, self.owed, self.low = chk, defaultdict(int), Counter(), Counter()
        self.used = Counter()

    def item(self, c, t):
        key = None if t.pool else t.vc
        for cls, n in ((f"{c}_cmd", 1), (f"{c}_data", t.beats)):
            if n:
                self.avail[(cls, key)] -= n
                self.owed[(cls, key)] += n
                self.used[(cls, key)] += n
                if self.avail[(cls, key)] < 0:
                    self.chk.fail("TL-FLIT-1", f"{c} tag {t.tag:#x} VC {t.vc}: no {cls} credit of {key} left")
                if self.avail[(cls, key)] == 0:
                    self.low[(cls, key)] += 1


async def tx_rand(dut, chk):
    rng = random.Random(SEED * 1009 + 3)
    sizes = {"req_cmd": rng.choice([1, 2, 4, 9, 40]), "req_data": rng.choice([4, 5, 8, 17, 60]),
             "rsp_cmd": rng.choice([1, 2, 4, 9, 40]), "rsp_data": rng.choice([4, 5, 8, 17, 60])}
    cr, vcs, kinds = credit_config(rng, sizes)
    ready_p, gap_p, ret_p = rng.choice([1.0, 0.6, 0.3]), rng.choice([0.0, 0.3]), rng.choice([0.05, 0.3, 1.0])
    dut._log.info(f"SEED {SEED}: peer credits {sizes} req {kinds['req']} rsp {kinds['rsp']} VCs {vcs} "
                  f"{ {k: n for k, n in cr.items() if n} } ready {ready_p} gap {gap_p} return {ret_p} params {P}")
    await reset(dut, TX_IN)
    reqs, rsps = gen_items(rng, N, vcs)
    led = Ledger(chk)
    rx = RxDecoder(auth=AUTH, index_by=INDEX_BY, cache=AddrCache(rows=ROWS))
    ret_given = Counter({("req_cmd", None): P["INIT_REQ_CMD"], ("rsp_cmd", None): P["INIT_RSP_CMD"],
                         ("req_data", None): P["INIT_REQ_DATA"], ("rsp_data", None): P["INIT_RSP_DATA"]})
    rds, wrs = [s for k, s in rsps if k == "rd"], [s for k, s in rsps if k == "wr"]
    for name, items in (("req", [r.hdr.pack() for r in reqs]), ("orig", [b.pack() for r in reqs for b in r.beats]),
                        ("rdrsp", [b.pack() for s in rds for b in s]), ("wrrsp", [w.pack() for w in wrs])):
        cocotb.start_soon(drive_stream(dut.clk, getattr(dut, f"{name}_valid"), getattr(dut, f"{name}_ready"),
                                       getattr(dut, name), items, random.Random(rng.random()), gap_p))
    todo = Counter({k: n for k, n in cr.items() if n})
    nreq = nrsp = nflit = idle = cyc = 0
    last = 0
    while idle < 60:
        await FallingEdge(dut.clk)
        cyc += 1
        rdy = rng.random() < ready_p
        dut.flit_ready.value = int(rdy)
        if rdy and bits(dut.flit_valid):
            rx.push(Flit(bits(dut.flit), bool(bits(dut.flit_m0)), bool(bits(dut.flit_m1))))
            nflit += 1
            if len(rx.reqs) > nreq or len(rx.rsps) > nrsp:      # flits with credits only are no progress
                last = cyc
            for t in rx.reqs[nreq:]:
                led.item("req", t)
            for t in rx.rsps[nrsp:]:
                led.item("rsp", t)
            nreq, nrsp = len(rx.reqs), len(rx.rsps)
        # an item uses its credits when its control HF leaves; items still waiting for data are counted later,
        # so return credits only for decoded ones
        if rng.random() < ret_p:
            for k, n in led.owed.items():
                todo[k] += n
            led.owed.clear()
        now = {k: min(n, 7 if k[0].endswith("cmd") else 31) for k, n in todo.items() if n and rng.random() < 0.7}
        dut.fc_add.value = pack_cr(now, 5)
        for k, n in now.items():
            todo[k] -= n
            led.avail[k] += n
        r = {(c, k): rng.randint(1, 3) for c in CREDIT_CLASSES for k in CREDIT_KEYS
             if nrsp < N and rng.random() < 0.01}
        dut.cr_ret.value = pack_cr(r, 2)
        ret_given.update(r)
        done = nreq == N and nrsp == N
        idle = idle + 1 if done else 0
        assert done or cyc - last < 3000, (f"no progress for 3000 cycles: {nreq}/{N} requests, {nrsp}/{N} responses, "
                                   f"credits left { {k: n for k, n in led.avail.items() if n} }")
    assert rx.drained()
    assert [upli_req(t) for t in rx.reqs] == [upli_req(tl_req(r)) for r in reqs], "requests changed or reordered"
    got = [upli_rsp(t) for t in rx.rsps if t.is_read]
    assert got == [upli_rsp(tl_rsp("rd", s)) for s in rds], "read responses changed or reordered"
    got = [upli_rsp(t) for t in rx.rsps if not t.is_read]
    exp = [upli_rsp(tl_rsp("wr", s)) for s in wrs]
    assert (got == exp) if AUTH else (sorted(got) == sorted(exp)), "write responses changed or reordered"
    fc = Counter()
    for c in rx.credits:
        fc[(c.cls, c.vc)] += c.count
    assert fc == ret_given, f"credits returned on the wire {fc}, given {ret_given}"
    assert [m.mtype for _, m in rx.messages] == [TlMsg.INIT_CREDIT_DONE]
    kinds_seen = Counter()
    for c in rx.controls:
        k = Counter(type(sl.field).__name__ for sl in c.ordered())
        kinds_seen.update(k)
        for name, lim in (("TlUncReq", "MAX_UNC_REQ"), ("TlCmpReq", "MAX_CMP_REQ"), ("TlUncRsp", "MAX_UNC_RSP")):
            assert k[name] <= P[lim], f"{k[name]} {name} in one control HF, {lim} = {P[lim]}"
        assert sum(n for f, n in k.items() if f.startswith("TlCmpRsp")) <= P["MAX_CMP_RSP"]
        assert sum(1 for sl in c.ordered() if type(sl.field).__name__ == "TlFcNop" and sl.field.pack()) <= P["MAX_FC"]
    assert bool(kinds_seen["TlCmpReq"]) == bool(P["USE_ADDR_CACHE"])
    dut._log.info(f"{nflit} flits, fields {dict(kinds_seen)}, credits ran out: {dict(led.low)}")


# ============================================================================================ tl_rx
class StallSink:
    """UPLI side of tl_rx: each channel is stalled for long random times, then drained (fast or slowly)."""

    def __init__(self, dut, rng):
        self.got = {o: [] for o in ("req", "orig", "rdrsp", "wrrsp")}
        self.release = False
        for o in self.got:
            cocotb.start_soon(self._run(dut, o, random.Random(rng.random())))

    async def _run(self, dut, o, rng):
        v, r, d = getattr(dut, f"{o}_valid"), getattr(dut, f"{o}_ready"), getattr(dut, o)
        left, p = 0, 0.0
        while True:
            await FallingEdge(dut.clk)
            if left == 0:
                left, p = rng.randint(1, 150), rng.choice([0.0, 0.0, 0.3, 1.0])
            left -= 1
            rdy = self.release or rng.random() < p
            r.value = int(rdy)
            if rdy and bits(v):
                self.got[o].append(bits(d))


async def rx_rand(dut, chk):
    rng = random.Random(SEED * 2003 + 5)
    sizes = {"req_cmd": P["REQ_Q"], "rsp_cmd": P["RSP_Q"], "req_data": P["REQ_DATA"], "rsp_data": P["RSP_DATA"]}
    cr, vcs, kinds = credit_config(rng, sizes)
    in_order = rng.random() < 0.5
    dut._log.info(f"SEED {SEED}: tl_rx queues {sizes}, credits req {kinds['req']} rsp {kinds['rsp']} VCs {vcs} "
                  f"{ {k: n for k, n in cr.items() if n} } in_order {in_order} params {P}")
    await reset(dut, ("flit_valid", "req_ready", "orig_ready", "rdrsp_ready", "wrrsp_ready"))
    reqs, rsps = gen_items(rng, N, vcs)
    sink = StallSink(dut, rng)
    tx_cr = TxCredits()
    for (cls, key), n in cr.items():
        tx_cr.grant(cls, key, n)
    packer = TlTxPacker(PackerConfig(auth=AUTH, index_by=INDEX_BY, rsp_in_order=in_order), AddrCache(rows=ROWS), tx_cr)
    for r in reqs:
        packer.push_req(tl_req(r))
    for k, s in rsps:
        packer.push_rsp(tl_rsp(k, s))
    msgs = {i: TlMessage(TlMsg.NOP, rng.getrandbits(248)) for i in rng.sample(range(2, 4 * N), N // 8)}
    seq = TxSequencer(packer, auth=AUTH, messages=msgs)
    flits, fc_got, returned = [], Counter(), Counter()
    top = Counter()
    idle = cyc = moved = 0
    q = {"req_cmd": dut.reqq_cnt, "rsp_cmd": dut.rspq_cnt, "req_data": dut.origq_cnt}
    while seq.busy() or idle < 400:
        await FallingEdge(dut.clk)
        cyc += 1
        for k, n in unpack_cr(bits(dut.cr_ret), 2).items():
            tx_cr.grant(*k, n)
            returned[k] += n
            moved = cyc
            assert tx_cr.cnt[k] <= cr[k], f"credit {k} returned to a class that never granted it"
        fc_got.update(unpack_cr(bits(dut.fc_add), 5))
        for cls, cnt in q.items():
            top[cls] = max(top[cls], bits(cnt))
        if (packer.reqs or packer.rsps) and rng.random() < 0.02:
            packer.credits.add(rng.choice(CREDIT_CLASSES), rng.choice(CREDIT_KEYS), rng.randint(1, 60))
        sink.release = not (packer.reqs or packer.rsps)
        if seq.busy():
            f = seq.step()                     # a flit every cycle: the source never leaves a gap
            flits.append(f)
            dut.flit_valid.value = 1
            dut.flit.value = f.raw
            dut.flit_m0.value, dut.flit_m1.value = int(f.m0), int(f.m1)
            idle = 0
        else:
            dut.flit_valid.value = 0
            idle += 1
        assert cyc - moved < 5000 or not (packer.reqs or packer.rsps), f"stuck: {len(packer.reqs)} requests, {len(packer.rsps)} responses not sent"
    rx = RxDecoder(auth=AUTH, index_by=INDEX_BY, cache=AddrCache(rows=ROWS)).feed(flits)
    assert bits(dut.err) == 0, f"err = {bits(dut.err):#05x} on a legal stream"
    exp = {o: [] for o in sink.got}
    for t in rx.reqs:
        u = upli_req(t)
        exp["req"].append(u[0])
        exp["orig"] += u[1:]
    for t in rx.rsps:
        u = tl_to_upli_rsp(t)
        for b in (u if t.is_read else [u]):
            b.auth_tag = t.auth_tag
            exp["rdrsp" if t.is_read else "wrrsp"].append(b.pack())
    for o in exp:
        assert len(sink.got[o]) == len(exp[o]), f"{o}: {len(sink.got[o])} beats from the RTL, {len(exp[o])} expected"
        for i, (a, b) in enumerate(zip(sink.got[o], exp[o])):
            assert a == b, f"{o} beat {i}: rtl {a:#x}\n  model {b:#x}"
    assert {k: tx_cr.cnt[k] for k in cr} == cr, "not every credit came back to its own class, VC and pool"
    fc_exp = Counter()
    for c in rx.credits:
        fc_exp[(c.cls, c.vc)] += c.count
    assert fc_got == fc_exp
    dut._log.info(f"{len(flits)} flits in {cyc} cycles, highest fill {dict(top)}, {len(rx.messages)} messages")


async def rx_full(dut, chk):
    """CS 5.7 / 5.8: a peer that uses every credit fills the queues to DEPTH; nothing may be lost or mixed up."""
    rng = random.Random(SEED)
    sizes = {"req_cmd": P["REQ_Q"], "rsp_cmd": P["RSP_Q"], "req_data": P["REQ_DATA"], "rsp_data": P["RSP_DATA"]}
    await reset(dut, ("flit_valid", "req_ready", "orig_ready", "rdrsp_ready", "wrrsp_ready"))
    tx_cr = TxCredits()
    for cls, n in sizes.items():
        tx_cr.grant(cls, None, n)
    packer = TlTxPacker(PackerConfig(auth=AUTH, index_by=INDEX_BY, rsp_in_order=True), AddrCache(rows=ROWS), tx_cr)
    seq = TxSequencer(packer, auth=AUTH)
    rx = RxDecoder(auth=AUTH, index_by=INDEX_BY, cache=AddrCache(rows=ROWS))
    got = {o: [] for o in ("req", "orig", "rdrsp", "wrrsp")}
    full = Counter()
    pool = gen_items(rng, 1500, [0, 1, 2, 3])
    # the first items need as many data credits as the queue offers, the rest keep CMD and data queues full
    reqs = [r for r in pool[0] if r.beats]
    rsps = [x for x in pool[1] if x[0] == "rd"]
    for depth_rounds, slow in ((6, 1.0), (6, 0.25)):
        for rnd in range(depth_rounds):
            quiet = 0
            need = 3 * max(sizes["req_cmd"], sizes["rsp_cmd"])
            few = [r for r in reqs if len(r.beats) == 1] if rnd % 2 else reqs     # many headers / much data
            fsp = [x for x in rsps if len(x[1]) == 1] if rnd % 2 else rsps
            for _ in range(need):
                packer.push_req(tl_req(rng.choice(few)))
                packer.push_rsp(tl_rsp(*rng.choice(fsp)))
            stop = 40 + 5 * (sizes["req_data"] + sizes["rsp_data"])
            cyc = 0
            while quiet < 40:
                await FallingEdge(dut.clk)
                cyc += 1
                for k, n in unpack_cr(bits(dut.cr_ret), 2).items():
                    tx_cr.grant(*k, n)
                for name, sig, cls in (("req", dut.reqq_cnt, "req_cmd"), ("rsp", dut.rspq_cnt, "rsp_cmd"),
                                       ("orig", dut.origq_cnt, "req_data"), ("rsd", dut.u_rsd.count, "rsp_data")):
                    full[name] += bits(sig) == sizes[cls]
                for o in got:
                    rdy = cyc > stop and rng.random() < slow
                    getattr(dut, f"{o}_ready").value = int(rdy)
                    if rdy and bits(getattr(dut, f"{o}_valid")):
                        got[o].append(bits(getattr(dut, o)))
                        quiet = 0
                if seq.busy():
                    f = seq.step()
                    rx.push(f)
                    dut.flit_valid.value = 1
                    dut.flit.value = f.raw
                    dut.flit_m0.value, dut.flit_m1.value = int(f.m0), int(f.m1)
                    quiet = 0
                else:
                    dut.flit_valid.value = 0
                    quiet += 1
                assert cyc < 20000, "the credit loop stalled"
    assert bits(dut.err) == 0, f"err = {bits(dut.err):#05x} on a legal stream"
    exp = {o: [] for o in got}
    for t in rx.reqs:
        u = upli_req(t)
        exp["req"].append(u[0])
        exp["orig"] += u[1:]
    for t in rx.rsps:
        for b in tl_to_upli_rsp(t):
            b.auth_tag = t.auth_tag
            exp["rdrsp"].append(b.pack())
    for o in got:
        assert got[o] == exp[o], f"{o}: {len(got[o])} beats from the RTL differ from the {len(exp[o])} sent"
    assert {c: tx_cr.cnt[(c, None)] for c in sizes} == sizes, "credits lost"
    for name in ("req", "rsp", "orig", "rsd"):
        assert full[name], f"the {name} queue was never full: {dict(full)}"
    dut._log.info(f"{len(rx.reqs)} requests, {len(rx.rsps)} read responses; cycles with a full queue {dict(full)}")


@pyuvm.test()
class RxFullTest(BlockTest):
    BODY = staticmethod(rx_full)


@pyuvm.test()
class TxRandTest(BlockTest):
    BODY = staticmethod(tx_rand)


@pyuvm.test()
class RxRandTest(BlockTest):
    BODY = staticmethod(rx_rand)
