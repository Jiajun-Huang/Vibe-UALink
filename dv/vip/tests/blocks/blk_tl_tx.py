"""cocotb tests for rtl/tl/tl_tx.sv (M5) against the Python model.

test_tx_vs_model: batches are preloaded with flit_ready low (tl_tx decides nothing
  while the DL holds it off), together with peer credit grants (fc_add) and local
  credit returns (cr_ret); then the flits are drained. Every flit must equal
  TxSequencer(TlTxPacker(rsp_in_order, send_init) + TxCredits + AddrCache) output,
  bit for bit including M0/M1. The cache carries over batches (hits, loads, evictions).
test_tx_streaming: inputs and flit_ready toggle randomly; a credit loop grants back
  what the decoded stream used. The stream must decode (RxDecoder, rate limits
  checked) back to the same requests (in order), read responses (in order) and write
  responses (any order).
"""
import os
import random

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink_vip.tlflit.stim import bits, drive_stream, rand_req_m5, rand_rsp_m5
from ualink.tl import AddrCache, Flit, RxDecoder, TxCredits, TxSequencer
from ualink.tl.upli import rdrsp_to_tl, req_to_tl, tl_to_upli_req, tl_to_upli_rsp, wrrsp_to_tl
from ualink.tl.packer import PackerConfig, TlTxPacker
from ualink.tl.resources import CREDIT_CLASSES, CREDIT_KEYS

SEED = int(os.environ.get("SEED", "1"))
ROWS = 16                                 # tl_tx ROW_BITS = 4
INIT = {"req_cmd": 8, "rsp_cmd": 8, "req_data": 16, "rsp_data": 16}   # tl_tx INIT_* defaults


def key_idx(vc):
    return 0 if vc is None else 1 + vc


def pack_cr(d: dict, width: int) -> int:
    """{(cls, vc): n} -> packed [class][key][width] vector (tl_fc_add_t / tl_cr_ret_t)."""
    v = 0
    for (cls, vc), n in d.items():
        v |= n << ((CREDIT_CLASSES.index(cls) * 5 + key_idx(vc)) * width)
    return v


def new_model():
    tx_cr = TxCredits()
    packer = TlTxPacker(PackerConfig(rsp_in_order=True, send_init=True, rsp_backlog=8), AddrCache(rows=ROWS), tx_cr)
    for cls, n in INIT.items():
        packer.credits.add(cls, None, n)
    return packer, tx_cr


async def reset(dut):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "flit_ready", "fc_add", "cr_ret", "peer_shared_data"):
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


async def pulse(dut, sig, d: dict, width: int, maxv: int):
    """Applies {(cls, vc): n} through a per-cycle add port, at most maxv per key per cycle."""
    d = {k: n for k, n in d.items() if n}
    while d:
        now = {k: min(n, maxv) for k, n in d.items()}
        await FallingEdge(dut.clk)
        sig.value = pack_cr(now, width)
        d = {k: n - now[k] for k, n in d.items() if n > now[k]}
    await FallingEdge(dut.clk)
    sig.value = 0


def gen_batch(rng, nreq, nrsp):
    reqs = [rand_req_m5(rng) for _ in range(nreq)]
    rsps = [rand_rsp_m5(rng) for _ in range(nrsp)]
    return reqs, [b for k, b in rsps if k == "rd"], [w for k, w in rsps if k == "wr"]


def drivers(dut, reqs, rds, wrs, rng=None, gap_p=0.0):
    return (
        drive_stream(dut.clk, dut.req_valid, dut.req_ready, dut.req, [r.hdr.pack() for r in reqs], rng, gap_p),
        drive_stream(dut.clk, dut.orig_valid, dut.orig_ready, dut.orig,
                     [b.pack() for r in reqs for b in r.beats], rng, gap_p),
        drive_stream(dut.clk, dut.rdrsp_valid, dut.rdrsp_ready, dut.rdrsp, [b.pack() for r in rds for b in r], rng, gap_p),
        drive_stream(dut.clk, dut.wrrsp_valid, dut.wrrsp_ready, dut.wrrsp, [w.pack() for w in wrs], rng, gap_p),
    )


