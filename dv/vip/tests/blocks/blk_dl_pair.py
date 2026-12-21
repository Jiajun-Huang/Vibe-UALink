"""DL acceptance: two ualink_dl through a Python PL model (tb_dl_pair).

PL model, per direction (DL spec App. B, one port, one beat per cycle):
- Tx: at each flit boundary the PL asks for a DL flit (tx_pd_ready + tx_pd_flit_start, group start
  every GROUP flits) while tx_dp_active, else it sends an Idle control flit, or a Remote Fault flit
  while its own receiver is in local fault, or Idle while it receives Remote Fault (RS behaviour).
- Channel: a fixed latency; a DL flit may get a flipped bit (CRC error), fail FEC (data delivered,
  rx_pd_data_err set) or be lost as a bad flit (no data, rx_pd_link_event = Bad flit).
- Rx: beats with rx_pd_flit_start, then data_err / link event in the slot after the last beat.
- Local fault windows: link event 0xF on the receiver, the flits in flight are lost.

Checks:
- Every transmitted DL flit is decoded by the Python model: CRC good, legal op, NOP flits all zero,
  an explicit header at least every 7 flits, sequence numbers continuous, a replayed flit has the
  payload bytes of the original, and the stream of new payload flits unpacks under the packing rules
  (DlUnpacker) into exactly the TL flits the TL handed to the DL, in order.
- Every TL flit leaving the receiving DL is the next one sent (exactly once, in order); gaps are only
  allowed across a link reset (TL recovery is out of scope). Basic messages reach the peer.
"""
import heapq
import os
import random
import zlib

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink_vip.checks import RULES
from ualink_vip.dl import DlTxChecker
from ualink.dl.flit import beats, from_beats, msg_type

SEED = int(os.environ.get("SEED", "1"))
SIDES = ("a", "b")
PEER = {"a": "b", "b": "a"}
EV_IDLE, EV_RF, EV_BAD, EV_LF = 0x1, 0x2, 0xE, 0xF
EV_NAMES = ["bad_rx", "replay", "replay_req", "llr_err", "unpack_err", "msg_err", "frame_err", "unpack_ovf"]


class _Raise:
    """DL-TX rule violations fail at once (the pair's stimulus depends on a sane flit stream)."""

    def fail(self, rule, msg):
        assert rule in RULES, rule
        raise AssertionError(f"[{rule}] {msg}  (CS {RULES[rule][0]})")


class Cfg:
    def __init__(self, **kv):
        self.latency = 6          # cycles on the wire
        self.group = 4
        self.p_bad = 0.0          # bit flip -> CRC error
        self.p_fec = 0.0          # FEC failure -> data_err
        self.p_drop = 0.0         # lost -> bad-flit event
        self.n_tl = 400           # TL flits per side
        self.p_tl = 0.7           # TL source valid probability
        self.lf = []              # [(side whose receiver faults, start cycle, cycles)]
        self.max_cycles = 60000
        self.__dict__.update(kv)


