"""DL corner cases against the DL spec: Tx pacing of a bifurcated port (2.4.2.2, 2.5), a link reset in the
middle of a transmitted flit (2.6.1, 2.6.6.8) and the sub state machines of Link Resiliency when the last PL
in DL Up drops while the other one is in DL NOP (2.7.1.1 - 2.7.1.3).
"""
from __future__ import annotations

import os
import random

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

import blk_dl_pair as dp
from ualink._gen import DlMcmd, DlOp
from ualink.dl.flit import DlFlit, FlitHdr, SegHdr, beats, from_beats, msg
from ualink.dl.llr import seq_inc
from ualink_vip.block import BlockTest

SEED = int(os.environ.get("SEED", "1"))
NP = int(os.environ.get("NUM_PORTS", "1"))
LF_HOLD = int(os.environ.get("LF_HOLD", "30"))
FULL_RATE = 31250                                   # 1562.5 MHz in 50 kHz units (DL Table 2-4)
S_FAULT, S_IDLE, S_NOP, S_UP = 0, 1, 2, 3
EV_AM0, EV_AM1, EV_LF = 0x4, 0x5, 0xF              # rx_pd_link_event (App. B)


async def reset(dut, zero):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for n in zero:
        getattr(dut, n).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


# ====================================================================== 1. Tx pacing per port
class DlPort:
    """One ualink_dl as port 0 of NP TDM ports (one slot every NP cycles) with a link partner that acks every
    payload flit and sends one DL flit per flit time."""

    def __init__(self, dut):
        self.dut, self.c = dut, 0
        self.tx_seq = self.rx_seq = 511            # last payload flit of the DUT / of the partner
        self.cap, self.msgs, self.accepted = [], [], 0
        self.n_beat, self.rx, self.on = 0, None, False

    async def slot(self):
        """One TDM round: the port's slot, then the slots of the other ports."""
        d, k = self.dut, self.n_beat % 10
        if k == 0:
            self.on = bool(int(d.tx_dp_active.value))
            self.rx = beats(self.partner_flit())
        for i in range(NP):
            mine = i == 0
            d.tx_slot.value = d.rx_slot.value = int(mine)
            d.tx_pd_ready.value = int(mine and self.on)
            d.tx_pd_flit_start.value = int(mine and self.on and k == 0)
            d.tx_pd_group_start.value = int(mine and self.on and self.n_beat % 40 == 0)
            d.rx_pd_valid.value = int(mine)
            d.rx_pd_flit_start.value = int(mine and k == 0)
            d.rx_pd_data.value = self.rx[k] if mine else 0
            await FallingEdge(d.clk)
            self.accepted += int(d.tl_tx_ready.value) & int(d.tl_tx_valid.value)
            if int(d.tx_dp_valid.value):
                self.cap.append(int(d.tx_dp_data.value))
                if len(self.cap) == 10:
                    f, ok = DlFlit.from_bytes(from_beats(self.cap))
                    assert ok, "transmitted flit with a bad CRC"
                    if f.hdr.payload:
                        self.tx_seq = seq_inc(self.tx_seq)
                    self.cap = []
        self.n_beat += 1

    def partner_flit(self):
        if self.msgs:
            dw = self.msgs.pop(0)
            self.rx_seq = seq_inc(self.rx_seq)
            return DlFlit(FlitHdr(DlOp.ORG, True, self.rx_seq), [SegHdr(alt=True).pack(), 0, 0, 0, 0],
                          [dw] + [0] * 156).to_bytes()
        if self.tx_seq == 511 and self.rx_seq == 511:
            return DlFlit(FlitHdr(DlOp.ORG, False, 511)).to_bytes()
        return DlFlit(FlitHdr(DlOp.ACK, False, self.rx_seq & 7, self.tx_seq)).to_bytes()

    async def run(self, n):
        for _ in range(n):
            await self.slot()


