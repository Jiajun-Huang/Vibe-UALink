"""Collective checker for a switch system (CS chapter 6). Connect every accelerator Originator monitor's
rsp_ap with watch_originator() and every Completer monitor's req_ap with watch_completer().

  COLL-RSP-1   a Collective's response: RspTypeInfo = COLLECTIVE back at its Requester, status reduced over
               the members (Table 6-1) or TARGET ABORT with zero data when refused, ReadReduce data and data
               error marks as the model reduces them; Block Collective Requests answered OKAY
  COLL-REP-1   every member gets exactly the replicas the switch must send (6.2.2: ReadReduce SrcPhysAccID =
               Requester, Attr = 0xFF, member ReqLen; writes unchanged), nobody else gets one
  COLL-MEM-1   every line a multicast write / AtomicNR touched holds what the Requesters' model says
  COLL-BLK-1   BlockRead / BlockWriteFull from the switch: at the member named, 256 B aligned, 256 B long,
               NumBeats / Attr right, carrying a Block Collective Request's ASI / MetaData / VC
  COLL-BLK-2   every status buffer as the model writes it (or the alternative outcome a race allows), and
               every output line of every successful Collective (data and data error marks) in every member
"""
from __future__ import annotations

from pyuvm import uvm_component

from ualink._gen import ReqCmd
from ualink.inc.block import BLOCK, invoke_status
from ualink.inc.reduce import STATUS_OKAY, STATUS_TARGET_ABORT

from ..checks import Checker
from ..env.tap import Tap
from .coverage import CollCoverage
from .seq import replica_sig
from .world import BC_CMDS, BLOCK_ACCESS, COLLECTIVE, INC_CMDS

ALL_BE = (1 << 64) - 1


