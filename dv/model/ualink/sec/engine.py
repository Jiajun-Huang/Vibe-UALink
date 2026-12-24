"""UALinkSec engine of one accelerator UALink port (CS 8.5.7), transaction level.

It sits on the port's UPLI between the accelerator and the station:

* from_acc(t): a transaction from the accelerator (a request with its data beats from the Originator, or a
  response from the Completer). Returns the protected transactions to send (the transaction itself, then
  any KeyDerive message the transaction made due).
* from_wire(t): a transaction from the station. Returns (to_acc, to_wire): the decrypted transaction for
  the accelerator, and the engine's own KeyDerive messages / responses to send.

State per peer accelerator (one "UALink security resource", 8.5.7.8), separately for TX (to the peer) and
RX (from the peer): the derived key in use per stream, the precomputed next key, the epoch, the IV counter
per stream and the master key the peer pair uses. The KeyDerive handshake (Figures 8-7, 8-9, 8-10):

  A TX (key A->B due)          B RX
  KEYROLL_REQ  (req stream)  -> switch req stream; WrRsp back; KEYROLL_RDRSP request to A
  RdRsp (rd stream), switch  -> switch rd stream; KEYROLL_WRRSP request to A
  WrRsp (wr stream), switch  -> switch wr stream; precompute the next key

Accelerator-switch link protection for collectives (CS 8.6) is one more resource, LNK, with the INC master
keys: SecPort(link=IncLink(...)). A switch port (link.switch) has only that one: it handles the collective
transactions and lets everything else pass as it is, protected end to end between the accelerators.

Decisions are in docs/spec_notes/sec_notes.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from . import crypto as c
from .fields import (ADDR_ENC_MASK, DT_ACC, DT_SWITCH, INC_CMDS, KEYROLL_RDRSP, KEYROLL_REQ, KEYROLL_WRRSP, STREAM_RDRSP, STREAM_REQ,
                     STREAM_WRRSP, WRITE_MSG, Beat, Req, Rsp, addr_from_msg, has_be, iv_acc, iv_link,
                     kdf_context, kdf_context_link,
                     rdrsp_aad_all, rdrsp_msg, req_aad_all, req_msg, req_msg_mask, wrrsp_aad)

# Tags the engine reserves for its own requests (8.5.7.4.1 note): the top 64. Each peer (by its index in the
# peer list) has one per KeyDerive message type, so the responses of concurrent flows to different peers
# can be told apart (sec_notes S7).
SEC_TAG_BASE = 0x7C0


def sec_tag(peer_idx: int, typ: int) -> int:
    return 0x7FF - 3 * peer_idx - (3 - typ)


def tag_type(tag: int) -> int:
    """KeyDerive message type of one of our reserved tags."""
    return 3 - (0x7FF - tag) % 3
ATTR_SWAP = 1
ATTR_INC = 2                      # KeyInfo[1] (Table 2-14): a KeyRoll for an INC switch (8.7)
LNK = "link"                      # the resource of the device at the other end of the link (8.6)
LNK_TAG_IDX = 20                  # its KeyDerive tags: 0x7C1 - 0x7C3 (S14)
RSP_COLLECTIVE = 2


@dataclass
class SecCfg:
    enc: bool = True
    auth: bool = True
    pcrc: bool = False
    threshold: int = (1 << 32) - 1       # transactions per derived key before a KeyDerive flow


@dataclass
class Txn:
    kind: str                     # "req", "rdrsp", "wrrsp"
    hdr: Req | Rsp
    beats: list[Beat] = field(default_factory=list)
    inc: bool = field(default=False, compare=False)   # switch port, from_acc: a Response of an INC engine


@dataclass
class IncLink:
    """Link protection of collective traffic (8.6): the neighbour's device ID and port, the INC master keys."""
    neighbour: int
    port: int
    master: list[bytes]
    switch: bool = False          # this port is the switch's


class SecError(Exception):
    pass


