"""Generated file, do not edit. Source: spec/yaml/*.yaml, generator: spec/scripts/gen_fields.py"""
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




# ---------------------------------------------------------------- DL flit (DL spec 2.3, Figure 2-4)
DL_FLIT_BYTES = 640
DL_SECTORS = 157
# (first sector, sectors, first sector of the second half) per segment
DL_SEGMENTS = ((0, 32, 16), (32, 32, 48), (64, 32, 80), (96, 31, 112), (127, 30, 143))
DL_SH_POS = (67, 195, 323, 451, 579)
DL_FH_POS = (624, 625, 626)
DL_CRC_POS = (636, 637, 638, 639)
# byte index of payload byte 4*sector + byte
DL_SB_POS = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63, 68, 69, 70, 71, 72, 73, 74, 75, 76, 77, 78, 79, 80, 81, 82, 83, 84, 85, 86, 87, 88, 89, 90, 91, 92, 93, 94, 95, 96, 97, 98, 99, 100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111, 112, 113, 114, 115, 116, 117, 118, 119, 120, 121, 122, 123, 124, 125, 126, 127, 64, 65, 66, 131, 132, 133, 134, 135, 136, 137, 138, 139, 140, 141, 142, 143, 144, 145, 146, 147, 148, 149, 150, 151, 152, 153, 154, 155, 156, 157, 158, 159, 160, 161, 162, 163, 164, 165, 166, 167, 168, 169, 170, 171, 172, 173, 174, 175, 176, 177, 178, 179, 180, 181, 182, 183, 184, 185, 186, 187, 188, 189, 190, 191, 128, 129, 130, 194, 196, 197, 198, 199, 200, 201, 202, 203, 204, 205, 206, 207, 208, 209, 210, 211, 212, 213, 214, 215, 216, 217, 218, 219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242, 243, 244, 245, 246, 247, 248, 249, 250, 251, 252, 253, 254, 255, 192, 193, 258, 259, 260, 261, 262, 263, 264, 265, 266, 267, 268, 269, 270, 271, 272, 273, 274, 275, 276, 277, 278, 279, 280, 281, 282, 283, 284, 285, 286, 287, 288, 289, 290, 291, 292, 293, 294, 295, 296, 297, 298, 299, 300, 301, 302, 303, 304, 305, 306, 307, 308, 309, 310, 311, 312, 313, 314, 315, 316, 317, 318, 319, 256, 257, 321, 322, 324, 325, 326, 327, 328, 329, 330, 331, 332, 333, 334, 335, 336, 337, 338, 339, 340, 341, 342, 343, 344, 345, 346, 347, 348, 349, 350, 351, 352, 353, 354, 355, 356, 357, 358, 359, 360, 361, 362, 363, 364, 365, 366, 367, 368, 369, 370, 371, 372, 373, 374, 375, 376, 377, 378, 379, 380, 381, 382, 383, 320, 385, 386, 387, 388, 389, 390, 391, 392, 393, 394, 395, 396, 397, 398, 399, 400, 401, 402, 403, 404, 405, 406, 407, 408, 409, 410, 411, 412, 413, 414, 415, 416, 417, 418, 419, 420, 421, 422, 423, 424, 425, 426, 427, 428, 429, 430, 431, 432, 433, 434, 435, 436, 437, 438, 439, 440, 441, 442, 443, 444, 445, 446, 447, 384, 448, 449, 450, 452, 453, 454, 455, 456, 457, 458, 459, 460, 461, 462, 463, 464, 465, 466, 467, 468, 469, 470, 471, 472, 473, 474, 475, 476, 477, 478, 479, 480, 481, 482, 483, 484, 485, 486, 487, 488, 489, 490, 491, 492, 493, 494, 495, 496, 497, 498, 499, 500, 501, 502, 503, 504, 505, 506, 507, 508, 509, 510, 511, 512, 513, 514, 515, 516, 517, 518, 519, 520, 521, 522, 523, 524, 525, 526, 527, 528, 529, 530, 531, 532, 533, 534, 535, 536, 537, 538, 539, 540, 541, 542, 543, 544, 545, 546, 547, 548, 549, 550, 551, 552, 553, 554, 555, 556, 557, 558, 559, 560, 561, 562, 563, 564, 565, 566, 567, 568, 569, 570, 571, 572, 573, 574, 575, 580, 581, 582, 583, 584, 585, 586, 587, 588, 589, 590, 591, 592, 593, 594, 595, 596, 597, 598, 599, 600, 601, 602, 603, 604, 605, 606, 607, 608, 609, 610, 611, 612, 613, 614, 615, 616, 617, 618, 619, 620, 621, 622, 623, 628, 629, 630, 631, 632, 633, 634, 635, 576, 577, 578, 627)
DL_SH_FIELDS = {'alt_sector': (0, 0), 'rsvd': (1, 1), 'msg0': (3, 2), 'flit0': (4, 4), 'msg1': (6, 5), 'flit1': (7, 7)}
DL_FH_EXPLICIT = {'op': (23, 21), 'payload': (20, 20), 'rsvd1': (19, 17), 'flit_seq': (16, 8), 'rsvd0': (7, 0)}
DL_FH_COMMAND = {'op': (23, 21), 'payload': (20, 20), 'ack_req_seq': (19, 11), 'flit_seq_lo': (10, 8), 'rsvd0': (7, 0)}
DL_MSG_FIELDS = {'compressed': (0, 0), 'rsvd1': (1, 1), 'mclass': (5, 2), 'mtype': (8, 6), 'ack': (12, 12), 'rate': (31, 16), 'id': (25, 16), 'dev_type': (30, 29), 'port': (27, 16), 'valid': (31, 31), 'priority': (15, 15), 'target': (19, 16), 'command': (23, 20), 'response': (27, 24), 'tx_ready': (28, 28)}


class DlOp(IntEnum):
    ORG = 0
    RPY = 1
    ACK = 2
    REQ = 3


class DlMclass(IntEnum):
    BASIC = 0b0000
    CONTROL = 0b1000
    UART = 0b0001


class DlMcmd(IntEnum):
    REQUEST = 0b0100
    ACK = 0b0110
    NACK = 0b0111
    PENDING = 0b1000


# message type name -> (mclass, mtype)
DL_MSG_TYPES = {'NOOP': (DlMclass.BASIC, 0b000), 'TX_READY': (DlMclass.BASIC, 0b001), 'TL_RATE': (DlMclass.BASIC, 0b100), 'DEVICE_ID': (DlMclass.BASIC, 0b101), 'PORT_NUM': (DlMclass.BASIC, 0b110), 'CHANNEL': (DlMclass.CONTROL, 0b100), 'LINK_WIDTH': (DlMclass.CONTROL, 0b000), 'UART_DATA': (DlMclass.UART, 0b000), 'UART_CREDIT': (DlMclass.UART, 0b001), 'UART_RST_REQ': (DlMclass.UART, 0b110), 'UART_RST_RSP': (DlMclass.UART, 0b111)}
