"""UPLI agent with Block Collectives (CS 6.3, inc_notes B1..B10) through a switch.

BcAgent extends IncAgent (ordinary traffic and, optionally, Collective Primitives):
  Originator  per port, on one VC (so the switch accepts them in order), a Block Collective program mixed
              into the ordinary traffic. Each program's expected outcome comes from the Python model
              (ualink.inc.block.BcSwitch) run in program order:
                SQ A (3 entries)  Allocate, duplicate Allocate, invalid Invokes (bad group, single member,
                                  bad CTYPE / BTYPE / ReduceOp / RoundMode), 3 random Collectives; later,
                                  gated on their status writes, Deallocate (DO = 0) and an Invoke that must
                                  be refused (SQ unallocated)
                SQ B (2 entries)  2 Collectives; Deallocate with DO = 1 gated on them, then an Invoke that
                                  runs (the SQ is active again)
                too large         Allocate beyond the free entries -> Invalid
                SQ C (1 entry)    a long Collective and at once a second -> Insufficient Resources (or, when
                                  link replays delay the second past the end of the first, it runs)
                SQ D (2 entries)  2 Collectives and at once Deallocate (DO = 0): each Collective either
                                  completes or ends Terminated, the Deallocate succeeds
                unallocated SQ    Invoke -> Invalid
              Collectives: BROADCAST / REDUCE / ALL-REDUCE, strided or not, every ReduceOp / DataType and
              RoundMode, widening outputs, offsets that the Address Mask Register folds back, input
              regions where a member marks data errors or answers a read error, output regions where a
              member answers a write error.
  Completer   answers BlockRead / BlockWriteFull (RspTypeInfo = BLOCK) from / into its memory, checks the
              Block* Requests (target, 256-byte aligned, ReqLen, NumBeats, Attr, the Invoke's ASI /
              MetaData / VC), records status writes and data error marks.
At the end every status buffer is compared with the model, and every output line of every successful
Collective (data, and data error marks) in every member memory.
"""
from __future__ import annotations

from collections import deque

from ualink._gen import ReqCmd, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.inc.block import (ALL_REDUCE, BLOCK, BROADCAST, REDUCE, BcSwitch, ControlBlock, Job, Sq, alloc_addr,
                              dealloc_addr, invoke_addr, invoke_status, status_addr, status_ptr_data)
from ualink.inc.reduce import decode_ropdt, legal
from inc_agent import IncAgent
from upli_agent import ALL_BE, Memory, init_line

BLOCK_RSP = 3
BC_CMDS = (ReqCmd.BLOCK_COLL_ALLOCATE, ReqCmd.BLOCK_COLL_DEALLOCATE, ReqCmd.BLOCK_COLL_INVOKE)
BC_BASE = 0x8000_0000_0000
AMASK = ((1 << 13) - 1) << 20              # Address Mask Register: ReqAddr[56:44]
ESCAPE = 1 << 46                           # an offset bit the mask folds back
# byte offsets from a Requester's Base Address; region = offset >> 32
IN, DE, ST = 0x40_0000_0000, 0x50_0000_0000, 0x60_0000_0000
OUT, WB, STS, APTR = 0x1_0000_0000, 0x2_0000_0000, 0x3_0000_0000, 0x4_0000_0000
BAD_DE, BAD_ST, BAD_WR = 0, 3, 2           # member IDs that misbehave in the DE / ST / WB regions
GATE_DELAY = 300
LEGAL = [(c, rm) for c in range(128) for rm in (0, 1, 2, 3, 4, 7) if decode_ropdt(c) and legal(c, rm)]


def base_of(acc):
    return BC_BASE + (acc << 40)


def region(acc, addr):
    return ((addr - base_of(acc)) % (1 << 44)) >> 32


def init_block(key, addr):
    return b"".join(init_line(key, addr + 64 * i).to_bytes(64, "little") for i in range(4))


