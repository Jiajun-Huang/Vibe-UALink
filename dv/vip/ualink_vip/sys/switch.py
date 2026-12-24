"""System env for four accelerators through one switch (tb_switch_sys, CS chapter 9): accelerator a<k> is a
ualink_station whose port p is linked (DL-PL link model, ualink_vip.pl.StationPl) to port p of switch station
s<PERM[k]>; every switch port's Route Table maps every accelerator ID to its (station, port), so each port
plane p connects the accelerators' ports p.

SwitchEnv  per accelerator a VIP Originator (<a>_o) and a VIP Completer (<a>_c, collective-capable when
           collectives are on), each with monitor, scoreboard and coverage; a UpliOrderChecker from every
           Originator to every Completer for ordinary requests (collectives go to the CollChecker); a SwitchCtl.
SwitchCtl  per cycle: the link model (DL flits of every link rule-checked), DL enable firmware for all eight
           stations; at start the switch configuration (Route Tables, Accelerator ID registers, Group Tables,
           Address Mask Register); end_check(): drop counters against the requests sent to IDs with no route,
           collective counters against the CollChecker, error flags (SYS-ERR-1), link resets (SYS-LINK-1).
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
from ..coll import AMASK, SWITCH_CMDS, CollChecker, CollWorld
from ..coll.world import BLOCK_ACCESS
from ..env import UpliEnv
from ..env.ordering import UpliOrderChecker
from ..pl import PlCfg, StationPl
from .common import step_dl_port
from .station import EV_NAMES, bits, sec_cfg, sec_stat

SW_DEV_ID = 900

NA = 4
PERM = [2, 0, 3, 1]
IDS = [7, 1, 12, 4]
IDS_INC = [3, 0, 2, 1]          # INC: Group Table masks name Accelerator IDs 0..radix-1 (6.2.1)
DEAD = [9, 200]                 # 9: no Route Table entry (deny); 200: beyond the table (RT_ENTRIES = 16)


INVALID_GROUP = 9


def inc_groups(ids):
    """GroupID -> members. 9 (INVALID_GROUP) stays invalid; 10 has one member."""
    return {5: set(ids), 6: {ids[0], ids[2]}, 7: {ids[1], ids[2], ids[3]}, 10: {ids[3]}}


@dataclass
class SwitchCfg:
    np: int = 1
    r2v: int = 3
    pl: PlCfg = field(default_factory=PlCfg)
    coll: bool = False              # Accelerator IDs within the radix, Group Tables, collective-capable memories
    bc: bool = False                # Address Mask Register for Block Collectives
    sec: bool = False               # UALinkSec: end to end between neighbours in a ring of the accelerators
                                    # (8.5), collectives on every accelerator-switch link (8.6); other pairs in clear
    sec_swap: bool = False          # trigger live master key swaps (MK0 -> MK1) during traffic
    cbq: int = 8
    gap: float = 0.2
    max_delay: int = 6
    rsp_errors_ok: bool = False
    poison_ok: bool = False
    orig_bufs: dict = field(default_factory=lambda: {"rd": (6, 1), "wr": (3, 1)})
    comp_bufs: dict = field(default_factory=lambda: {"req": (3, 1), "orig": (6, 1)})
    orig_kw: dict = field(default_factory=dict)
    comp_kw: dict = field(default_factory=dict)
    seed: int = 1

    @property
    def ids(self):
        return IDS_INC if self.coll else IDS

    @property
    def dead(self):
        return [] if self.coll else DEAD


class SwitchCtl(uvm_component):
    def build_phase(self):
        self.sc: SwitchCfg = ConfigDB().get(self, "", "switch_cfg")
        self.chk = Checker(self.logger, "system")
        self.acc = [f"a{k}" for k in range(NA)]
        self.sides = self.acc + [f"s{k}" for k in range(4)]
        np = self.sc.np
        self.ev = {(s, p): [0] * 8 for s in self.sides for p in range(np)}
        self.fw_wait = {(s, p): 0 for s in self.sides for p in range(np)}
        self.configured = False
        self.up_at = None
        self.cyc = 0
        self.checked = False
        self.coll = None                    # set by the env: the CollChecker, when collectives are on

    def start_of_simulation_phase(self):
        dut, sc = cocotb.top, self.sc
        rng = random.Random(sc.seed * 7919 + zlib.crc32(self.get_full_name().encode()) + sc.np)
        self.link = StationPl(dut, sc.np, sc.r2v, sc.pl, rng, self.chk,
                              pairs=[(self.acc[k], f"s{PERM[k]}") for k in range(NA)], auth=sc.sec,
                              to_switch=self.acc)
        for s in self.sides:
            for n in self.link.in_pins + ("dl_fw_enable", "sec_cfg"):
                getattr(dut, f"{s}_{n}").value = 0
        dut.cfg_rt_we.value = dut.cfg_gt_we.value = dut.cfg_acc_we.value = 0
        dut.cfg_bc_amask.value = AMASK if sc.bc else 0

    def drive_sec(self, start: int = 0, swap_sides=()):
        dut, ids = cocotb.top, self.sc.ids
        sw_set = set(swap_sides)
        for k in range(NA):
            ak, sk, aid = self.acc[k], f"s{PERM[k]}", ids[k]
            kw = dict(pcrc=1, swap_delay=16, swap_timeout=40000)
            getattr(dut, f"{ak}_sec_cfg").value = sec_cfg(
                1, start, aid, [ids[k - 1], ids[(k + 1) % NA]], swap=int(ak in sw_set),
                inc=(SW_DEV_ID, PERM[k] * self.sc.np), **kw)
            getattr(dut, f"{sk}_sec_cfg").value = sec_cfg(     # a switch port holds INC keys only
                1, start, SW_DEV_ID, [], swap=int(sk in sw_set), inc=(aid, 0), **kw)

    def sec_ready(self) -> bool:
        dut, np = cocotb.top, self.sc.np
        return all(sec_stat(dut, s)["ready"][:np] == [1] * np for s in self.sides)

    def sig(self, s, n):
        return int(getattr(cocotb.top, f"{s}_{n}").value)

    async def run_phase(self):
        dut = cocotb.top
        await FallingEdge(dut.clk)
        while not int(dut.rst_n.value):
            await FallingEdge(dut.clk)
        if self.sc.sec:
            self.drive_sec(start=1)
            await FallingEdge(dut.clk)
            self.drive_sec(start=0)
        await self.program_routes()
        if self.sc.coll or self.sc.bc:
            await self.program_inc()
        if self.sc.sec:
            for _ in range(3000):          # three key resources per accelerator port
                if self.sec_ready():
                    break
                await FallingEdge(dut.clk)
            if not self.sec_ready():
                self.chk.fail("SYS-SEC-1", "switch UALinkSec initial key derivation timed out")
        self.configured = True
        while True:
            self.step()
            await FallingEdge(dut.clk)

    async def cfg_write(self, sig, values):
        dut = cocotb.top
        for v in values:
            await FallingEdge(dut.clk)
            getattr(dut, f"cfg_{sig}_we").value = 1
            for k, x in v.items():
                getattr(dut, f"cfg_{k}").value = x
        await FallingEdge(dut.clk)
        getattr(dut, f"cfg_{sig}_we").value = 0

    async def program_routes(self):
        """All entries deny after reset; allow ids[a] -> (PERM[a], p) on every port of plane p. One port also
        gets a wrong entry first, then the right one (a Route Table entry can be rewritten)."""
        np, ids = self.sc.np, self.sc.ids
        w = [dict(rt_port=0, rt_idx=ids[1], rt_allow=1, rt_station=3, rt_egress_port=0)]
        w += [dict(rt_port=s * np + p, rt_idx=ids[a], rt_allow=1, rt_station=PERM[a], rt_egress_port=p)
              for s in range(4) for p in range(np) for a in range(NA)]
        await self.cfg_write("rt", w)

    async def program_inc(self):
        """Accelerator ID register of every switch port, and the same Group Table on every port."""
        np, ids = self.sc.np, self.sc.ids
        await self.cfg_write("acc", [dict(acc_port=PERM[a] * np + p, acc_id=ids[a]) for a in range(NA)
                                     for p in range(np)])
        await self.cfg_write("gt", [dict(gt_port=g, gt_idx=gid, gt_valid=1, gt_mask=sum(1 << m for m in mem))
                                    for g in range(4 * np) for gid, mem in inc_groups(ids).items()])

    def step(self):
        np = self.sc.np
        ls = {}
        for i, s in enumerate(self.sides):
            st, evv, fw = self.sig(s, "link_state"), self.sig(s, "dl_ev"), 0
            for p in range(np):
                ls[(s, p)] = bits(st, p, 2)
                bit, self.fw_wait[(s, p)] = step_dl_port(
                    evv, ls[(s, p)], self.fw_wait[(s, p)], self.ev[(s, p)], i, p, delay_bias=2 * i,
                )
                fw |= bit << p
            getattr(cocotb.top, f"{s}_dl_fw_enable").value = fw
        self.link.step(ls)
        if self.up_at is None and all(self.sig(s, "link_up") == (1 << np) - 1 for s in self.sides):
            self.up_at = self.cyc
        if self.sc.sec and self.sc.sec_swap and self.up_at is not None:
            dt = self.cyc - self.up_at
            if dt == 120:
                self.drive_sec(swap_sides=self.acc)
            elif dt == 121:
                self.drive_sec()
            elif dt == 520:
                self.drive_sec(swap_sides=[f"s{k}" for k in range(4)])
            elif dt == 521:
                self.drive_sec()
        self.cyc += 1

    def links_up(self):
        return self.up_at is not None

    def end_check(self, n_dead):
        """n_dead: requests the accelerators sent to IDs with no route (the switch drops and counts them)."""
        dut, np = cocotb.top, self.sc.np
        self.checked = True
        for k, c in self.link.chk.items():
            c.end_check()
            self.logger.info(f"DL {k}: tx flits {c.flits} (payload {c.payload}, replayed {c.replayed}), TL flits "
                             f"{c.tl_count}, bad rx {self.ev[k][0]}, replays {self.ev[k][1]}")
        drops_q = [bits(int(dut.drop_req_cnt.value), g, 16) for g in range(4 * np)]
        drops_r = [bits(int(dut.drop_rsp_cnt.value), g, 16) for g in range(4 * np)]
        self.logger.info(f"switch: link up at {self.up_at}, now {self.cyc}; {n_dead} requests to IDs with no "
                         f"route, dropped per port {drops_q}; channel {self.link.stats}")
        if sum(drops_q) != n_dead:
            self.chk.fail("SYS-ERR-1", f"switch dropped {sum(drops_q)} requests, {n_dead} had no route")
        if sum(drops_r):
            self.chk.fail("SYS-ERR-1", f"switch dropped responses {drops_r}")
        if self.coll is not None:
            st = self.coll.stats
            if self.sc.coll:
                got = (int(dut.inc_coll_cnt.value), int(dut.inc_abort_cnt.value), int(dut.inc_stray_cnt.value))
                if got != (st["inc_ok"], st["inc_abort"], 0):
                    self.chk.fail("SYS-ERR-1", f"INC counters (done, refused, stray) {got}, expected "
                                  f"{(st['inc_ok'], st['inc_abort'], 0)}")
            if self.sc.bc:
                got = (int(dut.bc_coll_cnt.value), int(dut.bc_fail_cnt.value), int(dut.bc_stray_cnt.value))
                if got != (st["bc_ok"], st["bc_fail"], 0):
                    self.chk.fail("SYS-ERR-1", f"BC counters (done, failed, stray) {got}, expected "
                                  f"{(st['bc_ok'], st['bc_fail'], 0)}")
        if int(dut.sw_tl_err.value):
            self.chk.fail("SYS-ERR-1", f"switch tl_err {int(dut.sw_tl_err.value):#x}")
        for s in self.sides:
            for p in range(np):
                if any(self.ev[(s, p)][3:]):
                    self.chk.fail("SYS-ERR-1", f"{s}{p}: DL error events {dict(zip(EV_NAMES, self.ev[(s, p)]))}")
                if self.link.resets[(s, p)]:
                    self.chk.fail("SYS-LINK-1", f"{s}{p}: link went down")
        for s in self.acc:
            if self.sig(s, "upli_err") or self.sig(s, "tl_err"):
                self.chk.fail("SYS-ERR-1", f"{s}: upli_err {self.sig(s, 'upli_err'):#x} tl_err {self.sig(s, 'tl_err'):#x}")
        if self.sc.sec:
            for s in self.sides:
                st = sec_stat(dut, s)
                self.logger.info(f"{s}: UALinkSec {st}")
                for p in range(np):
                    # accelerators: err bit 0 records the pairs left in clear
                    if not (st["ready"][p] and not st["failed"][p] and st["err"][p] == int(s in self.acc)
                            and not st["auth_fail"][p] and not st["inc_failed"][p] and not st["inc_err"][p]
                            and not st["swap_timeout"][p] and st["rolls"][p] >= 2
                            and (not self.sc.sec_swap or st["swaps"][p] >= 1)):
                        self.chk.fail("SYS-SEC-1", f"{s} port {p}: {st}")

    def check_phase(self):
        assert self.checked, "the test never called end_check()"
        assert not self.chk.errors, f"{len(self.chk.errors)} system errors, first: {self.chk.errors[0]}"

    def report_phase(self):
        try:
            tag = ConfigDB().get(self, "", "cov_tag")
        except Exception:
            tag = None
        if tag:
            if hasattr(self.link, "export_cov"):
                self.link.export_cov(tag)
            if self.coll is not None:
                self.coll.cov.export(tag)


class SwitchEnv(UpliEnv):
    """ConfigDB "switch_cfg": a SwitchCfg. Agents <a>_o / <a>_c for a in a0..a3."""

    def build_phase(self):
        sc: SwitchCfg = ConfigDB().get(self, "", "switch_cfg")
        self.sc = sc
        self.world = None
        if sc.coll or sc.bc:
            self.world = CollWorld(sc.ids, inc_groups(sc.ids), sc.np, cbq=sc.cbq)
            ConfigDB().set(self, "*", "coll_world", self.world)
        groups = inc_groups(sc.ids) if self.world else {}
        gids = tuple(groups) + ((INVALID_GROUP,) if groups else ())
        cfgs = []
        for k in range(NA):
            me = sc.ids[k]
            kw = dict(num_ports=sc.np, my_id=me, gap=sc.gap, credit_delay=(0, sc.max_delay),
                      rsp_errors_ok=sc.rsp_errors_ok, poison_ok=sc.poison_ok, region_port=False)
            cfgs.append(UpliCfg(f"a{k}_o", role=ORIGINATOR, rx_bufs=dict(sc.orig_bufs),
                                seed=sc.seed * 31 + 2 * k, no_rsp_ids=tuple(sc.dead),
                                group_ids=gids, **sc.orig_kw, **kw))
            cfgs.append(UpliCfg(f"a{k}_c", role=COMPLETER, rx_bufs=dict(sc.comp_bufs),
                                seed=sc.seed * 31 + 2 * k + 1, group_ids=gids,
                                sb_skip_cmds=tuple(BLOCK_ACCESS) if sc.bc else (),
                                member_of=tuple(g for g, m in groups.items() if me in m), **sc.comp_kw, **kw))
        ConfigDB().set(self, "", "upli_cfgs", cfgs)
        super().build_phase()
        ConfigDB().set(self, "ctl", "switch_cfg", sc)
        self.ctl = SwitchCtl("ctl", self)
        dead = set(sc.dead)             # requests to IDs with no route never arrive (the drop counters check them)
        self.order = UpliOrderChecker("order", self, skip=lambda it: int(it.cmd) in SWITCH_CMDS or it.dst_id in dead)
        self.coll = CollChecker("coll", self, self.world, sec=sc.sec) if self.world else None
        if self.coll:
            for c in cfgs:
                self.coll.watch(c)

    def connect_phase(self):
        super().connect_phase()
        for a in self.agents:
            m = a.monitor
            if a.cfg.role == ORIGINATOR:
                m.req_ap.connect(self.order.ingress_export)
                if self.coll:
                    m.rsp_ap.connect(self.coll.export(a.cfg.prefix))
            else:
                m.req_ap.connect(self.order.egress_export)
                if self.coll:
                    m.req_ap.connect(self.coll.export(a.cfg.prefix))
        self.ctl.coll = self.coll

    def agent(self, prefix):
        return next(a for a in self.agents if a.cfg.prefix == prefix)
