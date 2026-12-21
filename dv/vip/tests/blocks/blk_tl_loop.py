"""TL acceptance: accelerator <-> accelerator loopback through two ualink_tl (tb_tl_loop).

Both accelerators issue random Reads, Writes (byte enables) and WriteFulls to the other
at the same time; they fall in a few 1 MB regions, so most go compressed after the
address-cache load, and every OKAY response is compressed. The Rx buffers are small, so
TL credits throttle the traffic. Each Completer is a memory model that handles requests in arrival
order and answers through its own tl_tx. Every read must return the data a reference
memory (updated in issue order) predicts; every write must complete. All UPLI
streams and the flit links stall randomly.
AUTH=1: authentication mode; every request and response carries a random AuthTag that must
arrive unchanged (AuthTags HFs, checked on the wire by the model decoder in auth mode).
"""
import os
import random
from collections import deque

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink_vip.tlflit.stim import ALL_BE, bits
from ualink._gen import ReqCmd, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.tl import AddrCache, Flit, RxDecoder
from ualink.tl.upli import tl_to_upli_req

SEED = int(os.environ.get("SEED", "1"))
N_REQ = int(os.environ.get("N_REQ", "300"))
REGIONS = [0x1_2345_6700_0000 + (i << 20) for i in range(6)]   # 6 x 1 MB, 8 blocks each: cache evictions
ROWS = 16
SIDES = ("a", "b")
AUTH = os.environ.get("AUTH") == "1"
M64 = (1 << 64) - 1


def rsp_tag(side: str, tag: int) -> int:
    """AuthTag of the response to request `tag` of originator `side` (0 without AUTH)."""
    return ((tag + 1) * 0x9E37_79B9_7F4A_7C15 + (17 if side == "a" else 0)) & M64 if AUTH else 0
PEER = {"a": "b", "b": "a"}
ISSUED: dict[tuple[str, int], tuple[UpliReq, list[UpliOrigdata]]] = {}   # (originator side, tag)


def init_line(addr: int) -> int:
    return random.Random(addr).getrandbits(512)


class Memory:
    def __init__(self):
        self.lines: dict[int, int] = {}

    def read(self, addr: int) -> int:
        return self.lines.get(addr, init_line(addr))

    def write(self, addr: int, data: int, be: int) -> None:
        old = self.read(addr)
        mask = 0
        for k in range(64):
            if (be >> k) & 1:
                mask |= 0xFF << (8 * k)
        self.lines[addr] = (old & ~mask) | (data & mask)


def gen_requests(rng: random.Random, n: int):
    """[(UpliReq, [UpliOrigdata])], tags 0..n-1."""
    out = []
    for tag in range(n):
        cmd = rng.choice([ReqCmd.READ, ReqCmd.READ, ReqCmd.WRITE, ReqCmd.WRITE_FULL])
        nb = rng.randint(1, 4)
        chunk0 = rng.randint(0, 4 - nb)
        addr = rng.choice(REGIONS) + 256 * rng.randint(0, 7) + 64 * chunk0
        is_rd = cmd == ReqCmd.READ
        hdr = UpliReq(port_id=0, asi=0, auth_tag=rng.getrandbits(64) if AUTH else 0, src_phys_acc_id=0, dst_phys_acc_id=0, tag=tag,
                      num_beats=0 if is_rd else nb - 1, addr=addr, cmd=cmd, len=16 * nb - 1,
                      attr=0xFF if is_rd else 0, meta_data=0, vc=rng.getrandbits(2), pool=0)
        hdr.dst_phys_acc_id = rng.choice([3, 19])       # same cache row when rows = 16
        beats = [] if is_rd else [
            UpliOrigdata(port_id=0, data=rng.getrandbits(512),
                         byte_en=rng.getrandbits(64) if cmd == ReqCmd.WRITE else ALL_BE,
                         offset=i, last=int(i == nb - 1), error=0, vc=hdr.vc, pool=0)
            for i in range(nb)]
        out.append((hdr, beats))
    return out


class QueueSource:
    """valid/ready source fed from a deque; drives on the falling edge."""

    def __init__(self, dut, name, rng, gap_p):
        self.v, self.r, self.d = getattr(dut, f"{name}_valid"), getattr(dut, f"{name}_ready"), getattr(dut, name)
        self.rng, self.gap_p = rng, gap_p
        self.q: deque[int] = deque()
        self.v.value = 0
        cocotb.start_soon(self._run(dut))

    async def _run(self, dut):
        while True:
            await FallingEdge(dut.clk)
            if not bits(dut.rst_n) or not self.q or self.rng.random() < self.gap_p:
                self.v.value = 0
                continue
            self.v.value = 1
            self.d.value = self.q[0]
            if bits(self.r):
                self.q.popleft()


