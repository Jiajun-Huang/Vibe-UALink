"""Configurable layer-by-layer B2B pyuvm environment (upli, tl, dl, rs, pl x vip2vip, vip2ip, ip2ip).

ConfigDB keys:
  b2b_layer   "upli" | "tl" | "dl" | "rs" | "pl"
  b2b_mode    "vip2vip" | "vip2ip" | "ip2ip"
  b2b_seed    int (default 1)
  b2b_am      RS AM period in codewords (default 64)
  b2b_rm      RS RM period in codewords (default 32)
  b2b_group   RS group size (default 2)
  b2b_sc      optional dict of scenario knobs (e.g. rsp_latency, req_pool, etc.)

All 15 (layer, mode) configurations expose the exact same four accelerator UPLI agents
(a_o, a_c, b_o, b_c), UpliScoreboard, and UpliOrderChecker, plus every protocol checker for
the configured layer and above.
"""
from __future__ import annotations

from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import Event, FallingEdge, RisingEdge
from pyuvm import ConfigDB, uvm_component, uvm_env

from ualink._gen import UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.dl.flit import beats, from_beats
from ualink.pl.rs import FLIT_BLOCKS

from ..cfg import COMPLETER, ORIGINATOR, UpliCfg
from ..checks import Checker
from ..dl import DlTxChecker
from ..env import UpliEnv
from ..env.ordering import UpliOrderChecker
from ..pl import PcsTxChecker, RsTxChecker
from ..pl.words import pack_word, unpack_word
from ..tlflit import TlFlitChecker
from ..upli import rules as upli_rules
from .peers import DlPeer, PlPeer, RsPeer, TlPeer
from .upli_port import UpliStationPort

IDS = {"a": 5, "b": 9}
PEER = {"a": "b", "b": "a"}
LAYERS = ("upli", "tl", "dl", "rs", "pl")
MODES = {
    "vip2vip": (False, False),
    "vip2ip": (True, False),
    "ip2ip": (True, True),
}


