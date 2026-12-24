"""TL packing, directed (CS 5.4 - 5.6, 5.9).

RxTablesTest       tl_rx gets the flit sequences of the spec's packing tables (5-5 to 5-25, as the model tests build
                   them, checked there against the tables) and must deliver what they carry.
RxSectorsTest      tl_rx gets control half-flits tiled at random with every field type; at the end every type has been
                   at every sector where it may start, also compressed requests right after the CLOAD they depend on.
TxCompressTest     tl_tx: every condition of Table 5-32 broken alone gives an uncompressed request; all eight commands
                   of Table 5-33 in all four sizes are compressed.
"""
import os
import random
import sys
from collections import Counter

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from blk_tl_rx import OUTS, Sink, expected_upli, reset, send_flits
from ualink import FcCmd, FcData, ReqCmd, TlFcNop
from ualink._gen import REQ_CMD_TO_CMP_CMD, RspTypeInfo, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.sec.engine import SEC_TAG_BASE
from ualink.tl import AddrCache, ControlHF, Flit, ListSource, RxDecoder, Slot, TxSequencer
from ualink.tl.halfflit import LEGAL_START_SECTORS
from ualink.tl.items import ADDR_HI_SHIFT, cmd_info, has_byte_enables
from ualink.tl.upli import req_to_tl
from ualink_vip.block import BlockTest
from ualink_vip.sim import ROOT
from ualink_vip.tlflit.checker import TlFlitChecker
from ualink_vip.tlflit.stim import ALL_BE, bits, drive_stream

sys.path.append(str(ROOT / "dv/model/tests"))
import test_tl_spec_tables as tables  # noqa: E402
from tl_helpers import BASE, DST, C, S, atomic, rd, rrsp, wf, wr, wrsp  # noqa: E402

AUTH = os.environ.get("AUTH", "0") == "1"
INDEX = os.environ.get("INDEX", "dst")         # the accelerator ID that selects the address cache row (5.5)
SEED = int(os.environ.get("SEED", "1"))
ROWS = 1024                                    # ROW_BITS = 10: one row per accelerator ID (CS 5.5)


def with_tags(rx):
    """expected_upli() leaves the AuthTags out; tl_rx puts an item's tag on its header and on all its response beats."""
    exp = expected_upli(rx)
    items = {"req": (UpliReq, rx.reqs), "rdrsp": (UpliRdrsp, [r for r in rx.rsps if r.is_read for _ in r.data]),
             "wrrsp": (UpliWrrsp, [r for r in rx.rsps if not r.is_read])}
    for o, (cls, rs) in items.items():
        beats = [cls.unpack(v) for v in exp[o]]
        for b, r in zip(beats, rs, strict=True):
            b.auth_tag = r.auth_tag
        exp[o] = [b.pack() for b in beats]
    return exp


async def compare(dut, sink, flits, what, chk):
    """Send flits and compare what tl_rx delivers with the decode of the same flits."""
    for o in OUTS:
        sink.got[o].clear()
    await send_flits(dut, flits)
    await ClockCycles(dut.clk, 60)
    await FallingEdge(dut.clk)
    rx = RxDecoder(cache=AddrCache(rows=ROWS), auth=AUTH, index_by=INDEX).feed(flits)
    assert rx.drained(), what
    exp = with_tags(rx) if AUTH else expected_upli(rx)
    if bits(dut.err):
        chk.fail("SB-DATA-1", f"{what}: tl_rx reports err {bits(dut.err):#x} for legal flits")
    for o in OUTS:
        if sink.got[o] != exp[o]:
            at = next((i for i, (a, b) in enumerate(zip(sink.got[o], exp[o])) if a != b), "the end")
            chk.fail("SB-DATA-1", f"{what}: {o}: {len(sink.got[o])} beats delivered, {len(exp[o])} sent, first difference "
                                  f"at {at}")
    return rx


