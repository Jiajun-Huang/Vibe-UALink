"""UPLI agent with In-Network Collectives (CS chapter 6): Collective Primitives through a switch.

IncAgent extends Agent:
  Originator  besides ordinary reads and writes, issues ReadReduce, WriteMulticast, WriteFullMulticast and
              AtomicNRMulticast to Groups (ReqDstPhysAccID = GroupID), and some that the switch must refuse
              (invalid group, not a member, one member, illegal ReduceOp/DataType or RoundMode, misaligned
              region). Expects one response per Collective, RspTypeInfo = COLLECTIVE (a Response's SrcPhysAccID
              has no function and compressed Responses drop it, so it is not checked):
              ReadReduce data and data errors from the Python model (ualink.inc.reduce), status reduced by
              Table 6-1; TARGET ABORT with zero data for the refused ones.
  Completer   accepts the replicas (DstPhysAccID = GroupID of a group it is in), checks them against what
              the switch must send (6.2.2: ReadReduce SrcPhysAccID = Requester, Attr = 0xFF, member ReqLen),
              answers with RspTypeInfo = COLLECTIVE. AtomicNR here adds each fully enabled element of
              OpSize (ReqAttr[3:2]) to memory (the operation itself is implementation defined).
Memory regions per Requester (in every memory): ordinary 0..5 (upli_agent.regions), multicast writes
0x80.., ReadReduce reads one shared never-written region (0xC0) so every member's data is known, and a
region (0xEE) where members answer with errors: ID 1 DECODE_ERROR, ID 3 TARGET_ABORT, ID 0 marks beat 0
with RdRspDataError.
"""
from __future__ import annotations

from collections import deque

from ualink._gen import ReqCmd, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.inc.reduce import (STATUS_OKAY, STATUS_TARGET_ABORT, beats_for, decode_ropdt, legal, read_reduce,
                               read_reduce_errors, reduce_status, rr_check, rr_member_len)
from upli_agent import ALL_BE, Agent, Memory, init_line, norm

COLLECTIVE = 2
INC_CMDS = (ReqCmd.READ_REDUCE, ReqCmd.WRITE_MULTICAST, ReqCmd.WRITE_FULL_MULTICAST, ReqCmd.ATOMIC_NR_MULTICAST)
BASE = 0x1_2345_6700_0000
RO = BASE + (0xC0 << 20)
BAD = BASE + (0xEE << 20)
BAD_STATUS = {1: 3, 3: 2}                      # member ID -> status it answers in the BAD region
BAD_DE = 0                                     # member ID that marks beat 0 with a data error there
LEGAL_ROPS = [c for c in range(128) if decode_ropdt(c) is not None]
SIZES = {0: 4, 1: 8, 2: 2, 3: 1}               # ReqAttr[3:2] -> atomic operand bytes


def inc_region(src_id):
    return BASE + (src_id << 28) + (0x80 << 20)