class Pair:
    def __init__(self, dut, cfg: Cfg, rng: random.Random):
        self.dut, self.cfg, self.rng = dut, cfg, rng
        self.c = 0
        self.sent = {s: [] for s in SIDES}             # TL flits accepted from the TL (value, m)
        self.got = {s: [] for s in SIDES}              # TL flits delivered by the DL
        self.got_pos = {s: -1 for s in SIDES}
        self.chk = {s: DlTxChecker(s, _Raise(), self.sent[s]) for s in SIDES}
        self.tx_on = {s: False for s in SIDES}
        self.nflit = {s: 0 for s in SIDES}
        self.cap = {s: None for s in SIDES}
        self.wire = {s: [] for s in SIDES}             # heap of (key, ready, kind, data) towards PEER[s]
        self.rx_sched = {s: {} for s in SIDES}         # cycle -> (start, beat)
        self.rx_post = {s: {} for s in SIDES}          # cycle -> (data_err, event)
        self.rf_seen = {s: -100 for s in SIDES}
        self.resets = {s: 0 for s in SIDES}
        self.prev_state = {s: 0 for s in SIDES}
        self.pend_reset = {s: False for s in SIDES}
        self.req_marks = {s: [] for s in SIDES}        # per requested Tx flit: first after a link reset
        self.ev = {s: [0] * 8 for s in SIDES}
        self.stats = {k: 0 for k in ("bad", "fec", "drop", "lost_lf", "ctrl")}
        self.stop_tl = False
        self.mlog = {s: [] for s in SIDES}

    def sig(self, s, name):
        return getattr(self.dut, f"{s}_{name}")

    def in_lf(self, s):
        return any(side == s and t0 <= self.c < t0 + n for side, t0, n in self.cfg.lf)

    # ------------------------------------------------------------------ one cycle
    def step(self):
        c, cfg = self.c, self.cfg
        for s in SIDES:
            p = PEER[s]
            # ---- Tx PL of side s
            st = int(self.sig(s, "link_state").value)
            if st in (0, 1) and self.prev_state[s] >= 2:
                self.resets[s] += 1
                self.pend_reset[s] = True              # flits already in flight belong to the old link
            self.prev_state[s] = st
            if c % 10 == 0:
                if self.in_lf(s):
                    kind = EV_RF                     # our receiver is in local fault: send Remote Fault
                elif c - self.rf_seen[s] <= 20:
                    kind = EV_IDLE                   # receiving Remote Fault: send Idle
                elif int(self.sig(s, "tx_dp_active").value):
                    kind = None
                else:
                    kind = EV_IDLE
                self.tx_on[s] = kind is None
                if kind is not None:
                    self.push(s, c, kind, None)
                first = self.tx_on[s]
                grp = first and self.nflit[s] % cfg.group == 0
                if first:
                    self.nflit[s] += 1
                    self.req_marks[s].append(self.pend_reset[s])
                    self.pend_reset[s] = False
            else:
                first = grp = False
            self.sig(s, "tx_pd_ready").value = int(self.tx_on[s])
            self.sig(s, "tx_pd_flit_start").value = int(first)
            self.sig(s, "tx_pd_group_start").value = int(grp)
            if int(self.sig(s, "tx_dp_valid").value):
                if int(self.sig(s, "tx_dp_flit_start").value):
                    assert self.cap[s] is None, f"{s}: flit start inside a flit"
                    self.cap[s] = (c, [])
                assert self.cap[s] is not None, f"{s}: beat outside a flit"
                self.cap[s][1].append(int(self.sig(s, "tx_dp_data").value))
                if len(self.cap[s][1]) == 10:
                    b = from_beats(self.cap[s][1])
                    if self.req_marks[s].pop(0):
                        self.chk[s].reset()
                    self.chk[s].flit(b)
                    self.push(s, self.cap[s][0], "data", b)
                    self.cap[s] = None
            # ---- deliver to the receiver of the peer
            if c % 10 == 0:
                self.deliver(s, p)
            sch = self.rx_sched[p].pop(c, None)
            post = self.rx_post[p].pop(c, (0, 0))
            lf = self.in_lf(p)
            self.sig(p, "rx_pd_valid").value = int(sch is not None and not lf)
            self.sig(p, "rx_pd_flit_start").value = int(sch is not None and sch[0])
            self.sig(p, "rx_pd_data").value = sch[1] if sch is not None else 0
            self.sig(p, "rx_pd_data_err").value = post[0]
            self.sig(p, "rx_pd_link_event").value = EV_LF if lf else post[1]
            if post[1] == EV_RF and not lf:
                self.rf_seen[p] = c
            # ---- TL out of side s
            if int(self.sig(s, "tl_rx_valid").value):
                v = (int(self.sig(s, "tl_rx_flit").value), int(self.sig(s, "tl_rx_m").value))
                self.check_rx(s, v)
            if os.environ.get("DBG"):
                u = getattr(self.dut, f"u_{s}").u_msg
                if int(u.rx_valid.value):
                    self.mlog[s] = (self.mlog[s] + [(c, f"{int(u.rx_dw.value):08x}", msg_type(int(u.rx_dw.value)),
                                                     int(u.own_v_q.value), int(u.conf_v_q.value),
                                                     int(u.basic_v_q.value), int(u.online_q.value))])[-12:]
                if (int(self.sig(s, "ev").value) >> 5) & 1:
                    self.dut._log.info(f"{s} c{c} msg err; recent (cycle, dw, type, own, conf, basic, online): "
                                       f"{self.mlog[s]}")
            if os.environ.get("DBG") and (int(self.sig(s, "ev").value) >> 6) & 1 and self.ev[s][6] < 4:
                u = getattr(self.dut, f"u_{s}")
                self.dut._log.info(f"{s} c{c} rx frame {u.u_rx.err_frame.value} tx err {u.u_tx.err.value} "
                                   f"rx valid {u.rx_pd_valid.value} start {u.rx_pd_flit_start.value} "
                                   f"in {u.u_rx.in_q.value} b {u.u_rx.b_q.value}")
            for i in range(8):
                if (int(self.sig(s, "ev").value) >> i) & 1:
                    self.ev[s][i] += 1
        self.c += 1

    def push(self, s, start, kind, data):
        ready = start + 10 + 4 + self.cfg.latency
        heapq.heappush(self.wire[s], (start, ready, kind, data))

    def deliver(self, s, p):
        w = self.wire[s]
        if not w or w[0][1] > self.c:
            return
        _, _, kind, data = heapq.heappop(w)
        c = self.c
        if self.in_lf(p) or any(side == p and c <= t0 < c + 11 for side, t0, _ in self.cfg.lf):
            self.stats["lost_lf"] += 1
            return
        if kind != "data":
            self.stats["ctrl"] += 1
            self.rx_post[p][c + 10] = (0, kind)
            return
        r = self.rng.random()
        err = 0
        if r < self.cfg.p_drop:
            self.stats["drop"] += 1
            self.rx_post[p][c + 10] = (0, EV_BAD)
            return
        if r < self.cfg.p_drop + self.cfg.p_bad:
            self.stats["bad"] += 1
            data = bytearray(data)
            data[self.rng.randrange(640)] ^= 1 << self.rng.randrange(8)
        elif r < self.cfg.p_drop + self.cfg.p_bad + self.cfg.p_fec:
            self.stats["fec"] += 1
            err = 1
        for k, x in enumerate(beats(data)):
            self.rx_sched[p][c + k] = (k == 0, x)
        self.rx_post[p][c + 10] = (err, 0)

    def check_rx(self, s, v):
        src = PEER[s]
        sent = self.sent[src]
        i = self.got_pos[s] + 1
        if i < len(sent) and sent[i] == v:
            pass
        else:
            if not (self.resets[src] or self.resets[s]):
                exp = sent[i] if i < len(sent) else None
                where = [k for k, x in enumerate(sent) if x[0] == v[0]]
                secs = lambda x: [f"{(x >> (32 * k)) & 0xFFFFFFFF:08x}" for k in range(16)]
                raise AssertionError(f"{s}: TL flit {len(self.got[s])} unexpected at cycle {self.c}: m {v[1]} "
                                     f"value at sent index {where}\n got {secs(v[0])}\n exp "
                                     f"{secs(exp[0]) if exp else None} m {exp[1] if exp else None}")
            while i < len(sent) and sent[i] != v:
                i += 1
            assert i < len(sent), f"{s}: TL flit never sent"
        self.got_pos[s] = i
        self.got[s].append(v)


