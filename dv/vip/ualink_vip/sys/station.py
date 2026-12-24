"""System env for two UALink stations linked end to end (tb_station_pair, tb_station_rs, tb_station_phy,
tb_accel): accelerator a <-> station a <-> link <-> station b <-> accelerator b.

StationEnv  per station s a VIP Originator on interface <s>_o and a VIP Completer (memory) on <s>_c, each
            with its monitor (every UPLI rule), scoreboard (every read checked against what the
            Originator wrote) and coverage; a UpliOrderChecker from every <s>_o to every <s>_c (each request
            arrives unchanged, routed to the accelerator it names, in 2.7.9 order); a StationCtl.
StationCtl  per cycle at the falling edge: the link model (ualink_vip.pl: DL-PL, RS-PCS or PMA level, which
            also rule-checks every DL flit), the DL enable firmware (pins, or register-level firmware over
            APB when the link model carries one), UALinkSec configuration, DL event counters, scenario hooks;
            end_check(): status outputs (SYS-ERR-1), link resets (SYS-LINK-1), UALinkSec (SYS-SEC-1).
"""
from __future__ import annotations

import random
import zlib
from dataclasses import dataclass, field

import cocotb
from cocotb.triggers import FallingEdge
from pyuvm import ConfigDB, uvm_component

from ..cfg import COMPLETER, ORIGINATOR, UpliCfg
from ..checks import Checker
from ..env import UpliEnv
from ..env.ordering import UpliOrderChecker
from .common import step_dl_port

EV_NAMES = ["bad_rx", "replay", "replay_req", "llr_err", "unpack_err", "msg_err", "frame_err", "unpack_ovf"]
SEC_THRESHOLD = 8                                      # transactions per derived key: many KeyDerive flows
SEC_MK = [bytes(range(32)), bytes(range(100, 132))]
SEC_INC_MK = [bytes(range(50, 82)), bytes(range(200, 232))]      # 8.6.4: never the accelerators' own keys
DEFAULT_IDS = {"a": 21, "b": 6}


def bits(v, i, w):
    return (v >> (i * w)) & ((1 << w) - 1)


def regions(src_id):
    """Address regions an Originator uses in a destination's memory: disjoint per Originator, so each
    interface's scoreboard sees every write to the memory it checks."""
    return [0x1_2345_6700_0000 + (src_id << 28) + (i << 20) for i in range(6)]


def sec_cfg(en, start, acc_id, peers, threshold=SEC_THRESHOLD, enc=1, auth=1, pcrc=0,
            swap=0, swap_delay=0, swap_timeout=0, inc=None, inc_mk=SEC_INC_MK):
    """sec_cfg_pkg::sec_cfg_t, packed (first field in the highest bits). peers: up to two accelerator IDs
    protected end to end, port p <-> port p. inc: (neighbour ID, its port for our port 0) with INC security."""
    peers = [peers] if isinstance(peers, int) else list(peers)
    pid = peers + [0] * (2 - len(peers))
    v = 0
    for x, w in ((en, 1), (enc, 1), (auth, 1), (pcrc, 1), (int(inc is not None), 1), (start, 1), (swap, 1),
                 (swap_delay, 16), (swap_timeout, 16), (threshold, 32),
                 (acc_id, 10), (pid[1], 10), (pid[0], 10), (0, 20), ((1 << len(peers)) - 1, 2),
                 (int.from_bytes(SEC_MK[1], "big"), 256), (int.from_bytes(SEC_MK[0], "big"), 256),
                 ((inc or (0, 0))[0], 10), ((inc or (0, 0))[1], 10),
                 (int.from_bytes(inc_mk[1], "big"), 256), (int.from_bytes(inc_mk[0], "big"), 256)):
        v = (v << w) | x
    return v


def sec_stat(dut, s):
    """sec_cfg_pkg::sec_stat_t of station s: {field: [per port]}."""
    v = int(getattr(dut, f"{s}_sec_stat").value)
    return {"auth_fail": [bits(v, p, 16) for p in range(4)], "swaps": [bits(v >> 64, p, 16) for p in range(4)],
            "rolls": [bits(v >> 128, p, 16) for p in range(4)], "err": [bits(v >> 192, p, 2) for p in range(4)],
            "failed": [bits(v >> 200, p, 2) for p in range(4)], "ready": [bits(v >> 208, p, 1) for p in range(4)],
            "swap_active": [bits(v >> 212, p, 1) for p in range(4)],
            "swap_timeout": [bits(v >> 216, p, 1) for p in range(4)],
            "inc_failed": [bits(v >> 220, p, 1) for p in range(4)],
            "inc_err": [bits(v >> 224, p, 1) for p in range(4)]}


