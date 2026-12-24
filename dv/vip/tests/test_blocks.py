"""pytest entries for the block-level tests (blocks/): one RTL block against its Python model."""
from __future__ import annotations

import random
import subprocess

import pytest

from ualink.upli.credit import port_capacity, sv_bufs

from port_bufs import NEED, legal, rand_port_bufs
from srcs import COMMON, DL_SRC, INC_SRC, PCS_SRC, RS_SRC, SEC_CORE_SRC, TB, TL_SRC, rtl, station_src, switch_src
from srcs import (COMMON, DL_SRC, INC_SRC, PCS_SRC, RS_SRC, SEC_CORE_SRC, STATION_PARAMS, TB, TL_SRC,
                  phy_src, rtl, station_rs_src, station_src, switch_src)
from test_station import PORT_BUFS
from ualink_vip import sim
from ualink_vip.known import known_failure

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


@pytest.mark.parametrize("freed", [0, 3])
def test_tl_init_order(freed):
    """CS 5.8: initial credits, Initial Credit Release Complete, then Requests; also while later credits are freed."""
    run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "blk_tl_init", f"blk_tl_init_{freed}",
        dict(INIT_REQ_CMD=32, INIT_RSP_CMD=32), env=dict(FREED=freed),
        testcase=["InitOrderTest"])


def test_tl_fc_vc_fairness():
    """CS 2.7.8 / 9.5: freed credits of every VC are returned while the other VCs' credits keep coming."""
    run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "blk_tl_fc_vc", "blk_tl_fc_vc", testcase=["FcVcTest"])


def test_tl_fc_starvation():
    """CS 2.7.8 / 9.5: a freed credit is returned while requests are streaming."""
    run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "blk_tl_fc_starve", "blk_tl_fc_starve", testcase=["FcStarveTest"])


@pytest.mark.parametrize("test", ["SharedBufferRx", "SharedBufferRxWrites"])
def test_tl_shared_data_rx(test):
    """CS 5.8: the receive buffers behind the credits of Shared Data Buffer mode."""
    run("ualink_tl", TL_SRC, "blk_tl_shared_rx", f"blk_tl_{test}",
        dict(REQ_Q=8, RSP_Q=8, REQ_DATA=16, RSP_DATA=16, SHARED_DATA_BUF=1),
        testcase=[f"{test}Test"])


@pytest.mark.parametrize("test", ["RxStopAfterError", "RspOverflow"])
def test_tl_rx_stop_after_error(test):
    """CS 5.3: tl_rx forwards nothing that it receives after an error."""
    run("tl_rx", [R / "rtl/tl/tl_rx.sv"], "blk_tl_rx_err", f"blk_tl_rx_err_{test}", testcase=[f"{test}Test"])


TL_BIG_RX = dict(REQ_Q=32, RSP_Q=32, REQ_DATA=64, RSP_DATA=64, ROW_BITS=10)


@pytest.mark.parametrize("auth", [0, 1])
def test_tl_rx_spec_tables(auth):
    """The packing examples of CS Tables 5-5 to 5-25 as receive traffic."""
    run("tl_rx", [R / "rtl/tl/tl_rx.sv"], "blk_tl_pack", f"blk_tl_rx_tables_auth{auth}", dict(TL_BIG_RX, AUTH=auth),
        env=dict(AUTH=auth), testcase=["RxTablesTest"])


@pytest.mark.parametrize("auth,index", [(0, "dst"), (1, "dst"), (0, "src"), (1, "src")])
def test_tl_rx_sectors(auth, index):
    """Every field type at every sector where it may start; with AuthTags, and with either cache index (CS 5.5)."""
    run("tl_rx", [R / "rtl/tl/tl_rx.sv"], "blk_tl_pack", f"blk_tl_rx_sectors_{index}{auth}",
        dict(TL_BIG_RX, AUTH=auth, CACHE_BY_SRC=int(index == "src")), dict(AUTH=auth, INDEX=index), testcase=["RxSectorsTest"])


