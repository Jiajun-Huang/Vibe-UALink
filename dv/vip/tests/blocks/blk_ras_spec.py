"""RAS and interrupt corner cases: errors in the cycle Drop Mode is left (ualink_ras), a repeated UPLI Control
Error after Drop Mode was left (ualink_station), later TL / RS errors raising an interrupt again (ualink_csr).
CS 3.1.3, 3.1.4; docs/spec_notes/ras_notes.md; docs/csr.md.
"""
from __future__ import annotations

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink.csr_map import REGS
from ualink_vip.block import BlockTest

EN, CLR, AS_CTL, CTL_ERR = 32, 16, 8, 4                         # ras_pkg::ras_ctl_t
IRQ_SEC, IRQ_TL, IRQ_RS = 1 << 6, 1 << 7, 1 << 8


async def reset(dut, zero):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for n in zero:
        getattr(dut, n).value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


def stat(dut, name="stat"):
    """ras_stat_t fields used here."""
    v = int(getattr(dut, name).value)
    return dict(drop=v >> 78 & 0xF, link_down=v >> 74 & 0xF, ctl_err=v >> 69 & 1, first_vld=v >> 67 & 1)


async def ras_clear_race(dut, chk):
    """CS 3.1.3 / 3.1.4.3: a Link Down or a UPLI Control Error puts the TL into Drop Mode, whatever firmware is
    doing: the event is a single cycle, so one that hits the ras_clr cycle must not vanish with the old log."""
    await reset(dut, ("ctl", "link_up", "int_ctl_err", "drop_beats", "iso_ready"))
    for what in ("Link Down", "UPLI Control Error", "parity Control Error"):
        for off in (-1, 0, 1):                       # the event before, in and after the clear cycle
            dut.ctl.value = EN | CLR
            dut.link_up.value = 0b1111
            await FallingEdge(dut.clk)
            dut.ctl.value = EN
            await ClockCycles(dut.clk, 4)
            await FallingEdge(dut.clk)
            assert stat(dut)["drop"] == 0
            dut.int_ctl_err.value = 1                # a first error: Drop Mode
            await FallingEdge(dut.clk)
            dut.int_ctl_err.value = 0
            await FallingEdge(dut.clk)
            assert stat(dut)["drop"] == 0xF
            for t in (-1, 0, 1, 2):
                ev = t == off
                ctl = EN | (CLR if t == 0 else 0)
                if what == "Link Down":
                    dut.link_up.value = 0b1101 if t >= off else 0b1111
                elif what == "UPLI Control Error":
                    dut.int_ctl_err.value = int(ev)
                elif ev:
                    ctl |= CTL_ERR
                dut.ctl.value = ctl
                await FallingEdge(dut.clk)
            await FallingEdge(dut.clk)
            s, iso = stat(dut), int(dut.iso_valid.value)
            dut._log.info(f"{what} at clear {off:+d}: {s}, ISOLATE pending {iso:#06b}")
            if off == -1:
                if s["drop"] or s["first_vld"]:
                    chk.fail("RAS-DROP-1", f"{what} before the clear survived it: {s}")
                continue
            if s["drop"] != 0xF or not s["first_vld"]:
                chk.fail("RAS-DROP-1", f"{what} at clear {off:+d} lost: {s}, expected Drop Mode and a log entry")
            if what == "Link Down" and (s["link_down"] != 0b0010 or iso != 0b0010):
                chk.fail("RAS-DROP-1", f"Link Down at clear {off:+d}: no ISOLATE for port 1 ({iso:#06b}), {s}")


async def ras_clear_poison(dut, chk):
    """CS 3.1.4.1: a UPLI Data Error in the ras_clr cycle is in the new log; with data_err_as_ctl it is a Control
    Error and enters Drop Mode."""
    await reset(dut, ("ctl", "link_up", "int_ctl_err", "drop_beats", "iso_ready"))
    for as_ctl in (0, AS_CTL):
        dut.ctl.value = EN | as_ctl
        await ClockCycles(dut.clk, 2)
        await FallingEdge(dut.clk)
        dut.ctl.value = EN | as_ctl | CLR | 0b11     # both poison inputs
        await FallingEdge(dut.clk)
        dut.ctl.value = EN | as_ctl
        await ClockCycles(dut.clk, 2)
        await FallingEdge(dut.clk)
        s, v = stat(dut), int(dut.stat.value)
        cnt, poison = v & 0xFFFF_FFFF, v >> 68 & 1
        dut._log.info(f"poison at the clear, as control error {bool(as_ctl)}: count {cnt}, poison {poison}, {s}")
        if cnt != 2 or not poison:
            chk.fail("RAS-DROP-1", f"Data Errors in the clear cycle not logged: count {cnt}, poison {poison}")
        if s["drop"] != (0xF if as_ctl else 0) or s["ctl_err"] != int(bool(as_ctl)):
            chk.fail("RAS-DROP-1", f"Data Errors in the clear cycle, as control error {bool(as_ctl)}: {s}")


