"""Block Collectives (CS 6.3): Control Block, Submission Queues, addressing, block reduction, status buffers.

Interpretations: docs/spec_notes/inc_notes.md B1..B10. The model is transaction level: BcSwitch takes the
three Block Collective Requests in acceptance order and runs the accepted Collectives one at a time
(B7) against a memory callback, producing the BlockWriteFull writes and status writes the switch makes.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .reduce import STEP_FINAL, decode_ropdt, legal, reduce_elems

BLOCK = 256
M57 = (1 << 57) - 1
K = 0x9E3779B1

BROADCAST, REDUCE, ALL_REDUCE = 0, 1, 2
VENDOR_SCATTER, VENDOR_GATHER, VENDOR_ALLGATHER, VENDOR_REDUCE_SCATTER = 0x70, 0x71, 0x72, 0x73


@dataclass(frozen=True)
class CollectiveDesc:
    """Unified Block Collective descriptor decoded from CTYPE[7:0] (CS 6.3, Table 6-8)."""
    kind: int
    strided: bool
    needs_rop: bool
    max_m4: bool
    rd_from_req: bool
    rd_scatter: bool
    pack_gather: bool
    wr_per_member: bool
    wr_mode: str                          # "all", "req", "rank_mod"


def _make_desc(kind: int, strided: bool) -> CollectiveDesc:
    if kind == BROADCAST:
        return CollectiveDesc(kind, strided, needs_rop=False, max_m4=False, rd_from_req=True,
                              rd_scatter=False, pack_gather=False, wr_per_member=False, wr_mode="all")
    if kind == REDUCE:
        return CollectiveDesc(kind, strided, needs_rop=True, max_m4=False, rd_from_req=False,
                              rd_scatter=False, pack_gather=False, wr_per_member=False, wr_mode="req")
    if kind == ALL_REDUCE:
        return CollectiveDesc(kind, strided, needs_rop=True, max_m4=False, rd_from_req=False,
                              rd_scatter=False, pack_gather=False, wr_per_member=False, wr_mode="all")
    if kind == VENDOR_SCATTER:
        return CollectiveDesc(kind, strided, needs_rop=False, max_m4=True, rd_from_req=True,
                              rd_scatter=True, pack_gather=False, wr_per_member=True, wr_mode="all")
    if kind == VENDOR_GATHER:
        return CollectiveDesc(kind, strided, needs_rop=False, max_m4=True, rd_from_req=False,
                              rd_scatter=False, pack_gather=True, wr_per_member=False, wr_mode="req")
    if kind == VENDOR_ALLGATHER:
        return CollectiveDesc(kind, strided, needs_rop=False, max_m4=True, rd_from_req=False,
                              rd_scatter=False, pack_gather=True, wr_per_member=False, wr_mode="all")
    if kind == VENDOR_REDUCE_SCATTER:
        return CollectiveDesc(kind, strided, needs_rop=True, max_m4=False, rd_from_req=False,
                              rd_scatter=False, pack_gather=False, wr_per_member=False, wr_mode="rank_mod")
    raise ValueError(f"unknown collective kind {kind:#x}")


_ALL_KINDS = (BROADCAST, REDUCE, ALL_REDUCE,
              VENDOR_SCATTER, VENDOR_GATHER, VENDOR_ALLGATHER, VENDOR_REDUCE_SCATTER)
CTYPE_DESCS: dict[int, CollectiveDesc] = {
    k | (0x80 if s else 0): _make_desc(k, s) for k in _ALL_KINDS for s in (False, True)
}
CTYPES = {c: (d.kind, d.strided) for c, d in CTYPE_DESCS.items()}

# Allocate / Deallocate status byte values (Valid bit added by alloc_status)
ST_OK, ST_INVALID, ST_DUPLICATE = 0, 1, 2
# Invoke IStatus
IS_OK, IS_INVALID, IS_NO_RESOURCES, IS_TERMINATED = 0, 1, 2, 3
SQS = 64


# -------------------------------------------------------------------- Request encodings (6.3.2-6.3.4)
def alloc_addr(sq: int, entries: int) -> int:
    assert 0 <= sq < SQS and 1 <= entries <= 128
    return (entries - 1) << 22 | sq << 16


def dealloc_addr(sq: int, drain_only: bool) -> int:
    return int(drain_only) << 22 | sq << 16


def invoke_addr(base: int, sq: int) -> int:
    assert base & ((1 << 22) - 1) == 0
    return base | sq << 16


def status_ptr_data(status_addr: int) -> bytes:
    """Allocate / Deallocate data: QW0[56:8] = Status Buffer address[56:8], all else zero (64 bytes)."""
    return ((status_addr & M57) & ~0xFF).to_bytes(8, "little").ljust(64, b"\0")


@dataclass
class ControlBlock:
    """Table 6-8 (64 bytes, quadwords little endian)."""
    ctype: int
    ropdt: int = 0
    rmode: int = 0
    len: int = 0
    i_off: int = 0
    o_off: int = 0
    s_off: int = 0
    xsize: int = 0
    ysize: int = 0
    ssize: int = 0
    sseed: int = 0
    ssize2: int = 0
    btype: int = 0

    def pack(self) -> bytes:
        qw = [self.btype | self.ctype << 8 | self.len << 16 | self.ropdt << 40 | self.rmode << 48,
              self.i_off, self.o_off, self.s_off, self.xsize | self.ysize << 32, self.ssize | self.sseed << 32,
              self.ssize2, 0]
        return b"".join(q.to_bytes(8, "little") for q in qw)

    @classmethod
    def unpack(cls, b: bytes) -> "ControlBlock":
        q = [int.from_bytes(b[8 * i:8 * i + 8], "little") for i in range(8)]
        m48, m32 = (1 << 48) - 1, (1 << 32) - 1
        return cls(btype=q[0] & 0xFF, ctype=q[0] >> 8 & 0xFF, len=q[0] >> 16 & 0xFFFFFF, ropdt=q[0] >> 40 & 0xFF,
                   rmode=q[0] >> 48 & 0xFF, i_off=q[1] & m48, o_off=q[2] & m48, s_off=q[3] & m48,
                   xsize=q[4] & m32, ysize=q[4] >> 32, ssize=q[5] & m32, sseed=q[5] >> 32, ssize2=q[6] & m32)

    # ---------------------------------------------------------------- derived
    @property
    def desc(self) -> CollectiveDesc:
        return CTYPE_DESCS[self.ctype]

    @property
    def kind(self):
        return self.desc.kind

    @property
    def strided(self):
        return self.desc.strided

    def op(self):
        return decode_ropdt(self.ropdt & 0x7F)

    def ratio(self) -> int:
        """Reduction output blocks per input block (B8)."""
        return self.op().osz // self.op().isz if self.desc.needs_rop else 1

    def in_blks(self, nmem: int = 1) -> int:
        """Input 256 B blocks per processing step."""
        return nmem if self.desc.rd_scatter else 1

    def out_blks(self, nmem: int = 1) -> int:
        """Output 256 B blocks per processing step."""
        return nmem if self.desc.pack_gather else self.ratio()

    def fields_ok(self) -> bool:
        """B4 field checks."""
        if self.btype != 0 or self.ctype not in CTYPE_DESCS:
            return False
        if not self.desc.needs_rop:
            return True
        if self.ropdt >> 7 or self.rmode >> 3:
            return False
        op = decode_ropdt(self.ropdt & 0x7F)
        return op is not None and legal(self.ropdt & 0x7F, self.rmode) and op.osz >= op.isz


# -------------------------------------------------------------------- addressing (B8)
def mask_addr(a: int, base: int, amask: int) -> int:
    """amask: Address Mask Register, bits [56:24] (as a 33-bit value)."""
    m = (amask & ((1 << 33) - 1)) << 24
    return ((a & M57) & ~m) | (base & m)


def block_addrs(cb: ControlBlock, base: int, amask: int = 0, nmem: int = 1):
    """-> [(b, [input addresses], [output addresses])] in processing order."""
    in_b, out_b = cb.in_blks(nmem), cb.out_blks(nmem)
    x_n, y_n, s, s2 = (cb.xsize, cb.ysize, cb.ssize, cb.ssize2) if cb.strided else (cb.len, 0, 0, 0)
    i0, o0 = base + (cb.i_off << 8), base + (cb.o_off << 8)
    out, b = [], 0
    for y in range(y_n + 1):
        for x in range(x_n + 1):
            ic = i0 + BLOCK * (y * (in_b * (x_n + 1) + s + 1) + in_b * x)
            oc = o0 + BLOCK * (y * (out_b * (x_n + 1) + s2 + 1) + out_b * x)
            ias = [mask_addr(ic + BLOCK * k, base, amask) for k in range(in_b)]
            oas = [mask_addr(oc + BLOCK * k, base, amask) for k in range(out_b)]
            out.append((b, ias, oas))
            b += 1
    return out


def blocks(cb: ControlBlock, base: int, amask: int = 0, nmem: int = 1):
    """-> [(b, input address, [output addresses])] in processing order."""
    return [(b, ias[0], oas) for b, ias, oas in block_addrs(cb, base, amask, nmem)]


def status_addr(cb: ControlBlock, base: int, amask: int = 0) -> int:
    return mask_addr(base + (cb.s_off << 8), base, amask)


# -------------------------------------------------------------------- reduction (B7, B9, B10)
def brand8(sseed: int, b: int, e: int, step: int) -> int:
    h = ((sseed + b) * K) & 0xFFFFFFFF
    return (((h ^ ((e & 0xFF) << 8 | step & 0xFF)) * K) & 0xFFFFFFFF) >> 24


def reduce_block(cb: ControlBlock, b: int, inputs, in_errs):
    """inputs: per Rank in reduction order, 256 bytes; in_errs: per Rank, set of marked beats (0..3).
    -> (output bytes, 256 * out_blks; set of marked output beats, numbered over the whole output)."""
    if cb.kind == BROADCAST:
        return bytes(inputs[0]), set(in_errs[0])
    if cb.desc.pack_gather:
        return b"".join(bytes(d) for d in inputs), {4 * k + e for k, es in enumerate(in_errs) for e in es}
    op, rm = cb.op(), cb.rmode & 7
    n = BLOCK // op.isz
    out = bytearray(n * op.osz)
    errs = set()
    for i in range(n):
        xs = [int.from_bytes(d[i * op.isz:(i + 1) * op.isz], "little") for d in inputs]
        y = reduce_elems(op, xs, rm, rnd=lambda st, i=i: brand8(cb.sseed, b, i, st))
        out[i * op.osz:(i + 1) * op.osz] = y.to_bytes(op.osz, "little")
        if any((i * op.isz) // 64 in e for e in in_errs):
            errs.add((i * op.osz) // 64)
    return bytes(out), errs


# -------------------------------------------------------------------- status buffers (B6)
def alloc_status(status: int) -> bytes:
    return bytes([0x80 | status]).ljust(BLOCK, b"\0")


def invoke_status(v0=1, v1=0, istatus=0, w=0, bstatus=0, accid=0, fail_addr=0) -> bytes:
    v = (v0 << 127 | v1 << 126 | (istatus & 0xF) << 88 | w << 80 | (bstatus & 0xF) << 76 | (accid & 0x3FF) << 64 |
         (fail_addr & M57))
    return v.to_bytes(16, "little").ljust(BLOCK, b"\0")


def decode_invoke_status(b: bytes) -> dict:
    v = int.from_bytes(b[:16], "little")
    return dict(v0=v >> 127 & 1, v1=v >> 126 & 1, istatus=v >> 88 & 0xF, w=v >> 80 & 1, bstatus=v >> 76 & 0xF,
                accid=v >> 64 & 0x3FF, fail_addr=v & M57)


# -------------------------------------------------------------------- switch model (B3, B5, B7)
@dataclass
class Sq:
    quota: int = 0
    used: int = 0
    dealloc: tuple | None = None          # (drain_only, status address) while being deallocated


@dataclass
class Job:
    port: int
    sq: int
    requester: int
    members: list
    base: int
    cb: ControlBlock


@dataclass
class Write:
    acc: int                              # target Accelerator ID
    addr: int
    data: bytes                           # 256 bytes
    errs: set = field(default_factory=set)
    status: bool = False                  # a status buffer write


class BcSwitch:
    """cbq: Control Block Queue entries per port. read(acc, addr) -> (256 bytes, set of marked beats,
    status); write(acc, addr) -> status (0 OKAY) of a BlockWriteFull. Not modelled here: member routing
    checks (I8), which the caller folds into `members_ok`."""

    def __init__(self, n_ports: int, cbq: int, amask: int = 0):
        self.cbq, self.amask = cbq, amask
        self.sqs = [dict() for _ in range(n_ports)]
        self.free = [cbq] * n_ports
        self.queue = [[] for _ in range(n_ports)]
        self.writes: list[Write] = []

    def _status(self, acc, addr, data):
        self.writes.append(Write(acc, addr, data, status=True))

    def allocate(self, port, requester, addr, data):
        sq, n = addr >> 16 & 63, (addr >> 22 & 127) + 1
        sa = int.from_bytes(data[:8], "little") & M57 & ~0xFF
        q = self.sqs[port].get(sq)
        if q is not None and q.dealloc is not None:
            st = ST_INVALID
        elif q is not None:
            st = ST_DUPLICATE
        elif n > self.free[port]:
            st = ST_INVALID
        else:
            st = ST_OK
            self.sqs[port][sq] = Sq(quota=n)
            self.free[port] -= n
        self._status(requester, sa, alloc_status(st))
        return st

    def deallocate(self, port, requester, addr, data):
        """Acceptance; the status is written by finish_dealloc once the SQ holds no Collective."""
        sq, do = addr >> 16 & 63, bool(addr >> 22 & 1)
        sa = int.from_bytes(data[:8], "little") & M57 & ~0xFF
        q = self.sqs[port].get(sq)
        if q is None or q.dealloc is not None:
            self._status(requester, sa, alloc_status(ST_INVALID))
            return ST_INVALID
        q.dealloc = (do, sa)
        self.queue[port] = [j for j in self.queue[port] if j.sq != sq or self._terminate(j)]
        self._try_finish(port, sq, requester)
        return ST_OK

    def _terminate(self, j):
        self._status(j.requester, status_addr(j.cb, j.base, self.amask), invoke_status(istatus=IS_TERMINATED))
        self.sqs[j.port][j.sq].used -= 1
        return False

    def _try_finish(self, port, sq, requester):
        q = self.sqs[port][sq]
        if q.dealloc is None or q.used:
            return
        do, sa = q.dealloc
        self._status(requester, sa, alloc_status(ST_OK))
        if do:
            q.dealloc = None
        else:
            del self.sqs[port][sq]
            self.free[port] += q.quota

    def invoke(self, port, requester, addr, cb_bytes, members, members_ok=True):
        """-> IStatus at acceptance (IS_OK: queued)."""
        sq, base = addr >> 16 & 63, addr & M57 & ~((1 << 22) - 1)
        cb = ControlBlock.unpack(cb_bytes)
        q = self.sqs[port].get(sq)
        if q is None or q.dealloc is not None:
            st = IS_INVALID
        elif q.used >= q.quota:
            st = IS_NO_RESOURCES
        elif not (members_ok and requester in members and len(members) >= 2 and cb.fields_ok()
                  and (not cb.desc.max_m4 or len(members) <= 4)):
            st = IS_INVALID
        else:
            q.used += 1
            self.queue[port].append(Job(port, sq, requester, sorted(members), base, cb))
            return IS_OK
        self._status(requester, status_addr(cb, base, self.amask), invoke_status(istatus=st))
        return st

    def run(self, job: Job, read, write, stop_after=None):
        """Run one Collective (B7). stop_after: input blocks to process before a Deallocate stops it (None:
        to the end). Ends with its status write."""
        cb, me, d = job.cb, job.requester, job.cb.desc
        nmem = len(job.members)
        err = None
        done = True
        for b, ias, oas in block_addrs(cb, job.base, self.amask, nmem):
            if stop_after is not None and b >= stop_after:
                done = False
                break
            if d.rd_scatter:
                rd_ops = [(me, ias[rank]) for rank in range(nmem)]
            elif d.rd_from_req:
                rd_ops = [(me, ias[0])]
            else:
                rd_ops = [(m, ias[0]) for m in job.members]
            got = [read(acc, ia) for acc, ia in rd_ops]
            for (acc, ia), (_, _, st) in zip(rd_ops, got):
                if st and err is None:
                    err = dict(w=0, bstatus=st, accid=acc, fail_addr=ia)
            if err:
                break
            if d.wr_mode == "req":
                wr_to = [me]
            elif d.wr_mode == "rank_mod":
                wr_to = [job.members[b % nmem]]
            else:
                wr_to = job.members
            if d.wr_per_member:
                for m, (mdata, merrs, _) in zip(job.members, got):
                    oa = oas[0]
                    self.writes.append(Write(m, oa, bytes(mdata), set(merrs)))
                    st = write(m, oa)
                    if st and err is None:
                        err = dict(w=1, bstatus=st, accid=m, fail_addr=oa)
            else:
                out, oe = reduce_block(cb, b, [g[0] for g in got], [g[1] for g in got])
                for m in wr_to:
                    for k, oa in enumerate(oas):
                        self.writes.append(Write(m, oa, out[BLOCK * k:BLOCK * (k + 1)],
                                                 {e - 4 * k for e in oe if 4 * k <= e < 4 * k + 4}))
                        st = write(m, oa)
                        if st and err is None:
                            err = dict(w=1, bstatus=st, accid=m, fail_addr=oa)
            if err:
                break
        sa = status_addr(cb, job.base, self.amask)
        if not done:
            self._status(me, sa, invoke_status(v1=int(err is not None), istatus=IS_TERMINATED, **(err or {})))
        elif err:
            self._status(me, sa, invoke_status(v0=0, v1=1, **err))
        else:
            self._status(me, sa, invoke_status())
        self.sqs[job.port][job.sq].used -= 1
        self._try_finish(job.port, job.sq, me)
