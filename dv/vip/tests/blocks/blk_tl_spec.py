"""TL spec compliance tests (CS 5.1.1, 5.5, 5.8, 5.10, 8.5.6) on tl_tx / tl_rx / ualink_tl."""
from __future__ import annotations

import os

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink._gen import (Ftype, RdrspStatus, ReqCmd, RspTypeInfo, TlCmpRspMb, TlFcNop, TlMsg, TlUncReq, TlUncRsp,
                         UpliRdrsp, UpliReq, UpliWrrsp, WrrspStatus)
from ualink.tl import Flit, RxDecoder
from ualink.tl.halfflit import TlMessage
from ualink_vip.block import BlockTest
from ualink_vip.checks import Checker
from ualink_vip.tlflit import TlFlitChecker


def _pack_fc_pool(req_cmd=0, rsp_cmd=0, req_data=0, rsp_data=0) -> int:
    # Table 5-40: t=0 means pool (bits [5] for cmd, [7] for data)
    return TlFcNop(
        ftype=int(Ftype.FC_NOP),
        req_cmd=req_cmd & 0x7,
        rsp_cmd=rsp_cmd & 0x7,
        req_data=req_data & 0x1F,
        rsp_data=rsp_data & 0x1F,
    ).pack()


def _pack_fc_add_all(req_cmd=8, rsp_cmd=8, req_data=16, rsp_data=16) -> int:
    # tl_fc_add_t: [4 classes][5 keys][6 bits]; key 0 = pool
    v = 0
    for c, n in enumerate((req_cmd, rsp_cmd, req_data, rsp_data)):
        v |= (n & 0x3F) << ((c * 5 + 0) * 6)
    return v


