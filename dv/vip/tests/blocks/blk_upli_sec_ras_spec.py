"""Wave 4 spec compliance tests: upli_in_chan, upli_out_rsp ISOLATE pool, sec_port bugs, and CSR lw_nack."""
from __future__ import annotations

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly

from ualink._gen import ReqCmd, RspTypeInfo, UpliReq, UpliWrrsp, WrrspStatus
from ualink.csr_map import REGS
from ualink_vip.apb import Apb
from ualink_vip.block import BlockTest


def _pack_cr(vld=0, pool=0, vc=0, num=0, init_done=0) -> int:
    # upli_credit_t: {init_done[3:0], vld[3:0], pool[3:0], vc[3:0][1:0], num[3:0][1:0]}
    return ((init_done & 0xF) << 24) | ((vld & 0xF) << 20) | ((pool & 0xF) << 16) | ((vc & 0xFF) << 8) | (num & 0xFF)


# ====================================================================== 1. upli_in_chan unused-port cr_init_done
async def upli_in_chan_unused_init(dut):
    """Unused ports (p >= NUM_PORTS) must not assert cr_init_done."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("credit_en", "beat_vld", "beat_port", "beat_vc", "beat_pool", "beat_data", "out_ready"):
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    dut.credit_en.value = 1
    await ClockCycles(dut.clk, 30)
    await FallingEdge(dut.clk)
    init_done = int(dut.cr_init_done.value)
    assert init_done == 0b0001, \
        f"upli_in_chan NUM_PORTS=1 asserted cr_init_done on unused ports: got {init_done:#06b}, expected 0b0001"


# ====================================================================== 2. upli_out_rsp ISOLATE pool credit
async def upli_out_rsp_isolate_pool(dut):
    """CS 3.1.4.3 / ras_notes A3: ISOLATE WrRsp with pool=1 must consume a Pool credit, not VC0."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("beat_en", "phase", "in_rd_valid", "in_rd", "in_wr_valid", "in_wr", "cr_rd", "cr_wr"):
        getattr(dut, s).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    # Grant 2 VC0 credits and 2 Pool credits on port 0 for WrRsp, then assert cr_init_done
    dut.cr_wr.value = _pack_cr(vld=0b0001, pool=0b0000, vc=0, num=1, init_done=0)  # +2 VC0
    await FallingEdge(dut.clk)
    dut.cr_wr.value = _pack_cr(vld=0b0001, pool=0b0001, vc=0, num=1, init_done=0)  # +2 Pool
    await FallingEdge(dut.clk)
    dut.cr_wr.value = _pack_cr(vld=0, pool=0, vc=0, num=0, init_done=0b0001)
    await ClockCycles(dut.clk, 8)
    await FallingEdge(dut.clk)

    # Present an ISOLATE WrRsp requesting Pool credit (in_wr.pool = 1)
    iso = UpliWrrsp(port_id=0, dst_phys_acc_id=0, src_phys_acc_id=0, tag=0,
                    status=int(WrrspStatus.ISOLATE), rsp_type=int(RspTypeInfo.UNICAST), vc=0, pool=1)
    dut.beat_en.value = 1
    dut.phase.value = 0
    dut.in_wr_valid.value = 1
    dut.in_wr.value = iso.pack()
    await FallingEdge(dut.clk)
    assert int(dut.wr_vld.value) == 1, "ISOLATE WrRsp was not emitted"
    got = UpliWrrsp.unpack(int(dut.wr.value))
    assert got.pool == 1, \
        f"CS 3.1.4.3 / A3: ISOLATE WrRsp consumed VC0 credit (wr.pool={got.pool}) instead of Pool credit"