class FlitMonitor:
    """Drives flit_ready (randomly when ready_p < 1) and collects accepted flits."""

    def __init__(self, dut, rng, ready_p=1.0, on_flit=None):
        self.dut, self.rng, self.ready_p, self.on_flit = dut, rng, ready_p, on_flit
        self.flits: list[Flit] = []
        self.enabled = False
        self.idle = 0
        cocotb.start_soon(self._run())

    async def _run(self):
        dut = self.dut
        while True:
            await FallingEdge(dut.clk)
            rdy = self.enabled and self.rng.random() < self.ready_p
            dut.flit_ready.value = int(rdy)
            if rdy and bits(dut.flit_valid):
                f = Flit(bits(dut.flit), bool(bits(dut.flit_m0)), bool(bits(dut.flit_m1)))
                self.flits.append(f)
                self.idle = 0
                if self.on_flit:
                    self.on_flit(f)
            else:
                self.idle += 1

    async def wait_quiet(self, cycles=40, limit=50000):
        for _ in range(limit):
            await FallingEdge(self.dut.clk)
            if self.idle >= cycles:
                return
        raise AssertionError("flit stream never went quiet")


def show(f: Flit) -> str:
    return f"m0={int(f.m0)} m1={int(f.m1)} lo={f.lower:064x}\n          up={f.upper:064x}"


def batch_needs(reqs, rds, wrs) -> dict:
    tl_r = [req_to_tl(r.hdr, r.beats) for r in reqs]
    tl_s = [rdrsp_to_tl(r) for r in rds] + [wrrsp_to_tl(w) for w in wrs]
    return {"req_cmd": len(tl_r), "req_data": sum(r.beats for r in tl_r),
            "rsp_cmd": len(tl_s), "rsp_data": sum(r.beats for r in tl_s)}


async def test_tx_vs_model(dut):
    rng = random.Random(SEED)
    await reset(dut)
    mon = FlitMonitor(dut, rng, ready_p=0.7)
    packer, tx_cr = new_model()
    seq = TxSequencer(packer)
    rx = RxDecoder(cache=AddrCache(rows=ROWS))
    total = 0
    for batch in range(40):
        reqs, rds, wrs = gen_batch(rng, rng.randint(0, 10), rng.randint(0, 16))
        mon.enabled = False
        await FallingEdge(dut.clk)
        # peer grants: random VC credits, pool credits topped up to what the batch needs
        grants = {}
        need = batch_needs(reqs, rds, wrs)
        for cls in CREDIT_CLASSES:
            for vc in range(4):
                grants[(cls, vc)] = rng.randint(0, 2 if cls.endswith("cmd") else 5)
            grants[(cls, None)] = max(0, need[cls] - tx_cr.cnt[(cls, None)])
        returns = {(cls, vc): rng.randint(0, 4) for cls in CREDIT_CLASSES for vc in CREDIT_KEYS
                   if rng.random() < 0.15}
        await pulse(dut, dut.fc_add, grants, 5, 31)
        await pulse(dut, dut.cr_ret, returns, 2, 3)
        for k, n in grants.items():
            tx_cr.grant(*k, n)
        for k, n in returns.items():
            if n:
                packer.credits.add(*k, n)
        # responses enter tl_tx in arrival order: all reads, then all writes
        d_req, d_orig, d_rd, d_wr = drivers(dut, reqs, rds, wrs)
        t = [cocotb.start_soon(d_req), cocotb.start_soon(d_orig)]
        await d_rd
        await d_wr
        for x in t:
            await x
        for r in reqs:
            packer.push_req(req_to_tl(r.hdr, r.beats))
        for r in rds:
            packer.push_rsp(rdrsp_to_tl(r))
        for w in wrs:
            packer.push_rsp(wrrsp_to_tl(w))
        exp = seq.run()
        mon.flits.clear()
        mon.idle = 0
        mon.enabled = True
        await mon.wait_quiet()
        got = list(mon.flits)
        for i, (g, e) in enumerate(zip(got, exp)):
            if g != e:
                ctx = "\n".join(f"    {j}: {x.labels}" for j, x in enumerate(exp[max(0, i - 6):i + 3], max(0, i - 6)))
                raise AssertionError(f"batch {batch} flit {i} ({e.labels}):\n  rtl   {show(g)}\n  model {show(e)}\n{ctx}")
        if len(got) != len(exp):
            st = {n: bits(getattr(dut, n)) for n in ("pend_q", "hold_q", "dq_cnt", "seg_cnt", "req_cnt", "rsp_cnt",
                                                     "fv_q", "origf_v", "rddf_v", "bidx_q", "avail", "take")}
            dut._log.error(f"state at stall: {st}, seg={bits(dut.seg):#x}")
        assert len(got) == len(exp), f"batch {batch}: {len(got)} flits from RTL, {len(exp)} from the model"
        rx.feed(got)
        total += len(got)
    assert rx.drained()
    ncmp = sum(1 for c in rx.controls for s in c.ordered() if type(s.field).__name__ == "TlCmpReq")
    dut._log.info(f"{total} flits matched the model; {len(rx.reqs)} requests ({ncmp} compressed), "
                  f"{len(rx.rsps)} responses, {len(rx.credits)} credit returns, {len(rx.messages)} messages")