# ====================================================================== 1. AUTH=1 WrRsp strict order (CS 8.5.6)
async def tl_auth_wrrsp_order(dut):
    """CS 8.5.6: Under AUTH=1, compressed WrRsp must not overtake an earlier uncompressed WrRsp in sector order."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "flit_ready", "fc_add", "cr_ret", "peer_shared_data"):
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    # Grant peer pool credits so all 3 responses can pack into one control HF
    dut.fc_add.value = _pack_fc_add_all(rsp_cmd=8)
    await FallingEdge(dut.clk)
    dut.fc_add.value = 0

    # Preload 3 Write Responses while flit_ready=0:
    #   #0 OKAY (1 sector -> s0), #1 TARGET_ABORT (2 sectors -> s2..s3), #2 OKAY (1 sector -> MUST NOT go to s1!)
    wrs = [
        UpliWrrsp(dst_phys_acc_id=5, src_phys_acc_id=9, tag=0x10, status=int(WrrspStatus.OKAY),
                  rsp_type=int(RspTypeInfo.UNICAST), vc=0, auth_tag=0x1111_1111_1111_1111),
        UpliWrrsp(dst_phys_acc_id=5, src_phys_acc_id=9, tag=0x11, status=int(WrrspStatus.TARGET_ABORT),
                  rsp_type=int(RspTypeInfo.UNICAST), vc=0, auth_tag=0x2222_2222_2222_2222),
        UpliWrrsp(dst_phys_acc_id=5, src_phys_acc_id=9, tag=0x12, status=int(WrrspStatus.OKAY),
                  rsp_type=int(RspTypeInfo.UNICAST), vc=0, auth_tag=0x3333_3333_3333_3333),
    ]
    for w in wrs:
        dut.wrrsp_valid.value = 1
        dut.wrrsp.value = w.pack()
        await FallingEdge(dut.clk)
        while not int(dut.wrrsp_ready.value):
            await FallingEdge(dut.clk)
    dut.wrrsp_valid.value = 0

    # Release flit_ready and decode emitted flits
    dec = RxDecoder(auth=True)
    dut.flit_ready.value = 1
    for _ in range(30):
        await FallingEdge(dut.clk)
        if int(dut.flit_valid.value):
            dec.push(Flit(int(dut.flit.value), bool(int(dut.flit_m0.value)), bool(int(dut.flit_m1.value))))
            if len(dec.rsps) >= 3:
                break
    dut.flit_ready.value = 0
    tags = [r.tag for r in dec.rsps]
    assert tags == [0x10, 0x11, 0x12], \
        f"CS 8.5.6: AUTH=1 WrRsp reordered on wire! got tags {[hex(t) for t in tags]}, expected ['0x10', '0x11', '0x12']"


# ====================================================================== 2. tl_rx AUTH=1 & RspTypeInfo=2'b01 checks
async def tl_rx_spec_checks(dut):
    """CS 5.1.1 / Tables 2-15, 2-18: tl_rx must flag RspTypeInfo=2'b01, AUTH >4 items, non-zero unused AuthTag, swap items."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())

    async def reset_rx():
        dut.flit_valid.value = 0
        dut.flit.value = 0
        dut.flit_m0.value = 0
        dut.flit_m1.value = 0
        for s in ("req_ready", "orig_ready", "rdrsp_ready", "wrrsp_ready"):
            getattr(dut, s).value = 1
        dut.rst_n.value = 0
        await ClockCycles(dut.clk, 3)
        await FallingEdge(dut.clk)
        dut.rst_n.value = 1

    async def send(lo: int, up: int, m0: int = 0, m1: int = 0):
        dut.flit_valid.value = 1
        dut.flit.value = lo | (up << 256)
        dut.flit_m0.value = m0
        dut.flit_m1.value = m1
        await FallingEdge(dut.clk)
        dut.flit_valid.value = 0
        await ClockCycles(dut.clk, 4)
        await FallingEdge(dut.clk)

    # A. Reserved RspTypeInfo = 2'b01 (Tables 2-15/2-18, tl_notes #5)
    await reset_rx()
    unc_rsvd = TlUncRsp(
        ftype=int(Ftype.UNC_RSP), vchan=0, tag=1, pool=1, len=0, offset=0, last=1,
        status=int(WrrspStatus.OKAY), rd_wr=0, rsptype=0b01, dstaccid=5, srcaccid=9,
    ).pack()
    await send(unc_rsvd, 0xAAAA_BBBB_CCCC_DDDD)
    assert int(dut.err.value) != 0, "Tables 2-15/2-18: tl_rx failed to flag reserved RspTypeInfo=2'b01"

    # B. AUTH=1: > 4 items in one control HF (CS 5.1.1)
    await reset_rx()
    lo5 = 0
    for i in range(5):
        f = TlCmpRspMb(ftype=int(Ftype.CMP_RSP_MB), vchan=0, tag=i, pool=1, dstaccid=5, len=0, rd_wr=0, inc=0).pack()
        lo5 |= f << (32 * i)
    await send(lo5, 0)
    assert int(dut.err.value) != 0, "CS 5.1.1: tl_rx AUTH=1 failed to flag >4 items in control HF"

    # C. AUTH=1: non-zero unused AuthTag slot in AuthTags HF (tl_notes #12)
    await reset_rx()
    lo1 = TlCmpRspMb(ftype=int(Ftype.CMP_RSP_MB), vchan=0, tag=1, pool=1, dstaccid=5, len=0, rd_wr=0, inc=0).pack()
    up_bad = (0x1234_5678_9ABC_DEF0) | (0xDEAD_BEEF << 64)  # slot 1 must be 0!
    await send(lo1, up_bad)
    assert int(dut.err.value) != 0, "CS 5.1.1: tl_rx AUTH=1 failed to flag non-zero unused AuthTag slot"

    # D. AUTH=1: request/response placed in a swap flit (pend_q == 1, CS 5.1.1)
    await reset_rx()
    wreq = TlUncReq(
        ftype=int(Ftype.UNC_REQ), vchan=0, asi=0, tag=2, pool=1, attr=0, len=15, metadata=0,
        addr=0x100 >> 2, srcaccid=9, dstaccid=5, numbeats=0, cmd=int(ReqCmd.WRITE), cload=0, cway=0,
    ).pack()
    await send(wreq, 0x1111)                 # flit 0: pend becomes 3 (2 data HFs + 1 BE HF)
    await send(0x2222, 0x3333)               # flit 1: 2 data HFs consumed -> pend becomes 1
    # flit 2 (swap flit): lo is control slot, up is final BE HF; AUTH=1 forbids items in a swap flit!
    await send(lo1, 0xFFFF_FFFF)
    assert int(dut.err.value) != 0, "CS 5.1.1: tl_rx AUTH=1 failed to flag item placed in a swap flit"