class BcAgent(IncAgent):
    """amask: the Address Mask Register value the switch is programmed with; cbq: Control Block Queue
    entries per switch port; bc_ctx: shared set of (Requester, ASI, MetaData, VC) of Block Collective
    Requests (what Block* Requests must carry)."""

    def __init__(self, dut, s, my_id, dst_ids, np, n_req, caps, rng, issued, groups, n_inc, bc_ctx, cbq,
                 amask=AMASK, **kw):
        super().__init__(dut, s, my_id, dst_ids, np, n_req, caps, rng, issued, groups, n_inc, **kw)
        self.bc_ctx, self.cbq, self.amask = bc_ctx, cbq, amask
        self.gates = {}                                  # (port, tag) -> status addresses to wait for
        self.st_seen = {p: {} for p in range(np)}        # status buffers written into my memory -> cycle
        self.err_line = {p: {} for p in range(np)}       # line -> data error mark of its last write
        self.bc_c = {p: deque() for p in range(np)}      # BlockWriteFull headers waiting for data
        self.checks = {p: [] for p in range(np)}         # expected status buffers (see gen_bc)
        self.n_bc = 0
        for p in range(np):
            groups_ = self.gen_bc(p, n_req + n_inc + 1)
            merged, other = deque(), list(self.reqs[p])
            while groups_ or other:
                if groups_ and (not other or rng.random() < 0.3):
                    merged.extend(groups_.pop(0))
                else:
                    merged.append(other.pop(0))
            self.reqs[p] = merged

    # ------------------------------------------------------------------ memory behaviour (model side)
    def mread(self, p):
        def read(acc, addr):
            rg = region(self.my_id, addr)
            return (init_block((acc, p), addr), {0} if rg == DE >> 32 and acc == BAD_DE else set(),
                    2 if rg == ST >> 32 and acc == BAD_ST else 0)
        return read

    def mwrite(self, acc, addr):
        return 3 if region(self.my_id, addr) == WB >> 32 and acc == BAD_WR else 0

    # ------------------------------------------------------------------ program
    def gen_bc(self, p, tag):
        rng, me = self.rng, self.my_id
        vc = rng.getrandbits(2)
        base = base_of(me)
        mdl = BcSwitch(1, self.cbq, self.amask)
        mine = sorted(g for g, m in self.groups.items() if me in m and len(m) >= 2)
        notmine = [g for g, m in self.groups.items() if me not in m] + [9]
        single = [g for g, m in self.groups.items() if len(m) == 1]
        n = {"tag": tag, "coll": 0, "aptr": 0}
        groups = []
        sq_a, sq_b, sq_c, sq_d, sq_e, sq_x = rng.sample(range(64), 6)

        def req(cmd, addr, data):
            meta = rng.getrandbits(8)
            asi = rng.getrandbits(2)
            self.bc_ctx.add((me, asi, meta, vc))
            h = UpliReq(port_id=p, asi=asi, auth_tag=0, src_phys_acc_id=me, dst_phys_acc_id=0, tag=n["tag"],
                        num_beats=0, addr=addr, cmd=cmd, len=15, attr=0, meta_data=meta, vc=vc, pool=0)
            n["tag"] += 1
            self.n_exp[p] += 1
            self.expect[p][h.tag] = ("wr", [])
            self.n_bc += 1
            b = UpliOrigdata(port_id=p, data=int.from_bytes(data, "little"), byte_en=ALL_BE, offset=0, last=1,
                             error=0, vc=vc, pool=0)
            return h, [b]

        def check(addr, want, alt=None, outs=None):
            self.checks[p].append(dict(addr=addr, want=want, alt=alt, outs=outs or []))

        def alloc(sq, entries):
            sa = base + APTR + 256 * n["aptr"]
            n["aptr"] += 1
            n_w = len(mdl.writes)
            item = req(ReqCmd.BLOCK_COLL_ALLOCATE, alloc_addr(sq, entries), status_ptr_data(sa))
            mdl.allocate(0, me, alloc_addr(sq, entries), status_ptr_data(sa))
            check(sa, mdl.writes[n_w].data)
            return item

        def dealloc(sq, do):
            sa = base + APTR + 256 * n["aptr"]
            n["aptr"] += 1
            item = req(ReqCmd.BLOCK_COLL_DEALLOCATE, dealloc_addr(sq, do), status_ptr_data(sa))
            return item, sa

        def cb(kind=None, bad=None, long=False):
            i = n["coll"]
            n["coll"] += 1
            kind = rng.choice([BROADCAST, REDUCE, ALL_REDUCE]) if kind is None else kind
            strided = rng.random() < 0.4 and not long
            code, rm = rng.choice(LEGAL)
            if long:
                code, rm = 0x4E, 0
            ioff = IN + BLOCK * rng.randint(0, 255)
            x = 1.0 if long else rng.random()
            if x < 0.12:
                ioff = DE + BLOCK * rng.randint(0, 255)
            elif x < 0.2:
                ioff = ST + BLOCK * rng.randint(0, 255)
            ooff = (WB if rng.random() < 0.1 else OUT) + 0x1_0000 * i
            if rng.random() < 0.2:
                ioff += ESCAPE
            if rng.random() < 0.2:
                ooff += ESCAPE
            c = ControlBlock(ctype=kind | (0x80 if strided else 0), ropdt=code, rmode=rm, len=7 if long else
                             rng.randint(0, 3), i_off=ioff >> 8, o_off=ooff >> 8, s_off=(STS + 256 * i) >> 8,
                             xsize=rng.randint(0, 2), ysize=rng.randint(0, 2), ssize=rng.randint(0, 2),
                             sseed=rng.getrandbits(32), ssize2=rng.randint(0, 3))
            if kind == BROADCAST:
                c.ropdt, c.rmode = rng.getrandbits(8), rng.getrandbits(8)       # ignored
            if bad == "ctype":
                c.ctype = rng.choice([3, 0x40, 0x70, 0x83, 0xF5])
            elif bad == "btype":
                c.btype = rng.randint(1, 255)
            elif bad == "rop":
                c.ctype, c.ropdt = rng.choice([1, 2]), rng.choice([0x30, 0x75, 0x17, 0x80 | code])
            elif bad == "rm":
                c.ctype, c.rmode = rng.choice([1, 2]), rng.choice([5, 6, 8 | rm])
            return c

        def invoke(sq, c, gid=None):
            gid = rng.choice(mine) if gid is None else gid
            item = req(ReqCmd.BLOCK_COLL_INVOKE, invoke_addr(base, sq), c.pack())
            item[0].dst_phys_acc_id = gid
            members = sorted(self.groups.get(gid, ()))
            n_w = len(mdl.writes)
            st = mdl.invoke(0, me, invoke_addr(base, sq), c.pack(), members)
            sa = status_addr(c, base, self.amask)
            if st:
                check(sa, mdl.writes[n_w].data)
            return item, sa

        def drain():
            """Run the queued Collectives in the model; their status buffers and outputs."""
            while mdl.queue[0]:
                job = mdl.queue[0].pop(0)
                n_w = len(mdl.writes)
                mdl.run(job, self.mread(p), self.mwrite)
                ws = mdl.writes[n_w:]
                outs = [w for w in ws if not w.status and self.mwrite(w.acc, w.addr) == 0]
                check(ws[-1].addr, ws[-1].data, outs=outs)

        def scratch_outs(job):
            sw = BcSwitch(1, 128, self.amask)
            sw.sqs[0][job.sq] = Sq(quota=1, used=1)
            sw.run(job, self.mread(p), self.mwrite)
            return sw.writes[-1].data, [w for w in sw.writes if not w.status and self.mwrite(w.acc, w.addr) == 0]

        # SQ A, B; refusals
        groups.append([alloc(sq_a, 3)])
        groups.append([alloc(sq_a, 1)])                                         # duplicate
        groups.append([alloc(sq_b, 2)])
        groups.append([alloc(sq_e, self.cbq - 4)])                              # 3 free: invalid
        groups.append([alloc(sq_c, 1)])
        groups.append([alloc(sq_d, 2)])
        groups.append([invoke(sq_x, cb())[0]])                                  # unallocated
        bads = [("ctype", None), ("btype", None), ("rop", None), ("rm", None), (None, rng.choice(notmine))]
        if single:
            bads.append((None, rng.choice(single)))
        rng.shuffle(bads)
        a_st = []
        for k in range(3):
            if k < 2:
                for bad, gid in bads[k::2]:
                    groups.append([invoke(sq_a, cb(bad=bad), gid)[0]])
            item, sa = invoke(sq_a, cb())
            groups.append([item])
            a_st.append(sa)
        b_st = []
        for _ in range(2):
            item, sa = invoke(sq_b, cb())
            groups.append([item])
            b_st.append(sa)
        # SQ C: the second finds the SQ full, unless link replays delay it past the end of the first (then it
        # runs: its status and outputs as a lone Collective)
        i1, _ = invoke(sq_c, cb(kind=ALL_REDUCE, long=True))
        c2 = cb()
        gid = rng.choice(mine)
        members = sorted(self.groups[gid])
        i2 = req(ReqCmd.BLOCK_COLL_INVOKE, invoke_addr(base, sq_c), c2.pack())
        i2[0].dst_phys_acc_id = gid
        n_w = len(mdl.writes)
        mdl.invoke(0, me, invoke_addr(base, sq_c), c2.pack(), members)
        ok_data, outs = scratch_outs(Job(0, sq_c, me, members, base, c2))
        check(status_addr(c2, base, self.amask), mdl.writes[n_w].data, alt=ok_data, outs=outs)
        groups.append([i1, i2])
        # SQ D: Deallocate at once; each Collective completes or is terminated
        d_jobs = []
        d_items = []
        for _ in range(2):
            item, sa = invoke(sq_d, cb())
            d_items.append(item)
        d_jobs = [j for j in mdl.queue[0] if j.sq == sq_d]
        alts = [scratch_outs(j) for j in d_jobs]
        item, sa = dealloc(sq_d, False)
        n_w = len(mdl.writes)
        mdl.deallocate(0, me, dealloc_addr(sq_d, False), status_ptr_data(sa))
        term = [w for w in mdl.writes[n_w:]]
        for j, (ok_data, outs) in zip(d_jobs, alts):
            t = next(w for w in term if w.addr == status_addr(j.cb, j.base, self.amask))
            check(t.addr, t.data, alt=ok_data, outs=outs)
        check(sa, term[-1].data)
        groups.append(d_items + [item])
        drain()
        # gated: A deallocated, then refused; B drained (DO = 1), then runs again
        item, sa = dealloc(sq_a, False)
        mdl.deallocate(0, me, dealloc_addr(sq_a, False), status_ptr_data(sa))
        check(sa, mdl.writes[-1].data)
        self.gates[(p, item[0].tag)] = list(a_st)
        groups.append([item])
        item2, _ = invoke(sq_a, cb())
        self.gates[(p, item2[0].tag)] = [sa]
        groups.append([item2])
        item, sa = dealloc(sq_b, True)
        mdl.deallocate(0, me, dealloc_addr(sq_b, True), status_ptr_data(sa))
        check(sa, mdl.writes[-1].data)
        self.gates[(p, item[0].tag)] = list(b_st)
        groups.append([item])
        item2, _ = invoke(sq_b, cb())
        self.gates[(p, item2[0].tag)] = [sa]
        groups.append([item2])
        drain()
        return groups

    # ------------------------------------------------------------------ Originator: gated issue
    def issue_o(self, p, up):
        if self.reqs[p]:
            hdr = self.reqs[p][0][0]
            gate = self.gates.get((p, hdr.tag)) if hdr.cmd in BC_CMDS else None
            # GATE_DELAY after the status writes: their Write Responses reach the switch first
            if gate and not all(self.c - self.st_seen[p].get(a, self.c) >= GATE_DELAY for a in gate):
                saved, self.reqs[p] = self.reqs[p], deque()
                super().issue_o(p, up)
                self.reqs[p] = saved
                return
        super().issue_o(p, up)

    def on_wrrsp(self, w):
        e = self.expect[w.port_id].get(w.tag)
        if e is not None and len(e) == 2:
            assert w.rsp_type == 0 and w.status == 0, f"{self.s} port {w.port_id} tag {w.tag}: {w}"
        return super().on_wrrsp(w)

    # ------------------------------------------------------------------ Completer
    def complete(self, p):
        while self.c_reqs[p]:
            h = self.c_reqs[p][0]
            if h.cmd in (ReqCmd.BLOCK_READ, ReqCmd.BLOCK_WRITE_FULL):
                if self.complete_block(p, h):
                    return
                self.c_reqs[p].popleft()
                continue
            if h.cmd not in (ReqCmd.READ_REDUCE, ReqCmd.WRITE_MULTICAST, ReqCmd.WRITE_FULL_MULTICAST,
                             ReqCmd.ATOMIC_NR_MULTICAST):
                wait = self.complete_one(p, h)
            else:
                wait = self.complete_inc(p, h)
            if wait:
                return
            self.c_reqs[p].popleft()
            self.handled[p] += 1

    def complete_block(self, p, h):
        where = f"{self.s} port {p}: {h}"
        assert h.dst_phys_acc_id == self.my_id and h.addr % BLOCK == 0 and h.len == 63, where
        assert (h.src_phys_acc_id, h.asi, h.meta_data, h.vc) in self.bc_ctx, where
        common = dict(port_id=0, auth_tag=0, src_phys_acc_id=self.my_id, dst_phys_acc_id=h.src_phys_acc_id,
                      tag=h.tag, rsp_type=BLOCK_RSP, vc=h.vc, pool=0)
        rg = region(h.src_phys_acc_id, h.addr)
        if h.cmd == ReqCmd.BLOCK_READ:
            assert h.num_beats == 0 and h.attr == 0xFF, where
            st = 2 if rg == ST >> 32 and self.my_id == BAD_ST else 0
            de = rg == DE >> 32 and self.my_id == BAD_DE
            self.rd_q[p].append([UpliRdrsp(num_beats=3, data=self.mem[p].read(h.addr + 64 * i), offset=i,
                                           last=int(i == 3), status=st, data_error=int(de and i == 0), **common)
                                 for i in range(4)])
            return False
        assert h.num_beats == 3 and h.attr == 0, where
        if len(self.c_beats[p]) < 4:
            return True
        fail = rg == WB >> 32 and self.my_id == BAD_WR
        for i in range(4):
            b = self.c_beats[p].popleft()
            assert b.offset == i and b.last == int(i == 3) and b.byte_en == ALL_BE, f"{where} beat {b}"
            if not fail:
                self.mem[p].write(h.addr + 64 * i, b.data, b.byte_en)
                self.err_line[p][h.addr + 64 * i] = b.error
        if h.src_phys_acc_id == self.my_id:
            self.st_seen[p].setdefault(h.addr, self.c)
        self.wr_q[p].append(UpliWrrsp(status=3 if fail else 0, **common))
        return False

    def finished(self):
        return super().finished() and all(all(c["addr"] in self.st_seen[p] for c in self.checks[p])
                                          for p in range(self.np))


