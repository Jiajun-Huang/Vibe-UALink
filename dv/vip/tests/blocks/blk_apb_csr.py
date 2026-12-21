"""Comprehensive APB3 CSR register verification suite for ualink_csr (spec/yaml/csr.yaml).

Driven directly from the generated ualink.csr_map + spec/yaml/csr.yaml so every register and field access
type (const, rw, wo, wp, ro, w1c, cnt) is verified, with ApbChecker enforcing APB-1..3 every cycle:
  ApbCsrResetTest           reset defaults of every mapped register and CSR output pin
  ApbCsrRwWoWpTest          RW bit-walking & readback, WO secret write-pin/read-0, WP 1-cycle self-clear
  ApbCsrRoW1cIrqTest        RO status reflection & write-ignore, W1C PAR_ERR/IRQ_STATUS & IRQ masking
  ApbCsrCntAndUnmappedTest  DL event counters + cnt_clr, unmapped address pslverr sweep, back-to-back APB
"""
from __future__ import annotations

import cocotb
import pyuvm
import yaml
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge
from pyuvm import uvm_test

from ualink.csr_map import REGS
from ualink_vip.apb import Apb, ApbChecker, addr
from ualink_vip.checks import Checker
from ualink_vip.sim import ROOT

STATUS_IN = (
    "link_state", "link_up", "tl_peer_init_done", "lw_busy", "lw_lock", "lw_nack", "lw_cur",
    "dl_sub_state", "dl_res_err", "dl_ev", "tl_err", "upli_err",
    "rs_link_fault", "rs_err", "pl_off", "tx_uerr", "pcs_lock",
    "fec_corr_cw", "fec_uncorr_cw", "fec_corr_sym", "sec_stat", "ras_stat", "par_err",
)


def _csr_reset_values() -> dict[str, int]:
    """Compute exact expected reset value for every mapped register from spec/yaml/csr.yaml."""
    spec = yaml.safe_load((ROOT / "spec/yaml/csr.yaml").read_text())
    expected = {}
    for r in spec["registers"]:
        n = r.get("repeat", 1)
        for i in range(n):
            rname = r["name"].replace("{i}", str(i))
            v = 0
            for f in r["fields"]:
                acc = f["access"]
                if acc == "const":
                    val = f["value"]
                elif acc == "rw":
                    val = f.get("reset", 0)
                else:
                    val = 0
                v |= val << f["lsb"]
            expected[rname] = v
    return expected


RESET_VALS = _csr_reset_values()


class ApbCsrBase(uvm_test):
    """Drives status inputs to 0 on reset and steps Apb + ApbChecker every falling clock edge."""

    def build_phase(self):
        self.chk = Checker(self.logger, "apb_csr")
        self.exc = None

    async def run_phase(self):
        self.raise_objection()
        try:
            await self.body()
        except Exception as e:        # noqa: BLE001
            self.exc = e
        finally:
            self.drop_objection()

    def check_phase(self):
        if self.exc is not None:
            raise self.exc
        assert not self.chk.errors, f"APB protocol errors: {self.chk.errors}"

    def report_phase(self):
        import os
        if os.environ.get("COV_DIR") and hasattr(self, "apb_chk"):
            self.apb_chk.cov.export(f"apb_csr_{type(self).__name__}")

    async def start_apb(self):
        dut = cocotb.top
        cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
        dut.rst_n.value = 0
        for name in STATUS_IN:
            getattr(dut, name).value = 0
        self.apb = Apb(dut, "a")
        self.apb_chk = ApbChecker("a_apb", self.chk)
        self._run_apb = True
        for _ in range(4):
            await RisingEdge(dut.clk)
        await FallingEdge(dut.clk)
        dut.rst_n.value = 1
        await RisingEdge(dut.clk)
        self._task = cocotb.start_soon(self._driver_loop())

    async def _driver_loop(self):
        dut = cocotb.top
        cyc = 0
        while self._run_apb:
            await FallingEdge(dut.clk)
            self.apb_chk.sample(
                int(self.apb.sig("psel").value), int(self.apb.sig("penable").value),
                int(self.apb.sig("pwrite").value), int(self.apb.sig("paddr").value),
                int(self.apb.sig("pwdata").value), int(self.apb.sig("pready").value),
                int(self.apb.sig("pslverr").value), cyc,
            )
            self.apb.step()
            cyc += 1

    async def stop_apb(self):
        while self.apb.busy():
            await FallingEdge(cocotb.top.clk)
        await FallingEdge(cocotb.top.clk)
        self._run_apb = False
        self._task.cancel()
        assert self.apb_chk.xfers > 0

    async def rd(self, reg_or_addr):
        a = addr(reg_or_addr) if isinstance(reg_or_addr, str) else reg_or_addr
        return await self.apb.xfer(False, a)

    async def wr(self, reg_or_addr, data):
        a = addr(reg_or_addr) if isinstance(reg_or_addr, str) else reg_or_addr
        return await self.apb.xfer(True, a, data)


