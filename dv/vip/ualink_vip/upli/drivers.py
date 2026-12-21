"""Active UPLI sides, cycle-accurate at the falling clock edge.

Both drivers follow the rules the monitor checks (checks.py):
  connection handshake (CS 4.3) before any credit or beat; ClkReq not in the first cycle after reset;
  credits released at start-up, then returned a random delay after each received beat (back-pressure);
  TDM (CS 2.5): a beat for port p only in cycles with phase p of this side's own counter;
  a beat only with a credit of its class (VC first, then pool);
  a write's / atomic's first OrigData beat with its Req, the rest on the port's following slots, credits
  for all beats taken up front, no new write / atomic on the port until then (CS 2.7.8);
  read responses in multi-beat mode (consecutive slots) or single-beat mode (any order; CS 2.7.8);
  parity on every beat and credit return when cfg.parity (CS 3.1.1).

UpliOriginatorDriver takes UpliReqItems from its sequencer (non-blocking: item_done as soon as queued;
responses come back through the monitor). It keeps every 256 B region on one port (CS 2.7.9) and implements
Isolation Mode (CS 3.1.3). UpliCompleterDriver is a memory with knobs in the cfg (latency, ordering, error
statuses, DataError, single-beat mode, ISOLATE) and VIP atomic semantics (rules.vip_atomic); override
make_response() for other behaviour.

Error injection for negative tests: subclass and override mutate(ch, beat) / mutate_par(ch, value) or the
scheduling methods, then install the subclass with a pyuvm factory override.
"""
from __future__ import annotations

import random
from collections import deque

import cocotb
from pyuvm import ConfigDB, uvm_driver

from ualink._gen import RdrspStatus, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp, WrrspStatus
from ualink.upli.credit import POOL

from . import rules
from .credit import CreditRx, CreditTx
from .rules import has_data
from .vif import COMP_OUT, COMP_PAR, ORIG_OUT, ORIG_PAR, UpliVif

PAR_GEN = {"req": rules.req_par, "orig": rules.orig_par, "rd": rules.rd_par, "wr": rules.wr_par}


def init_line(key, addr):
    """Contents of a memory line nobody has written: deterministic per (memory, address)."""
    return random.Random(hash((key, addr)) & 0xFFFFFFFF).getrandbits(512)


def be_mask(be):
    """64-bit ByteEnable -> 512-bit bit mask."""
    m = 0
    for i in range(64):
        if (be >> i) & 1:
            m |= 0xFF << (8 * i)
    return m


class Memory:
    """64 B lines, plus the poisoned bytes of each line (written with OrigDataError)."""

    def __init__(self, key):
        self.key, self.lines, self.poison = key, {}, {}

    def read(self, addr):
        return self.lines.get(addr, init_line(self.key, addr))

    def write(self, addr, data, be, poisoned=False):
        m = be_mask(be)
        if poisoned:
            self.poison[addr] = self.poison.get(addr, 0) | m
            return
        self.lines[addr] = (self.read(addr) & ~m) | (data & m)
        if addr in self.poison:
            self.poison[addr] &= ~m

    def poisoned(self, addr, lanes):
        return bool(self.poison.get(addr, 0) & be_mask(lanes))