async def tl_source(dut, pair: Pair, s: str, rng: random.Random):
    v = pair.sig(s, "tl_tx_valid")
    cur = None
    while True:
        await FallingEdge(dut.clk)        # tl_tx_ready is stable until the next rising edge
        if cur is None and len(pair.sent[s]) < pair.cfg.n_tl and rng.random() < pair.cfg.p_tl:
            cur = (rng.getrandbits(512), rng.randrange(4))
        v.value = int(cur is not None)
        if cur is not None:
            pair.sig(s, "tl_tx_flit").value = cur[0]
            pair.sig(s, "tl_tx_m").value = cur[1]
            if int(pair.sig(s, "tl_tx_ready").value):
                pair.sent[s].append(cur)
                cur = None


async def firmware(dut, pair: Pair, s: str):
    """Enable DL Idle -> DL NOP each time the DL sits in DL Idle (one write per transition)."""
    en = pair.sig(s, "fw_enable")
    while True:
        await ClockCycles(dut.clk, 1)
        en.value = 0
        if int(pair.sig(s, "link_state").value) == 1:
            await ClockCycles(dut.clk, 20 + (7 if s == "b" else 0))
            en.value = 1


async def basic_requests(dut, pair: Pair, s: str):
    """After link up: request TL rate, device ID and port number from the peer."""
    while not int(pair.sig(s, "link_up").value):
        await FallingEdge(dut.clk)
    for t in (0, 1, 2):
        while int(pair.sig(s, "req_busy").value):
            await FallingEdge(dut.clk)
        pair.sig(s, "req_type").value = t
        pair.sig(s, "req_basic").value = 1
        await FallingEdge(dut.clk)
        pair.sig(s, "req_basic").value = 0
        await FallingEdge(dut.clk)


