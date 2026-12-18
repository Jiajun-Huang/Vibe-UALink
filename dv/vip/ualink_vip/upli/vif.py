"""Signal binding for one UPLI interface (the "virtual interface").

Timing convention for every VIP component: sample and drive at the falling clock edge. A value written
at falling edge k is what the DUT sees at rising edge k+1 and what every component samples at falling
edge k+1 (cocotb applies writes after all coroutines of a time step have run, so components never see
each other's writes of the same edge).
"""
from __future__ import annotations

from cocotb.triggers import FallingEdge

ORIG_OUT = ("orig_clk_req", "orig_clk_ack", "req_vld", "req", "orig_vld", "orig", "rd_cr", "wr_cr")
COMP_OUT = ("comp_clk_req", "comp_clk_ack", "rd_vld", "rd", "wr_vld", "wr", "req_cr", "orig_cr")
# optional parity signals (cfg.parity), widths as rtl/upli/upli_parity.sv
ORIG_PAR = ("req_par", "orig_par", "rd_cr_par", "wr_cr_par")
COMP_PAR = ("rd_par", "wr_par", "req_cr_par", "orig_cr_par")


class UpliVif:
    def __init__(self, dut, cfg):
        self.dut, self.cfg = dut, cfg
        self.clk = getattr(dut, cfg.clk)
        self.rst_n = getattr(dut, cfg.rst_n)
        names = ORIG_OUT + COMP_OUT + (ORIG_PAR + COMP_PAR if cfg.parity else ())
        self._h = {n: getattr(dut, f"{cfg.prefix}_{n}") for n in names}

    def get(self, name) -> int:
        return int(self._h[name].value)

    def set(self, name, v):
        self._h[name].value = int(v)

    def zero(self, names):
        for n in names:
            self.set(n, 0)

    async def wait_reset_done(self):
        """Return at the first falling edge with reset released (cycle 0 for every component)."""
        await FallingEdge(self.clk)
        while not int(self.rst_n.value):
            await FallingEdge(self.clk)

    async def edge(self):
        await FallingEdge(self.clk)