class B2bCtl(uvm_component):
    """Clock, reset, layer wire bridge, VIP peer stepping, and full-stack protocol checking."""

    def build_phase(self):
        self.layer = ConfigDB().get(self, "", "b2b_layer")
        self.mode = ConfigDB().get(self, "", "b2b_mode")
        self.is_ip = dict(zip("ab", MODES[self.mode]))
        try:
            self.seed = ConfigDB().get(self, "", "b2b_seed")
        except Exception:
            self.seed = 1
        self.am_period = self._opt("b2b_am", 64)
        self.rm_period = self._opt("b2b_rm", 32)
        self.group = self._opt("b2b_group", 2)
        self.tl_credits = self._opt("b2b_tl_credits", dict(req_q=4, rsp_q=4, req_data=8, rsp_data=8))
        self.upli_bufs = self._opt("b2b_upli_bufs", dict(req_pool=4, orig_pool=8, rd_pool=8, wr_pool=4, vc_bufs=1))
        self.chk = Checker(self.logger, f"b2b_{self.layer}_{self.mode}")
        self.up_ev = Event()
        self.link_up_cyc = None
        self.c = 0
        # Live protocol counters (also used by efficiency tests)
        self.stats = {
            "tl_flits": {"a": 0, "b": 0},
            "dl_flits": {"a": 0, "b": 0},
            "dl_payload": {"a": 0, "b": 0},
            "rs_flits": {"a": 0, "b": 0},
            "pma_cws": {"a": 0, "b": 0},
        }

    def _opt(self, key, default):
        try:
            return ConfigDB().get(self, "", key)
        except Exception:
            return default

    def _sig(self, s, name):
        return getattr(cocotb.top, f"{s}_{name}")

    def _init_layer(self):
        dut = cocotb.top
        # VIP station UPLI ports (not needed for UPLI vip2vip which is direct wire)
        self.uport: dict[str, UpliStationPort] = {}
        if not (self.layer == "upli" and self.mode == "vip2vip"):
            for s in "ab":
                if not self.is_ip[s]:
                    self.uport[s] = UpliStationPort(dut, s, seed=self.seed + (10 if s == "b" else 0), **self.upli_bufs)

        # Protocol peers for VIP sides
        self.peer = {}
        for s in "ab":
            if self.is_ip[s]:
                continue
            if self.layer == "tl":
                self.peer[s] = TlPeer(f"{s}_tl", **self.tl_credits)
            elif self.layer == "dl":
                self.peer[s] = DlPeer(f"{s}_dl", **self.tl_credits)
            elif self.layer == "rs":
                self.peer[s] = RsPeer(f"{s}_rs", am_period=self.am_period, ram_period=2,
                                      rm_period=self.rm_period, group=self.group, **self.tl_credits)
            elif self.layer == "pl":
                self.peer[s] = PlPeer(f"{s}_pl", am_period=self.am_period, ram_period=2,
                                      rm_period=self.rm_period, group=self.group, **self.tl_credits)

        # Protocol checkers for active layer and above
        self.tl_chk = {}
        self.dl_chk = {}
        self.rs_chk = {}
        self.pcs_chk = {}
        if self.layer == "tl":
            for s in "ab":
                self.tl_chk[s] = TlFlitChecker(s, self.chk)
        elif self.layer == "dl":
            for s in "ab":
                tc = TlFlitChecker(s, self.chk)
                self.tl_chk[s] = tc
                self.dl_chk[s] = DlTxChecker(s, self.chk, tl_chk=tc)
        elif self.layer == "rs":
            for s in "ab":
                tc = TlFlitChecker(s, self.chk)
                dc = DlTxChecker(s, self.chk, tl_chk=tc)
                self.tl_chk[s] = tc
                self.dl_chk[s] = dc
                self.rs_chk[s] = RsTxChecker(s, self.chk, dl_chk=dc)
        elif self.layer == "pl":
            for s in "ab":
                tc = TlFlitChecker(s, self.chk)
                dc = DlTxChecker(s, self.chk, tl_chk=tc)
                self.tl_chk[s] = tc
                self.dl_chk[s] = dc
                self.pcs_chk[s] = PcsTxChecker(s, 1, self.chk, dl_chk=dc)

        # Per-layer transport state
        self._upli_tx_orig = {s: deque() for s in "ab"}
        self._upli_tx_rd = {s: deque() for s in "ab"}
        self._upli_tx_wr = {s: deque() for s in "ab"}
        self._upli_rx_v = {"req": False, "orig": False, "rd": False, "wr": False}
        self._upli_rx_slots = {s: deque() for s in "ab"}
        self._upli_rx_wr = {s: None for s in "ab"}
        self._upli_rx_rd = {s: [] for s in "ab"}
        self._tl_rx_q = {s: deque() for s in "ab"}

        # DL App. B beat framing state (per IP side)
        self._dl_r2v = 3
        self._dl_tx_cap = {s: None for s in "ab"}
        self._dl_tx_on = {s: False for s in "ab"}
        self._dl_nflit = {s: 0 for s in "ab"}
        self._dl_rx_sched = {s: {} for s in "ab"}
        self._dl_rx_post = {s: {} for s in "ab"}
        self._dl_idle = {s: 0 for s in "ab"}
        self._dl_vip_tx = {s: deque() for s in "ab"}

        # RS / PL per-word queues (10 words per flit/codeword)
        self._rs_tx_q = {s: deque() for s in "ab"}
        self._rs_rx_buf = {s: [] for s in "ab"}
        self._rs_dl_cap = {s: None for s in "ab"}
        self._pma_tx_q = {s: deque() for s in "ab"}
        self._pma_rx_q = {s: deque() for s in "ab"}

        # Zero driven RTL inputs before reset releases
        for s in "ab":
            if not self.is_ip[s]:
                continue
            if self.layer == "upli" and self.mode == "vip2ip":
                for n in ("u_tx_req_r", "u_tx_orig_r", "u_tx_rd_r", "u_tx_wr_r",
                          "u_rx_req_v", "u_rx_orig_v", "u_rx_rd_v", "u_rx_wr_v"):
                    self._sig(s, n).value = 0
            elif self.layer == "tl":
                self._sig(s, "tl_tx_ready").value = 1
                self._sig(s, "tl_rx_valid").value = 0
                self._sig(s, "tl_rx_flit").value = 0
                self._sig(s, "tl_rx_m0").value = 0
                self._sig(s, "tl_rx_m1").value = 0
            elif self.layer == "dl":
                for n in ("tx_pd_ready", "tx_pd_port_id", "tx_pd_flit_start", "tx_pd_group_start",
                          "rx_pd_valid", "rx_pd_port_id", "rx_pd_flit_start", "rx_pd_data",
                          "rx_pd_data_err", "rx_pd_link_event", "dl_fw_enable"):
                    self._sig(s, n).value = 0
            elif self.layer == "rs":
                for n in ("pcs_rx_valid", "pcs_rx_port_id", "pcs_rx_n", "pcs_rx_blk", "dl_fw_enable"):
                    self._sig(s, n).value = 0
            elif self.layer == "pl":
                for n in ("pma_rx_valid", "pma_rx_port_id", "pma_rx_data", "pma_rx_sd", "dl_fw_enable"):
                    self._sig(s, n).value = 0

    def _pump_uport_and_peer(self, s: str):
        """Move UPLI transactions between UpliStationPort(s) and VIP peer's TlPeer."""
        up = self.uport[s]
        tl = self.peer[s].tl if self.layer != "tl" else self.peer[s]
        while up.in_reqs:
            tl.push_req(*up.in_reqs.popleft())
        while up.in_rsps:
            tl.push_rsp(up.in_rsps.popleft())
        while tl.out_reqs:
            up.push_rx_req(*tl.out_reqs.popleft())
        while tl.out_rsps:
            up.push_rx_rsp(tl.out_rsps.popleft())

    def _sample_upli_vip2ip_handshake(self):
        """Sample valid&&ready handshakes at RisingEdge before combinational ready changes post-edge."""
        v = self._upli_rx_v
        for ch in ("req", "orig", "rd", "wr"):
            if v[ch] and int(self._sig("a", f"u_rx_{ch}_r").value):
                v[ch] = False

    def _step_upli_vip2ip(self):
        """Bridge side A (RTL UPLI valid/ready) <-> side B (Python UpliStationPort)."""
        up = self.uport["b"]
        # A RTL TX -> B VIP RX
        self._sig("a", "u_tx_req_r").value = 1
        self._sig("a", "u_tx_orig_r").value = 1
        self._sig("a", "u_tx_rd_r").value = 1
        self._sig("a", "u_tx_wr_r").value = 1
        req_v = int(self._sig("a", "u_tx_req_v").value)
        orig_v = int(self._sig("a", "u_tx_orig_v").value)
        if req_v:
            hdr = UpliReq.unpack(int(self._sig("a", "u_tx_req").value))
            if upli_rules.has_data(hdr.cmd):
                slot = [hdr, [], False]
                self._upli_rx_slots["a"].append(slot)
                self._upli_rx_wr["a"] = slot
            else:
                self._upli_rx_slots["a"].append([hdr, [], True])
        if orig_v:
            b = UpliOrigdata.unpack(int(self._sig("a", "u_tx_orig").value))
            slot = self._upli_rx_wr["a"]
            slot[1].append(b)
            if b.last:
                slot[2] = True
                self._upli_rx_wr["a"] = None
        while self._upli_rx_slots["a"] and self._upli_rx_slots["a"][0][2]:
            hdr, beats_l, _ = self._upli_rx_slots["a"].popleft()
            up.push_rx_req(hdr, beats_l)
        if int(self._sig("a", "u_tx_rd_v").value):
            rd = UpliRdrsp.unpack(int(self._sig("a", "u_tx_rd").value))
            single = rd.num_beats == 0 and (rd.offset != 0 or rd.last == 0)
            if single:
                up.push_rx_rsp([rd])
            else:
                self._upli_rx_rd["a"].append(rd)
                if rd.last:
                    up.push_rx_rsp(self._upli_rx_rd["a"])
                    self._upli_rx_rd["a"] = []
        if int(self._sig("a", "u_tx_wr_v").value):
            up.push_rx_rsp(UpliWrrsp.unpack(int(self._sig("a", "u_tx_wr").value)))

        # B VIP TX -> A RTL RX (handshakes already cleared on RisingEdge)
        v = self._upli_rx_v
        while up.in_rsps:
            rsp = up.in_rsps.popleft()
            if isinstance(rsp, list):
                self._upli_tx_rd["b"].extend(rsp)
            else:
                self._upli_tx_wr["b"].append(rsp)

        if not v["req"] and not v["orig"] and not self._upli_tx_orig["b"] and up.in_reqs:
            hdr, beats_l = up.in_reqs.popleft()
            v["req"] = True
            self._sig("a", "u_rx_req").value = hdr.pack()
            self._upli_tx_orig["b"].extend(beats_l)
        if not v["orig"] and self._upli_tx_orig["b"]:
            v["orig"] = True
            self._sig("a", "u_rx_orig").value = self._upli_tx_orig["b"].popleft().pack()
        if not v["rd"] and self._upli_tx_rd["b"]:
            v["rd"] = True
            self._sig("a", "u_rx_rd").value = self._upli_tx_rd["b"].popleft().pack()
        if not v["wr"] and self._upli_tx_wr["b"]:
            v["wr"] = True
            self._sig("a", "u_rx_wr").value = self._upli_tx_wr["b"].popleft().pack()

        for ch in ("req", "orig", "rd", "wr"):
            self._sig("a", f"u_rx_{ch}_v").value = int(v[ch])

    def _step_tl(self):
        # 1. Capture outgoing TL flit from each side (IP or VIP)
        emitted = {}
        for s in "ab":
            if self.is_ip[s]:
                self._sig(s, "tl_tx_ready").value = 1
                if int(self._sig(s, "tl_tx_valid").value):
                    raw = int(self._sig(s, "tl_tx_flit").value)
                    m = int(self._sig(s, "tl_tx_m0").value) | (int(self._sig(s, "tl_tx_m1").value) << 1)
                    emitted[s] = (raw, m)
            else:
                self._pump_uport_and_peer(s)
                f = self.peer[s].pop_tx_flit()
                if f is not None:
                    emitted[s] = f

        # 2. Check and forward to peer
        for s, (raw, m) in emitted.items():
            self.stats["tl_flits"][s] += 1
            self.tl_chk[s].flit(raw, m)
            self._tl_rx_q[PEER[s]].append((raw, m))

        # 3. Deliver incoming TL flit to each side
        for s in "ab":
            if self.is_ip[s]:
                if self._tl_rx_q[s]:
                    raw, m = self._tl_rx_q[s].popleft()
                    self._sig(s, "tl_rx_valid").value = 1
                    self._sig(s, "tl_rx_flit").value = raw
                    self._sig(s, "tl_rx_m0").value = m & 1
                    self._sig(s, "tl_rx_m1").value = (m >> 1) & 1
                else:
                    self._sig(s, "tl_rx_valid").value = 0
            else:
                while self._tl_rx_q[s]:
                    self.peer[s].push_rx_flit(*self._tl_rx_q[s].popleft())
                self._pump_uport_and_peer(s)

    def _fw_enable_ip(self, s: str):
        st = int(self._sig(s, "link_state").value) & 3
        if st == 1:
            self._dl_idle[s] += 1
            en = 1 if self._dl_idle[s] == 3 else 0
        else:
            self._dl_idle[s] = 0
            en = 0
        self._sig(s, "dl_fw_enable").value = en

    def _step_dl(self):
        c = self.c
        flit_start = (c % 10 == 0)
        group_start = (c % 40 == 0)
        for s in "ab":
            if self.is_ip[s]:
                self._fw_enable_ip(s)
                if int(self._sig(s, "tx_dp_valid").value):
                    fs = int(self._sig(s, "tx_dp_flit_start").value)
                    d = int(self._sig(s, "tx_dp_data").value)
                    if fs:
                        if self._dl_tx_cap[s] is not None:
                            self.chk.fail("DLPL-1", f"{s}: new flit start before 10 beats finished")
                        self._dl_tx_cap[s] = [d]
                    elif self._dl_tx_cap[s] is not None:
                        self._dl_tx_cap[s].append(d)
                        if len(self._dl_tx_cap[s]) == 10:
                            flit_b = from_beats(self._dl_tx_cap[s])
                            self._dl_tx_cap[s] = None
                            self._on_dl_tx(s, flit_b)
                first = grp = False
                if flit_start:
                    self._dl_tx_on[s] = bool(int(self._sig(s, "tx_dp_active").value))
                    if self._dl_tx_on[s]:
                        first = True
                        grp = (self._dl_nflit[s] % 4 == 0)
                        self._dl_nflit[s] += 1
                self._sig(s, "tx_pd_ready").value = int(self._dl_tx_on[s])
                self._sig(s, "tx_pd_port_id").value = 0
                self._sig(s, "tx_pd_flit_start").value = int(first)
                self._sig(s, "tx_pd_group_start").value = int(grp)
                # Drive RX beats to IP side
                if c in self._dl_rx_sched[s]:
                    fs, d = self._dl_rx_sched[s].pop(c)
                    self._sig(s, "rx_pd_valid").value = 1
                    self._sig(s, "rx_pd_port_id").value = 0
                    self._sig(s, "rx_pd_flit_start").value = int(fs)
                    self._sig(s, "rx_pd_data").value = d
                else:
                    self._sig(s, "rx_pd_valid").value = 0
                err, ev = self._dl_rx_post[s].pop(c, (0, 0))
                self._sig(s, "rx_pd_data_err").value = err
                self._sig(s, "rx_pd_link_event").value = ev
            else:
                self._pump_uport_and_peer(s)
                if flit_start:
                    active, flit_b = self.peer[s].tx_flit(group_start)
                    if active and flit_b is not None:
                        self._on_dl_tx(s, flit_b)
                while self._dl_vip_tx[s] and self._dl_vip_tx[s][0][0] <= c:
                    _, fb = self._dl_vip_tx[s].popleft()
                    self.peer[s].rx_flit(fb)
                    self._pump_uport_and_peer(s)

    def _on_dl_tx(self, s: str, flit_b: bytearray):
        self.dl_chk[s].flit(flit_b)
        self.stats["dl_flits"][s] = self.dl_chk[s].flits
        self.stats["dl_payload"][s] = self.dl_chk[s].payload
        self.stats["tl_flits"][s] = self.dl_chk[s].tl_count
        dst = PEER[s]
        if self.is_ip[dst]:
            # Schedule 10 App. B beats starting on next 10-cycle boundary + 20 cycles latency
            k = self.c + 20
            for i, beat in enumerate(beats(flit_b)):
                self._dl_rx_sched[dst][k + i] = (i == 0, beat)
            self._dl_rx_post[dst][k + 10] = (0, 0)
        else:
            self._dl_vip_tx[dst].append((self.c + 20, flit_b))

    def _sync_dl_stats(self, s: str):
        dc = self.dl_chk[s]
        self.stats["dl_flits"][s] = dc.flits
        self.stats["dl_payload"][s] = dc.payload
        self.stats["tl_flits"][s] = dc.tl_count

    def _step_rs(self):
        for s in "ab":
            if self.is_ip[s]:
                self._fw_enable_ip(s)
                if int(self._sig(s, "pcs_tx_valid").value):
                    blks = unpack_word(int(self._sig(s, "pcs_tx_blk").value))
                    fs = int(self._sig(s, "pcs_tx_flit_start").value)
                    am = int(self._sig(s, "pcs_tx_am").value)
                    self.rs_chk[s].word(blks, fs, am)
                    self.stats["rs_flits"][s] = self.rs_chk[s].flits
                    self._sync_dl_stats(s)
                    self._rs_tx_q[PEER[s]].append(blks)
            else:
                self._pump_uport_and_peer(s)
                if not self._rs_tx_q.get(f"vip_{s}"):
                    blks80, am = self.peer[s].tx_flit_blocks()
                    self.rs_chk[s].check_flit(blks80, am=am)
                    self.stats["rs_flits"][s] = self.rs_chk[s].flits
                    self._sync_dl_stats(s)
                    self._rs_tx_q[f"vip_{s}"] = deque(blks80[8 * w:8 * w + 8] for w in range(10))
                w_blks = self._rs_tx_q[f"vip_{s}"].popleft()
                self._rs_tx_q[PEER[s]].append(w_blks)

        for s in "ab":
            if self.is_ip[s]:
                if self._rs_tx_q[s]:
                    blks = self._rs_tx_q[s].popleft()
                    self._sig(s, "pcs_rx_valid").value = 1
                    self._sig(s, "pcs_rx_port_id").value = 0
                    self._sig(s, "pcs_rx_n").value = 8
                    self._sig(s, "pcs_rx_blk").value = pack_word(blks)
                else:
                    self._sig(s, "pcs_rx_valid").value = 0
            else:
                while self._rs_tx_q[s]:
                    self._rs_rx_buf[s].extend(self._rs_tx_q[s].popleft())
                    if len(self._rs_rx_buf[s]) == FLIT_BLOCKS:
                        self.peer[s].rx_flit_blocks(self._rs_rx_buf[s])
                        self._rs_rx_buf[s] = []
                        self._pump_uport_and_peer(s)

    def _step_pl(self):
        for s in "ab":
            if self.is_ip[s]:
                self._fw_enable_ip(s)
                if int(self._sig(s, "pma_tx_valid").value):
                    pid = int(self._sig(s, "pma_tx_port_id").value)
                    w = int(self._sig(s, "pma_tx_data").value)
                    self.pcs_chk[s].word(pid, w, cycle=self.c)
                    self.stats["pma_cws"][s] = self.pcs_chk[s].cws[0]
                    self.stats["rs_flits"][s] = self.pcs_chk[s].rs[0].flits
                    self._sync_dl_stats(s)
                    self._pma_rx_q[PEER[s]].append(w)
            else:
                self._pump_uport_and_peer(s)
                if not self._pma_tx_q[s]:
                    words10 = self.peer[s].tx_cw_words()
                    self._pma_tx_q[s].extend(words10)
                w = self._pma_tx_q[s].popleft()
                self.pcs_chk[s].word(0, w, cycle=self.c)
                self.stats["pma_cws"][s] = self.pcs_chk[s].cws[0]
                self.stats["rs_flits"][s] = self.pcs_chk[s].rs[0].flits
                self._sync_dl_stats(s)
                self._pma_rx_q[PEER[s]].append(w)

        for s in "ab":
            if self.is_ip[s]:
                if self._pma_rx_q[s]:
                    w = self._pma_rx_q[s].popleft()
                    self._sig(s, "pma_rx_valid").value = 1
                    self._sig(s, "pma_rx_port_id").value = 0
                    self._sig(s, "pma_rx_data").value = w
                    self._sig(s, "pma_rx_sd").value = 1
                else:
                    self._sig(s, "pma_rx_valid").value = 0
                    self._sig(s, "pma_rx_sd").value = 0
            else:
                while self._pma_rx_q[s]:
                    self.peer[s].rx_word(self._pma_rx_q[s].popleft())
                self._pump_uport_and_peer(s)

    def _side_ready(self, s: str) -> bool:
        if self.layer == "upli":
            return self.c >= 20
        if self.layer == "tl":
            return bool(int(self._sig(s, "tl_peer_init_done").value)) if self.is_ip[s] else self.peer[s].peer_init_done
        if self.is_ip[s]:
            return bool(int(self._sig(s, "link_up").value)) and bool(int(self._sig(s, "tl_peer_init_done").value))
        return self.peer[s].link_up and self.peer[s].peer_init_done

    async def run_phase(self):
        dut = cocotb.top
        cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
        dut.rst_n.value = 0
        self._init_layer()
        for _ in range(5):
            await RisingEdge(dut.clk)
        await FallingEdge(dut.clk)
        dut.rst_n.value = 1
        while True:
            await RisingEdge(dut.clk)
            if self.layer == "upli" and self.mode == "vip2ip":
                self._sample_upli_vip2ip_handshake()
            await FallingEdge(dut.clk)
            for up in self.uport.values():
                up.step()
            if self.layer == "upli":
                if self.mode == "vip2ip":
                    self._step_upli_vip2ip()
            elif self.layer == "tl":
                self._step_tl()
            elif self.layer == "dl":
                self._step_dl()
            elif self.layer == "rs":
                self._step_rs()
            elif self.layer == "pl":
                self._step_pl()
            if not self.up_ev.is_set() and self._side_ready("a") and self._side_ready("b"):
                self.link_up_cyc = self.c
                self.up_ev.set()
            self.c += 1

    def check_phase(self):
        for tc in self.tl_chk.values():
            tc.end_check()
        for s in "ab":
            if not self.is_ip[s]:
                continue
            if int(self._sig(s, "upli_err").value) != 0:
                self.chk.fail("SYS-ERR-1", f"{s}: upli_err {int(self._sig(s, 'upli_err').value):#x}")
            if self.layer != "upli" and int(self._sig(s, "tl_err").value) != 0:
                self.chk.fail("SYS-ERR-1", f"{s}: tl_err {int(self._sig(s, 'tl_err').value):#x}")
            if self.layer in ("rs", "pl") and int(self._sig(s, "rs_err").value) != 0:
                self.chk.fail("SYS-ERR-1", f"{s}: rs_err {int(self._sig(s, 'rs_err').value):#x}")
        self.logger.info(
            f"B2B [{self.layer}/{self.mode}] link_up@{self.link_up_cyc}, end@{self.c}, stats={self.stats}"
        )
        assert not self.chk.errors, f"{len(self.chk.errors)} B2B errors, first: {self.chk.errors[0]}"

    def report_phase(self):
        tag = self._opt("cov_tag", None)
        if not tag:
            return
        for c in self.tl_chk.values():
            c.cov.export(tag)
        for c in self.dl_chk.values():
            c.cov.export(tag)
        for c in self.rs_chk.values():
            c.cov.export(tag)
        for c in self.pcs_chk.values():
            c.cov.export(tag)
            for rc in c.rs.values():
                rc.cov.export(tag)