@pyuvm.test()
class ApbCsrResetTest(ApbCsrBase):
    """Every mapped CSR reads back its exact YAML-defined reset default with pslverr == 0."""

    async def body(self):
        await self.start_apb()
        for rname, want in RESET_VALS.items():
            got, err = await self.rd(rname)
            assert err == 0, f"{rname}: unexpected pslverr on reset read"
            assert got == want, f"{rname}: reset {got:#010x} != expected {want:#010x}"
        assert int(cocotb.top.irq.value) == 0
        await self.stop_apb()


@pyuvm.test()
class ApbCsrRwWoWpTest(ApbCsrBase):
    """RW bit-walking & pin check, WO secret write-pin / read-0, WP 1-cycle self-clearing pulses."""

    async def body(self):
        await self.start_apb()
        dut = cocotb.top

        # 1. RW registers: walk 4 bit patterns, verify reserved bits stay 0, output pins match, readback matches
        for rname, (_, fields) in REGS.items():
            rw_fields = [(fname, lsb, w) for fname, (lsb, w, acc) in fields.items() if acc == "rw"]
            if not rw_fields:
                continue
            rw_mask = sum(((1 << w) - 1) << lsb for _, lsb, w in rw_fields)
            for pat in (0xFFFF_FFFF, 0x5555_5555, 0xAAAA_AAAA, 0x0000_0000):
                _, err = await self.wr(rname, pat)
                assert err == 0, f"{rname}: unexpected pslverr on write"
                got, err = await self.rd(rname)
                assert err == 0
                want = pat & rw_mask
                assert got == want, f"{rname} pat {pat:#x}: got {got:#x}, want {want:#x}"
                for fname, lsb, w in rw_fields:
                    pin_v = int(getattr(dut, fname).value)
                    exp_v = (want >> lsb) & ((1 << w) - 1)
                    assert pin_v == exp_v, f"{rname}.{fname}: pin {pin_v:#x} != {exp_v:#x}"

        # 2. WO registers (SEC_MK0..15): written value reaches output pin, APB readback is ALWAYS 0
        for rname, (_, fields) in REGS.items():
            wo_fields = [(fname, lsb, w) for fname, (lsb, w, acc) in fields.items() if acc == "wo"]
            if not wo_fields:
                continue
            for i, (fname, lsb, w) in enumerate(wo_fields):
                pat = (0xA500_1234 ^ (addr(rname) << 8) ^ i) & ((1 << w) - 1)
                _, err = await self.wr(rname, pat << lsb)
                assert err == 0
                assert int(getattr(dut, fname).value) == pat, f"WO {fname} pin mismatch"
                got, err = await self.rd(rname)
                assert err == 0 and got == 0, f"WO {rname} leaked {got:#x} on readback"

        # 3. WP registers (CTRL.*, SEC_CTRL.sec_start/sec_swap): 1-cycle pulse on pin, then auto-clear, read 0
        for rname, (_, fields) in REGS.items():
            wp_fields = [(fname, lsb, w) for fname, (lsb, w, acc) in fields.items() if acc == "wp"]
            for fname, lsb, w in wp_fields:
                mask = (1 << w) - 1
                res = []
                self.apb.write(addr(rname), mask << lsb, lambda r, e: res.append((r, e)))
                # Wait for setup + access edges; pulse appears on the cycle immediately after the access posedge
                pulses = []
                for _ in range(5):
                    await FallingEdge(dut.clk)
                    pulses.append(int(getattr(dut, fname).value))
                assert res == [(0, 0)], f"WP {rname}.{fname}: bad response {res}"
                assert pulses.count(mask) == 1 and pulses[-1] == 0, \
                    f"WP {rname}.{fname}: expected single 1-cycle pulse {mask:#x}, saw {pulses}"
                got, err = await self.rd(rname)
                assert err == 0 and ((got >> lsb) & mask) == 0

        await self.stop_apb()