async def rx_tables(dut, chk):
    await reset(dut)
    sink = Sink(dut, random.Random(SEED), ready_p=1.0)
    runs, orig = [], tables.run_table

    def capture(ctrls, expected, auth=False, preload=True):
        flits, dec = orig(ctrls, expected, auth=auth, preload=preload)
        runs.append((name, ctrls, flits, auth, preload))
        return flits, dec
    tables.run_table = capture
    try:
        for name in [n for n in dir(tables) if n.startswith("test_table_")]:
            getattr(tables, name)()
    finally:
        tables.run_table = orig
    n = 0
    for name, ctrls, flits, auth, preload in runs:
        if auth != AUTH:
            continue
        loads = {(s.item.dst, s.field.cway, s.item.addr >> ADDR_HI_SHIFT): s.item for c in ctrls if c
                 for s in c.slots if s.field.FTYPE == 0x3} if preload else {}
        pre = []                               # the earlier CLOADs that the tables do not show
        for i, ((_, way, _), it) in enumerate(loads.items()):
            pre += [C(S(4, rd(0x700 + i, 256, it.addr & ~0xFF), "Load", cload=1, cway=way)), None, None]
        await reset(dut, start_clock=False)
        await compare(dut, sink, TxSequencer(ListSource(pre), auth=AUTH).run() + [Flit()] * 4 + flits, name, chk)
        n += 1
    dut._log.info(f"{n} table sequences replayed, AUTH={int(AUTH)}: {sorted({r[0][11:15] for r in runs if r[3] == AUTH})}")
    assert n >= (3 if AUTH else 17), n


def fc_fields(n):
    """n FC fields that share no credit class and key (5.8)."""
    keys = [(c, v) for c in range(4) for v in range(4)]
    out = []
    for c, v in random.sample(keys, n):
        kw = [dict(req_cmd=FcCmd(t=1, vc=v, count=1).pack()), dict(rsp_cmd=FcCmd(t=1, vc=v, count=2).pack()),
              dict(req_data=FcData(t=1, vc=v, count=3).pack()), dict(rsp_data=FcData(t=1, vc=v, count=4).pack())][c]
        out.append(TlFcNop(**kw))
    return out


