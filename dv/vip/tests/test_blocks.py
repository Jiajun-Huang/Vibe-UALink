"""pytest entries for the block-level tests (blocks/): one RTL block against its Python model."""
from __future__ import annotations

import random
import subprocess

import pytest

from ualink.upli.credit import port_capacity, sv_bufs

from port_bufs import NEED, legal, rand_port_bufs
from srcs import COMMON, DL_SRC, INC_SRC, PCS_SRC, RS_SRC, SEC_CORE_SRC, TB, TL_SRC, rtl, station_src, switch_src
from ualink_vip import sim

R = sim.ROOT
BLOCKS = sim.Path(__file__).resolve().parent / "blocks"
UPLI_CREDIT_SRC = rtl("upli", "upli_conn", "upli_credit_sender", "upli_credit_receiver", "upli_tdm") + \
    [R / "dv/sva/upli_conn_chk.sv", R / "dv/sva/upli_credit_chk.sv"]


def run(top, sources, module, name, params=None, env=None, testcase=None):
    sim.run(top, COMMON + sources, module, name, params=params, env=env, testcase=testcase, test_dir=BLOCKS)


def test_pkg_probe():
    """Bit order of every SV struct in ualink_pkg against the Python codecs."""
    sim.run("ualink_pkg_probe", [R / "rtl/common/ualink_pkg.sv", TB / "ualink_pkg_probe.sv"], "blk_pkg_probe",
            "blk_pkg_probe", test_dir=BLOCKS)


def test_tl_tx():
    run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "blk_tl_tx", "blk_tl_tx",
        dict(REQ_DEPTH=32, ORIG_DEPTH=64, RSP_DEPTH=32, RD_DEPTH=64))


def test_tl_rx():
    run("tl_rx", [R / "rtl/tl/tl_rx.sv"], "blk_tl_rx", "blk_tl_rx")


@pytest.mark.parametrize("auth", [0, 1])
def test_tl_loop(auth):
    run("tb_tl_loop", TL_SRC + [TB / "tb_tl_loop.sv"], "blk_tl_loop", f"blk_tl_loop_auth{auth}", {"AUTH": auth})


def test_tl_auth_wrrsp_order():
    run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "blk_tl_spec", "blk_tl_auth_wrrsp_order",
        dict(AUTH=1), testcase=["TlAuthWrRspOrderTest"])


def test_tl_rx_spec_checks():
    run("tl_rx", [R / "rtl/tl/tl_rx.sv"], "blk_tl_spec", "blk_tl_rx_spec_checks",
        dict(AUTH=1), testcase=["TlRxSpecChecksTest"])


def test_tl_shared_data_buf():
    run("ualink_tl", TL_SRC, "blk_tl_spec", "blk_tl_shared_data_buf",
        dict(REQ_Q=8, RSP_Q=8, REQ_DATA=16, RSP_DATA=16), testcase=["TlSharedDataBufTest"])


def test_tl_cache_by_src():
    run("ualink_tl", TL_SRC, "blk_tl_spec", "blk_tl_cache_by_src",
        dict(REQ_Q=16, RSP_Q=16, REQ_DATA=16, RSP_DATA=16, TX_CACHE_BY_SRC=1, RX_CACHE_BY_SRC=1),
        testcase=["TlCacheBySrcTest"])


def test_tl_backoff_mode():
    run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "blk_tl_spec", "blk_tl_backoff_mode",
        dict(USE_ADDR_CACHE=0, MAX_UNC_REQ=1), testcase=["TlBackoffModeTest"])


def test_tl_per_vc_flow_control():
    run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "blk_tl_spec", "blk_tl_per_vc_fc",
        dict(REQ_DEPTH=16, ORIG_DEPTH=32, RSP_DEPTH=16, RD_DEPTH=32),
        testcase=["TlPerVcFlowControlTest"])


def test_tl_single_beat_block_rsp():
    run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "blk_tl_spec", "blk_tl_sb_blk",
        dict(REQ_DEPTH=16, ORIG_DEPTH=32, RSP_DEPTH=16, RD_DEPTH=32),
        testcase=["TlSingleBeatBlockRspTest"])


def test_tl_shared_data_init():
    run("ualink_tl", TL_SRC, "blk_tl_spec", "blk_tl_shared_init",
        dict(REQ_Q=8, RSP_Q=8, REQ_DATA=16, RSP_DATA=16, SHARED_DATA_BUF=1),
        testcase=["TlSharedDataInitTest"])