@pytest.mark.parametrize("index", ["dst", "src"])
def test_tl_tx_compress(index):
    """Every condition of CS Table 5-32 alone, every command and size of Table 5-33."""
    run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "blk_tl_pack", f"blk_tl_tx_compress_{index}",
        dict(ROW_BITS=10, CACHE_BY_SRC=int(index == "src")), dict(INDEX=index), testcase=["TxCompressTest"])


TL_RX_SIZES = {
    "min": dict(REQ_Q=2, RSP_Q=2, REQ_DATA=4, RSP_DATA=4, ROW_BITS=1),
    "small": dict(REQ_Q=4, RSP_Q=4, REQ_DATA=4, RSP_DATA=4),
    "default": dict(),
    "big_auth_src": dict(REQ_Q=16, RSP_Q=32, REQ_DATA=64, RSP_DATA=64, ROW_BITS=10, AUTH=1, CACHE_BY_SRC=1),
}
TL_TX_CFG = {
    "default": dict(),
    "auth_src": dict(AUTH=1, ROW_BITS=10, CACHE_BY_SRC=1),
    "backoff": dict(MAX_UNC_REQ=1, MAX_CMP_REQ=2, MAX_UNC_RSP=1, MAX_CMP_RSP=3, MAX_FC=2),
    "no_cache": dict(USE_ADDR_CACHE=0),
}
CREDIT_KINDS = ["pool", "vc", "thin", ""]     # pool only, VC only, VCs short of data credits, random per class


@pytest.mark.parametrize("seed,kind", list(enumerate(CREDIT_KINDS, 1)))
@pytest.mark.parametrize("cfg", TL_TX_CFG)
def test_tl_tx_random_credits(cfg, seed, kind):
    run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "blk_tl_rand", f"blk_tl_tx_rand_{cfg}", TL_TX_CFG[cfg],
        dict(SEED=str(seed), CREDIT_KIND=kind), testcase=["TxRandTest"])


@pytest.mark.parametrize("seed,kind", list(enumerate(CREDIT_KINDS, 1)))
@pytest.mark.parametrize("size", ["small", "default", "big_auth_src"])
def test_tl_rx_random_credits(size, seed, kind):
    run("tl_rx", [R / "rtl/tl/tl_rx.sv"], "blk_tl_rand", f"blk_tl_rx_rand_{size}", TL_RX_SIZES[size],
        dict(SEED=str(seed), CREDIT_KIND=kind), testcase=["RxRandTest"])


@pytest.mark.parametrize("auth", [0, 1])
def test_tl_packing_efficiency(auth):
    """Tables 5-18 to 5-21, and 64 to 256 byte reads / writes against the best packing the spec allows."""
    run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "blk_tl_perf", f"blk_tl_perf_auth{auth}",
        dict(REQ_DEPTH=32, ORIG_DEPTH=64, RSP_DEPTH=32, RD_DEPTH=64, AUTH=auth), testcase=["PackingTest"])


@pytest.mark.parametrize("size", TL_RX_SIZES)
def test_tl_rx_queues_full(size):
    run("tl_rx", [R / "rtl/tl/tl_rx.sv"], "blk_tl_rand", f"blk_tl_rx_full_{size}", TL_RX_SIZES[size],
        testcase=["RxFullTest"])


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


@pytest.mark.parametrize("case", ["PwrDnExit", "IdleOnce"])
def test_dl_resil_states(case):
    """DL 2.7.1.2, 2.7.1.5 with Link Resiliency; counterexamples of flows/oss/formal/dl_resil_sm.sby."""
    run("dl_resil", rtl("dl", "dl_rx", "dl_link", "dl_resil"), "blk_dl_spec", f"blk_dl_resil_{case.lower()}",
        dict(R2V=3, FAULT_DELAY=64, FLIT_TIME=20, LF_HOLD=30), testcase=[f"DlResil{case}Test"])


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


def test_dl_resil_takeover():
    run("dl_resil", rtl("dl", "dl_rx", "dl_link", "dl_resil"), "blk_dl_corner", "blk_dl_resil_takeover",
        dict(R2V=3, FAULT_DELAY=800, FLIT_TIME=20, LF_HOLD=30), testcase=["ResilTakeoverTest"])