async def station_ctl_err_again(dut, chk):
    """ras_notes A4, A7: the station's own UPLI checks are Control Errors that enter Drop Mode; firmware leaves
    it with ras_clr. The next Control Error must enter Drop Mode again (CS 3.1.4.2), also of the same kind:
    here a response beat outside its port's TDM slot (NUM_PORTS = 2)."""
    ins = ["o_orig_clk_req", "o_orig_clk_ack", "o_req_vld", "o_req", "o_orig_vld", "o_orig", "o_rd_cr", "o_wr_cr",
           "c_comp_clk_req", "c_comp_clk_ack", "c_req_cr", "c_orig_cr", "c_rd_vld", "c_rd", "c_wr_vld", "c_wr",
           "tx_pd_ready", "tx_pd_port_id", "tx_pd_flit_start", "tx_pd_group_start", "rx_pd_valid",
           "rx_pd_port_id", "rx_pd_flit_start", "rx_pd_data", "rx_pd_data_err", "rx_pd_link_event",
           "dl_fw_enable", "dl_err_inject", "lw_req", "lw_tgt", "lw_prio", "lw_lock_clr", "cfg_recover_en",
           "cfg_dev_id", "ras_ctl", "sec_cfg"]
    await reset(dut, ins)
    dut.ras_ctl.value = EN
    await ClockCycles(dut.clk, 10)
    await FallingEdge(dut.clk)

    async def bad_tdm(vld):
        """Two beats of port 0 (all fields 0) in consecutive cycles: the second is in port 1's slot."""
        getattr(dut, vld).value = 1
        await FallingEdge(dut.clk)
        await FallingEdge(dut.clk)
        getattr(dut, vld).value = 0
        await ClockCycles(dut.clk, 4)
        await FallingEdge(dut.clk)

    for i in range(1, 4):
        for vld in ("c_rd_vld", "c_wr_vld"):
            await bad_tdm(vld)
            s = stat(dut, "ras_stat")
            dut._log.info(f"TDM violation {i} on {vld}: {s}, upli_err {int(dut.upli_err.value):#04x}")
            if s["drop"] != 0b11 or not s["ctl_err"]:
                chk.fail("RAS-DROP-1", f"TDM violation {i} on {vld} did not enter Drop Mode: {s}")
            dut.ras_ctl.value = EN | CLR
            await FallingEdge(dut.clk)
            dut.ras_ctl.value = EN
            await ClockCycles(dut.clk, 4)
            await FallingEdge(dut.clk)
            if stat(dut, "ras_stat")["drop"]:
                chk.fail("RAS-DROP-1", f"Drop Mode not left with ras_clr after violation {i} on {vld}")


async def csr_irq_again(dut, chk):
    """docs/csr.md: IRQ_STATUS [6] UALinkSec auth fail, [7] TL error, [8] RS / resiliency error, write 1 to
    clear. The error inputs are sticky per port and kind (auth fail: a count per port): a new one after firmware
    has cleared the interrupt must interrupt again."""
    await reset(dut, ("a_psel", "a_penable", "a_pwrite", "a_paddr", "a_pwdata", "lw_nack", "link_up", "tl_err",
                      "rs_err", "dl_res_err", "par_err", "ras_stat", "sec_stat", "dl_ev"))

    async def apb(name, wdata=None):
        dut.a_psel.value = 1
        dut.a_pwrite.value = int(wdata is not None)
        dut.a_paddr.value = REGS[name][0]
        dut.a_pwdata.value = wdata or 0
        await FallingEdge(dut.clk)
        dut.a_penable.value = 1
        await FallingEdge(dut.clk)
        v = int(dut.a_prdata.value)
        dut.a_psel.value = dut.a_penable.value = 0
        await FallingEdge(dut.clk)
        return v

    await apb("IRQ_EN", IRQ_SEC | IRQ_TL | IRQ_RS)
    steps = (("tl_err", 0, IRQ_TL, "first TL error, port 0"), ("tl_err", 3, IRQ_TL, "another TL error of port 0"),
             ("tl_err", 10, IRQ_TL, "first TL error of port 1"), ("rs_err", 0, IRQ_RS, "first RS error, PL 0"),
             ("rs_err", 2, IRQ_RS, "first RS error of PL 1"), ("dl_res_err", 4, IRQ_RS, "resiliency error of DL 1"),
             ("sec_stat", 0, IRQ_SEC, "first auth fail, port 0"), ("sec_stat", 16, IRQ_SEC, "first auth fail of port 1"))
    val = {"tl_err": 0, "rs_err": 0, "dl_res_err": 0, "sec_stat": 0}      # sec_stat: auth_fail counts first
    for pin, bit, irq, what in steps:
        val[pin] |= 1 << bit                         # sticky at the source
        getattr(dut, pin).value = val[pin]
        await ClockCycles(dut.clk, 3)
        await FallingEdge(dut.clk)
        st, line = await apb("IRQ_STATUS"), int(dut.irq.value)
        dut._log.info(f"{what}: IRQ_STATUS {st:#05x}, irq {line}")
        if not (st & irq and line):
            chk.fail("CSR-IRQ-1", f"{what}: no interrupt (IRQ_STATUS {st:#05x}, irq {line})")
        await apb("IRQ_STATUS", IRQ_SEC | IRQ_TL | IRQ_RS)
        if int(dut.irq.value):
            chk.fail("CSR-IRQ-1", f"{what}: interrupt not cleared")


@pyuvm.test()
class RasClearRaceTest(BlockTest):
    BODY = staticmethod(ras_clear_race)


@pyuvm.test()
class RasClearPoisonTest(BlockTest):
    BODY = staticmethod(ras_clear_poison)


@pyuvm.test()
class StationCtlErrAgainTest(BlockTest):
    BODY = staticmethod(station_ctl_err_again)


@pyuvm.test()
class CsrIrqAgainTest(BlockTest):
    BODY = staticmethod(csr_irq_again)
