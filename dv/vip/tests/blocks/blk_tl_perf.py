"""tl_tx packing efficiency against the best packing the spec allows (CS 5.1, 5.4, 5.7).

Both inputs always have a backlog, with one response for every request; credits are never short. The efficiency
(data bytes / flit bytes, steady state) is compared with bound(), an upper bound computed from the packing rules
alone, not from the RTL or the reference model:
  - a control HF has 8 sectors; compressed / uncompressed request 2 / 4, response 1 / 2 (5.2)
  - it is followed by its data HFs: 2 per beat, one more for a Write's byte enables
  - without data the other half of its flit is a MANDATORY NOP, unless a swapped data HF is there (5.1.1)
  - authentication: at most 4 items per control HF, one AuthTags HF with them, and a control HF that shares its
    flit with a swapped data HF carries no item (5.1.1)
  - at most one request and one response per flit on average (5.7)
For the 256-byte cases the bound is close to the tables of 5.4, whose numbers are also checked.
"""
import itertools
import os
import random
from fractions import Fraction

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge

from ualink._gen import ReqCmd, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.tl import AddrCache, Flit, RxDecoder
from ualink_vip.block import BlockTest
from ualink_vip.tlflit.stim import ALL_BE, bits

AUTH = os.environ.get("AUTH", "0") == "1"
N = int(os.environ.get("N_ITEMS", "2000"))        # the window ends inside a control HF: an error of a few in 2/3 N
PAGE = 0x7_0000_0000
AHEAD = 20

# name: (kind, beats per item, request compressed, responses too)
CASES = {f"{k}{64 * nb}": (k, nb, True, True) for k in ("wfull", "read", "write") for nb in (1, 2, 3, 4)
         if k != "write" or nb in (1, 4)}
CASES |= {"wfull64_1way": ("wfull", 1, True, False), "wfull256_1way": ("wfull", 4, True, False),
          "wfull256_unc": ("wfull", 4, False, True), "wfull64_unc": ("wfull", 1, False, True),
          "read256_unc": ("read", 4, False, True), "wfull256_miss": ("wfull", 4, None, True)}
TABLES = {("wfull256", False): ("5-18", Fraction(1280, 1344)), ("read256", False): ("5-20", Fraction(1280, 1344)),
          ("wfull256", True): ("5-19", Fraction(512, 576)), ("read256", True): ("5-21", Fraction(512, 576))}


def control_hfs(kind, nb, cmp, rsp):
    """Every control HF as (from, to, requests, responses, HFs that it and its data take).

    The state is where the next control HF goes, always a lower HF (5.1.1): 0 = with a free upper HF beside it, 1 = with
    the last data HF of the one before, swapped into the upper HF. Only in state 0 does a control HF without data cost a
    whole flit: in state 1 its neighbour is that data HF, not a MANDATORY NOP."""
    sect = 2 if cmp else 4
    dreq = {"wfull": 2 * nb, "write": 2 * nb + 1, "read": 0}[kind]
    drsp = 2 * nb if kind == "read" else 0
    out = [(1, 0, 0, 0, 1)] if AUTH else []         # beside a swapped data HF there is no room for AuthTags: FC / NOP only
    for a, b in itertools.product(range(5), range(9 if rsp else 1)):
        if not (a or b) or a * sect + b > 8 or (AUTH and a + b > 4):
            continue
        d = a * dreq + b * drsp
        if AUTH:
            out.append((0, d % 2, a, b, 2 + d))
        else:
            out.append((0, int(d > 0 and d % 2 == 0), a, b, max(2, 1 + d)))
            out.append((1, d % 2, a, b, 1 + d))
    return out


def bound(kind, nb, cmp, rsp):
    """Largest possible data / total ratio for a stream with `rsp` responses per request."""
    rsp = Fraction(rsp)
    hfs = control_hfs(kind, nb, cmp, rsp)
    cyc = {}                                        # (requests, responses) -> least HFs of a way back to the same state
    for p, q, a, b, h in hfs:
        for r, s, c, d, g in ([(q, p, 0, 0, 0)] if p == q else [x for x in hfs if x[:2] == (1, 0)] if p == 0 else []):
            k = (a + c, b + d)
            cyc[k] = min(cyc.get(k, h + g), h + g)
    # a long stream is a mix of these; the best mix with the right ratio of responses needs at most two of them
    mix = [Fraction(h) / a for (a, b), h in cyc.items() if a and b == a * rsp]
    for ((a, b), h), ((c, d), g) in itertools.combinations(cyc.items(), 2):
        det = Fraction(a * d - b * c)               # x (a, b) + y (c, d) = (1, rsp)
        if det and (x := (d - c * rsp) / det) >= 0 and (y := (a * rsp - b) / det) >= 0:
            mix.append(x * h + y * g)
    best = max(min(mix), 2, 2 * rsp)
    return Fraction(2 * nb) * (rsp if kind == "read" else 1) / best