async def dl_pacing_per_port(dut, chk):
    """DL 2.4.2.2: the rate is normalised to the port's width (512 bits for 1x4, 256 for 2x2, 128 for 4x1), so
    at rate r a port of NP admits r / 31250 TL flits per NP cycles. 2.5.1: pacing "is required ... to prevent
    the DL Rx FIFO overflow" of a partner whose UPLI clock is slower."""
    await reset(dut, (
        "tl_tx_valid", "tl_tx_flit", "tl_tx_m", "tx_slot", "tx_slot_b", "tx_pd_ready", "tx_pd_flit_start",
        "tx_pd_group_start", "rx_slot", "rx_slot_b", "rx_pd_valid", "rx_pd_flit_start", "rx_pd_data",
        "rx_pd_data_err", "rx_pd_link_event", "fw_enable", "cfg_dev_id", "cfg_port", "cfg_rate", "req_basic",
        "req_type", "err_inject", "lw_req", "lw_tgt", "lw_prio", "lw_lock_clr", "cfg_recover_en"))
    dut.cfg_rate.value = FULL_RATE
    port = DlPort(dut)
    await port.run(5 * 10)
    dut.fw_enable.value = 1
    await FallingEdge(dut.clk)
    dut.fw_enable.value = 0
    port = DlPort(dut)
    await port.run(16 * 10)
    assert int(dut.link_state.value) == S_UP, f"link state {int(dut.link_state.value)}"
    port.msgs.append(msg("CHANNEL", command=DlMcmd.ACK, target=0b1000, response=0b1000))
    await port.run(4 * 10)
    assert int(dut.link_up.value), "channel 0 not online"
    dut.tl_tx_valid.value = 1
    dut.tl_tx_flit.value = 0xCAFE_BABE
    slots = 1000
    for rate in (FULL_RATE, 30664, 23438, 15625, 7812, 3125):
        port.msgs.append(msg("TL_RATE", rate=rate))
        await port.run(6 * 10)                       # delivered, and the TL queue is at the new rate
        assert int(dut.peer_rate.value) == rate
        port.accepted = 0
        await port.run(slots)
        want = min(rate / FULL_RATE, 0.98125) * slots       # 628 of 640 bytes carry TL flits (2.4.2.2)
        dut._log.info(f"NP {NP} rate {rate}: {port.accepted} TL flits in {slots} port slots (allowed {want:.0f})")
        if port.accepted > want + 4:
            chk.fail("DL-PACE-1", f"DL 2.5: port of {NP} at peer rate {rate}: {port.accepted} TL flits in {slots} "
                     f"port slots, the partner reads {want:.0f}: its Rx FIFO overflows")
        if port.accepted < 0.93 * want - 4:
            chk.fail("DL-PACE-1", f"port of {NP} at peer rate {rate}: only {port.accepted} of {want:.0f} TL flits")
        if rate >= 30664:
            continue                                 # the line, not the pacing, sets the pace
        dut.tl_tx_valid.value = 0                    # an idle time must not save up a burst for the partner's FIFO
        await port.run(100)
        dut.tl_tx_valid.value = 1
        # DlPort counts valid && ready after a falling edge: the transfer of the next rising edge
        port.accepted = int(dut.tl_tx_ready.value)
        for n in range(1, 41):
            await port.run(1)
            sent = port.accepted - int(dut.tl_tx_ready.value)
            most = 1 + (n + 1) * rate / FULL_RATE
            if sent > most:
                chk.fail("DL-PACE-1", f"port of {NP} at peer rate {rate}: {sent} TL flits in the first {n} "
                         f"port slots after an idle time, at most {most:.1f} expected")
                break


# ====================================================================== 2. link reset inside a transmitted flit
class ResetChecker:
    """The transmit checker of a DL that resets with a flit on the wire. That flit is cut off by the reset: it
    may go out with a bad CRC (as 2.7.4.2 does) and is then ignored; with a good CRC it is checked as usual, and
    the violations of these flits are collected in bad."""

    def __init__(self, inner, down):
        self.inner, self.down, self.aborted, self.bad = inner, down, 0, []

    def flit(self, b):
        if not DlFlit.from_bytes(b)[1] and self.down():
            self.aborted += 1
            return
        try:
            self.inner.flit(b)
        except AssertionError as e:
            if not self.down():
                raise
            self.bad.append(str(e))

    def __getattr__(self, n):
        return getattr(self.inner, n)


class TimeoutPair(dp.Pair):
    """dp.Pair where the flits b -> a can all be corrupted (jam): a gets no Ack and times out (2.6.6.8)."""

    def __init__(self, *a):
        super().__init__(*a)
        self.jam = False
        self.just_reset = {s: 0 for s in dp.SIDES}
        self.corrupt = {s: [] for s in dp.SIDES}   # cycles s delivered a TL flit that is not a later one its peer sent

    def check_rx(self, s, v):
        if v in self.sent[dp.PEER[s]][self.got_pos[s] + 1:]:
            super().check_rx(s, v)
        else:
            self.corrupt[s].append(self.c)

    def deliver(self, s, p):
        self.cfg.p_bad = 1.0 if self.jam and s == "b" else 0.0
        super().deliver(s, p)