def test_tl_nop_message_pair():
    run("ualink_tl", TL_SRC, "blk_tl_spec", "blk_tl_nop_pair",
        dict(REQ_Q=8, RSP_Q=8, REQ_DATA=16, RSP_DATA=16),
        testcase=["TlNopMessagePairTest"])


def test_tl_auth_multi_slot_pack():
    run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "blk_tl_spec", "blk_tl_auth_pack",
        dict(AUTH=1, REQ_DEPTH=16, ORIG_DEPTH=32, RSP_DEPTH=16, RD_DEPTH=32),
        testcase=["TlAuthMultiSlotPackTest"])


def test_dl_pair():
    run("tb_dl_pair", DL_SRC + [TB / "tb_dl_pair.sv"], "blk_dl_pair", "blk_dl_pair",
        dict(REPLAY=16, R2V=3, ACK_TIMEOUT=4096, REPLAY_LIMIT=50, FAULT_DELAY=400, LF_HOLD=300))


def test_dl_msg_spec():
    run("dl_msg", [R / "rtl/dl/dl_msg.sv"], "blk_dl_spec", "blk_dl_msg_spec",
        dict(LW=1, LW_REQ=1), testcase=["DlMsgSpecTest"])


def test_dl_link_spec():
    run("dl_link", [R / "rtl/dl/dl_link.sv"], "blk_dl_spec", "blk_dl_link_spec",
        dict(FAULT_DELAY=64, FLIT_TIME=10, LF_HOLD=30), testcase=["DlLinkLfHoldTest"])


def test_dl_resil_spec():
    run("dl_resil", rtl("dl", "dl_rx", "dl_link", "dl_resil"), "blk_dl_spec", "blk_dl_resil_spec",
        dict(R2V=3, FAULT_DELAY=64, FLIT_TIME=20, LF_HOLD=30), testcase=["DlResilSpecTest"])


def test_dl_pacing_spec():
    run("ualink_dl", DL_SRC, "blk_dl_spec", "blk_dl_pacing_spec",
        dict(REPLAY=64, R2V=3, ACK_TIMEOUT=4096, REPLAY_LIMIT=50, FAULT_DELAY=64, FLIT_TIME=10, LF_HOLD=30),
        testcase=["DlTxPacingTest"])


def test_dl_basic_message_exchange():
    run("tb_dl_pair", DL_SRC + [TB / "tb_dl_pair.sv"], "blk_dl_spec", "blk_dl_basic_msg",
        dict(REPLAY=16, R2V=3, ACK_TIMEOUT=4096, REPLAY_LIMIT=50, FAULT_DELAY=400, LF_HOLD=300),
        testcase=["DlBasicMessageExchangeTest"])


def test_dl_rx_noop_uart_pending():
    run("tb_dl_pair", DL_SRC + [TB / "tb_dl_pair.sv"], "blk_dl_spec", "blk_dl_rx_msgs",
        dict(REPLAY=16, R2V=3, ACK_TIMEOUT=4096, REPLAY_LIMIT=50, FAULT_DELAY=400, LF_HOLD=300),
        testcase=["DlRxNoopUartPendingTest"])


@pytest.mark.parametrize("np", [1, 2, 4])
def test_dl_pacing_per_port(np):
    """Tx pacing to the peer's TL rate on a port that owns 1 of np TDM slots."""
    run("ualink_dl", DL_SRC, "blk_dl_corner", f"blk_dl_pacing_np{np}",
        dict(REPLAY=64, R2V=3, ACK_TIMEOUT=4096, REPLAY_LIMIT=50, FAULT_DELAY=64 * np, FLIT_TIME=10 * np, LF_HOLD=30),
        env=dict(NUM_PORTS=np), testcase=["DlPacingPerPortTest"])


def test_dl_timeout_mid_flit():
    """Replay timeout with payload flits going out: the DL resets in the middle of a transmitted flit."""
    run("tb_dl_pair", DL_SRC + [TB / "tb_dl_pair.sv"], "blk_dl_corner", "blk_dl_timeout_mid_flit",
        dict(REPLAY=64, R2V=3, ACK_TIMEOUT=24, REPLAY_LIMIT=50, FAULT_DELAY=400, LF_HOLD=30),
        testcase=["DlTimeoutMidFlitTest"])


