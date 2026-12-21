"""AMBA APB3 & Management CSR functional coverage (CS 3.1, spec/yaml/csr.yaml)."""
from __future__ import annotations

from ..covbase import LayerCoverage

GROUP_SPEC = {
    "apb": "AMBA APB3 (CS 3.1)",
    "csr": "spec/yaml/csr.yaml",
}

OP_BINS = ("read", "write")
RESP_BINS = ("okay", "slverr")
# ualink_csr is a 0-wait-state APB3 slave (assign pready = 1'b1)
WAIT_BINS = ("0",)
CADENCE_BINS = ("idle_gap", "back_to_back")
CSR_GRP_BINS = ("global_id_cfg", "ctrl_irq", "link_status", "dl_events", "fec_counters", "ras", "sec", "unmapped")


def _csr_group(addr: int) -> str:
    if addr in (0x000, 0x004):
        return "global_id_cfg"
    if addr in (0x008, 0x00C, 0x010):
        return "ctrl_irq"
    if 0x020 <= addr < 0x100:
        return "link_status"
    if 0x100 <= addr < 0x200:
        return "dl_events"
    if 0x200 <= addr < 0x300:
        return "fec_counters"
    if 0x300 <= addr < 0x400:
        return "ras"
    if 0x400 <= addr < 0x500:
        return "sec"
    return "unmapped"


class ApbCsrCoverage(LayerCoverage):
    """Spec-driven APB3 bus and CSR bank coverage sampled by ApbChecker."""

    LAYER = "apb"
    GROUP_SPEC = GROUP_SPEC

    def __init__(self, prefix: str = "csr"):
        super().__init__(prefix)
        self.point("apb", "op", OP_BINS)
        self.point("apb", "resp", RESP_BINS)
        self.cross("apb", "op_x_resp", OP_BINS, RESP_BINS)
        self.point("apb", "wait_states", WAIT_BINS)
        self.point("apb", "cadence", CADENCE_BINS)
        self.point("csr", "group", CSR_GRP_BINS)

    def sample_xfer(self, pwrite: bool, paddr: int, pslverr: bool, wait_cycles: int, back_to_back: bool):
        op = "write" if pwrite else "read"
        resp = "slverr" if pslverr else "okay"
        self.hit("apb", "op", op)
        self.hit("apb", "resp", resp)
        self.hit_cross("apb", "op_x_resp", op, resp)
        if wait_cycles == 0:
            self.hit("apb", "wait_states", "0")
        self.hit("apb", "cadence", "back_to_back" if back_to_back else "idle_gap")
        self.hit("csr", "group", "unmapped" if pslverr else _csr_group(paddr))