# ====================================================================== 3. sec_port unconfigured peer & reserved tag
async def sec_port_spec(dut):
    """CS 8.5.1.1 / 8.5.7.8: unconfigured-peer response bypasses R_GCM; reserved tag >=0x7C0 is blocked."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("en", "cfg_enc", "cfg_auth", "cfg_pcrc", "cfg_inc_en", "cfg_inc_id", "cfg_inc_port", "cfg_inc_master", "a_rd_inc", "a_wr_inc", "start", "swap_req",
              "cfg_swap_delay", "cfg_swap_timeout",
              "cfg_acc_id", "cfg_port_num", "cfg_peer_id", "cfg_peer_port", "cfg_peer_en",
              "cfg_threshold", "cfg_master",
              "a_req_v", "a_req", "a_orig_v", "a_orig", "a_rd_v", "a_rd", "a_wr_v", "a_wr",
              "t_req_r", "t_orig_r", "t_rd_r", "t_wr_r",
              "r_req_v", "r_req", "r_orig_v", "r_orig", "r_rd_v", "r_rd", "r_wr_v", "r_wr",
              "d_req_r", "d_orig_r", "d_rd_r", "d_wr_r"):
        getattr(dut, s).value = 0
    for s in ("t_req_r", "t_orig_r", "t_rd_r", "t_wr_r", "d_req_r", "d_orig_r", "d_rd_r", "d_wr_r"):
        getattr(dut, s).value = 1
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    # Configure peer 0 = acc 7 (enabled), peer 1 disabled; derive initial keys
    dut.en.value = 1
    dut.cfg_enc.value = 1
    dut.cfg_auth.value = 1
    dut.cfg_acc_id.value = 3
    dut.cfg_port_num.value = 0
    dut.cfg_peer_id.value = 7              # peer 0 = 7, peer 1 = 0
    dut.cfg_peer_port.value = 0
    dut.cfg_peer_en.value = 0b01           # only peer 0 enabled
    dut.cfg_threshold.value = 1000
    dut.cfg_master.value = (0xA5 << 256) | 0x5A
    dut.start.value = 1
    await FallingEdge(dut.clk)
    dut.start.value = 0
    for _ in range(400):
        await FallingEdge(dut.clk)
        if int(dut.ready.value):
            break
    assert int(dut.ready.value) == 1, "sec_port never became ready"

    async def send_hs(v_sig, r_sig, d_sig, val):
        v_sig.value = 1
        d_sig.value = val
        while True:
            await ReadOnly()
            accepted = bool(int(r_sig.value))
            await FallingEdge(dut.clk)
            if accepted:
                break
        v_sig.value = 0

    # Part A (SEC-5): Send request to unconfigured peer dst=15 (passes in clear), then receive plaintext WrRsp
    u_req = UpliReq(port_id=0, src_phys_acc_id=3, dst_phys_acc_id=15, tag=0x20, addr=0x100,
                    cmd=int(ReqCmd.READ), len=15, num_beats=0, attr=0xFF, meta_data=0, vc=0, asi=0)
    await send_hs(dut.a_req_v, dut.a_req_r, dut.a_req, u_req.pack())
    await ClockCycles(dut.clk, 10)
    await FallingEdge(dut.clk)

    # Return plaintext WrRsp for tag 0x20 -> must bypass R_GCM, no auth_fail, delivered on d_wr!
    u_wr = UpliWrrsp(port_id=0, src_phys_acc_id=15, dst_phys_acc_id=3, tag=0x20,
                     status=int(WrrspStatus.OKAY), rsp_type=int(RspTypeInfo.UNICAST), vc=0)
    got_d_wr = False
    dut.r_wr_v.value = 1
    dut.r_wr.value = u_wr.pack()
    while True:
        await ReadOnly()
        accepted = bool(int(dut.r_wr_r.value))
        await FallingEdge(dut.clk)
        if accepted:
            break
    dut.r_wr_v.value = 0
    for _ in range(80):
        await ReadOnly()
        if int(dut.d_wr_v.value):
            got_d_wr = True
            break
        await FallingEdge(dut.clk)
    assert int(dut.st_auth_fail.value) == 0 and int(dut.st_failed.value) == 0, \
        f"SEC-5: plaintext response for unconfigured peer triggered false auth_fail={int(dut.st_auth_fail.value)} " \
        f"st_failed={int(dut.st_failed.value):#x}"
    assert got_d_wr, "SEC-5: plaintext response for unconfigured peer was dropped"

    # Part B (SEC-7c): Accelerator request with reserved KeyDerive tag >= 0x7C0 must be blocked from t_req!
    await FallingEdge(dut.clk)
    bad_req = UpliReq(port_id=0, src_phys_acc_id=3, dst_phys_acc_id=7, tag=0x7F0, addr=0x100,
                      cmd=int(ReqCmd.READ), len=15, num_beats=0, attr=0xFF, meta_data=0, vc=0, asi=0)
    await send_hs(dut.a_req_v, dut.a_req_r, dut.a_req, bad_req.pack())
    tx_saw_rsvd = False
    for _ in range(100):
        await ReadOnly()
        if int(dut.t_req_v.value) and UpliReq.unpack(int(dut.t_req.value)).tag == 0x7F0:
            tx_saw_rsvd = True
            break
        await FallingEdge(dut.clk)
    assert (int(dut.st_err.value) >> 1) & 1, "SEC-7c: reserved tag did not set st_err[1]"
    assert not tx_saw_rsvd, "SEC-7c: accelerator request with reserved tag 0x7F0 was transmitted on t_req"


# ====================================================================== 4. CSR lw_nack sticky w1c
async def csr_lw_nack_sticky(dut):
    """LINK_P0.lw_nack0 must latch the 1-cycle lw_nack pulse (w1c) so APB firmware cannot miss it."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    dut.rst_n.value = 0
    for name in ("a_psel", "a_penable", "a_pwrite", "a_paddr", "a_pwdata", "lw_nack"):
        getattr(dut, name).value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    async def apb_read(a):
        dut.a_psel.value = 1
        dut.a_penable.value = 0
        dut.a_pwrite.value = 0
        dut.a_paddr.value = a
        await FallingEdge(dut.clk)
        dut.a_penable.value = 1
        await FallingEdge(dut.clk)
        val = int(dut.a_prdata.value)
        dut.a_psel.value = 0
        dut.a_penable.value = 0
        return val

    async def apb_write(a, d):
        dut.a_psel.value = 1
        dut.a_penable.value = 0
        dut.a_pwrite.value = 1
        dut.a_paddr.value = a
        dut.a_pwdata.value = d
        await FallingEdge(dut.clk)
        dut.a_penable.value = 1
        await FallingEdge(dut.clk)
        dut.a_psel.value = 0
        dut.a_penable.value = 0
        dut.a_pwrite.value = 0

    # 1-cycle pulse on lw_nack[0] (as dl_msg drives it)
    dut.lw_nack.value = 0b0001
    await FallingEdge(dut.clk)
    dut.lw_nack.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    addr = REGS["LINK_P0"][0]
    v = await apb_read(addr)
    assert (v >> 6) & 1 == 1, f"CSR bug: 1-cycle lw_nack pulse was lost before APB read (LINK_P0={v:#x})"
    # Clear with write-1-to-clear
    await apb_write(addr, 1 << 6)
    v2 = await apb_read(addr)
    assert (v2 >> 6) & 1 == 0, f"CSR bug: LINK_P0.lw_nack0 did not clear on w1c (LINK_P0={v2:#x})"


