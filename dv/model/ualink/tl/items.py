"""TL-level requests and responses and their mapping to TL control fields (spec 5.1, 5.9).

A TlReq / TlRsp is what one control-HF field carries, together with the data
half-flits that field implies. Conversion to the wire is in to_*_field / data_hfs;
the inverse is in from_field. Address-cache handling for compressed requests lives
in the packer/decoder; here the caller passes the cached upper address bits.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .._gen import (
    CMP_CMD_TO_REQ_CMD,
    REQ_CMD_INFO,
    REQ_CMD_TO_CMP_CMD,
    REQ_CMD_VDC_RANGES,
    ReqCmd,
    RspTypeInfo,
    TlCmpReq,
    TlCmpRspMb,
    TlCmpRspMbBlk,
    TlCmpRspSb,
    TlCmpRspSbBlk,
    TlUncReq,
    TlUncRsp,
)
from ..bits import BitStruct
from .halfflit import DataHF, ProtocolError

BEAT_BITS = 512
HALF = (1 << 256) - 1
ADDR_HI_SHIFT = 20            # address caches hold ReqAddr[56:20] (Table 5-29 CLOAD)

# Commands whose data HFs are followed by a byte-enable HF (5.1.1).
# WriteFull variants and UPLI Write Messages carry no byte enables.
_BE_CMDS = {ReqCmd.WRITE, ReqCmd.WRITE_MULTICAST}


def cmd_info(cmd: int) -> tuple[str, str]:
    """(data kind: none|write|atomic, response channel: read|write|either) per Table 2-12."""
    if cmd in REQ_CMD_INFO:
        return REQ_CMD_INFO[cmd]
    for _name, lo, hi, data, rsp in REQ_CMD_VDC_RANGES:
        if lo <= cmd <= hi:
            return data, rsp
    raise ProtocolError(f"reserved ReqCmd {cmd:#04x}")


def is_vdc(cmd: int) -> bool:
    return cmd not in REQ_CMD_INFO


def has_byte_enables(cmd: int) -> bool:
    data, _ = cmd_info(cmd)
    if data == "atomic":
        return True
    return cmd in _BE_CMDS or (is_vdc(cmd) and data == "write")


def split_beat(beat: int) -> tuple[int, int]:
    """64-byte beat -> (first 32 bytes, second 32 bytes)."""
    return beat & HALF, beat >> 256


# ============================================================================= requests
@dataclass
class TlReq:
    cmd: int
    tag: int
    addr: int = 0             # ReqAddr, byte address (57 bits, [1:0] == 0)
    len: int = 0              # ReqLen: (number of doublewords) - 1
    attr: int = 0
    metadata: int = 0
    asi: int = 0
    vc: int = 0
    pool: int = 1             # TL credit used: 1 = pool, 0 = VC  (not the UPLI ReqPool)
    src: int = 0
    dst: int = 0
    numbeats: int = 0         # ReqNumBeats: data beats - 1 (only meaningful when the cmd has data)
    data: list[int] = field(default_factory=list)     # 64-byte beats
    byte_en: int = 0          # 256-bit byte-enable map of the 256-byte block (only if has_byte_enables)
    poison: list[bool] = field(default_factory=list)  # per beat
    auth_tag: int = 0

    # ---- derived properties
    @property
    def data_kind(self) -> str:
        return cmd_info(self.cmd)[0]

    @property
    def beats(self) -> int:
        return 0 if self.data_kind == "none" else self.numbeats + 1

    @property
    def nbytes(self) -> int:
        return (self.len + 1) * 4

    def check(self) -> None:
        if self.addr & 3:
            raise ValueError("ReqAddr[1:0] must be 0")
        if self.beats != len(self.data):
            raise ValueError(f"{self.beats} beats expected, {len(self.data)} given")
        if self.poison and len(self.poison) != len(self.data):
            raise ValueError("poison list length must match data beats")
        if self.data_kind == "none" and self.numbeats and not is_vdc(self.cmd):
            raise ValueError("ReqNumBeats must be 0 for predefined read commands (Table 2-2)")

    def compressible(self) -> bool:
        """Table 5-32, apart from the address-cache hit."""
        if self.cmd not in REQ_CMD_TO_CMP_CMD:
            return False
        is_read = self.data_kind == "none"
        if self.attr != (0xFF if is_read else 0x00):
            return False
        if self.nbytes not in (64, 128, 192, 256):
            return False
        if self.addr % 64 or (self.addr % 256) + self.nbytes > 256:
            return False
        if self.metadata >> 3:
            return False
        if not is_read and self.numbeats != self.nbytes // 64 - 1:
            return False
        return True

    # ---- wire mapping
    def to_unc_field(self, cload: int = 0, cway: int = 0) -> TlUncReq:
        return TlUncReq(cmd=self.cmd, vchan=self.vc, asi=self.asi, tag=self.tag, pool=self.pool,
                        attr=self.attr, len=self.len, metadata=self.metadata, addr=self.addr >> 2,
                        srcaccid=self.src, dstaccid=self.dst, cload=cload, cway=cway,
                        numbeats=self.numbeats)

    def to_cmp_field(self, cway: int) -> TlCmpReq:
        if not self.compressible():
            raise ProtocolError("request is not compressible (Table 5-32)")
        return TlCmpReq(cmd=REQ_CMD_TO_CMP_CMD[self.cmd], vchan=self.vc, asi=self.asi, tag=self.tag,
                        pool=self.pool, len=self.nbytes // 64 - 1, metadata=self.metadata,
                        addr=(self.addr >> 6) & 0x3FFF, srcaccid=self.src, dstaccid=self.dst, cway=cway)

    def data_hfs(self) -> list[DataHF]:
        self.check()
        atomic = self.data_kind == "atomic"
        out: list[DataHF] = []
        for b, beat in enumerate(self.data):
            lo, hi = split_beat(beat)
            bad = bool(self.poison and self.poison[b])
            k0, k1 = (f"OP{2 * b}", f"OP{2 * b + 1}") if atomic else (f"D{2 * b}", f"D{2 * b + 1}")
            out += [DataHF(k0, lo, bad), DataHF(k1, hi, bad)]
        if has_byte_enables(self.cmd):
            out.append(DataHF("BE", self.byte_en))
        return out

    @staticmethod
    def data_hf_count(f: BitStruct) -> int:
        """How many data HFs follow a request field, from the field alone (Rx side)."""
        if isinstance(f, TlUncReq):
            cmd, beats = f.cmd, f.numbeats + 1
        else:
            cmd, beats = CMP_CMD_TO_REQ_CMD[f.cmd], f.len + 1
        if cmd_info(cmd)[0] == "none":
            return 0
        return 2 * beats + (1 if has_byte_enables(cmd) else 0)

    @classmethod
    def from_field(cls, f: BitStruct, data: list[DataHF], addr_hi: int | None = None) -> TlReq:
        if isinstance(f, TlUncReq):
            r = cls(cmd=f.cmd, tag=f.tag, addr=f.addr << 2, len=f.len, attr=f.attr, metadata=f.metadata,
                    asi=f.asi, vc=f.vchan, pool=f.pool, src=f.srcaccid, dst=f.dstaccid, numbeats=f.numbeats)
        elif isinstance(f, TlCmpReq):
            if addr_hi is None:
                raise ProtocolError("compressed request needs the cached upper address bits")
            cmd = CMP_CMD_TO_REQ_CMD[f.cmd]
            is_read = cmd_info(cmd)[0] == "none"
            r = cls(cmd=cmd, tag=f.tag, addr=(addr_hi << ADDR_HI_SHIFT) | (f.addr << 6),
                    len=16 * (f.len + 1) - 1, attr=0xFF if is_read else 0x00, metadata=f.metadata,
                    asi=f.asi, vc=f.vchan, pool=f.pool, src=f.srcaccid, dst=f.dstaccid,
                    numbeats=0 if is_read else f.len)
        else:
            raise TypeError(f"not a request field: {type(f).__name__}")
        r._attach_data(data)
        return r

    def _attach_data(self, data: list[DataHF]) -> None:
        nbe = 1 if has_byte_enables(self.cmd) else 0
        if len(data) != 2 * self.beats + nbe:
            raise ProtocolError("wrong number of data half-flits for request")
        self.data, self.poison = _beats_from_hfs(data[: 2 * self.beats])
        if nbe:
            if data[-1].poisoned:
                raise ProtocolError("byte enables may not be poisoned (5.3)")
            self.byte_en = data[-1].value


# ============================================================================= responses
@dataclass
class TlRsp:
    is_read: bool
    tag: int
    status: int = 0
    vc: int = 0
    pool: int = 1                 # TL credit used: 1 = pool, 0 = VC
    src: int = 0                  # debug only; dropped by compressed responses
    dst: int = 0
    rsptype: int = RspTypeInfo.UNICAST
    numbeats: int = 0             # multi-beat read: beats - 1
    single: bool = False          # single-beat-mode read response (one beat at `offset`)
    offset: int = 0
    last: int = 1
    data: list[int] = field(default_factory=list)
    poison: list[bool] = field(default_factory=list)
    auth_tag: int = 0

    @property
    def beats(self) -> int:
        if not self.is_read:
            return 0
        return 1 if self.single else self.numbeats + 1

    def canonical(self) -> TlRsp:
        """A single-beat response at offset 0 with LAST is the same thing as a 1-beat multi-beat one."""
        if self.single and self.offset == 0 and self.last == 1:
            self.single = False
            self.numbeats = 0
        if not self.is_read:
            self.last = 0
        return self

    def check(self) -> None:
        if self.beats != len(self.data):
            raise ValueError(f"{self.beats} beats expected, {len(self.data)} given")
        if self.rsptype == 1:
            raise ValueError("RspTypeInfo b'01' is reserved")

    def compressible(self) -> bool:
        return self.status == 0      # Tables 5-36 / 5-39

    def to_unc_field(self) -> TlUncRsp:
        read = self.is_read
        return TlUncRsp(vchan=self.vc, tag=self.tag, pool=self.pool,
                        len=self.numbeats if read and not self.single else 0,
                        offset=self.offset if read and self.single else 0,
                        status=self.status, rd_wr=int(read), last=self.last if read else 0,
                        srcaccid=self.src, dstaccid=self.dst, rsptype=self.rsptype)

    def to_cmp_field(self) -> BitStruct:
        if not self.compressible():
            raise ProtocolError("only OKAY responses can be compressed")
        common = dict(vchan=self.vc, tag=self.tag, pool=self.pool, dstaccid=self.dst)
        block = self.rsptype == RspTypeInfo.BLOCK
        inc = int(self.rsptype == RspTypeInfo.COLLECTIVE)
        if self.is_read and self.single:
            if block:
                return TlCmpRspSbBlk(offset=self.offset, last=self.last, **common)
            return TlCmpRspSb(offset=self.offset, last=self.last, inc=inc, **common)
        ln = self.numbeats if self.is_read else 0
        if block:
            return TlCmpRspMbBlk(len=ln, rd_wr=int(self.is_read), **common)
        return TlCmpRspMb(len=ln, rd_wr=int(self.is_read), inc=inc, **common)

    def data_hfs(self) -> list[DataHF]:
        self.check()
        out: list[DataHF] = []
        for b, beat in enumerate(self.data):
            lo, hi = split_beat(beat)
            bad = bool(self.poison and self.poison[b])
            out += [DataHF(f"D{2 * b}", lo, bad), DataHF(f"D{2 * b + 1}", hi, bad)]
        return out

    @staticmethod
    def data_hf_count(f: BitStruct) -> int:
        if isinstance(f, (TlCmpRspSb, TlCmpRspSbBlk)):
            return 2
        if isinstance(f, TlUncRsp):
            return 2 * (f.len + 1) if f.rd_wr else 0
        return 2 * (f.len + 1) if f.rd_wr else 0      # TlCmpRspMb / TlCmpRspMbBlk

    @classmethod
    def from_field(cls, f: BitStruct, data: list[DataHF]) -> TlRsp:
        if isinstance(f, TlUncRsp):
            read = bool(f.rd_wr)
            r = cls(is_read=read, tag=f.tag, status=f.status, vc=f.vchan, pool=f.pool, src=f.srcaccid,
                    dst=f.dstaccid, rsptype=f.rsptype, numbeats=f.len, last=f.last, offset=f.offset,
                    single=read and (f.offset != 0 or f.last == 0))
            if r.single:
                r.numbeats = 0
        elif isinstance(f, (TlCmpRspSb, TlCmpRspSbBlk)):
            blk = isinstance(f, TlCmpRspSbBlk)
            r = cls(is_read=True, tag=f.tag, vc=f.vchan, pool=f.pool, dst=f.dstaccid, single=True,
                    offset=f.offset, last=f.last, rsptype=_rsptype(blk, 0 if blk else f.inc))
        elif isinstance(f, (TlCmpRspMb, TlCmpRspMbBlk)):
            blk = isinstance(f, TlCmpRspMbBlk)
            r = cls(is_read=bool(f.rd_wr), tag=f.tag, vc=f.vchan, pool=f.pool, dst=f.dstaccid,
                    numbeats=f.len if f.rd_wr else 0, rsptype=_rsptype(blk, 0 if blk else f.inc))
        else:
            raise TypeError(f"not a response field: {type(f).__name__}")
        r.canonical()
        if len(data) != 2 * r.beats:
            raise ProtocolError("wrong number of data half-flits for response")
        r.data, r.poison = _beats_from_hfs(data)
        return r


def _rsptype(block: bool, inc: int) -> int:
    if block:
        return RspTypeInfo.BLOCK
    return RspTypeInfo.COLLECTIVE if inc else RspTypeInfo.UNICAST


def _beats_from_hfs(hfs: list[DataHF]) -> tuple[list[int], list[bool]]:
    beats, poison = [], []
    for i in range(0, len(hfs), 2):
        a, b = hfs[i], hfs[i + 1]
        if a.poisoned != b.poisoned:
            raise ProtocolError("both half-flits of a 64-byte beat must be poisoned together (5.3)")
        beats.append(0 if a.poisoned else a.value | (b.value << 256))
        poison.append(a.poisoned)
    return beats, (poison if any(poison) else [])
