"""Active UPLI sides, cycle-accurate at the falling clock edge.

Both drivers follow the same rules (and the monitor checks them on whatever is on the wire):
  connection handshake (CS 4.3) before any credit or beat; ClkReq not in the first cycle after reset;
  credits released at start-up, then returned a random delay after each received beat (back-pressure);
  TDM (CS 2.5): a beat for port p only in cycles with phase p of this side's own counter;
  a beat only with a credit of its class (VC first, then pool);
  a write's first OrigData beat with its Req, the rest on the port's following slots, credits for all
  beats taken up front; multi-beat read responses on consecutive slots of the port.

UpliOriginatorDriver takes UpliReqItems from its sequencer (non-blocking: item_done as soon as queued;
responses come back through the monitor). UpliCompleterDriver is a memory responder with knobs in the cfg (response latency, out-of-order
responses, error statuses, DataError); override make_response() for other behaviour.
"""
from __future__ import annotations

import random
from collections import deque

import cocotb
from pyuvm import ConfigDB, uvm_driver

from ualink._gen import RdrspStatus, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp, WrrspStatus
from ualink.upli.credit import POOL

from .credit import CreditRx, CreditTx
from .items import has_data
from .vif import COMP_OUT, ORIG_OUT, UpliVif


def init_line(key, addr):
    """Contents of a memory line nobody has written: deterministic per (memory, address)."""
    return random.Random(hash((key, addr)) & 0xFFFFFFFF).getrandbits(512)


class Memory:
    def __init__(self, key):
        self.key, self.lines = key, {}

    def read(self, addr):
        return self.lines.get(addr, init_line(self.key, addr))

    def write(self, addr, data, be):
        mask = 0
        for i in range(64):
            if (be >> i) & 1:
                mask |= 0xFF << (8 * i)
        self.lines[addr] = (self.read(addr) & ~mask) | (data & mask)


class _UpliDriverBase(uvm_driver):
    OUT = ()
    ME, PEER = "", ""           # "orig" / "comp": prefixes of the handshake signals

    def build_phase(self):
        self.cfg = ConfigDB().get(self, "", "cfg")
        self.rng = random.Random(self.cfg.seed)
        self.c = 0
        self.ack = 0
        np = self.cfg.num_ports
        self.np = np

    def handshake(self):
        """-> (out_en: we may return credits, up: beats may flow)."""
        v = self.vif
        v.set(f"{self.ME}_clk_req", self.c >= 2)
        peer_req, peer_ack = v.get(f"{self.PEER}_clk_req"), v.get(f"{self.PEER}_clk_ack")
        out_en = self.c >= 3 and bool(peer_ack)
        up = out_en and bool(peer_req) and bool(self.ack)
        self.ack = self.ack or peer_req
        v.set(f"{self.ME}_clk_ack", self.ack)
        return out_en, up

    def send(self, ch, beat, port, cls):
        """Drive one beat on channel ch (or idle when beat is None)."""
        self.vif.set(f"{ch}_vld", beat is not None)
        if beat is not None:
            beat.port_id, beat.pool = port, int(cls == POOL)
            self.tx[ch].spend(port, cls)
            self.vif.set(ch, beat.pack())

    async def run_phase(self):
        self.vif = UpliVif(cocotb.top, self.cfg)
        self.vif.zero(self.OUT)
        cocotb.start_soon(self.fetch())
        await self.vif.wait_reset_done()
        while True:
            self.step()
            self.c += 1
            await self.vif.edge()

    async def fetch(self):
        """Pull items from the sequencer (Originator only)."""

    def step(self):
        raise NotImplementedError