# ====================================================================== 3. Shared Data Buffer Mode (CS 5.8)
async def tl_shared_data_buf(dut):
    """CS 5.8 p.135: when peer advertises Shared Data Buffer mode (INIT_CREDIT_DONE bit 0 = 1) with
    REQ_DATA=8 and RSP_DATA=0, tl_tx must emit Read Responses using the shared data pool."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("tx_req_valid", "tx_orig_valid", "tx_rdrsp_valid", "tx_wrrsp_valid",
              "rx_req_ready", "rx_orig_ready", "rx_rdrsp_ready", "rx_wrrsp_ready",
              "tx_flit_ready", "rx_flit_valid", "rx_flit", "rx_flit_m0", "rx_flit_m1"):
        getattr(dut, s).value = 0
    dut.tx_flit_ready.value = 1
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    # Peer advertises REQ_CMD=4, RSP_CMD=4, REQ_DATA=8, RSP_DATA=0 (Shared Data Buffer Mode!)
    fc_lo = _pack_fc_pool(req_cmd=4, rsp_cmd=4, req_data=8, rsp_data=0)
    dut.rx_flit_valid.value = 1
    dut.rx_flit.value = fc_lo
    dut.rx_flit_m0.value = 0
    dut.rx_flit_m1.value = 0
    await FallingEdge(dut.clk)
    # Peer sends MSG_INIT_CREDIT_DONE with payload bit 0 = 1 (Shared Data Buffer Mode = 1)
    init_shared = int(TlMsg.INIT_CREDIT_DONE) | (1 << 8)
    dut.rx_flit.value = init_shared
    dut.rx_flit_m0.value = 1
    dut.rx_flit_m1.value = 0
    await FallingEdge(dut.clk)
    dut.rx_flit_valid.value = 0
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    assert int(dut.peer_init_done.value) == 1, "peer_init_done not set"

    # Hold tx_flit_ready=0 while loading the 2-beat Read Response so dec sees the stream from its control HF
    dut.tx_flit_ready.value = 0
    for i in range(2):
        rd = UpliRdrsp(dst_phys_acc_id=9, src_phys_acc_id=5, tag=0x42, num_beats=1, offset=i,
                       last=int(i == 1), status=int(RdrspStatus.OKAY), rsp_type=int(RspTypeInfo.UNICAST),
                       vc=0, data=0xA5A5_0000 + i, data_error=0)
        dut.tx_rdrsp_valid.value = 1
        dut.tx_rdrsp.value = rd.pack()
        await FallingEdge(dut.clk)
        while not int(dut.tx_rdrsp_ready.value):
            await FallingEdge(dut.clk)
    dut.tx_rdrsp_valid.value = 0

    # Collect emitted TL flits and verify the Read Response was actually transmitted!
    dec = RxDecoder(auth=False)
    dut.tx_flit_ready.value = 1
    for _ in range(40):
        await FallingEdge(dut.clk)
        if int(dut.tx_flit_valid.value):
            dec.push(Flit(int(dut.tx_flit.value), bool(int(dut.tx_flit_m0.value)), bool(int(dut.tx_flit_m1.value))))
            if any(r.is_read and r.tag == 0x42 for r in dec.rsps):
                break
    assert any(r.is_read and r.tag == 0x42 for r in dec.rsps), \
        "CS 5.8: ualink_tl deadlocked on Read Response under peer Shared Data Buffer Mode (RSP_DATA=0, REQ_DATA=8)"


@pyuvm.test()
class TlAuthWrRspOrderTest(BlockTest):
    BODY = staticmethod(tl_auth_wrrsp_order)


@pyuvm.test()
class TlRxSpecChecksTest(BlockTest):
    BODY = staticmethod(tl_rx_spec_checks)


# ====================================================================== 4. Address Cache by SRCACCID (CS 5.5)
async def tl_cache_by_src(dut):
    """CS 5.5: with TX_CACHE_BY_SRC=1 and RX_CACHE_BY_SRC=1, 6 distinct sources targeting the SAME dst all
    cache independently in 6 rows without thrashing a single 4-way row."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("tx_req_valid", "tx_orig_valid", "tx_rdrsp_valid", "tx_wrrsp_valid",
              "rx_req_ready", "rx_orig_ready", "rx_rdrsp_ready", "rx_wrrsp_ready",
              "tx_flit_ready", "rx_flit_valid", "rx_flit", "rx_flit_m0", "rx_flit_m1"):
        getattr(dut, s).value = 0
    dut.tx_flit_ready.value = 1
    for s in ("rx_req_ready", "rx_orig_ready", "rx_rdrsp_ready", "rx_wrrsp_ready"):
        getattr(dut, s).value = 1
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    # Loopback tx_flit -> rx_flit so credits and address caches stay closed-loop
    rx_reqs = []
    tx_flits = []

    async def loop():
        while True:
            await FallingEdge(dut.clk)
            fv = int(dut.tx_flit_valid.value)
            dut.rx_flit_valid.value = fv
            if fv:
                raw = int(dut.tx_flit.value)
                m0, m1 = int(dut.tx_flit_m0.value), int(dut.tx_flit_m1.value)
                dut.rx_flit.value = raw
                dut.rx_flit_m0.value = m0
                dut.rx_flit_m1.value = m1
                tx_flits.append(Flit(raw, bool(m0), bool(m1)))
            if int(dut.rx_req_valid.value):
                rx_reqs.append(int(dut.rx_req.value))

    cocotb.start_soon(loop())
    while not int(dut.peer_init_done.value):
        await FallingEdge(dut.clk)

    # Round 1: 6 distinct sources (src=1..6), all targeting dst=0, each with its own 1 MB hi page -> loads 6 rows
    # Round 2: repeat same 6 requests -> ALL 6 MUST HIT as compressed requests (2 sectors, FTYPE_CMP_REQ=3)!
    sent = []
    for rnd in range(2):
        for src in range(1, 7):
            addr = (src << 20) | 0x40
            r = UpliReq(src_phys_acc_id=src, dst_phys_acc_id=0, tag=rnd * 10 + src, addr=addr,
                        len=15, cmd=int(ReqCmd.READ), num_beats=0, attr=0xFF, meta_data=0, vc=0, asi=0)
            sent.append(r)
            dut.tx_req_valid.value = 1
            dut.tx_req.value = r.pack()
            await FallingEdge(dut.clk)
            while not int(dut.tx_req_ready.value):
                await FallingEdge(dut.clk)
    dut.tx_req_valid.value = 0
    for _ in range(40):
        await FallingEdge(dut.clk)
        if len(rx_reqs) >= 12:
            break
    assert len(rx_reqs) == 12, f"expected 12 decoded reqs, got {len(rx_reqs)}"
    assert int(dut.err.value) == 0, f"tl_rx err={int(dut.err.value):#x}"
    # Verify round 2 produced 6 compressed requests on the wire!
    dec = RxDecoder(auth=False, index_by="src")
    cmp_cnt = 0
    for f in tx_flits:
        if not f.m0:
            lo = f.raw & ((1 << 256) - 1)
            for s in range(0, 8, 2):
                ft = (lo >> (32 * (s + 1) + 28)) & 0xF
                if ft == int(Ftype.CMP_REQ):
                    cmp_cnt += 1
        dec.push(f)
    assert cmp_cnt == 6, f"CS 5.5 CACHE_BY_SRC: expected 6 compressed hits in round 2, got {cmp_cnt}"