def test_dl_resil_nop_exit():
    run("dl_resil", rtl("dl", "dl_rx", "dl_link", "dl_resil"), "blk_dl_corner", "blk_dl_resil_nop_exit",
        dict(R2V=3, FAULT_DELAY=100, FLIT_TIME=20, LF_HOLD=30), testcase=["ResilNopExitTest"])


@pytest.mark.parametrize("np", [1, 2, 4])
def test_rs(np):
    run("tb_rs", RS_SRC + [TB / "tb_rs.sv"], "blk_rs", f"blk_rs_np{np}", dict(NP=np, R2V=3))


@pytest.mark.parametrize("npl", [1, 2, 4])
def test_pcs(npl):
    """PCS / RS-FEC below the RS, looped back through the PMA channel model."""
    run("ualink_pcs", PCS_SRC, "blk_pcs", f"blk_pcs{npl}", dict(NPL=npl, AM_PERIOD=64, RAM_PERIOD=16))


def test_sec_core():
    run("tb_sec_core", SEC_CORE_SRC + [TB / "tb_sec_core.sv"], "blk_sec_core", "blk_sec_core")


def test_sec_port():
    run("sec_port", SEC_CORE_SRC + [R / "rtl/sec/sec_port.sv"], "blk_sec_port", "blk_sec_port", {"NPEER": 2})


def test_inc_alu():
    run("tb_inc_alu", INC_SRC + [TB / "tb_inc_alu.sv"], "blk_inc_alu", "blk_inc_alu")


# per port: (pool, credits per VC); VC1 has 1 / 2 / 4 / 0 credits, port 0 is pool-heavy, port 1 VC-only
PORT_CAP = port_capacity([(5, (0, 1, 0, 2)), (0, (1, 2, 3, 4)), (1, (6, 4, 0, 1)), (9, (3, 0, 5, 0))])
CREDIT = dict(POOL_BUFS=6, VC_BUFS=2, NUM_VC=3, CNT_W=8, INIT_HOLD=3, COMP_WAIT=1)


@pytest.mark.parametrize("name,params,tests", [
    ("chk", dict(CREDIT, CHK=1), None),                              # all tests, protocol checkers on
    ("nowait", dict(CREDIT, CHK=1, COMP_WAIT=0, POOL_BUFS=9, VC_BUFS=1, NUM_VC=4, INIT_HOLD=2), None),
    ("port", dict(CREDIT, CHK=1, NUM_VC=4, BUFS=sv_bufs(PORT_CAP)), None),   # counts differ per port and VC
    ("nochk", dict(CREDIT, CHK=0), ["BeatWithoutCreditTest"]),        # negative test only
])
def test_upli_credit(name, params, tests):
    """UPLI credit sender / receiver, connection handshake and TDM (formal: flows/oss/formal fv_upli_credit)."""
    run("tb_upli_credit", UPLI_CREDIT_SRC + [TB / "tb_upli_credit.sv"], "blk_upli_credit", f"blk_upli_credit_{name}",
        params, testcase=tests)


@pytest.mark.parametrize("np", [2, 4])
def test_upli_in_chan_port_bufs(np):
    """Per-port, per-VC receive buffers: exact release, no overflow when full, order, full return."""
    run("upli_in_chan", rtl("upli", "upli_credit_receiver", "upli_in_chan"),
        "blk_upli_port_bufs", f"blk_upli_in_chan_bufs{np}", dict(NUM_PORTS=np, BUFS=sv_bufs(PORT_CAP)))


@pytest.mark.parametrize("bufs,params,error", [
    ([(1, 0)] * 4, {}, None),
    ([(4, 0), (0, (4, 4, 4, 4)), (2, 2), (3, (1, 2, 1, 1))], dict(MIN_BEATS=4), None),
    ([(1, 0), (0, (1, 0, 1, 1)), (1, 0), (1, 0)], {}, "port 1 has fewer than MIN_BEATS credits for VC 1"),
    ([(4, 0), (4, 0), (4, 0), (2, (2, 2, 1, 2))], dict(MIN_BEATS=4), "port 3 has fewer than MIN_BEATS credits for VC 2"),
    ([(1, 0), (1, 0), (0, 0), (0, 0)], dict(NUM_PORTS=2), None),                       # unused ports need none
    ([(1, 0), (1, 0), (256, 0), (1, 0)], {}, "CNT_W too small for BUFS of port 2 class 4"),
])
def test_upli_in_chan_param_checks(bufs, params, error):
    """Elaboration rejects a table that would hang a VC or overflow a counter, and accepts the legal ones."""
    p = {"NUM_PORTS": 4, "BUFS": sv_bufs(port_capacity(bufs)), **params}
    srcs = rtl("common", "ualink_fifo") + rtl("upli", "upli_credit_receiver", "upli_in_chan")
    r = subprocess.run(["verilator", "--lint-only", "--top-module", "upli_in_chan"]
                       + [f"-G{k}={v}" for k, v in p.items()] + [str(s) for s in srcs], capture_output=True, text=True)
    if error is None:
        assert r.returncode == 0, r.stderr
    else:
        assert r.returncode != 0 and error in r.stderr, r.stderr


