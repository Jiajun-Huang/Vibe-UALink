"""UPLI request / response rules as pure functions (no simulator): command classes, transfer geometry,
field legality, byte masks and parity. Used by the monitor, drivers, scoreboard and coverage, and unit
tested on their own (dv/vip/selftest/test_rules.py).

Geometry (CS 2.8): ReqAddr is the byte address of the first doubleword (ReqAddr[1:0] = 0), ReqLen + 1
doublewords are transferred, bytes travel in their naturally aligned byte lanes, beat 0 holds the lowest
address. A transfer of n bytes at address a occupies ceil((a mod 64 + n) / 64) beats.
"""
from __future__ import annotations

from ualink._gen import REQ_CMD_INFO, REQ_CMD_VDC_RANGES, ReqCmd, RdrspStatus, RspTypeInfo, WrrspStatus

ALL_BE = (1 << 64) - 1
FULL_CMDS = {ReqCmd.WRITE_FULL, ReqCmd.WRITE_FULL_MULTICAST, ReqCmd.BLOCK_WRITE_FULL}
BLOCK_CMDS = {ReqCmd.BLOCK_READ, ReqCmd.BLOCK_WRITE_FULL}
# requests whose response may reduce member statuses to INC-MixedResponses (Table 6-1): Collective Primitives
# (sent to a Group) and the Block accesses of a Block Collective
COLL_CMDS = {ReqCmd.READ_REDUCE, ReqCmd.WRITE_MULTICAST, ReqCmd.WRITE_FULL_MULTICAST, ReqCmd.ATOMIC_NR_MULTICAST}
MIXED_OK = {int(c) for c in BLOCK_CMDS | COLL_CMDS}
BC_CMDS = {ReqCmd.BLOCK_COLL_ALLOCATE, ReqCmd.BLOCK_COLL_DEALLOCATE, ReqCmd.BLOCK_COLL_INVOKE}   # to the switch
ATOMIC_CMDS = {c for c, (k, _) in REQ_CMD_INFO.items() if k == "atomic"}
PARTIAL_WRITE_CMDS = {ReqCmd.WRITE, ReqCmd.WRITE_MULTICAST}
WRITE_MSG = ReqCmd.UPLI_WRITE_MSG
OPSIZE_BYTES = {0: 4, 1: 8, 2: 2, 3: 1}            # Table 2-11 (ReqAttr[3:2])
RD_RESERVED = {1, 4, 5, 7, 9, 10, 11, 12, 13, 15}   # Table 2-16
WR_RESERVED = {1, 4, 5, 7, 9, 10, 11, 12, 13}       # Table 2-19
INC_MIXED = int(RdrspStatus.INC_MIXED)
ISOLATE = int(WrrspStatus.ISOLATE)


# ---------------------------------------------------------------------- command classes (Table 2-12)
def vdc(cmd):
    """(name, data kind, response channel) of a Vendor Defined Command range, or None."""
    for name, lo, hi, kind, rsp in REQ_CMD_VDC_RANGES:
        if lo <= int(cmd) <= hi:
            return name, kind, rsp
    return None


def known_cmd(cmd):
    return int(cmd) in REQ_CMD_INFO or vdc(cmd) is not None


def data_kind(cmd):
    """'none' / 'write' / 'atomic' (OrigData beats or not)."""
    if int(cmd) in REQ_CMD_INFO:
        return REQ_CMD_INFO[int(cmd)][0]
    v = vdc(cmd)
    return v[1] if v else "none"


def rsp_channel(cmd):
    """'read' / 'write' / 'either'."""
    if int(cmd) in REQ_CMD_INFO:
        return REQ_CMD_INFO[int(cmd)][1]
    v = vdc(cmd)
    return v[2] if v else "read"


