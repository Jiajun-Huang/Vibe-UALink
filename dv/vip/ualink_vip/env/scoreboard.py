"""Memory-consistency scoreboard for one UPLI interface, DUT-independent.

It needs no knowledge of the Completer's memory: per (destination, port, 64 B line) it keeps the bytes it
knows and, per byte, the write that last set it. Requests are applied in the order the monitor publishes
them (Req order per port, and one 256 B region stays on one port, CS 2.7.9), so a read sees every write
issued before it. Read data is compared only in the bytes the read asked for (ReqAddr / ReqLen / ReqAttr).

  write        its bytes become known, owned by the write; poisoned beats (OrigDataError) make them unknown
  error status the write had no effect: its bytes still owned by it become unknown
  atomic       AtomicR must return the old value of the target bytes; with atomic_model set (the env sets
               rules.vip_atomic when the Completer is the VIP's) the new value is known when every target
               byte was known and settled, else the target bytes become unknown
  read         a snapshot at publication, checked at the response; if a write it depends on has not been
               answered yet, when that write's response arrives (bytes of failed writes are skipped)
  error / DataError responses are not checked; unknown bytes are learned from the first good read.
"""
from __future__ import annotations

from pyuvm import uvm_component, uvm_subscriber

from ..checks import Checker
from ..upli import rules
from ..upli.drivers import be_mask

PENDING, OK, FAIL = 0, 1, 2


class _Tap(uvm_subscriber):
    def __init__(self, name, parent, fn):
        super().__init__(name, parent)
        self.fn = fn

    def write(self, t):
        self.fn(t)


class _Line:
    __slots__ = ("val", "known", "owner")

    def __init__(self):
        self.val, self.known, self.owner = 0, 0, [0] * 64


