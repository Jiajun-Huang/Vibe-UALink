"""AMBA APB3 protocol checker (CS 3.1 management register interface).

Checks every cycle on psel / penable / pwrite / paddr / pwdata / pready / pslverr:
  APB-1   penable only asserts one cycle after psel setup and drops (or starts new setup) after pready
  APB-2   paddr, pwrite, and (on writes) pwdata stay stable from setup through access until pready
  APB-3   pslverr only asserts when psel && penable && pready
"""
from __future__ import annotations

from .coverage import ApbCsrCoverage


class ApbChecker:
    """Pure cycle-level APB3 monitor."""

    def __init__(self, name, chk):
        self.name, self.chk = name, chk
        self.cov = ApbCsrCoverage(name)
        self.state = "IDLE"     # IDLE | SETUP | ACCESS
        self.paddr = 0
        self.pwrite = 0
        self.pwdata = 0
        self.xfers = 0
        self.slverrs = 0
        self._wait_cycles = 0
        self._just_completed = False
        self._b2b = False

    def sample(self, psel: int, penable: int, pwrite: int, paddr: int, pwdata: int, pready: int, pslverr: int,
               cycle: int | None = None):
        psel, penable, pwrite, pready, pslverr = bool(psel), bool(penable), bool(pwrite), bool(pready), bool(pslverr)
        if pslverr and not (psel and penable and pready):
            self.chk.fail("APB-3", f"{self.name}: pslverr asserted outside ready access phase", cycle)
        if penable and not psel:
            self.chk.fail("APB-1", f"{self.name}: penable asserted while psel=0", cycle)
            self.state = "IDLE"
            self._just_completed = False
            return

        if self.state == "IDLE":
            if psel:
                if penable:
                    self.chk.fail("APB-1", f"{self.name}: penable asserted on first psel (setup) cycle", cycle)
                self.paddr, self.pwrite, self.pwdata = paddr, pwrite, pwdata
                self._wait_cycles = 0
                self._b2b = self._just_completed
                self.state = "SETUP"
            self._just_completed = False
        elif self.state == "SETUP":
            if not (psel and penable):
                self.chk.fail("APB-1", f"{self.name}: access phase (psel && penable) did not follow setup", cycle)
                self.state = "IDLE"
                self._just_completed = False
                return
            self._check_stable(pwrite, paddr, pwdata, cycle)
            if pready:
                self.xfers += 1
                self.slverrs += int(pslverr)
                self.cov.sample_xfer(self.pwrite, self.paddr, pslverr, self._wait_cycles, self._b2b)
                self._just_completed = True
                self.state = "IDLE"
            else:
                self._wait_cycles += 1
                self.state = "ACCESS"
        else:  # ACCESS (wait state)
            if not (psel and penable):
                self.chk.fail("APB-1", f"{self.name}: psel/penable dropped before pready", cycle)
                self.state = "IDLE"
                self._just_completed = False
                return
            self._check_stable(pwrite, paddr, pwdata, cycle)
            if pready:
                self.xfers += 1
                self.slverrs += int(pslverr)
                self.cov.sample_xfer(self.pwrite, self.paddr, pslverr, self._wait_cycles, self._b2b)
                self._just_completed = True
                self.state = "IDLE"
            else:
                self._wait_cycles += 1

    def _check_stable(self, pwrite, paddr, pwdata, cycle):
        if paddr != self.paddr or pwrite != self.pwrite or (self.pwrite and pwdata != self.pwdata):
            self.chk.fail("APB-2", f"{self.name}: APB request signals changed during access "
                          f"(addr {self.paddr:#x}->{paddr:#x}, wr {int(self.pwrite)}->{int(pwrite)})", cycle)