def traffic(kind, nb, cmp, rsp):
    reqs, origs, rds, wrs = [], [], [], []
    rng = random.Random(1)
    cmd = {"wfull": ReqCmd.WRITE_FULL, "write": ReqCmd.WRITE, "read": ReqCmd.READ}[kind]
    for t in range(N):
        page = PAGE + ((t % 7) << 20 if cmp is None else 0)      # 7 pages on a 4-way row: every request misses
        meta = 0 if cmp is not False else 0x80                   # 8-bit metadata has no compressed form
        reqs.append(UpliReq(port_id=0, asi=0, auth_tag=t + 1, src_phys_acc_id=1, dst_phys_acc_id=5, tag=t,
                            num_beats=nb - 1 if kind != "read" else 0, addr=page + 256 * t, cmd=int(cmd),
                            len=16 * nb - 1, attr=0xFF if kind == "read" else 0, meta_data=meta, vc=0, pool=0).pack())
        if kind != "read":
            origs += [UpliOrigdata(port_id=0, data=rng.getrandbits(512), byte_en=ALL_BE, offset=i, last=int(i == nb - 1),
                                   error=0, vc=0, pool=0).pack() for i in range(nb)]
        if rsp and kind == "read":
            rds += [UpliRdrsp(port_id=0, auth_tag=t + 1, src_phys_acc_id=0, dst_phys_acc_id=1, tag=t, status=0, rsp_type=0,
                              vc=0, pool=0, num_beats=nb - 1, data=rng.getrandbits(512), offset=i,
                              last=int(i == nb - 1), data_error=0).pack() for i in range(nb)]
        elif rsp:
            wrs.append(UpliWrrsp(port_id=0, auth_tag=t + 1, src_phys_acc_id=0, dst_phys_acc_id=1, tag=t, status=0,
                                 rsp_type=0, vc=0, pool=0).pack())
    return dict(req=reqs, orig=origs, rdrsp=rds, wrrsp=wrs)


async def measure(dut, name):
    kind, nb, cmp, rsp = CASES[name]
    for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "fc_add", "cr_ret", "peer_shared_data"):
        getattr(dut, s).value = 0
    dut.flit_ready.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    ch = traffic(kind, nb, cmp, rsp)
    seen = {"req": 0, "rsp": 0}

    async def feed(c, items, per_item, other):
        """Always valid, but at most AHEAD items ahead of the other direction: a 1 : 1 stream with a backlog."""
        v, rdy, d = getattr(dut, f"{c}_valid"), getattr(dut, f"{c}_ready"), getattr(dut, c)
        i = 0
        await FallingEdge(dut.clk)
        while i < len(items):
            on = not rsp or i < (seen[other] + AHEAD) * per_item
            v.value = int(on)
            d.value = items[i]
            await RisingEdge(dut.clk)
            i += on and bits(rdy)
            await FallingEdge(dut.clk)
        v.value = 0

    for c, per_item, other in (("req", 1, "rsp"), ("orig", nb, "rsp"), ("rdrsp", nb, "req"), ("wrrsp", 1, "req")):
        if ch[c]:
            cocotb.start_soon(feed(c, ch[c], per_item, other))
    step, given = (7, 7, 31, 31), [0] * 4                                      # pool credits, per class
    rx = RxDecoder(auth=AUTH, cache=AddrCache(rows=16))
    marks = []                                       # (cycle, flits, requests, responses) after each flit
    cyc = 0
    dut.flit_ready.value = 1
    want = (N, N if rsp else 0)
    while (len(rx.reqs), len(rx.rsps)) != want or not rx.drained():
        await FallingEdge(dut.clk)
        cyc += 1
        used = (len(rx.reqs), len(rx.rsps), len(rx.reqs) * nb, len(rx.rsps) * nb)
        add = 0
        for c in range(4):                           # ample at any time, but bounded: tl_tx counts them
            if given[c] - used[c] < (150, 150, 600, 600)[c]:
                add |= step[c] << (c * 25)
                given[c] += step[c]
        dut.fc_add.value = add
        if bits(dut.flit_valid):
            rx.push(Flit(bits(dut.flit), bool(bits(dut.flit_m0)), bool(bits(dut.flit_m1))))
            seen["req"], seen["rsp"] = len(rx.reqs), len(rx.rsps)
            marks.append((cyc, len(rx.reqs), len(rx.rsps)))
        assert cyc < 20000, "traffic stuck"
    # window: both streams still have a backlog
    lo = next(i for i, m in enumerate(marks) if m[1] >= N // 6)
    hi = next(i for i, m in enumerate(marks) if m[1] >= N * 5 // 6 or (rsp and m[2] >= N * 5 // 6))
    data = (marks[hi][2] - marks[lo][2]) if kind == "read" else (marks[hi][1] - marks[lo][1])
    eff = data * nb / (hi - lo)
    rate = (hi - lo) / (marks[hi][0] - marks[lo][0])
    c0 = [c for c in rx.controls if any(type(s.field).__name__ != "TlFcNop" for s in c.ordered())]
    nq, ns = marks[hi][1] - marks[lo][1], marks[hi][2] - marks[lo][2]
    b = float(bound(kind, nb, cmp, Fraction(ns, nq)))
    dut._log.info(f"EFF auth={int(AUTH)} {name}: measured {eff:.4f} bound {b:.4f} ({eff / b:.3f} of it; at 1:1 "
                  f"{float(bound(kind, nb, cmp, int(rsp))):.4f}), {rate:.3f} flits/cycle, "
                  f"{(len(rx.reqs) + len(rx.rsps)) / len(c0):.2f} items per control HF, "
                  f"requests:responses in window {nq}:{ns}")
    return eff, b


async def packing(dut, chk):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    bad = []
    for name in CASES:
        eff, b = await measure(dut, name)
        assert eff <= b * 1.005, f"{name}: {eff:.4f} above the bound {b:.4f}: the bound or the measurement is wrong"
        if CASES[name][2] and eff < 0.97 * b:       # uncompressed: logged only, a greedy packer cannot reach the bound
            bad.append(f"{name}: {eff:.4f}, bound {b:.4f}")
        if (name, AUTH) in TABLES:
            tab, want = TABLES[(name, AUTH)]
            if eff < float(want) * 0.99:
                bad.append(f"{name}: {eff:.4f}, Table {tab} {float(want):.4f}")
    assert not bad, bad


@pyuvm.test()
class PackingTest(BlockTest):
    BODY = staticmethod(packing)
