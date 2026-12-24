"""Collective stimulus for one accelerator port (run next to ordinary traffic on the same sequencer).

IncSeq  n Collective Primitives to Groups (ReqDstPhysAccID = GroupID): ReadReduce with every legal
        ReduceOp / DataType and RoundMode, WriteMulticast, WriteFullMulticast, AtomicNRMulticast, and ones the
        switch must refuse (a group it is not in, a single-member group, an illegal ReduceOp / RoundMode, a
        misaligned element). The expected response (ReadReduce data from ualink.inc.reduce, statuses reduced
        by Table 6-1, TARGET ABORT for refusals) and the replicas every member must get go to the CollWorld.
BcSeq   one Block Collective program on one VC (6.3), its outcome from ualink.inc.block.BcSwitch run in
        program order: Submission Queue allocation (duplicate, too large), invalid Invokes (bad group,
        single member, bad CTYPE / BTYPE / ReduceOp / RoundMode, unallocated SQ), Collectives of every kind
        (BROADCAST / REDUCE / ALL-REDUCE, strided, widening, address mask folding, members with data / read /
        write errors), a full SQ, Deallocate with and without drain-only, termination. Requests that depend on
        earlier status buffers wait until those are written (gates).
"""
from __future__ import annotations

import random

from cocotb.triggers import Timer
from cocotb.utils import get_sim_time
from pyuvm import uvm_sequence

from ualink._gen import ReqCmd
from ualink.inc.block import (ALL_REDUCE, BLOCK, BROADCAST, REDUCE, VENDOR_ALLGATHER, VENDOR_GATHER,
                              VENDOR_REDUCE_SCATTER, VENDOR_SCATTER, BcSwitch, ControlBlock, Job, Sq, alloc_addr,
                              dealloc_addr, invoke_addr, status_addr, status_ptr_data)
from ualink.inc.reduce import (STATUS_OKAY, beats_for, decode_ropdt, legal, read_reduce, read_reduce_errors,
                               reduce_status, rr_check, rr_member_len)

from ..upli import rules
from ..upli.mem import init_line
from ..upli.items import UpliReqItem
from .world import (APTR, BAD, BAD_DE, BAD_STATUS, BAD_WR, BC_BAD_DE, BC_BAD_ST, BC_BAD_WR, DE, IN, OUT, RO, SIZES,
                    ST, STS, WB, atomic_add, base_of, bc_region, inc_region, init_block)

ALL_BE = (1 << 64) - 1
LEGAL_ROPS = [c for c in range(128) if decode_ropdt(c) is not None]
OSZ8 = [c for c in LEGAL_ROPS if decode_ropdt(c).osz == 8 and legal(c, 0)]
BC_LEGAL = [(c, rm) for c in range(128) for rm in (0, 1, 2, 3, 4, 7) if decode_ropdt(c) and legal(c, rm)]
ESCAPE = 1 << 46                         # an offset bit the Address Mask Register folds back
GATE_NS = 600                            # 300 cycles after a gating status write


def member_image(member, p, addr, mlen):
    """The bytes a member returns for a replicated ReadReduce (its response beats, then zeros)."""
    line = addr & ~63
    return b"".join(init_line((member, p), line + 64 * i).to_bytes(64, "little")
                    for i in range(beats_for(addr, mlen))).ljust(256, b"\0")


def replica_sig(cmd, src, dst, addr, ln, attr, meta, vc, beats):
    return (int(cmd), src, dst, addr, ln, attr, meta, vc, tuple(beats))


class _CollSeq(uvm_sequence):
    def __init__(self, name, world, me, port, seed):
        super().__init__(name)
        self.w, self.me, self.p, self.rng = world, me, port, random.Random(seed)

    def item(self, cmd, addr, ln, dst, vc, attr=0, meta=0, data=(), be=(), src_field=None, asi=0):
        it = UpliReqItem("coll", cmd=cmd, addr=addr, vc=vc, dst_id=dst, port=self.p, ln=ln, attr=attr, meta=meta,
                         data=list(data), byte_en=list(be))
        it.src_field, it.asi, it.tag = src_field, asi, None
        return it

    async def send(self, it):
        self.w.pending[(self.me, self.p)].append(it)
        await self.start_item(it)
        await self.finish_item(it)


