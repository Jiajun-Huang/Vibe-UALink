"""pytest entry for standalone APB3 CSR register verification (ualink_csr)."""
from __future__ import annotations

from srcs import TB, rtl
from ualink_vip import sim

HERE = sim.Path(__file__).resolve().parent / "blocks"


def test_apb_csr():
    """Verify every ualink_csr register (reset, RW, WO, WP, RO, W1C, counters, unmapped pslverr, APB-1..3)."""
    srcs = rtl("common", "ualink_pkg", "ras_pkg") + rtl("sec", "sec_cfg_pkg") + rtl("top", "ualink_csr") + \
        [TB / "tb_apb_csr.sv"]
    sim.run("tb_apb_csr", srcs, "blk_apb_csr", "vip_apb_csr", test_dir=HERE)