class UpliOriginatorDriver(_UpliDriverBase):
    OUT = ORIG_OUT
    ME, PEER = "orig", "comp"

    def build_phase(self):
        super().build_phase()
        cfg = self.cfg
        self.tx = {ch: CreditTx(cfg.init_hold) for ch in ("req", "orig")}
        self.rx = {ch: CreditRx(self.np, cfg.rx_bufs[ch], cfg.num_vc, self.rng, cfg.credit_delay)
                   for ch in ("rd", "wr")}
        self.q = {p: deque() for p in range(self.np)}      # (hdr, beats) not yet sent
        self.rem = {p: [] for p in range(self.np)}         # OrigData beats of the current write
        self.tags = {p: set() for p in range(self.np)}     # outstanding tags
        self.next_tag = {p: 0 for p in range(self.np)}
        self.rr = 0
        self.issued = 0

    async def fetch(self):
        while True:
            it = await self.seq_item_port.get_next_item()
            if it.port is None:
                it.port, self.rr = self.rr, (self.rr + 1) % self.np
            it.src_id = self.cfg.my_id
            self.q[it.port].append(it)
            self.seq_item_port.item_done()

    def alloc_tag(self, p):
        t = self.next_tag[p]
        while t in self.tags[p]:
            t = (t + 1) % 2048
        self.next_tag[p] = (t + 1) % 2048
        self.tags[p].add(t)
        return t

    def step(self):
        v = self.vif
        out_en, up = self.handshake()
        for ch in self.tx:
            self.tx[ch].sample(v.get(f"{ch}_cr"))
        if v.get("rd_vld"):
            b = UpliRdrsp.unpack(v.get("rd"))
            self.rx["rd"].beat(b.port_id, POOL if b.pool else b.vc)
            if b.last:
                self.tags[b.port_id].discard(b.tag)
        if v.get("wr_vld"):
            w = UpliWrrsp.unpack(v.get("wr"))
            self.rx["wr"].beat(w.port_id, POOL if w.pool else w.vc)
            self.tags[w.port_id].discard(w.tag)
        for ch in self.rx:
            v.set(f"{ch}_cr", self.rx[ch].drive(out_en))

        p = self.c % self.np
        req = orig = None
        if up and self.rem[p]:
            orig = self.rem[p].pop(0)
        if up and self.q[p] and self.rng.random() >= self.cfg.gap and len(self.tags[p]) < 2048:
            it = self.q[p][0]
            cr = self.tx["req"].pick(p, it.vc)
            co = None
            if cr is not None and has_data(it.cmd):
                # the write's first data beat goes with the Req: the OrigData slot must be free
                co = self.tx["orig"].pick(p, it.vc, it.nb) if orig is None else None
                if co is None:
                    cr = None
            if cr is not None:
                self.q[p].popleft()
                it.tag = self.alloc_tag(p)
                hdr, beats = it.to_wire()
                req = (hdr, cr)
                if beats:
                    orig = (beats[0], co)
                    self.rem[p] = [(b, co) for b in beats[1:]]
                self.issued += 1
        self.send("req", req and req[0], p, req and req[1])
        self.send("orig", orig and orig[0], p, orig and orig[1])

    def idle(self):
        return (all(not self.q[p] and not self.rem[p] and not self.tags[p] for p in range(self.np))
                and all(r.idle() for r in self.rx.values()))