async def start_pair(dut, p_tl, enable_wait, seed):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    pair = TimeoutPair(dut, dp.Cfg(n_tl=10**9, p_tl=p_tl), random.Random(seed))
    for s in dp.SIDES:
        for n in ("tl_tx_valid", "tl_tx_flit", "tl_tx_m", "tx_pd_ready", "tx_pd_flit_start", "tx_pd_group_start",
                  "rx_pd_valid", "rx_pd_flit_start", "rx_pd_data", "rx_pd_data_err", "rx_pd_link_event",
                  "fw_enable", "req_basic", "req_type"):
            pair.sig(s, n).value = 0
        pair.chk[s] = ResetChecker(pair.chk[s], lambda s=s: pair.pend_reset[s] or pair.just_reset[s] > 0)
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 5)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    async def firmware(s):
        """Enable every entry into DL Idle, enable_wait cycles after it."""
        n = 0
        while True:
            await FallingEdge(dut.clk)
            n = n + 1 if int(pair.sig(s, "link_state").value) == S_IDLE else 0
            pair.sig(s, "fw_enable").value = int(n == enable_wait + 1)

    for s in dp.SIDES:
        cocotb.start_soon(dp.tl_source(dut, pair, s, random.Random(seed * 3 + ord(s))))
        cocotb.start_soon(firmware(s))
    return pair


async def dl_timeout_mid_flit(dut, chk):
    """DL 2.6.6.8: cut a's Acks until its replay logic times out (a goes to DL Idle, b follows on the Idle
    flits), let the link come back, again and again. The timeout falls inside a flit a is sending. 2.6.1: every
    TL flit that leaves b is one a's TL sent, in order (dp.Pair.check_rx); flits may only be missing."""
    rounds = 24
    pair = await start_pair(dut, p_tl=0.9, enable_wait=100, seed=SEED * 101)

    async def until(cond, n, what):
        for _ in range(n):
            await FallingEdge(dut.clk)
            pair.step()
            for s in dp.SIDES:
                pair.just_reset[s] = 40 if pair.pend_reset[s] else max(0, pair.just_reset[s] - 1)
            if cond():
                return
        raise AssertionError(f"timeout waiting for {what}: resets {pair.resets}, states "
                             f"{[int(pair.sig(s, 'link_state').value) for s in dp.SIDES]}")

    up = lambda: all(int(pair.sig(s, "link_up").value) for s in dp.SIDES)  # noqa: E731
    for r in range(rounds):
        await until(up, 4000, f"link up {r}")
        n0 = {s: len(pair.got[s]) for s in dp.SIDES}
        await until(lambda: all(len(pair.got[s]) >= n0[s] + 60 for s in dp.SIDES), 3000,
                    f"traffic after link up {r}")
        await until(lambda c=pair.c + pair.rng.randrange(40): pair.c >= c, 100, "phase")
        pair.cfg.p_tl = (0.3, 0.6, 0.9)[r % 3]
        k = pair.resets["a"]
        pair.jam = True
        await until(lambda: pair.resets["a"] > k, 3000, "a's replay timeout")
        pair.jam = False
        await until(lambda: pair.resets["b"] > k, 3000, "b following into DL Idle")
    dut._log.info(f"{rounds} replay timeouts: aborted flits "
                  f"{pair.chk['a'].aborted}, TL flits a -> b {len(pair.got['b'])} of {len(pair.sent['a'])} sent")
    for s in dp.SIDES:
        if pair.chk[s].bad:
            chk.fail("DL-TX-8", f"{s}: {len(pair.chk[s].bad)} flits cut off by a reset went out with a good CRC and "
                     f"a mixed payload, first: {pair.chk[s].bad[0]}")
        if pair.corrupt[s]:
            chk.fail("DL-TX-8", f"{s} delivered {len(pair.corrupt[s])} TL flits that are corrupted or duplicates of older "
                     f"ones, cycles {pair.corrupt[s][:4]}")