def test_dl_resil_replay_rate():
    """DL 2.6.6.11: flits created at a folded width are replayed at half rate at full width (two stations, RS)."""
    sim.run("tb_station_rs", station_rs_src() + [TB / "tb_station_rs.sv"], "station_tests", "blk_dl_resil_replay_rate",
            params=dict(STATION_PARAMS, NUM_PORTS=1, DL_RESIL=1, TL_REQ_Q=32, TL_RSP_Q=32, TL_REQ_DATA=64,
                        UPLI_REQ_POOL=16, UPLI_ORIG_POOL=32, UPLI_WR_POOL=16), env=dict(TB="resil"),
            testcase=["ResilReplayRateTest"], test_dir=BLOCKS.parent)


@pytest.mark.parametrize("np", [1, 2, 4])
def test_rs(np):
    run("tb_rs", RS_SRC + [TB / "tb_rs.sv"], "blk_rs", f"blk_rs_np{np}", dict(NP=np, R2V=3))


def test_rs_sparse_local_fault():
    run("tb_rs", RS_SRC + [TB / "tb_rs.sv"], "blk_rs_spec", "blk_rs_sparse_lf", dict(NP=2, R2V=3),
        testcase=["SparseLocalFaultTest"])


def test_rs_group_after_am_period():
    run("tb_rs", RS_SRC + [TB / "tb_rs.sv"], "blk_rs_spec", "blk_rs_group_am", dict(NP=2, R2V=3),
        testcase=["GroupAfterAmPeriodTest"])


@pytest.mark.parametrize("npl", [1, 2, 4])
def test_pcs(npl):
    """PCS / RS-FEC below the RS, looped back through the PMA channel model."""
    run("ualink_pcs", PCS_SRC, "blk_pcs", f"blk_pcs{npl}", dict(NPL=npl, AM_PERIOD=64, RAM_PERIOD=16))


def test_sec_core():
    run("tb_sec_core", SEC_CORE_SRC + [TB / "tb_sec_core.sv"], "blk_sec_core", "blk_sec_core")


def test_sec_port():
    run("sec_port", SEC_CORE_SRC + [R / "rtl/sec/sec_port.sv"], "blk_sec_port", "blk_sec_port", {"NPEER": 2})


@pytest.mark.parametrize("role", ["acc", "switch"])
def test_sec_inc(role):
    """INC security (CS 8.6) of an accelerator port and of a switch port against the model."""
    run("sec_port", SEC_CORE_SRC + [R / "rtl/sec/sec_port.sv"], "blk_sec_inc", f"blk_sec_inc_{role}",
        dict(NPEER=2 if role == "acc" else 1, IS_SWITCH=int(role == "switch")), env={"ROLE": role})


@pytest.mark.parametrize("role", ["acc", "switch"])
def test_sec_inc_attack(role):
    """CS 8.6.7: altered, replayed, lost and wrongly protected collectives are all refused; no IV is used twice."""
    run("sec_port", SEC_CORE_SRC + [R / "rtl/sec/sec_port.sv"], "blk_sec_inc_attack", f"blk_sec_inc_attack_{role}",
        dict(NPEER=2 if role == "acc" else 1, IS_SWITCH=int(role == "switch")), env={"ROLE": role})


def test_sec_swap_new_key():
    """CS 8.5.7.1.1: two master key swaps, with a new key written in between."""
    run("sec_port", SEC_CORE_SRC + [R / "rtl/sec/sec_port.sv"], "blk_sec_stale", "blk_sec_swap_new", {"NPEER": 2},
        testcase=["SwapToNewKeyTest"])


