"""Link level replay (DL spec 2.6): the Rx and Tx flags, counters and rules of one DL, one for one.

Rule methods are named after the spec sections:
  rx_flit      2.6.6.2 Rx Ingress Rules, 2.6.6.3 Ack / Replay Request processing, 2.6.6.4 Enqueuing
  tx_flit      2.6.6.5 Tx Enqueue, 2.6.6.6 Tx Source Flit, 2.6.6.7 Tx Scheduling, 2.6.6.8 forward progress,
               2.6.6.11 replay rate after an unfold
Sequence numbers run 1..511 and wrap 511 -> 1 (2.6.6.1, dl_notes D3).
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .._gen import DlOp
from .flit import FlitHdr

SEQ_DEFAULT = 0x1FF


def seq_inc(s: int, n: int = 1) -> int:
    """s + n on the 1..511 ring (511 wraps to 1)."""
    return (s - 1 + n) % 511 + 1


def m511(x: int) -> int:
    return x % 511


@dataclass
class LlrConfig:
    replay_depth: int = 32        # Tx replay buffer entries (< 255, 2.6.6.5)
    replay_limit: int = 50        # Rx_replay_limit (2.6.4.6)
    ack_timeout: int = 1 << 20    # Tx_ack_time_out in flit times (2.6.5.8)


@dataclass
class Llr:
    cfg: LlrConfig = field(default_factory=LlrConfig)
    # Rx (2.6.4)
    rx_last_seq_calc: int = SEQ_DEFAULT
    rx_last_ack: int = SEQ_DEFAULT
    rx_bad_crc_count: int = 0
    rx_unexpected_count: int = 0
    rx_ambiguous: bool = False
    rx_replay: bool = False
    rx_replay_ignore_count: int = 0
    # Tx (2.6.5)
    tx_replay_req_seq_no: int = 0
    tx_replay_req_count: int = 0
    tx_last_seq: int = SEQ_DEFAULT
    tx_replay: bool = False
    tx_first_replay: bool = False
    tx_explicit_count: int = 7
    tx_ack_counter: int = 0
    timed_out: bool = False
    # Tx replay buffer: (seq, payload) oldest first; replay_next = index of the next flit to replay
    buf: deque = field(default_factory=deque)
    replay_next: int = 0
    # Link Folding (2.6.6.11, dl_notes D28), set by the user of the model
    folded: bool = False          # the link is not at its full width
    paced: bool = False           # flits chosen now may go out at full width
    folded_seqs: set = field(default_factory=set)   # entries of buf created at a folded width
    gap: bool = False             # the next Tx flit is a NOP
    group: int = 0                # code-word group of the current Tx flit
    req_group: int | None = None  # group of the last Replay Request sent
    # statistics / logs
    errors: list[str] = field(default_factory=list)
    stats: dict = field(default_factory=lambda: dict(bad_crc=0, replays=0, replay_reqs=0, enq=0, ambiguous=0))

    # ------------------------------------------------------------------ Rx
    def rx_flit(self, hdr: FlitHdr | None, crc_ok: bool) -> bool:
        """Process one received DL flit. hdr = None for a flit that failed FEC / was bad on the PL.
        Returns True if a payload flit is enqueued (passed on to unpacking)."""
        self.rx_replay_ignore_count = max(0, self.rx_replay_ignore_count - 1)
        if hdr is None or not crc_ok or hdr.reserved_op():
            self.rx_bad_crc_count = min(7, self.rx_bad_crc_count + 1)
            if self.rx_bad_crc_count >= 7 and not self.rx_ambiguous:
                self.rx_ambiguous = True
                self.stats["ambiguous"] += 1
            if self.rx_replay:
                self._unexpected()
            self.stats["bad_crc"] += 1
            return False
        if not hdr.explicit:
            if hdr.ack_req_seq == 0:
                self.errors.append("command flit with ackReqSeq 0")
                return False
            self._ack_or_replay(hdr)
        elif hdr.seq == 0:
            self.errors.append("explicit flit with flitSeqNo 0")
            return False
        return self._enqueue(hdr)

    def _unexpected(self) -> None:
        self.rx_unexpected_count = min(255, self.rx_unexpected_count + 1)
        if self.rx_unexpected_count >= self.cfg.replay_limit:
            self.tx_replay_req_count = 3
            self.rx_unexpected_count = 0

    def _ack_or_replay(self, h: FlitHdr) -> None:
        a = h.ack_req_seq
        if h.op == DlOp.REQ:
            if self.rx_replay_ignore_count != 0:
                return
            if m511(a - self.rx_last_ack - 1) <= 254 and m511(self.tx_last_seq - a) <= 254:
                self.tx_replay = True
                self.tx_first_replay = True
                self.rx_replay_ignore_count = 12
                self.replay_next = m511(a - self.rx_last_ack - 1)   # index of seq a in buf
                self.stats["replays"] += 1
            else:
                self.errors.append(f"unexpected replay request {a}")
        elif h.op == DlOp.ACK:
            if m511(a - self.rx_last_ack) <= 255 and m511(self.tx_last_seq - a) <= 255:
                n = m511(a - self.rx_last_ack)
                self.rx_last_ack = a
                for _ in range(n):
                    self.folded_seqs.discard(self.buf.popleft()[0])
                if self.tx_replay and n > self.replay_next:
                    self.tx_first_replay = True      # acked flits are skipped: label the jump (dl_notes D14)
                self.replay_next = max(0, self.replay_next - n)
                if n:
                    self.tx_ack_counter = self.cfg.ack_timeout
            else:
                self.errors.append(f"unexpected ack {a}")

    def _enqueue(self, h: FlitHdr) -> bool:
        if h.explicit:
            calc = h.seq
        else:
            d = (h.seq - (self.rx_last_seq_calc & 7)) % 8
            if d == 0 and h.payload:
                d = 8
            calc = (self.rx_last_seq_calc + d) % 512
        if h.explicit or (not self.rx_ambiguous and not self.rx_replay):
            if (not h.payload and calc == self.rx_last_seq_calc) or \
               (h.payload and calc == seq_inc(self.rx_last_seq_calc)):
                self.rx_unexpected_count = 0
                self.rx_last_seq_calc = calc
                self.rx_replay = self.rx_ambiguous = False
                self.rx_bad_crc_count = 0
                if h.payload:
                    self.stats["enq"] += 1
                return h.payload
            if not self.rx_replay:
                self.tx_replay_req_count = 3
                self.rx_replay = True
                self.rx_unexpected_count = 0
            else:
                self._unexpected()
        elif self.rx_replay:
            self._unexpected()
        return False

    # ------------------------------------------------------------------ Tx
    def can_accept(self) -> bool:
        """2.6.6.5: TxReplay may take a new payload flit."""
        return not self.tx_replay and len(self.buf) < min(self.cfg.replay_depth, 254)

    def tx_flit(self, new_group: bool, stream: Any | None) -> tuple[FlitHdr, Any | None, bool]:
        """Choose and label the next Tx flit. stream = the payload the DL stream offers (None = NOP),
        only taken when can_accept(). Returns (header, payload or None for NOP, payload_taken)."""
        if new_group:
            self.group += 1
        taken = False
        # 2.6.6.6 Tx Source Flit Rules
        pend = self.tx_replay and self.replay_next < len(self.buf)
        if self.gap:                                     # 2.6.6.11: repeats the number replayed last
            self.gap = replayed = False
            self.tx_replay = pend
            seq, payload = seq_inc(self.rx_last_ack, self.replay_next) if pend else self.tx_last_seq, None
        elif pend:
            seq, payload = self.buf[self.replay_next]
            self.replay_next += 1
            replayed = True
            self.gap = self.paced and seq in self.folded_seqs
            if self.replay_next >= len(self.buf):
                self.tx_replay = False
        else:
            self.tx_replay = False
            replayed = False
            if stream is not None and self.can_accept():
                self.tx_last_seq = seq_inc(self.tx_last_seq)
                seq, payload, taken = self.tx_last_seq, stream, True
                if not self.buf:
                    self.tx_ack_counter = self.cfg.ack_timeout       # dl_notes D7
                self.buf.append((seq, payload))
                if self.folded:
                    self.folded_seqs.add(seq)
            else:
                seq, payload = self.tx_last_seq, None
        is_payload = payload is not None
        # 2.6.6.7 Tx Scheduling
        self.tx_explicit_count = max(0, self.tx_explicit_count - 1)
        if self.tx_first_replay:
            self.tx_first_replay = False
            self.tx_explicit_count = 7
            hdr = FlitHdr(DlOp.RPY if replayed else DlOp.ORG, is_payload, seq)   # dl_notes D13
        elif self.tx_explicit_count <= 0:
            self.tx_explicit_count = 7
            hdr = FlitHdr(DlOp.RPY if replayed else DlOp.ORG, is_payload, seq)   # dl_notes D13
        elif self.tx_replay_req_count > 0 and self.req_group != self.group:
            if self.tx_replay_req_count == 3:
                self.tx_replay_req_seq_no = seq_inc(self.rx_last_seq_calc)
            self.tx_replay_req_count -= 1
            self.req_group = self.group
            self.stats["replay_reqs"] += 1
            hdr = FlitHdr(DlOp.REQ, is_payload, seq, self.tx_replay_req_seq_no)
        else:
            hdr = FlitHdr(DlOp.ACK, is_payload, seq, self.rx_last_seq_calc)
        # 2.6.6.8 Tx forward progress
        if self.buf:
            self.tx_ack_counter = max(0, self.tx_ack_counter - 1)
            if self.tx_ack_counter == 0:
                self.timed_out = True
        return hdr, payload, taken
