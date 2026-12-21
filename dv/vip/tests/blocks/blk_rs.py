"""ualink_rs (RTL) in lockstep with the Python RS model (dv/model/ualink/pl/rs.py).

Python plays the DL (random DL flits whenever tx_pd_ready asks, after R2V cycles, with tx_dp_active /
PwrDn command / uerr phases per port) and loops every port's PCS output back to its input through the PCS /
channel model (AM Flits, FEC failures, miscorrections, Local Fault windows, Idle insertion and deletion).
Checked every cycle, per port:
  transmit  tx_pd_ready / flit_start / group_start and each codeword's 80 blocks and AM sideband equal the
            model's decision (RsTx fed the RTL's link_fault and the DL inputs)
  receive   the DL flits, their rx_pd_data_err, the link events, and link_fault equal the model's (RsRx fed
            the same blocks); during a Local Fault the RTL may drop queued events (App. B)
With Link Resiliency the TDM calendar of 4 ports is 0, 2, 1, 3 (App. B.1) and a port with PL ID 1 (PL B)
starts its codewords 5 of its slots after the others (3.8.1).
"""
import os
import random
import zlib
from collections import deque

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly

from ualink_vip.pl.words import pack_word, unpack_word
from ualink.dl.flit import beats, from_beats
from ualink.pl.pcs import PcsLink
from ualink.pl.rs import EV_IDLE, EV_LF, EV_NOP, K_DATA, LF, RsRx, RsTx, tx_flit

SEED = int(os.environ.get("SEED", "1"))
NP = int(os.environ.get("NP", "2"))
R2V = int(os.environ.get("R2V", "3"))
AM, RAM, RM, GROUP = (int(os.environ.get(k, d)) for k, d in
                      (("AM_PERIOD", "256"), ("RAM_PERIOD", "2"), ("RM_PERIOD", "32"), ("GROUP", "2")))


def bits(v, i, w):
    return (int(v) >> (i * w)) & ((1 << w) - 1)


class Port:
    def __init__(self, p, rng, link_kw, resil, ram_en):
        self.p = p
        self.tx = RsTx(AM, RAM, RM, GROUP, ram_en=ram_en)
        self.rx = RsRx(resil=resil)
        self.link = PcsLink(random.Random(rng.random()), **link_kw)
        self.rng = random.Random(rng.random())
        self.act = self.cmd = self.uerr = 0                     # registered in the RTL at the DL's slot
        self.idle_pend = False
        self.d = None                                          # current codeword decision
        self.exp = deque()                                     # expected codewords (blocks, am)
        self.got = None
        self.flit = None                                       # DL flit being sent
        self.nbeat = 0
        self.rx_beats = None
        self.rx_flits = deque()                                # RTL flits waiting for data_err
        self.model_flits = deque()
        self.model_evs = deque()
        self.model_lf = 0
        self.n = dict(cw=0, data=0, start=0, rx_flits=0, rx_err=0, ev=0, ev_dropped=0, flit_dropped=0)