class _UpliDriverBase(uvm_driver):
    OUT = PAR = ()
    ME, PEER = "", ""           # "orig" / "comp": prefixes of the handshake signals

    def build_phase(self):
        self.cfg = ConfigDB().get(self, "", "cfg")
        self.rng = random.Random(self.cfg.seed)
        self.c = 0
        self.ack = 0
        self.np = self.cfg.num_ports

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

    # ------------------------------------------------------------------ error-injection hooks
    def mutate(self, ch, beat):
        """The beat about to be driven on channel ch (None: idle). Return what to drive."""
        return beat

    def mutate_par(self, ch, value):
        """The parity value about to be driven on <ch>_par or <ch>_cr_par."""
        return value

    # ------------------------------------------------------------------ drive
    def send(self, ch, beat, port, cls):
        """Drive one beat on channel ch (or idle when beat is None)."""
        if beat is not None:
            beat.port_id, beat.pool = port, int(cls == POOL)
            self.tx[ch].spend(port, cls)
        beat = self.mutate(ch, beat)
        self.vif.set(f"{ch}_vld", beat is not None)
        if beat is not None:
            self.vif.set(ch, beat.pack())
        if self.cfg.parity:
            self.vif.set(f"{ch}_par", self.mutate_par(ch, PAR_GEN[ch](beat, True) if beat is not None else 0))

    def drive_credits(self, out_en):
        for ch, rx in self.rx.items():
            bus = rx.drive(out_en)
            self.vif.set(f"{ch}_cr", bus)
            if self.cfg.parity:
                self.vif.set(f"{ch}_cr_par", self.mutate_par(f"{ch}_cr", rules.credit_par(bus)))

    async def run_phase(self):
        self.vif = UpliVif(cocotb.top, self.cfg)
        self.vif.zero(self.OUT + (self.PAR if self.cfg.parity else ()))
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
    OUT, PAR = ORIG_OUT, ORIG_PAR
    ME, PEER = "orig", "comp"

    def build_phase(self):
        super().build_phase()
        cfg = self.cfg
        self.tx = {ch: CreditTx(cfg.init_hold) for ch in ("req", "orig")}
        self.rx = {ch: CreditRx(self.np, cfg.rx_bufs[ch], cfg.num_vc, self.rng, cfg.credit_delay)
                   for ch in ("rd", "wr")}
        self.q = {p: deque() for p in range(self.np)}      # items not yet sent
        self.rem = {p: [] for p in range(self.np)}         # OrigData beats of the current write / atomic
        self.tags = {p: {} for p in range(self.np)}        # outstanding tag -> cycle issued
        self.next_tag = {p: 0 for p in range(self.np)}
        self.region = {}                                   # (dst, 256 B region) -> port
        self.rr = 0
        self.issued = 0
        self.iso = None                                    # (reason, cycle) once in Isolation Mode
        self.cmpto = 0                                     # dummy Completion Timeouts given

    def port_for(self, it):
        """CS 2.7.9: every request to one 256 B region leaves on the same port."""
        if not rules.has_address(it.cmd):
            p, self.rr = self.rr, (self.rr + 1) % self.np
            return p
        key = (it.dst_id, it.addr >> 8)
        if key not in self.region:
            self.region[key], self.rr = self.rr, (self.rr + 1) % self.np
        return self.region[key]

    async def fetch(self):
        while True:
            it = await self.seq_item_port.get_next_item()
            if it.port is None:
                it.port = self.port_for(it)
            it.src_id = self.cfg.my_id
            if self.iso is not None:
                self.cmpto += 1                 # Isolation Mode: new requests get a dummy CMPTO
            else:
                self.q[it.port].append(it)
            self.seq_item_port.item_done()

    def alloc_tag(self, p):
        t = self.next_tag[p]
        while t in self.tags[p]:
            t = (t + 1) % 2048
        self.next_tag[p] = (t + 1) % 2048
        self.tags[p][t] = self.c
        return t

    def isolate(self, reason):
        """CS 3.1.3: no new requests on any port, dummy CMPTO for everything outstanding or queued, later
        responses discarded, credits still returned. A burst already started finishes."""
        if not self.cfg.isolation or self.iso is not None:
            return
        self.iso = (reason, self.c)
        for p in range(self.np):
            self.cmpto += len(self.tags[p]) + len(self.q[p])
            self.tags[p].clear()
            self.q[p].clear()
        self.logger.info(f"Isolation Mode ({reason}) at c{self.c}: {self.cmpto} dummy CMPTO")

    def on_rsp(self, ch, r):
        if ch == "wr" and r.status == rules.ISOLATE:
            self.isolate("ISOLATE")
        elif self.iso is None and (ch == "wr" or r.last):
            self.tags[r.port_id].pop(r.tag, None)

    def step(self):
        v = self.vif
        out_en, up = self.handshake()
        for ch in self.tx:
            self.tx[ch].sample(v.get(f"{ch}_cr"))
        for ch, cls_ in (("rd", UpliRdrsp), ("wr", UpliWrrsp)):
            if v.get(f"{ch}_vld"):
                r = cls_.unpack(v.get(ch))
                self.rx[ch].beat(r.port_id, POOL if r.pool else r.vc)
                self.on_rsp(ch, r)
        if self.cfg.watchdog and self.iso is None and any(
                self.c - t > self.cfg.watchdog for p in range(self.np) for t in self.tags[p].values()):
            self.isolate("watchdog")
        self.drive_credits(out_en)

        p = self.c % self.np
        req = orig = None
        if up and self.rem[p]:
            orig = self.rem[p].pop(0)
        if up and self.q[p] and self.rng.random() >= self.cfg.gap and len(self.tags[p]) < 2048:
            req, orig = self.issue(p, orig)
        self.send("req", req and req[0], p, req and req[1])
        self.send("orig", orig and orig[0], p, orig and orig[1])

    def issue(self, p, orig):
        """Try to issue the head of port p's queue. -> (req, orig) to drive this cycle."""
        it = self.q[p][0]
        cr = self.tx["req"].pick(p, it.vc)
        co = None
        if cr is not None and has_data(it.cmd):
            # its first data beat goes with the Req; no new write while one's OrigData is incomplete
            co = self.tx["orig"].pick(p, it.vc, it.data_beats) if orig is None and not self.rem[p] else None
            if co is None:
                cr = None
        if cr is None:
            return None, orig
        self.q[p].popleft()
        it.tag = self.alloc_tag(p)
        hdr, beats = it.to_wire()
        if it.dst_id in self.cfg.no_rsp_ids:   # dropped on the way (no route): no response will come
            self.tags[p].pop(it.tag, None)
        if beats:
            orig = (beats[0], co)
            self.rem[p] = [(b, co) for b in beats[1:]]
        self.issued += 1
        return (hdr, cr), orig

    def idle(self):
        return (all(not self.q[p] and not self.rem[p] and not self.tags[p] for p in range(self.np))
                and all(r.idle() for r in self.rx.values()))


