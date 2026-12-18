"""Accelerator-side UPLI agent for the station tests (CS chapter 2, 4.3).

One Agent drives both UPLI interfaces of a station, cycle by cycle at the falling edge:
  interface O: the accelerator's Originator. Sends Req + OrigData, receives RdRsp + WrRsp.
  interface C: the accelerator's Completer.  Receives Req + OrigData, sends RdRsp + WrRsp.
Rules followed (and so exercised in the station): connection handshake before any beat or credit;
TDM (port p only in cycles with phase p); a beat only with a credit of its class; a write's first
OrigData beat with its Req and the rest contiguous, credits for all taken up front; multi-beat read
responses contiguous. Credits for what the station sends are released at start-up and returned with a
random delay after each beat, which back-pressures the station.
"""
from __future__ import annotations

import random
from collections import deque

from ualink._gen import ReqCmd, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp

POOL = 4


def credit_bus(init_done, groups):
    """upli_credit_t value. groups: {port: (cls, n)}."""
    vld = pool = vc = num = 0
    for p, (cls, n) in groups.items():
        vld |= 1 << p
        if cls == POOL:
            pool |= 1 << p
        else:
            vc |= cls << (2 * p)
        num |= (n - 1) << (2 * p)
    idn = sum(1 << p for p, d in enumerate(init_done) if d)
    return (idn << 24) | (vld << 20) | (pool << 16) | (vc << 8) | num


def parse_credit_bus(v):
    """-> (init_done[4], [(port, cls, n)])"""
    idn, vld, pool, vc, num = (v >> 24) & 15, (v >> 20) & 15, (v >> 16) & 15, (v >> 8) & 255, v & 255
    out = []
    for p in range(4):
        if (vld >> p) & 1:
            cls = POOL if (pool >> p) & 1 else (vc >> (2 * p)) & 3
            out.append((p, cls, ((num >> (2 * p)) & 3) + 1))
    return [bool((idn >> p) & 1) for p in range(4)], out


class CreditTx:
    """Credits the station released to us for one of its inbound channels."""

    def __init__(self, name, init_hold=4):
        self.name = name
        self.cnt = [[0] * 5 for _ in range(4)]
        self.hold = [0] * 4
        self.ready = [False] * 4
        self.init_hold = init_hold

    def sample(self, v):
        idn, groups = parse_credit_bus(v)
        for p, cls, n in groups:
            self.cnt[p][cls] += n
        for p in range(4):
            if not self.ready[p]:
                self.hold[p] = self.hold[p] + 1 if idn[p] else 0
                self.ready[p] = self.hold[p] >= self.init_hold

    def pick(self, p, vc, n=1):
        """Credit class for n beats of VC vc on port p: the VC's credits, else pool; None if neither."""
        if not self.ready[p]:
            return None
        if self.cnt[p][vc] >= n:
            return vc
        if self.cnt[p][POOL] >= n:
            return POOL
        return None

    def spend(self, p, cls):
        assert self.cnt[p][cls] > 0, f"{self.name}: no credit"
        self.cnt[p][cls] -= 1


class CreditRx:
    """Our receive buffers for one channel the station sends on: release, track, return."""

    def __init__(self, name, np, pool, vc, num_vc, rng, max_delay):
        self.name, self.np, self.rng, self.max_delay = name, np, rng, max_delay
        self.cap = [vc if v < num_vc else 0 for v in range(4)] + [pool]
        self.init_q = {p: [] for p in range(np)}
        for p in range(np):
            for cls, n in enumerate(self.cap):
                while n > 0:
                    self.init_q[p].append((cls, min(4, n)))
                    n -= min(4, n)
        self.init_done = [False] * 4
        self.granted = [[0] * 5 for _ in range(4)]
        self.frees = {p: [] for p in range(np)}      # [ready_cycle, cls]
        self.c = 0

    def beat(self, p, cls):
        assert p < self.np, f"{self.name}: beat for port {p}"
        assert self.granted[p][cls] > 0, f"{self.name}: beat on port {p} class {cls} without a credit"
        self.granted[p][cls] -= 1
        self.frees[p].append([self.c + self.rng.randint(0, self.max_delay), cls])

    def drive(self, en):
        groups = {}
        if en:
            for p in range(self.np):
                if self.init_q[p]:
                    groups[p] = self.init_q[p].pop(0)
                elif not self.init_done[p]:
                    self.init_done[p] = True
                else:
                    ready = [f for f in self.frees[p] if f[0] <= self.c]
                    if ready:
                        cls = ready[0][1]
                        take = [f for f in ready if f[1] == cls][:4]
                        for f in take:
                            self.frees[p].remove(f)
                        groups[p] = (cls, len(take))
            for p, (cls, n) in groups.items():
                self.granted[p][cls] += n
        self.c += 1
        return credit_bus(self.init_done, groups)

    def idle(self):
        return all(not self.frees[p] and not self.init_q[p] for p in range(self.np))


