"""End-to-end acceptance: accelerator UPLI -> station a (TL + DL per port) -> PL -> station b -> accelerator.

Both accelerators (upli_agent.Agent) issue random reads and writes on every port at the same time;
each Completer is a memory model. Every read returns what a reference memory predicts, every write
completes, request headers and data arrive unchanged. The PL model (dl_pl.StationPl) corrupts and
drops DL flits; link level replay must hide all of it. Every DL flit is rule-checked by the DL model.
At the end every UPLI credit is back with its owner in both directions, and no block reports an error.
"""
import os
import random
import zlib

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from dl_pl import PlCfg, StationPl
from upli_agent import Agent, connect, reset_poison

SEED = int(os.environ.get("SEED", "1"))
NP = int(os.environ.get("NUM_PORTS", "2"))
R2V = int(os.environ.get("DL_R2V", "3"))
RESIL = int(os.environ.get("DL_RESIL", "0"))          # Link Resiliency: two PLs per DL (tb_station_rs)
SEC = int(os.environ.get("SEC", "0"))                  # UALinkSec on every port (tb_station_pair SEC = 1)
SEC_THRESHOLD = 8                                      # transactions per derived key: many KeyDerive flows
SEC_MK = [bytes(range(32)), bytes(range(100, 132))]
CAPS_STATION = {k: (int(os.environ.get(f"UPLI_{k.upper()}_POOL", "2")), int(os.environ.get("UPLI_VC", "1")))
                for k in ("req", "orig", "rd", "wr")}
AGENT_CAPS = {"c_req": (3, 1), "c_orig": (6, 1), "o_rd": (6, 1), "o_wr": (3, 1)}
EV_NAMES = ["bad_rx", "replay", "replay_req", "llr_err", "unpack_err", "msg_err", "frame_err", "unpack_ovf"]


def field(v, i, w):
    return (v >> (i * w)) & ((1 << w) - 1)


def sec_cfg(en, start, acc_id, peer_id, threshold=SEC_THRESHOLD, enc=1, auth=1, pcrc=0, swap=0):
    """sec_cfg_pkg::sec_cfg_t, packed (first field in the highest bits); peer 0 = peer_id, port p <-> port p."""
    v = 0
    for val, w in ((en, 1), (enc, 1), (auth, 1), (pcrc, 1), (start, 1), (swap, 1), (threshold, 32), (acc_id, 10),
                   (0, 10), (peer_id, 10), (0, 20), (0b01, 2),
                   (int.from_bytes(SEC_MK[1], "big"), 256), (int.from_bytes(SEC_MK[0], "big"), 256)):
        v = (v << w) | val
    return v


def sec_stat(dut, s):
    """sec_cfg_pkg::sec_stat_t of station s: {field: [per port]}."""
    v = int(getattr(dut, f"{s}_sec_stat").value)
    return {"auth_fail": [field(v, p, 16) for p in range(4)], "swaps": [field(v >> 64, p, 16) for p in range(4)],
            "rolls": [field(v >> 128, p, 16) for p in range(4)], "err": [field(v >> 192, p, 2) for p in range(4)],
            "failed": [field(v >> 200, p, 2) for p in range(4)], "ready": [field(v >> 208, p, 1) for p in range(4)]}


def sub_states(dut, s, p):
    """The two DL sub state machines of port p (Link Resiliency): [PL A, PL B], 4 = DL PwrDn."""
    v = int(getattr(dut, f"{s}_dl_sub_state").value)
    return [field(v, 2 * p, 3), field(v, 2 * p + 1, 3)]