@known_failure(65, r"SEC-STALE-1")
def test_sec_swap_stale_key():
    """CS 8.5.7.1.1: a second swap without a new key must not make the stale key active again."""
    run("sec_port", SEC_CORE_SRC + [R / "rtl/sec/sec_port.sv"], "blk_sec_stale", "blk_sec_swap_stale", {"NPEER": 2},
        testcase=["SwapToStaleKeyTest"])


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
    ([(1, 0), (0, (1, 0, 1, 1)), (1, 0), (1, 0)], {}, None),                           # port 1 does not support VC1
    ([(1, 0), (0, 0), (1, 0), (1, 0)], {}, "port 1 has no credits"),
    ([(4, 0), (0, (4, 0, 0, 4)), (4, 0), (4, 0)], dict(MIN_BEATS=4), None),
    ([(4, 0), (0, (4, 2, 4, 4)), (4, 0), (4, 0)], dict(MIN_BEATS=4, NUM_VC=1),
     "port 1 has fewer than MIN_BEATS credits for VC 1"),                              # whatever NUM_VC says
    ([(0, (4, 0, 0, 2)), (4, 0), (4, 0), (4, 0)], dict(MIN_BEATS=4, NUM_VC=1),
     "port 0 has fewer than MIN_BEATS credits for VC 3"),
    ([(0, (4, 4, 1, 0)), (4, 0), (4, 0), (4, 0)], dict(MIN_BEATS=4, NUM_VC=2),
     "port 0 has fewer than MIN_BEATS credits for VC 2"),
    ([(2, (2, 2, 2, 0))] * 4, dict(MIN_BEATS=4, NUM_VC=3), None),                      # VC3 is not in use
    ([(2, (2, 2, 2, 0))] * 4, dict(MIN_BEATS=4), "port 0 has fewer than MIN_BEATS credits for VC 3"),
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
    (4, [2, 2, 0, 0, 2], False),        # VC2 can take pool credits, but only 2
    (2, [2, 2, 0, 0, 2], True),         # VC2 and VC3 are not in use
    (2, [0, 0, 0, 4, 1], False),        # neither VC0 nor VC1 reaches 4
    (4, [0, 0, 0, 0, 4], True),         # pool only
    (4, [0, 0, 0, 0, 0], False),        # nothing at all
])
def test_upli_in_chan_unsupported_vcs(num_vc, row, ok):
    """CS 2.6: a port may leave VCs without buffers; a VC that gets credits needs enough for its largest transfer."""
    assert legal(row, 4, num_vc) == ok
    cap = [row, [4] * 4 + [0], [0] * 4 + [4], [4] * 4 + [0]]
    err = elab_errors("upli_in_chan", UPLI_IN, NUM_PORTS=4, NUM_VC=num_vc, MIN_BEATS=4, BUFS=sv_bufs(cap))
    assert (not err) == ok, f"port 0 {row} is {'legal' if ok else 'illegal'}, elaboration says {err or 'ok'}"


@pytest.mark.parametrize("top", ["ualink_station", "ualink_station_rs", "ualink_station_phy", "ualink_accel"])
def test_upli_bufs_reach_every_channel(top):
    """Each table goes through every top to its own channel: at the limit it elaborates, below it does not."""
    from srcs import accel_src
    srcs = [s for s in accel_src() if "/tb/" not in str(s)]
    full = {ch: [[n, n, n, n, 0]] * 4 for ch, n in NEED.items()}
    par = {f"UPLI_{ch.upper()}_BUFS": sv_bufs(c) for ch, c in full.items()}
    assert elab_errors(top, srcs, NUM_PORTS=4, **par) == []
    want = []
    for i, (ch, n) in enumerate(NEED.items()):                 # a different port and VC per channel
        cap = [list(x) for x in full[ch]]
        if n > 1:
            cap[i][3 - i] = n - 1
            want.append(f"port {i} has fewer than MIN_BEATS credits for VC {3 - i}")
        else:                                                  # one VC without credits would be legal (2.6)
            cap[i] = [0] * 5
            want.append(f"port {i} has no credits")
        par[f"UPLI_{ch.upper()}_BUFS"] = sv_bufs(cap)
    err = elab_errors(top, srcs, NUM_PORTS=4, **par)
    assert len(err) == 4 and all(any(w in e for e in err) for w in want), err


@pytest.mark.parametrize("seed,kind", list(enumerate(("pool", "vc", "mixed", ""), 1)))
@pytest.mark.parametrize("np", [1, 2, 4])
def test_upli_out_random_credits(np, seed, kind):
    """The station as UPLI sender: the peer's credits differ per channel, port and VC."""
    env = dict(SEED=str(seed), CREDIT_KIND=kind)
    run("upli_out_req", rtl("upli", "upli_credit_sender", "upli_out_req"), "blk_upli_rand", f"blk_upli_out_req_np{np}",
        dict(NUM_PORTS=np), env, testcase=["OutReqRandTest"])
    run("upli_out_rsp", rtl("upli", "upli_credit_sender", "upli_out_rsp"), "blk_upli_rand", f"blk_upli_out_rsp_np{np}",
        dict(NUM_PORTS=np), env, testcase=["OutRspRandTest"])