@pyuvm.test()
class ApbCsrRoW1cIrqTest(ApbCsrBase):
    """RO status reflection & write-ignore, CONST immutability, W1C PAR_ERR/IRQ_STATUS & IRQ masking."""

    async def body(self):
        await self.start_apb()
        dut = cocotb.top

        # 1. CONST (ID): write ignored
        _, err = await self.wr("ID", 0xDEAD_BEEF)
        assert err == 0
        got, err = await self.rd("ID")
        assert err == 0 and got == 0x55AC0200

        # 2. RO status registers: drive known values, verify readback and write-ignore
        dut.upli_err.value = 0x5A
        dut.link_state.value = (3 << 6) | (2 << 4) | (1 << 2) | 3
        dut.link_up.value = 0b1011
        dut.tl_peer_init_done.value = 0b0101
        dut.tl_err.value = (0x2A5 << 10) | 0x15A
        dut.pcs_lock.value = 0b1101
        dut.fec_corr_cw.value = (0x1234_5678 << 32) | 0xCAFE_BABE
        dut.fec_uncorr_cw.value = 0x0000_0042
        dut.fec_corr_sym.value = 0x0000_BEEF
        await FallingEdge(dut.clk)

        assert (await self.rd("UPLI_ERR")) == (0x5A, 0)
        await self.wr("UPLI_ERR", 0xFFFF_FFFF)
        assert (await self.rd("UPLI_ERR")) == (0x5A, 0)

        p0, _ = await self.rd("LINK_P0")
        assert (p0 & 0xF) == (3 | (1 << 2) | (1 << 3)), f"LINK_P0={p0:#x}"
        assert (await self.rd("TL_ERR_P0")) == (0x15A, 0)
        assert (await self.rd("TL_ERR_P1")) == (0x2A5, 0)
        assert (await self.rd("PL_Q0")) == (1 << 6, 0)
        assert (await self.rd("PL_Q1")) == (0, 0)
        assert (await self.rd("FEC_CORR_Q0")) == (0xCAFE_BABE, 0)
        assert (await self.rd("FEC_CORR_Q1")) == (0x1234_5678, 0)
        assert (await self.rd("FEC_UNCORR_Q0")) == (0x42, 0)
        assert (await self.rd("FEC_SYM_Q0")) == (0xBEEF, 0)

        # 3. W1C PAR_ERR & IRQ_STATUS + IRQ_EN masking
        # link_up changed from 0 -> 0b1011, so IRQ_STATUS[5:2] latched 0b1011
        dut.par_err.value = 0x0005_0003
        await FallingEdge(dut.clk)
        dut.par_err.value = 0
        await FallingEdge(dut.clk)

        par_v, _ = await self.rd("PAR_ERR")
        assert par_v == 0x0005_0003, f"PAR_ERR={par_v:#x}"
        # Writing 0 does NOT clear W1C; writing partial 1 clears only those bits
        await self.wr("PAR_ERR", 0)
        assert (await self.rd("PAR_ERR")) == (0x0005_0003, 0)
        await self.wr("PAR_ERR", 0x0000_0001)
        assert (await self.rd("PAR_ERR")) == (0x0005_0002, 0)
        await self.wr("PAR_ERR", 0x0005_0002)
        assert (await self.rd("PAR_ERR")) == (0, 0)

        irq_st, _ = await self.rd("IRQ_STATUS")
        # link_up (0b1011 << 2) | par_err (bit 1) | tl_err (bit 7)
        exp_irq = (0b1011 << 2) | 0b10 | (1 << 7)
        assert irq_st == exp_irq, f"IRQ_STATUS={irq_st:#x}, expected {exp_irq:#x}"
        assert int(dut.irq.value) == 0, "irq asserted while IRQ_EN == 0"
        await self.wr("IRQ_EN", 0b00_0010)
        assert int(dut.irq.value) == 1, "irq not asserted after enabling pending bit"
        await self.wr("IRQ_STATUS", 0b00_0010)
        await FallingEdge(dut.clk)
        assert int(dut.irq.value) == 0, "irq stayed high after clearing enabled bit"
        assert (await self.rd("IRQ_STATUS")) == (exp_irq & ~0b10, 0)
        await self.wr("IRQ_STATUS", 0x1FF)
        assert (await self.rd("IRQ_STATUS")) == (0, 0)

        await self.stop_apb()