def init_line(key, addr):
    return random.Random(hash((key, addr)) & 0xFFFFFFFF).getrandbits(512)


class Memory:
    def __init__(self, key):
        self.key = key
        self.lines = {}

    def read(self, addr):
        return self.lines.get(addr, init_line(self.key, addr))

    def write(self, addr, data, be):
        old = self.read(addr)
        mask = 0
        for i in range(64):
            if (be >> i) & 1:
                mask |= 0xFF << (8 * i)
        self.lines[addr] = (old & ~mask) | (data & mask)


ALL_BE = (1 << 64) - 1


def regions(src_id):
    """Address regions an originator uses in any destination's memory: disjoint per originator, so each
    originator's reference model of a destination memory is exact."""
    return [0x1_2345_6700_0000 + (src_id << 28) + (i << 20) for i in range(6)]


def gen_requests(rng, n, port, src_id, dst_ids):
    out = []
    for tag in range(n):
        cmd = rng.choice([ReqCmd.READ, ReqCmd.READ, ReqCmd.WRITE, ReqCmd.WRITE_FULL])
        nb = rng.randint(1, 4)
        chunk0 = rng.randint(0, 4 - nb)
        addr = rng.choice(regions(src_id)) + 256 * rng.randint(0, 7) + 64 * chunk0
        is_rd = cmd == ReqCmd.READ
        vc = rng.getrandbits(2)
        hdr = UpliReq(port_id=port, asi=0, auth_tag=0, src_phys_acc_id=src_id, dst_phys_acc_id=rng.choice(dst_ids),
                      tag=tag, num_beats=0 if is_rd else nb - 1, addr=addr, cmd=cmd, len=16 * nb - 1,
                      attr=0xFF if is_rd else 0, meta_data=0, vc=vc, pool=0)
        beats = [] if is_rd else [
            UpliOrigdata(port_id=port, data=rng.getrandbits(512),
                         byte_en=rng.getrandbits(64) if cmd == ReqCmd.WRITE else ALL_BE,
                         offset=i, last=int(i == nb - 1), error=0, vc=vc, pool=0)
            for i in range(nb)]
        out.append((hdr, beats))
    return out


def norm(x):
    """A beat as the far side sees it: PortID and credit class are per hop."""
    y = type(x).unpack(x.pack())
    y.port_id = 0
    y.pool = 0
    return y


WRRSP_ISOLATE = 0xF
POISONED = set()        # (accelerator ID, port, 64 B line address) written with poisoned data


def reset_poison():
    POISONED.clear()