def rsp_type(cmd):
    """RspTypeInfo of a Request's Response (2.7.5, 2.7.6)."""
    if int(cmd) in (ReqCmd.READ_REDUCE, ReqCmd.WRITE_MULTICAST, ReqCmd.WRITE_FULL_MULTICAST, ReqCmd.ATOMIC_NR_MULTICAST):
        return int(RspTypeInfo.COLLECTIVE)
    return int(RspTypeInfo.BLOCK if int(cmd) in (ReqCmd.BLOCK_READ, ReqCmd.BLOCK_WRITE_FULL) else RspTypeInfo.UNICAST)


def has_data(cmd):
    return data_kind(cmd) != "none"


def has_address(cmd):
    """Geometry rules apply (not a VDC, not a UPLI Write Message)."""
    return int(cmd) != WRITE_MSG and vdc(cmd) is None and known_cmd(cmd)


# ---------------------------------------------------------------------- geometry
def nbytes(ln):
    return 4 * (ln + 1)


def beats_for(addr, ln):
    return ((addr % 64) + nbytes(ln) + 63) // 64


def line_base(addr):
    return addr & ~63


def range_be(addr, ln, i):
    """64-bit byte-lane mask of the bytes of [addr, addr + 4(ln+1)) in beat i."""
    base = line_base(addr) + 64 * i
    lo = max(addr, base) - base
    hi = min(addr + nbytes(ln), base + 64) - base
    return ((1 << hi) - 1) & ~((1 << lo) - 1) if hi > lo else 0


def read_be(addr, ln, attr, i):
    """Bytes a Read asks for in beat i: the range, with ReqAttr[3:0] / [7:4] as byte enables of the first /
    last doubleword (CS 2.8, Table 2-7)."""
    m = range_be(addr, ln, i)
    base = line_base(addr) + 64 * i
    first = addr - base
    if 0 <= first < 64:
        m &= ~(0xF << first) | ((attr & 0xF) << first)
    if ln > 0:
        last = addr + 4 * ln - base
        if 0 <= last < 64:
            m &= ~(0xF << last) | (((attr >> 4) & 0xF) << last)
    return m


def rsp_beats(cmd, addr, ln, num_beats):
    """RdRsp beats a request must get back, or None (vendor / message defined)."""
    if not has_address(cmd):
        return None
    if data_kind(cmd) == "atomic":
        return num_beats + 1
    return beats_for(addr, ln)


def data_beats(cmd, addr, ln):
    """OrigData beats implied by the request geometry (ReqNumBeats + 1 must match), or None."""
    if not has_address(cmd) or not has_data(cmd):
        return None
    if data_kind(cmd) == "atomic":
        return 1
    return beats_for(addr, ln)


def target_bytes(cmd, addr, ln):
    """Bytes of memory a request covers: ReqLen, except a double-operand atomic (ReqLen 15 = two 32 B
    operands, 32 B aligned) covers the 32 B at ReqAddr. Which atomics take two operands is implementation
    defined, so a 32 B-aligned ReqLen-15 atomic that would leave its 64 B line is taken as one."""
    n = nbytes(ln)
    if data_kind(cmd) == "atomic" and ln == 15 and addr % 32 == 0 and addr % 64:
        return 32
    return n


# ---------------------------------------------------------------------- atomics (CS 2.8, Tables 2-10, 2-11)
def op_type(attr):
    return ((attr & 1) << 4) | ((attr >> 4) & 0xF)


def op_size(attr):
    """Element size in bytes."""
    return OPSIZE_BYTES[(attr >> 2) & 3]


def elem_group(attr):
    """Byte-enable granularity: 8-byte elements for 8-byte atomics, else 4-byte elements."""
    return 8 if op_size(attr) == 8 else 4


def atomic_attr(optype, opsize_bytes):
    enc = {v: k for k, v in OPSIZE_BYTES.items()}[opsize_bytes]
    return ((optype & 0xF) << 4) | (enc << 2) | ((optype >> 4) & 1)


VIP_ATOMIC_OPS = {0: "add", 1: "swap", 2: "cas"}


