"""Generated file, do not edit. Source: spec/yaml/*.yaml, generator: scripts/gen_fields.py"""
# ruff: noqa
from enum import IntEnum

from .bits import BitStruct

SECTOR_BITS = 32
HALF_FLIT_BITS = 256
FLIT_BITS = 512
UPLI_PORTS = 4
LEGAL_START_SECTORS = {4: [0, 4], 2: [0, 2, 4, 6], 1: [0, 1, 2, 3, 4, 5, 6, 7]}


class ReqCmd(IntEnum):
    """Table 2-12"""
    READ = 0x3
    READ_REDUCE = 0x4
    BLOCK_READ = 0x5
    BLOCK_COLL_INVOKE = 0x20
    BLOCK_COLL_ALLOCATE = 0x21
    BLOCK_COLL_DEALLOCATE = 0x22
    BLOCK_WRITE_FULL = 0x23
    WRITE_MULTICAST = 0x26
    WRITE_FULL_MULTICAST = 0x27
    WRITE = 0x28
    WRITE_FULL = 0x29
    UPLI_WRITE_MSG = 0x2a
    ATOMIC_R = 0x30
    ATOMIC_NR = 0x32
    ATOMIC_NR_MULTICAST = 0x33


class CmpCmd(IntEnum):
    """Table 5-33"""
    READ = 0x0
    READ_REDUCE = 0x1
    BLOCK_READ = 0x2
    WRITE_MULTICAST = 0x3
    WRITE = 0x4
    WRITE_FULL_MULTICAST = 0x5
    WRITE_FULL = 0x6
    BLOCK_WRITE_FULL = 0x7


class RdrspStatus(IntEnum):
    """Table 2-16"""
    OKAY = 0x0
    TARGET_ABORT = 0x2
    DECODE_ERROR = 0x3
    PROT_VIOLATION = 0x6
    CMPTO = 0x8
    INC_MIXED = 0xe


class WrrspStatus(IntEnum):
    """Table 2-19"""
    OKAY = 0x0
    TARGET_ABORT = 0x2
    DECODE_ERROR = 0x3
    PROT_VIOLATION = 0x6
    CMPTO = 0x8
    INC_MIXED = 0xe
    ISOLATE = 0xf


class RspTypeInfo(IntEnum):
    """Table 2-15 RdRspTypeInfo / Table 2-18 WrRspTypeInfo"""
    UNICAST = 0x0
    COLLECTIVE = 0x2
    BLOCK = 0x3


class WriteMsgType(IntEnum):
    """Table 2-13"""
    NOP = 0x0
    KEYROLL_REQ_CHANNEL = 0x1
    KEYROLL_RDRSP_CHANNEL = 0x2
    KEYROLL_WRRSP_CHANNEL = 0x3


class RoundMode(IntEnum):
    """Table 2-6"""
    RNE = 0x0
    RNA = 0x1
    RZ = 0x2
    RU = 0x3
    RD = 0x4
    SR = 0x7


class AtomicOpsize(IntEnum):
    """Table 2-11"""
    B32 = 0x0
    B64 = 0x1
    B16 = 0x2
    B8 = 0x3


class Ftype(IntEnum):
    FC_NOP = 0x0
    UNC_REQ = 0x1
    UNC_RSP = 0x2
    CMP_REQ = 0x3
    CMP_RSP_SB = 0x4
    CMP_RSP_MB = 0x5
    CMP_RSP_SB_BLK = 0x6
    CMP_RSP_MB_BLK = 0x7


class TlMsg(IntEnum):
    NOP = 0x00
    INIT_CREDIT_DONE = 0x01
    DATA_POISONED = 0x20


