"""UALinkSec field mappings (CS 8.5.1, 8.5.7.3, 8.5.7.9, Tables 8-7 to 8-26): which UPLI fields are
authenticated (AAD) or encrypted (MSG), in which bit order, the IV and the KDF context.

Every AAD / MSG table of the spec packs its fields LSB first: byte 0 bit 0 is the first bit, the bytes go
to GCM in order 0, 1, ... (docs/spec_notes/sec_notes.md S1). A whole transaction (request + its data
beats, or a response with its beats) is one GCM invocation: AAD = the request / first-beat AAD followed by
the AAD of every further beat, MSG = the MSG pieces of all beats in order, so the keystream runs on across
beats as 8.5.7.9 requires (S2).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ualink import _gen as g

STREAM_REQ, STREAM_RDRSP, STREAM_WRRSP = 0, 1, 2

WRITE_MSG = 0x2A
KEYROLL_REQ, KEYROLL_RDRSP, KEYROLL_WRRSP = 0x01, 0x02, 0x03

# Requests between an accelerator and the switch's INC engines (8.6.5): protected with the link's keys
INC_CMDS = frozenset(int(c) for c in (
    g.ReqCmd.READ_REDUCE, g.ReqCmd.WRITE_MULTICAST, g.ReqCmd.WRITE_FULL_MULTICAST, g.ReqCmd.ATOMIC_NR_MULTICAST,
    g.ReqCmd.BLOCK_COLL_INVOKE, g.ReqCmd.BLOCK_COLL_ALLOCATE, g.ReqCmd.BLOCK_COLL_DEALLOCATE,
    g.ReqCmd.BLOCK_READ, g.ReqCmd.BLOCK_WRITE_FULL))


def has_be(cmd: int) -> bool:
    """Byte enables travel (and are encrypted) for the commands the TL carries a byte-enable HF for (S3)."""
    return cmd in g.REQ_CMD_HAS_BE


def has_data(cmd: int) -> bool:
    info = g.REQ_CMD_INFO.get(cmd)
    return info is not None and info[0] != "none"


def _pack(fields: list[tuple[int, int]], nbytes: int) -> bytes:
    """(value, width) pairs, first pair in the lowest bits."""
    v, pos = 0, 0
    for val, w in fields:
        assert 0 <= val < (1 << w), (val, w)
        v |= val << pos
        pos += w
    assert pos <= 8 * nbytes
    return v.to_bytes(nbytes, "little")


@dataclass
class Req:
    """The UPLI request fields UALinkSec looks at (Table 2-2)."""
    asi: int = 0
    src: int = 0
    dst: int = 0
    tag: int = 0
    num_beats: int = 0
    addr: int = 0          # 57 bits, Addr[1:0] = 0
    cmd: int = 0
    len: int = 0
    attr: int = 0
    meta: int = 0
    vc: int = 0
    auth_tag: int = 0


@dataclass
class Beat:
    """One OrigData or RdRsp beat."""
    data: int = 0          # 512 bits
    byte_en: int = 0       # 64 bits (OrigData only)
    offset: int = 0
    last: int = 0
    vc: int = 0
    poison: int = 0        # OrigDataError / RdRspDataError


@dataclass
class Rsp:
    """RdRsp / WrRsp header fields (Tables 2-15, 2-18)."""
    src: int = 0
    dst: int = 0
    tag: int = 0
    num_beats: int = 0
    status: int = 0
    vc: int = 0
    auth_tag: int = 0
    rsp_type: int = 0      # RdRspTypeInfo / WrRspTypeInfo: 0 unicast, 2 collective, 3 block (not in the AAD)
    beats: list[Beat] = field(default_factory=list)   # read response data beats (offset / last per beat)


# ---------------------------------------------------------------- AAD


def req_aad(r: Req, first: Beat | None = None) -> bytes:
    """Tables 8-16 / 8-18: 128 bits; a write's first data beat adds OrigDataLast / Offset / VC."""
    f = [(r.meta, 8), (r.attr, 8), (r.len, 6), (r.cmd, 6),
         ((r.addr >> 6) & 3, 2), ((r.addr >> 18) & 3, 2), ((r.addr >> 20) & 0xFFFF_FFFF, 32),
         ((r.addr >> 52) & 0x1F, 5), (r.num_beats, 2), (r.dst, 10), (r.src, 10), (r.asi, 2), (r.vc, 2),
         (r.tag, 11)]
    if first is not None:
        f += [(0, 6), (first.last, 1), (first.offset, 2), (first.vc, 2)]     # byte 14 (Table 8-18)
    return _pack(f, 16)


def orig_aad(b: Beat) -> bytes:
    """Table 8-21: data beats after the first."""
    return _pack([(b.last, 1), (b.offset, 2), (b.vc, 2)], 4)


