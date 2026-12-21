"""RS & PCS/FEC Physical Layer functional coverage (DL/PL chapters 3.2-3.4)."""
from __future__ import annotations

from ..covbase import LayerCoverage

RS_GROUP_SPEC = {
    "rs": "PL 3.2, 3.3.7 (64B/66B FCS, AM/RAM, Faults)",
}
PCS_GROUP_SPEC = {
    "pcs": "PL 3.3, 3.4 (256b/257b, RS(544,514), TDM)",
}

# DL/PL 3.2.6: RS TX transmits data, idle, rf (in response to RX LF), pwrdn, and AM/RAM; LF is RX-only from PHY
RS_FLIT_BINS = ("data", "ctrl_idle", "ctrl_rf", "ctrl_pwrdn", "am_ctrl")
RS_PLID_BINS = ("no_plid", "with_plid")
RS_MARK_BINS = ("AM", "RAM")

PCS_CW_BINS = ("data_cw", "am_cw")
PCS_PORT_BINS = ("0", "1", "2", "3")


class RsCoverage(LayerCoverage):
    """Spec-driven RS 64B/66B coverage sampled by RsTxChecker."""

    LAYER = "rs"
    GROUP_SPEC = RS_GROUP_SPEC

    def __init__(self, prefix: str):
        super().__init__(prefix)
        self.point("rs", "flit_kind", RS_FLIT_BINS)
        self.point("rs", "am_plid", RS_PLID_BINS)
        self.point("rs", "am_marker", RS_MARK_BINS)

    def sample_data(self):
        self.hit("rs", "flit_kind", "data")

    def sample_ctrl(self, body_kind: str, am: bool, has_plid: bool, marker: int | None = None):
        if am:
            self.hit("rs", "flit_kind", "am_ctrl")
            self.hit("rs", "am_plid", "with_plid" if has_plid else "no_plid")
            if marker is not None:
                # 0x00 = AM, non-zero (0xFF / 0x01) = RAM (DL/PL 3.3.7)
                self.hit("rs", "am_marker", "AM" if marker == 0 else "RAM")
        elif body_kind in ("idle", "lf", "rf", "pwrdn"):
            self.hit("rs", "flit_kind", f"ctrl_{body_kind}")


class PcsCoverage(LayerCoverage):
    """Spec-driven PCS/RS-FEC coverage sampled by PcsTxChecker."""

    LAYER = "pcs"
    GROUP_SPEC = PCS_GROUP_SPEC

    def __init__(self, prefix: str, npl: int = 1):
        super().__init__(prefix)
        self.point("pcs", "cw_kind", PCS_CW_BINS)
        self.point("pcs", "port_slot", [str(q) for q in range(npl)])

    def sample_cw(self, q: int, am: bool):
        self.hit("pcs", "cw_kind", "am_cw" if am else "data_cw")
        self.hit("pcs", "port_slot", str(q))
