"""Focused DL spec compliance tests (DL 2.4, 2.5, 2.7.1.4, 2.7.4.2, 2.8.4) on dl_msg / dl_link / dl_resil / ualink_dl."""
from __future__ import annotations

import os
import random

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink._gen import DL_SECTORS, DlMcmd, DlOp
from ualink.dl.flit import DlFlit, FlitHdr, SegHdr, beats, msg, msg_field, msg_type
from ualink_vip.block import BlockTest
from ualink_vip.checks import Checker
from ualink_vip.dl import DlTxChecker


async def _init_clk_rst(dut, zero_sigs):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in zero_sigs:
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


# ====================================================================== 1. dl_msg spec compliance
async def dl_msg_spec(dut):
    """DL 2.4.2.5 / 2.4.3.2 / 2.4.3.3: Basic No-Op, Ch4 NACK, confirming-ACK rsp match, LW lockout, Control mclass."""
    await _init_clk_rst(dut, (
        "flush", "up_start", "cfg_dev_id", "cfg_dev_type", "cfg_port", "cfg_rate",
        "req_basic", "req_type", "rx_valid", "rx_dw", "tx_pop",
        "lw_req", "lw_tgt", "lw_prio", "lw_cur", "lw_lock_clr",
    ))
    dut.cfg_dev_id.value = 10
    dut.cfg_dev_type.value = 0
    dut.cfg_port.value = 3
    dut.cfg_rate.value = 31250

    async def send_rx(dw):
        dut.rx_valid.value = 1
        dut.rx_dw.value = dw
        await FallingEdge(dut.clk)
        dut.rx_valid.value = 0

    async def drain_tx():
        out = []
        while int(dut.tx_valid.value):
            out.append(int(dut.tx_dw.value))
            dut.tx_pop.value = 1
            await FallingEdge(dut.clk)
            dut.tx_pop.value = 0
        return out

    # 1. Basic No-Op (DL 2.4.2.5): silently accepted, no err, no response
    dut.rx_valid.value = 1
    dut.rx_dw.value = msg("NOOP")
    await FallingEdge(dut.clk)
    assert int(dut.err.value) == 0, "DL 2.4.2.5: Basic No-Op raised err=1"
    dut.rx_valid.value = 0
    await FallingEdge(dut.clk)
    assert await drain_tx() == [], "DL 2.4.2.5: Basic No-Op generated a response"

    # 2. Unsupported Channel 4 Online (DL 2.4.3.2): must NACK (not ACK) and not raise err
    dut.rx_valid.value = 1
    dut.rx_dw.value = msg("CHANNEL", command=DlMcmd.REQUEST, target=0b1100, response=0)
    await FallingEdge(dut.clk)
    ch4_err = int(dut.err.value)
    dut.rx_valid.value = 0
    await FallingEdge(dut.clk)
    tx = await drain_tx()
    assert len(tx) == 1 and msg_type(tx[0]) == "CHANNEL" and msg_field(tx[0], "command") == DlMcmd.NACK, \
        f"DL 2.4.3.2: unsupported Channel 4 Online must NACK, got {[hex(x) for x in tx]}"
    assert ch4_err == 0, "DL 2.4.3.2: NACKing unsupported Channel 4 should not set err"

    # 3. Channel confirming ACK must verify rsp == conf_q
    await send_rx(msg("CHANNEL", command=DlMcmd.REQUEST, target=0b1000, response=0))
    tx = await drain_tx()
    assert len(tx) == 1 and msg_field(tx[0], "command") == DlMcmd.ACK
    dut.rx_valid.value = 1
    dut.rx_dw.value = msg("CHANNEL", command=DlMcmd.ACK, target=0b1000, response=0b0000)  # wrong rsp!
    await FallingEdge(dut.clk)
    bad_conf_err = int(dut.err.value)
    dut.rx_valid.value = 0
    await FallingEdge(dut.clk)
    assert int(dut.tl_tx_open.value) == 0, "Channel confirming ACK with wrong rsp opened Channel 0"
    assert bad_conf_err == 1, "Channel confirming ACK with wrong rsp did not raise err"
    # Now send matching confirming ACK to open Channel 0 cleanly
    await send_rx(msg("CHANNEL", command=DlMcmd.ACK, target=0b1000, response=0b1000))
    await FallingEdge(dut.clk)
    assert int(dut.tl_tx_open.value) == 1

    # 4. Soft lockout must NOT be set on an invalid / NACKed priority LW request (DL 2.4.3.3)
    dut.lw_cur.value = 0b0000
    bad_lw = msg("LINK_WIDTH", command=DlMcmd.REQUEST, target=0b0000, response=0) | (1 << 15)  # same width + prio=1
    await send_rx(bad_lw)
    tx = await drain_tx()
    assert len(tx) == 1 and msg_field(tx[0], "command") == DlMcmd.NACK
    assert int(dut.lw_lock.value) == 0, "DL 2.4.3.3: NACKed/invalid priority LW request latched lw_lock=1"

    # 5. Control mclass single-outstanding rule (DL 2.4.3): lw_req blocked while Channel request outstanding
    dut.flush.value = 1
    await FallingEdge(dut.clk)
    dut.flush.value = 0
    dut.up_start.value = 1
    await FallingEdge(dut.clk)
    dut.up_start.value = 0
    await drain_tx()  # pops the CHANNEL REQUEST (own_v_q stays 1 waiting for ACK)
    dut.lw_cur.value = 0b0000
    dut.lw_tgt.value = 0b0001
    dut.lw_req.value = 1
    await FallingEdge(dut.clk)
    dut.lw_req.value = 0
    await FallingEdge(dut.clk)
    assert int(dut.lw_busy.value) == 0, "DL 2.4.3: lw_req issued concurrently while Channel request was outstanding"