def rdrsp_aad(r: Rsp, b: Beat) -> bytes:
    """Table 8-24, one per beat; RdRspSrcPhysAccID is not authenticated (Table 8-14)."""
    return _pack([(b.last, 1), (b.offset, 2), (r.status, 4), (r.num_beats, 2), (r.dst, 10), (r.tag, 11),
                  (r.vc, 2)], 4)


def wrrsp_aad(r: Rsp) -> bytes:
    """Table 8-26."""
    return _pack([(r.status, 4), (r.dst, 10), (r.tag, 11), (r.vc, 2)], 4)


# ---------------------------------------------------------------- MSG

ADDR_ENC_MASK = (0x3FF << 8) | (0xF << 2)        # Addr[17:8] and Addr[5:2] are encrypted (Table 8-3)


def addr_msg(addr: int) -> bytes:
    """Table 8-17: {Addr[17:8], Addr[5:2]} in bits [13:0] of 32."""
    return _pack([((addr >> 2) & 0xF, 4), ((addr >> 8) & 0x3FF, 10)], 4)


def addr_from_msg(addr: int, msg: bytes) -> int:
    v = int.from_bytes(msg, "little")
    return (addr & ~ADDR_ENC_MASK) | ((v & 0xF) << 2) | (((v >> 4) & 0x3FF) << 8)


def data_bytes(d: int) -> bytes:
    """Bytes [0-15] of the first counter block hold data[127:0], byte i = data[8i+7:8i] (S1)."""
    return d.to_bytes(64, "little")


def be_bytes(be: int) -> bytes:
    return be.to_bytes(8, "little")


def req_msg(r: Req, beats: list[Beat]) -> bytes:
    """Tables 8-17, 8-19, 8-20, 8-22, 8-23. Poisoned beats are skipped (8.5.5)."""
    if not beats:
        return addr_msg(r.addr)
    out = b""
    for i, b in enumerate(beats):
        if not b.poison:
            out += data_bytes(b.data)
        if i == 0:
            out += addr_msg(r.addr)
        if has_be(r.cmd):
            out += be_bytes(b.byte_en)
    return out


def req_msg_mask(r: Req, beats: list[Beat]) -> bytes:
    """1 where req_msg has a field bit, 0 in the padding."""
    ones = [Beat(data=(1 << 512) - 1, byte_en=(1 << 64) - 1, poison=b.poison) for b in beats]
    return req_msg(Req(addr=(1 << 57) - 1, cmd=r.cmd), ones)


def req_aad_all(r: Req, beats: list[Beat]) -> bytes:
    if not beats:
        return req_aad(r)
    return req_aad(r, beats[0]) + b"".join(orig_aad(b) for b in beats[1:])


def rdrsp_msg(r: Rsp) -> bytes:
    return b"".join(data_bytes(b.data) for b in r.beats if not b.poison)


def rdrsp_aad_all(r: Rsp) -> bytes:
    return b"".join(rdrsp_aad(r, b) for b in r.beats)


# ---------------------------------------------------------------- IV, KDF context


def iv_acc(src: int, dst: int, port: int, stream: int, vc: int, counter: int) -> bytes:
    """Table 8-8: {0[95:66], src[65:56], dst[55:46], port[45:36], stream[35:34], vc[33:32], counter}."""
    v = (src << 56) | (dst << 46) | (port << 36) | (stream << 34) | (vc << 32) | counter
    return v.to_bytes(12, "big")


def kdf_context(src: int, dst: int, port: int, vc: int, epoch: int) -> int:
    """Table 8-7: 88-bit {src[87:72], dst[71:56], port[55:40], vc[39:32], epoch[31:0]} (zero-padded)."""
    return (src << 72) | (dst << 56) | (port << 40) | (vc << 32) | epoch


# Accelerator-switch link (CS 8.6): the source's device type is part of both; sec_notes S12 for the port
DT_ACC, DT_SWITCH = 1, 2


def iv_link(dt: int, src: int, dst: int, port: int, stream: int, vc: int, counter: int) -> bytes:
    """Tables 8-9, 8-10: {0, type[57:56], src[55:46], dst[45:36], stream[35:34], vc[33:32], counter}; the source
    port number the text of 8.5.7.3.2 asks for goes to the bits above the type, [67:58]."""
    v = (port << 58) | (dt << 56) | (src << 46) | (dst << 36) | (stream << 34) | (vc << 32) | counter
    return v.to_bytes(12, "big")


def kdf_context_link(dt: int, src: int, dst: int, port: int, vc: int, epoch: int) -> int:
    """Tables 8-27, 8-28: {type[73:72], src[71:56], dst[55:40], vc[39:32], epoch[31:0]}, the source port
    (8.6.1) in [83:74]; 88 bits."""
    return (port << 74) | (dt << 72) | (src << 56) | (dst << 40) | (vc << 32) | epoch
