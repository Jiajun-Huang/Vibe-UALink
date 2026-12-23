"""In-Network Collectives (INC) & Block Collectives functional coverage (CS chapter 6)."""
from __future__ import annotations

from ualink._gen import RdrspStatus, ReqCmd
from ualink.inc.block import (
    ALL_REDUCE,
    BROADCAST,
    CTYPES,
    REDUCE,
    VENDOR_ALLGATHER,
    VENDOR_GATHER,
    VENDOR_REDUCE_SCATTER,
    VENDOR_SCATTER,
    ControlBlock,
    decode_invoke_status,
)
from ualink.inc.reduce import STATUS_OKAY, STATUS_TARGET_ABORT, decode_ropdt

STATUS_INC_MIXED = int(RdrspStatus.INC_MIXED)

from ..covbase import LayerCoverage

GROUP_SPEC = {
    "inc": "6.2, 6.4-6.6, 8.6, Tables 6-1 to 6-3",
    "bc": "6.3, 8.6, Tables 6-6 to 6-8",
}

SEC_MODE_BINS = ("plain", "sec_active")

INC_CMD_BINS = ("READ_REDUCE", "WRITE_MULTICAST", "WRITE_FULL_MULTICAST", "ATOMIC_NR_MULTICAST")
INC_OUTCOME_BINS = ("ok", "refused_ta")
INC_ROP_BINS = ("imin", "imax", "iadd", "bitwise", "fadd", "fadd_widening", "fminmax")
INC_RMODE_BINS = ("rne", "rna", "rtz", "rtp", "rtn", "sr")
INC_ST_BINS = ("OKAY", "INC_MIXED", "TARGET_ABORT", "other_err")
INC_DE_BINS = ("clean", "poisoned")

BC_CMD_BINS = ("BLOCK_COLL_ALLOCATE", "BLOCK_COLL_DEALLOCATE", "BLOCK_COLL_INVOKE")
BC_ACCESS_BINS = ("BLOCK_READ", "BLOCK_WRITE_FULL")
BC_CTYPE_BINS = (
    "BROADCAST", "REDUCE", "ALL_REDUCE",
    "BROADCAST_STRIDED", "REDUCE_STRIDED", "ALL_REDUCE_STRIDED",
    "VENDOR_SCATTER", "VENDOR_GATHER", "VENDOR_ALLGATHER", "VENDOR_REDUCE_SCATTER",
    "VENDOR_SCATTER_STRIDED", "VENDOR_GATHER_STRIDED", "VENDOR_ALLGATHER_STRIDED", "VENDOR_REDUCE_SCATTER_STRIDED",
)
BC_STATUS_BINS = ("alloc_ok", "alloc_err", "invoke_ok", "invoke_err", "invoke_terminated")

_RMODE_NAME = {0: "rne", 1: "rna", 2: "rtz", 3: "rtp", 4: "rtn", 7: "sr"}
_KIND_NAME = {
    BROADCAST: "BROADCAST",
    REDUCE: "REDUCE",
    ALL_REDUCE: "ALL_REDUCE",
    VENDOR_SCATTER: "VENDOR_SCATTER",
    VENDOR_GATHER: "VENDOR_GATHER",
    VENDOR_ALLGATHER: "VENDOR_ALLGATHER",
    VENDOR_REDUCE_SCATTER: "VENDOR_REDUCE_SCATTER",
}


class CollCoverage(LayerCoverage):
    """Spec-driven INC Primitives and Block Collectives coverage sampled by CollChecker."""

    LAYER = "coll"
    GROUP_SPEC = GROUP_SPEC

    def __init__(self, prefix: str = "sw", sec: bool = False):
        super().__init__(prefix)
        self.sec = bool(sec)
        self.point("inc", "cmd", INC_CMD_BINS)
        self.point("inc", "outcome", INC_OUTCOME_BINS)
        self.point("inc", "rop_group", INC_ROP_BINS)
        self.point("inc", "rmode", INC_RMODE_BINS)
        self.point("inc", "rsp_status", INC_ST_BINS)
        self.point("inc", "data_err", INC_DE_BINS)
        self.point("inc", "sec_mode", SEC_MODE_BINS)

        self.point("bc", "cmd", BC_CMD_BINS)
        self.point("bc", "access_cmd", BC_ACCESS_BINS)
        self.point("bc", "ctype", BC_CTYPE_BINS)
        self.point("bc", "status_kind", BC_STATUS_BINS)
        self.point("bc", "sec_mode", SEC_MODE_BINS)

    def sample_inc_rsp(self, cmd: int, kind: str, src_field: int, status: int, has_de: bool):
        cname = ReqCmd(int(cmd)).name
        self.hit("inc", "cmd", cname)
        self.hit("inc", "sec_mode", "sec_active" if self.sec else "plain")
        self.hit("inc", "outcome", "refused_ta" if kind in ("ta_rd", "ta_wr") else "ok")
        if status == STATUS_OKAY:
            self.hit("inc", "rsp_status", "OKAY")
        elif status == STATUS_INC_MIXED:
            self.hit("inc", "rsp_status", "INC_MIXED")
        elif status == STATUS_TARGET_ABORT:
            self.hit("inc", "rsp_status", "TARGET_ABORT")
        else:
            self.hit("inc", "rsp_status", "other_err")
        if kind == "rr":
            self.hit("inc", "data_err", "poisoned" if has_de else "clean")
            code = src_field & 0x7F
            rm = (src_field >> 7) & 7
            op = decode_ropdt(code)
            if op is not None:
                if op.kind == "fadd":
                    self.hit("inc", "rop_group", "fadd_widening" if op.osz > op.isz else "fadd")
                elif op.kind in ("and", "or", "xor"):
                    self.hit("inc", "rop_group", "bitwise")
                elif op.kind in INC_ROP_BINS:
                    self.hit("inc", "rop_group", op.kind)
            if rm in _RMODE_NAME:
                self.hit("inc", "rmode", _RMODE_NAME[rm])

    def sample_bc_req(self, cmd: int, cb_data: bytes | None = None):
        cname = ReqCmd(int(cmd)).name
        self.hit("bc", "cmd", cname)
        self.hit("bc", "sec_mode", "sec_active" if self.sec else "plain")
        if int(cmd) == int(ReqCmd.BLOCK_COLL_INVOKE) and cb_data is not None and len(cb_data) >= 64:
            cb = ControlBlock.unpack(cb_data)
            if cb.ctype in CTYPES:
                k, strided = CTYPES[cb.ctype]
                self.hit("bc", "ctype", _KIND_NAME[k] + ("_STRIDED" if strided else ""))

    def sample_block_access(self, cmd: int):
        cname = ReqCmd(int(cmd)).name
        self.hit("bc", "access_cmd", cname)

    def sample_bc_status(self, data: bytes):
        if len(data) < 16:
            return
        # Allocate/Deallocate status byte has bit 7 = Valid in byte 0, Invoke status has V0/V1 in byte 15
        if data[0] & 0x80 and data[15] == 0:
            code = data[0] & 0x7F
            self.hit("bc", "status_kind", "alloc_ok" if code == 0 else "alloc_err")
        else:
            st = decode_invoke_status(data[:16])
            if st["istatus"] == 3:
                self.hit("bc", "status_kind", "invoke_terminated")
            elif st["v0"] == 1 and st["v1"] == 0 and st["istatus"] == 0:
                self.hit("bc", "status_kind", "invoke_ok")
            else:
                self.hit("bc", "status_kind", "invoke_err")