UPLI_IN_BUFS = [(1, 0, 4), (9, 0, 1), (0, 1, 1), (0, 1, 4), (0, 5, 2), (3, 1, 3), (1, 4, 4), (6, 2, 2)]


@pytest.mark.parametrize("pool,vc,num_vc", UPLI_IN_BUFS)
def test_upli_in_random_credits(pool, vc, num_vc):
    """The station as UPLI receiver: pool only, VC only and mixed buffers for 1 to 4 VCs."""
    np = 1 << (pool + vc + num_vc) % 3
    run("upli_in_chan", rtl("upli", "upli_credit_receiver", "upli_in_chan"), "blk_upli_rand",
        f"blk_upli_in_{pool}_{vc}_{num_vc}", dict(W=32, NUM_PORTS=np, POOL_BUFS=pool, VC_BUFS=vc, NUM_VC=num_vc),
        testcase=["InChanRandTest"])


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
        testcase=["RasClearRaceTest", "RasClearPoisonTest"])


def test_station_ctl_err_again():
    sim.run("ualink_station", station_src(), "blk_ras_spec", "blk_station_ctl_err_again", params=dict(NUM_PORTS=2),
            testcase=["StationCtlErrAgainTest", "StationCreditErrAgainTest"], test_dir=BLOCKS)


def test_csr_irq_again():
    run("tb_apb_csr", [R / "rtl/top/ualink_csr.sv", TB / "tb_apb_csr.sv"], "blk_ras_spec", "blk_csr_irq_again",
        testcase=["CsrIrqAgainTest"])


def test_sw_bc_spec():
    run("sw_bc", INC_SRC + [R / "rtl/switch/sw_bc.sv"], "blk_switch_spec", "blk_sw_bc_spec",
        dict(N=4, GT_ENTRIES=16, CBQ=8, LANES=4), testcase=["SwBcSpecTest"])


def test_sw_bc_early_response():
    run("sw_bc", INC_SRC + [R / "rtl/switch/sw_bc.sv"], "blk_switch_spec", "blk_sw_bc_early",
        dict(N=4, GT_ENTRIES=16, CBQ=8, LANES=4), testcase=["SwBcEarlyResponseTest"])


def test_sw_bc_vendor_ctype():
    run("sw_bc", INC_SRC + [R / "rtl/switch/sw_bc.sv"], "blk_switch_spec", "blk_sw_bc_vendor_ctype",
        dict(N=5, GT_ENTRIES=16, CBQ=8, LANES=4), testcase=["SwBcVendorCtypeTest"])


def test_switch_single_beat():
    """CS 2.7.8: single-beat Read Responses to different accelerators interleave on a port (whole switch, reads only)."""
    sim.run("tb_switch_sys", switch_src() + [TB / "tb_switch_sys.sv"], "switch_tests", "blk_switch_single_beat",
            params=dict(STATION_PARAMS, NUM_PORTS=1, RT_ENTRIES=16), testcase=["SwitchSingleBeatTest"],
            test_dir=BLOCKS.parent, sva_stop=True)


def test_switch_devtype_drop_spec():
    sim.run("ualink_switch", switch_src(), "blk_switch_spec", "blk_switch_devtype_drop",
            params=dict(NUM_STATIONS=2, NUM_PORTS=1, RT_ENTRIES=16, TL_REQ_Q=4, TL_RSP_Q=4,
                        TL_REQ_DATA=8, TL_RSP_DATA=8, DL_REPLAY=16, DL_R2V=3,
                        DL_FAULT_DELAY=128, DL_LF_HOLD=64),
            testcase=["SwitchDevTypeAndDropTest"], test_dir=BLOCKS)