def atomic_add(mem, addr, data, be, sz):
    old = mem.read(addr)
    new = old
    for e in range(64 // sz):
        if all((be >> (e * sz + i)) & 1 for i in range(sz)):
            m = (1 << (8 * sz)) - 1
            sh = 8 * sz * e
            new = (new & ~(m << sh)) | ((((old >> sh) & m) + ((data >> sh) & m)) & m) << sh
    mem.lines[addr] = new


def member_image(member, p, addr, mlen):
    """The bytes a member returns for a replicated ReadReduce (its response beats, then zeros)."""
    line = addr & ~63
    nb = beats_for(addr, mlen)
    return b"".join(init_line((member, p), line + 64 * i).to_bytes(64, "little") for i in range(nb)).ljust(256,
                                                                                                         b"\0")


class IncAgent(Agent):
    """groups: GroupID -> member IDs (only valid entries); n_inc Collectives per port."""

    def __init__(self, dut, s, my_id, dst_ids, np, n_req, caps, rng, issued, groups, n_inc, **kw):
        super().__init__(dut, s, my_id, dst_ids, np, n_req, caps, rng, issued, **kw)
        self.groups = groups
        self.inc_to = {}                        # (member id, port) -> replicas it will get
        self.n_ok = self.n_abort = 0
        self.mc_addrs = {}                      # (member id, port) -> multicast-written lines
        mine = [g for g, m in groups.items() if my_id in m and len(m) >= 2]
        others = [g for g, m in groups.items() if my_id not in m] + [9]
        singles = [g for g, m in groups.items() if len(m) == 1]
        for p in range(np):
            inc = [self.gen_inc(p, n_req + i, mine, others, singles) for i in range(n_inc)]
            merged, ordinary = deque(), list(self.reqs[p])
            while inc or ordinary:
                src = inc if inc and (not ordinary or rng.random() < 0.5) else ordinary
                merged.append(src.pop(0))
            self.reqs[p] = merged

    # ------------------------------------------------------------------ Requests
    def gen_inc(self, p, tag, mine, others, singles):
        rng, me = self.rng, self.my_id
        kind = rng.choices(["rr", "wm", "wfm", "anr", "bad"], [45, 15, 15, 10, 15])[0]
        bad = None
        gid = rng.choice(mine)
        if kind == "bad":
            bad = rng.choice(["group", "group", "single", "rop", "align"] if singles else ["group", "rop", "align"])
            kind = "rr" if bad in ("rop", "align") else rng.choice(["rr", "wm", "anr"])
            if bad == "group":
                gid = rng.choice(others)
            elif bad == "single":
                gid = rng.choice(singles)
        vc = rng.getrandbits(2)
        if kind == "rr":
            code = rng.choice(LEGAL_ROPS)
            rm = rng.choice([0, 1, 2, 3, 4, 7]) if decode_ropdt(code).kind == "fadd" else 0
            if bad == "rop":
                code, rm = rng.choice([(0x30, 0), (0x75, 0), (0x17, 0), (0x40, 5), (0x41, 6), (0x05, 2)])
            op = decode_ropdt(code) or decode_ropdt(0x41)
            unit = max(4, op.osz)
            ob = unit * rng.randint(1, 256 // unit)
            a8 = unit * rng.randint(0, (256 - ob) // unit)    # ReqAddr is carried in doublewords
            if bad == "align":
                if op.osz == 8 and a8 + 4 + ob <= 256:
                    a8 += 4                                   # not on an element
                else:
                    ob, a8 = 256, 4 * rng.randint(1, 63)      # crosses the 256-byte block
            addr = (BAD if rng.random() < 0.2 else RO) + 256 * rng.randint(0, 15) + a8
            seed = rng.getrandbits(8)
            hdr = UpliReq(port_id=p, asi=0, auth_tag=0, src_phys_acc_id=(rm << 7) | code, dst_phys_acc_id=gid,
                          tag=tag, num_beats=0, addr=addr, cmd=ReqCmd.READ_REDUCE, len=ob // 4 - 1, attr=seed,
                          meta_data=rng.getrandbits(8), vc=vc, pool=0)
            beats = []
        else:
            nb = 1 if kind == "anr" else rng.randint(1, 4)
            addr = inc_region(me) + 256 * rng.randint(0, 7) + 64 * rng.randint(0, 4 - nb)
            cmd = {"wm": ReqCmd.WRITE_MULTICAST, "wfm": ReqCmd.WRITE_FULL_MULTICAST,
                   "anr": ReqCmd.ATOMIC_NR_MULTICAST}[kind]
            attr = (rng.getrandbits(2) << 2) if kind == "anr" else 0
            hdr = UpliReq(port_id=p, asi=0, auth_tag=0, src_phys_acc_id=me, dst_phys_acc_id=gid, tag=tag,
                          num_beats=nb - 1, addr=addr, cmd=cmd, len=16 * nb - 1, attr=attr,
                          meta_data=rng.getrandbits(8), vc=vc, pool=0)
            beats = [UpliOrigdata(port_id=p, data=rng.getrandbits(512),
                                  byte_en=ALL_BE if kind == "wfm" else rng.getrandbits(64), offset=i,
                                  last=int(i == nb - 1), error=0, vc=vc, pool=0) for i in range(nb)]
        members = sorted(self.groups.get(gid, ()))
        ok = gid in self.groups and me in members and len(members) >= 2
        if kind == "rr":
            op = decode_ropdt(hdr.src_phys_acc_id & 0x7F)
            ok = ok and legal(hdr.src_phys_acc_id & 0x7F, hdr.src_phys_acc_id >> 7) and rr_check(op, hdr.addr,
                                                                                                  hdr.len)
        rep = UpliReq.unpack(hdr.pack())                       # what every member must receive
        if kind == "rr" and ok:
            rep.src_phys_acc_id, rep.attr, rep.len = me, 0xFF, rr_member_len(op, hdr.len)
        self.issued[(me, p, tag)] = (norm(rep), [norm(b) for b in beats])
        self.n_exp[p] += 1
        if not ok:
            self.n_abort += 1
            nbeats = min(beats_for(hdr.addr, hdr.len), 4)
            self.expect[p][tag] = ("ta_rd", nbeats, gid) if kind == "rr" else ("ta_wr", 0, gid)
            return hdr, beats
        self.n_ok += 1
        for m in members:
            self.inc_to[(m, p)] = self.inc_to.get((m, p), 0) + 1
        if kind == "rr":
            imgs = [member_image(m, p, hdr.addr, rep.len) for m in members]
            bad_rgn = hdr.addr & ~0xFFFFF == BAD & ~0xFFFFF
            st = STATUS_OKAY
            for m in members:
                st = reduce_status(st, BAD_STATUS.get(m, 0) if bad_rgn else 0)
            errs = [{0} if bad_rgn and m == BAD_DE else set() for m in members]
            out = read_reduce(op, hdr.src_phys_acc_id >> 7, hdr.attr, hdr.addr, hdr.len, imgs)
            data = [int.from_bytes(out[64 * i:64 * i + 64], "little") for i in range(len(out) // 64)]
            why = (f"ROPDT {hdr.src_phys_acc_id & 0x7F:#04x} RoundMode {hdr.src_phys_acc_id >> 7} seed {hdr.attr} "
                   f"addr {hdr.addr:#x} len {hdr.len} members {members}")
            self.expect[p][tag] = ("rr", (data, st, read_reduce_errors(op, hdr.addr, hdr.len, errs), why), gid)
        else:
            for m in members:
                ref = self.ref.setdefault((m, p), Memory((m, p)))
                for i, b in enumerate(beats):
                    a = hdr.addr + 64 * i
                    if kind == "anr":
                        atomic_add(ref, a, b.data, b.byte_en, SIZES[(hdr.attr >> 2) & 3])
                    else:
                        ref.write(a, b.data, b.byte_en)
                    self.mc_addrs.setdefault((m, p), set()).add(a)
            self.expect[p][tag] = ("mw", 0, gid)
        return hdr, beats

    # ------------------------------------------------------------------ Completer
    def complete(self, p):
        while self.c_reqs[p]:
            h = self.c_reqs[p][0]
            if h.cmd not in INC_CMDS:
                return_now = self.complete_one(p, h)
            else:
                return_now = self.complete_inc(p, h)
            if return_now:
                return
            self.c_reqs[p].popleft()
            self.handled[p] += 1

    def complete_one(self, p, h):
        """An ordinary Request (as Agent.complete). -> True if its data has not all arrived."""
        sent_h, sent_b = self.issued[(h.src_phys_acc_id, p, h.tag)]
        assert h.dst_phys_acc_id == self.my_id, f"{self.s} port {p}: request for accelerator {h.dst_phys_acc_id}"
        assert norm(h) == sent_h, f"{self.s} port {p}: request changed in flight:\n sent {sent_h}\n got  {norm(h)}"
        nb = (h.len + 1) // 16
        common = dict(port_id=0, auth_tag=0, src_phys_acc_id=h.dst_phys_acc_id, dst_phys_acc_id=h.src_phys_acc_id,
                      tag=h.tag, status=0, rsp_type=0, vc=h.vc, pool=0)
        if h.cmd == ReqCmd.READ:
            self.rd_q[p].append([UpliRdrsp(num_beats=nb - 1, data=self.mem[p].read(h.addr + 64 * i), offset=i,
                                           last=int(i == nb - 1), data_error=0, **common) for i in range(nb)])
            return False
        if len(self.c_beats[p]) < h.num_beats + 1:
            return True
        for i in range(h.num_beats + 1):
            b = self.c_beats[p].popleft()
            assert norm(b) == sent_b[i], f"{self.s} port {p} tag {h.tag}: OrigData beat {i} changed"
            self.mem[p].write(h.addr + 64 * i, b.data, b.byte_en)
        self.wr_q[p].append(UpliWrrsp(**common))
        return False

    def complete_inc(self, p, h):
        sent_h, sent_b = self.issued[(h.src_phys_acc_id, p, h.tag)]
        gid = h.dst_phys_acc_id
        assert self.my_id in self.groups.get(gid, ()), f"{self.s} port {p}: replica for group {gid}, not a member"
        assert norm(h) == sent_h, f"{self.s} port {p}: replica differs:\n want {sent_h}\n got  {norm(h)}"
        common = dict(port_id=0, auth_tag=0, src_phys_acc_id=self.my_id, dst_phys_acc_id=h.src_phys_acc_id,
                      tag=h.tag, rsp_type=COLLECTIVE, vc=h.vc, pool=0)
        if h.cmd == ReqCmd.READ_REDUCE:
            bad = h.addr & ~0xFFFFF == BAD & ~0xFFFFF
            st = BAD_STATUS.get(self.my_id, 0) if bad else 0
            nb = beats_for(h.addr, h.len)
            line = h.addr & ~63
            self.rd_q[p].append([UpliRdrsp(num_beats=nb - 1, data=self.mem[p].read(line + 64 * i), offset=i,
                                           last=int(i == nb - 1), status=st,
                                           data_error=int(bad and self.my_id == BAD_DE and i == 0), **common)
                                 for i in range(nb)])
            return False
        if len(self.c_beats[p]) < h.num_beats + 1:
            return True
        for i in range(h.num_beats + 1):
            b = self.c_beats[p].popleft()
            assert norm(b) == sent_b[i], f"{self.s} port {p} tag {h.tag}: replica OrigData beat {i} changed"
            if h.cmd == ReqCmd.ATOMIC_NR_MULTICAST:
                atomic_add(self.mem[p], h.addr + 64 * i, b.data, b.byte_en, SIZES[(h.attr >> 2) & 3])
            else:
                self.mem[p].write(h.addr + 64 * i, b.data, b.byte_en)
        self.wr_q[p].append(UpliWrrsp(status=0, **common))
        return False

    # ------------------------------------------------------------------ Originator responses
    def on_rdrsp(self, b):
        p = b.port_id
        kind, want, gid = self.expect[p][b.tag] if len(self.expect[p][b.tag]) == 3 else (None, None, None)
        if kind not in ("rr", "ta_rd"):
            return super().on_rdrsp(b)
        where = f"{self.s} port {p} tag {b.tag} ({kind}, group {gid})"
        assert b.rsp_type == COLLECTIVE and b.dst_phys_acc_id == self.my_id, \
            f"{where}: {b}"
        got = self.rd_got[p].setdefault(b.tag, [])
        if kind == "rr":
            data, st, errs, why = want
            where += " " + why
        else:
            data, st, errs = [0] * want, STATUS_TARGET_ABORT, set()
        assert b.offset == len(got) and b.num_beats == len(data) - 1, f"{where}: beat {b.offset}/{b.num_beats}"
        assert b.status == st, f"{where}: status {b.status:#x}, expected {st:#x}"
        assert b.data_error == int(b.offset in errs), f"{where}: beat {b.offset} data error {b.data_error}"
        # a beat marked with a data error carries no defined data (the link may poison it)
        assert b.data_error or b.data == data[b.offset], (f"{where} beat {b.offset}: reduced data\n got  {b.data:#0130x}\n"
                                          f" want {data[b.offset]:#0130x}")
        got.append(b)
        if len(got) == len(data):
            assert b.last
            del self.expect[p][b.tag]
            self.done[p] += 1

    def on_wrrsp(self, w):
        p = w.port_id
        e = self.expect[p].get(w.tag)
        if e is None or len(e) != 3 or e[0] not in ("mw", "ta_wr"):
            return super().on_wrrsp(w)
        kind, _, gid = self.expect[p].pop(w.tag)
        where = f"{self.s} port {p} tag {w.tag} ({kind}, group {gid})"
        assert w.rsp_type == COLLECTIVE and w.dst_phys_acc_id == self.my_id, \
            f"{where}: {w}"
        assert w.status == (STATUS_OKAY if kind == "mw" else STATUS_TARGET_ABORT), f"{where}: status {w.status}"
        self.done[p] += 1


def connect_inc(agents):
    """Completer counts: ordinary Requests (upli_agent.connect) plus replicas."""
    for a in agents:
        for b in agents:
            for p in range(a.np):
                a.n_in[p] += b.sent_to.get((a.my_id, p), 0) + b.inc_to.get((a.my_id, p), 0)


def check_multicast_memory(agents):
    """Every line a multicast write or atomic touched holds what the Requesters' models say."""
    by_id = {a.my_id: a for a in agents}
    n = 0
    for a in agents:
        for (m, p), addrs in a.mc_addrs.items():
            for addr in addrs:
                assert by_id[m].mem[p].read(addr) == a.ref[(m, p)].read(addr), \
                    f"{by_id[m].s} port {p} line {addr:#x}: multicast data from {a.s} wrong"
                n += 1
    return n