# ReqCmd -> (data kind, response channel), Table 2-12
REQ_CMD_INFO = {
    0x03: ('none', 'read'),
    0x04: ('none', 'read'),
    0x05: ('none', 'read'),
    0x20: ('write', 'write'),
    0x21: ('write', 'write'),
    0x22: ('write', 'write'),
    0x23: ('write', 'write'),
    0x26: ('write', 'write'),
    0x27: ('write', 'write'),
    0x28: ('write', 'write'),
    0x29: ('write', 'write'),
    0x2a: ('write', 'either'),
    0x30: ('atomic', 'read'),
    0x32: ('atomic', 'write'),
    0x33: ('atomic', 'write'),
}
REQ_CMD_VDC_RANGES = [('VDC_READ', 8, 15, 'none', 'read'), ('VDC_WRITE', 44, 47, 'write', 'write'), ('VDC_ATOMIC', 60, 63, 'atomic', 'either')]
# commands whose data half-flits are followed by a byte-enable half-flit (5.1.1)
REQ_CMD_HAS_BE = frozenset({0x26, 0x28, 0x2c, 0x2d, 0x2e, 0x2f, 0x30, 0x32, 0x33, 0x3c, 0x3d, 0x3e, 0x3f})
# compressed command <-> ReqCmd, Table 5-33
CMP_CMD_TO_REQ_CMD = {0: ReqCmd.READ, 1: ReqCmd.READ_REDUCE, 2: ReqCmd.BLOCK_READ, 3: ReqCmd.WRITE_MULTICAST, 4: ReqCmd.WRITE, 5: ReqCmd.WRITE_FULL_MULTICAST, 6: ReqCmd.WRITE_FULL, 7: ReqCmd.BLOCK_WRITE_FULL}
REQ_CMD_TO_CMP_CMD = {v: k for k, v in CMP_CMD_TO_REQ_CMD.items()}


class TlFcNop(BitStruct):
    """Table 5-40: Flow Control / NOP field; all zeros = NOP"""
    FTYPE = 0x0
    SECTORS = 1
    WIDTH = 32
    LAYOUT = (
        ('ftype', 31, 28),
        ('req_cmd', 27, 22),
        ('rsp_cmd', 21, 16),
        ('req_data', 15, 8),
        ('rsp_data', 7, 0),
    )


class TlUncReq(BitStruct):
    """Table 5-29: Uncompressed Request"""
    FTYPE = 0x1
    SECTORS = 4
    WIDTH = 128
    LAYOUT = (
        ('ftype', 127, 124),
        ('cmd', 123, 118),
        ('vchan', 117, 116),
        ('asi', 115, 114),
        ('tag', 113, 103),
        ('pool', 102, 102),
        ('attr', 101, 94),
        ('len', 93, 88),
        ('metadata', 87, 80),
        ('addr', 79, 25),
        ('srcaccid', 24, 15),
        ('dstaccid', 14, 5),
        ('cload', 4, 4),
        ('cway', 3, 2),
        ('numbeats', 1, 0),
    )


class TlUncRsp(BitStruct):
    """Table 5-30: Uncompressed Response (Read or Write)"""
    FTYPE = 0x2
    SECTORS = 2
    WIDTH = 64
    LAYOUT = (
        ('ftype', 63, 60),
        ('vchan', 59, 58),
        ('tag', 57, 47),
        ('pool', 46, 46),
        ('len', 45, 44),
        ('offset', 43, 42),
        ('status', 41, 38),
        ('rd_wr', 37, 37),
        ('last', 36, 36),
        ('srcaccid', 35, 26),
        ('dstaccid', 25, 16),
        ('rsptype', 15, 14),
        ('spare', 13, 0),
    )


class TlCmpReq(BitStruct):
    """Table 5-31: Compressed Request (address hits Tx address cache)"""
    FTYPE = 0x3
    SECTORS = 2
    WIDTH = 64
    LAYOUT = (
        ('ftype', 63, 60),
        ('cmd', 59, 57),
        ('vchan', 56, 55),
        ('asi', 54, 53),
        ('tag', 52, 42),
        ('pool', 41, 41),
        ('len', 40, 39),
        ('metadata', 38, 36),
        ('addr', 35, 22),
        ('srcaccid', 21, 12),
        ('dstaccid', 11, 2),
        ('cway', 1, 0),
    )


class TlCmpRspSb(BitStruct):
    """Table 5-34: Compressed single-beat Read/AtomicR/ReadReduce response"""
    FTYPE = 0x4
    SECTORS = 1
    WIDTH = 32
    LAYOUT = (
        ('ftype', 31, 28),
        ('vchan', 27, 26),
        ('tag', 25, 15),
        ('pool', 14, 14),
        ('dstaccid', 13, 4),
        ('offset', 3, 2),
        ('last', 1, 1),
        ('inc', 0, 0),
    )