@known_failure(62, r"SYS-LINK-3.*only a reset the link")
def test_one_side_fault():
    """DL 2.7.1.4: both sides reset the link when a fault ends just before one side's fault delay."""
    sim.run("tb_station_rs", station_rs_src() + [TB / "tb_station_rs.sv"], "one_side_tests", "blk_one_side_fault",
            params=dict(STATION_PARAMS, NUM_PORTS=1), env=dict(TB="rs", NUM_PORTS=1), testcase=["OneSideFaultTest"],
            test_dir=BLOCKS.parent)


def link_down_recovery(test):
    sim.run("tb_station_phy", phy_src() + [TB / "tb_station_phy.sv"], "recovery_tests", "blk_link_down_recovery",
            params=dict(STATION_PARAMS, NUM_PORTS=1), env=dict(TB="phy", NUM_PORTS=1), testcase=[test],
            test_dir=BLOCKS.parent)


@known_failure(48, r"SYS-LINK-2.*without a response")
def test_link_down_recovery():
    """CS 3.1.4.3: traffic runs again after a Link Down, without a reset (two stations with PHY)."""
    link_down_recovery("RecoverBusyTest")


def test_link_down_recovery_idle():
    """The same with no traffic in flight when the link fails."""
    link_down_recovery("RecoverIdleTest")


def recovery_rs(test, resil=0, np=1, **params):
    """Two stations with RS, one DL per port (two PLs each with resil)."""
    sim.run("tb_station_rs", station_rs_src() + [TB / "tb_station_rs.sv"], "recovery_tests",
            f"blk_recovery_rs{resil}_np{np}", params=dict(STATION_PARAMS, NUM_PORTS=np, DL_RESIL=resil, **params),
            env=dict(TB="resil" if resil else "rs", NUM_PORTS=np), testcase=[test], test_dir=BLOCKS.parent)


@known_failure(48, r"SYS-LINK-2.*without a response")
def test_link_down_one_side():
    """Station a alone starts the outage (error containment, DL 2.7.4.2); b follows because it receives Idles."""
    recovery_rs("RecoverContainTest")


@known_failure(48, r"SYS-LINK-2.*without a response")
def test_link_down_resil():
    """Link Resiliency: both PLs of the DL fail."""
    recovery_rs("RecoverResilTest", resil=1)


@known_failure(48, r"SYS-LINK-2")
def test_link_down_resil_nop():
    """Link Resiliency: one PL goes down while the other is still in DL NOP (DL 2.7.1.3)."""
    recovery_rs("RecoverNopTest", resil=1)


def test_one_pl_down_resil():
    """Link Resiliency: one PL fails, the DL stays up (DL 2.7.1). The TL must keep its state: nothing is lost."""
    recovery_rs("OnePlDownTest", resil=1)


@pytest.mark.parametrize("np", [2, 4])
@known_failure(48, r"SYS-LINK-2.*without a response")
def test_link_down_ports(np):
    """Two links down at once, credits different per port and VC (CS 2.6)."""
    recovery_rs("RecoverPortsTest", np=np, **{f"UPLI_{ch}_BUFS": sv_bufs(port_capacity(b, 4, np))
                                              for ch, b in PORT_BUFS.items()})


@known_failure(48, r"SYS-LINK-2.*without a response")
def test_link_down_again():
    """Repeated outages, the last one before firmware has cleared Drop Mode."""
    recovery_rs("RecoverAgainTest")


@pytest.mark.parametrize("np", [1, 2])
def test_late_first_link_up(np):
    """CS 3.1.3: a link that has not come up yet is no Link Down; requests wait for it."""
    recovery_rs("LateLinkTest", np=np)


def switch_down(test):
    sim.run("tb_switch_sys", switch_src() + [TB / "tb_switch_sys.sv"], "switch_down_tests", "blk_switch_down",
            params=dict(STATION_PARAMS, NUM_PORTS=1, RT_ENTRIES=16), testcase=[test], test_dir=BLOCKS.parent)


@known_failure(63, r"SYS-LINK-4")
def test_switch_drop_mode():
    """CS 3.1.4.3: after a Link Down no later request may reach the accelerator past a lost one."""
    switch_down("SwitchDropModeTest")


@known_failure(69, r"SYS-LINK-5")
def test_switch_inc_link_down():
    """CS 3.1.4.3: Collective Primitives of accelerators that do not use the dead link complete."""
    switch_down("SwitchIncDownTest")
