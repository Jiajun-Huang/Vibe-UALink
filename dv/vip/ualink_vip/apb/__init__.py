"""APB3 master and the station management firmware model (register space: dv/model/ualink/csr_map.py,
docs/csr.md). Both are stepped once per cycle at the falling edge by their owner (the station control
component, ualink_vip.sys.station); the async accessors only queue and wait."""
from __future__ import annotations

from collections import deque

import cocotb
from cocotb.triggers import FallingEdge

from ualink.csr_map import FIELDS, REGS

from .checker import ApbChecker


def addr(reg):
    return REGS[reg][0]


def field(v, name):
    _, lsb, w, _ = FIELDS[name]
    return (v >> lsb) & ((1 << w) - 1)


def val(**kv):
    """Register value with the given fields (all in one register)."""
    v = 0
    for name, x in kv.items():
        _, lsb, w, _ = FIELDS[name]
        assert 0 <= x < (1 << w), name
        v |= x << lsb
    return v


class Apb:
    """One transaction at a time: setup cycle, access cycle, result read at the next falling edge.
    Signals <s>_psel / penable / pwrite / paddr / pwdata / prdata / pslverr."""

    def __init__(self, dut, s):
        self.dut, self.s = dut, s
        self.q = deque()
        self.cur = None
        self.phase = 0
        for n in ("psel", "penable", "pwrite", "paddr", "pwdata"):
            self.sig(n).value = 0

    def sig(self, n):
        return getattr(self.dut, f"{self.s}_{n}")

    def read(self, a, cb=None):
        self.q.append((False, a, 0, cb))

    def write(self, a, d, cb=None):
        self.q.append((True, a, d, cb))

    def busy(self):
        return self.cur is not None or bool(self.q)

    def step(self):
        if self.cur is not None and self.phase == 1:
            self.sig("penable").value = 1
            self.phase = 2
            return
        if self.cur is not None and self.phase == 2:
            _, _, _, cb = self.cur
            if cb:
                cb(int(self.sig("prdata").value), int(self.sig("pslverr").value))
            self.cur = None
        if self.q:
            self.cur = self.q.popleft()
            w, a, d, _ = self.cur
            self.sig("psel").value = 1
            self.sig("penable").value = 0
            self.sig("pwrite").value = int(w)
            self.sig("paddr").value = a
            self.sig("pwdata").value = d
            self.phase = 1
        else:
            self.sig("psel").value = 0
            self.sig("penable").value = 0

    async def xfer(self, w, a, d=0):
        """Queue one access and wait for it (the owner keeps stepping): (rdata, pslverr)."""
        res = []
        (self.write(a, d, lambda r, e: res.append((r, e))) if w else
         self.read(a, lambda r, e: res.append((r, e))))
        while not res:
            await FallingEdge(self.dut.clk)
        return res[0]


class Firmware:
    """Per station: writes CFG (and `init` register writes) after reset, then polls LINK_P<p> round robin
    and writes CTRL.dl_fw_enable for a port seen in DL Idle on two polls in a row (again every 50 polls if
    it stays there). Also counts the DL events itself (from the station's status) to check the counters."""

    def __init__(self, dut, s, np, dev_id=5, init=(), chk=None):
        self.dut, self.s, self.np = dut, s, np
        self.apb = Apb(dut, s)
        self.apb_chk = ApbChecker(f"{s}_apb", chk) if chk is not None else None
        self.apb.write(addr("CFG"), val(cfg_dev_id=dev_id, cfg_rs_ram_en=1, cfg_recover_en=1, ras_en=1))
        for reg, v in init:
            self.apb.write(addr(reg), v)
        self.idle = [0] * np
        self.p = 0
        self.enables = [0] * np
        self.ev = [[0] * 8 for _ in range(np)]
        self.poll = True
        self.errors = []
        cocotb.start_soon(self.count_events())

    async def count_events(self):
        while True:
            await FallingEdge(self.dut.clk)
            evv = int(getattr(self.dut, f"{self.s}_dl_ev").value)
            for p in range(self.np):
                for i in range(8):
                    self.ev[p][i] += (evv >> (8 * p + i)) & 1

    def on_link(self, p, v, err):
        if err:
            self.errors.append(f"pslverr reading LINK_P{p}")
        if field(v, f"link_state{p}") == 1:
            self.idle[p] += 1
            if self.idle[p] == 2 or (self.idle[p] > 2 and (self.idle[p] - 2) % 50 == 0):
                self.apb.write(addr("CTRL"), val(dl_fw_enable=1 << p))
                self.enables[p] += 1
        else:
            self.idle[p] = 0

    def step(self):
        if self.apb_chk is not None:
            a = self.apb
            self.apb_chk.sample(
                int(a.sig("psel").value), int(a.sig("penable").value), int(a.sig("pwrite").value),
                int(a.sig("paddr").value), int(a.sig("pwdata").value),
                int(a.sig("pready").value), int(a.sig("pslverr").value),
            )
        if self.poll and not self.apb.busy():
            p = self.p
            self.apb.read(addr(f"LINK_P{p}"), lambda v, e, p=p: self.on_link(p, v, e))
            self.p = (p + 1) % self.np
        self.apb.step()

    async def idle_bus(self):
        """Stop polling and let the bus drain (for direct register accesses)."""
        self.poll = False
        while self.apb.busy():
            await FallingEdge(self.dut.clk)

    async def rd(self, reg):
        await self.idle_bus()
        return await self.apb.xfer(False, addr(reg) if isinstance(reg, str) else reg)

    async def wr(self, reg, v):
        await self.idle_bus()
        await self.apb.xfer(True, addr(reg), v)


__all__ = ["Apb", "ApbChecker", "Firmware", "addr", "field", "val"]