class B2bEnv(UpliEnv):
    """Unified layer-by-layer B2B environment: 4 UPLI agents + scoreboard + order checker + B2bCtl."""

    def build_phase(self):
        sc = {}
        try:
            sc = ConfigDB().get(self, "", "b2b_sc") or {}
        except Exception:
            pass
        seed = 1
        try:
            seed = ConfigDB().get(self, "", "b2b_seed")
        except Exception:
            pass
        lat = sc.get("rsp_latency", (1, 6))
        orig_bufs = sc.get("orig_bufs", {"rd": (8, 2), "wr": (4, 2)})
        comp_bufs = sc.get("comp_bufs", {"req": (4, 2), "orig": (8, 2)})
        gap = sc.get("gap", 0.0)
        cr_delay = sc.get("credit_delay", (0, 2))

        # Register Originators BEFORE Completers so ingress monitors always run before egress monitors
        # on the same clock edge (required for 0-cycle direct wire UPLI vip2vip).
        cfgs = []
        for i, s in enumerate("ab"):
            cfgs.append(UpliCfg(f"{s}_o", role=ORIGINATOR, my_id=IDS[s], num_ports=1, seed=seed * 31 + 2 * i,
                                rx_bufs=dict(orig_bufs), credit_delay=cr_delay, gap=gap, rsp_timeout=20000))
        for i, s in enumerate("ab"):
            cfgs.append(UpliCfg(f"{s}_c", role=COMPLETER, my_id=IDS[s], num_ports=1, seed=seed * 31 + 2 * i + 1,
                                rx_bufs=dict(comp_bufs), credit_delay=cr_delay, gap=gap,
                                rsp_latency=lat, rsp_in_order=sc.get("rsp_in_order", True)))
        ConfigDB().set(self, "", "upli_cfgs", cfgs)
        super().build_phase()
        self.ctl = B2bCtl("ctl", self)
        self.order = UpliOrderChecker("order", self)

    def connect_phase(self):
        super().connect_phase()
        for s in "ab":
            self.agent(f"{s}_o").monitor.req_ap.connect(self.order.ingress_export)
            self.agent(f"{s}_c").monitor.req_ap.connect(self.order.egress_export)

    def agent(self, pfx):
        return next(a for a in self.agents if a.cfg.prefix == pfx)

    async def wait_up(self):
        await self.ctl.up_ev.wait()
        for _ in range(30):
            await FallingEdge(cocotb.top.clk)