# ====================================================================== 5. TL Backoff Modes (CS 5.10)
async def tl_backoff_mode(dut):
    """CS 5.10: USE_ADDR_CACHE=0 and MAX_UNC_REQ=1 disable compression and cap 1 unc req per control HF."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "flit_ready", "fc_add", "cr_ret", "peer_shared_data"):
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    dut.fc_add.value = _pack_fc_add_all(req_cmd=8)
    await FallingEdge(dut.clk)
    dut.fc_add.value = 0
    # Preload 3 identical-page reads while flit_ready=0
    for i in range(3):
        r = UpliReq(src_phys_acc_id=5, dst_phys_acc_id=9, tag=i, addr=0x10_0000 + 64 * i,
                    len=15, cmd=int(ReqCmd.READ), num_beats=0, attr=0xFF, meta_data=0, vc=0, asi=0)
        dut.req_valid.value = 1
        dut.req.value = r.pack()
        await FallingEdge(dut.clk)
    dut.req_valid.value = 0
    dut.flit_ready.value = 1
    req_flits = 0
    for _ in range(30):
        await FallingEdge(dut.clk)
        if int(dut.flit_valid.value) and not int(dut.flit_m0.value):
            lo = int(dut.flit.value) & ((1 << 256) - 1)
            n_unc = sum(1 for s in (0, 4) if ((lo >> (32 * (s + 3) + 28)) & 0xF) == int(Ftype.UNC_REQ))
            n_cmp = sum(1 for s in (0, 2, 4, 6) if ((lo >> (32 * (s + 1) + 28)) & 0xF) == int(Ftype.CMP_REQ))
            assert n_cmp == 0, "CS 5.10 USE_ADDR_CACHE=0 emitted a compressed request"
            assert n_unc <= 1, f"CS 5.10 MAX_UNC_REQ=1 emitted {n_unc} unc reqs in one HF"
            if n_unc:
                req_flits += 1
    assert req_flits == 3, f"expected 3 separate flits for 3 reqs under MAX_UNC_REQ=1, got {req_flits}"


@pyuvm.test()
class TlSharedDataBufTest(BlockTest):
    BODY = staticmethod(tl_shared_data_buf)


@pyuvm.test()
class TlCacheBySrcTest(BlockTest):
    BODY = staticmethod(tl_cache_by_src)


@pyuvm.test()
class TlBackoffModeTest(BlockTest):
    BODY = staticmethod(tl_backoff_mode)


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


# ====================================================================== 6. Per-VC Flow Control Returns (CS 5.8)
async def tl_per_vc_flow_control(dut):
    """CS 5.8, Table 5-40: tl_tx encodes per-VC and pool credit returns across all 4 credit classes."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "flit_ready",
              "fc_add", "cr_ret", "peer_shared_data"):
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    chk = Checker(dut._log, "tl_per_vc_fc")
    tl_chk = TlFlitChecker("tl_vc_fc", chk, auth=False, expect_init=False)
    dut.flit_ready.value = 1

    async def step(cycles: int = 1):
        for _ in range(cycles):
            await FallingEdge(dut.clk)
            if int(dut.flit_valid.value):
                m = int(dut.flit_m0.value) | (int(dut.flit_m1.value) << 1)
                tl_chk.flit(int(dut.flit.value), m)

    for k in range(5):  # key 0 = pool, keys 1..4 = vc0..vc3
        dut.cr_ret.value = _pack_cr_ret([(c, k, 1) for c in range(4)])
        await step(1)
        dut.cr_ret.value = 0
        await step(4)

    tl_chk.end_check()
    assert not chk.errors, f"tl_per_vc_flow_control errors: {chk.errors[:3]}"
    seen = {(cr.cls, cr.vc) for cr in tl_chk.dec.credits}
    for cls in ("req_cmd", "rsp_cmd", "req_data", "rsp_data"):
        for vc in (None, 0, 1, 2, 3):
            assert (cls, vc) in seen, f"missing FC credit return ({cls}, {vc}) on wire"
    cov_dir = os.environ.get("COV_DIR")
    if cov_dir:
        tl_chk.cov.export("blk_tl_per_vc_fc", cov_dir)