def vip_atomic(line, addr, attr, data, be, double=(2,)):
    """VIP atomic semantics (CS 2.8 leaves them to the implementation) on the 64 B line holding ReqAddr.
    -> new line, or None if unsupported (the Completer then answers TARGET_ABORT).
    Single operand: ADD (OpType 0) / SWAP (1) on every enabled element, in its own byte lanes.
    Double operand (OpType in double; 2 = CAS): on the 32 B at ReqAddr, Op1 = compare value (lanes 0-31),
    Op2 = swap value (lanes 32-63). Elements of 4 or 8 bytes only."""
    ot, el = op_type(attr), op_size(attr)
    op = VIP_ATOMIC_OPS.get(ot)
    if op is None or el not in (4, 8) or (op == "cas") != (ot in double):
        return None
    em = (1 << (8 * el)) - 1
    new = line

    def put(v, k, x):
        return (v & ~(em << (8 * k))) | (x << (8 * k))

    if op == "cas":
        off = addr % 64
        for j in range(0, 32, el):
            if (be >> j) & 1 and (line >> (8 * (off + j))) & em == (data >> (8 * j)) & em:
                new = put(new, off + j, (data >> (8 * (32 + j))) & em)
        return new
    for k in range(0, 64, el):
        if (be >> k) & 1:
            cur, opnd = (line >> (8 * k)) & em, (data >> (8 * k)) & em
            new = put(new, k, (cur + opnd) & em if op == "add" else opnd)
    return new


def vip_atomic_lanes(addr, attr, be, double=(2,)):
    """Byte lanes vip_atomic may change."""
    if op_type(attr) in double:
        return ((1 << 32) - 1) << (addr % 64)
    return be


# ---------------------------------------------------------------------- legality
def req_errors(h, auth=False):
    """[(rule, message)] for one Req beat (UpliReq)."""
    e = []
    cmd = int(h.cmd)
    if not known_cmd(cmd):
        return [("UPLI-REQ-5", f"reserved ReqCmd {cmd:#x}")]
    if h.auth_tag and not auth:
        e.append(("UPLI-REQ-6", "ReqAuthTag not zero without authentication"))
    if h.addr & 3:
        e.append(("UPLI-REQ-1", f"ReqAddr {h.addr:#x} not doubleword aligned"))
    kind = data_kind(cmd)
    if not has_data(cmd) and vdc(cmd) is None and h.num_beats != 0:
        e.append(("UPLI-REQ-3", f"ReqNumBeats {h.num_beats} on a read-class request"))
    if not has_address(cmd):
        return e
    span = target_bytes(cmd, h.addr, h.len)
    if (h.addr % 256) + span > 256:
        e.append(("UPLI-REQ-2", f"{h.addr:#x} + {span} B crosses a 256 B boundary"))
    nb = data_beats(cmd, h.addr, h.len)
    if nb is not None and h.num_beats + 1 != nb:
        e.append(("UPLI-REQ-3", f"ReqNumBeats {h.num_beats} for {nb} data beats"))
    if cmd in FULL_CMDS and (h.addr % 64 or (h.len + 1) % 16):
        e.append(("UPLI-REQ-4", f"{ReqCmd(cmd).name} at {h.addr:#x} len {h.len}: not whole 64 B beats"))
    if cmd in BLOCK_CMDS and (h.addr % 256 or h.len != 63):
        e.append(("UPLI-REQ-4", f"{ReqCmd(cmd).name} must be 256 B, 256 B aligned"))
    if cmd == ReqCmd.BLOCK_READ and h.attr != 0xFF:
        e.append(("UPLI-REQ-4", "BlockRead ReqAttr must be 0xFF"))
    if kind == "atomic":
        el = op_size(h.attr)
        if (h.addr % 64) + target_bytes(cmd, h.addr, h.len) > 64 or h.addr % max(el, 4) or \
                nbytes(h.len) % max(el, 4):
            e.append(("UPLI-ATOM-1", f"atomic at {h.addr:#x} len {h.len} OpSize {el} B: bad geometry"))
    return e