class CollChecker(uvm_component):
    """Create in a build phase, then (still in it) watch(cfg) for every accelerator interface; in the
    connect phase connect the monitors to export(prefix)."""

    def __init__(self, name, parent, world, sec: bool = False):
        super().__init__(name, parent)
        self.w = world
        self.sec = bool(sec)
        self.taps = {}
        self.n_rsp = self.n_rep = self.n_blk = 0
        self.stats = {}

    def build_phase(self):
        self.chk = Checker(self.logger, "collectives")
        self.cov = CollCoverage("sw", sec=self.sec)

    def watch(self, cfg):
        me = cfg.my_id
        fn = (lambda r: self.on_rsp(me, r)) if cfg.role == "originator" else (lambda it: self.on_req(me, it))
        self.taps[cfg.prefix] = Tap(f"tap_{cfg.prefix}", self, fn)

    def export(self, prefix):
        return self.taps[prefix].analysis_export

    def fail(self, rule, msg):
        self.chk.fail(rule, msg)

    # ------------------------------------------------------------------ Requester side
    def on_rsp(self, me, r):
        m = r.req
        if int(m.cmd) not in [int(c) for c in INC_CMDS + BC_CMDS]:
            return
        p = m.port
        q = self.w.pending[(me, p)]
        it = next((x for x in q if x.tag == m.tag), None)
        if it is None:
            self.fail("COLL-RSP-1", f"{me} port {p}: response to {m}, nothing of that tag pending")
            return
        q.remove(it)
        self.n_rsp += 1
        kind, want, gid = it.coll
        where = f"{me} port {p} {kind} {m} (group {gid})"
        if kind == "bc":
            w = r.wr
            cb_bytes = m.beats[0].data.to_bytes(64, "little") if m.beats else None
            self.cov.sample_bc_req(m.cmd, cb_bytes)
            if w is None or w.rsp_type != 0 or w.status != 0:
                self.fail("COLL-RSP-1", f"{where}: {w}")
            return
        beats = r.rd if kind in ("rr", "ta_rd") else [r.wr]
        if any(b is None or b.rsp_type != COLLECTIVE or b.dst_phys_acc_id != me for b in beats):
            self.fail("COLL-RSP-1", f"{where}: not a COLLECTIVE response to the Requester: {beats}")
            return
        if kind in ("mw", "ta_wr"):
            st = want if kind == "mw" else STATUS_TARGET_ABORT
            self.cov.sample_inc_rsp(m.cmd, kind, m.src_field, r.wr.status, False)
            if r.wr.status != st:
                self.fail("COLL-RSP-1", f"{where}: status {r.wr.status}, expected {st}")
            return
        if kind == "rr":
            data, st, errs, why = want
            where += " " + why
        else:
            data, st, errs = [0] * want, STATUS_TARGET_ABORT, set()
        self.cov.sample_inc_rsp(m.cmd, kind, m.src_field, max(b.status for b in beats),
                                any(b.data_error for b in beats))
        if len(beats) != len(data):
            self.fail("COLL-RSP-1", f"{where}: {len(beats)} beats, expected {len(data)}")
            return
        for i, b in enumerate(beats):
            if b.status != st:
                self.fail("COLL-RSP-1", f"{where}: beat {i} status {b.status:#x}, expected {st:#x}")
            if b.data_error != int(i in errs):
                self.fail("COLL-RSP-1", f"{where}: beat {i} data error {b.data_error}")
            # a beat marked with a data error carries no defined data
            if not b.data_error and b.data != data[i]:
                self.fail("COLL-RSP-1", f"{where} beat {i}: reduced data\n got  {b.data:#0130x}\n want {data[i]:#0130x}")

    # ------------------------------------------------------------------ member side
    def on_req(self, me, it):
        cmd = int(it.cmd)
        if cmd in [int(c) for c in INC_CMDS]:
            self.replica(me, it)
        elif cmd in [int(c) for c in BLOCK_ACCESS]:
            self.block_req(me, it)

    def replica(self, me, it):
        p, gid = it.port, it.dst_id
        if me not in self.w.groups.get(gid, ()):
            self.fail("COLL-REP-1", f"{me} port {p}: replica for group {gid}, not a member: {it}")
            return
        beats = tuple((b.data, b.byte_en) for b in it.beats)
        sig = replica_sig(it.cmd, it.src_id, gid, it.addr, it.ln, it.attr, it.meta, it.vc, beats)
        q = self.w.replicas[(me, p)]
        if sig in q:
            q.remove(sig)
            self.n_rep += 1
        else:
            self.fail("COLL-REP-1", f"{me} port {p}: unexpected or changed replica {it}")

    def block_req(self, me, it):
        h = it.hdr
        where = f"{me} port {it.port}: {it}"
        ok = it.dst_id == me and it.addr % BLOCK == 0 and it.ln == 63 and \
            (it.src_id, h.asi, h.meta_data, h.vc) in self.w.bc_ctx
        if int(it.cmd) == ReqCmd.BLOCK_READ:
            ok = ok and h.num_beats == 0 and h.attr == 0xFF
        else:
            ok = ok and h.num_beats == 3 and h.attr == 0 and all(
                b.offset == i and b.last == int(i == 3) and b.byte_en == ALL_BE for i, b in enumerate(it.beats))
        self.n_blk += 1
        self.cov.sample_block_access(it.cmd)
        if not ok:
            self.fail("COLL-BLK-1", where)

    # ------------------------------------------------------------------ end
    def status_seen(self):
        """Every status buffer the programs expect has been written (BcSeq programs are complete)."""
        return all(c["addr"] in self.w.st_seen[k] for k, cs in self.w.checks.items() for c in cs)

    def check_phase(self):
        if not self.stats:
            self.final()
        assert not self.chk.errors, f"{len(self.chk.errors)} collective errors, first: {self.chk.errors[0]}"

    def final(self):
        """End of test checks (call once the traffic has drained); sets stats for the switch counters."""
        w = self.w
        for k, q in w.pending.items():
            for it in q:
                self.fail("COLL-RSP-1", f"{k}: no response to {it}")
        for k, q in w.replicas.items():
            if q:
                self.fail("COLL-REP-1", f"member {k}: {len(q)} replicas never arrived, first {q[0][:4]}")
        n_mc = 0
        for (m, p), lines in w.mc_lines.items():
            for a in lines:
                n_mc += 1
                if w.mem[(m, p)].read(a) != w.ref[(m, p)].read(a):
                    self.fail("COLL-MEM-1", f"member {m} port {p} line {a:#x}: multicast data wrong")
        n_st, n_lines, n_ok, n_fail = self.check_block()
        self.stats = dict(inc_ok=w.n_ok, inc_abort=w.n_abort, bc_ok=n_ok, bc_fail=n_fail)
        self.logger.info(f"collectives: {self.n_rsp} responses, {self.n_rep} replicas, {n_mc} multicast lines, "
                         f"{self.n_blk} Block requests, {n_st} status buffers ({n_ok} completed, {n_fail} refused / "
                         f"failed / terminated), {n_lines} output lines")

    def check_block(self):
        w = self.w
        n_st = n_lines = n_ok = n_fail = 0
        ok_status = invoke_status()
        for (me, p), cs in w.checks.items():
            mem = w.mem[(me, p)]
            for c in cs:
                got = b"".join(mem.read(c["addr"] + 64 * i).to_bytes(64, "little") for i in range(4))
                where = f"{me} port {p} status buffer {c['addr']:#x}"
                if got != c["want"]:
                    if c["alt"] is None or got != c["alt"]:
                        self.fail("COLL-BLK-2", f"{where}:\n got  {got[:16].hex()}\n want {c['want'][:16].hex()}")
                        continue
                    outs = c["outs"]
                else:
                    outs = c["outs"] if c["alt"] is None else []
                n_st += 1
                self.cov.sample_bc_status(got)
                if got == ok_status:
                    n_ok += 1
                elif got[0] != 0x80:                    # all but a successful Allocate / Deallocate
                    n_fail += 1
                for x in outs:
                    mm = w.mem[(x.acc, p)]
                    for i in range(4):
                        line = x.addr + 64 * i
                        e = w.err_line[(x.acc, p)].get(line)
                        if e != int(i in x.errs):
                            self.fail("COLL-BLK-2", f"{where}: member {x.acc} line {line:#x} data error {e}, {x.errs}")
                        elif not e and mm.read(line) != int.from_bytes(x.data[64 * i:64 * i + 64], "little"):
                            self.fail("COLL-BLK-2", f"{where}: member {x.acc} port {p} line {line:#x} wrong data")
                        n_lines += 1
        return n_st, n_lines, n_ok, n_fail
