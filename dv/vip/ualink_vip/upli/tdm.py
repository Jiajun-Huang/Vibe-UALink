"""TDM phase tracking (CS 2.5), the same rule as rtl/upli/upli_tdm.sv.

The first beat on the lock channel fixes the phase (= its PortID); after that the phase advances by one
every cycle, modulo the number of ports. Every beat must carry the current phase as its PortID.
"""
from __future__ import annotations


class TdmTracker:
    def __init__(self, num_ports):
        self.np = num_ports
        self.locked = False
        self.phase = 0

    def cycle(self, lock_port=None, chk_port=None):
        """Ports of this cycle's beats (None: no beat). Returns a list of error strings."""
        errs = []
        locked = self.locked or lock_port is not None
        phase = self.phase if self.locked else (lock_port if lock_port is not None else 0)
        if lock_port is not None and (lock_port != phase or lock_port >= self.np):
            errs.append(f"PortID {lock_port}, TDM phase {phase}")
        if chk_port is not None and (not locked or chk_port != phase):
            errs.append(f"PortID {chk_port}, TDM phase {phase if locked else 'not locked'}")
        if locked:
            self.locked = True
            self.phase = (phase + 1) % self.np
        return errs
