"""Switch system tests (pyuvm, tb_switch_sys): four VIP accelerators, each behind a ualink_station, linked
port by port to a ualink_switch of four stations (SwitchEnv). Every accelerator sends random reads and writes
on every port to every accelerator, itself included (U-turn, 9.7.2), and some to IDs with no route, which the
switch must drop silently and count.

Checked: every UPLI rule on all eight interfaces, read data per Requester (scoreboards), every ordinary
request unchanged at the accelerator it names in 2.7.9 order, every DL flit on every link, drop counters,
all credits home, no error flags, no link down; with collectives also the CollChecker (responses, replicas,
multicast memory, Block requests, status buffers and outputs) and the switch's collective counters.

Environment: NUM_PORTS, SEED, DL_R2V.
"""
from __future__ import annotations

import os

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge
from pyuvm import ConfigDB, uvm_factory, uvm_test

from ualink._gen import ReqCmd
from ualink_vip.coll import BcSeq, CollCompleterDriver, IncSeq
from ualink_vip.env.tap import Tap
from ualink_vip.pl import PlCfg
from ualink_vip.seq_lib import UNICAST_MIX, UpliRandRwSeq
from ualink_vip.sys.common import clear_factory_overrides
from ualink_vip.sys.station import regions
from ualink_vip.sys.switch import NA, SwitchCfg, SwitchEnv
from ualink_vip.upli import UpliCompleterDriver

NP = int(os.environ.get("NUM_PORTS", "1"))
SEED = int(os.environ.get("SEED", "1"))
R2V = int(os.environ.get("DL_R2V", "3"))
SEC = os.environ.get("SEC", "0") == "1"
BASIC = ((ReqCmd.READ, 2), (ReqCmd.WRITE, 1), (ReqCmd.WRITE_FULL, 1))
LOSSY = dict(p_bad=0.03, p_fec=0.02, p_drop=0.02, latency=4, group=2)