@pyuvm.test()
class ApbCsrCntAndUnmappedTest(ApbCsrBase):
    """DL event counters + cnt_clr, unmapped address pslverr sweep, and zero-idle back-to-back APB bursts."""

    async def body(self):
        await self.start_apb()
        dut = cocotb.top

        # 1. Pulse dl_ev bits a different count per port/event and verify all 32 counters
        want = [[0] * 8 for _ in range(4)]
        await FallingEdge(dut.clk)
        for cyc in range(12):
            v = 0
            for p in range(4):
                for e in range(8):
                    if cyc < ((p + e) % 7) + 1:
                        v |= 1 << (8 * p + e)
                        want[p][e] += 1
            dut.dl_ev.value = v
            await FallingEdge(dut.clk)
        dut.dl_ev.value = 0
        await FallingEdge(dut.clk)

        for p in range(4):
            for k in range(4):
                got, err = await self.rd(f"DLEV{k}_P{p}")
                assert err == 0
                exp = want[p][2 * k] | (want[p][2 * k + 1] << 16)
                assert got == exp, f"DLEV{k}_P{p}: {got:#x} != {exp:#x}"
                # Writing to a counter register must not overwrite it
                await self.wr(f"DLEV{k}_P{p}", 0xDEAD_BEEF)
                assert (await self.rd(f"DLEV{k}_P{p}")) == (exp, 0)

        # Clear all 32 counters via CTRL.cnt_clr (bit 18)
        await self.wr("CTRL", 1 << 18)
        for p in range(4):
            for k in range(4):
                assert (await self.rd(f"DLEV{k}_P{p}")) == (0, 0)

        # 2. Unmapped address sweep: read and write must return pslverr=1 in access phase ONLY (APB-3)
        mapped = {a for a, _ in REGS.values()}
        unmapped = [0x001, 0x002, 0x01C, 0x020, 0x03C, 0x050, 0x070, 0x090, 0x0FC,
                    0x10C, 0x140, 0x240, 0x310, 0x3FC, 0x430, 0x480, 0x800, 0xFFC]
        for a in unmapped:
            assert a not in mapped
            got, err = await self.rd(a)
            assert err == 1 and got == 0, f"unmapped rd {a:#x}: got ({got:#x}, {err})"
            _, err = await self.wr(a, 0x1234_5678)
            assert err == 1, f"unmapped wr {a:#x}: expected pslverr=1"
        assert self.apb_chk.slverrs == 2 * len(unmapped)

        # 3. Back-to-back zero-idle-cycle APB burst (tests APB-1/APB-2/APB-3 under back-to-back transitions)
        results = []
        self.apb.write(addr("CFG"), 0x0007_0123, lambda r, e: results.append(("w0", r, e)))
        self.apb.read(addr("CFG"), lambda r, e: results.append(("r0", r, e)))
        self.apb.read(0xFFC, lambda r, e: results.append(("err", r, e)))
        self.apb.read(addr("ID"), lambda r, e: results.append(("id", r, e)))
        while len(results) < 4:
            await FallingEdge(dut.clk)
        assert results[0][0] == "w0" and results[0][2] == 0 and \
            results[1:] == [("r0", 0x0007_0123, 0), ("err", 0, 1), ("id", 0x55AC0200, 0)], results

        await self.stop_apb()