# ====================================================================== 3. Link Resiliency: DL NOP -> DL Idle
class Resil:
    """Drives dl_resil: both PLs in alternate cycles, a flit time of 20 cycles, a control event on request."""

    def __init__(self, dut):
        self.dut, self.t = dut, 0
        self.nop = beats(DlFlit(FlitHdr(DlOp.ORG, False, seq=511)).to_bytes())
        self.lf, self.on = [False, False], [False, False]
        self.quiet = [False, False]                  # the partner sends no DL flits on this PL
        self.ev = [None, None]                       # one-shot link event per PL
        self.flushed = 0

    def st(self, x):
        return int(self.dut.sub_state.value) >> (3 * x) & 7

    async def run(self, slots):
        d = self.dut
        for _ in range(slots):
            k = self.t % 10
            for x in (0, 1):
                on = bool(int(d.tx_dp_active.value) >> x & 1)
                if k == 0:
                    self.on[x] = on
                d.tx_slot.value = d.rx_slot.value = 1 << x
                d.tx_pd_ready.value = int(self.on[x])
                d.tx_pd_flit_start.value = int(self.on[x] and k == 0)
                d.rx_pd_valid.value = int(not self.lf[x] and not self.quiet[x])
                d.rx_pd_flit_start.value = int(k == 0)
                d.rx_pd_data.value = self.nop[k]
                d.rx_pd_link_event.value = EV_LF if self.lf[x] else (self.ev[x] or 0)
                self.ev[x] = None
                await FallingEdge(d.clk)
                self.flushed += int(d.c_flush.value)
            self.t += 1

    async def am(self):
        self.ev = [EV_AM0, EV_AM1]
        await self.run(1)


RESIL_PINS = (
    "tx_slot", "tx_pd_ready", "tx_pd_flit_start", "tx_pd_group_start", "rx_slot", "rx_pd_valid",
    "rx_pd_flit_start", "rx_pd_data", "rx_pd_data_err", "rx_pd_link_event", "c_beat", "c_seq", "c_poison",
    "fill_bad", "c_ev_rdy", "timed_out", "contain", "uerr", "fw_enable", "pwr_go", "unfold", "cfg_recover_en")


async def pulse(dut, name, v):
    getattr(dut, name).value = v
    await FallingEdge(dut.clk)
    getattr(dut, name).value = 0


IDLE_HOLD = (LF_HOLD + 10 * 20) // 2                # slots a DL stays in DL Idle after a session (dl_notes D20)


async def both_up(dut, r, held=False):
    """Fault-free PLs go to DL Up. held: a session has ended, in DL Up or in DL NOP, so DL Idle may last IDLE_HOLD from
    the end of the fault; otherwise DL NOP follows the firmware enable at once."""
    await r.run(60)
    await pulse(dut, "fw_enable", 0b11)
    # a PL is in DL Idle two flit times after its fault (10 slots each), so before the firmware enable; 10: margin
    limit = 10 + (20 + IDLE_HOLD - 60 if held else 0)
    for t in range(limit + 1):
        if (r.st(0), r.st(1)) == (S_NOP, S_NOP):
            break
        await r.run(1)
    else:
        raise AssertionError(f"sub states {r.st(0)} {r.st(1)}, no DL NOP {limit} slots after the firmware enable")
    dut._log.info(f"DL NOP {t} slots after the firmware enable, at most {limit}")
    await r.run(115)                                 # ten NOP flits and the one that is going out
    await r.am()
    await r.run(20)
    assert (r.st(0), r.st(1)) == (S_UP, S_UP), f"sub states {r.st(0)} {r.st(1)}"


