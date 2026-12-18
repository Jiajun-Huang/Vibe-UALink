"""DL-side verification helpers shared by the DL and station tests.

TxChecker  rule-checks the DL flits one DL transmits, with the Python DL model.
StationPl  PL model between two stations: App. B TDM over NUM_PORTS ports, port p of one station
           linked to port p of the other, with latency, CRC / FEC errors, lost flits and local faults.
"""
from __future__ import annotations

import heapq

from ualink.dl.flit import DlFlit, DlRuleError, beats, from_beats, msg_type
from ualink.dl.llr import seq_inc
from ualink.dl.packer import DlUnpacker

EV_IDLE, EV_RF, EV_BAD, EV_LF = 0x1, 0x2, 0xE, 0xF


class TxChecker:
    """Rule-checks the DL flits one DL transmits (before the channel).

    CRC good, legal op, NOP flits all zero, an explicit header at least every 7 flits, sequence numbers
    continuous (or announced by an explicit header), replayed flits identical to the original, and the
    stream of new payload flits unpacks under the packing rules. With sent_tl given, the TL flits carried
    must be exactly the TL flits handed to the DL, in order.
    """

    def __init__(self, name, sent_tl=None):
        self.name = name
        self.sent_tl = sent_tl
        self.reset()
        self.gap_ok = False
        self.tl_out = []
        self.tl_count = 0
        self.msgs = []
        self.flits = self.payload = self.replayed = self.nops = 0
        self.hist = []

    def reset(self):
        self.last_new = 511           # Tx_last_seq after reset
        self.cur = 511
        self.store = {}
        self.since_expl = 0
        self.unpacker = DlUnpacker()
        self.gap_ok = True            # TL flits flushed by a link reset may be missing

    def flit(self, b: bytearray):
        f, ok = DlFlit.from_bytes(b)
        n = self.name
        assert ok, f"{n}: transmitted flit with a bad CRC"
        h = f.hdr
        self.hist = (self.hist + [f"{h.op}{'P' if h.payload else 'n'}{h.seq}/{h.ack_req_seq}"])[-24:]
        assert not h.reserved_op(), f"{n}: reserved op {h.op}"
        self.flits += 1
        self.since_expl = 0 if h.explicit else self.since_expl + 1
        assert self.since_expl < 7, f"{n}: no explicit flit header in 7 flits; recent: {' '.join(self.hist)}"
        if not h.payload:
            self.nops += 1
            assert not any(f.sectors) and not any(f.sh), f"{n}: NOP flit with a payload"
            return
        seq = h.seq if h.explicit else seq_inc(self.cur)
        assert seq & 7 == h.seq & 7, f"{n}: flitSeqLo {h.seq & 7} != {seq & 7} (cur {self.cur}, last new " \
            f"{self.last_new}); recent op/payload/seq/ackreq: {' '.join(self.hist)}"
        self.cur = seq
        key = (tuple(f.sh), tuple(f.sectors))
        if seq == seq_inc(self.last_new):
            self.last_new = seq
            self.store[seq] = key
            self.payload += 1
            try:
                tl, msgs = self.unpacker.unpack(f.sh, f.sectors)
            except DlRuleError as e:
                raise AssertionError(f"{n}: packing rule broken: {e}") from e
            self.msgs += [msg_type(d) for d in msgs]
            self.tl_count += len(tl)
            if self.sent_tl is not None:
                for v in tl:
                    self.match(v)
        else:
            assert seq in self.store, f"{n}: payload flit seq {seq} is neither new nor replayable"
            assert self.store[seq] == key, f"{n}: replayed flit {seq} differs from the original"
            self.replayed += 1

    def match(self, v):
        i = self.tl_out[-1] + 1 if self.tl_out else 0
        if self.gap_ok:
            while i < len(self.sent_tl) and self.sent_tl[i] != v:
                i += 1
            self.gap_ok = False
        assert i < len(self.sent_tl) and self.sent_tl[i] == v, f"{self.name}: unexpected TL flit packed"
        self.tl_out.append(i)


class PlCfg:
    def __init__(self, **kv):
        self.latency = 2          # flit slots on the wire (per port)
        self.group = 4
        self.p_bad = 0.0
        self.p_fec = 0.0
        self.p_drop = 0.0
        self.lf = []              # [(station whose receiver faults, port, start slot, slots)]
        self.__dict__.update(kv)