class QueueSink:
    def __init__(self, dut, name, rng, ready_p, on_beat):
        self.v, self.r, self.d = getattr(dut, f"{name}_valid"), getattr(dut, f"{name}_ready"), getattr(dut, name)
        self.rng, self.ready_p, self.on_beat = rng, ready_p, on_beat
        self.r.value = 0
        cocotb.start_soon(self._run(dut))

    async def _run(self, dut):
        while True:
            await FallingEdge(dut.clk)
            rdy = bits(dut.rst_n) and self.rng.random() < self.ready_p
            self.r.value = int(rdy)
            if rdy and bits(self.v):
                self.on_beat(bits(self.d))


class Completer:
    """Memory-model Completer on side `s`: in-order, answers through its own tl_tx."""

    def __init__(self, dut, s, rng):
        self.side = s
        self.mem = Memory()
        self.reqs: deque[UpliReq] = deque()
        self.beats: deque[UpliOrigdata] = deque()
        self.rd_out = QueueSource(dut, f"{s}_rdrsp", rng, 0.2)
        self.wr_out = QueueSource(dut, f"{s}_wrrsp", rng, 0.2)
        QueueSink(dut, f"{s}_in_req", rng, 0.7, lambda v: (self.reqs.append(UpliReq.unpack(v)), self._step()))
        QueueSink(dut, f"{s}_in_orig", rng, 0.7, lambda v: (self.beats.append(UpliOrigdata.unpack(v)), self._step()))
        self.handled = 0

    def _step(self):
        while self.reqs:
            h = self.reqs[0]
            sent_h, sent_b = ISSUED[(PEER[self.side], h.tag)]
            assert h == sent_h, f"request header changed in flight:\n  sent {sent_h}\n  got  {h}"
            nb = (h.len + 1) // 16
            common = dict(port_id=0, auth_tag=rsp_tag(PEER[self.side], h.tag), src_phys_acc_id=h.dst_phys_acc_id,
                          dst_phys_acc_id=h.src_phys_acc_id, tag=h.tag, status=0, rsp_type=0, vc=h.vc, pool=0)
            if h.cmd == ReqCmd.READ:
                for i in range(nb):
                    self.rd_out.q.append(UpliRdrsp(num_beats=nb - 1, data=self.mem.read(h.addr + 64 * i), offset=i,
                                                   last=int(i == nb - 1), data_error=0, **common).pack())
            else:
                if len(self.beats) < h.num_beats + 1:
                    return
                for i in range(h.num_beats + 1):
                    b = self.beats.popleft()
                    assert b == sent_b[i], f"tag {h.tag} OrigData beat {i} changed in flight:\n  sent {sent_b[i]}\n  got  {b}"
                    self.mem.write(h.addr + 64 * i, b.data, b.byte_en)
                self.wr_out.q.append(UpliWrrsp(**common).pack())
            self.reqs.popleft()
            self.handled += 1


class Originator:
    """Issues requests on side `s` to the peer; checks the responses against `ref` (the peer's memory)."""

    def __init__(self, dut, s, rng, n):
        self.side = s
        self.ref = Memory()
        self.expect: dict[int, tuple[str, list[int]]] = {}
        self.rd_beats: dict[int, list[UpliRdrsp]] = {}
        self.done = 0
        self.req_out = QueueSource(dut, f"{s}_req", rng, 0.3)
        self.orig_out = QueueSource(dut, f"{s}_orig", rng, 0.3)
        self.hist: dict[int, list] = {}
        reqs = gen_requests(rng, n)
        for hdr, beats in reqs:
            if hdr.cmd == ReqCmd.READ:
                nb = (hdr.len + 1) // 16
                self.hist[hdr.tag] = [(h.tag, h.cmd, hex(h.addr & 0xFFF), [hex(b.byte_en) for b in bb])
                                      for h, bb in reqs[:hdr.tag]
                                      if h.cmd != ReqCmd.READ and (h.addr >> 8) == (hdr.addr >> 8)]
                self.expect[hdr.tag] = ("rd", [self.ref.read(hdr.addr + 64 * i) for i in range(nb)])
            else:
                for i, b in enumerate(beats):
                    self.ref.write(hdr.addr + 64 * i, b.data, b.byte_en)
                self.expect[hdr.tag] = ("wr", [])
            ISSUED[(s, hdr.tag)] = (hdr, beats)
            self.req_out.q.append(hdr.pack())
            self.orig_out.q.extend(b.pack() for b in beats)
        QueueSink(dut, f"{s}_in_rdrsp", rng, 0.7, self._rdrsp)
        QueueSink(dut, f"{s}_in_wrrsp", rng, 0.7, self._wrrsp)

    def _rdrsp(self, v):
        b = UpliRdrsp.unpack(v)
        kind, data = self.expect[b.tag]
        assert kind == "rd", f"read data for write tag {b.tag}"
        assert b.auth_tag == rsp_tag(self.side, b.tag), f"read response tag {b.tag}: AuthTag {b.auth_tag:#x}"
        got = self.rd_beats.setdefault(b.tag, [])
        assert b.offset == len(got) and b.num_beats == len(data) - 1 and not b.data_error and b.status == 0
        if b.data != data[b.offset]:
            diff = [k for k in range(64) if ((b.data ^ data[b.offset]) >> (8 * k)) & 0xFF]
            raise AssertionError(f"tag {b.tag} beat {b.offset}: wrong read data, bytes {diff} differ; "
                                 f"history {self.hist.get(b.tag)}")
        got.append(b)
        if len(got) == len(data):
            assert b.last
            del self.expect[b.tag]
            self.done += 1

    def _wrrsp(self, v):
        w = UpliWrrsp.unpack(v)
        kind, _ = self.expect.pop(w.tag)
        assert kind == "wr", f"write response for read tag {w.tag}"
        assert w.auth_tag == rsp_tag(self.side, w.tag), f"write response tag {w.tag}: AuthTag {w.auth_tag:#x}"
        self.done += 1