def sub_states(dut, s, p):
    """The two DL sub state machines of port p (Link Resiliency): [PL A, PL B], 4 = DL PwrDn."""
    v = int(getattr(dut, f"{s}_dl_sub_state").value)
    return [bits(v, 2 * p, 3), bits(v, 2 * p + 1, 3)]


@dataclass
class StationCfg:
    """One two-station system test. link(dut, rng, chk) builds the link model (ualink_vip.pl)."""
    np: int = 2
    link: object = None
    resil: bool = False                 # Link Resiliency: DL enable also on a sub state machine in DL Idle
    sec: bool = False                   # UALinkSec through the sec_cfg pins (not with register firmware)
    ids: dict = field(default_factory=lambda: dict(DEFAULT_IDS))
    # accelerator (VIP) knobs
    gap: float = 0.2
    max_delay: int = 6                  # credit return delay (cycles)
    watchdog: int | None = None
    start_at: int = 0                   # no request before this cycle (firmware configures the station first)
    rsp_errors_ok: bool = False
    poison_ok: bool = False
    orig_bufs: dict = field(default_factory=lambda: {"rd": (6, 1), "wr": (3, 1)})
    comp_bufs: dict = field(default_factory=lambda: {"req": (3, 1), "orig": (6, 1)})
    dut_bufs: dict = field(default_factory=dict)      # the stations' own receive buffers by channel (UPLI-CR-5)
    orig_kw: dict = field(default_factory=dict)
    comp_kw: dict = field(default_factory=dict)
    cr4_skip: dict = field(default_factory=dict)      # prefix -> channels left out of UPLI-CR-4
    # system checks
    allow_resets: bool = False
    allow_drop: bool = False            # requests may be lost (RAS): the order checker does not want them all
    seed: int = 1


class StationCtl(uvm_component):
    def build_phase(self):
        self.sc: StationCfg = ConfigDB().get(self, "", "station_cfg")
        self.chk = Checker(self.logger, "system")
        np = self.sc.np
        self.ev = {(s, p): [0] * 8 for s in "ab" for p in range(np)}
        self.fw_wait = {(s, p): 0 for s in "ab" for p in range(np)}
        self.hooks = []
        self.up_at = None
        self.cyc = 0
        self.checked = False
        self.link = None

    def start_of_simulation_phase(self):
        dut = cocotb.top
        rng = random.Random(self.sc.seed * 7919 + zlib.crc32(self.get_full_name().encode()) + self.sc.np)
        self.link = self.sc.link(dut, rng, self.chk)
        self.firmware = getattr(self.link, "firmware", None)
        for s in "ab":
            for n in self.link.in_pins + (() if self.firmware else ("dl_fw_enable",)):
                getattr(dut, f"{s}_{n}").value = 0
            for n in self.link.cfg_pins:
                getattr(dut, f"{s}_{n}").value = int(n == "cfg_recover_en")

    def sig(self, s, n):
        return int(getattr(cocotb.top, f"{s}_{n}").value)

    def link_states(self):
        return {(s, p): self.sig(s, "link_state") >> (2 * p) & 3 for s in "ab" for p in range(self.sc.np)}

    def all_up(self):
        return all(self.sig(s, "link_up") == (1 << self.sc.np) - 1 for s in "ab")

    async def run_phase(self):
        dut, sc = cocotb.top, self.sc
        await FallingEdge(dut.clk)                       # the test holds reset from its build phase
        while not int(dut.rst_n.value):
            await FallingEdge(dut.clk)
        if sc.sec and not self.firmware:                 # derive the keys while the links come up
            for s in "ab":
                getattr(dut, f"{s}_sec_cfg").value = sec_cfg(1, 1, sc.ids[s], sc.ids["b" if s == "a" else "a"])
        while True:
            await FallingEdge(dut.clk)
            self.step()

    def step(self):
        dut, sc, cyc = cocotb.top, self.sc, self.cyc
        if sc.sec and not self.firmware and cyc == 0:
            for s in "ab":
                getattr(dut, f"{s}_sec_cfg").value = sec_cfg(1, 0, sc.ids[s], sc.ids["b" if s == "a" else "a"])
        ls = self.link_states()
        for s in "ab":
            evv = self.sig(s, "dl_ev")
            fw = 0
            for p in range(sc.np):
                bit, self.fw_wait[(s, p)] = step_dl_port(
                    evv, ls[(s, p)], self.fw_wait[(s, p)], self.ev[(s, p)], 0, p,
                    delay_bias=5 if s == "b" else 0,
                    extra_idle=sc.resil and 1 in sub_states(dut, s, p),
                )
                fw |= bit << p
            if not self.firmware:
                getattr(dut, f"{s}_dl_fw_enable").value = fw
        if self.firmware:
            self.firmware.step()
        self.link.step(ls)
        for h in self.hooks:
            h(cyc)
        if self.up_at is None and self.all_up():
            self.up_at = cyc
        self.cyc += 1

    def hooks_done(self):
        return all(getattr(h, "done", True) for h in self.hooks)

    def end_check(self):
        """Status outputs, link resets and UALinkSec, now (the test calls it when its traffic is over)."""
        dut, sc = cocotb.top, self.sc
        self.checked = True
        for k, c in self.link.chk.items():
            self.logger.info(f"DL {k}: tx flits {c.flits} (nop {c.nops}, payload {c.payload}, replayed "
                             f"{c.replayed}), TL flits {c.tl_count}, events {dict(zip(EV_NAMES, self.ev.get(k, [])))}")
        self.logger.info(f"link up at {self.up_at}, now {self.cyc}; channel {self.link.stats}")
        for s in "ab":
            if self.sig(s, "upli_err"):
                self.chk.fail("SYS-ERR-1", f"{s}: upli_err {self.sig(s, 'upli_err'):#x}")
            if self.sig(s, "tl_err"):
                self.chk.fail("SYS-ERR-1", f"{s}: tl_err {self.sig(s, 'tl_err'):#x}")
            for p in range(sc.np):
                e = self.ev[(s, p)]
                if any(e[3:]):
                    self.chk.fail("SYS-ERR-1", f"{s}{p}: DL error events {dict(zip(EV_NAMES[3:], e[3:]))}")
                if not sc.allow_resets and self.link.resets[(s, p)]:
                    self.chk.fail("SYS-LINK-1", f"{s}{p}: link went down {self.link.resets[(s, p)]} times")
        self.link.end_check(self.chk.fail)
        if sc.sec and not self.firmware:
            for s in "ab":
                st = sec_stat(dut, s)
                self.logger.info(f"{s}: UALinkSec {st}")
                for p in range(sc.np):
                    if not (st["ready"][p] and not st["failed"][p] and not st["err"][p] and not st["auth_fail"][p]
                            and st["rolls"][p] >= 2):
                        self.chk.fail("SYS-SEC-1", f"{s} port {p}: {st}")

    def check_phase(self):
        if not self.checked:
            self.end_check()
        assert not self.chk.errors, f"{len(self.chk.errors)} system errors, first: {self.chk.errors[0]}"

    def report_phase(self):
        try:
            tag = ConfigDB().get(self, "", "cov_tag")
        except Exception:
            tag = None
        if tag and self.link is not None:
            if hasattr(self.link, "export_cov"):
                self.link.export_cov(tag)
            fw_map = getattr(self.firmware, "fw", None)
            if isinstance(fw_map, dict):
                for fw in fw_map.values():
                    if fw.apb_chk is not None:
                        fw.apb_chk.cov.export(tag)