class IncSeq(_CollSeq):
    def __init__(self, name, world, me, port, n, seed):
        super().__init__(name, world, me, port, seed)
        self.n = n

    async def body(self):
        g = self.w.groups
        mine = [k for k, m in g.items() if self.me in m and len(m) >= 2]
        others = [k for k, m in g.items() if self.me not in m] + [9]
        singles = [k for k, m in g.items() if len(m) == 1]
        for _ in range(self.n):
            await self.send(self.gen(mine, others, singles))

    def gen(self, mine, others, singles):
        rng, me, p, w = self.rng, self.me, self.p, self.w
        kind = rng.choices(["rr", "wm", "wfm", "anr", "bad"], [45, 15, 15, 10, 15])[0]
        bad, gid = None, rng.choice(mine)
        if kind == "bad":
            bad = rng.choice(["group", "group", "single", "rop", "align"] if singles else ["group", "rop", "align"])
            kind = "rr" if bad in ("rop", "align") else rng.choice(["rr", "wm", "anr"])
            gid = rng.choice(others) if bad == "group" else (rng.choice(singles) if bad == "single" else gid)
        vc = rng.getrandbits(2)
        meta = rng.getrandbits(8)
        if kind == "rr":
            code = rng.choice(LEGAL_ROPS)
            rm = rng.choice([0, 1, 2, 3, 4, 7]) if decode_ropdt(code).kind == "fadd" else 0
            if bad == "rop":
                code, rm = rng.choice([(0x30, 0), (0x75, 0), (0x17, 0), (0x40, 5), (0x41, 6), (0x05, 2)])
            op = decode_ropdt(code) or decode_ropdt(0x41)
            unit = max(4, op.osz)
            ob = unit * rng.randint(1, 256 // unit)
            a8 = unit * rng.randint(0, (256 - ob) // unit)
            if bad == "align":                # an 8-byte element not on an element boundary (UPLI-legal)
                if op.osz != 8 or a8 + 4 + ob > 256:
                    code, rm = rng.choice(OSZ8), 0      # 8-byte elements
                    op = decode_ropdt(code)
                    ob, a8 = 8 * rng.randint(1, 31), 0
                a8 += 4
            addr = (BAD if rng.random() < 0.2 else RO) + 256 * rng.randint(0, 15) + a8
            it = self.item(ReqCmd.READ_REDUCE, addr, ob // 4 - 1, gid, vc, attr=rng.getrandbits(8), meta=meta,
                           src_field=(rm << 7) | code)
        else:
            nb = 1 if kind == "anr" else rng.randint(1, 4)
            bad_wr = rng.random() < 0.25
            base = (BAD_WR + (me << 12)) if bad_wr else inc_region(me)
            addr = base + 256 * rng.randint(0, 7) + 64 * rng.randint(0, 4 - nb)
            cmd = {"wm": ReqCmd.WRITE_MULTICAST, "wfm": ReqCmd.WRITE_FULL_MULTICAST,
                   "anr": ReqCmd.ATOMIC_NR_MULTICAST}[kind]
            attr = (rng.getrandbits(2) << 2) if kind == "anr" else 0
            data = [rng.getrandbits(512) for _ in range(nb)]
            if kind == "anr":             # whole elements only (UPLI-ATOM-1)
                g = rules.elem_group(attr)
                be = [sum(((1 << g) - 1) << k for k in range(0, 64, g) if rng.random() < 0.6)]
            else:
                be = [ALL_BE if kind == "wfm" else rng.getrandbits(64) for _ in range(nb)]
            it = self.item(cmd, addr, 16 * nb - 1, gid, vc, attr=attr, meta=meta, data=data, be=be)
        members = w.members(gid)
        ok = gid in w.groups and me in members and len(members) >= 2
        if kind == "rr":
            code = it.src_field & 0x7F
            op = decode_ropdt(code)
            ok = ok and legal(code, it.src_field >> 7) and rr_check(op, it.addr, it.ln)
        if not ok:
            w.n_abort += 1
            it.coll = ("ta_rd", min(beats_for(it.addr, it.ln), 4), gid) if kind == "rr" else ("ta_wr", 0, gid)
            return it
        w.n_ok += 1
        beats = list(zip(it.data, it.byte_en))
        for m in members:
            if kind == "rr":
                sig = replica_sig(it.cmd, me, gid, it.addr, rr_member_len(op, it.ln), 0xFF, it.meta, vc, ())
            else:
                sig = replica_sig(it.cmd, me, gid, it.addr, it.ln, it.attr, it.meta, vc, beats)
            w.replicas[(m, p)].append(sig)
        if kind == "rr":
            imgs = [member_image(m, p, it.addr, rr_member_len(op, it.ln)) for m in members]
            bad_rgn = it.addr & ~0xFFFFF == BAD & ~0xFFFFF
            st = STATUS_OKAY
            for m in members:
                st = reduce_status(st, BAD_STATUS.get(m, 0) if bad_rgn else 0)
            errs = [{0} if bad_rgn and m == BAD_DE else set() for m in members]
            rmode = it.src_field >> 7
            out = read_reduce(op, rmode, it.attr, it.addr, it.ln, imgs)
            data = [int.from_bytes(out[64 * i:64 * i + 64], "little") for i in range(len(out) // 64)]
            why = (f"ROPDT {code:#04x} RoundMode {rmode} seed {it.attr} addr {it.addr:#x} len {it.ln} "
                   f"members {members}")
            it.coll = ("rr", (data, st, read_reduce_errors(op, it.addr, it.ln, errs), why), gid)
        else:
            bad_wr = it.addr & ~0xFFFFF == BAD_WR & ~0xFFFFF
            st = STATUS_OKAY
            for m in members:
                if bad_wr and m in BAD_STATUS:
                    st = reduce_status(st, BAD_STATUS[m])
                    continue
                st = reduce_status(st, STATUS_OKAY)
                ref = w.ref_mem(m, p)
                for i, (d, b) in enumerate(beats):
                    a = it.addr + 64 * i
                    if kind == "anr":
                        atomic_add(ref, a, d, b, SIZES[(it.attr >> 2) & 3])
                    else:
                        ref.write(a, d, b)
                    w.mc_lines[(m, p)].add(a)
            it.coll = ("mw", st, gid)
        return it


class BcSeq(_CollSeq):
    def __init__(self, name, world, me, port, seed, max_ns=3_000_000):
        super().__init__(name, world, me, port, seed)
        self.max_ns = max_ns

    async def body(self):
        for group, gate in self.program():
            for it in group:
                if gate.get(id(it)):
                    await self.wait_gate(gate[id(it)])
                await self.send(it)

    async def wait_gate(self, addrs):
        seen = self.w.st_seen[(self.me, self.p)]
        t0 = get_sim_time("ns")
        while not all(a in seen and get_sim_time("ns") - seen[a] >= GATE_NS for a in addrs):
            if get_sim_time("ns") - t0 >= self.max_ns:
                missing = [hex(a) for a in addrs if a not in seen]
                raise TimeoutError(f"BcSeq({self.me},{self.p}) wait_gate timed out at {get_sim_time('ns')}ns; "
                                   f"missing={missing}, seen={len(seen)}")
            await Timer(100, "ns")

    # ------------------------------------------------------------------ memory behaviour (model side)
    def mread(self):
        p, me = self.p, self.me

        def read(acc, addr):
            rg = bc_region(me, addr)
            return (init_block((acc, p), addr), {0} if rg == DE >> 32 and acc == BC_BAD_DE else set(),
                    2 if rg == ST >> 32 and acc == BC_BAD_ST else 0)
        return read

    def mwrite(self, acc, addr):
        return 3 if bc_region(self.me, addr) == WB >> 32 and acc == BC_BAD_WR else 0

    def program(self):
        """-> [(items sent back to back, {id(item): status addresses it waits for})]."""
        rng, me, p, w = self.rng, self.me, self.p, self.w
        vc = rng.getrandbits(2)
        base = base_of(me)
        mdl = BcSwitch(1, w.cbq, w.amask)
        mine = sorted(g for g, m in w.groups.items() if me in m and len(m) >= 2)
        notmine = [g for g, m in w.groups.items() if me not in m] + [9]
        single = [g for g, m in w.groups.items() if len(m) == 1]
        n = {"coll": 0, "aptr": 0}
        out, gates = [], {}
        sq_a, sq_b, sq_c, sq_d, sq_e, sq_x = rng.sample(range(64), 6)
        checks = w.checks[(me, p)]

        def req(cmd, addr, data):
            meta, asi = rng.getrandbits(8), rng.getrandbits(2)
            w.bc_ctx.add((me, asi, meta, vc))
            it = self.item(cmd, addr, 15, 0, vc, meta=meta, data=[int.from_bytes(data, "little")], be=[ALL_BE],
                           asi=asi)
            it.coll = ("bc", 0, 0)
            return it

        def check(addr, want, alt=None, outs=None):
            checks.append(dict(addr=addr, want=want, alt=alt, outs=outs or []))

        def alloc(sq, entries):
            sa = base + APTR + 256 * n["aptr"]
            n["aptr"] += 1
            n_w = len(mdl.writes)
            it = req(ReqCmd.BLOCK_COLL_ALLOCATE, alloc_addr(sq, entries), status_ptr_data(sa))
            mdl.allocate(0, me, alloc_addr(sq, entries), status_ptr_data(sa))
            check(sa, mdl.writes[n_w].data)
            return it

        def dealloc(sq, do):
            sa = base + APTR + 256 * n["aptr"]
            n["aptr"] += 1
            return req(ReqCmd.BLOCK_COLL_DEALLOCATE, dealloc_addr(sq, do), status_ptr_data(sa)), sa

        ALL_KINDS = [BROADCAST, REDUCE, ALL_REDUCE,
                     VENDOR_SCATTER, VENDOR_GATHER, VENDOR_ALLGATHER, VENDOR_REDUCE_SCATTER]

        def cb(kind=None, bad=None, long=False, strided=None):
            i = n["coll"]
            n["coll"] += 1
            kind = rng.choice(ALL_KINDS) if kind is None else kind
            if strided is None:
                strided = rng.random() < 0.4 and not long
            code, rm = (0x4E, 0) if long else rng.choice(BC_LEGAL)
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
            c = ControlBlock(ctype=kind | (0x80 if strided else 0), ropdt=code, rmode=rm,
                             len=7 if long else rng.randint(0, 3), i_off=ioff >> 8, o_off=ooff >> 8,
                             s_off=(STS + 256 * i) >> 8, xsize=rng.randint(0, 2), ysize=rng.randint(0, 2),
                             ssize=rng.randint(0, 2), sseed=rng.getrandbits(32), ssize2=rng.randint(0, 3))
            if not c.desc.needs_rop:
                c.ropdt, c.rmode = rng.getrandbits(8), rng.getrandbits(8)       # ignored
            if bad == "ctype":
                c.ctype = rng.choice([3, 0x40, 0x74, 0x83, 0xF5])
            elif bad == "btype":
                c.btype = rng.randint(1, 255)
            elif bad == "rop":
                c.ctype, c.ropdt = rng.choice([1, 2, VENDOR_REDUCE_SCATTER]), rng.choice([0x30, 0x75, 0x17, 0x80 | code])
            elif bad == "rm":
                c.ctype, c.rmode = rng.choice([1, 2, VENDOR_REDUCE_SCATTER]), rng.choice([5, 6, 8 | rm])
            return c

        def invoke(sq, c, gid=None):
            gid = rng.choice(mine) if gid is None else gid
            it = req(ReqCmd.BLOCK_COLL_INVOKE, invoke_addr(base, sq), c.pack())
            it.dst_id = gid
            n_w = len(mdl.writes)
            st = mdl.invoke(0, me, invoke_addr(base, sq), c.pack(), w.members(gid))
            sa = status_addr(c, base, w.amask)
            if st:
                check(sa, mdl.writes[n_w].data)
            return it, sa

        def drain():
            while mdl.queue[0]:
                job = mdl.queue[0].pop(0)
                n_w = len(mdl.writes)
                mdl.run(job, self.mread(), self.mwrite)
                ws = mdl.writes[n_w:]
                check(ws[-1].addr, ws[-1].data, outs=[x for x in ws if not x.status and self.mwrite(x.acc, x.addr) == 0])

        def scratch_outs(job):
            sw = BcSwitch(1, 128, w.amask)
            sw.sqs[0][job.sq] = Sq(quota=1, used=1)
            sw.run(job, self.mread(), self.mwrite)
            return sw.writes[-1].data, [x for x in sw.writes if not x.status and self.mwrite(x.acc, x.addr) == 0]

        for sq, k in ((sq_a, 3), (sq_a, 1), (sq_b, 2), (sq_e, w.cbq - 4), (sq_c, 1), (sq_d, 2)):
            out.append([alloc(sq, k)])                   # SQ A, duplicate A, B, too large, C, D
        out.append([invoke(sq_x, cb())[0]])              # unallocated
        bads = [("ctype", None), ("btype", None), ("rop", None), ("rm", None), (None, rng.choice(notmine))]
        if single:
            bads.append((None, rng.choice(single)))
        rng.shuffle(bads)
        std_kinds = [BROADCAST, REDUCE, ALL_REDUCE]
        v_kind = [VENDOR_SCATTER, VENDOR_GATHER, VENDOR_ALLGATHER, VENDOR_REDUCE_SCATTER][me % 4]
        a_st = []
        for k in range(3):
            if k < 2:
                for bad, gid in bads[k::2]:
                    out.append([invoke(sq_a, cb(bad=bad), gid)[0]])
            it, sa = invoke(sq_a, cb(kind=std_kinds[k], strided=bool((me + k) & 1)))
            out.append([it])
            a_st.append(sa)
        b_st = []
        for strided_v in (False, True):
            it, sa = invoke(sq_b, cb(kind=v_kind, strided=strided_v))
            out.append([it])
            b_st.append(sa)
        # SQ C: the second finds the SQ full, unless delays let the first end before it (then it runs)
        i1, _ = invoke(sq_c, cb(kind=ALL_REDUCE, long=True))
        c2 = cb()
        gid = rng.choice(mine)
        i2 = req(ReqCmd.BLOCK_COLL_INVOKE, invoke_addr(base, sq_c), c2.pack())
        i2.dst_id = gid
        n_w = len(mdl.writes)
        mdl.invoke(0, me, invoke_addr(base, sq_c), c2.pack(), w.members(gid))
        ok_data, outs = scratch_outs(Job(0, sq_c, me, w.members(gid), base, c2))
        check(status_addr(c2, base, w.amask), mdl.writes[n_w].data, alt=ok_data, outs=outs)
        out.append([i1, i2])
        # SQ D: Deallocate at once; each Collective completes or is terminated
        d_items = [invoke(sq_d, cb())[0] for _ in range(2)]
        d_jobs = [j for j in mdl.queue[0] if j.sq == sq_d]
        alts = [scratch_outs(j) for j in d_jobs]
        it, sa = dealloc(sq_d, False)
        n_w = len(mdl.writes)
        mdl.deallocate(0, me, dealloc_addr(sq_d, False), status_ptr_data(sa))
        term = mdl.writes[n_w:]
        for j, (ok_data, outs) in zip(d_jobs, alts):
            t = next(x for x in term if x.addr == status_addr(j.cb, j.base, w.amask))
            check(t.addr, t.data, alt=ok_data, outs=outs)
        check(sa, term[-1].data)
        out.append(d_items + [it])
        drain()
        # gated: A deallocated, then refused; B drained (DO = 1), then runs again
        for sq, do, sts in ((sq_a, False, a_st), (sq_b, True, b_st)):
            it, sa = dealloc(sq, do)
            mdl.deallocate(0, me, dealloc_addr(sq, do), status_ptr_data(sa))
            check(sa, mdl.writes[-1].data)
            gates[id(it)] = list(sts)
            out.append([it])
            it2, _ = invoke(sq, cb())
            gates[id(it2)] = [sa]
            out.append([it2])
        drain()
        return [(g, gates) for g in out]