class StationPl:
    """PL model between pairs of stations, a and b by default (App. B, TDM over np ports; one beat per cycle).

    Port p owns the cycles c with c % np == p; its k-th slot is cycle k * np + p. Per port the model
    behaves like the single-port PL of cocotb_dl_pair: a DL flit per 10 slots while the DL is active
    (Idle / Remote Fault control flits otherwise), delivered to the same port of the other station.
    """

    def __init__(self, dut, np: int, r2v: int, cfg: PlCfg, rng, pairs=(("a", "b"),)):
        self.dut, self.np, self.r2v, self.cfg, self.rng = dut, np, r2v, cfg, rng
        self.peer = {}
        for x, y in pairs:
            self.peer[x], self.peer[y] = y, x
        self.sides = tuple(self.peer)
        keys = [(s, p) for s in self.sides for p in range(np)]
        self.chk = {k: TxChecker(f"{k[0]}{k[1]}") for k in keys}
        self.active = {k: 0 for k in keys}
        self.tx_on = {k: False for k in keys}
        self.nflit = {k: 0 for k in keys}
        self.starts = {k: [] for k in keys}          # start slots of requested flits, oldest first
        self.cap = {k: None for k in keys}
        self.wire = {k: [] for k in keys}            # towards the same port of the peer
        self.rx_sched = {k: {} for k in keys}        # slot -> (start, beat)
        self.rx_post = {k: {} for k in keys}         # slot -> (data_err, event)
        self.rf_seen = {k: -100 for k in keys}
        self.prev_state = {k: 0 for k in keys}
        self.pend_reset = {k: False for k in keys}
        self.marks = {k: [] for k in keys}
        self.resets = {k: 0 for k in keys}
        self.stats = {k: 0 for k in ("bad", "fec", "drop", "lost_lf", "ctrl", "data")}
        self.c = 0

    def sig(self, s, name):
        return getattr(self.dut, f"{s}_{name}")

    def in_lf(self, s, p, k):
        return any(side == s and port == p and t0 <= k < t0 + n for side, port, t0, n in self.cfg.lf)

    def step(self, link_state):
        """One cycle at the falling edge. link_state[(s, p)] = current DL link state."""
        np, c = self.np, self.c
        p, k = c % np, c // np
        for s in self.sides:
            q = self.peer[s]
            key = (s, p)
            # link resets: flits started after them restart the checker
            for pp in range(np):
                st = link_state[(s, pp)]
                if st in (0, 1) and self.prev_state[(s, pp)] >= 2:
                    self.resets[(s, pp)] += 1
                    self.pend_reset[(s, pp)] = True
                self.prev_state[(s, pp)] = st
            # tx_dp_active is presented in the slot of tx_dp_port_id
            dq = int(self.sig(s, "tx_dp_port_id").value)
            if dq < np:
                self.active[(s, dq)] = int(self.sig(s, "tx_dp_active").value)
            # capture DL beats
            if int(self.sig(s, "tx_dp_valid").value):
                ck = (s, dq)
                if int(self.sig(s, "tx_dp_flit_start").value):
                    assert self.cap[ck] is None, f"{ck}: flit start inside a flit"
                    self.cap[ck] = (self.starts[ck].pop(0), [])
                assert self.cap[ck] is not None, f"{ck}: beat outside a flit"
                self.cap[ck][1].append(int(self.sig(s, "tx_dp_data").value))
                if len(self.cap[ck][1]) == 10:
                    b = from_beats(self.cap[ck][1])
                    if self.marks[ck].pop(0):
                        self.chk[ck].reset()
                    self.chk[ck].flit(b)
                    self.push(ck, self.cap[ck][0], "data", b)
                    self.cap[ck] = None
            # Tx PL request for port p of station s
            first = grp = False
            if k % 10 == 0:
                if self.in_lf(s, p, k):
                    kind = EV_RF
                elif k - self.rf_seen[key] <= 2:
                    kind = EV_IDLE
                elif self.active[key]:
                    kind = None
                else:
                    kind = EV_IDLE
                self.tx_on[key] = kind is None
                if kind is not None:
                    self.push(key, k, kind, None)
                else:
                    first = True
                    grp = self.nflit[key] % self.cfg.group == 0
                    self.nflit[key] += 1
                    self.starts[key].append(k)
                    self.marks[key].append(self.pend_reset[key])
                    self.pend_reset[key] = False
            self.sig(s, "tx_pd_port_id").value = p
            self.sig(s, "tx_pd_ready").value = int(self.tx_on[key])
            self.sig(s, "tx_pd_flit_start").value = int(first)
            self.sig(s, "tx_pd_group_start").value = int(grp)
            # deliver port p of s -> port p of q
            if k % 10 == 0:
                self.deliver(key, (q, p), k)
            rk = (q, p)
            sch = self.rx_sched[rk].pop(k, None)
            post = self.rx_post[rk].pop(k, (0, 0))
            lf = self.in_lf(q, p, k)
            self.sig(q, "rx_pd_port_id").value = p
            self.sig(q, "rx_pd_valid").value = int(sch is not None and not lf)
            self.sig(q, "rx_pd_flit_start").value = int(sch is not None and sch[0])
            self.sig(q, "rx_pd_data").value = sch[1] if sch is not None else 0
            self.sig(q, "rx_pd_data_err").value = post[0]
            self.sig(q, "rx_pd_link_event").value = EV_LF if lf else post[1]
            if post[1] == EV_RF and not lf:
                self.rf_seen[rk] = k
        self.c += 1

    def push(self, key, start, kind, data):
        ready = start + 10 + (self.r2v + self.np - 1) // self.np + 1 + self.cfg.latency
        heapq.heappush(self.wire[key], (start, ready, kind, data))

    def deliver(self, src, dst, k):
        w = self.wire[src]
        if not w or w[0][1] > k:
            return
        _, _, kind, data = heapq.heappop(w)
        s, p = dst
        if self.in_lf(s, p, k) or any(side == s and port == p and k <= t0 < k + 11
                                      for side, port, t0, _ in self.cfg.lf):
            self.stats["lost_lf"] += 1
            return
        if kind != "data":
            self.stats["ctrl"] += 1
            self.rx_post[dst][k + 10] = (0, kind)
            return
        self.stats["data"] += 1
        r = self.rng.random()
        err = 0
        if r < self.cfg.p_drop:
            self.stats["drop"] += 1
            self.rx_post[dst][k + 10] = (0, EV_BAD)
            return
        if r < self.cfg.p_drop + self.cfg.p_bad:
            self.stats["bad"] += 1
            data = bytearray(data)
            data[self.rng.randrange(640)] ^= 1 << self.rng.randrange(8)
        elif r < self.cfg.p_drop + self.cfg.p_bad + self.cfg.p_fec:
            self.stats["fec"] += 1
            err = 1
        for i, x in enumerate(beats(data)):
            self.rx_sched[dst][k + i] = (i == 0, x)
        self.rx_post[dst][k + 10] = (err, 0)