async def test_loopback(dut):
    rng = random.Random(SEED + 21)
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    dut.rst_n.value = 0
    for s in SIDES:
        getattr(dut, f"{s}_tx_stall").value = 0
    orig = {s: Originator(dut, s, random.Random(rng.random()), N_REQ) for s in SIDES}
    comp = {s: Completer(dut, s, random.Random(rng.random())) for s in SIDES}
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    flits = {s: 0 for s in SIDES}
    model_rx = {s: RxDecoder(auth=AUTH, cache=AddrCache(rows=ROWS)) for s in SIDES}   # decodes the flits that leave side s
    checked = {s: 0 for s in SIDES}
    for cyc in range(200_000):
        await FallingEdge(dut.clk)
        for s in SIDES:
            stall = rng.random() < 0.2
            getattr(dut, f"{s}_tx_stall").value = int(stall)
            if not stall and bits(getattr(dut, f"{s}_tx_valid")):
                flits[s] += 1
                rx = model_rx[s]
                rx.push(Flit(bits(getattr(dut, f"{s}_tx_flit")), bool(bits(getattr(dut, f"{s}_tx_m0"))),
                             bool(bits(getattr(dut, f"{s}_tx_m1")))))
                while checked[s] < len(rx.reqs):    # tl_tx output vs what the Originator issued
                    r = rx.reqs[checked[s]]
                    hdr, beats = tl_to_upli_req(r)
                    hdr.auth_tag = r.auth_tag if AUTH else 0
                    sent_h, sent_b = ISSUED[(s, r.tag)]
                    if (hdr, beats) != (sent_h, sent_b):
                        bad = [i for i, (x, y) in enumerate(zip(beats, sent_b)) if x != y]
                        info = [(t, ISSUED[(s, t)][0].cmd, len(ISSUED[(s, t)][1])) for t in range(r.tag + 1)]
                        raise AssertionError(f"side {s} tl_tx: request tag {r.tag} wrong on the wire: hdr ok "
                                             f"{hdr == sent_h}, beats {len(beats)}/{len(sent_b)}, bad beats {bad}, "
                                             f"byte_en {[hex(b.byte_en) for b in beats]} sent "
                                             f"{[hex(b.byte_en) for b in sent_b]}; issued {info}")
                    checked[s] += 1
            assert bits(getattr(dut, f"{s}_err")) == 0, f"side {s}: tl_rx err {bits(getattr(dut, f'{s}_err')):#x}"
        if all(o.done == N_REQ for o in orig.values()):
            break
    else:
        raise AssertionError({s: (o.done, len(o.expect)) for s, o in orig.items()})
    for s in SIDES:
        assert not orig[s].expect and comp[s].handled == N_REQ
        assert bits(getattr(dut, f"{s}_init_done")), f"side {s}: no Initial Credit Release Complete"
    ncmp = {s: sum(1 for c in model_rx[s].controls for sl in c.ordered() if type(sl.field).__name__.startswith("TlCmp"))
            for s in SIDES}
    dut._log.info(f"{N_REQ} requests each way completed in {cyc} cycles; flits a->b {flits['a']}, "
                  f"b->a {flits['b']}; compressed fields a->b {ncmp['a']}, b->a {ncmp['b']}")


# ---------------------------------------------------------------------- pyuvm tests
from ualink_vip.block import BlockTest  # noqa: E402


@pyuvm.test()
class LoopbackTest(BlockTest):
    BODY = staticmethod(test_loopback)