async def rx_sectors(dut, chk):
    await reset(dut)
    sink = Sink(dut, random.Random(SEED), ready_p=1.0)
    rng = random.Random(SEED)
    random.seed(SEED)
    max_items = 4 if AUTH else 8               # an AuthTags half-flit holds four (5.1.1)
    size = {"unc_req": 4, "cmp_req": 2, "unc_rd": 2, "unc_wr": 2, "cmp_rd": 1, "cmp_wr": 1, "sb_rd": 1, "mb_blk": 1,
            "sb_blk": 1, "fc": 1, "nop": 1}
    probe = {"unc_req": S(0, rd(0), "x"), "cmp_req": S(0, rd(0), "x", cmp=True), "unc_rd": S(0, rrsp(0), "x"),
             "unc_wr": S(0, wrsp(0), "x"), "cmp_rd": S(0, rrsp(0), "x", cmp=True), "cmp_wr": S(0, wrsp(0), "x", cmp=True)}
    size.update({k: s.sectors for k, s in probe.items()})
    want = {(k, s) for k, n in size.items() if k != "nop" for s in LEGAL_START_SECTORS[n]}
    seen, same_hf = Counter(), 0
    ctrls, cache, tag = [], {}, 0
    for _ in range(500):
        s, slots, nreq, new = 0, [], 0, set()
        skip = ("rd", "wr", "blk") if rng.random() < 0.1 else ()               # Requests and FC only
        while s < 8:
            kinds = [k for k, n in size.items() if not (skip and k.endswith(skip)) and s in LEGAL_START_SECTORS[n] and s + n <= 8 and
                     (nreq < 4 or not k.endswith("req")) and
                     (k in ("fc", "nop") or sum(x is not None for _, x in slots) < max_items)]
            k = "cmp_req" if new and "cmp_req" in kinds and rng.random() < 0.6 else rng.choice(kinds)
            tag = (tag + 1) % (SEC_TAG_BASE if AUTH else 2048)
            if k == "fc":
                slots.append((s, None))
            elif k.endswith("req"):
                nreq += 1
                acc = rng.choice([d for d, _ in new] or [DST, DST + 16, 0, 1023])       # selects the cache row
                mk = rng.choice([lambda a: rd(tag, 256, a), lambda a: rd(tag, 64, a + 192), lambda a: wf(tag, 1, a + 64),
                                 lambda a: wr(tag, 2, a + 128), lambda a: wf(tag, 4, a)])
                ways = [w for w in range(4) if (acc, w) in cache]
                if k == "cmp_req" and ways:
                    w = rng.choice([w for w in ways if (acc, w) in new] or ways)       # rather one loaded just before
                    it = mk((cache[(acc, w)] << ADDR_HI_SHIFT) | (rng.getrandbits(12) << 8))
                    setattr(it, INDEX, acc)
                    slots.append((s, S(s, it, "", cmp=True, cway=w)))
                    same_hf += (acc, w) in new
                elif k == "cmp_req":
                    continue
                else:
                    hi, w, load = rng.getrandbits(37), rng.randrange(4), rng.random() < 0.6
                    it = mk((hi << ADDR_HI_SHIFT) | (rng.getrandbits(12) << 8)) if rng.random() < 0.8 else atomic(tag)
                    setattr(it, INDEX, acc)
                    if it.data_kind == "atomic":
                        load = False
                    if load:
                        cache[(acc, w)] = hi
                        new.add((acc, w))
                    slots.append((s, S(s, it, "", cload=int(load), cway=w if load else 0)))
            elif k != "nop":
                it = rrsp(tag, rng.randint(1, 4)) if k.endswith("rd") else wrsp(tag)
                if k == "cmp_rd":
                    it = rrsp(tag, 4)
                elif k in ("sb_rd", "sb_blk"):         # one beat; offset 0 with LAST would be a multi-beat Response
                    it = rrsp(tag, 1)
                    it.single, it.offset, it.last = True, rng.randrange(1, 4), rng.randrange(2)
                elif k == "mb_blk":
                    it = rrsp(tag, 4) if rng.random() < 0.5 else wrsp(tag)
                if k.endswith("blk"):
                    it.rsptype = RspTypeInfo.BLOCK
                slots.append((s, S(s, it, "", cmp=k not in ("unc_rd", "unc_wr"))))
            if AUTH and k not in ("fc", "nop"):
                slots[-1][1].item.auth_tag = rng.getrandbits(64)
            seen[(k, s)] += 1
            s += size[k]
        fcs = iter(fc_fields(min(16, sum(x is None for _, x in slots) + 1)))
        ctrls.append(ControlHF([x or Slot(sec, next(fcs), label="FC") for sec, x in slots]))
        gap = max(2, sum(x is not None for _, x in slots))                      # keeps to the limits of 5.7
        if rng.random() < 0.3:                       # one field alone, half the time beside a swapped data HF
            tag = (tag + 1) % (SEC_TAG_BASE if AUTH else 2048)
            sec, item = rng.randrange(8), not AUTH and rng.random() < 0.5
            ctrls.append(ControlHF([S(sec, wrsp(tag), "", cmp=True) if item else Slot(sec, next(fcs), label="FC")]))
            gap += item
        ctrls += [None] * gap
    flits = TxSequencer(ListSource(ctrls), auth=AUTH).run()
    rx = await compare(dut, sink, flits, "random tiling", chk)
    if INDEX == "dst":                         # the coverage of the wire checker, on what the receiver was sent
        wire = TlFlitChecker("rx_pack", chk, auth=AUTH, rows=ROWS, expect_init=False)
        for f in flits:
            wire.flit(f.raw, f.m0 | f.m1 << 1)
        wire.cov.export(f"blk_tl_rx_sectors_auth{int(AUTH)}")
        empty = [b for p in ("ftype_x_sector", "ctrl_mix", "beside_swap")
                 for b, n in wire.cov._items[f"tl_rx_pack.tl.{p}"]["bins"].items() if not n]
        dut._log.info(f"coverage bins not hit: {empty}")
        assert empty == (["items"] if AUTH else []), empty       # no room for AuthTags beside a swapped data HF
    missing = want - set(seen)
    dut._log.info(f"{len(flits)} flits, {len(rx.reqs)} requests, {len(rx.rsps)} responses, {len(want)} pairs of field "
                  f"type and start sector, missing {sorted(missing)}; {same_hf} hits on a CLOAD of the same half-flit")
    assert not missing and same_hf >= 20


# ---------------------------------------------------------------------------------------------- Tx
def mk_req(tag, cmd=ReqCmd.READ, nb=4, addr=BASE, **kw):
    is_rd = cmd_info(cmd)[0] == "none"
    f = dict(port_id=0, asi=0, auth_tag=0, src_phys_acc_id=1, dst_phys_acc_id=DST, tag=tag,
             num_beats=0 if is_rd else nb - 1, addr=addr, cmd=int(cmd), len=16 * nb - 1, attr=0xFF if is_rd else 0,
             meta_data=0, vc=0, pool=0)
    f.update(kw)
    n = 0 if is_rd else nb
    be = has_byte_enables(cmd)
    return UpliReq(**f), [UpliOrigdata(port_id=0, data=(tag << 8) | i, byte_en=0x0F0F << (8 * i) if be else ALL_BE,
                                       offset=i, last=int(i == n - 1), error=0, vc=f["vc"], pool=0) for i in range(n)]