async def resil_nop_exit(dut, chk):
    """DL 2.7.1.3: with Link Resiliency a sub state machine in DL NOP goes to DL Idle when another one leaves DL
    Up. 2.7.1.1 / 2.7.1.2: the replay logic is reset when a sub state machine leaves DL Up and no other one is
    in DL Up. For each reason to leave DL Up: PL 1 waits in DL NOP (its partner sends no DL flits yet) while PL 0,
    the only PL up, goes down. Then dl_notes D20: firmware enables at once, but DL Idle is held for LF_HOLD and
    ten flit times, so that the partner sees four Idle control flits after its own LF_HOLD."""
    await reset(dut, RESIL_PINS)
    dut.c_ev_rdy.value = 1
    dut.cfg_recover_en.value = 1
    r = Resil(dut)

    for why in ("replay timeout", "local fault"):
        await both_up(dut, r, held=why != "replay timeout")
        r.lf[1] = True                               # PL 1 faults past the fault delay, comes back
        await r.run(80)
        assert (r.st(0), r.st(1)) == (S_UP, S_FAULT), f"{why}: sub states {r.st(0)} {r.st(1)}"
        r.lf[1] = False
        await r.run(60)
        r.quiet[1] = True
        await pulse(dut, "fw_enable", 0b11)
        await r.run(125)
        assert (r.st(0), r.st(1)) == (S_UP, S_NOP), f"{why}: sub states {r.st(0)} {r.st(1)}"
        r.flushed = 0
        if why == "local fault":
            r.lf[0] = True
            for _ in range(200):
                await r.run(1)
                if r.st(0) != S_UP:
                    break
        else:
            dut.timed_out.value = 1                  # dl_llr holds it until its reset
            await FallingEdge(dut.clk)
            await r.run(1)
        got = r.st(1)
        await r.run(3)
        got = r.st(1) if got == S_NOP else got
        dut.timed_out.value = 0
        dut._log.info(f"{why}: PL 0 -> {r.st(0)}, PL 1 -> {r.st(1)}, core reset cycles {r.flushed}")
        if got != S_IDLE:
            chk.fail("DL-RESIL-1", f"DL 2.7.1.3: PL 0 left DL Up ({why}), PL 1 stays in state {got} (DL NOP is 2), "
                     f"DL Idle expected")
        if not r.flushed:
            chk.fail("DL-RESIL-1", f"DL 2.7.1.1 / 2.7.1.2: no PL in DL Up ({why}) but the replay logic was not reset")
        await pulse(dut, "fw_enable", 0b11)
        held = 0                                     # slots PL 1 stays in DL Idle, firmware enable pending
        while r.st(1) == S_IDLE and held < 400:
            await r.run(1)
            held += 1
        need = (LF_HOLD + 4 * 20) // 2
        dut._log.info(f"{why}: PL 1 held in DL Idle for {held} slots, then state {r.st(1)}")
        if got == S_IDLE and (held < need or r.st(1) != S_NOP):
            chk.fail("DL-RESIL-1", f"{why}: DL Idle for {held} slots, then state {r.st(1)}: the partner needs {need} "
                     f"to see that the replay logic was reset")
        r.lf = [True, True]                          # start over from DL Fault
        await r.run(90)
        r.lf, r.quiet = [False, False], [False, False]


async def resil_takeover(dut, chk):
    """DL 2.9.4.1, Figures 2-46 to 2-48: folded to PL 0, PL 0 gets a Local Fault: PL 1 powers up and goes to DL Up
    while PL 0 still has the fault. PL 0 receives no AM then, so there is no receive skew to wait for. When the
    fault delay takes PL 0 out of DL Up, the DL stays up on PL 1 and keeps its replay state."""
    await reset(dut, RESIL_PINS)
    dut.c_ev_rdy.value = 1
    dut.cfg_recover_en.value = 1
    r = Resil(dut)
    await both_up(dut, r)
    await pulse(dut, "pwr_go", 0b10)
    await r.run(20)
    assert (r.st(0), r.st(1)) == (S_UP, 4), f"fold: sub states {r.st(0)} {r.st(1)}"
    r.lf[0], r.flushed = True, 0
    t_up = t_down = None
    for t in range(1, 1000):
        await r.run(1)
        if t_up is None and r.st(1) == S_UP:
            t_up = t
        if r.st(0) != S_UP:
            t_down = t
            break
    dut._log.info(f"PL 1 in DL Up after {t_up} slots, PL 0 left DL Up after {t_down}, core reset cycles {r.flushed}")
    if t_up is None:
        chk.fail("DL-RESIL-1", f"DL 2.9.4.1: PL 1 waits in state {r.st(1)} until PL 0 leaves DL Up: the link is lost")
    await r.run(20)
    if r.flushed or int(dut.c_state.value) != 3:
        chk.fail("DL-RESIL-1", f"DL 2.9.4: DL state {int(dut.c_state.value)}, {r.flushed} core reset cycles")


@pyuvm.test()
class DlPacingPerPortTest(BlockTest):
    BODY = staticmethod(dl_pacing_per_port)


@pyuvm.test()
class DlTimeoutMidFlitTest(BlockTest):
    BODY = staticmethod(dl_timeout_mid_flit)


@pyuvm.test()
class ResilNopExitTest(BlockTest):
    BODY = staticmethod(resil_nop_exit)


@pyuvm.test()
class ResilTakeoverTest(BlockTest):
    BODY = staticmethod(resil_takeover)