# ====================================================================== 7. Single-Beat Block Read Response (CS 5.5)
async def tl_single_beat_block_rsp(dut):
    """CS 5.5, Table 5-38: tl_tx encodes single-beat Block Read responses as CMP_RSP_SB_BLK."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "flit_ready",
              "fc_add", "cr_ret", "peer_shared_data"):
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    chk = Checker(dut._log, "tl_sb_blk")
    tl_chk = TlFlitChecker("tl_sb_blk", chk, auth=False, expect_init=False)
    dut.fc_add.value = _pack_fc_add([(1, 0, 8), (3, 0, 16)])
    await FallingEdge(dut.clk)
    dut.fc_add.value = 0
    dut.flit_ready.value = 1

    async def step(cycles: int = 1):
        for _ in range(cycles):
            await FallingEdge(dut.clk)
            if int(dut.flit_valid.value):
                m = int(dut.flit_m0.value) | (int(dut.flit_m1.value) << 1)
                tl_chk.flit(int(dut.flit.value), m)

    # Every beat of a multi-beat single-beat response satisfies (offset != 0 or last == 0) -> CMP_RSP_SB_BLK
    for off, last in ((0, 0), (1, 1)):
        r = UpliRdrsp(
            port_id=0, auth_tag=0, src_phys_acc_id=9, dst_phys_acc_id=5, tag=0x42,
            num_beats=0, data=0x1234_5678_9ABC_DEF0 + off, status=0, rsp_type=int(RspTypeInfo.BLOCK),
            offset=off, last=last, data_error=0, vc=1, pool=1,
        )
        dut.rdrsp_valid.value = 1
        dut.rdrsp.value = r.pack()
        await step(1)
        while not int(dut.rdrsp_ready.value):
            await step(1)
    dut.rdrsp_valid.value = 0
    await step(20)

    tl_chk.end_check()
    assert not chk.errors, f"tl_single_beat_block_rsp errors: {chk.errors[:3]}"
    assert len(tl_chk.dec.rsps) == 2 and all(r.single and r.rsptype == int(RspTypeInfo.BLOCK) for r in tl_chk.dec.rsps), \
        f"expected 2 single-beat Block responses, got {tl_chk.dec.rsps}"
    cov_dir = os.environ.get("COV_DIR")
    if cov_dir:
        tl_chk.cov.export("blk_tl_sb_blk", cov_dir)


# ====================================================================== 8. Shared Data Buffer Init Advertisement (CS 5.8)
async def tl_shared_data_init(dut):
    """CS 5.8: ualink_tl with SHARED_DATA_BUF=1 advertises Shared Data Buffer mode in INIT_CREDIT_DONE."""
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

    chk = Checker(dut._log, "tl_shared_init")
    tx_chk = TlFlitChecker("tl_shared", chk, auth=False, expect_init=True)
    dut.tx_flit_ready.value = 1
    for _ in range(30):
        await FallingEdge(dut.clk)
        if int(dut.tx_flit_valid.value):
            m = int(dut.tx_flit_m0.value) | (int(dut.tx_flit_m1.value) << 1)
            tx_chk.flit(int(dut.tx_flit.value), m)
            if tx_chk.init_seen:
                break
    assert tx_chk.init_seen, "ualink_tl(SHARED_DATA_BUF=1) did not emit INIT_CREDIT_DONE"
    init_msgs = [msg for _, msg in tx_chk.dec.messages if int(msg.mtype) == int(TlMsg.INIT_CREDIT_DONE)]
    assert init_msgs and (init_msgs[0].payload & 1) == 1, f"SHARED_DATA_BUF bit not set in {init_msgs}"
    tx_chk.end_check()
    assert not chk.errors, f"tl_shared_data_init errors: {chk.errors[:3]}"
    cov_dir = os.environ.get("COV_DIR")
    if cov_dir:
        tx_chk.cov.export("blk_tl_shared_init", cov_dir)


# ====================================================================== 9. TL NOP Message Pair on Rx (CS 5.1.1)
async def tl_nop_message_pair(dut):
    """CS 5.1.1: ualink_tl Rx accepts legal paired TlMsg.NOP message half-flits (m0=1, m1=1) with zero errors."""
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

    chk = Checker(dut._log, "tl_nop_pair")
    rx_chk = TlFlitChecker("tl_nop_rx", chk, auth=False, expect_init=False)
    nop_hf = TlMessage(int(TlMsg.NOP), 0).pack()
    flit_raw = nop_hf | (nop_hf << 256)
    rx_chk.flit(flit_raw, 0b11)
    dut.rx_flit_valid.value = 1
    dut.rx_flit.value = flit_raw
    dut.rx_flit_m0.value = 1
    dut.rx_flit_m1.value = 1
    await FallingEdge(dut.clk)
    dut.rx_flit_valid.value = 0
    await ClockCycles(dut.clk, 6)
    await FallingEdge(dut.clk)

    assert int(dut.err.value) == 0, f"ualink_tl flagged error {int(dut.err.value):#x} on TlMsg.NOP pair"
    rx_chk.end_check()
    assert not chk.errors, f"tl_nop_message_pair errors: {chk.errors[:3]}"
    cov_dir = os.environ.get("COV_DIR")
    if cov_dir:
        rx_chk.cov.export("blk_tl_nop_pair", cov_dir)


# ====================================================================== 10. AUTH=1 3- & 4-Slot Control HF Packing (CS 8.5.6)
async def tl_auth_multi_slot_pack(dut):
    """CS 8.5.6: tl_tx(AUTH=1) packs 3 and 4 compressed responses with matching AuthTags into one Control HF."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("req_valid", "orig_valid", "rdrsp_valid", "wrrsp_valid", "flit_ready",
              "fc_add", "cr_ret", "peer_shared_data"):
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    chk = Checker(dut._log, "tl_auth_pack")
    tl_chk = TlFlitChecker("tl_auth_pack", chk, auth=True, expect_init=False)
    dut.fc_add.value = _pack_fc_add([(1, 0, 16)])
    await FallingEdge(dut.clk)
    dut.fc_add.value = 0

    tag = 0x20
    expected = []
    for count in (3, 4):
        dut.flit_ready.value = 0
        for _ in range(count):
            atag = 0xA000_0000_0000_0000 + tag
            w = UpliWrrsp(
                port_id=0, auth_tag=atag, src_phys_acc_id=9, dst_phys_acc_id=5,
                tag=tag, status=int(WrrspStatus.OKAY), rsp_type=int(RspTypeInfo.UNICAST), vc=0, pool=1,
            )
            expected.append((tag, atag))
            tag += 1
            dut.wrrsp_valid.value = 1
            dut.wrrsp.value = w.pack()
            await FallingEdge(dut.clk)
            while not int(dut.wrrsp_ready.value):
                await FallingEdge(dut.clk)
        dut.wrrsp_valid.value = 0
        await FallingEdge(dut.clk)
        dut.flit_ready.value = 1
        for _ in range(20):
            await FallingEdge(dut.clk)
            if int(dut.flit_valid.value):
                m = int(dut.flit_m0.value) | (int(dut.flit_m1.value) << 1)
                tl_chk.flit(int(dut.flit.value), m)
                if len(tl_chk.dec.rsps) >= len(expected):
                    break
        dut.flit_ready.value = 0

    tl_chk.end_check()
    assert not chk.errors, f"tl_auth_multi_slot_pack errors: {chk.errors[:3]}"
    got = [(r.tag, r.auth_tag) for r in tl_chk.dec.rsps]
    assert got == expected, f"AUTH=1 multi-slot mismatch: got {got}, expected {expected}"
    sizes = [len(c.items()) for c in tl_chk.dec.controls if c.items()]
    assert 3 in sizes and 4 in sizes, f"expected 3- and 4-item AUTH Control HFs, got {sizes}"
    cov_dir = os.environ.get("COV_DIR")
    if cov_dir:
        tl_chk.cov.export("blk_tl_auth_pack", cov_dir)


@pyuvm.test()
class TlPerVcFlowControlTest(BlockTest):
    BODY = staticmethod(tl_per_vc_flow_control)


@pyuvm.test()
class TlSingleBeatBlockRspTest(BlockTest):
    BODY = staticmethod(tl_single_beat_block_rsp)


@pyuvm.test()
class TlSharedDataInitTest(BlockTest):
    BODY = staticmethod(tl_shared_data_init)


@pyuvm.test()
class TlNopMessagePairTest(BlockTest):
    BODY = staticmethod(tl_nop_message_pair)


@pyuvm.test()
class TlAuthMultiSlotPackTest(BlockTest):
    BODY = staticmethod(tl_auth_multi_slot_pack)