class Agent:
    """s: signal prefix; my_id: this accelerator's Physical Accelerator ID; dst_ids: IDs it sends to
    (equally likely); dead_ids: of those, IDs nobody answers (the switch drops them).

    The Originator implements Isolation Mode (CS 3.1.3): on an ISOLATE Write Response from the station, or
    when a request has waited `watchdog` cycles for its response (None: no watchdog), it isolates all ports:
    no new requests (bursts already started finish), a dummy Completion Timeout for every outstanding
    request (counted in cmpto), responses from the station discarded (their credits still returned)."""

    def __init__(self, dut, s, my_id, dst_ids, np, n_req, caps, rng, issued, gap=0.2, max_delay=6, dead_ids=(),
                 watchdog=None, start_at=0):
        """start_at: no new request before this cycle (firmware configures the station first)."""
        self.dut, self.s, self.my_id, self.np, self.rng = dut, s, my_id, np, rng
        self.start_at = start_at
        self.issued = issued                      # shared: (src id, port, tag) -> (hdr, beats)
        self.gap = gap
        self.c = 0
        # credits the station gives us (its inbound buffers)
        self.tx = {ch: CreditTx(f"{s}.{ch}") for ch in ("o_req", "o_orig", "c_rd", "c_wr")}
        # our buffers for what the station sends us
        self.rx = {ch: CreditRx(f"{s}.{ch}", np, caps[ch][0], caps[ch][1], 4, rng, max_delay)
                   for ch in ("c_req", "c_orig", "o_rd", "o_wr")}
        self.o_ack = self.c_ack = 0
        # Originator per port
        self.reqs = {p: deque(gen_requests(rng, n_req, p, my_id, list(dst_ids))) for p in range(np)}
        self.ref = {}                                               # (dst id, port) -> model of its memory
        self.expect = {p: {} for p in range(np)}
        self.rd_got = {p: {} for p in range(np)}
        self.done = {p: 0 for p in range(np)}
        self.n_exp = {p: 0 for p in range(np)}                      # requests that get a response
        self.sent_to = {}                                           # (dst id, port) -> requests
        self.o_rem = {p: [] for p in range(np)}                     # OrigData beats still to send
        self.rd_addr = {}                                           # (port, tag) -> (dst id, address)
        self.watchdog = watchdog
        self.t_out = {p: {} for p in range(np)}                     # tag -> cycle issued (outstanding)
        self.iso = None                                             # (reason, cycle) once isolated
        self.cmpto = {p: 0 for p in range(np)}                      # dummy Completion Timeouts
        self.discarded = 0                                          # responses dropped in isolation
        for p in range(np):
            for hdr, beats in self.reqs[p]:
                d = hdr.dst_phys_acc_id
                self.sent_to[(d, p)] = self.sent_to.get((d, p), 0) + 1
                issued[(my_id, p, hdr.tag)] = (norm(hdr), [norm(b) for b in beats])
                if d in dead_ids:
                    continue
                ref = self.ref.setdefault((d, p), Memory((d, p)))
                nb = (hdr.len + 1) // 16
                self.n_exp[p] += 1
                if hdr.cmd == ReqCmd.READ:
                    self.expect[p][hdr.tag] = ("rd", [ref.read(hdr.addr + 64 * i) for i in range(nb)])
                    self.rd_addr[(p, hdr.tag)] = (d, hdr.addr)
                else:
                    for i, b in enumerate(beats):
                        ref.write(hdr.addr + 64 * i, b.data, b.byte_en)
                    self.expect[p][hdr.tag] = ("wr", [])
        # Completer per port
        self.mem = {p: Memory((my_id, p)) for p in range(np)}
        self.n_in = {p: 0 for p in range(np)}                       # requests to expect (set by the test)
        self.c_reqs = {p: deque() for p in range(np)}
        self.c_beats = {p: deque() for p in range(np)}
        self.rd_q = {p: deque() for p in range(np)}                 # groups of RdRsp beats
        self.wr_q = {p: deque() for p in range(np)}
        self.rd_rem = {p: [] for p in range(np)}
        self.handled = {p: 0 for p in range(np)}
        self.poisoned = 0                                           # OrigData beats received poisoned

    def sig(self, name):
        return getattr(self.dut, f"{self.s}_{name}")

    def v(self, name):
        return int(self.sig(name).value)

    def reset_outputs(self):
        for n in ("o_orig_clk_req", "o_orig_clk_ack", "c_comp_clk_req", "c_comp_clk_ack", "o_req_vld",
                  "o_orig_vld", "c_rd_vld", "c_wr_vld", "o_req", "o_orig", "c_rd", "c_wr",
                  "c_req_cr", "c_orig_cr", "o_rd_cr", "o_wr_cr"):
            self.sig(n).value = 0

    # ------------------------------------------------------------------ one cycle
    def step(self):
        c, np = self.c, self.np
        # connection handshakes (we are Originator on O, Completer on C)
        self.sig("o_orig_clk_req").value = int(c >= 2)
        self.sig("c_comp_clk_req").value = int(c >= 2)
        o_req_q, o_ack_p = self.v("o_comp_clk_req"), self.v("o_comp_clk_ack")
        c_req_q, c_ack_p = self.v("c_orig_clk_req"), self.v("c_orig_clk_ack")
        o_out = c >= 3 and o_ack_p
        o_up = o_out and o_req_q and self.o_ack
        c_out = c >= 3 and c_ack_p
        c_up = c_out and c_req_q and self.c_ack
        self.o_ack = self.o_ack or o_req_q
        self.c_ack = self.c_ack or c_req_q
        self.sig("o_orig_clk_ack").value = self.o_ack
        self.sig("c_comp_clk_ack").value = self.c_ack
        # credits from the station
        for ch in self.tx:
            self.tx[ch].sample(self.v(f"{ch}_cr"))
        # beats from the station (valid for the next rising edge)
        if self.v("c_req_vld"):
            h = UpliReq.unpack(self.v("c_req"))
            self.rx["c_req"].beat(h.port_id, POOL if h.pool else h.vc)
            self.c_reqs[h.port_id].append(h)
        if self.v("c_orig_vld"):
            b = UpliOrigdata.unpack(self.v("c_orig"))
            self.rx["c_orig"].beat(b.port_id, POOL if b.pool else b.vc)
            self.c_beats[b.port_id].append(b)
        if self.v("o_rd_vld"):
            b = UpliRdrsp.unpack(self.v("o_rd"))
            self.rx["o_rd"].beat(b.port_id, POOL if b.pool else b.vc)
            self.on_rdrsp(b)
        if self.v("o_wr_vld"):
            w = UpliWrrsp.unpack(self.v("o_wr"))
            self.rx["o_wr"].beat(w.port_id, POOL if w.pool else w.vc)
            self.on_wrrsp(w)
        for p in range(np):
            self.complete(p)
        if self.iso is None and self.watchdog is not None and \
                any(c - t > self.watchdog for p in range(np) for t in self.t_out[p].values()):
            self.isolate("watchdog")
        # credit returns for our buffers
        self.sig("c_req_cr").value = self.rx["c_req"].drive(c_out)
        self.sig("c_orig_cr").value = self.rx["c_orig"].drive(c_out)
        self.sig("o_rd_cr").value = self.rx["o_rd"].drive(o_out)
        self.sig("o_wr_cr").value = self.rx["o_wr"].drive(o_out)
        # our beats, TDM phase p
        p = c % np
        self.issue_o(p, o_up)
        self.issue_c(p, c_up)
        self.c += 1

    def issue_o(self, p, up):
        req = orig = None
        if up and self.o_rem[p]:
            b, cls = self.o_rem[p].pop(0)
            orig = (b, cls)
        if up and self.reqs[p] and self.c >= self.start_at and self.rng.random() >= self.gap:
            hdr, beats = self.reqs[p][0]
            cr = self.tx["o_req"].pick(p, hdr.vc)
            if cr is not None:
                if not beats:
                    req = (hdr, cr)
                elif not self.o_rem[p] and orig is None:
                    co = self.tx["o_orig"].pick(p, hdr.vc, len(beats))
                    if co is not None:
                        req = (hdr, cr)
                        orig = (beats[0], co)
                        self.o_rem[p] = [(b, co) for b in beats[1:]]
            if req is not None:
                self.reqs[p].popleft()
                if hdr.tag in self.expect[p]:
                    self.t_out[p][hdr.tag] = self.c
        self.sig("o_req_vld").value = int(req is not None)
        if req is not None:
            h, cls = req
            h.port_id, h.pool = p, int(cls == POOL)
            self.tx["o_req"].spend(p, cls)
            self.sig("o_req").value = h.pack()
        self.sig("o_orig_vld").value = int(orig is not None)
        if orig is not None:
            b, cls = orig
            b.port_id, b.pool = p, int(cls == POOL)
            self.tx["o_orig"].spend(p, cls)
            self.sig("o_orig").value = b.pack()

    def issue_c(self, p, up):
        rd = wr = None
        if up and self.rd_rem[p]:
            rd = self.rd_rem[p].pop(0)
        elif up and self.rd_q[p] and self.rng.random() >= self.gap:
            g = self.rd_q[p][0]
            cls = self.tx["c_rd"].pick(p, g[0].vc, len(g))
            if cls is not None:
                self.rd_q[p].popleft()
                rd = (g[0], cls)
                self.rd_rem[p] = [(b, cls) for b in g[1:]]
        if up and self.wr_q[p] and self.rng.random() >= self.gap:
            w = self.wr_q[p][0]
            cls = self.tx["c_wr"].pick(p, w.vc)
            if cls is not None:
                self.wr_q[p].popleft()
                wr = (w, cls)
        self.sig("c_rd_vld").value = int(rd is not None)
        if rd is not None:
            b, cls = rd
            b.port_id, b.pool = p, int(cls == POOL)
            self.tx["c_rd"].spend(p, cls)
            self.sig("c_rd").value = b.pack()
        self.sig("c_wr_vld").value = int(wr is not None)
        if wr is not None:
            w, cls = wr
            w.port_id, w.pool = p, int(cls == POOL)
            self.tx["c_wr"].spend(p, cls)
            self.sig("c_wr").value = w.pack()

    # ------------------------------------------------------------------ Completer (memory)
    def complete(self, p):
        while self.c_reqs[p]:
            h = self.c_reqs[p][0]
            sent_h, sent_b = self.issued[(h.src_phys_acc_id, p, h.tag)]
            assert h.dst_phys_acc_id == self.my_id, f"{self.s} port {p}: request for accelerator {h.dst_phys_acc_id}"
            assert norm(h) == sent_h, f"{self.s} port {p}: request changed in flight:\n sent {sent_h}\n got  {norm(h)}"
            nb = (h.len + 1) // 16
            common = dict(port_id=0, auth_tag=0, src_phys_acc_id=h.dst_phys_acc_id,
                          dst_phys_acc_id=h.src_phys_acc_id, tag=h.tag, status=0, rsp_type=0, vc=h.vc, pool=0)
            if h.cmd == ReqCmd.READ:
                self.rd_q[p].append([UpliRdrsp(num_beats=nb - 1, data=self.mem[p].read(h.addr + 64 * i), offset=i,
                                               last=int(i == nb - 1), data_error=0, **common) for i in range(nb)])
            else:
                if len(self.c_beats[p]) < h.num_beats + 1:
                    return
                for i in range(h.num_beats + 1):
                    b = self.c_beats[p].popleft()
                    nb_ = norm(b)
                    if nb_.error and not sent_b[i].error:
                        # poisoned on the way (UPLI Data Error): the TL carries a Data-Poisoned message in
                        # place of the data (tl_notes 10), so the data is gone; the memory keeps the line
                        # marked poisoned instead of writing it
                        self.poisoned += 1
                        POISONED.add((self.my_id, p, h.addr + 64 * i))
                        nb_.error, nb_.data = 0, sent_b[i].data
                        assert nb_ == sent_b[i], f"{self.s} port {p} tag {h.tag}: poisoned beat {i} changed"
                        continue
                    assert nb_ == sent_b[i], f"{self.s} port {p} tag {h.tag}: OrigData beat {i} changed:\n sent {sent_b[i]}\n got  {nb_}"
                    self.mem[p].write(h.addr + 64 * i, b.data, b.byte_en)
                self.wr_q[p].append(UpliWrrsp(**common))
            self.c_reqs[p].popleft()
            self.handled[p] += 1

    # ------------------------------------------------------------------ Originator responses
    def isolate(self, reason):
        """Isolation Mode on all ports: dummy CMPTO completes every outstanding request."""
        self.iso = (reason, self.c)
        for p in range(self.np):
            self.reqs[p].clear()
            self.cmpto[p] += len(self.expect[p])
            self.done[p] += len(self.expect[p])
            self.expect[p].clear()
            self.t_out[p].clear()
            self.rd_got[p].clear()
        self.dut._log.info(f"{self.s}: Originator in Isolation Mode ({reason}) at c{self.c}; dummy CMPTO "
                           f"{self.cmpto}")

    def on_rdrsp(self, b):
        p = b.port_id
        if self.iso is not None:
            self.discarded += 1
            return
        kind, data = self.expect[p][b.tag]
        assert kind == "rd", f"{self.s} port {p}: read data for write tag {b.tag}"
        assert b.dst_phys_acc_id == self.my_id, f"{self.s} port {p}: response for accelerator {b.dst_phys_acc_id}"
        got = self.rd_got[p].setdefault(b.tag, [])
        assert b.offset == len(got) and b.num_beats == len(data) - 1 and not b.data_error and b.status == 0
        d, a = self.rd_addr[(p, b.tag)]
        if (d, p, a + 64 * b.offset) not in POISONED:
            assert b.data == data[b.offset], f"{self.s} port {p} tag {b.tag} beat {b.offset}: wrong read data"
        got.append(b)
        if len(got) == len(data):
            assert b.last
            del self.expect[p][b.tag]
            self.t_out[p].pop(b.tag, None)
            self.done[p] += 1

    def on_wrrsp(self, w):
        p = w.port_id
        if w.status == WRRSP_ISOLATE:
            self.isolations = getattr(self, "isolations", 0) + 1
            if self.iso is None:
                self.isolate("ISOLATE response")
            return
        if self.iso is not None:
            self.discarded += 1
            return
        assert w.dst_phys_acc_id == self.my_id, f"{self.s} port {p}: response for accelerator {w.dst_phys_acc_id}"
        kind, _ = self.expect[p].pop(w.tag)
        assert kind == "wr", f"{self.s} port {p}: write response for read tag {w.tag}"
        self.t_out[p].pop(w.tag, None)
        self.done[p] += 1

    def finished(self):
        if self.iso is not None:            # isolated: nothing more to originate; our completions drained
            return all(not self.o_rem[p] and not self.rd_q[p] and not self.rd_rem[p] and not self.wr_q[p]
                       for p in range(self.np))
        return all(self.done[p] == self.n_exp[p] and self.handled[p] == self.n_in[p] and not self.reqs[p]
                   for p in range(self.np))


def connect(agents):
    """Tell every agent's Completer how many requests to expect from all the others."""
    for a in agents:
        for b in agents:
            for p in range(a.np):
                a.n_in[p] += b.sent_to.get((a.my_id, p), 0)