def compress_cases():
    """(what, may be compressed after a CLOAD for (DST, BASE), arguments of mk_req)."""
    out = []
    for cmd in sorted(REQ_CMD_TO_CMP_CMD):
        for nb in range(1, 5):
            for c0 in range(0, 5 - nb):
                out.append((f"{ReqCmd(cmd).name} {64 * nb} bytes at chunk {c0}", True, dict(cmd=cmd, nb=nb, addr=BASE + 64 * c0)))
    out += [(f"address bit {b}", b < 20, dict(addr=BASE ^ (1 << b), nb=1)) for b in range(6, 57)]
    out += [(f"address bit {b}, 64-byte alignment", False, dict(addr=BASE ^ (1 << b), len=0)) for b in range(2, 6)]
    out += [(f"length {n + 1} dwords", False, dict(len=n)) for n in range(64) if n % 16 != 15]
    for b in range(8):
        out.append((f"read attribute bit {b}", False, dict(attr=0xFF ^ (1 << b))))
        out.append((f"write attribute bit {b}", False, dict(cmd=ReqCmd.WRITE, attr=1 << b)))
        out.append((f"metadata bit {b}", b < 3, dict(meta_data=1 << b)))
    out += [(f"destination bit {b}", INDEX == "src", dict(dst_phys_acc_id=DST ^ (1 << b))) for b in range(10)]
    out += [(f"source bit {b}", INDEX == "dst", dict(src_phys_acc_id=1 ^ (1 << b))) for b in range(10)]
    out += [(f"ASI {a}", True, dict(asi=a)) for a in range(1, 4)] + [(f"VC {v}", True, dict(vc=v)) for v in range(1, 4)]
    out += [(f"{ReqCmd(c).name}", False, dict(cmd=c, nb=1, len=1, attr=0x10)) for c in (ReqCmd.ATOMIC_R, ReqCmd.ATOMIC_NR)]
    out += [("vendor read", False, dict(cmd=0x09)), ("vendor write", False, dict(cmd=0x2D)),
            ("UPLI write message", False, dict(cmd=ReqCmd.UPLI_WRITE_MSG))]
    return out


async def tx_compress(dut, chk):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "fc_add", "cr_ret", "peer_shared_data", "flit_ready"):
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    cases, reqs = compress_cases(), []
    for i, (_, _, kw) in enumerate(cases):     # each case right after a request that puts the region in the cache
        reqs += [mk_req(2 * i), mk_req(2 * i + 1, **kw)]
    thrash = [mk_req(1024 + i, nb=1, addr=BASE + ((i * 7) % 5 << 20)) for i in range(200)]     # 5 regions, 4 ways
    reqs += thrash
    assert 2 * len(cases) <= 1024
    cocotb.start_soon(drive_stream(dut.clk, dut.req_valid, dut.req_ready, dut.req, [r.pack() for r, _ in reqs]))
    cocotb.start_soon(drive_stream(dut.clk, dut.orig_valid, dut.orig_ready, dut.orig, [b.pack() for _, bs in reqs for b in bs]))
    rx = RxDecoder(cache=AddrCache(rows=ROWS), index_by=INDEX)
    grant = sum(((7 if c < 2 else 31) << (c * 25)) for c in range(4))
    dut.flit_ready.value = 1
    for cyc in range(40 * len(reqs)):
        await FallingEdge(dut.clk)
        dut.fc_add.value = grant if cyc % 8 == 0 else 0
        if bits(dut.flit_valid):
            rx.push(Flit(bits(dut.flit), bool(bits(dut.flit_m0)), bool(bits(dut.flit_m1))))
        if len(rx.reqs) == len(reqs):
            break
    assert len(rx.reqs) == len(reqs), f"{len(rx.reqs)} of {len(reqs)} requests came out"
    for (h, b), got in zip(reqs, rx.reqs):
        want = req_to_tl(h, b)
        if got != want:
            chk.fail("SB-DATA-1", f"tag {h.tag}: request changed by the TL: {got} instead of {want}")
    comp = {s.field.tag: s.field.FTYPE == 0x3 for c in rx.controls for s in c.ordered() if s.is_item}
    lost = []
    for i, (what, may, _) in enumerate(cases):
        if comp[2 * i + 1] and not may:
            chk.fail("TL-FLIT-1", f"{what}: sent as a compressed request (Table 5-32)")
        if may and not comp[2 * i + 1]:
            lost.append(what)
    dut._log.info(f"{len(cases)} cases, {sum(m for _, m, _ in cases)} compressible, of these not compressed: {lost}; "
                  f"thrash: {sum(comp[1024 + i] for i in range(200))} of 200 compressed")
    assert not lost, f"compressible, but sent uncompressed (efficiency only): {lost}"


@pyuvm.test()
class RxTablesTest(BlockTest):
    BODY = staticmethod(rx_tables)


@pyuvm.test()
class RxSectorsTest(BlockTest):
    BODY = staticmethod(rx_sectors)


@pyuvm.test()
class TxCompressTest(BlockTest):
    BODY = staticmethod(tx_compress)