# ====================================================================== 2. dl_link LF_HOLD + idles_q
async def dl_link_lf_hold(dut):
    """DL 2.7.1.4: Idle flits arriving during the LF_HOLD window after a short LF must not drop DL Up."""
    await _init_clk_rst(dut, (
        "fw_enable", "auto_nop", "up_ok", "le_flit", "le_good", "le_idle", "le_rf", "le_lf",
        "le_ctrl", "le_pwrdn", "nop_sent", "timed_out", "contain", "uerr", "pwr_go", "pwr_rx_ok",
        "unfold", "recover",
    ))
    dut.up_ok.value = 1
    # Fault -> Idle -> NOP -> Up
    await ClockCycles(dut.clk, 25)
    await FallingEdge(dut.clk)
    assert int(dut.state.value) == 1, f"expected S_IDLE, got {int(dut.state.value)}"
    dut.fw_enable.value = 1
    await FallingEdge(dut.clk)
    dut.fw_enable.value = 0
    for _ in range(12):
        dut.nop_sent.value = 1
        dut.le_flit.value = 1
        dut.le_good.value = 1
        await FallingEdge(dut.clk)
    dut.nop_sent.value = 0
    dut.le_flit.value = 0
    dut.le_good.value = 0
    await FallingEdge(dut.clk)
    assert int(dut.state.value) == 3, f"expected S_UP, got {int(dut.state.value)}"

    # Short local fault (5 cycles < FAULT_DELAY=64)
    dut.le_lf.value = 1
    await ClockCycles(dut.clk, 5)
    await FallingEdge(dut.clk)
    dut.le_lf.value = 0
    assert int(dut.state.value) == 3

    # During LF_HOLD (30 cycles), 4 Idle flits arrive (partner RS answering our RF)
    for _ in range(4):
        dut.le_idle.value = 1
        dut.le_ctrl.value = 1
        await FallingEdge(dut.clk)
        dut.le_idle.value = 0
        dut.le_ctrl.value = 0
        await FallingEdge(dut.clk)

    # Now wait past LF_HOLD with NO further Idle flits -> link must stay in S_UP
    await ClockCycles(dut.clk, 45)
    await FallingEdge(dut.clk)
    assert int(dut.state.value) == 3, \
        f"DL 2.7.1.4: Idles seen during LF_HOLD falsely dropped S_UP to state {int(dut.state.value)}"


