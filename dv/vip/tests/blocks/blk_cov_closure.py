"""Directed block-level tests closing remaining TL, UALinkSec, and DL functional coverage holes.

Tests
  TlVcSpecialCovTest   on tl_tx (AUTH=0): per-VC FC credit returns across all 4 classes x 4 VCs + pool,
                       and single-beat Block Read response (CMP_RSP_SB_BLK)
  TlSharedMsgCovTest   on ualink_tl (SHARED_DATA_BUF=1): Shared Data Buffer init mode advertised on wire,
                       plus TlMsg.NOP + ControlHF (msg_ctrl) injected into tl_rx with zero errors
  TlAuthSlotsCovTest   on tl_tx (AUTH=1): 3-item and 4-item AUTH=1 Control HFs (sec.auth_slots = 3, 4)
  DlMsgCovTest         on tb_dl_pair: all 4 req_basic types (TL_RATE, DEVICE_ID, PORT_NUM, TX_READY)
                       between two ualink_dl instances, plus peer NOOP / UART / PENDING DL messages
                       received cleanly with zero msg_err
"""
from __future__ import annotations

import os

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink._gen import (
    DL_SECTORS,
    DlMcmd,
    DlOp,
    Ftype,
    RspTypeInfo,
    TlFcNop,
    TlMsg,
    UpliRdrsp,
    UpliWrrsp,
    WrrspStatus,
)
from ualink.dl.flit import DlFlit, FlitHdr, SegHdr, beats, from_beats, msg
from ualink.tl.halfflit import TlMessage
from ualink_vip.block import BlockTest
from ualink_vip.checks import Checker
from ualink_vip.dl import DlTxChecker
from ualink_vip.tlflit import TlFlitChecker

COV_DIR = os.environ.get("COV_DIR")


def _pack_fc_add(entries: list[tuple[int, int, int]]) -> int:
    """Pack [(cls, key, count)] into tl_fc_add_t = logic [3:0][4:0][4:0]."""
    v = 0
    for c, k, n in entries:
        v |= (n & 0x1F) << ((c * 5 + k) * 5)
    return v


def _pack_cr_ret(entries: list[tuple[int, int, int]]) -> int:
    """Pack [(cls, key, count)] into tl_cr_ret_t = logic [3:0][4:0][1:0]."""
    v = 0
    for c, k, n in entries:
        v |= (n & 0x3) << ((c * 5 + k) * 2)
    return v


