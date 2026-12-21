"""Data Link Layer functional coverage (DL spec chapters 2.3-2.8)."""
from __future__ import annotations

from ualink._gen import DlMcmd, DlOp
from ualink.dl.flit import msg_field

from ..covbase import LayerCoverage

GROUP_SPEC = {
    "dl": "DL 2.3-2.8, Tables 2-2 to 2-17",
}

OP_BINS = tuple(op.name for op in DlOp)
PAYLOAD_BINS = ("nop_flit", "payload_flit")
EXPL_GAP_BINS = ("1", "2", "3", "4", "5", "6")
SEQ_BINS = ("1", "2-127", "128-383", "384-510", "511", "wrap")
REPLAY_BINS = ("original", "replayed")
MSG_TYPE_BINS = ("NOOP", "TL_RATE", "DEVICE_ID", "PORT_NUM", "TX_READY", "CHANNEL", "LINK_WIDTH", "UART")
MCMD_BINS = tuple(c.name for c in DlMcmd)
TL_CNT_BINS = ("0", "1", "2-4", "5-8", "9-10")
ALT_BINS = ("none", "present")
LINK_EV_BINS = ("link_reset",)

_OP_NAME = {int(op): op.name for op in DlOp}
_MCMD_NAME = {int(c): c.name for c in DlMcmd}


class DlCoverage(LayerCoverage):
    """Spec-driven DL wire coverage sampled by DlTxChecker."""

    LAYER = "dl"
    GROUP_SPEC = GROUP_SPEC

    def __init__(self, prefix: str):
        super().__init__(prefix)
        self.point("dl", "op", OP_BINS)
        self.point("dl", "payload", PAYLOAD_BINS)
        self.cross("dl", "op_x_payload", OP_BINS, PAYLOAD_BINS,
                   ignore={("ORG", "nop_flit"), ("RPY", "nop_flit")})
        self.point("dl", "expl_gap", EXPL_GAP_BINS)
        self.point("dl", "seq_bucket", SEQ_BINS)
        self.point("dl", "replay", REPLAY_BINS)
        self.point("dl", "msg_type", MSG_TYPE_BINS)
        self.point("dl", "mcmd", MCMD_BINS)
        self.point("dl", "tl_per_flit", TL_CNT_BINS)
        self.point("dl", "alt_sector", ALT_BINS)
        self.point("dl", "link_event", LINK_EV_BINS)
        self._prev_seq: int | None = None

    def sample_reset(self):
        self.hit("dl", "link_event", "link_reset")
        self._prev_seq = None

    def sample_flit(self, hdr, since_expl_before: int, is_replay: bool = False,
                    seq: int | None = None, tl_count: int = 0, has_alt: bool = False):
        op = _OP_NAME.get(int(hdr.op))
        pl = "payload_flit" if hdr.payload else "nop_flit"
        if op is not None:
            self.hit("dl", "op", op)
            self.hit("dl", "payload", pl)
            self.hit_cross("dl", "op_x_payload", op, pl)
        if hdr.explicit and 1 <= since_expl_before <= 6:
            self.hit("dl", "expl_gap", str(since_expl_before))
        if not hdr.payload:
            return
        self.hit("dl", "replay", "replayed" if is_replay else "original")
        if not is_replay and seq is not None:
            if seq == 1:
                self.hit("dl", "seq_bucket", "1")
                if self._prev_seq == 511:
                    self.hit("dl", "seq_bucket", "wrap")
            elif seq <= 127:
                self.hit("dl", "seq_bucket", "2-127")
            elif seq <= 383:
                self.hit("dl", "seq_bucket", "128-383")
            elif seq <= 510:
                self.hit("dl", "seq_bucket", "384-510")
            elif seq == 511:
                self.hit("dl", "seq_bucket", "511")
            self._prev_seq = seq
            if tl_count == 0:
                self.hit("dl", "tl_per_flit", "0")
            elif tl_count == 1:
                self.hit("dl", "tl_per_flit", "1")
            elif tl_count <= 4:
                self.hit("dl", "tl_per_flit", "2-4")
            elif tl_count <= 8:
                self.hit("dl", "tl_per_flit", "5-8")
            else:
                self.hit("dl", "tl_per_flit", "9-10")
            self.hit("dl", "alt_sector", "present" if has_alt else "none")

    def sample_msg(self, mt: str | None, dw: int):
        if mt is None:
            return
        self.hit("dl", "msg_type", "UART" if mt.startswith("UART") else mt)
        if mt in ("CHANNEL", "LINK_WIDTH"):
            cmd = _MCMD_NAME.get(msg_field(dw, "command"))
            if cmd is not None:
                self.hit("dl", "mcmd", cmd)