class SwitchTest(uvm_test):
    N = 40                          # ordinary requests per accelerator port
    CMDS = BASIC
    DW = 0.0
    POISON = 0.0
    SC = {}
    N_INC = 0                       # Collective Primitives per accelerator port
    BC = False                      # a Block Collective program per accelerator port
    PL = {}
    HOT = None                      # every accelerator sends only to this one (index)
    MAX_CYCLES = 600000

    def build_phase(self):
        cocotb.top.rst_n.value = 0
        coll = bool(self.N_INC or self.BC)
        self.sc = SwitchCfg(np=NP, r2v=R2V, pl=PlCfg(**self.PL), coll=coll, bc=self.BC, sec=SEC,
                            seed=SEED, **self.SC)
        if coll:
            uvm_factory().set_type_override_by_type(UpliCompleterDriver, CollCompleterDriver)
        ConfigDB().set(None, "*", "switch_cfg", self.sc)
        cov_tag = f"sw_np{NP}_sec{int(SEC)}_{type(self).__name__}" if os.environ.get("COV_DIR") else None
        ConfigDB().set(None, "*", "cov_tag", cov_tag)
        self.env = SwitchEnv("env", self)
        self.n_dead = 0
        dead = set(self.sc.dead)

        def count(it):
            self.n_dead += it.dst_id in dead
        self.dead_tap = Tap("dead_tap", self, count)

    def connect_phase(self):
        for k in range(NA):
            self.env.agent(f"a{k}_o").monitor.req_ap.connect(self.dead_tap.analysis_export)

    async def run_phase(self):
        self.raise_objection()
        dut, sc, env = cocotb.top, self.sc, self.env
        cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
        await ClockCycles(dut.clk, 5)
        dut.rst_n.value = 1
        while not (env.ctl.configured and env.ctl.links_up()):       # the switch drops Requests to a down link (3.1.3)
            await FallingEdge(dut.clk)
        ids = sc.ids
        dst = [ids[self.HOT]] if self.HOT is not None else list(ids) * 4 + sc.dead
        tasks = []
        for k in range(NA):
            me, seqr = ids[k], env.originator(f"a{k}_o").seqr
            for p in range(NP):
                s = SEED * 1009 + 97 * k + p
                seqs = [UpliRandRwSeq(f"rw{k}{p}", n=self.N, dst_ids=tuple(dst), base=regions(me)[p], lines=32,
                                      seed=s, port=p, cmds=self.CMDS, dw=self.DW, poison=self.POISON)]
                if self.N_INC:
                    seqs.append(IncSeq(f"inc{k}{p}", env.world, me, p, self.N_INC, s + 1))
                if self.BC:
                    seqs.append(BcSeq(f"bc{k}{p}", env.world, me, p, s + 2, max_ns=2 * self.MAX_CYCLES))
                tasks += [cocotb.start_soon(q.start(seqr)) for q in seqs]
        try:
            for t in tasks:
                await t
        except Exception:
            from ualink_vip.sys.station import sec_stat
            ubc = dut.u_sw.u_bc
            self.logger.error(
                f"DIAG cyc={env.ctl.cyc} bc=({int(dut.bc_coll_cnt.value)},{int(dut.bc_fail_cnt.value)},"
                f"{int(dut.bc_stray_cnt.value)}) inc=({int(dut.inc_coll_cnt.value)},{int(dut.inc_abort_cnt.value)},"
                f"{int(dut.inc_stray_cnt.value)}) sw_tl_err={int(dut.sw_tl_err.value):#x} "
                f"ubc: i_q={int(ubc.i_q.value)} x_q={int(ubc.x_q.value)} pend={int(ubc.pend_q.value):#x} "
                f"wn={int(ubc.wn_q.value)}/{int(ubc.wexp.value)} sjn={int(ubc.sjn_q.value)} "
                f"ccnt={int(ubc.ccnt_q.value):#x} sp={int(ubc.sp_q.value)} cp={int(ubc.cp_q.value)}"
            )
            for side in env.ctl.sides:
                self.logger.error(f"DIAG {side} sec_stat={sec_stat(dut, side)}")
            for idx, side in enumerate(["s0", "s1", "s2", "s3"]):
                us = dut.u_sw.g_st[idx].g_sec[0].g_on.u_sec
                self.logger.error(
                    f"DIAG {side}.usec ti={int(us.ti_s_q.value)} ri={int(us.ri_s_q.value)} "
                    f"to_req={int(us.to_req_cnt_q.value)} ro_req={int(us.ro_req_cnt_q.value)} "
                    f"to_rsp={int(us.to_rsp_v_q.value)} ro_rsp={int(us.ro_rsp_v_q.value)} "
                    f"jf={int(us.jf.value):#x} tx_st={int(us.tx_stage.value)} rx_st={int(us.rx_stage.value)} "
                    f"t_req_r={int(us.t_req_r.value)} d_req_r={int(us.d_req_r.value)} "
                    f"r_req_v={int(us.r_req_v.value)} r_wr_v={int(us.r_wr_v.value)} "
                    f"a_req_v={int(us.a_req_v.value)} a_wr_v={int(us.a_wr_v.value)} "
                    f"rx_kd_wait={int(us.rx_kd_wait.value)} used={int(us.tx_used.value)}"
                )
            for side in ["a0", "a1", "a2", "a3"]:
                us = getattr(dut, f"u_{side}").g_sec[0].g_on.u_sec
                self.logger.error(
                    f"DIAG {side}.usec ti={int(us.ti_s_q.value)} ri={int(us.ri_s_q.value)} "
                    f"to_req={int(us.to_req_cnt_q.value)} ro_req={int(us.ro_req_cnt_q.value)} "
                    f"to_rsp={int(us.to_rsp_v_q.value)} ro_rsp={int(us.ro_rsp_v_q.value)} "
                    f"jf={int(us.jf.value):#x} tx_st={int(us.tx_stage.value)} rx_st={int(us.rx_stage.value)} "
                    f"t_req_r={int(us.t_req_r.value)} d_req_r={int(us.d_req_r.value)} "
                    f"r_req_v={int(us.r_req_v.value)} r_wr_v={int(us.r_wr_v.value)} "
                    f"a_req_v={int(us.a_req_v.value)} a_wr_v={int(us.a_wr_v.value)} "
                    f"rx_kd_wait={int(us.rx_kd_wait.value)} used={int(us.tx_used.value)}"
                )
            raise
        if self.BC:
            for _ in range(self.MAX_CYCLES // 100):
                if env.coll.status_seen():
                    break
                await ClockCycles(dut.clk, 100)
        await env.drain(timeout=self.MAX_CYCLES)
        await ClockCycles(dut.clk, 400)
        if env.coll:
            env.coll.final()
        env.ctl.end_check(self.n_dead)
        self.drop_objection()

    def final_phase(self):
        clear_factory_overrides()


@pyuvm.test()
class SwitchCleanTest(SwitchTest):
    """All-to-all random reads and writes through the switch, error-free links."""


@pyuvm.test()
class SwitchMixAtomicTest(SwitchTest):
    """All-to-all unicast command mix (DW partial writes, atomics, unsupported TARGET_ABORT) through the switch."""
    N = 50
    CMDS = UNICAST_MIX
    DW = 0.3
    SC = dict(rsp_errors_ok=True)


@pyuvm.test()
class SwitchStressOooTest(SwitchTest):
    """All-to-all unicast command mix with poisoned writes, slow out-of-order Completers, single-beat reads,
    DataError, and error responses through the switch."""
    N = 50
    CMDS = UNICAST_MIX
    DW = 0.3
    POISON = 0.03
    SC = dict(
        rsp_errors_ok=True,
        poison_ok=True,
        comp_kw=dict(rsp_latency=(0, 60), rsp_in_order=False, rsp_err=0.04, rd_data_err=0.03, rd_single_beat=0.25),
    )


@pyuvm.test()
class SwitchSingleBeatTest(SwitchTest):
    """Reads only, every Read Response in single-beat mode (CS 2.7.8), out of order: beats of Responses to different
    accelerators interleave on one port."""
    N = 10
    CMDS = ((ReqCmd.READ, 1),)
    SC = dict(comp_kw=dict(rsp_latency=(0, 60), rsp_in_order=False, rd_single_beat=1.0))


@pyuvm.test()
class SwitchStressTest(SwitchStressOooTest):
    """SwitchStressOooTest with multi-beat Read Responses only."""
    SC = {**SwitchStressOooTest.SC, "comp_kw": {**SwitchStressOooTest.SC["comp_kw"], "rd_single_beat": 0.0}}


@pyuvm.test()
class SwitchHotspotTest(SwitchTest):
    """Every accelerator sends only to accelerator 2: one egress per plane takes all the requests (arbitration
    fairness, packet locking, TL credit back-pressure through the switch), all responses leave it."""
    HOT = 2


@pyuvm.test()
class SwitchLossyTest(SwitchTest):
    """The same with CRC errors, FEC failures and lost DL flits on every link."""
    PL = LOSSY


@pyuvm.test()
class SwitchIncTest(SwitchTest):
    """Collective Primitives (ReadReduce with every ReduceOp / DataType and RoundMode, WriteMulticast,
    WriteFullMulticast, AtomicNRMulticast, refused ones) next to ordinary traffic."""
    N, N_INC = 20, 40


@pyuvm.test()
class SwitchIncLossyTest(SwitchTest):
    """The same over impaired links."""
    N, N_INC, PL = 10, 25, LOSSY


@pyuvm.test()
class SwitchBcTest(SwitchTest):
    """Block Collectives (Submission Queues, BROADCAST / REDUCE / ALL-REDUCE, strided, every ReduceOp and
    RoundMode, address masking, read / write / data errors, deallocation, termination) next to ordinary
    traffic."""
    N, BC, MAX_CYCLES = 20, True, 1500000


@pyuvm.test()
class SwitchBcLossyTest(SwitchTest):
    """The same over impaired links, with Collective Primitives mixed in."""
    N, N_INC, BC, PL, MAX_CYCLES = 10, 10, True, LOSSY, 1500000


@pyuvm.test()
class SwitchIncSecTest(SwitchTest):
    """INC security (CS 8.6): Collective Primitives under the INC keys on every accelerator-switch link, next to
    unicast traffic protected end to end through the switch (8.5) and unicast in clear; key rolls and a master
    key swap on all of them."""
    N, N_INC, MAX_CYCLES = 12, 24, 80000
    SC = dict(sec_swap=True)


@pyuvm.test()
class SwitchBcSecTest(SwitchTest):
    """The same with Block Collectives (standard and vendor CTYPEs) as well."""
    N, N_INC, BC, MAX_CYCLES = 10, 10, True, 600000
    SC = dict(sec_swap=True)
