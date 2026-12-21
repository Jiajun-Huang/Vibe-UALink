"""What the accelerators of one switch system share for collectives (CS chapter 6): IDs, Groups, the memory
regions where members misbehave, and the expectations the sequences register for CollChecker.

Memory regions (byte addresses, the same in every member memory):
  INC   ordinary traffic uses upli regions 0..5 of each Requester (sys.station.regions)
        0x80 per Requester   multicast writes / AtomicNR (inc_region)
        RO  (0xC0)           ReadReduce reads; never written, so every member's data is known
        BAD (0xEE)           members answer ReadReduce with errors: BAD_STATUS, BAD_DE marks beat 0
  BC    per Requester a 16 TB window at base_of(acc) (6.3): IN / DE / ST input regions (DE: member BC_BAD_DE
        marks beat 0 with a data error, ST: member BC_BAD_ST answers TARGET_ABORT), OUT / WB output regions
        (WB: member BC_BAD_WR answers DECODE_ERROR), STS status buffers, APTR status pointers
"""
from __future__ import annotations

from collections import defaultdict

from ualink._gen import ReqCmd

from ..upli.mem import Memory, init_line

COLLECTIVE, BLOCK_RSP = 2, 3
INC_CMDS = (ReqCmd.READ_REDUCE, ReqCmd.WRITE_MULTICAST, ReqCmd.WRITE_FULL_MULTICAST, ReqCmd.ATOMIC_NR_MULTICAST)
BLOCK_ACCESS = (ReqCmd.BLOCK_READ, ReqCmd.BLOCK_WRITE_FULL)
BC_CMDS = (ReqCmd.BLOCK_COLL_ALLOCATE, ReqCmd.BLOCK_COLL_DEALLOCATE, ReqCmd.BLOCK_COLL_INVOKE)
SWITCH_CMDS = tuple(int(c) for c in INC_CMDS + BLOCK_ACCESS + BC_CMDS)

BASE = 0x1_2345_6700_0000
RO = BASE + (0xC0 << 20)
BAD = BASE + (0xEE << 20)
BAD_WR = BASE + (0xEF << 20)                   # multicast writes: members in BAD_STATUS return error -> INC_MIXED
BAD_STATUS = {1: 3, 3: 2}                      # member ID -> status it answers in the BAD region
BAD_DE = 0                                     # member ID that marks beat 0 with a data error there
SIZES = {0: 4, 1: 8, 2: 2, 3: 1}               # ReqAttr[3:2] -> AtomicNR operand bytes

BC_BASE = 0x8000_0000_0000
AMASK = ((1 << 13) - 1) << 20                  # Address Mask Register: ReqAddr[56:44]
IN, DE, ST = 0x40_0000_0000, 0x50_0000_0000, 0x60_0000_0000
OUT, WB, STS, APTR = 0x1_0000_0000, 0x2_0000_0000, 0x3_0000_0000, 0x4_0000_0000
BC_BAD_DE, BC_BAD_ST, BC_BAD_WR = 0, 3, 2


def inc_region(src_id):
    return BASE + (src_id << 28) + (0x80 << 20)


def base_of(acc):
    return BC_BASE + (acc << 40)


def bc_region(acc, addr):
    return ((addr - base_of(acc)) % (1 << 44)) >> 32


def init_block(key, addr):
    return b"".join(init_line(key, addr + 64 * i).to_bytes(64, "little") for i in range(4))


def atomic_add(mem, addr, data, be, sz):
    """AtomicNR in this system: each fully enabled element of sz bytes is added to memory."""
    old = mem.read(addr)
    new = old
    m = (1 << (8 * sz)) - 1
    for e in range(64 // sz):
        if all((be >> (e * sz + i)) & 1 for i in range(sz)):
            sh = 8 * sz * e
            new = (new & ~(m << sh)) | ((((old >> sh) & m) + ((data >> sh) & m)) & m) << sh
    mem.lines[addr] = new


class CollWorld:
    def __init__(self, ids, groups, np, amask=AMASK, cbq=8):
        self.ids, self.groups, self.np, self.amask, self.cbq = list(ids), dict(groups), np, amask, cbq
        self.pending = defaultdict(list)       # (Requester, port) -> issued items awaiting their response
        self.replicas = defaultdict(list)      # (member, port) -> replica signatures it must receive
        self.ref = {}                          # (member, port) -> reference Memory of multicast lines
        self.mc_lines = defaultdict(set)       # (member, port) -> lines multicast writes touched
        self.n_ok = self.n_abort = 0           # INC Collectives the switch must complete / refuse
        self.bc_ctx = set()                    # (Requester, ASI, MetaData, VC) of Block Collective Requests
        self.st_seen = defaultdict(dict)       # (acc, port) -> status buffer address -> sim time first written
        self.err_line = defaultdict(dict)      # (acc, port) -> line -> OrigDataError of its last write
        self.checks = defaultdict(list)        # (Requester, port) -> expected status buffers
        self.mem = {}                          # (acc, port) -> the VIP Completer's Memory (set by the checker)

    def members(self, gid):
        return sorted(self.groups.get(gid, ()))

    def ref_mem(self, m, p):
        return self.ref.setdefault((m, p), Memory((m, p)))
