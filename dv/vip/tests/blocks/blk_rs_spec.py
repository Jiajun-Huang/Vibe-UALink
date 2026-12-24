"""RS rules found by formal (rs_rx.sby, rs_tx.sby), driven directly on ualink_rs.

These do not use the Python RS model (blk_rs.py runs the RTL in lockstep with it): the model reads both rules the
way the RTL does, so the lockstep comparison cannot see them.
"""
import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly

from blk_rs import AM, GROUP, NP, R2V, bits
from ualink.pl.rs import IDLE_BLK, LF, OK, SEQ_LF, os_blk
from ualink_vip.block import BlockTest
from ualink_vip.pl.words import pack_word


async def start(dut):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for n in ("tx_dp_active", "tx_dp_valid", "tx_dp_flit_start", "tx_dp_port_id", "tx_dp_data", "tx_dp_command",
              "tx_dp_uerr", "pcs_rx_valid", "pcs_rx_port_id", "pcs_rx_n", "pcs_rx_blk", "cfg_resil", "cfg_pl_id"):
        getattr(dut, n).value = 0
    dut.cfg_ram_en.value = 1
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 5)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


async def sparse_local_fault(dut):
    """DL/PL 3.2.6 (IEEE 802.3 81.3.4): link_fault is set by four sequences of one type, each fewer than 128
    columns after the one before. The column count restarts at every sequence, so how far the fourth is from the
    first does not matter."""
    for gap in (32, 64, 120):                                  # columns from one sequence to the next
        await start(dut)
        blks = []
        for _ in range(4):
            blks += [os_blk(SEQ_LF)] + [IDLE_BLK] * (gap - 1)
        for i in range(0, len(blks), 8):                       # port 0's word in each of its slots
            for q in range(NP):
                dut.pcs_rx_valid.value = 1
                dut.pcs_rx_port_id.value = q
                dut.pcs_rx_n.value = 8
                dut.pcs_rx_blk.value = pack_word(blks[i:i + 8] if q == 0 else [IDLE_BLK] * 8)
                await FallingEdge(dut.clk)
            seqs = i // gap + 1
            lf = bits(dut.link_fault.value, 0, 2)
            assert lf == (LF if seqs == 4 else OK), \
                f"{seqs} Local Fault sequences, {gap} columns apart: link_fault {lf}"
        dut.pcs_rx_valid.value = 0


async def group_after_am_period(dut):
    """DL/PL App. B: tx_pd_group_start marks the first DL flit of every codeword group. The DL is active for one
    codeword per AM period, the same one each time, so each flit is the first of its own group."""
    await start(dut)
    beats, starts = {}, []
    for c in range(3 * AM * 10 * NP):
        k = (c - R2V) // NP                                    # the DL's slot is R2V cycles behind
        dq = (c - R2V) % NP
        dut.tx_dp_port_id.value = dq
        dut.tx_dp_active.value = int(c >= R2V and dq == 0 and 105 <= k % (10 * AM) < 115)
        start_beat = beats.pop(c, None)
        dut.tx_dp_valid.value = int(start_beat is not None)
        dut.tx_dp_flit_start.value = int(bool(start_beat))
        await ReadOnly()
        if int(dut.tx_pd_ready.value):
            assert c % NP == 0, "ready for a port that is not active"
            fs = int(dut.tx_pd_flit_start.value)
            beats[c + R2V] = fs
            if fs:
                starts.append((c // NP // 10, int(dut.tx_pd_group_start.value)))
        await FallingEdge(dut.clk)
    dut._log.info(f"DL flits (codeword, group_start): {starts}")
    assert len(starts) == 3 and len({cw // GROUP for cw, _ in starts}) == 3, f"stimulus: {starts}"
    for cw, gs in starts:
        assert gs, f"codeword {cw}: first DL flit of group {cw // GROUP} without tx_pd_group_start"


@pyuvm.test()
class SparseLocalFaultTest(BlockTest):
    BODY = staticmethod(sparse_local_fault)


@pyuvm.test()
class GroupAfterAmPeriodTest(BlockTest):
    BODY = staticmethod(group_after_am_period)
