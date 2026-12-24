"""Transaction Layer & UALinkSec functional coverage (CS chapters 5, 8.5)."""
from __future__ import annotations

from ualink._gen import (
    TlCmpReq,
    TlCmpRspMb,
    TlCmpRspMbBlk,
    TlCmpRspSb,
    TlCmpRspSbBlk,
    TlFcNop,
    TlMsg,
    TlUncReq,
    TlUncRsp,
    WrrspStatus,
)
from ualink.sec.engine import SEC_TAG_BASE, tag_type
from ualink.sec.fields import KEYROLL_RDRSP, KEYROLL_REQ, KEYROLL_WRRSP
from ualink.tl.halfflit import HF_SECTORS, LEGAL_START_SECTORS
from ualink.tl.items import TlReq, TlRsp
from ualink.tl.resources import CREDIT_CLASSES, POOL

from ..covbase import LayerCoverage

GROUP_SPEC = {
    "tl": "5.1-5.8, Tables 5-1 to 5-12",
    "sec": "8.5.1-8.5.7",
}

FTYPE_BINS = (
    "UNC_REQ", "CMP_REQ", "UNC_RSP", "CMP_RSP_MB", "CMP_RSP_SB",
    "CMP_RSP_MB_BLK", "CMP_RSP_SB_BLK", "FC_NOP",
)
FTYPE_SECTORS = {"UNC_REQ": TlUncReq, "CMP_REQ": TlCmpReq, "UNC_RSP": TlUncRsp}      # the others take one sector
SECTOR_BINS = tuple(str(s) for s in range(HF_SECTORS))
ILLEGAL_START = {(n, str(s)) for n, f in FTYPE_SECTORS.items() for s in range(HF_SECTORS)
                 if s not in LEGAL_START_SECTORS[f.SECTORS]}
# what shares a control HF; a hit on an address that a request of the same HF loaded (5.5); what a control HF beside a
# swapped data HF holds (5.1.1; items only without AuthTags)
MIX_BINS = ("req", "rsp", "fc", "req_rsp", "req_fc", "rsp_fc", "req_rsp_fc", "cload_then_hit")
SWAP_BINS = ("items", "fc", "nop")
MSG_BINS = ("NOP", "INIT_CREDIT_DONE", "DATA_POISONED")
INIT_BINS = ("dedicated_data", "shared_data")
CACHE_BINS = ("hit_cmp", "miss_unc_cload", "unc_noload")
WAY_BINS = ("0", "1", "2", "3")
FC_CLS_BINS = tuple(CREDIT_CLASSES)
FC_VC_BINS = ("pool", "vc0", "vc1", "vc2", "vc3")
SHAPE_BINS = ("ctrl_nop", "ctrl_data", "data_ctrl_swap", "data_data", "msg_msg", "msg_nop", "ctrl_auth")
ITEM_CNT_BINS = ("0", "1", "2", "3", "4", "5+")
# Each 64 B UPLI data beat is 2 data HFs (+1 optional BE HF), so 1 data HF is impossible
DATA_HF_BINS = ("0", "2", "3-4", "5+")

SEC_MODE_BINS = ("plain", "auth_active")
SEC_SLOTS_BINS = ("1", "2", "3", "4")
SEC_KD_REQ_BINS = ("REQ", "RDRSP", "WRRSP")
SEC_KD_RSP_BINS = ("REQ_WR", "RDRSP_RD", "WRRSP_WR")
SEC_SWAP_BINS = ("key0", "key1")


def _ftype_name(f) -> str:
    if isinstance(f, TlUncReq):
        return "UNC_REQ"
    if isinstance(f, TlCmpReq):
        return "CMP_REQ"
    if isinstance(f, TlUncRsp):
        return "UNC_RSP"
    if isinstance(f, TlCmpRspMb):
        return "CMP_RSP_MB"
    if isinstance(f, TlCmpRspSb):
        return "CMP_RSP_SB"
    if isinstance(f, TlCmpRspMbBlk):
        return "CMP_RSP_MB_BLK"
    if isinstance(f, TlCmpRspSbBlk):
        return "CMP_RSP_SB_BLK"
    if isinstance(f, TlFcNop):
        return "FC_NOP"
    return "OTHER"