class UpliCompleterDriver(_UpliDriverBase):
    OUT = COMP_OUT
    ME, PEER = "comp", "orig"

    def build_phase(self):
        super().build_phase()
        cfg = self.cfg
        self.tx = {ch: CreditTx(cfg.init_hold) for ch in ("rd", "wr")}
        self.rx = {ch: CreditRx(self.np, cfg.rx_bufs[ch], cfg.num_vc, self.rng, cfg.credit_delay)
                   for ch in ("req", "orig")}
        self.mem = {p: Memory((cfg.my_id, p)) for p in range(self.np)}
        self.reqs = {p: deque() for p in range(self.np)}
        self.data = {p: deque() for p in range(self.np)}
        self.rd_q = {p: [] for p in range(self.np)}        # [ready cycle, RdRsp beats]
        self.wr_q = {p: [] for p in range(self.np)}        # [ready cycle, WrRsp]
        self.rd_rem = {p: [] for p in range(self.np)}
        self.handled = 0

    def make_response(self, p, hdr: UpliReq, beats: list[UpliOrigdata]):
        """Memory behaviour. Returns a list of RdRsp beats or one WrRsp."""
        common = dict(port_id=0, auth_tag=0, src_phys_acc_id=hdr.dst_phys_acc_id,
                      dst_phys_acc_id=hdr.src_phys_acc_id, tag=hdr.tag, status=0, rsp_type=0, vc=hdr.vc, pool=0)
        if not has_data(hdr.cmd):
            nb = (hdr.len + 1) // 16
            return [UpliRdrsp(num_beats=nb - 1, data=self.mem[p].read(hdr.addr + 64 * i), offset=i,
                              last=int(i == nb - 1), data_error=0, **common) for i in range(nb)]
        for i, b in enumerate(beats):
            self.mem[p].write(hdr.addr + 64 * i, b.data, b.byte_en)
        return UpliWrrsp(**common)

    RD_ERR = (RdrspStatus.TARGET_ABORT, RdrspStatus.DECODE_ERROR, RdrspStatus.PROT_VIOLATION, RdrspStatus.CMPTO)
    WR_ERR = (WrrspStatus.TARGET_ABORT, WrrspStatus.DECODE_ERROR, WrrspStatus.PROT_VIOLATION, WrrspStatus.CMPTO,
              WrrspStatus.ISOLATE)

    def inject(self, r):
        """cfg.rsp_err: error status on the whole response; cfg.rd_data_err: DataError on one RdRsp beat."""
        rng, cfg = self.rng, self.cfg
        if cfg.rsp_err and rng.random() < cfg.rsp_err:
            if isinstance(r, list):
                st = int(rng.choice(self.RD_ERR))
                for b in r:
                    b.status = st
            else:
                r.status = int(rng.choice(self.WR_ERR))
        if isinstance(r, list) and cfg.rd_data_err and rng.random() < cfg.rd_data_err:
            rng.choice(r).data_error = 1
        return r

    def pick(self, q):
        """Index of the response to send next in queue q, or None."""
        if self.cfg.rsp_in_order:
            return 0 if q and q[0][0] <= self.c else None
        ready = [i for i, e in enumerate(q) if e[0] <= self.c]
        return self.rng.choice(ready) if ready else None

    def serve(self, p):
        while self.reqs[p]:
            h = self.reqs[p][0]
            n = h.num_beats + 1 if has_data(h.cmd) else 0
            if len(self.data[p]) < n:
                return
            beats = [self.data[p].popleft() for _ in range(n)]
            self.reqs[p].popleft()
            r = self.inject(self.make_response(p, h, beats))
            ready = self.c + self.rng.randint(*self.cfg.rsp_latency)
            (self.rd_q if isinstance(r, list) else self.wr_q)[p].append([ready, r])
            self.handled += 1

    def step(self):
        v = self.vif
        out_en, up = self.handshake()
        for ch in self.tx:
            self.tx[ch].sample(v.get(f"{ch}_cr"))
        if v.get("req_vld"):
            h = UpliReq.unpack(v.get("req"))
            self.rx["req"].beat(h.port_id, POOL if h.pool else h.vc)
            self.reqs[h.port_id].append(h)
        if v.get("orig_vld"):
            b = UpliOrigdata.unpack(v.get("orig"))
            self.rx["orig"].beat(b.port_id, POOL if b.pool else b.vc)
            self.data[b.port_id].append(b)
        for p in range(self.np):
            self.serve(p)
        for ch in self.rx:
            v.set(f"{ch}_cr", self.rx[ch].drive(out_en))

        p = self.c % self.np
        rd = wr = None
        if up and self.rd_rem[p]:
            rd = self.rd_rem[p].pop(0)
        elif up and self.rng.random() >= self.cfg.gap and (i := self.pick(self.rd_q[p])) is not None:
            g = self.rd_q[p][i][1]
            cls = self.tx["rd"].pick(p, g[0].vc, len(g))
            if cls is not None:
                del self.rd_q[p][i]
                rd = (g[0], cls)
                self.rd_rem[p] = [(b, cls) for b in g[1:]]
        if up and self.rng.random() >= self.cfg.gap and (i := self.pick(self.wr_q[p])) is not None:
            w = self.wr_q[p][i][1]
            cls = self.tx["wr"].pick(p, w.vc)
            if cls is not None:
                del self.wr_q[p][i]
                wr = (w, cls)
        self.send("rd", rd and rd[0], p, rd and rd[1])
        self.send("wr", wr and wr[0], p, wr and wr[1])

    def idle(self):
        return (all(not (self.reqs[p] or self.rd_q[p] or self.rd_rem[p] or self.wr_q[p]) for p in range(self.np))
                and all(r.idle() for r in self.rx.values()))