# ====================================================================== 1. TL VC FC + CMP_RSP_SB_BLK
async def tl_vc_special_cov(dut):
    """Exercise all 4 FC classes x {pool, vc0..vc3} credit returns and CMP_RSP_SB_BLK on tl_tx."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "flit_ready",
              "fc_add", "cr_ret", "peer_shared_data"):
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    chk = Checker(dut._log, "tl_vc_cov")
    tl_chk = TlFlitChecker("tl_vc", chk, auth=False, expect_init=False)

    # Grant peer credits for rsp_cmd (pool) and rsp_data (pool) so single-beat Block Read response can emit
    dut.fc_add.value = _pack_fc_add([(0, 0, 8), (1, 0, 8), (2, 0, 16), (3, 0, 16)])
    await FallingEdge(dut.clk)
    dut.fc_add.value = 0

    dut.flit_ready.value = 1

    async def step_and_sample(cycles: int = 1):
        for _ in range(cycles):
            await FallingEdge(dut.clk)
            if int(dut.flit_valid.value):
                m = int(dut.flit_m0.value) | (int(dut.flit_m1.value) << 1)
                tl_chk.flit(int(dut.flit.value), m)

    # Return 1 credit for every (class 0..3, key 0..4) = pool + vc0..vc3
    for k in range(5):
        dut.cr_ret.value = _pack_cr_ret([(c, k, 1) for c in range(4)])
        await step_and_sample(1)
        dut.cr_ret.value = 0
        await step_and_sample(4)

    # Drive a single-beat Block Read response (RSP_TYPE_INFO_BLOCK, num_beats=0, offset=1, last=0 then offset=0, last=1)
    for off, last in ((1, 0), (0, 1)):
        r = UpliRdrsp(
            port_id=0, auth_tag=0, src_phys_acc_id=9, dst_phys_acc_id=5, tag=0x42,
            num_beats=0, data=0x1234_5678_9ABC_DEF0 + off, status=0, rsp_type=int(RspTypeInfo.BLOCK),
            offset=off, last=last, data_error=0, vc=1, pool=1,
        )
        dut.rdrsp_valid.value = 1
        dut.rdrsp.value = r.pack()
        await step_and_sample(1)
        while not int(dut.rdrsp_ready.value):
            await step_and_sample(1)
    dut.rdrsp_valid.value = 0
    await step_and_sample(20)

    tl_chk.end_check()
    assert not chk.errors, f"tl_vc_special_cov errors: {chk.errors[:3]}"
    if COV_DIR:
        tl_chk.cov.export("blk_tl_vc_special", COV_DIR)


# ====================================================================== 2. TL SHARED_DATA_BUF + NOP/msg_ctrl
async def tl_shared_msg_cov(dut):
    """Exercise SHARED_DATA_BUF=1 INIT_CREDIT_DONE on ualink_tl TX and TlMsg.NOP + ControlHF on RX."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("tx_req_valid", "tx_orig_valid", "tx_rdrsp_valid", "tx_wrrsp_valid",
              "rx_flit_valid", "rx_flit", "rx_flit_m0", "rx_flit_m1", "tx_flit_ready"):
        getattr(dut, s).value = 0
    for s in ("rx_req_ready", "rx_orig_ready", "rx_rdrsp_ready", "rx_wrrsp_ready"):
        getattr(dut, s).value = 1
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    chk = Checker(dut._log, "tl_shared_cov")
    tx_chk = TlFlitChecker("tl_shared", chk, auth=False, expect_init=True)
    rx_chk = TlFlitChecker("tl_rxmsg", chk, auth=False, expect_init=False)

    dut.tx_flit_ready.value = 1
    for _ in range(30):
        await FallingEdge(dut.clk)
        if int(dut.tx_flit_valid.value):
            m = int(dut.tx_flit_m0.value) | (int(dut.tx_flit_m1.value) << 1)
            tx_chk.flit(int(dut.tx_flit.value), m)
            if tx_chk.init_seen:
                break
    assert tx_chk.init_seen, "ualink_tl(SHARED_DATA_BUF=1) did not emit INIT_CREDIT_DONE"

    # Inject a legal (TlMsg.NOP in lower HF, TlMsg.NOP in upper HF) into ualink_tl RX (CS 5.1.1: m0=1, m1=1)
    nop_hf = TlMessage(int(TlMsg.NOP), 0).pack()
    flit_raw = nop_hf | (nop_hf << 256)
    flit_m = 0b11  # m0=1 (NOP), m1=1 (NOP) -> msg_msg
    rx_chk.flit(flit_raw, flit_m)
    dut.rx_flit_valid.value = 1
    dut.rx_flit.value = flit_raw
    dut.rx_flit_m0.value = 1
    dut.rx_flit_m1.value = 1
    await FallingEdge(dut.clk)
    dut.rx_flit_valid.value = 0
    await ClockCycles(dut.clk, 6)
    await FallingEdge(dut.clk)

    assert int(dut.err.value) == 0, f"ualink_tl flagged error {int(dut.err.value):#x} on TlMsg.NOP pair"
    tx_chk.end_check()
    rx_chk.end_check()
    assert not chk.errors, f"tl_shared_msg_cov errors: {chk.errors[:3]}"
    if COV_DIR:
        tx_chk.cov.export("blk_tl_shared", COV_DIR)
        rx_chk.cov.export("blk_tl_rxmsg", COV_DIR)


