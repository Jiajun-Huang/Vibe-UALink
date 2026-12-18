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

from ..cfg import COMPLETER, ORIGINATOR
from ..upli import rules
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
        for prefix, (sb, i) in self.sb.items():
            comp = [c for c in self.cfgs if c.prefix == prefix and c.active and c.role == COMPLETER]
            if comp:                            # the VIP's own Completer: its atomic results are known
                d = comp[0].atomic_double
                sb.atomic_model = lambda *a, d=d: rules.vip_atomic(*a, double=d)
                sb.atomic_double = d
            mon = self.agents[i].monitor
            mon.req_ap.connect(sb.req_export)
            mon.rsp_ap.connect(sb.rsp_export)

    def originator(self, prefix=None):
        """The active Originator agent (on the given interface)."""
        return next(a for a in self.agents if a.cfg.active and a.cfg.role == ORIGINATOR
                    and prefix in (None, a.cfg.prefix))

    async def drain(self, timeout=200000, settle=50):
        """Wait until every active driver is idle and all monitors have no outstanding requests (nor
        responses still due to requests abandoned by Isolation Mode)."""
        clk = getattr(cocotb.top, self.cfgs[0].clk)
        for _ in range(timeout // settle):
            await ClockCycles(clk, settle)
            if self.quiet():
                await ClockCycles(clk, 4)       # the monitors see a driver's last beat / credit a cycle later
                if self.quiet():
                    return
        raise TimeoutError(f"traffic did not drain in {timeout} cycles")

    def quiet(self):
        return all(a.idle() for a in self.agents) and \
            all(not a.monitor.outstanding and not a.monitor.abandoned for a in self.agents)
