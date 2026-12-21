"""Wave 5 spec compliance tests for sw_bc and ualink_switch.

Proves:
  SwBcSpecTest             sw_bc ignores poisoned Control Block OrigData, accepts non-zero reserved
                           Control Block fields (Table 6-8), ignores invalid Allocate geometry, and
                           counts non-OKAY status-write responses as success instead of failure.
  SwitchDevTypeAndDropTest ualink_switch advertises DEV_TYPE=1 (Accelerator) instead of 0 (Switch,
                           DL Table 2-5), and fails to drop requests targeting a Link-Down egress
                           port (CS 3.1.3 Switch TL Drop Mode).
"""
from __future__ import annotations

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly, RisingEdge, Timer

from ualink._gen import ReqCmd, RspTypeInfo, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp, WrrspStatus
from ualink.dl.flit import beats as dl_beats
from ualink.dl.flit import from_beats as dl_from_beats
from ualink.inc.block import (
    IS_INVALID,
    ST_INVALID,
    ST_OK,
    ControlBlock,
    alloc_addr,
    decode_invoke_status,
    invoke_addr,
    status_ptr_data,
)
from ualink_vip.b2b.peers import DlPeer
from ualink_vip.block import BlockTest

ALL_BE = (1 << 64) - 1
RQW = UpliReq.WIDTH
ODW = UpliOrigdata.WIDTH
PW = max(RQW, ODW)


def _pack_req_item(r: UpliReq) -> int:
    return r.pack()


def _pack_data_item(b: UpliOrigdata) -> int:
    return (1 << PW) | b.pack()