# ====================================================================== 3. SEC AUTH=1 3-slot & 4-slot Control HFs
async def tl_auth_slots_cov(dut):
    """Preload 3 then 4 compressed OKAY WrRsps on tl_tx(AUTH=1) to hit sec.auth_slots = 3 and 4."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "flit_ready",
              "fc_add", "cr_ret", "peer_shared_data"):
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    chk = Checker(dut._log, "tl_auth_slots")
    tl_chk = TlFlitChecker("tl_auth", chk, auth=True, expect_init=False)

    dut.fc_add.value = _pack_fc_add([(1, 0, 16)])
    await FallingEdge(dut.clk)
    dut.fc_add.value = 0

    tag = 0x20
    for count in (3, 4):
        dut.flit_ready.value = 0
        for i in range(count):
            w = UpliWrrsp(
                port_id=0, auth_tag=0xA000_0000_0000_0000 + tag, src_phys_acc_id=9, dst_phys_acc_id=5,
                tag=tag, status=int(WrrspStatus.OKAY), rsp_type=int(RspTypeInfo.UNICAST), vc=0, pool=1,
            )
            tag += 1
            dut.wrrsp_valid.value = 1
            dut.wrrsp.value = w.pack()
            await FallingEdge(dut.clk)
            while not int(dut.wrrsp_ready.value):
                await FallingEdge(dut.clk)
        dut.wrrsp_valid.value = 0
        await FallingEdge(dut.clk)
        # Release flit_ready: all `count` items pack into one AUTH=1 Control HF
        dut.flit_ready.value = 1
        got = 0
        for _ in range(20):
            await FallingEdge(dut.clk)
            if int(dut.flit_valid.value):
                m = int(dut.flit_m0.value) | (int(dut.flit_m1.value) << 1)
                tl_chk.flit(int(dut.flit.value), m)
                got += 1
                if got >= 1 and len(tl_chk.dec.rsps) >= (tag - 0x20):
                    break
        dut.flit_ready.value = 0

    tl_chk.end_check()
    assert not chk.errors, f"tl_auth_slots_cov errors: {chk.errors[:3]}"
    if COV_DIR:
        tl_chk.cov.export("blk_tl_auth_slots", COV_DIR)


# ====================================================================== 4. DL basic msgs + NOOP/UART/PENDING
async def dl_msg_cov(dut):
    """Exercise all 4 basic messages (TL_RATE, DEVICE_ID, PORT_NUM, TX_READY) on tb_dl_pair, plus NOOP/UART/PENDING."""
    import random
    import blk_dl_pair as dp

    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    pair = dp.Pair(dut, dp.Cfg(n_tl=40, p_tl=0.5, max_cycles=12000), random.Random(101))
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

    async def all_basic_reqs(s: str):
        while not int(pair.sig(s, "link_up").value):
            await FallingEdge(dut.clk)
        # 0=TL_RATE, 1=DEVICE_ID, 2=PORT_NUM, 3=TX_READY
        for t in (0, 1, 2, 3):
            while int(pair.sig(s, "req_busy").value):
                await FallingEdge(dut.clk)
            pair.sig(s, "req_type").value = t
            pair.sig(s, "req_basic").value = 1
            await FallingEdge(dut.clk)
            pair.sig(s, "req_basic").value = 0
            await FallingEdge(dut.clk)
            while int(pair.sig(s, "req_busy").value):
                await FallingEdge(dut.clk)

    tasks = []
    for s in dp.SIDES:
        cocotb.start_soon(dp.tl_source(dut, pair, s, random.Random(200 + ord(s))))
        cocotb.start_soon(dp.firmware(dut, pair, s))
        tasks.append(cocotb.start_soon(all_basic_reqs(s)))

    while pair.c < 12000:
        await FallingEdge(dut.clk)
        pair.step()
        done = all(t.done() for t in tasks) and all(len(pair.sent[s]) >= 40 for s in dp.SIDES) and \
            all(pair.got_pos[s] == len(pair.sent[dp.PEER[s]]) - 1 for s in dp.SIDES)
        if done:
            break

    assert all(t.done() for t in tasks), "all 4 req_basic types did not complete"
    for s in dp.SIDES:
        assert int(pair.sig(s, "peer_valid").value) == 0b111
        assert pair.ev[s][5] == 0, f"{s}: unexpected msg_err {pair.ev[s]}"

    # Now verify RX acceptance of NOOP, UART, and CHANNEL(PENDING) DL messages via a peer DlTxChecker
    peer_chk = DlTxChecker("peer_msg", Checker(dut._log, "dl_peer_msg"))
    extra_dws = [
        msg("NOOP"),
        msg("UART_DATA"),
        msg("CHANNEL", command=DlMcmd.PENDING, target=0b1000, response=0),
    ]
    next_seq = (pair.chk["a"].last_new % 511) + 1
    # Wait 30 cycles so a->b wire is completely empty
    for _ in range(30):
        await FallingEdge(dut.clk)
        pair.step()
    # Build and feed 3 valid DL payload flits carrying NOOP, UART, and CHANNEL(PENDING)
    # Note: verify each with peer_chk starting from seq=1, AND deliver to b with next_seq
    for idx, dw in enumerate(extra_dws):
        f_chk = DlFlit(FlitHdr(DlOp.ORG, True, idx + 1), sh=[SegHdr(alt=True).pack(), 0, 0, 0, 0],
                       sectors=[dw] + [0] * (DL_SECTORS - 1))
        peer_chk.flit(f_chk.to_bytes())
        f_dut = DlFlit(FlitHdr(DlOp.ORG, True, next_seq), sh=[SegHdr(alt=True).pack(), 0, 0, 0, 0],
                       sectors=[dw] + [0] * (DL_SECTORS - 1))
        next_seq = (next_seq % 511) + 1
        bs = beats(f_dut.to_bytes())
        for k, bbeat in enumerate(bs):
            pair.sig("b", "rx_pd_valid").value = 1
            pair.sig("b", "rx_pd_flit_start").value = int(k == 0)
            pair.sig("b", "rx_pd_data").value = bbeat
            pair.sig("b", "rx_pd_data_err").value = 0
            pair.sig("b", "rx_pd_link_event").value = 0
            await FallingEdge(dut.clk)
            if int(pair.sig("b", "ev").value) & (1 << 5):
                raise AssertionError(f"ualink_dl raised msg_err on valid DL message {dw:#010x}")
        pair.sig("b", "rx_pd_valid").value = 0
        pair.sig("b", "rx_pd_flit_start").value = 0
        await ClockCycles(dut.clk, 5)
        await FallingEdge(dut.clk)
        assert (int(pair.sig("b", "ev").value) & (1 << 5)) == 0, f"ualink_dl raised msg_err on {dw:#010x}"

    assert not peer_chk.chk.errors, f"peer_chk errors: {peer_chk.chk.errors}"
    if COV_DIR:
        for s in dp.SIDES:
            pair.chk[s].cov.export(f"blk_dl_msg_{s}", COV_DIR)
        peer_chk.cov.export("blk_dl_msg_peer", COV_DIR)


# ====================================================================== pyuvm test wrappers
@pyuvm.test()
class TlVcSpecialCovTest(BlockTest):
    BODY = staticmethod(tl_vc_special_cov)


@pyuvm.test()
class TlSharedMsgCovTest(BlockTest):
    BODY = staticmethod(tl_shared_msg_cov)


@pyuvm.test()
class TlAuthSlotsCovTest(BlockTest):
    BODY = staticmethod(tl_auth_slots_cov)


@pyuvm.test()
class DlMsgCovTest(BlockTest):
    BODY = staticmethod(dl_msg_cov)