def orig_be_errors(h, i, be):
    """[(rule, message)] for the ByteEnable of OrigData beat i of request h."""
    cmd = int(h.cmd)
    if not has_address(cmd):
        return []
    if cmd in FULL_CMDS and be != ALL_BE:
        return [("UPLI-WBE-1", f"{ReqCmd(cmd).name} beat {i}: ByteEnable not all ones")]
    if cmd in PARTIAL_WRITE_CMDS:
        out = be & ~range_be(h.addr, h.len, i)
        if out:
            return [("UPLI-WBE-1", f"beat {i}: ByteEnable {out:#x} outside ReqAddr/ReqLen")]
    if data_kind(cmd) == "atomic":
        g = elem_group(h.attr)
        full = (1 << g) - 1
        for k in range(0, 64, g):
            v = (be >> k) & full
            if v not in (0, full):
                return [("UPLI-ATOM-1", f"partial ByteEnable in the {g} B element at lane {k}")]
    return []


def rd_status_error(status, cmd):
    if status in RD_RESERVED:
        return ("UPLI-RSP-1", f"reserved RdRspStatus {status:#x}")
    if status == INC_MIXED and int(cmd) not in MIXED_OK:
        return ("UPLI-RSP-1", "INC-MixedResponses on a request that is no Collective / Block access")
    return None


def wr_status_error(status, cmd):
    if status in WR_RESERVED:
        return ("UPLI-RSP-1", f"reserved WrRspStatus {status:#x}")
    if status == INC_MIXED and int(cmd) not in MIXED_OK:
        return ("UPLI-RSP-1", "INC-MixedResponses on a request that is no Collective / Block access")
    return None


# ---------------------------------------------------------------------- parity (CS 3.1.1, rtl ualink_pkg)
def par(*vals):
    p = 0
    for v in vals:
        p ^= int(v).bit_count() & 1
    return p


def data_par8(data):
    return sum(par((data >> (64 * k)) & ALL_BE) << k for k in range(8))


def req_par(h, vld):
    """{addr, ctl, vld}"""
    if not vld:
        return 0
    ctl = par(h.tag, h.len, h.attr, h.cmd, h.meta_data, h.vc, h.asi, h.src_phys_acc_id, h.dst_phys_acc_id,
              h.port_id, h.num_beats, h.pool)
    return (par(h.addr) << 2) | (ctl << 1) | 1


def orig_par(b, vld):
    """{data[7:0], byte_en, fields, vld}"""
    if not vld:
        return 0
    return (data_par8(b.data) << 3) | (par(b.byte_en) << 2) | \
        (par(b.last, b.error, b.offset, b.port_id, b.vc, b.pool) << 1) | 1


def rd_par(b, vld):
    """{data[7:0], ctl, vld}"""
    if not vld:
        return 0
    ctl = par(b.rsp_type, b.tag, b.status, b.offset, b.last, b.num_beats, b.vc, b.src_phys_acc_id,
              b.dst_phys_acc_id, b.port_id, b.data_error, b.pool)
    return (data_par8(b.data) << 2) | (ctl << 1) | 1


def wr_par(w, vld):
    """{ctl, vld}"""
    if not vld:
        return 0
    return (par(w.rsp_type, w.tag, w.status, w.src_phys_acc_id, w.dst_phys_acc_id, w.port_id, w.vc, w.pool) << 1) | 1


def credit_par(bus):
    """{ctl, vld} of a credit-return bus value: vld parity always, {VC, Num, Pool} parity when any Vld."""
    vld, pool, vc, num = (bus >> 20) & 15, (bus >> 16) & 15, (bus >> 8) & 255, bus & 255
    return ((par(vc, num, pool) if vld else 0) << 1) | par(vld)