# ====================================================================== 1. sw_bc spec checks
async def sw_bc_spec(dut):
    """Test sw_bc poisoned OrigData, reserved CB bits, Allocate geometry, and status-write error."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("cfg_gt_we", "cfg_gt_port", "cfg_gt_idx", "cfg_gt_valid", "cfg_gt_mask",
              "cfg_acc_we", "cfg_acc_port", "cfg_acc_id", "cfg_amask",
              "rt_allow", "rt_egress",
              "rq_in_valid", "rq_in_data", "rq_in_src", "rq_out_ready",
              "rd_in_valid", "rd_in", "rd_in_src",
              "wr_in_valid", "wr_in", "wr_in_src", "wr_out_ready"):
        getattr(dut, s).value = 0
    dut.rq_out_ready.value = 1
    dut.wr_out_ready.value = 1
    dut.rt_allow.value = 0b1111
    dut.rt_egress.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    # Route table responder: every port routes Accelerator ID j -> egress port j (combinational lookup)
    async def route_responder():
        while True:
            await RisingEdge(dut.clk)
            await Timer(1, unit="ps")
            idx = int(dut.rt_idx.value) & 3
            dut.rt_egress.value = idx | (idx << 2) | (idx << 4) | (idx << 6)

    rt_task = cocotb.start_soon(route_responder())

    # Configure Accelerator IDs (port p -> acc p) and Group 5 = {0, 1} on port 0
    for p in range(4):
        dut.cfg_acc_we.value = 1
        dut.cfg_acc_port.value = p
        dut.cfg_acc_id.value = p
        await FallingEdge(dut.clk)
    dut.cfg_acc_we.value = 0
    dut.cfg_gt_we.value = 1
    dut.cfg_gt_port.value = 0
    dut.cfg_gt_idx.value = 5
    dut.cfg_gt_valid.value = 1
    dut.cfg_gt_mask.value = 0b0011
    await FallingEdge(dut.clk)
    dut.cfg_gt_we.value = 0

    async def send_bc(req: UpliReq, data_bytes: bytes, error: int = 0):
        """Send 1-header + 1-beat Block Collective request from port 0 and wait for immediate wr_out."""
        orig = UpliOrigdata(port_id=0, data=int.from_bytes(data_bytes, "little"),
                            byte_en=ALL_BE, offset=0, last=1, error=error, vc=req.vc)
        for item in (_pack_req_item(req), _pack_data_item(orig)):
            dut.rq_in_valid.value = 1
            dut.rq_in_src.value = 0
            dut.rq_in_data.value = item
            while True:
                await ReadOnly()
                ok = bool(int(dut.rq_in_ready.value))
                await FallingEdge(dut.clk)
                if ok:
                    break
        dut.rq_in_valid.value = 0
        for _ in range(40):
            await ReadOnly()
            if int(dut.wr_out_valid.value):
                await FallingEdge(dut.clk)
                return
            await FallingEdge(dut.clk)
        raise AssertionError("sw_bc never emitted immediate WrRsp")

    async def recv_rq_out(max_cyc=120):
        """Capture one outgoing request packet (header + optional 4 data beats) from sw_bc."""
        hdr = None
        beats = []
        dst = 0
        for _ in range(max_cyc):
            await ReadOnly()
            if int(dut.rq_out_valid.value):
                raw = int(dut.rq_out_data.value)
                is_data = (raw >> PW) & 1
                last = int(dut.rq_out_last.value)
                dst = int(dut.rq_out_dst.value)
                if not is_data:
                    hdr = UpliReq.unpack(raw & ((1 << RQW) - 1))
                else:
                    beats.append(UpliOrigdata.unpack(raw & ((1 << ODW) - 1)))
                await FallingEdge(dut.clk)
                if last:
                    return hdr, beats, dst
            else:
                await FallingEdge(dut.clk)
        raise AssertionError("timeout waiting for sw_bc rq_out")

    async def send_wr_in(tag: int, src_port: int, status: int = int(WrrspStatus.OKAY)):
        w = UpliWrrsp(port_id=0, src_phys_acc_id=src_port, dst_phys_acc_id=0, tag=tag,
                      status=status, rsp_type=int(RspTypeInfo.BLOCK), vc=0)
        dut.wr_in_valid.value = 1
        dut.wr_in_src.value = src_port
        dut.wr_in.value = w.pack()
        while True:
            await ReadOnly()
            ok = bool(int(dut.wr_in_ready.value))
            await FallingEdge(dut.clk)
            if ok:
                break
        dut.wr_in_valid.value = 0

    async def send_rd_in(tag: int, src_port: int):
        for off in range(4):
            rd = UpliRdrsp(port_id=0, src_phys_acc_id=src_port, dst_phys_acc_id=0, tag=tag,
                           status=0, rsp_type=int(RspTypeInfo.BLOCK), offset=off, last=int(off == 3),
                           num_beats=3, vc=0, data=0x11223344 + off, data_error=0)
            dut.rd_in_valid.value = 1
            dut.rd_in_src.value = src_port
            dut.rd_in.value = rd.pack()
            while True:
                await ReadOnly()
                ok = bool(int(dut.rd_in_ready.value))
                await FallingEdge(dut.clk)
                if ok:
                    break
        dut.rd_in_valid.value = 0

    # Step 0: Valid Allocate SQ 1 (quota = 2)
    base = 0x40_0000
    sa_alloc = base + 0x1000
    r_al = UpliReq(port_id=0, src_phys_acc_id=0, dst_phys_acc_id=5, tag=1, addr=alloc_addr(1, 2),
                   cmd=int(ReqCmd.BLOCK_COLL_ALLOCATE), len=15, num_beats=0, attr=0, meta_data=0, vc=0, asi=0)
    await send_bc(r_al, status_ptr_data(sa_alloc))
    hdr, bts, dst = await recv_rq_out()
    assert hdr.cmd == int(ReqCmd.BLOCK_WRITE_FULL) and (bts[0].data & 0xFF) == (0x80 | ST_OK), \
        f"initial Allocate failed: cmd={hdr.cmd} st={bts[0].data & 0xFF:#x}"
    await send_wr_in(hdr.tag, dst)

    # Check 5A: Poisoned Control Block on Invoke (orig.error=1) MUST be rejected as IS_INVALID (no BLOCK_READ)
    cb_good = ControlBlock(ctype=0x00, len=0, i_off=1, o_off=2, s_off=3)
    r_inv_pois = UpliReq(port_id=0, src_phys_acc_id=0, dst_phys_acc_id=5, tag=2, addr=invoke_addr(base, 1),
                         cmd=int(ReqCmd.BLOCK_COLL_INVOKE), len=15, num_beats=0, attr=0, meta_data=0, vc=0, asi=0)
    await send_bc(r_inv_pois, cb_good.pack(), error=1)
    hdr, bts, dst = await recv_rq_out()
    assert hdr.cmd == int(ReqCmd.BLOCK_WRITE_FULL) and ((hdr.tag >> 9) & 3) == 3, \
        f"BC-5: poisoned Control Block was NOT rejected as Invalid! sw_bc issued cmd={ReqCmd(hdr.cmd).name} tag={hdr.tag:#x}"
    st = decode_invoke_status(bts[0].data.to_bytes(64, "little"))
    assert st["istatus"] == IS_INVALID, f"BC-5: poisoned CB IStatus={st['istatus']}, expected IS_INVALID ({IS_INVALID})"
    await send_wr_in(hdr.tag, dst)

    # Check 5B: Non-zero reserved Control Block bytes (Table 6-8, QW7 != 0) MUST be rejected as IS_INVALID
    bad_cb = bytearray(cb_good.pack())
    bad_cb[56] = 0xAA  # QW7 reserved byte
    r_inv_rsvd = UpliReq(port_id=0, src_phys_acc_id=0, dst_phys_acc_id=5, tag=3, addr=invoke_addr(base, 1),
                         cmd=int(ReqCmd.BLOCK_COLL_INVOKE), len=15, num_beats=0, attr=0, meta_data=0, vc=0, asi=0)
    await send_bc(r_inv_rsvd, bytes(bad_cb), error=0)
    hdr, bts, dst = await recv_rq_out()
    assert hdr.cmd == int(ReqCmd.BLOCK_WRITE_FULL) and ((hdr.tag >> 9) & 3) == 3, \
        f"Table 6-8: reserved CB QW7!=0 was NOT rejected! sw_bc issued cmd={ReqCmd(hdr.cmd).name}"
    st = decode_invoke_status(bts[0].data.to_bytes(64, "little"))
    assert st["istatus"] == IS_INVALID, f"Table 6-8: reserved CB IStatus={st['istatus']}, expected IS_INVALID"
    await send_wr_in(hdr.tag, dst)

    # Check 5C: Unaligned Allocate geometry (addr[5:0] != 0) MUST write ST_INVALID
    sa_bad = base + 0x2000
    r_al_bad = UpliReq(port_id=0, src_phys_acc_id=0, dst_phys_acc_id=5, tag=4, addr=alloc_addr(2, 1) | 4,
                       cmd=int(ReqCmd.BLOCK_COLL_ALLOCATE), len=15, num_beats=0, attr=0, meta_data=0, vc=0, asi=0)
    await send_bc(r_al_bad, status_ptr_data(sa_bad))
    hdr, bts, dst = await recv_rq_out()
    st_byte = bts[0].data & 0xFF
    assert st_byte == (0x80 | ST_INVALID), \
        f"CS 6.3.2: unaligned Allocate returned status {st_byte:#x}, expected {0x80 | ST_INVALID:#x}"
    await send_wr_in(hdr.tag, dst)

    # Check 5D: Non-OKAY response to final Status Buffer write MUST increment fail_cnt and NOT coll_cnt
    coll_before = int(dut.coll_cnt.value)
    fail_before = int(dut.fail_cnt.value)
    r_inv_ok = UpliReq(port_id=0, src_phys_acc_id=0, dst_phys_acc_id=5, tag=5, addr=invoke_addr(base, 1),
                       cmd=int(ReqCmd.BLOCK_COLL_INVOKE), len=15, num_beats=0, attr=0, meta_data=0, vc=0, asi=0)
    await send_bc(r_inv_ok, cb_good.pack(), error=0)
    # 1 BLOCK_READ to requester (port 0)
    hdr, _, dst = await recv_rq_out()
    assert hdr.cmd == int(ReqCmd.BLOCK_READ)
    await send_rd_in(hdr.tag, dst)
    # 2 BLOCK_WRITE_FULL emitted back-to-back to members 0 and 1 before sw_bc enters X_WW
    writes = [await recv_rq_out() for _ in range(2)]
    for hdr, _, dst in writes:
        assert hdr.cmd == int(ReqCmd.BLOCK_WRITE_FULL) and ((hdr.tag >> 9) & 3) == 2
        await send_wr_in(hdr.tag, dst, int(WrrspStatus.OKAY))
    # Final status buffer write (tag[10:9] == 3): answer with TARGET_ABORT!
    hdr, _, dst = await recv_rq_out()
    assert hdr.cmd == int(ReqCmd.BLOCK_WRITE_FULL) and ((hdr.tag >> 9) & 3) == 3
    await send_wr_in(hdr.tag, dst, int(WrrspStatus.TARGET_ABORT))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    coll_after = int(dut.coll_cnt.value)
    fail_after = int(dut.fail_cnt.value)
    assert coll_after == coll_before and fail_after == fail_before + 1, \
        f"BC-4: non-OKAY status write counted as success! coll_cnt {coll_before}->{coll_after}, " \
        f"fail_cnt {fail_before}->{fail_after}"
    rt_task.cancel()


# ====================================================================== 2. ualink_switch DEV_TYPE & Drop Mode
async def switch_devtype_drop_spec(dut):
    """DL Table 2-5 DEV_TYPE=0 (Switch) and CS 3.1.3 Switch TL Drop Mode on Link-Down egress port."""
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in ("tx_pd_ready", "tx_pd_port_id", "tx_pd_flit_start", "tx_pd_group_start",
              "rx_pd_valid", "rx_pd_port_id", "rx_pd_flit_start", "rx_pd_data", "rx_pd_data_err",
              "rx_pd_link_event", "cfg_dev_id",
              "cfg_rt_we", "cfg_rt_port", "cfg_rt_idx", "cfg_rt_allow", "cfg_rt_station", "cfg_rt_egress_port",
              "cfg_gt_we", "cfg_gt_port", "cfg_gt_idx", "cfg_gt_valid", "cfg_gt_mask",
              "cfg_acc_we", "cfg_acc_port", "cfg_acc_id", "cfg_bc_amask", "dl_fw_enable"):
        getattr(dut, s).value = 0
    dut.cfg_dev_id.value = 0x123
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    # Route Table on station 0: allow dst_acc_id=1 -> station 1, port 0 (station 1 stays DOWN!)
    dut.cfg_rt_we.value = 1
    dut.cfg_rt_port.value = 0
    dut.cfg_rt_idx.value = 1
    dut.cfg_rt_allow.value = 1
    dut.cfg_rt_station.value = 1
    dut.cfg_rt_egress_port.value = 0
    await FallingEdge(dut.clk)
    dut.cfg_rt_we.value = 0

    peer = DlPeer("acc0", replay_depth=16, idle_flits=2)
    tx_cap = None
    tx_on = False
    rx_beats = []
    rx_post_idle = False
    flit_cnt = 0
    fw_idle_seen = 0
    cyc = 0

    async def step_cycle():
        nonlocal tx_cap, tx_on, rx_beats, rx_post_idle, flit_cnt, fw_idle_seen, cyc
        st0 = int(dut.link_state.value) & 3
        if st0 == 1:
            fw_idle_seen += 1
        dut.dl_fw_enable.value = 1 if (st0 == 1 and fw_idle_seen >= 4) else 0  # station 1 stays disabled (link_up[1]=0)

        # Capture switch station 0 TX DL flit
        if int(dut.tx_dp_valid.value) & 1:
            if int(dut.tx_dp_flit_start.value) & 1:
                tx_cap = []
            if tx_cap is not None:
                tx_cap.append(int(dut.tx_dp_data.value) & ((1 << 512) - 1))
                if len(tx_cap) == 10:
                    peer.rx_flit(dl_from_beats(tx_cap))
                    tx_cap = None

        # Drive TX PL ready for station 0 (latch tx_on only on 10-cycle flit boundaries)
        slot = cyc % 10
        act0 = bool(int(dut.tx_dp_active.value) & 1)
        first = grp = False
        if slot == 0:
            tx_on = act0
            if tx_on:
                first = True
                grp = (flit_cnt % 4 == 0)
                flit_cnt += 1
        dut.tx_pd_ready.value = 1 if tx_on else 0
        dut.tx_pd_flit_start.value = 1 if first else 0
        dut.tx_pd_group_start.value = 1 if grp else 0

        # Drive RX PL for station 0 from peer
        if slot == 0:
            act_p, fl = peer.tx_flit(new_group=(flit_cnt % 4 == 0))
            if act_p and fl is not None:
                rx_beats = list(dl_beats(fl))
                rx_post_idle = False
            else:
                rx_beats = []
                rx_post_idle = True

        if rx_beats:
            dut.rx_pd_valid.value = 1
            dut.rx_pd_flit_start.value = 1 if len(rx_beats) == 10 else 0
            dut.rx_pd_data.value = rx_beats.pop(0)
            dut.rx_pd_link_event.value = 0
        else:
            dut.rx_pd_valid.value = 0
            dut.rx_pd_flit_start.value = 0
            dut.rx_pd_data.value = 0
            dut.rx_pd_link_event.value = 0x1 if (rx_post_idle and slot == 9) else 0

        cyc += 1
        await FallingEdge(dut.clk)

    # Bring station 0 UP and wait for TL init_done
    for _ in range(4000):
        await step_cycle()
        if (int(dut.link_up.value) & 1) and peer.link_up and peer.peer_init_done:
            break
    assert (int(dut.link_up.value) & 1) and peer.link_up and peer.peer_init_done, \
        f"switch station 0 never came up (link_up={int(dut.link_up.value):#x})"
    assert (int(dut.link_up.value) >> 1) & 1 == 0, "station 1 should remain link-down"

    # Check 1 (DL Table 2-5): query Basic Device ID -> switch must advertise dev_type == 0 (Switch)
    peer.dl.msgs.request_basic("DEVICE_ID")
    for _ in range(600):
        await step_cycle()
        if "dev_type" in peer.dl.msgs.peer:
            break
    assert "dev_type" in peer.dl.msgs.peer, "switch never answered Basic Device ID request"
    dev_type = peer.dl.msgs.peer["dev_type"]
    assert dev_type == 0, f"DL Table 2-5: ualink_switch advertised dev_type={dev_type} (Accelerator) instead of 0 (Switch)"

    # Check 2 (CS 3.1.3): send request routed to link-down station 1 -> switch must drop and count it
    req_down = UpliReq(port_id=0, src_phys_acc_id=0, dst_phys_acc_id=1, tag=0x10, addr=0x100,
                       cmd=int(ReqCmd.READ), len=15, num_beats=0, attr=0xFF, meta_data=0, vc=0, asi=0)
    peer.tl.push_req(req_down, [])
    for _ in range(600):
        await step_cycle()
        if (int(dut.drop_req_cnt.value) & 0xFFFF) >= 1:
            break
    drops0 = int(dut.drop_req_cnt.value) & 0xFFFF
    assert drops0 == 1, \
        f"CS 3.1.3: switch did not drop request targeting Link-Down egress port 1 (drop_req_cnt[0]={drops0})"


@pyuvm.test()
class SwBcSpecTest(BlockTest):
    BODY = staticmethod(sw_bc_spec)


@pyuvm.test()
class SwitchDevTypeAndDropTest(BlockTest):
    BODY = staticmethod(switch_devtype_drop_spec)
