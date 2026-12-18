"""Ready-made env: one UpliAgent per UpliCfg in ConfigDB "upli_cfgs" (a list), and one scoreboard per
interface (prefix), fed by the first agent on it.

Typical uses
  VIP <-> VIP self-test: two cfgs on one prefix, an active Originator and an active Completer.
  DUT with a UPLI port:  one active cfg playing the side the DUT does not.
  Passive monitoring:    active=False on any interface between two DUT blocks.
"""
from __future__ import annotations

from cocotb.triggers import ClockCycles
import cocotb
from pyuvm import ConfigDB, uvm_env

from ..cfg import ORIGINATOR
from ..upli.agent import UpliAgent
from .scoreboard import UpliScoreboard


class UpliEnv(uvm_env):
    def build_phase(self):
        self.cfgs = ConfigDB().get(self, "", "upli_cfgs")
        self.agents, self.sb = [], {}
        for i, cfg in enumerate(self.cfgs):
            if cfg.coverage is None:            # one coverage collector per interface
                cfg.coverage = cfg.prefix not in self.sb
            name = f"{cfg.prefix}_{cfg.role if cfg.active else 'mon'}{i}"
            ConfigDB().set(self, name, "cfg", cfg)
            self.agents.append(UpliAgent.create(name, self))
            if cfg.prefix not in self.sb:
                self.sb[cfg.prefix] = (UpliScoreboard.create(f"sb_{cfg.prefix}", self), i)

    def connect_phase(self):
        for sb, i in self.sb.values():
            mon = self.agents[i].monitor
            mon.req_ap.connect(sb.req_export)
            mon.rsp_ap.connect(sb.rsp_export)

    def originator(self, prefix=None):
        """The active Originator agent (on the given interface)."""
        return next(a for a in self.agents if a.cfg.active and a.cfg.role == ORIGINATOR
                    and prefix in (None, a.cfg.prefix))

    async def drain(self, timeout=200000, settle=50):
        """Wait until every active driver is idle and all monitors have no outstanding requests."""
        clk = getattr(cocotb.top, self.cfgs[0].clk)
        for _ in range(timeout // settle):
            await ClockCycles(clk, settle)
            if all(a.idle() for a in self.agents) and all(not a.monitor.outstanding for a in self.agents):
                return
        raise TimeoutError(f"traffic did not drain in {timeout} cycles")