def norm_rsp(u):
    """Compressed (OKAY) responses carry no SrcAccID on the wire; Table 5-30: driven 0 on UPLI."""
    for b in (u if isinstance(u, list) else [u]):
        if b.status == 0:
            b.src_phys_acc_id = 0
    return u


async def test_tx_streaming(dut):
    rng = random.Random(SEED + 100)
    await reset(dut)
    rx = RxDecoder(cache=AddrCache(rows=ROWS))
    seen = {"items": 0}
    owed: dict = {}

    def on_flit(f):
        # the peer returns the credits of every item it has decoded
        n0r, n0s = len(rx.reqs), len(rx.rsps)
        rx.push(f)
        for r in rx.reqs[n0r:]:
            k = None if r.pool else r.vc
            owed[("req_cmd", k)] = owed.get(("req_cmd", k), 0) + 1
            owed[("req_data", k)] = owed.get(("req_data", k), 0) + r.beats
        for r in rx.rsps[n0s:]:
            k = None if r.pool else r.vc
            owed[("rsp_cmd", k)] = owed.get(("rsp_cmd", k), 0) + 1
            owed[("rsp_data", k)] = owed.get(("rsp_data", k), 0) + r.beats

    async def granter():
        await pulse(dut, dut.fc_add, {("req_cmd", None): 4, ("req_data", None): 8, ("rsp_cmd", None): 6,
                                      ("rsp_data", None): 10, ("req_cmd", 1): 2, ("req_data", 1): 4,
                                      ("rsp_cmd", 2): 2, ("rsp_data", 2): 4}, 5, 31)
        while True:
            await FallingEdge(dut.clk)
            if owed and rng.random() < 0.3:
                d = dict(owed)
                owed.clear()
                await pulse(dut, dut.fc_add, d, 5, 31)

    cocotb.start_soon(granter())
    mon = FlitMonitor(dut, rng, ready_p=0.6, on_flit=on_flit)
    mon.enabled = True
    reqs, rds, wrs = gen_batch(rng, 300, 400)
    t = [cocotb.start_soon(d) for d in drivers(dut, reqs, rds, wrs, rng, gap_p=0.3)]
    for x in t:
        await x
    await mon.wait_quiet(cycles=200)
    assert rx.drained()
    assert [tl_to_upli_req(r) for r in rx.reqs] == [tl_to_upli_req(req_to_tl(r.hdr, r.beats)) for r in reqs]
    rd_got = [norm_rsp(tl_to_upli_rsp(r)) for r in rx.rsps if r.is_read]
    wr_got = [norm_rsp(tl_to_upli_rsp(r)) for r in rx.rsps if not r.is_read]
    assert rd_got == [norm_rsp(tl_to_upli_rsp(rdrsp_to_tl(r))) for r in rds]
    # write responses in one control HF may sit out of arrival order (a compressed one fills a
    # gap below an uncompressed one); responses may be delivered in any order (5.7)
    wr_exp = [norm_rsp(tl_to_upli_rsp(wrrsp_to_tl(w))) for w in wrs]
    assert sorted(map(repr, wr_got)) == sorted(map(repr, wr_exp))
    assert any(m.mtype == 0x01 for _, m in rx.messages), "no Initial Credit Release Complete message"
    dut._log.info(f"{len(mon.flits)} flits, {len(reqs)} requests, {len(rds) + len(wrs)} responses")