def elab_errors(top, srcs, **params):
    """The $error messages of an elaboration ([] = accepted); anything else that stops the build fails the test."""
    r = subprocess.run(["verilator", "--lint-only", "-Wno-PINCONNECTEMPTY", "--top-module", top]
                       + [f"-G{k}={v}" for k, v in params.items()] + [str(s) for s in srcs], capture_output=True, text=True)
    err = [x.split(": ", 2)[-1] for x in r.stderr.splitlines() if x.startswith("%Warning-USERERROR")]
    assert (r.returncode != 0) == bool(err), r.stderr[-1500:]
    return err


UPLI_IN = rtl("common", "ualink_fifo") + rtl("upli", "upli_credit_receiver", "upli_in_chan")


@pytest.mark.parametrize("seed", range(1, 9))
def test_upli_in_chan_random_tables(seed):
    """Random [port][class] tables, one shape per seed, 1, 2 or 4 ports."""
    rng = random.Random(seed)
    shape, np = ("equal", "uneven", "split", "limit")[seed % 4], (4, 2, 1, 4)[seed % 4]
    bufs = sv_bufs(port_capacity(rand_port_bufs(rng, shape, 1 + 3 * (seed > 4))))
    run("upli_in_chan", rtl("upli", "upli_credit_receiver", "upli_in_chan"), "blk_upli_rand",
        f"blk_upli_in_rtab{seed}", dict(NUM_PORTS=np, MIN_BEATS=1 + 3 * (seed > 4), BUFS=bufs), dict(SEED=str(seed)),
        testcase=["InChanRandTest"])


def test_upli_in_chan_limit_all_vcs():
    """Every VC in use (NUM_VC = 4, no unsupported VC): elaboration accepts a random table exactly when it is legal."""
    rng, bad, n = random.Random(5), [], [0, 0]
    for _ in range(40):
        need = rng.choice([1, 4])
        cap = [[max(1, need + rng.choice([-2, -1, 0, 0, 0, 1])) for _ in range(4)] + [rng.choice([0, 0, 1])]
               for _ in range(4)]
        ok = all(legal(r, need) for r in cap)
        n[ok] += 1
        if (not elab_errors("upli_in_chan", UPLI_IN, NUM_PORTS=4, MIN_BEATS=need, BUFS=sv_bufs(cap))) != ok:
            bad.append((need, cap, ok))
    assert min(n) >= 5 and not bad, f"legal {n[1]} illegal {n[0]}; wrong: {bad}"


@pytest.mark.parametrize("num_vc,row,ok", [
    (4, [4, 0, 0, 0, 0], True),         # the port supports VC0 only
    (4, [4, 0, 0, 4, 0], True),         # VC0 and VC3
    (1, [4, 0, 0, 2, 0], False),        # VC3 gets 2 credits: a 256-byte write on it can never start
    (2, [4, 4, 1, 0, 0], False),
])
def test_upli_in_chan_unsupported_vcs(num_vc, row, ok):
    """CS 2.6: a port may leave VCs without buffers; a VC that gets credits needs enough for its largest transfer."""
    assert legal(row, 4) == ok
    cap = [row, [4] * 4 + [0], [0] * 4 + [4], [4] * 4 + [0]]
    err = elab_errors("upli_in_chan", UPLI_IN, NUM_PORTS=4, NUM_VC=num_vc, MIN_BEATS=4, BUFS=sv_bufs(cap))
    assert (not err) == ok, f"port 0 {row} is {'legal' if ok else 'illegal'}, elaboration says {err or 'ok'}"


