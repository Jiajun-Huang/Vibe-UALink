"""TL flit stream and UALinkSec wire protocol checker (CS chapter 5, 8.5), backed by ualink.tl.RxDecoder.

Checks (rule IDs in checks.py):
  TL-FLIT-1   half-flit sequencing, swap rule, mandatory NOP, sector alignment, address cache, rate limits,
              FC-OR rule, poison pairing, AuthTags placement
  TL-INIT-1   every TL message has a defined TlMsg type and INIT_CREDIT_DONE precedes transactions
  TL-FC-1     every decoded FC credit return names a legal class, VC (None or 0..3), and positive count
  TL-DRAIN-1  at end of test (when no mid-run link reset occurred) no open multi-HF item remains
  SEC-WIRE-1  (auth=True) KeyDerive requests use CMD_WRITE_MSG, reserved tag, legal MetaData/Attr, 1 beat
  SEC-WIRE-2  (auth=True) KeyDerive responses match expected channel and protected items carry AuthTags
"""
from __future__ import annotations

from ualink._gen import ReqCmd, TlMsg, WrrspStatus
from ualink.sec.engine import ATTR_INC, LNK_TAG_IDX, SEC_TAG_BASE, sec_tag, tag_type
from ualink.sec.fields import KEYROLL_RDRSP, KEYROLL_REQ, KEYROLL_WRRSP
from ualink.tl import AddrCache, Flit, ProtocolError, RxDecoder
from ualink.tl.resources import CREDIT_CLASSES

from .coverage import TlCoverage

VALID_TL_MSGS = {int(TlMsg.NOP), int(TlMsg.INIT_CREDIT_DONE), int(TlMsg.DATA_POISONED)}
LINK_TAGS = {sec_tag(LNK_TAG_IDX, t) for t in (KEYROLL_REQ, KEYROLL_RDRSP, KEYROLL_WRRSP)}


class TlFlitChecker:
    """name: prefix for error messages; chk: ualink_vip Checker; auth: UALinkSec AuthTags active;
    to_switch: the transmitter is an accelerator whose link ends at a switch with INC security (8.6, 8.7)."""

    def __init__(self, name, chk, auth=False, rows=16, expect_init=True, to_switch=False):
        self.name, self.chk, self.auth, self.rows = name, chk, bool(auth), rows
        self.expect_init = expect_init
        self.to_switch = to_switch
        self.cov = TlCoverage(name)
        self.flits = 0
        self.active = True
        self.init_seen = False
        self.init_checked = False
        self.n_ctrls = 0
        self.n_msgs = 0
        self.n_fc = 0
        self.n_reqs = 0
        self.n_rsps = 0
        self.n_keyderive = 0
        self._init_decoder()

    def _init_decoder(self):
        self.dec = RxDecoder(auth=self.auth, cache=AddrCache(rows=self.rows))

    def on_link_reset(self):
        """A link reset flushes in-flight DL flits while the station TL keeps its state (address cache,
        pending data HFs), so stream-level TL decoding stops checking after a mid-run link reset."""
        if self.flits > 0:
            self.active = False

    def flit(self, raw: int, m: int):
        if not self.active:
            return
        f = Flit(raw, bool(m & 1), bool((m >> 1) & 1))
        prev_pending = len(self.dec.pending)
        prev_ctrls = len(self.dec.controls)
        self.flits += 1
        try:
            self.dec.push(f)
        except ProtocolError as e:
            self.chk.fail("TL-FLIT-1", f"{self.name}: {e}")
            self.active = False
            return
        new_ctrl = self.dec.controls[prev_ctrls] if len(self.dec.controls) > prev_ctrls else None
        self.cov.sample_flit(raw, m, prev_pending, self.auth, new_ctrl)
        self._check_new()

    def _check_new(self):
        d = self.dec
        while self.n_ctrls < len(d.controls):
            ctrl = d.controls[self.n_ctrls]
            self.n_ctrls += 1
            self.cov.sample_ctrl(ctrl, self.auth)

        while self.n_fc < len(d.credits):
            cr = d.credits[self.n_fc]
            self.n_fc += 1
            if cr.cls not in CREDIT_CLASSES or cr.vc not in (None, 0, 1, 2, 3) or cr.count <= 0:
                self.chk.fail("TL-FC-1", f"{self.name}: illegal TL credit return {cr}")
            else:
                self.cov.sample_fc(cr)

        while self.n_msgs < len(d.messages):
            idx, msg = d.messages[self.n_msgs]
            self.n_msgs += 1
            if int(msg.mtype) not in VALID_TL_MSGS:
                self.chk.fail("TL-INIT-1", f"{self.name}: undefined TL message type {msg.mtype:#04x} at HF {idx}")
            else:
                self.cov.sample_msg(int(msg.mtype), int(msg.payload))
            if int(msg.mtype) == int(TlMsg.INIT_CREDIT_DONE):
                self.init_seen = True

        while self.n_reqs < len(d.reqs):
            r = d.reqs[self.n_reqs]
            self.n_reqs += 1
            if self.expect_init and not self.init_seen and not self.init_checked:
                self.init_checked = True
                self.chk.fail("TL-INIT-1", f"{self.name}: TL request emitted before INIT_CREDIT_DONE")
            if self.auth:
                self._check_sec_req(r)
                self.cov.sample_sec_req(r)

        while self.n_rsps < len(d.rsps):
            r = d.rsps[self.n_rsps]
            self.n_rsps += 1
            if self.expect_init and not self.init_seen and not self.init_checked:
                self.init_checked = True
                self.chk.fail("TL-INIT-1", f"{self.name}: TL response emitted before INIT_CREDIT_DONE")
            if self.auth:
                self._check_sec_rsp(r)
                self.cov.sample_sec_rsp(r)

    def _check_sec_req(self, r):
        if r.tag >= SEC_TAG_BASE:
            self.n_keyderive += 1
            if int(r.cmd) != int(ReqCmd.UPLI_WRITE_MSG):
                self.chk.fail("SEC-WIRE-1", f"{self.name}: reserved SEC tag {r.tag:#x} on non-WriteMsg cmd {r.cmd:#x}")
            elif r.metadata not in (KEYROLL_REQ, KEYROLL_RDRSP, KEYROLL_WRRSP):
                self.chk.fail("SEC-WIRE-1", f"{self.name}: KeyDerive tag {r.tag:#x} bad MetaData {r.metadata:#x}")
            elif r.numbeats != 0 or len(r.data) != 1:
                self.chk.fail("SEC-WIRE-1", f"{self.name}: KeyDerive tag {r.tag:#x} must carry 1 data beat")
            elif r.attr & ~1 != (ATTR_INC if self.to_switch and r.tag in LINK_TAGS else 0):
                self.chk.fail("SEC-WIRE-1", f"{self.name}: KeyDerive tag {r.tag:#x} bad Attr {r.attr:#x}")

    def _check_sec_rsp(self, r):
        if r.tag >= SEC_TAG_BASE and not (not r.is_read and r.status == int(WrrspStatus.ISOLATE)):
            typ = tag_type(r.tag)
            want_rd = typ == KEYROLL_RDRSP
            if r.is_read != want_rd:
                self.chk.fail("SEC-WIRE-2", f"{self.name}: KeyDerive tag {r.tag:#x} (type {typ}) answered on "
                              f"{'RdRsp' if r.is_read else 'WrRsp'}")

    def end_check(self):
        if self.active and not self.dec.drained():
            self.chk.fail("TL-DRAIN-1", f"{self.name}: {len(self.dec.open)} TL item(s) still awaiting "
                          f"{len(self.dec.pending)} data HF(s) at end of test")