# ====================================================================== 3. dl_resil PL-ID & unfold skew
async def _resil_up(dut, recover_en=1):
    """Reset, then bring both PLs of dl_resil to DL Up. Returns the beats of a good NOP flit."""
    await _init_clk_rst(dut, (
        "tx_slot", "tx_pd_ready", "tx_pd_flit_start", "tx_pd_group_start",
        "rx_slot", "rx_pd_valid", "rx_pd_flit_start", "rx_pd_data", "rx_pd_data_err", "rx_pd_link_event",
        "c_beat", "c_seq", "c_poison", "fill_bad", "c_ev_rdy",
        "timed_out", "contain", "uerr", "fw_enable", "pwr_go", "unfold", "cfg_recover_en",
    ))
    dut.c_ev_rdy.value = 1
    dut.cfg_recover_en.value = recover_en

    # Bring both PLs from S_FAULT -> S_IDLE -> S_NOP -> S_UP with EV_AM0 on PL0 and EV_AM1 on PL1
    await ClockCycles(dut.clk, 50)
    await FallingEdge(dut.clk)
    dut.fw_enable.value = 0b11
    await FallingEdge(dut.clk)
    dut.fw_enable.value = 0

    # Send AM0 on PL0, AM1 on PL1 to establish valid initial skew
    dut.rx_slot.value = 0b01
    dut.rx_pd_link_event.value = 4  # EV_AM0
    await FallingEdge(dut.clk)
    dut.rx_slot.value = 0b10
    dut.rx_pd_link_event.value = 5  # EV_AM1
    await FallingEdge(dut.clk)
    dut.rx_slot.value = 0
    dut.rx_pd_link_event.value = 0

    # Send 11 NOP starts + 3 good DL flits on each PL so both enter S_UP
    nop_b = beats(DlFlit(FlitHdr(DlOp.ORG, False, seq=0)).to_bytes())
    for flit_i in range(12):
        for beat_i in range(10):
            for pl in (0, 1):
                dut.tx_slot.value = 1 << pl
                dut.tx_pd_ready.value = 1
                dut.tx_pd_flit_start.value = int(beat_i == 0)
                dut.rx_slot.value = 1 << pl
                dut.rx_pd_valid.value = int(flit_i < 4)
                dut.rx_pd_flit_start.value = int(flit_i < 4 and beat_i == 0)
                dut.rx_pd_data.value = nop_b[beat_i] if flit_i < 4 else 0
                dut.rx_pd_data_err.value = 0
                dut.rx_pd_link_event.value = 0
                await FallingEdge(dut.clk)
    dut.tx_slot.value = 0
    dut.tx_pd_ready.value = 0
    dut.rx_slot.value = 0
    dut.rx_pd_valid.value = 0
    await ClockCycles(dut.clk, 6)
    await FallingEdge(dut.clk)
    assert int(dut.c_state.value) == 3, f"expected both PLs S_UP, sub_state={int(dut.sub_state.value):#x}"
    return nop_b