class StationEnv(UpliEnv):
    """ConfigDB "station_cfg": a StationCfg. The UPLI agents are named <s>_o / <s>_c."""

    def build_phase(self):
        sc: StationCfg = ConfigDB().get(self, "", "station_cfg")
        self.sc = sc
        cfgs = []
        for i, s in enumerate("ab"):
            kw = dict(num_ports=sc.np, my_id=sc.ids[s], gap=sc.gap, credit_delay=(0, sc.max_delay),
                      rsp_errors_ok=sc.rsp_errors_ok, poison_ok=sc.poison_ok)
            cfgs.append(UpliCfg(f"{s}_o", role=ORIGINATOR, rx_bufs=dict(sc.orig_bufs),
                                exp_bufs={k: v for k, v in sc.dut_bufs.items() if k in ("req", "orig")},
                                watchdog=sc.watchdog, seed=sc.seed * 31 + 2 * i,
                                cr4_skip=tuple(sc.cr4_skip.get(f"{s}_o", ())), **sc.orig_kw, **kw))
            cfgs.append(UpliCfg(f"{s}_c", role=COMPLETER, rx_bufs=dict(sc.comp_bufs),
                                exp_bufs={k: v for k, v in sc.dut_bufs.items() if k in ("rd", "wr")},
                                seed=sc.seed * 31 + 2 * i + 1, cr4_skip=tuple(sc.cr4_skip.get(f"{s}_c", ())),
                                **sc.comp_kw, **kw))
        ConfigDB().set(self, "", "upli_cfgs", cfgs)
        super().build_phase()
        ConfigDB().set(self, "ctl", "station_cfg", sc)
        self.ctl = StationCtl("ctl", self)
        self.order = UpliOrderChecker("order", self, allow_drop=sc.allow_drop)

    def connect_phase(self):
        super().connect_phase()
        for s in "ab":
            self.agent(f"{s}_o").monitor.req_ap.connect(self.order.ingress_export)
            self.agent(f"{s}_c").monitor.req_ap.connect(self.order.egress_export)

    def agent(self, prefix):
        return next(a for a in self.agents if a.cfg.prefix == prefix)

    def peer(self, s):
        return "b" if s == "a" else "a"