@dataclass
class Dir:
    """One direction of one peer pair: TX (we -> peer) or RX (peer -> we)."""
    mk: int = 0                   # index of the master key this pair derives from (0 / 1)
    epoch: int = 0
    key: list = field(default_factory=lambda: [b""] * 3)   # key in use per stream
    nxt: bytes = b""              # precomputed key of the next derivation
    nxt_swap: bool = False        # the precomputed key is the one after a master key swap
    ctr: list = field(default_factory=lambda: [0] * 3)
    used: int = 0                 # transactions on the current derived key (TX)
    stage: int = 0                # handshake: 0 idle, 1 req switched, 2 rd switched
    failed: bool = False          # RX: integrity failure, source stopped
    held: list = field(default_factory=list)   # RX: request stream held during an unfinished flow


class SecPort:
    def __init__(self, acc_id: int, port_num: int, peers: list[int], master: list[bytes], cfg: SecCfg,
                 vc_iv: int = 0, link: IncLink | None = None):
        self.id, self.port, self.cfg, self.vc = acc_id, port_num, cfg, vc_iv
        self.master = list(master)                 # [active, alternate]
        self.peer_port = {}                        # RX: source port number per peer (programmed)
        self.peer_idx = {p: i for i, p in enumerate(peers)}
        assert len(peers) <= LNK_TAG_IDX
        self.link = link
        self.is_switch = link is not None and link.switch
        assert not (self.is_switch and peers), "a switch has no end-to-end keys"
        res = [*peers, LNK] if link else list(peers)
        if link:
            self.peer_idx[LNK] = LNK_TAG_IDX
        self.tx = {p: Dir() for p in res}
        self.rx = {p: Dir() for p in res}
        self.swap_pending: set[int] = set()        # TX peers still to get the swap bit
        self.tag_peer: dict[int, int] = {}         # outstanding request tag -> destination (8.5.1.1)
        self.stats = {"enc": 0, "dec": 0, "rolls": 0, "auth_fail": 0, "swaps": 0, "inc_err": 0}
        self.events: list[str] = []

    # ------------------------------------------------------------ keys
    def _kdf(self, mk: int, src: int, dst: int, port: int, epoch: int) -> bytes:
        return c.kdf(self.master[mk], kdf_context(src, dst, port, self.vc, epoch))

    def _dev(self, p) -> int:
        return self.link.neighbour if p is LNK else p

    def _link_types(self) -> tuple[int, int]:
        """Device type of the source: (what we send, what we receive)."""
        return (DT_SWITCH, DT_ACC) if self.is_switch else (DT_ACC, DT_SWITCH)

    def _tx_iv(self, p, stream: int, ctr: int) -> bytes:
        if p is LNK:
            return iv_link(self._link_types()[0], self.id, self.link.neighbour, self.port, stream, self.vc, ctr)
        return iv_acc(self.id, p, self.port, stream, self.vc, ctr)

    def _rx_iv(self, p, stream: int, ctr: int) -> bytes:
        if p is LNK:
            return iv_link(self._link_types()[1], self.link.neighbour, self.id, self.link.port, stream, self.vc, ctr)
        return iv_acc(p, self.id, self.peer_port.get(p, 0), stream, self.vc, ctr)

    def _tx_key(self, p: int, d: Dir, epoch: int, mk: int) -> bytes:
        if p is LNK:
            return c.kdf(self.link.master[mk], kdf_context_link(self._link_types()[0], self.id, self.link.neighbour,
                                                                self.port, self.vc, epoch))
        return self._kdf(mk, self.id, p, self.port, epoch)

    def _rx_key(self, p: int, d: Dir, epoch: int, mk: int) -> bytes:
        if p is LNK:
            return c.kdf(self.link.master[mk], kdf_context_link(self._link_types()[1], self.link.neighbour, self.id,
                                                                self.link.port, self.vc, epoch))
        return self._kdf(mk, p, self.id, self.peer_port.get(p, 0), epoch)

    def enable(self, peer_ports: dict[int, int]):
        """Initial derivation (8.5.8): epoch 0 from the active master key, next epoch precomputed."""
        self.peer_port = dict(peer_ports)
        for p, d in self.tx.items():
            d.key = [self._tx_key(p, d, 0, d.mk)] * 3
            d.nxt = self._tx_key(p, d, 1, d.mk)
        for p, d in self.rx.items():
            d.key = [self._rx_key(p, d, 0, d.mk)] * 3
            d.nxt = self._rx_key(p, d, 1, d.mk)

    def request_swap(self):
        """SW key swap (8.5.7.4.2): every TX pair's next derivation uses the alternate master key."""
        self.swap_pending = set(self.tx)
        for p, d in self.tx.items():
            if d.stage == 0:
                d.nxt, d.nxt_swap = self._tx_key(p, d, 0, d.mk ^ 1), True
                d.used = self.cfg.threshold       # force the flow now

    # ------------------------------------------------------------ GCM on one transaction
    def _gcm(self, key: bytes, iv: bytes, aad: bytes, pt_or_ct: bytes, encrypt: bool,
             mask: bytes | None = None) -> tuple[bytes, int]:
        """mask: the MSG bits that are fields; padding bits stay 0 in the ciphertext too (S4)."""
        rks = c.aes256_round_keys(key)
        n = len(pt_or_ct)
        mask = mask or bytes([0xFF]) * n
        extra = 4 if (self.cfg.pcrc and self.cfg.auth) else 0
        ks = c.keystream(rks, iv, n + extra)
        out = bytes((a ^ b) & m for a, b, m in zip(pt_or_ct, ks, mask)) if self.cfg.enc else pt_or_ct
        if not self.cfg.auth:
            return out, 0
        ct = out if encrypt else pt_or_ct
        pt = pt_or_ct if encrypt else out
        if extra:
            ecrc = (c.pcrc(pt) ^ int.from_bytes(ks[n:], "little")).to_bytes(4, "little")
            ct = ct + ecrc
        return out, int.from_bytes(c.gcm_tag(rks, iv, aad, ct, 8), "big")

    @staticmethod
    def _apply_req(r: Req, beats: list[Beat], msg: bytes) -> tuple[Req, list[Beat]]:
        """Put the (de/en)crypted MSG back into the request fields."""
        pos, out = 0, []
        r = replace(r)
        if not beats:
            r.addr = addr_from_msg(r.addr, msg[:4])
            return r, out
        for i, b in enumerate(beats):
            b = replace(b)
            if not b.poison:
                b.data = int.from_bytes(msg[pos:pos + 64], "little")
                pos += 64
            if i == 0:
                r.addr = addr_from_msg(r.addr, msg[pos:pos + 4])
                pos += 4
            if has_be(r.cmd):
                b.byte_en = int.from_bytes(msg[pos:pos + 8], "little")
                pos += 8
            out.append(b)
        return r, out

    @staticmethod
    def _poison_clear(beats: list[Beat]) -> list[Beat]:
        return [replace(b, data=0) if b.poison else b for b in beats]

    def _protect(self, t: Txn, peer: int, stream: int, d: Dir) -> Txn:
        iv = self._tx_iv(peer, stream, d.ctr[stream])
        key = d.key[stream]
        d.ctr[stream] += 1
        self.stats["enc"] += 1
        if t.kind == "req":
            beats = self._poison_clear(t.beats)
            ct, tag = self._gcm(key, iv, req_aad_all(t.hdr, beats), req_msg(t.hdr, beats), True,
                                req_msg_mask(t.hdr, beats))
            r, beats = self._apply_req(t.hdr, beats, ct)
            r.auth_tag = tag
            return Txn("req", r, beats)
        if t.kind == "rdrsp":
            r = replace(t.hdr, beats=self._poison_clear(t.hdr.beats))
            ct, tag = self._gcm(key, iv, rdrsp_aad_all(r), rdrsp_msg(r), True)
            r.beats = self._put_rd(r.beats, ct)
            r.auth_tag = tag
            return Txn("rdrsp", r)
        r = replace(t.hdr)
        _, r.auth_tag = self._gcm(key, iv, wrrsp_aad(r), b"", True)
        return Txn("wrrsp", r)

    @staticmethod
    def _put_rd(beats: list[Beat], msg: bytes) -> list[Beat]:
        out, pos = [], 0
        for b in beats:
            if not b.poison:
                b = replace(b, data=int.from_bytes(msg[pos:pos + 64], "little"))
                pos += 64
            out.append(b)
        return out

    def _unprotect(self, t: Txn, peer: int, stream: int, d: Dir) -> Txn | None:
        iv = self._rx_iv(peer, stream, d.ctr[stream])
        key = d.key[stream]
        d.ctr[stream] += 1
        self.stats["dec"] += 1
        if t.kind == "req":
            pt, tag = self._gcm(key, iv, req_aad_all(t.hdr, t.beats), req_msg(t.hdr, t.beats), False,
                                req_msg_mask(t.hdr, t.beats))
            r, beats = self._apply_req(t.hdr, t.beats, pt)
            out = Txn("req", replace(r, auth_tag=0), beats)
            got = t.hdr.auth_tag
        elif t.kind == "rdrsp":
            pt, tag = self._gcm(key, iv, rdrsp_aad_all(t.hdr), rdrsp_msg(t.hdr), False)
            out = Txn("rdrsp", replace(t.hdr, beats=self._put_rd(t.hdr.beats, pt), auth_tag=0))
            got = t.hdr.auth_tag
        else:
            _, tag = self._gcm(key, iv, wrrsp_aad(t.hdr), b"", False)
            out = Txn("wrrsp", replace(t.hdr, auth_tag=0))
            got = t.hdr.auth_tag
        if self.cfg.auth and tag != got:
            d.failed = True
            self.stats["auth_fail"] += 1
            self.events.append(f"integrity failure from {peer} on stream {stream}")
            return None
        return out

    # ------------------------------------------------------------ messages
    def _keyroll_req(self, peer: int, typ: int, attr: int = 0) -> Txn:
        if peer is LNK and not self.is_switch:
            attr |= ATTR_INC
        r = Req(src=self.id, dst=self._dev(peer), tag=sec_tag(self.peer_idx[peer], typ), num_beats=0, addr=0,
                cmd=WRITE_MSG, meta=typ, attr=attr, vc=0)
        return Txn("req", r, [Beat(data=0, byte_en=(1 << 64) - 1, offset=0, last=1, vc=0)])

    def _kr_rsp(self, peer, tag: int, **kw) -> Rsp:
        return Rsp(src=self.id, dst=self._dev(peer), tag=tag, status=0, vc=0,
                   rsp_type=RSP_COLLECTIVE if peer is LNK else 0, **kw)

    def _send(self, t: Txn, peer: int, stream: int) -> Txn:
        if t.kind == "req":
            self.tag_peer[t.hdr.tag] = peer
        return self._protect(t, peer, stream, self.tx[peer])

    def _tx_after(self, peer: int, out: list[Txn]):
        """Start a KeyDerive flow for peer when its key is due: KEYROLL_REQ on the old key, then switch
        the request stream."""
        d = self.tx[peer]
        if d.stage != 0 or d.used < self.cfg.threshold or self._isolated(peer):
            return
        swap = d.nxt_swap
        out.append(self._send(self._keyroll_req(peer, KEYROLL_REQ, ATTR_SWAP if swap else 0), peer, STREAM_REQ))
        d.key[STREAM_REQ], d.ctr[STREAM_REQ] = d.nxt, 0
        d.stage, d.used = 1, 0
        self.stats["rolls"] += 1

    def _tx_switch(self, peer: int, stream: int):
        d = self.tx[peer]
        d.key[stream], d.ctr[stream] = d.nxt, 0
        if stream == STREAM_WRRSP:          # flow done: advance the epoch, precompute the next key
            if d.nxt_swap:
                d.mk, d.epoch, d.nxt_swap = d.mk ^ 1, 0, False
                self.swap_pending.discard(peer)
                if not self.swap_pending:
                    self.events.append("key swap complete")
                    self.stats["swaps"] += 1
            else:
                d.epoch += 1
            d.nxt = self._tx_key(peer, d, d.epoch + 1, d.mk)
            d.stage = 0
            if peer in self.swap_pending:
                d.nxt, d.nxt_swap = self._tx_key(peer, d, 0, d.mk ^ 1), True
                d.used = self.cfg.threshold

    # ------------------------------------------------------------ interface
    def _isolated(self, peer) -> bool:
        """8.6.7: after an integrity failure on the link nothing more is sent to the neighbour either."""
        return peer is LNK and self.rx[LNK].failed

    @staticmethod
    def _inc_keyroll(r: Req) -> bool:
        return r.cmd == WRITE_MSG and r.meta in (KEYROLL_REQ, KEYROLL_RDRSP, KEYROLL_WRRSP) and bool(r.attr & ATTR_INC)

    def _keyroll(self, r: Req) -> bool:
        """A KeyDerive message for this port: a switch leaves the accelerators' own ones alone (8.7)."""
        return self._inc_keyroll(r) if self.is_switch else r.cmd == WRITE_MSG and r.tag >= SEC_TAG_BASE

    def _tx_res(self, t: Txn):
        """The resource an outgoing transaction uses; None: it goes out as it is."""
        if t.kind == "req":
            inc = t.hdr.cmd in INC_CMDS
        else:
            inc = t.inc if self.is_switch else t.hdr.rsp_type != 0
        if inc:
            return LNK if self.link else None
        return t.hdr.dst if t.hdr.dst in self.tx else None

    def _rx_res(self, t: Txn):
        """The resource of a received transaction (8.6.5): a switch tells collective traffic by ReqCmd and
        RspTypeInfo, an accelerator by ReqCmd and by the tag of the Request a Response answers."""
        if t.kind == "req":
            r = t.hdr
            if r.cmd in INC_CMDS or (self._keyroll(r) and (
                    self.is_switch or sec_tag(LNK_TAG_IDX, KEYROLL_REQ) <= r.tag <= sec_tag(LNK_TAG_IDX, KEYROLL_WRRSP))):
                return LNK if self.link else None
            return r.src if r.src in self.rx else None
        if self.is_switch:
            return LNK if t.hdr.rsp_type != 0 else None
        # by the destination of the request it answers (8.5.7.3.3, 8.5.1.1): compressed responses carry no
        # source ID (S5)
        return self.tag_peer[t.hdr.tag]

    def from_acc(self, t: Txn) -> list[Txn]:
        peer = self._tx_res(t)
        stream = {"req": STREAM_REQ, "rdrsp": STREAM_RDRSP, "wrrsp": STREAM_WRRSP}[t.kind]
        if t.kind == "req" and t.hdr.tag >= SEC_TAG_BASE and (peer is LNK or not self.is_switch):
            raise SecError("the accelerator used a tag reserved for UALinkSec")
        if t.kind == "wrrsp" and t.hdr.status == 0xF:
            return [t]                       # ISOLATE is never protected (8.5.3)
        if peer is None:
            if t.kind == "req":
                self.tag_peer[t.hdr.tag] = None
            return [t]
        if self._isolated(peer):
            return []
        d = self.tx[peer]
        out = [self._send(t, peer, stream)]
        d.used += 1
        self._tx_after(peer, out)
        return out

    def _drop_inc_keyroll(self):
        """8.7: a KeyRoll with INC KeyRoll set at an accelerator endpoint: dropped, error event."""
        self.stats["inc_err"] += 1
        self.events.append("INC KeyRoll received by an accelerator")
        return [], []

    def from_wire(self, t: Txn) -> tuple[list[Txn], list[Txn]]:
        if t.kind == "wrrsp" and t.hdr.status == 0xF:
            return [t], []
        peer = self._rx_res(t)
        if peer is None:
            if t.kind == "req" and not self.is_switch and self._inc_keyroll(t.hdr):
                return self._drop_inc_keyroll()
            return [t], []
        stream = {"req": STREAM_REQ, "rdrsp": STREAM_RDRSP, "wrrsp": STREAM_WRRSP}[t.kind]
        d = self.rx[peer]
        if d.failed:
            return [], []                    # source stopped after an integrity failure (8.5.11)
        if t.kind == "req" and d.held:
            d.held.append(t)
            return [], []
        pt = self._unprotect(t, peer, stream, d)
        if pt is None:
            return [], []
        to_acc, to_wire = [], []
        if t.kind == "req" and not self.is_switch and self._inc_keyroll(pt.hdr):
            return self._drop_inc_keyroll()
        if t.kind == "req" and self._keyroll(pt.hdr):
            typ = pt.hdr.meta
            if typ == KEYROLL_REQ and d.stage != 0:
                # the peer's previous flow has not reached the write response stream here yet: hold the
                # request stream (backpressure, 8.5.7.5.2) so one next key per pair is enough (S6)
                d.ctr[STREAM_REQ] -= 1
                self.stats["dec"] -= 1
                d.held.append(t)
                return [], []
            if typ == KEYROLL_REQ:           # B RX: switch the request stream, answer, ask for the read stream
                swap = bool(pt.hdr.attr & ATTR_SWAP)
                if swap:
                    d.nxt = self._rx_key(peer, d, 0, d.mk ^ 1)
                d.key[STREAM_REQ], d.ctr[STREAM_REQ] = d.nxt, 0
                d.stage, d.nxt_swap = 1, swap
                rsp = Txn("wrrsp", self._kr_rsp(peer, pt.hdr.tag))
                to_wire.append(self._send(rsp, peer, STREAM_WRRSP))
                to_wire.append(self._send(self._keyroll_req(peer, KEYROLL_RDRSP), peer, STREAM_REQ))
            elif typ == KEYROLL_RDRSP:       # A TX: answer on the read response stream, then switch it
                rsp = Txn("rdrsp", self._kr_rsp(peer, pt.hdr.tag, num_beats=0,
                                                beats=[Beat(data=0, offset=0, last=1)]))
                to_wire.append(self._send(rsp, peer, STREAM_RDRSP))
                self._tx_switch(peer, STREAM_RDRSP)
            elif typ == KEYROLL_WRRSP:
                rsp = Txn("wrrsp", self._kr_rsp(peer, pt.hdr.tag))
                to_wire.append(self._send(rsp, peer, STREAM_WRRSP))
                self._tx_switch(peer, STREAM_WRRSP)
            return to_acc, to_wire
        if t.kind != "req" and pt.hdr.tag >= SEC_TAG_BASE:
            typ = tag_type(pt.hdr.tag)
            if typ == KEYROLL_RDRSP and t.kind == "rdrsp":     # B RX: switch the read stream
                d.key[STREAM_RDRSP], d.ctr[STREAM_RDRSP] = d.nxt, 0
                d.stage = 2
                to_wire.append(self._send(self._keyroll_req(peer, KEYROLL_WRRSP), peer, STREAM_REQ))
            elif typ == KEYROLL_WRRSP and t.kind == "wrrsp":   # B RX: switch the write stream, flow done
                d.key[STREAM_WRRSP], d.ctr[STREAM_WRRSP] = d.nxt, 0
                if d.nxt_swap:
                    d.mk, d.epoch, d.nxt_swap = d.mk ^ 1, 0, False
                else:
                    d.epoch += 1
                d.nxt = self._rx_key(peer, d, d.epoch + 1, d.mk)
                d.stage = 0
                held, d.held = d.held, []
                for h in held:
                    a, w = self.from_wire(h)
                    to_acc += a
                    to_wire += w
            # the WrRsp to our KEYROLL_REQ needs nothing
            return to_acc, to_wire
        return [pt], to_wire