async def dl_resil_spec(dut):
    """DL 2.7.4.2 & 2.8.4: duplicate PL-ID containment and fresh skew requirement after unfold."""
    nop_b = await _resil_up(dut)

    # Part A (DL 2.8.4): Fold PL1 -> S_PWR, then unfold PL1 -> S_FAULT -> S_IDLE -> S_NOP.
    # Without a fresh AM/RAM pair, PL1 must NOT jump back to S_UP using stale pre-fold skew!
    dut.pwr_go.value = 0b10
    await FallingEdge(dut.clk)
    dut.pwr_go.value = 0
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    assert ((int(dut.sub_state.value) >> 3) & 7) == 4, "PL1 did not enter S_PWR"
    dut.unfold.value = 1
    await FallingEdge(dut.clk)
    dut.unfold.value = 0
    await ClockCycles(dut.clk, 50)  # S_FAULT -> S_IDLE -> auto_nop -> S_NOP
    await FallingEdge(dut.clk)
    assert ((int(dut.sub_state.value) >> 3) & 7) == 2, \
        f"PL1 expected S_NOP after unfold, got {(int(dut.sub_state.value) >> 3) & 7}"
    # Send 12 NOP starts + 3 good flits on PL1 with NO AM/RAM -> must remain in S_NOP waiting for fresh skew!
    for flit_i in range(12):
        for beat_i in range(10):
            dut.tx_slot.value = 0b10
            dut.tx_pd_ready.value = 1
            dut.tx_pd_flit_start.value = int(beat_i == 0)
            dut.rx_slot.value = 0b10
            dut.rx_pd_valid.value = int(flit_i < 4)
            dut.rx_pd_flit_start.value = int(flit_i < 4 and beat_i == 0)
            dut.rx_pd_data.value = nop_b[beat_i] if flit_i < 4 else 0
            await FallingEdge(dut.clk)
    dut.tx_slot.value = 0
    dut.tx_pd_ready.value = 0
    dut.rx_slot.value = 0
    dut.rx_pd_valid.value = 0
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    assert ((int(dut.sub_state.value) >> 3) & 7) == 2, \
        "DL 2.8.4: unfolded PL1 jumped to S_UP using stale pre-fold skew without fresh AM/RAM alignment"

    # Deliver fresh AM0 on PL0 + AM1 on PL1, then 2 consecutive good DL flits (AM is a control flit, D12)
    dut.rx_slot.value = 0b01
    dut.rx_pd_link_event.value = 4  # EV_AM0
    await FallingEdge(dut.clk)
    dut.rx_slot.value = 0b10
    dut.rx_pd_link_event.value = 5  # EV_AM1
    await FallingEdge(dut.clk)
    dut.rx_slot.value = 0
    dut.rx_pd_link_event.value = 0
    for _ in range(3):
        for beat_i in range(10):
            dut.rx_slot.value = 0b10
            dut.rx_pd_valid.value = 1
            dut.rx_pd_flit_start.value = int(beat_i == 0)
            dut.rx_pd_data.value = nop_b[beat_i]
            await FallingEdge(dut.clk)
    dut.rx_slot.value = 0
    dut.rx_pd_valid.value = 0
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    assert ((int(dut.sub_state.value) >> 3) & 7) == 3, "PL1 did not enter S_UP after fresh AM pair"

    # Part B (DL 2.7.4.2): Duplicate PL-ID (EV_AM0 on PL1 while PL0 holds PL-ID 0) -> containment!
    dut.rx_slot.value = 0b10
    dut.rx_pd_link_event.value = 4  # EV_AM0 on PL1 (duplicate!)
    await FallingEdge(dut.clk)
    dut.rx_slot.value = 0
    dut.rx_pd_link_event.value = 0
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    assert int(dut.c_state.value) == 1, \
        f"DL 2.7.4.2: duplicate PL-ID did not trigger containment to DL Idle (c_state={int(dut.c_state.value)})"


def _sub(dut, x):
    return (int(dut.sub_state.value) >> (3 * x)) & 7


async def _local_fault(dut, pl, cycles):
    """Hold a Local Fault on one PL, in its receive slots."""
    for c in range(cycles):
        dut.rx_slot.value = 1 << (c % 2)
        dut.rx_pd_link_event.value = 0xF if c % 2 == pl else 0
        await FallingEdge(dut.clk)
    dut.rx_slot.value = 1 << pl          # the PL's next slot reports no fault
    dut.rx_pd_link_event.value = 0
    await FallingEdge(dut.clk)
    dut.rx_slot.value = 0


async def dl_resil_idle_once(dut):
    """DL 2.7.1.2: without firmware, DL Idle -> DL NOP is allowed only the first time DL Idle is entered after
    DL PwrDn. PL1 faults in its first DL Idle cycle; the second time it must wait for the firmware."""
    await _resil_up(dut)
    dut.pwr_go.value = 0b10
    await FallingEdge(dut.clk)
    dut.pwr_go.value = 0
    dut.unfold.value = 1
    await FallingEdge(dut.clk)
    dut.unfold.value = 0
    for _ in range(100):
        if _sub(dut, 1) == 1:
            break
        await FallingEdge(dut.clk)
    assert (_sub(dut, 0), _sub(dut, 1)) == (3, 1), f"setup: sub_state={int(dut.sub_state.value):#o}"
    dut.rx_slot.value = 0b10
    dut.rx_pd_link_event.value = 0xF     # Local Fault on PL1
    await FallingEdge(dut.clk)
    assert _sub(dut, 1) == 0, "setup: PL1 did not go to DL Fault"
    dut.rx_pd_link_event.value = 0
    await FallingEdge(dut.clk)
    dut.rx_slot.value = 0
    await ClockCycles(dut.clk, 60)
    await FallingEdge(dut.clk)
    assert _sub(dut, 0) == 3, "setup: PL0 left DL Up"
    assert _sub(dut, 1) == 1, \
        f"DL 2.7.1.2: second DL Idle since DL PwrDn, no firmware enable, but PL1 went on to state {_sub(dut, 1)}"


