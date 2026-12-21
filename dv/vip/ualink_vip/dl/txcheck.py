"""Rule checker for the DL flits one DL transmits (before the channel), on the Python DL model (ualink.dl).

Checks (rule IDs in checks.py): CRC good (DL-TX-1), legal op (DL-TX-2), an explicit header at least every 7
flits (DL-TX-3), NOP flits all zero (DL-TX-4), sequence numbers continuous or announced by an explicit header
(DL-TX-5), replayed flits identical to the original (DL-TX-6), the stream of new payload flits unpacks under
the packing rules (DL-TX-7) and, with sent_tl given, carries exactly the TL flits handed to the DL, in order
(DL-TX-8).
"""
from __future__ import annotations

from ualink._gen import DlMcmd, DlOp
from ualink.dl.flit import DlFlit, DlRuleError, msg_field, msg_type
from ualink.dl.llr import seq_inc
from ualink.dl.packer import DlUnpacker

from .coverage import DlCoverage

VALID_MCMD = {int(DlMcmd.REQUEST), int(DlMcmd.ACK), int(DlMcmd.NACK), int(DlMcmd.PENDING)}


class DlTxChecker:
    """name: for messages; chk: a ualink_vip Checker (fail(rule, msg)); sent_tl: TL flits handed to the DL."""

    def __init__(self, name, chk, sent_tl=None, tl_chk=None):
        self.name, self.chk, self.sent_tl, self.tl_chk = name, chk, sent_tl, tl_chk
        self.cov = DlCoverage(name)
        self.reset(initial=True)
        self.gap_ok = False
        self.tl_out = []
        self.tl_count = 0
        self.msgs = []
        self.flits = self.payload = self.replayed = self.nops = 0
        self.hist = []

    def reset(self, initial: bool = False):
        """The DL went through a link reset: sequence numbers restart, flushed TL flits may be missing."""
        if not initial:
            self.cov.sample_reset()
        self.last_new = 511           # Tx_last_seq after reset
        self.cur = 511
        self.store = {}
        self.since_expl = 0
        self.unpacker = DlUnpacker()
        self.gap_ok = True
        if self.tl_chk is not None:
            self.tl_chk.on_link_reset()

    def fail(self, rule, msg):
        self.chk.fail(rule, f"{self.name}: {msg}")

    def flit(self, b: bytearray):
        f, ok = DlFlit.from_bytes(b)
        if not ok:
            self.fail("DL-TX-1", "transmitted flit with a bad CRC")
        h = f.hdr
        self.hist = (self.hist + [f"{h.op}{'P' if h.payload else 'n'}{h.seq}/{h.ack_req_seq}"])[-24:]
        if h.reserved_op():
            self.fail("DL-TX-2", f"reserved op {h.op}")
        if not h.explicit and h.ack_req_seq == 0:
            self.fail("DL-SEQ-1", f"command flit op {h.op} carries illegal ack_req_seq 0")
        elif h.explicit and h.seq == 0:
            self.fail("DL-SEQ-1", f"explicit flit op {h.op} carries illegal flitSeqNo 0")
        self.flits += 1
        prev_since = self.since_expl
        self.since_expl = 0 if h.explicit else self.since_expl + 1
        if self.since_expl >= 7:
            self.fail("DL-TX-3", f"no explicit flit header in 7 flits; recent: {' '.join(self.hist)}")
            self.since_expl = 0
        if not h.payload:
            self.nops += 1
            if any(f.sectors) or any(f.sh):
                self.fail("DL-TX-4", "NOP flit with a payload")
            self.cov.sample_flit(h, prev_since)
            return
        seq = h.seq if h.explicit else seq_inc(self.cur)
        if seq == 0:
            self.fail("DL-SEQ-1", f"payload flit sequence number 0 out of legal 1..511 range")
        if seq & 7 != h.seq & 7:
            self.fail("DL-TX-5", f"flitSeqLo {h.seq & 7} != {seq & 7} (cur {self.cur}, last new {self.last_new}); "
                      f"recent op/payload/seq/ackreq: {' '.join(self.hist)}")
        self.cur = seq
        key = (tuple(f.sh), tuple(f.sectors))
        if seq == seq_inc(self.last_new):
            self.last_new = seq
            self.store[seq] = key
            self.payload += 1
            try:
                tl, msgs = self.unpacker.unpack(f.sh, f.sectors)
            except DlRuleError as e:
                self.fail("DL-TX-7", f"packing rule broken: {e}")
                return
            has_alt = any(s & 1 for s in f.sh)
            self.cov.sample_flit(h, prev_since, is_replay=False, seq=seq, tl_count=len(tl), has_alt=has_alt)
            for d in msgs:
                mt = msg_type(d)
                if mt is None:
                    self.fail("DL-MSG-1", f"undefined DL message DWord {d:#010x}")
                else:
                    if msg_field(d, "compressed"):
                        self.fail("DL-MSG-1", f"{mt} message has compressed bit set ({d:#010x})")
                    if mt in ("CHANNEL", "LINK_WIDTH") and msg_field(d, "command") not in VALID_MCMD:
                        self.fail("DL-MSG-1", f"{mt} message has illegal command {msg_field(d, 'command')}")
                    self.cov.sample_msg(mt, d)
                self.msgs.append(mt)
            self.tl_count += len(tl)
            if self.tl_chk is not None:
                for raw, m in tl:
                    self.tl_chk.flit(raw, m)
            if self.sent_tl is not None:
                for v in tl:
                    self.match(v)
        elif seq not in self.store:
            self.fail("DL-TX-6", f"payload flit seq {seq} is neither new nor replayable")
        else:
            if self.store[seq] != key:
                self.fail("DL-TX-6", f"replayed flit {seq} differs from the original")
            self.replayed += 1
            self.cov.sample_flit(h, prev_since, is_replay=True, seq=seq)

    def match(self, v):
        i = self.tl_out[-1] + 1 if self.tl_out else 0
        if self.gap_ok:
            while i < len(self.sent_tl) and self.sent_tl[i] != v:
                i += 1
            self.gap_ok = False
        if i < len(self.sent_tl) and self.sent_tl[i] == v:
            self.tl_out.append(i)
        else:
            self.fail("DL-TX-8", "unexpected TL flit packed")

    def end_check(self):
        if self.tl_chk is not None:
            self.tl_chk.end_check()