class TlCmpRspMb(BitStruct):
    """Table 5-37: Compressed Write or multi-beat Read response"""
    FTYPE = 0x5
    SECTORS = 1
    WIDTH = 32
    LAYOUT = (
        ('ftype', 31, 28),
        ('vchan', 27, 26),
        ('tag', 25, 15),
        ('pool', 14, 14),
        ('dstaccid', 13, 4),
        ('len', 3, 2),
        ('rd_wr', 1, 1),
        ('inc', 0, 0),
    )


class TlCmpRspSbBlk(BitStruct):
    """Table 5-35: Compressed single-beat BlockRead response (see notes: FTYPE 0x6 from the table header)"""
    FTYPE = 0x6
    SECTORS = 1
    WIDTH = 32
    LAYOUT = (
        ('ftype', 31, 28),
        ('vchan', 27, 26),
        ('tag', 25, 15),
        ('pool', 14, 14),
        ('dstaccid', 13, 4),
        ('offset', 3, 2),
        ('last', 1, 1),
        ('spare', 0, 0),
    )


class TlCmpRspMbBlk(BitStruct):
    """Table 5-38: Compressed BlockWriteFull or multi-beat BlockRead response"""
    FTYPE = 0x7
    SECTORS = 1
    WIDTH = 32
    LAYOUT = (
        ('ftype', 31, 28),
        ('vchan', 27, 26),
        ('tag', 25, 15),
        ('pool', 14, 14),
        ('dstaccid', 13, 4),
        ('len', 3, 2),
        ('rd_wr', 1, 1),
        ('spare', 0, 0),
    )


class FcCmd(BitStruct):
    WIDTH = 6
    LAYOUT = (
        ('t', 5, 5),
        ('vc', 4, 3),
        ('count', 2, 0),
    )


class FcData(BitStruct):
    WIDTH = 8
    LAYOUT = (
        ('t', 7, 7),
        ('vc', 6, 5),
        ('count', 4, 0),
    )


TL_FIELD_BY_FTYPE = {0x0: TlFcNop, 0x1: TlUncReq, 0x2: TlUncRsp, 0x3: TlCmpReq, 0x4: TlCmpRspSb, 0x5: TlCmpRspMb, 0x6: TlCmpRspSbBlk, 0x7: TlCmpRspMbBlk}


class UpliReq(BitStruct):
    """Table 2-2 payload (excluding Vld/parity)"""
    WIDTH = 189
    LAYOUT = (
        ('port_id', 188, 187),
        ('asi', 186, 185),
        ('auth_tag', 184, 121),
        ('src_phys_acc_id', 120, 111),
        ('dst_phys_acc_id', 110, 101),
        ('tag', 100, 90),
        ('num_beats', 89, 88),
        ('addr', 87, 31),
        ('cmd', 30, 25),
        ('len', 24, 19),
        ('attr', 18, 11),
        ('meta_data', 10, 3),
        ('vc', 2, 1),
        ('pool', 0, 0),
    )


class UpliRdrsp(BitStruct):
    """Table 2-15 payload (excluding Vld/parity)"""
    WIDTH = 624
    LAYOUT = (
        ('port_id', 623, 622),
        ('auth_tag', 621, 558),
        ('src_phys_acc_id', 557, 548),
        ('dst_phys_acc_id', 547, 538),
        ('tag', 537, 527),
        ('num_beats', 526, 525),
        ('data', 524, 13),
        ('status', 12, 9),
        ('offset', 8, 7),
        ('last', 6, 6),
        ('data_error', 5, 5),
        ('rsp_type', 4, 3),
        ('vc', 2, 1),
        ('pool', 0, 0),
    )


class UpliWrrsp(BitStruct):
    """Table 2-18 payload (excluding Vld/parity)"""
    WIDTH = 106
    LAYOUT = (
        ('port_id', 105, 104),
        ('auth_tag', 103, 40),
        ('src_phys_acc_id', 39, 30),
        ('dst_phys_acc_id', 29, 20),
        ('tag', 19, 9),
        ('status', 8, 5),
        ('rsp_type', 4, 3),
        ('vc', 2, 1),
        ('pool', 0, 0),
    )


class UpliOrigdata(BitStruct):
    """Table 2-21 payload (excluding Vld/parity)"""
    WIDTH = 585
    LAYOUT = (
        ('port_id', 584, 583),
        ('data', 582, 71),
        ('byte_en', 70, 7),
        ('offset', 6, 5),
        ('last', 4, 4),
        ('error', 3, 3),
        ('vc', 2, 1),
        ('pool', 0, 0),
    )