async def dl_resil_pwrdn_exit(dut):
    """DL 2.7.1.5, 2.9.4: PL1 leaves DL PwrDn when the active PL0 indicates a fault, whatever cfg_recover_en is.
    2.7.1.2: that bit only allows the DL Idle -> DL NOP step without firmware."""
    await _resil_up(dut, recover_en=0)
    dut.pwr_go.value = 0b10
    await FallingEdge(dut.clk)
    dut.pwr_go.value = 0
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    assert (_sub(dut, 0), _sub(dut, 1)) == (3, 4), f"setup: sub_state={int(dut.sub_state.value):#o}"
    await _local_fault(dut, 0, 10)       # shorter than FAULT_DELAY: PL0 stays in DL Up
    assert _sub(dut, 0) == 3, "setup: PL0 left DL Up"
    assert _sub(dut, 1) != 4, "DL 2.7.1.5: PL1 stayed in DL PwrDn although the active PL indicated a fault"
    await ClockCycles(dut.clk, 60)
    await FallingEdge(dut.clk)
    assert _sub(dut, 1) == 1, f"DL 2.7.1.2: PL1 in state {_sub(dut, 1)}, expected DL Idle: recovery is not enabled"
    dut.fw_enable.value = 0b10
    await FallingEdge(dut.clk)
    dut.fw_enable.value = 0
    await FallingEdge(dut.clk)
    assert _sub(dut, 1) == 2, "firmware could not take PL1 from DL Idle to DL NOP"


# ====================================================================== 4. ualink_dl transmitter pacing (DL 2.5)
async def dl_tx_pacing(dut):
    """DL 2.5: when peer advertises TL rate < 31250 (e.g. 15625 = 50%), ualink_dl paces tl_tx_ready."""
    await _init_clk_rst(dut, (
        "tl_tx_valid", "tl_tx_flit", "tl_tx_m",
        "tx_slot", "tx_slot_b", "tx_pd_ready", "tx_pd_flit_start", "tx_pd_group_start",
        "rx_slot", "rx_slot_b", "rx_pd_valid", "rx_pd_flit_start", "rx_pd_data",
        "rx_pd_data_err", "rx_pd_link_event",
        "fw_enable", "cfg_dev_id", "cfg_port", "cfg_rate", "req_basic", "req_type",
        "err_inject", "lw_req", "lw_tgt", "lw_prio", "lw_lock_clr", "cfg_recover_en",
    ))
    dut.tx_slot.value = 1
    dut.rx_slot.value = 1
    dut.cfg_rate.value = 31250

    async def send_dl_flit(flit_bytes):
        bs = beats(flit_bytes)
        for i, b in enumerate(bs):
            dut.tx_pd_ready.value = int(dut.tx_dp_active.value)
            dut.tx_pd_flit_start.value = int(i == 0 and int(dut.tx_dp_active.value))
            dut.tx_pd_group_start.value = int(i == 0 and int(dut.tx_dp_active.value))
            dut.rx_pd_valid.value = 1
            dut.rx_pd_flit_start.value = int(i == 0)
            dut.rx_pd_data.value = b
            await FallingEdge(dut.clk)
        dut.rx_pd_valid.value = 0
        dut.rx_pd_flit_start.value = 0

    # Bring link to DL Up
    await ClockCycles(dut.clk, 25)
    await FallingEdge(dut.clk)
    dut.fw_enable.value = 1
    await FallingEdge(dut.clk)
    dut.fw_enable.value = 0
    nop_bytes = DlFlit(FlitHdr(DlOp.ORG, False, seq=0)).to_bytes()
    for _ in range(12):
        await send_dl_flit(nop_bytes)
    assert int(dut.link_state.value) == 3, f"expected DL Up, got {int(dut.link_state.value)}"

    # Deliver payload flit 1: Channel 0 Online ACK (confirms DUT's request) + TL_RATE request with rate=15625 (50%)
    sh = [SegHdr(alt=True).pack(), SegHdr(alt=True).pack(), 0, 0, 0]
    sec = [0] * 157
    sec[0] = msg("CHANNEL", command=DlMcmd.ACK, target=0b1000, response=0b1000)
    sec[32] = msg("TL_RATE", rate=15625)
    f1 = DlFlit(FlitHdr(DlOp.ORG, True, seq=1), sh, sec).to_bytes()
    await send_dl_flit(f1)
    for _ in range(2):
        await send_dl_flit(nop_bytes)
    assert int(dut.link_up.value) == 1, "Channel 0 not online"
    assert int(dut.peer_rate.value) == 15625 and (int(dut.peer_valid.value) & 1), "peer_rate not captured"

    # Pump continuous TL flits for 400 cycles (REPLAY=64 > 40 DL flits so LLR never stalls)
    accepted = 0
    dut.tl_tx_valid.value = 1
    dut.tl_tx_flit.value = 0xCAFE_BABE
    dut.tl_tx_m.value = 0
    for c in range(400):
        dut.tx_pd_ready.value = 1
        dut.tx_pd_flit_start.value = int(c % 10 == 0)
        dut.tx_pd_group_start.value = int(c % 40 == 0)
        await FallingEdge(dut.clk)
        if int(dut.tl_tx_ready.value):
            accepted += 1
    dut.tl_tx_valid.value = 0
    # Unpaced DL (10 beats/flit, 5 segs x ~9.8 TL flits/DL flit) accepts ~350-380 TL flits in 400 cycles.
    # Paced to peer_rate=15625 (50% of 31250), it must accept ~200 (<= 230, >= 140)!
    assert 140 <= accepted <= 230, \
        f"DL 2.5 pacing failed: accepted {accepted}/400 TL flits at peer_rate=15625 (expected ~200)"