class UpliCompleterDriver(_UpliDriverBase):
    OUT, PAR = COMP_OUT, COMP_PAR
    ME, PEER = "comp", "orig"
    RD_ERR = (RdrspStatus.TARGET_ABORT, RdrspStatus.DECODE_ERROR, RdrspStatus.PROT_VIOLATION, RdrspStatus.CMPTO)
    WR_ERR = (WrrspStatus.TARGET_ABORT, WrrspStatus.DECODE_ERROR, WrrspStatus.PROT_VIOLATION, WrrspStatus.CMPTO)

    def build_phase(self):
        super().build_phase()
        cfg = self.cfg
        self.tx = {ch: CreditTx(cfg.init_hold) for ch in ("rd", "wr")}
        self.rx = {ch: CreditRx(self.np, cfg.rx_bufs[ch], cfg.num_vc, self.rng, cfg.credit_delay)
                   for ch in ("req", "orig")}
        self.mem = {p: Memory((cfg.my_id, p)) for p in range(self.np)}
        self.reqs = {p: deque() for p in range(self.np)}
        self.data = {p: deque() for p in range(self.np)}
        self.rd_q = {p: [] for p in range(self.np)}        # [ready cycle, RdRsp beats, single-beat mode]
        self.wr_q = {p: [] for p in range(self.np)}        # [ready cycle, WrRsp]
        self.rd_rem = {p: [] for p in range(self.np)}      # rest of a multi-beat response
        self.iso_sent = False
        self.handled = 0

    # ------------------------------------------------------------------ behaviour
    def make_response(self, p, hdr: UpliReq, beats: list[UpliOrigdata]):
        """Memory behaviour. Returns a list of RdRsp beats, one WrRsp, or None (no response). An error status (cfg.rsp_err, an
        unsupported atomic) means the request had no effect; error reads carry all-ones data."""
        rng, cfg = self.rng, self.cfg
        common = dict(port_id=0, auth_tag=0, src_phys_acc_id=hdr.dst_phys_acc_id,
                      dst_phys_acc_id=hdr.src_phys_acc_id, tag=hdr.tag, rsp_type=0, vc=hdr.vc, pool=0)
        kind, ch = rules.data_kind(hdr.cmd), rules.rsp_channel(hdr.cmd)
        to_rd = ch == "read" or (ch == "either" and kind == "none")
        err = bool(cfg.rsp_err) and rng.random() < cfg.rsp_err
        status = int(rng.choice(self.RD_ERR if to_rd else self.WR_ERR)) if err else 0
        base, mem = rules.line_base(hdr.addr), self.mem[p]
        old = None
        if kind == "atomic" and not err:
            old, status = self.atomic(mem, hdr, beats[0])
        elif kind == "write" and not err and rules.has_address(hdr.cmd):
            for i, b in enumerate(beats):
                mem.write(base + 64 * i, b.data, b.byte_en, poisoned=bool(b.error))
        if not to_rd:
            return UpliWrrsp(status=status, **common)
        nb = hdr.num_beats + 1 if kind != "none" else (rules.rsp_beats(hdr.cmd, hdr.addr, hdr.len, 0) or 1)
        nb = min(nb, 4)                 # an illegal request (the monitor reports it) still gets an answer
        out = []
        for i in range(nb):
            line = base + 64 * i
            data = (1 << 512) - 1 if status else (old if old is not None else mem.read(line))
            lanes = rules.read_be(hdr.addr, hdr.len, hdr.attr, i) if kind == "none" else beats[0].byte_en
            derr = int(not status and old is None and mem.poisoned(line, lanes))
            out.append(UpliRdrsp(num_beats=nb - 1, data=data, status=status, offset=i, last=int(i == nb - 1),
                                 data_error=derr, **common))
        if cfg.rd_data_err and rng.random() < cfg.rd_data_err:
            rng.choice(out).data_error = 1
        return out

    def atomic(self, mem, hdr, beat):
        """-> (old line, status), semantics in rules.vip_atomic. Unsupported or poisoned operand:
        TARGET_ABORT, no effect."""
        base = rules.line_base(hdr.addr)
        line = mem.read(base)
        new = None if beat.error else rules.vip_atomic(line, hdr.addr, hdr.attr, beat.data, beat.byte_en,
                                                       self.cfg.atomic_double)
        if new is None:
            return None, int(RdrspStatus.TARGET_ABORT)
        mem.write(base, new, rules.ALL_BE)
        return line, 0

    def serve(self, p):
        while self.reqs[p]:
            h = self.reqs[p][0]
            n = h.num_beats + 1 if has_data(h.cmd) else 0
            if len(self.data[p]) < n:
                return
            beats = [self.data[p].popleft() for _ in range(n)]
            self.reqs[p].popleft()
            r = self.make_response(p, h, beats)
            self.handled += 1
            ready = self.c + self.rng.randint(*self.cfg.rsp_latency)
            if r is None:                   # make_response() may drop a request (no response)
                continue
            if isinstance(r, list):
                single = len(r) > 1 and self.rng.random() < self.cfg.rd_single_beat
                if single:
                    for b in r:
                        b.num_beats = 0
                    self.rng.shuffle(r)
                self.rd_q[p].append([ready, r, single])
            else:
                self.wr_q[p].append([ready, r])

    def pick(self, q):
        """Index of the response to send next in queue q, or None."""
        if self.cfg.rsp_in_order:
            return 0 if q and q[0][0] <= self.c else None
        ready = [i for i, e in enumerate(q) if e[0] <= self.c]
        return self.rng.choice(ready) if ready else None

    # ------------------------------------------------------------------ one cycle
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
        self.drive_credits(out_en)

        p = self.c % self.np
        rd = self.next_rd(p) if up else None
        wr = self.next_wr(p) if up else None
        self.send("rd", rd and rd[0], p, rd and rd[1])
        self.send("wr", wr and wr[0], p, wr and wr[1])

    def next_rd(self, p):
        if self.rd_rem[p]:
            return self.rd_rem[p].pop(0)
        if self.rng.random() < self.cfg.gap or (i := self.pick(self.rd_q[p])) is None:
            return None
        _, g, single = self.rd_q[p][i]
        if single:                      # one beat at a time, credit per beat, Last on the final one sent
            cls = self.tx["rd"].pick(p, g[0].vc)
            if cls is None:
                return None
            b = g.pop(0)
            b.last = int(not g)
            if not g:
                del self.rd_q[p][i]
            return b, cls
        cls = self.tx["rd"].pick(p, g[0].vc, len(g))
        if cls is None:
            return None
        del self.rd_q[p][i]
        self.rd_rem[p] = [(b, cls) for b in g[1:]]
        return g[0], cls

    def next_wr(self, p):
        if self.cfg.isolate_at is not None and not self.iso_sent and self.c >= self.cfg.isolate_at:
            cls = self.tx["wr"].pick(p, 0)
            if cls is not None:
                self.iso_sent = True
                return UpliWrrsp(port_id=0, auth_tag=0, src_phys_acc_id=self.cfg.my_id, dst_phys_acc_id=0,
                                 tag=0, status=rules.ISOLATE, rsp_type=0, vc=0, pool=0), cls
        if self.rng.random() < self.cfg.gap or (i := self.pick(self.wr_q[p])) is None:
            return None
        w = self.wr_q[p][i][1]
        cls = self.tx["wr"].pick(p, w.vc)
        if cls is None:
            return None
        del self.wr_q[p][i]
        return w, cls

    def idle(self):
        return (all(not (self.reqs[p] or self.rd_q[p] or self.rd_rem[p] or self.wr_q[p]) for p in range(self.np))
                and all(r.idle() for r in self.rx.values()))