async def run(dut, cfg: Cfg, exact=True, name=""):
    rng = random.Random(SEED * 7919 + zlib.crc32(name.encode()))
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    pair = Pair(dut, cfg, rng)
    for s in SIDES:
        for n in ("tl_tx_valid", "tx_pd_ready", "tx_pd_flit_start", "tx_pd_group_start", "rx_pd_valid",
                  "rx_pd_flit_start", "rx_pd_data_err", "fw_enable", "req_basic"):
            pair.sig(s, n).value = 0
        pair.sig(s, "rx_pd_data").value = 0
        pair.sig(s, "rx_pd_link_event").value = 0
        pair.sig(s, "req_type").value = 0
        pair.sig(s, "tl_tx_flit").value = 0
        pair.sig(s, "tl_tx_m").value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 5)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    for s in SIDES:
        cocotb.start_soon(tl_source(dut, pair, s, random.Random(rng.random())))
        cocotb.start_soon(firmware(dut, pair, s))
        cocotb.start_soon(basic_requests(dut, pair, s))
    up_at = None
    while pair.c < cfg.max_cycles:
        await FallingEdge(dut.clk)
        pair.step()
        if up_at is None and all(int(pair.sig(s, "link_up").value) for s in SIDES):
            up_at = pair.c
        done = all(len(pair.sent[s]) >= cfg.n_tl for s in SIDES) and \
            all(pair.got_pos[s] == len(pair.sent[PEER[s]]) - 1 for s in SIDES) and \
            all(int(pair.sig(s, "peer_valid").value) == 0b111 for s in SIDES)
        if done and all(pair.cfg.lf == [] or pair.c > t0 + n for _, t0, n in pair.cfg.lf):
            break
    for s in SIDES:
        c = pair.chk[s]
        dut._log.info(f"{name} {s}: tx flits {c.flits} (nop {c.nops}, payload {c.payload}, replayed {c.replayed}), "
                      f"tl sent {len(pair.sent[s])}, tl delivered to peer {len(pair.got[PEER[s]])}, "
                      f"msgs {sorted(set(c.msgs))}, link resets {pair.resets[s]}, "
                      f"ev {dict(zip(EV_NAMES, pair.ev[s]))}")
    dut._log.info(f"{name}: up at cycle {up_at}, end {pair.c}, channel {pair.stats}")
    assert up_at is not None, "link never came up"
    for s in SIDES:
        e = pair.ev[s]
        assert e[4] == 0 and e[5] == 0 and e[6] == 0 and e[7] == 0, f"{s}: error events {e}"
        if exact:
            assert e[3] == 0, f"{s}: LLR errors {e[3]}"
            assert pair.got_pos[PEER[s]] == len(pair.sent[s]) - 1 == cfg.n_tl - 1, \
                f"{s}->{PEER[s]}: delivered {pair.got_pos[PEER[s]] + 1} of {len(pair.sent[s])}"
        else:   # flits in flight at the link reset are lost; traffic after it gets through to the end
            assert pair.got_pos[PEER[s]] == len(pair.sent[s]) - 1, f"{s}: last TL flit not delivered"
        assert int(pair.sig(s, "link_up").value), f"{s}: link not up at the end"
    # basic messages exchanged
    for s in SIDES:
        idv = 100 if PEER[s] == "a" else 200
        assert int(pair.sig(s, "peer_valid").value) == 0b111, f"{s}: peer info {pair.sig(s, 'peer_valid').value}"
        assert int(pair.sig(s, "peer_dev_id").value) == idv
        assert int(pair.sig(s, "peer_port").value) == idv + 7
        assert int(pair.sig(s, "peer_rate").value) == 31250 + idv
    return pair


async def clean_link(dut):
    """No errors: bring-up, channel negotiation, basic messages, lossless TL flit streams."""
    p = await run(dut, Cfg(n_tl=500, p_tl=0.9), name="clean")
    for s in SIDES:
        assert p.chk[s].replayed == 0 and p.ev[s][0] == 0


async def lossy_link(dut):
    """CRC errors, FEC failures and lost flits: replay recovers every TL flit exactly once."""
    await run(dut, Cfg(n_tl=500, p_bad=0.05, p_fec=0.03, p_drop=0.03, latency=9, group=2), name="lossy")


async def burst_errors(dut):
    """Heavy error rate (ambiguous state, repeated replay requests, replay limit)."""
    await run(dut, Cfg(n_tl=200, p_bad=0.3, p_drop=0.1, latency=3, group=1, max_cycles=150000), name="burst")


async def short_local_fault(dut):
    """Local faults shorter than the DL Up fault delay: the link stays up, replay recovers."""
    await run(dut, Cfg(n_tl=500, lf=[("b", 900, 120), ("a", 1500, 200)], latency=5), name="short_lf")


async def link_down_and_up(dut):
    """A long local fault takes the link down (DL Fault); it comes back through Idle / NOP / Up."""
    p = await run(dut, Cfg(n_tl=800, p_tl=0.5, lf=[("a", 1200, 900)], latency=5, max_cycles=20000),
                  exact=False, name="link_down")
    assert p.resets["a"] >= 1 and p.resets["b"] >= 1, f"resets {p.resets}"


# ---------------------------------------------------------------------- pyuvm tests
from ualink_vip.block import BlockTest  # noqa: E402


@pyuvm.test()
class CleanLinkTest(BlockTest):
    BODY = staticmethod(clean_link)


@pyuvm.test()
class LossyLinkTest(BlockTest):
    BODY = staticmethod(lossy_link)


@pyuvm.test()
class BurstErrorsTest(BlockTest):
    BODY = staticmethod(burst_errors)


@pyuvm.test()
class ShortLocalFaultTest(BlockTest):
    BODY = staticmethod(short_local_fault)


@pyuvm.test()
class LinkDownAndUpTest(BlockTest):
    BODY = staticmethod(link_down_and_up)