@pyuvm.test()
class DlMsgSpecTest(BlockTest):
    BODY = staticmethod(dl_msg_spec)


@pyuvm.test()
class DlLinkLfHoldTest(BlockTest):
    BODY = staticmethod(dl_link_lf_hold)


@pyuvm.test()
class DlResilSpecTest(BlockTest):
    BODY = staticmethod(dl_resil_spec)


@pyuvm.test()
class DlResilIdleOnceTest(BlockTest):
    BODY = staticmethod(dl_resil_idle_once)


@pyuvm.test()
class DlResilPwrDnExitTest(BlockTest):
    BODY = staticmethod(dl_resil_pwrdn_exit)


@pyuvm.test()
class DlTxPacingTest(BlockTest):
    BODY = staticmethod(dl_tx_pacing)


async def _bring_up_dl_pair(dut, n_tl=30):
    import blk_dl_pair as dp

    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    pair = dp.Pair(dut, dp.Cfg(n_tl=n_tl, p_tl=0.5, max_cycles=12000), random.Random(101))
    for s in dp.SIDES:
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
    for s in dp.SIDES:
        cocotb.start_soon(dp.tl_source(dut, pair, s, random.Random(200 + ord(s))))
        cocotb.start_soon(dp.firmware(dut, pair, s))
    return dp, pair


# ====================================================================== 5. Basic DL Message Exchange (DL 2.4.2)
async def dl_basic_message_exchange(dut):
    """DL 2.4.2: Two ualink_dl instances exchange all 4 Basic message types (TL_RATE, DEVICE_ID, PORT_NUM, TX_READY)."""
    dp, pair = await _bring_up_dl_pair(dut, n_tl=30)

    async def all_basic_reqs(s: str):
        while not int(pair.sig(s, "link_up").value):
            await FallingEdge(dut.clk)
        for t in (0, 1, 2, 3):  # 0=TL_RATE, 1=DEVICE_ID, 2=PORT_NUM, 3=TX_READY
            while int(pair.sig(s, "req_busy").value):
                await FallingEdge(dut.clk)
            pair.sig(s, "req_type").value = t
            pair.sig(s, "req_basic").value = 1
            await FallingEdge(dut.clk)
            pair.sig(s, "req_basic").value = 0
            await FallingEdge(dut.clk)
            while int(pair.sig(s, "req_busy").value):
                await FallingEdge(dut.clk)

    tasks = [cocotb.start_soon(all_basic_reqs(s)) for s in dp.SIDES]
    while pair.c < 12000:
        await FallingEdge(dut.clk)
        pair.step()
        if all(t.done() for t in tasks) and all(len(pair.sent[s]) >= 30 for s in dp.SIDES) and \
                all(pair.got_pos[s] == len(pair.sent[dp.PEER[s]]) - 1 for s in dp.SIDES):
            break

    assert all(t.done() for t in tasks), "all 4 req_basic types did not complete"
    for s in dp.SIDES:
        assert int(pair.sig(s, "peer_valid").value) == 0b111
        assert pair.ev[s][5] == 0, f"{s}: unexpected msg_err {pair.ev[s]}"
        assert {"TL_RATE", "DEVICE_ID", "PORT_NUM", "TX_READY"}.issubset(set(pair.chk[s].msgs))
    cov_dir = os.environ.get("COV_DIR")
    if cov_dir:
        for s in dp.SIDES:
            pair.chk[s].cov.export(f"blk_dl_basic_msg_{s}", cov_dir)