async def run(dut, name, slots, link_kw=None, resil=False, ram_en=True, phase=None, lf_tolerant=False):
    """phase(p, k) -> (active, pwrdn, uerr) for port p in its slot k."""
    rng = random.Random(SEED * 7919 + zlib.crc32(name.encode()) + NP)
    link_kw = link_kw or {}
    phase = phase or (lambda p, k: (1, 0, 0))
    ports = [Port(p, rng, link_kw(p) if callable(link_kw) else link_kw, resil, ram_en) for p in range(NP)]
    pl_id = rng.getrandbits(NP)
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for n in ("tx_dp_active", "tx_dp_valid", "tx_dp_flit_start", "tx_dp_port_id", "tx_dp_data", "tx_dp_command",
              "tx_dp_uerr", "pcs_rx_valid", "pcs_rx_port_id", "pcs_rx_n", "pcs_rx_blk"):
        getattr(dut, n).value = 0
    dut.cfg_resil.value = int(resil)
    dut.cfg_pl_id.value = pl_id
    dut.cfg_ram_en.value = int(ram_en)
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 5)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    beat_at = {}                                               # cycle -> (port, start, beat)

    def cal(i):
        return ((i & 1) << 1 | (i >> 1)) if resil and NP == 4 else i
    off = [5 if resil and (pl_id >> q) & 1 else 0 for q in range(NP)]
    for c in range(slots * NP):
        if c:
            await FallingEdge(dut.clk)
        p, k = cal(c % NP), c // NP
        P = ports[p]
        # ---------------- DL transmit side (the DL's slot is R2V cycles behind)
        dq = cal((c - R2V) % NP)
        act, pwr, uerr = phase(dq, (c - R2V) // NP) if c >= R2V else (0, 0, 0)
        dut.tx_dp_port_id.value = dq
        dut.tx_dp_active.value = act
        dut.tx_dp_command.value = 1 if pwr else 0
        dut.tx_dp_uerr.value = uerr
        b = beat_at.pop(c, None)
        dut.tx_dp_valid.value = int(b is not None)
        dut.tx_dp_flit_start.value = int(b is not None and b[1])
        dut.tx_dp_data.value = b[2] if b is not None else 0
        assert b is None or b[0] == dq
        # ---------------- PCS receive side: port p's word
        lf_before = [q.rx.link_fault for q in ports]
        blks = P.link.rx_word()
        dut.pcs_rx_valid.value = 1
        dut.pcs_rx_port_id.value = p
        dut.pcs_rx_n.value = len(blks)
        dut.pcs_rx_blk.value = pack_word(blks + [(0, 0)] * (8 - len(blks)))
        n0 = len(P.rx.out)
        P.rx.blocks(blks)
        new = P.rx.out[n0:]
        for o in new:
            (P.model_flits if o[0] == "flit" else P.model_evs).append(o)
        idle = any(o == ("ev", EV_IDLE) for o in new)
        await ReadOnly()
        # ---------------- link_fault: the RTL register holds the model's state before this word
        lf_rtl = bits(dut.link_fault.value, p, 2)
        for q in range(NP):
            assert bits(dut.link_fault.value, q, 2) == lf_before[q], \
                f"{name} c{c} port {q}: link_fault {bits(dut.link_fault.value, q, 2)}, model {lf_before[q]}"
        # ---------------- transmit decision
        ready, fs, gs = int(dut.tx_pd_ready.value), int(dut.tx_pd_flit_start.value), int(dut.tx_pd_group_start.value)
        if k >= off[p] and (k - off[p]) % 10 == 0:
            P.d = d = P.tx.decide(active=P.act, pwrdn=P.cmd, uerr=P.uerr, link_fault=lf_rtl,
                                  idle_rx=P.idle_pend or idle, resil=resil, pl_id=(pl_id >> p) & 1)
            P.idle_pend = False
            data = d["kind"] == K_DATA
            assert (ready, fs, gs) == (int(data), int(data), int(d["grp_start"])), \
                f"{name} c{c} port {p} cw {d['cw']}: ready/flit_start/group_start {(ready, fs, gs)}, model {d}"
            if data:
                P.flit = bytes(P.rng.getrandbits(8) for _ in range(640))
                P.nbeat = 0
            P.exp.append((tx_flit(d, P.flit if data else None), d["start"]))
            P.n["cw"] += 1
            P.n["data"] += data
            P.n["start"] += d["start"]
        else:
            P.idle_pend |= idle
            mid = P.d is not None and P.d["kind"] == K_DATA
            assert (ready, fs, gs) == (int(mid), 0, 0), f"{name} c{c} port {p}: ready mid-flit"
        if ready:
            beat_at[c + R2V] = (p, P.nbeat == 0, beats(P.flit)[P.nbeat])
            P.nbeat += 1
        # ---------------- PCS transmit side: check the codeword, send it over the channel
        if int(dut.pcs_tx_valid.value):
            assert int(dut.pcs_tx_port_id.value) == p
            w = unpack_word(int(dut.pcs_tx_blk.value))
            first, am = int(dut.pcs_tx_flit_start.value), int(dut.pcs_tx_am.value)
            if first:
                assert P.got is None or not P.got[0]
                P.got = ([], am)
            else:
                assert not am, f"{name} c{c} port {p}: pcs_tx_am off the first word"
            P.got[0].extend(w)
            if len(P.got[0]) == 80:
                eb, eam = P.exp.popleft()
                assert P.got[0] == eb and P.got[1] == eam, \
                    f"{name} c{c} port {p}: codeword differs from the model (am {P.got[1]}/{eam}), first diff at " \
                    f"{next((i for i, (x, y) in enumerate(zip(P.got[0], eb)) if x != y), None)}"
                P.got = None
            P.link.tx_word(w, first, am)
        else:
            P.link.tx_word(None, False, False)
        # ---------------- DL receive side
        if lf_rtl == LF and P.rx_beats is not None:
            P.rx_beats = None                                  # the DL drops a flit in progress on a Local Fault
        if int(dut.rx_pd_valid.value):
            if int(dut.rx_pd_flit_start.value):
                assert P.rx_beats is None, f"{name} c{c} port {p}: rx flit start inside a flit"
                P.rx_beats = []
            assert P.rx_beats is not None, f"{name} c{c} port {p}: rx beat outside a flit"
            P.rx_beats.append(int(dut.rx_pd_data.value))
        derr = int(dut.rx_pd_data_err.value)
        if P.rx_flits:                                         # the slot after a flit's last beat
            f = P.rx_flits.popleft()
            m = next_out(P, "flit", lf_tolerant, name, c, f)
            assert (f, derr) == (m[1], int(m[2])), f"{name} c{c} port {p}: rx flit / data_err differs ({derr}, {m[2]})"
            P.n["rx_flits"] += 1
            P.n["rx_err"] += derr
        else:
            assert not derr, f"{name} c{c} port {p}: rx_pd_data_err outside the slot after a flit"
        if P.rx_beats is not None and len(P.rx_beats) == 10:
            P.rx_flits.append(from_beats(P.rx_beats))
            P.rx_beats = None
        ev = int(dut.rx_pd_link_event.value)
        if lf_rtl == LF:
            assert ev == EV_LF, f"{name} c{c} port {p}: event {ev:x} during a Local Fault"
        elif ev != EV_NOP:
            m = next_out(P, "ev", lf_tolerant, name, c, ev)
            assert m[1] == ev, f"{name} c{c} port {p}: link event {ev:x}, model {m[1]:x}"
            P.n["ev"] += 1
        # ---------------- registers the RTL updates at this edge: the DL inputs of the DL's port
        Q = ports[dq]
        Q.act, Q.cmd, Q.uerr = act, pwr, uerr
    for q in ports:
        assert bits(dut.err.value, q.p, 2) == 0, f"{name} port {q.p}: err {bits(dut.err.value, q.p, 2)}"
        assert q.n["rx_flits"] > 0
        if link_kw is not None and not callable(link_kw) and link_kw.get("p_hdr"):
            assert q.n["rx_err"] > 0
        assert len(q.model_flits) <= 3 or lf_tolerant, f"{name} port {q.p}: model flits not delivered"
        dut._log.info(f"{name} port {q.p}: {q.n}; channel {q.link.stats}")
    return ports


def next_out(P, kind, lf_tolerant, name, c, ev=None):
    """The model's next output of this kind (flits and events travel separately in the RTL); events the
    RTL dropped during a Local Fault are skipped when allowed."""
    q = P.model_flits if kind == "flit" else P.model_evs
    while q:
        o = q.popleft()
        if lf_tolerant and o[1] != ev:                       # ev: the event, or the flit's bytes
            P.n["ev_dropped" if kind == "ev" else "flit_dropped"] += 1
            continue
        return o
    raise AssertionError(f"{name} c{c} port {P.p}: RTL produced a {kind} the model did not")



SLOTS = int(os.environ.get("RS_SLOTS", "6000"))


async def clean(dut):
    """DL flits on every port over a clean channel: AM Flits, rate-matching Idles, groups."""
    await run(dut, "clean", SLOTS)


async def lossy(dut):
    """FEC failures, miscorrected codewords, Idle insertion between data flits and deletion from Idle / AM
    Flits; the DL goes inactive now and then; Link Resiliency with PL IDs."""
    def phase(p, k):
        return (int((k // 700 + p) % 5 != 0), 0, 0)
    await run(dut, "lossy", SLOTS, dict(p_fec=0.03, p_bad=0.03, p_hdr=0.03, p_ins=0.3, p_del=0.5), resil=True, phase=phase)


async def fault(dut):
    """Local Fault windows on the channel: Remote Fault Flits back, then Idle Flits, then recovery; uerr
    phases; with Link Resiliency."""
    def link_kw(p):
        return dict(lf=[(800 + 300 * p, 250), (3500, 40 + 60 * p)], p_ins=0.2, p_del=0.3)

    def phase(p, k):
        return (1, 0, int(2000 <= k < 2100 + 50 * p))
    await run(dut, "fault", SLOTS, link_kw, resil=True, phase=phase, lf_tolerant=True)


async def power(dut):
    """PwrDn command on each port in turn, then power up through RAMs (the receiver sees our own Idle
    Flits over the loop), and power up straight to AMs with RAMs disabled."""
    def phase(p, k):
        t0 = 600 + 1500 * p
        return (int(not t0 <= k < t0 + 900), int(t0 <= k < t0 + 400), 0)
    ports = await run(dut, "power", SLOTS, phase=phase)
    for q in ports:
        assert q.n["start"] > SLOTS // 10 // AM + 5, f"port {q.p}: no RAMs"


async def power_noram(dut):
    """PwrDn and power up with RAMs disabled (debug register): AMs stay on their grid."""
    def phase(p, k):
        t0 = 600 + 1500 * p
        return (int(not t0 <= k < t0 + 900), int(t0 <= k < t0 + 400), 0)
    ports = await run(dut, "power_noram", SLOTS, phase=phase, ram_en=False)
    for q in ports:
        assert q.n["start"] <= SLOTS // 10 // AM + 1, f"port {q.p}: RAMs with RAMs disabled"


# ---------------------------------------------------------------------- pyuvm tests
from ualink_vip.block import BlockTest  # noqa: E402


@pyuvm.test()
class CleanTest(BlockTest):
    BODY = staticmethod(clean)


@pyuvm.test()
class LossyTest(BlockTest):
    BODY = staticmethod(lossy)


@pyuvm.test()
class FaultTest(BlockTest):
    BODY = staticmethod(fault)


@pyuvm.test()
class PowerTest(BlockTest):
    BODY = staticmethod(power)


@pyuvm.test()
class PowerNoramTest(BlockTest):
    BODY = staticmethod(power_noram)