def check_block(agents):
    """Status buffers against the model; outputs of successful Collectives in every member memory.
    -> (status buffers checked, output lines checked, successes, refusals / failures / terminations)."""
    by_id = {a.my_id: a for a in agents}
    n_st = n_lines = n_ok = n_fail = 0
    ok_status = invoke_status()
    for a in agents:
        for p in range(a.np):
            for c in a.checks[p]:
                got = b"".join(a.mem[p].read(c["addr"] + 64 * i).to_bytes(64, "little") for i in range(4))
                where = f"{a.s} port {p} status buffer {c['addr']:#x}"
                if got != c["want"]:
                    assert c["alt"] is not None and got == c["alt"], \
                        f"{where}:\n got  {got[:16].hex()}\n want {c['want'][:16].hex()}"
                    outs = c["outs"]
                else:
                    outs = c["outs"] if c["alt"] is None else []
                n_st += 1
                if got == ok_status:
                    n_ok += 1
                elif got[0] != 0x80:                    # all but a successful Allocate / Deallocate
                    n_fail += 1
                for w in outs:
                    m = by_id[w.acc]
                    for i in range(4):
                        line = w.addr + 64 * i
                        e = m.err_line[p].get(line)
                        assert e == int(i in w.errs), f"{where}: {m.s} line {line:#x} data error {e}, {w.errs}"
                        if not e:
                            assert m.mem[p].read(line) == int.from_bytes(w.data[64 * i:64 * i + 64], "little"), \
                                f"{where}: {m.s} port {p} line {line:#x} wrong data"
                        n_lines += 1
    return n_st, n_lines, n_ok, n_fail


def connect_bc(agents):
    """Completer counts (Block* Requests are not counted: their number depends on terminations)."""
    from inc_agent import connect_inc
    connect_inc(agents)


__all__ = ["BcAgent", "AMASK", "check_block", "connect_bc", "Memory"]