# ====================================================================== 6. DL Rx NOOP / UART / PENDING (DL 2.4)
async def dl_rx_noop_uart_pending(dut):
    """DL 2.4.2.5 / 2.4.3 / 2.4.4: ualink_dl receives NOOP, UART_DATA, and CHANNEL(PENDING) with zero msg_err."""
    dp, pair = await _bring_up_dl_pair(dut, n_tl=10)
    while pair.c < 8000:
        await FallingEdge(dut.clk)
        pair.step()
        if all(int(pair.sig(s, "link_up").value) for s in dp.SIDES) and \
                all(len(pair.sent[s]) >= 10 for s in dp.SIDES) and \
                all(pair.got_pos[s] == len(pair.sent[dp.PEER[s]]) - 1 for s in dp.SIDES):
            break
    for _ in range(30):
        await FallingEdge(dut.clk)
        pair.step()

    peer_chk = DlTxChecker("peer_msg", Checker(dut._log, "dl_rx_msgs"))
    dws = [
        msg("NOOP"),
        msg("UART_DATA"),
        msg("CHANNEL", command=DlMcmd.PENDING, target=0b1000, response=0),
    ]
    next_seq = (pair.chk["a"].last_new % 511) + 1
    for idx, dw in enumerate(dws):
        f_chk = DlFlit(FlitHdr(DlOp.ORG, True, idx + 1), sh=[SegHdr(alt=True).pack(), 0, 0, 0, 0],
                       sectors=[dw] + [0] * (DL_SECTORS - 1))
        peer_chk.flit(f_chk.to_bytes())
        f_dut = DlFlit(FlitHdr(DlOp.ORG, True, next_seq), sh=[SegHdr(alt=True).pack(), 0, 0, 0, 0],
                       sectors=[dw] + [0] * (DL_SECTORS - 1))
        next_seq = (next_seq % 511) + 1
        for k, bbeat in enumerate(beats(f_dut.to_bytes())):
            pair.sig("b", "rx_pd_valid").value = 1
            pair.sig("b", "rx_pd_flit_start").value = int(k == 0)
            pair.sig("b", "rx_pd_data").value = bbeat
            pair.sig("b", "rx_pd_data_err").value = 0
            pair.sig("b", "rx_pd_link_event").value = 0
            await FallingEdge(dut.clk)
            assert (int(pair.sig("b", "ev").value) & (1 << 5)) == 0, f"ualink_dl raised msg_err on {dw:#010x}"
        pair.sig("b", "rx_pd_valid").value = 0
        pair.sig("b", "rx_pd_flit_start").value = 0
        await ClockCycles(dut.clk, 5)
        await FallingEdge(dut.clk)
        assert (int(pair.sig("b", "ev").value) & (1 << 5)) == 0, f"ualink_dl raised msg_err on {dw:#010x}"

    assert not peer_chk.chk.errors, f"peer_chk errors: {peer_chk.chk.errors}"
    cov_dir = os.environ.get("COV_DIR")
    if cov_dir:
        peer_chk.cov.export("blk_dl_rx_msgs", cov_dir)


@pyuvm.test()
class DlBasicMessageExchangeTest(BlockTest):
    BODY = staticmethod(dl_basic_message_exchange)


@pyuvm.test()
class DlRxNoopUartPendingTest(BlockTest):
    BODY = staticmethod(dl_rx_noop_uart_pending)