class UpliScoreboard(uvm_component):
    """Connect a monitor's req_ap to .req_export and rsp_ap to .rsp_export."""

    def build_phase(self):
        self.req_tap = _Tap("req_tap", self, self.on_req)
        self.rsp_tap = _Tap("rsp_tap", self, self.on_rsp)
        self.chk = Checker(self.logger, "scoreboard")
        self.lines = {}                 # (dst, port, line address) -> _Line
        self.wstate = {0: OK}           # write id -> PENDING / OK / FAIL (0: nobody)
        self.waiting = {}               # write id -> reads waiting for its response
        self.next_id = 1
        self.atomic_model = None        # (line, addr, attr, data, be) -> new line or None
        self.atomic_double = (2,)       # double-operand OpTypes (lanes of a double-operand atomic)
        self.skip_ids = ()              # GroupIDs and IDs nobody answers (set by the env from the cfg)
        self.skip_cmds = ()
        self.rsp_errors_ok = True       # set by the env from the interface's cfg
        self.poison_ok = True
        self.n_rd = self.n_wr = self.n_atomic = self.n_err_rsp = self.n_deferred = 0

    @property
    def req_export(self):
        return self.req_tap.analysis_export

    @property
    def rsp_export(self):
        return self.rsp_tap.analysis_export

    def line(self, it, i):
        k = (it.dst_id, it.port, rules.line_base(it.addr) + 64 * i)
        if k not in self.lines:
            self.lines[k] = _Line()
        return self.lines[k]

    # ------------------------------------------------------------------ requests, in publication order
    def snapshot(self, it, i, lanes):
        ln = self.line(it, i)
        return lanes, ln.val, ln.known, tuple(ln.owner)

    def modeled(self, it):
        """Memory traffic to one accelerator: not to a Group (collectives), not to the switch (Block Collective
        control), not to an ID nobody answers."""
        return rules.has_address(it.cmd) and it.cmd not in rules.BC_CMDS and it.dst_id not in self.skip_ids \
            and int(it.cmd) not in self.skip_cmds

    def on_req(self, it):
        if not self.modeled(it):
            return
        kind = rules.data_kind(it.cmd)
        if kind == "none":
            it.expect = [self.snapshot(it, i, rules.read_be(it.addr, it.ln, it.attr, i))
                         for i in range(it.rsp_beats or 0)]
        else:
            it.wid = self.next_id
            self.next_id += 1
            self.wstate[it.wid] = PENDING
            if kind == "atomic":
                self.apply_atomic(it)
            else:
                for i, b in enumerate(it.beats):
                    self.set_bytes(it, i, b.byte_en, None if b.error else b.data)
        if it.rsp is not None:
            self.on_rsp(it.rsp)

    def apply_atomic(self, it):
        b = it.beats[0]
        lanes = rules.vip_atomic_lanes(it.addr, it.attr, b.byte_en, self.atomic_double)
        snap = self.snapshot(it, 0, lanes)
        it.expect = [snap]
        new = None
        if self.atomic_model is not None and not b.error:
            m = be_mask(lanes)
            settled = all(self.wstate.get(snap[3][k]) == OK for k in range(64) if (lanes >> k) & 1)
            if snap[2] & m == m and settled:
                new = self.atomic_model(snap[1], it.addr, it.attr, b.data, b.byte_en)
        self.set_bytes(it, 0, lanes, new)

    def set_bytes(self, it, i, lanes, data):
        """The bytes of lanes in beat i now belong to it: known = data, or unknown when data is None."""
        ln, m = self.line(it, i), be_mask(lanes)
        if data is None:
            ln.known &= ~m
        else:
            ln.val = (ln.val & ~m) | (data & m)
            ln.known |= m
        for k in range(64):
            if (lanes >> k) & 1:
                ln.owner[k] = it.wid

    # ------------------------------------------------------------------ responses
    def on_rsp(self, r):
        it = r.req
        it.rsp = r
        kind = rules.data_kind(it.cmd)
        if not self.modeled(it) or getattr(it, "done", False):
            return
        if (kind == "none" and it.expect is None) or (kind != "none" and not hasattr(it, "wid")):
            return                      # response before the request was published: on_req comes back
        it.done = True
        bad = bool(r.status) or any(b.data_error for b in r.rd)
        self.n_err_rsp += bad
        if r.status and not self.rsp_errors_ok and not getattr(r, "abandoned", False):
            self.chk.fail("SB-RSP-1", f"status {r.status:#x}: {it}")
        if any(b.data_error for b in r.rd) and not self.poison_ok and not getattr(r, "abandoned", False):
            self.chk.fail("SB-RSP-1", f"DataError: {it}")
        if kind != "none":
            self.n_atomic += kind == "atomic"
            self.n_wr += kind == "write"
            self.resolve(it, FAIL if r.status else OK)
        if r.rd and not bad:
            self.check_read(r)

    def resolve(self, it, state):
        self.wstate[it.wid] = state
        if state == FAIL:
            for i in range(max(it.data_beats, 1)):
                ln = self.line(it, i)
                for k in range(64):
                    if ln.owner[k] == it.wid:
                        ln.known &= ~(0xFF << (8 * k))
        for r in self.waiting.pop(it.wid, []):
            self.check_read(r)

    def check_read(self, r):
        it = r.req
        for snap in it.expect:
            pend = [w for w in set(snap[3]) if self.wstate.get(w) == PENDING]
            if pend:
                self.n_deferred += 1
                self.waiting.setdefault(pend[0], []).append(r)
                return
        self.n_rd += 1
        for i, (lanes, val, known, owner) in enumerate(it.expect):
            b = next((x for x in r.rd if x.offset == i), None)
            if b is None:
                continue                # a missing beat is the monitor's (UPLI-DATA-2)
            m = be_mask(lanes) & known
            for k in range(64):
                if self.wstate.get(owner[k]) == FAIL:
                    m &= ~(0xFF << (8 * k))
            diff = (b.data ^ val) & m
            self.chk.expect(diff == 0, "SB-DATA-1", f"{it} beat {i}: bits {diff:#x} differ")
            if rules.data_kind(it.cmd) == "none":
                self.learn(it, i, lanes, owner, b.data)

    def learn(self, it, i, lanes, owner, data):
        """Unknown bytes still owned by the write they had in the snapshot take the read's value."""
        ln = self.line(it, i)
        for k in range(64):
            if (lanes >> k) & 1 and ln.owner[k] == owner[k] and not (ln.known >> (8 * k)) & 1:
                m = 0xFF << (8 * k)
                ln.val = (ln.val & ~m) | (data & m)
                ln.known |= m

    def check_phase(self):
        assert not self.chk.errors, f"{len(self.chk.errors)} scoreboard errors, first: {self.chk.errors[0]}"

    def report_phase(self):
        stuck = sum(len(v) for v in self.waiting.values())
        self.logger.info(f"scoreboard: {self.n_rd} reads checked ({self.n_deferred} deferred, {stuck} never "
                         f"resolved), {self.n_wr} writes and {self.n_atomic} atomics answered, "
                         f"{self.n_err_rsp} error responses, {len(self.chk.errors)} mismatches")