# ----------------------------------------------------------------------------- 5.4 efficiency
from ualink._gen import ReqCmd, TlMsg, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp  # noqa: E402
from ualink.tl import TlMessage  # noqa: E402
from ualink_vip.tlflit.stim import ALL_BE, Req  # noqa: E402

TABLE_EFF = 1280 / 1344          # Tables 5-18, 5-20, 5-22 (no authentication)
EFF_REGION = 0x7_0000_0000


class CountingRx(RxDecoder):
    """RxDecoder that counts the HFs holding request / response data."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.ndata = 0

    def _take_data(self, raw, is_msg, idx):
        if not (is_msg and TlMessage.unpack(raw).mtype != TlMsg.DATA_POISONED):
            self.ndata += 1
        super()._take_data(raw, is_msg, idx)


def req256(tag: int, write: bool) -> Req:
    """Compressible 256-byte Read or WriteFull to one region / destination (Table 5-32)."""
    hdr = UpliReq(port_id=0, asi=0, auth_tag=0, src_phys_acc_id=1, dst_phys_acc_id=5, tag=tag,
                  num_beats=3 if write else 0, addr=EFF_REGION + 256 * (tag % 4096),
                  cmd=ReqCmd.WRITE_FULL if write else ReqCmd.READ, len=63, attr=0x00 if write else 0xFF,
                  meta_data=0, vc=0, pool=0)
    beats = [UpliOrigdata(port_id=0, data=random.Random(tag).getrandbits(512), byte_en=ALL_BE, offset=i,
                          last=int(i == 3), error=0, vc=0, pool=0) for i in range(4)] if write else []
    return Req(hdr, beats)


def rdrsp256(tag: int) -> list:
    return [UpliRdrsp(port_id=0, auth_tag=0, src_phys_acc_id=5, dst_phys_acc_id=1, tag=tag, status=0, rsp_type=0,
                      vc=0, pool=0, num_beats=3, data=random.Random(~tag).getrandbits(512), offset=i,
                      last=int(i == 3), data_error=0) for i in range(4)]


def wrrsp_ok(tag: int):
    return UpliWrrsp(port_id=0, auth_tag=0, src_phys_acc_id=5, dst_phys_acc_id=1, tag=tag, status=0, rsp_type=0,
                     vc=0, pool=0)


async def run_efficiency(dut, name, reqs, rds, wrs):
    await reset(dut)
    rx = CountingRx(cache=AddrCache(rows=ROWS))
    per_flit: list[int] = []
    cycles: list[int] = []
    cyc = {"n": 0}

    bubbles = []

    async def count_cycles():
        while True:
            await FallingEdge(dut.clk)
            cyc["n"] += 1
            if os.environ.get("EFF_DEBUG") and 200 < cyc["n"] < 400 and not bits(dut.flit_valid):
                bubbles.append({n: bits(getattr(dut, n)) for n in (
                    "pend_q", "hold_q", "dq_cnt", "seg_cnt", "origf_v", "rddf_v", "req_cnt", "rsp_cnt", "half_q",
                    "bidx_q")})

    def on_flit(f):
        n0 = rx.ndata
        rx.push(f)
        per_flit.append(rx.ndata - n0)
        cycles.append(cyc["n"])

    cocotb.start_soon(count_cycles())
    await pulse(dut, dut.fc_add, {("req_cmd", None): 31, ("req_data", None): 31,
                                  ("rsp_cmd", None): 31, ("rsp_data", None): 31}, 5, 31)
    for _ in range(25):   # ~775 credits of each class: more than the run needs
        await pulse(dut, dut.fc_add, {("req_cmd", None): 30, ("req_data", None): 30,
                                      ("rsp_cmd", None): 30, ("rsp_data", None): 30}, 5, 31)
    mon = FlitMonitor(dut, random.Random(0), ready_p=1.0, on_flit=on_flit)
    mon.enabled = True
    for d in [cocotb.start_soon(x) for x in drivers(dut, reqs, rds, wrs)]:
        await d
    await mon.wait_quiet()
    assert rx.drained() and len(rx.reqs) == len(reqs) and len(rx.rsps) == len(rds) + len(wrs)
    # steady state: leave out the first and last 5 % of the flits (cache load, init, tail)
    k = len(per_flit) // 20
    win = per_flit[k:len(per_flit) - k]
    eff = sum(win) / (2 * len(win))
    rate = len(win) / (cycles[len(per_flit) - k - 1] - cycles[k] + 1)
    total = sum(per_flit) / (2 * len(per_flit))
    if os.environ.get("EFF_DEBUG"):
        summ = []
        for c in rx.controls:
            kinds = [type(sl.field).__name__.replace("Tl", "")[:6] for sl in c.ordered()]
            summ.append(",".join(kinds) or "-")
        dut._log.info("controls: " + " | ".join(summ))
        dut._log.info("data/flit: " + "".join(str(x) for x in per_flit))
        for x in bubbles[:8]:
            dut._log.info(f"bubble: {x}")
    dut._log.info(f"{name}: {len(per_flit)} flits; steady-state efficiency {eff:.4f} "
                  f"(table {TABLE_EFF:.4f}), whole run {total:.4f}; {rate:.3f} flits/cycle")
    assert eff >= TABLE_EFF, f"{name}: efficiency {eff:.4f} below the table's {TABLE_EFF:.4f}"
    assert rate >= 0.99, f"{name}: {rate:.3f} flits/cycle, not line rate"


async def test_eff_writefulls(dut):
    """Tables 5-17 / 5-18: compressed 256-byte WriteFulls and compressed write responses."""
    n = 150
    await run_efficiency(dut, "WriteFulls (5-18)", [req256(t, True) for t in range(n)], [],
                         [wrrsp_ok(t) for t in range(n)])


async def test_eff_reads(dut):
    """Table 5-20: compressed 256-byte Reads and compressed 4-beat read responses."""
    n = 150
    await run_efficiency(dut, "Reads (5-20)", [req256(t, False) for t in range(n)],
                         [rdrsp256(t) for t in range(n)], [])


async def test_eff_mixed(dut):
    """Table 5-22: Reads and WriteFulls, read and write responses, all compressed."""
    n = 150
    await run_efficiency(dut, "Mixed (5-22)", [req256(t, t % 2 == 1) for t in range(n)],
                         [rdrsp256(t) for t in range(0, n, 2)], [wrrsp_ok(t) for t in range(1, n, 2)])


# ---------------------------------------------------------------------- pyuvm tests
from ualink_vip.block import BlockTest  # noqa: E402


@pyuvm.test()
class TxVsModelTest(BlockTest):
    BODY = staticmethod(test_tx_vs_model)


@pyuvm.test()
class TxStreamingTest(BlockTest):
    BODY = staticmethod(test_tx_streaming)


@pyuvm.test()
class EffWritefullsTest(BlockTest):
    BODY = staticmethod(test_eff_writefulls)


@pyuvm.test()
class EffReadsTest(BlockTest):
    BODY = staticmethod(test_eff_reads)


@pyuvm.test()
class EffMixedTest(BlockTest):
    BODY = staticmethod(test_eff_mixed)