class TlCoverage(LayerCoverage):
    """Spec-driven TL + UALinkSec wire coverage sampled by TlFlitChecker."""

    LAYER = "tl"
    GROUP_SPEC = GROUP_SPEC

    def __init__(self, prefix: str):
        super().__init__(prefix)
        self.point("tl", "ftype", FTYPE_BINS)
        self.cross("tl", "ftype_x_sector", FTYPE_BINS, SECTOR_BINS, ignore=ILLEGAL_START)
        self.point("tl", "ctrl_mix", MIX_BINS)
        self.point("tl", "beside_swap", SWAP_BINS)
        self.point("tl", "msg", MSG_BINS)
        self.point("tl", "init_mode", INIT_BINS)
        self.point("tl", "cache", CACHE_BINS)
        self.point("tl", "cway", WAY_BINS)
        self.point("tl", "fc_class", FC_CLS_BINS)
        self.point("tl", "fc_vc", FC_VC_BINS)
        self.cross("tl", "fc_class_x_vc", FC_CLS_BINS, FC_VC_BINS)
        self.point("tl", "flit_shape", SHAPE_BINS)
        self.point("tl", "items_per_ctrl", ITEM_CNT_BINS)
        self.point("tl", "data_hfs", DATA_HF_BINS)

        self.point("sec", "mode", SEC_MODE_BINS)
        self.point("sec", "auth_slots", SEC_SLOTS_BINS)
        self.point("sec", "keyderive_req", SEC_KD_REQ_BINS)
        self.point("sec", "keyderive_rsp", SEC_KD_RSP_BINS)
        self.point("sec", "swap_sel", SEC_SWAP_BINS)

        self._seen_rsp_data_fc = False
        self._seen_req_data_fc = False

    def sample_flit(self, raw: int, m: int, prev_pending: int, auth: bool, new_ctrl):
        m0, m1 = bool(m & 1), bool((m >> 1) & 1)
        lo, hi = raw & ((1 << 256) - 1), raw >> 256
        if prev_pending > 1:
            self.hit("tl", "flit_shape", "data_data")
        elif prev_pending == 1:
            self.hit("tl", "flit_shape", "data_ctrl_swap")
            if new_ctrl is not None:
                self.hit("tl", "beside_swap", "items" if new_ctrl.items() else "fc" if new_ctrl.slots else "nop")
        elif m0:
            self.hit("tl", "flit_shape", "msg_nop" if (hi == 0 and not m1) else "msg_msg")
        elif new_ctrl is not None and auth and new_ctrl.items():
            self.hit("tl", "flit_shape", "ctrl_auth")
        elif hi == 0 and not m1:
            self.hit("tl", "flit_shape", "ctrl_nop")
        else:
            self.hit("tl", "flit_shape", "ctrl_data")

        if m0 or m1:
            for half, is_m in ((lo, m0), (hi, m1)):
                if is_m and (half & 0xFF) == int(TlMsg.DATA_POISONED):
                    self.hit("tl", "msg", "DATA_POISONED")

    def sample_ctrl(self, ctrl, auth: bool):
        items = ctrl.items()
        n = len(items)
        self.hit("tl", "items_per_ctrl", "5+" if n >= 5 else str(n))
        self.hit("sec", "mode", "auth_active" if auth else "plain")
        if auth and 1 <= n <= 4:
            self.hit("sec", "auth_slots", str(n))
        mix = [k for k, on in (("req", any(isinstance(s.field, (TlUncReq, TlCmpReq)) for s in items)),
                               ("rsp", any(not isinstance(s.field, (TlUncReq, TlCmpReq)) for s in items)),
                               ("fc", len(ctrl.slots) > n)) if on]
        self.hit("tl", "ctrl_mix", "_".join(mix))
        data_hfs = 0
        loaded = set()
        for s in ctrl.ordered():
            f = s.field
            self.hit("tl", "ftype", _ftype_name(f))
            self.hit_cross("tl", "ftype_x_sector", _ftype_name(f), str(s.sector))
            if isinstance(f, TlUncReq) and f.cload:
                loaded.add((f.dstaccid, f.cway))
            elif isinstance(f, TlCmpReq) and (f.dstaccid, f.cway) in loaded:
                self.hit("tl", "ctrl_mix", "cload_then_hit")
            if isinstance(f, TlUncReq):
                self.hit("tl", "cache", "miss_unc_cload" if f.cload else "unc_noload")
                if f.cload:
                    self.hit("tl", "cway", str(f.cway))
            elif isinstance(f, TlCmpReq):
                self.hit("tl", "cache", "hit_cmp")
                self.hit("tl", "cway", str(f.cway))
            if isinstance(f, (TlUncReq, TlCmpReq)):
                data_hfs += TlReq.data_hf_count(f)
            elif isinstance(f, (TlUncRsp, TlCmpRspMb, TlCmpRspSb, TlCmpRspMbBlk, TlCmpRspSbBlk)):
                data_hfs += TlRsp.data_hf_count(f)
        if data_hfs == 0:
            self.hit("tl", "data_hfs", "0")
        elif data_hfs == 2:
            self.hit("tl", "data_hfs", "2")
        elif data_hfs <= 4:
            self.hit("tl", "data_hfs", "3-4")
        else:
            self.hit("tl", "data_hfs", "5+")

    def sample_msg(self, mtype: int, payload: int = 0):
        if mtype == int(TlMsg.NOP):
            self.hit("tl", "msg", "NOP")
        elif mtype == int(TlMsg.INIT_CREDIT_DONE):
            self.hit("tl", "msg", "INIT_CREDIT_DONE")
            shared = bool(payload & 1) or (self._seen_req_data_fc and not self._seen_rsp_data_fc)
            self.hit("tl", "init_mode", "shared_data" if shared else "dedicated_data")
        elif mtype == int(TlMsg.DATA_POISONED):
            self.hit("tl", "msg", "DATA_POISONED")

    def sample_fc(self, cr):
        vc_name = "pool" if cr.vc == POOL else f"vc{cr.vc}"
        self.hit("tl", "fc_class", cr.cls)
        self.hit("tl", "fc_vc", vc_name)
        self.hit_cross("tl", "fc_class_x_vc", cr.cls, vc_name)
        if cr.cls == "req_data":
            self._seen_req_data_fc = True
        elif cr.cls == "rsp_data":
            self._seen_rsp_data_fc = True

    def sample_sec_req(self, r):
        if r.tag >= SEC_TAG_BASE:
            md_map = {KEYROLL_REQ: "REQ", KEYROLL_RDRSP: "RDRSP", KEYROLL_WRRSP: "WRRSP"}
            if r.metadata in md_map:
                self.hit("sec", "keyderive_req", md_map[r.metadata])
            self.hit("sec", "swap_sel", "key1" if (r.attr & 1) else "key0")

    def sample_sec_rsp(self, r):
        if r.tag >= SEC_TAG_BASE and not (not r.is_read and r.status == int(WrrspStatus.ISOLATE)):
            typ = tag_type(r.tag)
            if typ == KEYROLL_REQ and not r.is_read:
                self.hit("sec", "keyderive_rsp", "REQ_WR")
            elif typ == KEYROLL_RDRSP and r.is_read:
                self.hit("sec", "keyderive_rsp", "RDRSP_RD")
            elif typ == KEYROLL_WRRSP and not r.is_read:
                self.hit("sec", "keyderive_rsp", "WRRSP_WR")
