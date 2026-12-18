"""UPLI agent: monitor always; sequencer + driver when active (role from the cfg)."""
from __future__ import annotations

from pyuvm import ConfigDB, uvm_agent, uvm_sequencer

from ..cfg import ORIGINATOR
from .coverage import UpliCoverage
from .drivers import UpliCompleterDriver, UpliOriginatorDriver
from .monitor import UpliMonitor


class UpliAgent(uvm_agent):
    """Exposes req_ap / rsp_ap (the monitor's), seqr and driver (active only)."""

    def build_phase(self):
        self.cfg = ConfigDB().get(self, "", "cfg")
        ConfigDB().set(self, "*", "cfg", self.cfg)
        self.monitor = UpliMonitor.create("monitor", self)
        self.cov = UpliCoverage.create("cov", self) if self.cfg.coverage is not False else None
        self.seqr = self.driver = None
        if self.cfg.active:
            self.seqr = uvm_sequencer("seqr", self)
            drv = UpliOriginatorDriver if self.cfg.role == ORIGINATOR else UpliCompleterDriver
            self.driver = drv.create("driver", self)

    def connect_phase(self):
        self.req_ap = self.monitor.req_ap
        self.rsp_ap = self.monitor.rsp_ap
        self.monitor.cov = self.cov
        if self.driver is not None:
            self.driver.seq_item_port.connect(self.seqr.seq_item_export)

    def idle(self):
        return self.driver is None or self.driver.idle()