async def run(dut, name, n_req, pl_cfg, max_cycles=400000, make_pl=None, agent_kw=None, hook=None,
              allow_resets=False, settle=400, credits_lost=()):
    """make_pl(dut, rng) -> a PL model in place of StationPl (tb_station_rs: rs_pl.RsPl). A PL model may
    name the pins it drives (in_pins), the configuration pins to clear (cfg_pins), and carry a register-
    level firmware (firmware: step() every cycle) in place of the pin firmware here (tb_accel).
    hook(cyc) runs every cycle (Link Folding scenarios); allow_resets: DL resets are expected;
    credits_lost: (station, channel) whose credit balance is not checked (a dropped beat keeps its credit)."""
    rng = random.Random(SEED * 7919 + zlib.crc32(name.encode()) + NP)
    reset_poison()
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    issued = {}
    ids = {"a": 21, "b": 6}
    ag = {s: Agent(dut, s, ids[s], [ids["b" if s == "a" else "a"]], NP, n_req, AGENT_CAPS,
                   random.Random(rng.random()), issued, **(agent_kw or {}))
          for s in ("a", "b")}
    connect(list(ag.values()))
    pl = make_pl(dut, random.Random(rng.random())) if make_pl else \
        StationPl(dut, NP, R2V, pl_cfg, random.Random(rng.random()))
    for a in ag.values():
        a.reset_outputs()
    firmware = getattr(pl, "firmware", None)
    for s in ("a", "b"):
        pins = getattr(pl, "in_pins", ("pcs_rx_valid", "pcs_rx_port_id", "pcs_rx_n", "pcs_rx_blk")) if make_pl else \
            ("tx_pd_ready", "tx_pd_flit_start", "tx_pd_group_start", "tx_pd_port_id", "rx_pd_valid",
             "rx_pd_flit_start", "rx_pd_data_err", "rx_pd_data", "rx_pd_link_event", "rx_pd_port_id")
        for n in pins + (() if firmware else ("dl_fw_enable",)):
            getattr(dut, f"{s}_{n}").value = 0
        if make_pl:
            for n in getattr(pl, "cfg_pins", ("dl_err_inject", "lw_req", "lw_tgt", "lw_prio", "lw_lock_clr",
                                               "ras_ctl", "cfg_recover_en")):
                getattr(dut, f"{s}_{n}").value = int(n == "cfg_recover_en")
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 5)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    if SEC and not firmware:                           # UALinkSec on: derive the keys while the links come up
        for s in ("a", "b"):
            getattr(dut, f"{s}_sec_cfg").value = sec_cfg(1, 1, ids[s], ids["b" if s == "a" else "a"])
    fw_wait = {(s, p): 0 for s in ("a", "b") for p in range(NP)}
    ev = {(s, p): [0] * 8 for s in ("a", "b") for p in range(NP)}
    up_at = None
    for cyc in range(max_cycles):
        await FallingEdge(dut.clk)
        if SEC and not firmware and cyc == 0:
            for s in ("a", "b"):
                getattr(dut, f"{s}_sec_cfg").value = sec_cfg(1, 0, ids[s], ids["b" if s == "a" else "a"])
        ls = {}
        for s in ("a", "b"):
            st = int(getattr(dut, f"{s}_link_state").value)
            evv = int(getattr(dut, f"{s}_dl_ev").value)
            fw = 0
            for p in range(NP):
                ls[(s, p)] = field(st, p, 2)
                e = field(evv, p, 8)
                for i in range(8):
                    ev[(s, p)][i] += (e >> i) & 1
                # firmware: enable DL Idle -> DL NOP a little after the DL (or, with Link Resiliency, one of
                # its PLs' sub state machines) reaches DL Idle
                if ls[(s, p)] == 1 or (RESIL and 1 in sub_states(dut, s, p)):
                    fw_wait[(s, p)] += 1
                    if fw_wait[(s, p)] == 20 + 3 * p + (5 if s == "b" else 0):
                        fw |= 1 << p
                else:
                    fw_wait[(s, p)] = 0
            if not firmware:
                getattr(dut, f"{s}_dl_fw_enable").value = fw
        if firmware:
            firmware.step()
        pl.step(ls)
        if hook:
            hook(cyc)
        for a in ag.values():
            a.step()
        if up_at is None and all(int(getattr(dut, f"{s}_link_up").value) == (1 << NP) - 1 for s in ("a", "b")):
            up_at = cyc
        if all(a.finished() for a in ag.values()) and (hook is None or hook.done):
            break
    else:
        extra = ""
        if SEC:
            extra = "; UALinkSec " + str({s: sec_stat(dut, s) for s in ("a", "b")})
        raise AssertionError(f"{name}: timeout; done {[(s, a.done, a.handled) for s, a in ag.items()]}; link up at "
                             f"{up_at}{extra}")
    # let every credit go home
    for _ in range(settle):
        await FallingEdge(dut.clk)
        cyc += 1
        pl.step({(s, p): int(getattr(dut, f"{s}_link_state").value) >> (2 * p) & 3 for s in ("a", "b")
                 for p in range(NP)})
        if firmware:
            firmware.step()
        if hook:
            hook(cyc)
        for a in ag.values():
            a.step()
    for k, c in pl.chk.items():
        dut._log.info(f"{name} {k}: tx flits {c.flits} (nop {c.nops}, payload {c.payload}, replayed {c.replayed}), "
                      f"tl flits {c.tl_count}, ev {dict(zip(EV_NAMES, ev[k]))}")
    dut._log.info(f"{name}: NUM_PORTS {NP}, {n_req} requests per port each way, link up at {up_at}, "
                  f"done at {cyc}; channel {pl.stats}")
    if SEC:
        for s in ("a", "b"):
            st = sec_stat(dut, s)
            dut._log.info(f"{name} {s}: UALinkSec {st}")
            for p in range(NP):
                assert st["ready"][p] and not st["failed"][p] and not st["err"][p] and not st["auth_fail"][p], \
                    f"{s} port {p}: UALinkSec status {st}"
                assert st["rolls"][p] >= 2, f"{s} port {p}: too few KeyDerive flows {st['rolls']}"
    for s in ("a", "b"):
        assert int(getattr(dut, f"{s}_upli_err").value) == 0, f"{s}: upli_err {getattr(dut, f'{s}_upli_err').value}"
        assert int(getattr(dut, f"{s}_tl_err").value) == 0, f"{s}: tl_err"
        for p in range(NP):
            e = ev[(s, p)]
            assert e[3:] == [0] * 5, f"{s}{p}: DL error events {e}"
            assert allow_resets or pl.resets[(s, p)] == 0, f"{s}{p}: link went down"
    # credits: what the station released to us is all back with us, and vice versa
    for s, a in ag.items():
        st = getattr(dut, f"u_{s}")
        if make_pl:
            st = pl.station(s).u_station                       # ualink_station_rs: its ualink_station
        for ch, (pool, vc) in CAPS_STATION.items():
            t = a.tx[f"o_{ch}" if ch in ("req", "orig") else f"c_{ch}"]
            for p in range(NP):
                if (s, ch) in credits_lost:
                    continue
                if t.cnt[p] != [vc] * 4 + [pool]:
                    r = getattr(st, f"u_in_{ch}").u_rcv
                    pend, grant = int(r.pend_q.value), int(r.grant_q.value)
                    raise AssertionError(
                        f"{s} {ch} port {p}: agent holds {t.cnt[p]}; station pend "
                        f"{[field(pend, 5 * p + k, 8) for k in range(5)]} grant {[field(grant, 5 * p + k, 8) for k in range(5)]}"
                        f" out_valid {getattr(st, f'u_in_{ch}').out_valid.value}")
        senders = {"c_req": st.u_out_req.u_cs_req, "c_orig": st.u_out_req.u_cs_orig,
                   "o_rd": st.u_out_rsp.u_cs_rd, "o_wr": st.u_out_rsp.u_cs_wr}
        for ch, snd in senders.items():
            pool_c, vc_c = int(snd.pool_cnt.value), int(snd.vc_cnt.value)
            assert a.rx[ch].idle()
            for p in range(NP):
                got = [field(vc_c, 4 * p + v, 8) for v in range(4)] + [field(pool_c, p, 8)]
                assert got == a.rx[ch].cap, f"{s} station {ch} sender port {p}: holds {got}, released {a.rx[ch].cap}"
    return ag, pl


@cocotb.test()
async def clean(dut):
    """Random reads and writes on every port, both ways, error-free link."""
    await run(dut, "clean", 60, PlCfg())


@cocotb.test()
async def local_fault(dut):
    """Local faults shorter than the fault delay on one port of each station while traffic runs: a long one
    (12 flit times, more than the 3-bit sequence range) and a short one. The links stay up, nothing is lost."""
    await run(dut, "local_fault", 60, PlCfg(lf=[("b", NP - 1, 400, 120), ("a", 0, 900, 30)]))


@cocotb.test()
async def lossy(dut):
    """The same with CRC errors, FEC failures and lost DL flits on every link."""
    await run(dut, "lossy", 60, PlCfg(p_bad=0.04, p_fec=0.02, p_drop=0.02, latency=4, group=2))