@pytest.mark.parametrize("top", ["ualink_station", "ualink_station_rs", "ualink_station_phy", "ualink_accel"])
def test_upli_bufs_reach_every_channel(top):
    """Each table goes through every top to its own channel: at the limit it elaborates, one credit less does not."""
    from srcs import accel_src
    srcs = [s for s in accel_src() if "/tb/" not in str(s)]
    full = {ch: [[n, n, n, n, 0]] * 4 for ch, n in NEED.items()}
    par = {f"UPLI_{ch.upper()}_BUFS": sv_bufs(c) for ch, c in full.items()}
    assert elab_errors(top, srcs, NUM_PORTS=4, **par) == []
    want = []
    for i, (ch, n) in enumerate(NEED.items()):                 # a different port and VC per channel
        cap = [list(x) for x in full[ch]]
        cap[i][3 - i] = n - 1
        par[f"UPLI_{ch.upper()}_BUFS"] = sv_bufs(cap)
        want.append(f"port {i} has fewer than MIN_BEATS credits for VC {3 - i}")
    err = elab_errors(top, srcs, NUM_PORTS=4, **par)
    assert len(err) == 4 and all(any(w in e for e in err) for w in want), err


def test_upli_in_chan_spec():
    run("upli_in_chan", rtl("upli", "upli_credit_receiver", "upli_in_chan"), "blk_upli_sec_ras_spec",
        "blk_upli_in_chan_spec", dict(NUM_PORTS=1), testcase=["UpliInChanUnusedInitTest"])


def test_upli_out_rsp_isolate_pool():
    run("upli_out_rsp", rtl("upli", "upli_credit_sender", "upli_out_rsp"), "blk_upli_sec_ras_spec",
        "blk_upli_out_rsp_iso", dict(NUM_PORTS=1), testcase=["UpliOutRspIsolatePoolTest"])


def test_sec_port_spec():
    run("sec_port", SEC_CORE_SRC + [R / "rtl/sec/sec_port.sv"], "blk_upli_sec_ras_spec",
        "blk_sec_port_spec", dict(NPEER=2), testcase=["SecPortSpecTest"])


def test_sec_swap_timers():
    run("sec_port", SEC_CORE_SRC + [R / "rtl/sec/sec_port.sv"], "blk_upli_sec_ras_spec",
        "blk_sec_swap_timers", dict(NPEER=2), testcase=["SecSwapTimersTest"])


def test_csr_lw_nack_spec():
    run("tb_apb_csr", [R / "rtl/top/ualink_csr.sv", TB / "tb_apb_csr.sv"], "blk_upli_sec_ras_spec",
        "blk_csr_lw_nack_spec", testcase=["CsrLwNackStickyTest"])


def test_ras_clear_race():
    run("ualink_ras", [R / "rtl/top/ualink_ras.sv"], "blk_ras_spec", "blk_ras_clear_race", dict(NUM_PORTS=4),
        testcase=["RasClearRaceTest"])


def test_station_ctl_err_again():
    sim.run("ualink_station", station_src(), "blk_ras_spec", "blk_station_ctl_err_again", params=dict(NUM_PORTS=2),
            testcase=["StationCtlErrAgainTest"], test_dir=BLOCKS)


def test_csr_irq_again():
    run("tb_apb_csr", [R / "rtl/top/ualink_csr.sv", TB / "tb_apb_csr.sv"], "blk_ras_spec", "blk_csr_irq_again",
        testcase=["CsrIrqAgainTest"])


def test_sw_bc_spec():
    run("sw_bc", INC_SRC + [R / "rtl/switch/sw_bc.sv"], "blk_switch_spec", "blk_sw_bc_spec",
        dict(N=4, GT_ENTRIES=16, CBQ=8, LANES=4), testcase=["SwBcSpecTest"])


def test_sw_bc_vendor_ctype():
    run("sw_bc", INC_SRC + [R / "rtl/switch/sw_bc.sv"], "blk_switch_spec", "blk_sw_bc_vendor_ctype",
        dict(N=5, GT_ENTRIES=16, CBQ=8, LANES=4), testcase=["SwBcVendorCtypeTest"])


def test_switch_devtype_drop_spec():
    sim.run("ualink_switch", switch_src(), "blk_switch_spec", "blk_switch_devtype_drop",
            params=dict(NUM_STATIONS=2, NUM_PORTS=1, RT_ENTRIES=16, TL_REQ_Q=4, TL_RSP_Q=4,
                        TL_REQ_DATA=8, TL_RSP_DATA=8, DL_REPLAY=16, DL_R2V=3,
                        DL_FAULT_DELAY=128, DL_LF_HOLD=64),
            testcase=["SwitchDevTypeAndDropTest"], test_dir=BLOCKS)