@pyuvm.test()
class UpliInChanUnusedInitTest(BlockTest):
    BODY = staticmethod(upli_in_chan_unused_init)


@pyuvm.test()
class UpliOutRspIsolatePoolTest(BlockTest):
    BODY = staticmethod(upli_out_rsp_isolate_pool)


@pyuvm.test()
class SecPortSpecTest(BlockTest):
    BODY = staticmethod(sec_port_spec)


@pyuvm.test()
class CsrLwNackStickyTest(BlockTest):
    BODY = staticmethod(csr_lw_nack_sticky)


# ====================================================================== 5. Dual UALinkSec Hardware Swap Timers
async def sec_swap_timers(dut):
    """CS 8.5.7.4.2: Timer 1 (cfg_swap_delay) delays swap KeyDerive; Timer 2 (cfg_swap_timeout) flags stalled peer."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("en", "cfg_enc", "cfg_auth", "cfg_pcrc", "cfg_inc_en", "cfg_inc_id", "cfg_inc_port", "cfg_inc_master", "a_rd_inc", "a_wr_inc", "start", "swap_req",
              "cfg_swap_delay", "cfg_swap_timeout",
              "cfg_acc_id", "cfg_port_num", "cfg_peer_id", "cfg_peer_port", "cfg_peer_en",
              "cfg_threshold", "cfg_master",
              "a_req_v", "a_req", "a_orig_v", "a_orig", "a_rd_v", "a_rd", "a_wr_v", "a_wr",
              "r_req_v", "r_req", "r_orig_v", "r_orig", "r_rd_v", "r_rd", "r_wr_v", "r_wr"):
        getattr(dut, s).value = 0
    for s in ("t_req_r", "t_orig_r", "t_rd_r", "t_wr_r", "d_req_r", "d_orig_r", "d_rd_r", "d_wr_r"):
        getattr(dut, s).value = 1
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    dut.en.value = 1
    dut.cfg_enc.value = 1
    dut.cfg_auth.value = 1
    dut.cfg_acc_id.value = 3
    dut.cfg_port_num.value = 0
    dut.cfg_peer_id.value = 7
    dut.cfg_peer_port.value = 0
    dut.cfg_peer_en.value = 0b01
    dut.cfg_threshold.value = 1000
    dut.cfg_master.value = (0xA5 << 256) | 0x5A
    dut.cfg_swap_delay.value = 16
    dut.cfg_swap_timeout.value = 180
    dut.start.value = 1
    await FallingEdge(dut.clk)
    dut.start.value = 0
    for _ in range(600):
        await FallingEdge(dut.clk)
        if int(dut.ready.value):
            break
    assert int(dut.ready.value) == 1, "sec_port never became ready"
    # Allow precomputed next key to finish (~75 cycles) so only swap timers govern timing
    await ClockCycles(dut.clk, 180)
    await FallingEdge(dut.clk)
    assert int(dut.st_swap_active.value) == 0 and int(dut.st_swap_timeout.value) == 0

    # Pulse swap_req: Timer 1 (16 cycles) must hold off swap start while st_swap_active=1
    dut.swap_req.value = 1
    await FallingEdge(dut.clk)
    dut.swap_req.value = 0
    assert int(dut.st_swap_active.value) == 1, "st_swap_active did not assert on delayed swap_req"

    kr_cycle = None
    to_cycle = None
    for cyc in range(1, 300):
        if int(dut.t_req_v.value) and kr_cycle is None:
            hdr = UpliReq.unpack(int(dut.t_req.value))
            assert hdr.cmd == int(ReqCmd.UPLI_WRITE_MSG) and (hdr.attr & 1) == 1, f"expected swap KEYROLL_REQ, got {hdr}"
            kr_cycle = cyc
        if int(dut.st_swap_timeout.value) and to_cycle is None:
            to_cycle = cyc
            break
        await FallingEdge(dut.clk)

    assert kr_cycle is not None and kr_cycle > 16, \
        f"Timer 1 failed: swap KEYROLL_REQ emitted at cycle {kr_cycle} before 16-cycle swap_delay"
    assert to_cycle is not None and 185 <= to_cycle <= 215, \
        f"Timer 2 failed: st_swap_timeout fired at cycle {to_cycle} (expected ~16 + 180 = 196)"
    assert int(dut.st_swap_active.value) == 0, "st_swap_active did not clear after swap timeout cleanup"

    # Pulsing swap_req again clears sticky st_swap_timeout
    dut.swap_req.value = 1
    await FallingEdge(dut.clk)
    dut.swap_req.value = 0
    assert int(dut.st_swap_timeout.value) == 0, "sticky st_swap_timeout did not clear on new swap_req"


@pyuvm.test()
class SecSwapTimersTest(BlockTest):
    BODY = staticmethod(sec_swap_timers)
