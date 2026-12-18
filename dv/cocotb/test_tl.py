"""pytest entry for the TL RTL: tl_tx vs the model, tl_rx, and accelerator loopback."""
import os
from pathlib import Path

import pytest

from cocotb_tools.runner import get_runner
from sim_opts import SIM, wave_args

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).parent

COMMON = [ROOT / "rtl/common/ualink_pkg.sv", ROOT / "rtl/common/ras_pkg.sv", ROOT / "rtl/common/ualink_fifo.sv",
          ROOT / "rtl/common/ualink_mfifo.sv", ROOT / "rtl/sec/sec_cfg_pkg.sv"]
TB_DEPTHS = dict(REQ_DEPTH=32, ORIG_DEPTH=64, RSP_DEPTH=32, RD_DEPTH=64)


def run(top, sources, module, params, name, env=None):
    runner = get_runner(SIM)
    build_dir = ROOT / "build" / name
    runner.build(sources=COMMON + sources, hdl_toplevel=top, build_dir=build_dir, parameters=params,
                 build_args=["--assert", "-Wno-PINCONNECTEMPTY"] + wave_args(), always=True)
    runner.test(hdl_toplevel=top, test_module=module, test_dir=build_dir, build_dir=build_dir,
                extra_env={"PYTHONPATH": os.pathsep.join([str(ROOT / "dv/model"), str(HERE)]),
                           "SEED": os.environ.get("SEED", "1"), **(env or {})})


def test_tl_tx():
    run("tl_tx", [ROOT / "rtl/tl/tl_tx.sv"], "cocotb_tl_tx", TB_DEPTHS, "tl_tx")


def test_tl_rx():
    run("tl_rx", [ROOT / "rtl/tl/tl_rx.sv"], "cocotb_tl_rx", {}, "tl_rx")


def test_tl_loopback():
    run("tb_tl_loop", [ROOT / "rtl/tl/tl_tx.sv", ROOT / "rtl/tl/tl_rx.sv", ROOT / "rtl/tl/ualink_tl.sv",
                       HERE / "tb/tb_tl_loop.sv"],
        "cocotb_tl_loop", {}, "tl_loop")


def test_tl_loopback_auth():
    run("tb_tl_loop", [ROOT / "rtl/tl/tl_tx.sv", ROOT / "rtl/tl/tl_rx.sv", ROOT / "rtl/tl/ualink_tl.sv",
                       HERE / "tb/tb_tl_loop.sv"],
        "cocotb_tl_loop", {"AUTH": 1}, "tl_loop_auth", {"AUTH": "1"})


DL_SRC = [ROOT / f"rtl/dl/{m}.sv" for m in ("dl_pack", "dl_llr", "dl_tx", "dl_rx", "dl_unpack", "dl_msg",
                                            "dl_link", "dl_resil", "ualink_dl")]


def test_dl_pair():
    run("tb_dl_pair", DL_SRC + [HERE / "tb/tb_dl_pair.sv"], "cocotb_dl_pair",
        dict(REPLAY=16, R2V=3, ACK_TIMEOUT=4096, REPLAY_LIMIT=50, FAULT_DELAY=400, LF_HOLD=300), "dl_pair")


STATION_SRC = [ROOT / "rtl/tl/tl_tx.sv", ROOT / "rtl/tl/tl_rx.sv", ROOT / "rtl/tl/ualink_tl.sv"] + DL_SRC + \
    [ROOT / f"rtl/upli/{m}.sv" for m in ("upli_conn", "upli_credit_receiver", "upli_credit_sender", "upli_tdm",
                                          "upli_in_chan", "upli_out_req", "upli_out_rsp")] + \
    [ROOT / "rtl/sec/sec_pkg.sv"] + [ROOT / f"rtl/sec/{m}.sv" for m in ("sec_aes256", "sec_kdf", "sec_gcm", "sec_port")] + \
    [ROOT / "rtl/top/ualink_stack.sv", ROOT / "rtl/top/ualink_ras.sv", ROOT / "rtl/top/ualink_station.sv"]


@pytest.mark.parametrize("np_", [1, 2, 4])
def test_station(np_):
    params = dict(NUM_PORTS=np_, UPLI_REQ_POOL=2, UPLI_ORIG_POOL=4, UPLI_RD_POOL=4, UPLI_WR_POOL=2, UPLI_VC=1,
                  TL_REQ_Q=4, TL_RSP_Q=4, TL_REQ_DATA=8, TL_RSP_DATA=8, DL_REPLAY=16, DL_R2V=3)
    env = {k: str(v) for k, v in params.items()}
    run("tb_station_pair", STATION_SRC + [HERE / "tb/tb_station_pair.sv"], "cocotb_station", params,
        f"station{np_}", env)


def test_station_sec():
    """Two stations with UALinkSec (enc + auth, small key-derivation threshold) on every port."""
    params = dict(NUM_PORTS=2, UPLI_REQ_POOL=2, UPLI_ORIG_POOL=4, UPLI_RD_POOL=4, UPLI_WR_POOL=2, UPLI_VC=1,
                  TL_REQ_Q=4, TL_RSP_Q=4, TL_REQ_DATA=8, TL_RSP_DATA=8, DL_REPLAY=16, DL_R2V=3, SEC=1)
    env = {k: str(v) for k, v in params.items()}
    run("tb_station_pair", STATION_SRC + [HERE / "tb/tb_station_pair.sv"], "cocotb_station", params,
        "station_sec", env)


RS_SRC = [ROOT / "rtl/pl/rs_pkg.sv"] + [ROOT / f"rtl/pl/{m}.sv" for m in ("rs_tx", "rs_rx", "ualink_rs")]


@pytest.mark.parametrize("np_", [1, 2, 4])
def test_station_rs(np_):
    params = dict(NUM_PORTS=np_, UPLI_REQ_POOL=2, UPLI_ORIG_POOL=4, UPLI_RD_POOL=4, UPLI_WR_POOL=2, UPLI_VC=1,
                  TL_REQ_Q=4, TL_RSP_Q=4, TL_REQ_DATA=8, TL_RSP_DATA=8, DL_REPLAY=16, DL_R2V=3)
    env = {k: str(v) for k, v in params.items()}
    run("tb_station_rs", STATION_SRC + RS_SRC + [ROOT / "rtl/top/ualink_station_rs.sv", HERE / "tb/tb_station_rs.sv"],
        "cocotb_station_rs", params, f"station_rs{np_}", env)


@pytest.mark.parametrize("np_", [1, 2])
def test_station_resil(np_):
    """Link Resiliency: NUM_PORTS DLs on 2 x NUM_PORTS PLs; the station_rs flows plus PL faults, Link
    Folding (fold / unfold / recovery / priority lockout) and error containment (cocotb_station_resil)."""
    params = dict(NUM_PORTS=np_, UPLI_REQ_POOL=2, UPLI_ORIG_POOL=4, UPLI_RD_POOL=4, UPLI_WR_POOL=2, UPLI_VC=1,
                  TL_REQ_Q=4, TL_RSP_Q=4, TL_REQ_DATA=8, TL_RSP_DATA=8, DL_REPLAY=16, DL_R2V=3, DL_RESIL=1)
    env = {k: str(v) for k, v in params.items()}
    run("tb_station_rs", STATION_SRC + RS_SRC + [ROOT / "rtl/top/ualink_station_rs.sv", HERE / "tb/tb_station_rs.sv"],
        "cocotb_station_resil", params, f"station_resil{np_}", env)


SWITCH_SRC = STATION_SRC + [ROOT / "rtl/inc/inc_pkg.sv"] + \
    [ROOT / f"rtl/switch/{m}.sv" for m in ("sw_xbar", "sw_route_table", "sw_inc", "sw_bc", "ualink_switch")]


@pytest.mark.parametrize("np_", [1, 2, 4])
def test_switch(np_):
    params = dict(NUM_PORTS=np_, UPLI_REQ_POOL=2, UPLI_ORIG_POOL=4, UPLI_RD_POOL=4, UPLI_WR_POOL=2, UPLI_VC=1,
                  TL_REQ_Q=4, TL_RSP_Q=4, TL_REQ_DATA=8, TL_RSP_DATA=8, DL_REPLAY=16, DL_R2V=3, RT_ENTRIES=16)
    env = {k: str(v) for k, v in params.items()}
    run("tb_switch_sys", SWITCH_SRC + [HERE / "tb/tb_switch_sys.sv"], "cocotb_switch", params, f"switch{np_}", env)


INC_SRC = [ROOT / "rtl/inc/inc_pkg.sv"]


def test_inc_alu():
    run("tb_inc_alu", INC_SRC + [HERE / "tb/tb_inc_alu.sv"], "cocotb_inc_alu", {}, "inc_alu")


PCS_SRC = [ROOT / "rtl/pl/rs_pkg.sv", ROOT / "rtl/pl/pcs_pkg.sv"] + \
    [ROOT / f"rtl/pl/{m}.sv" for m in ("pcs_tx_lane", "pcs_rx_lane", "ualink_pcs")]


PHY_SRC = STATION_SRC + RS_SRC + PCS_SRC[1:] + [ROOT / "rtl/top/ualink_station_rs.sv",
                                               ROOT / "rtl/top/ualink_station_phy.sv"]


@pytest.mark.parametrize("np_", [1, 2, 4])
def test_station_phy(np_):
    """Two stations down to the PMA (ualink_station_phy: RS + PCS + RS-FEC), linked by the PMA / SerDes
    channel model: bit offsets, symbol errors, loss of signal (cocotb_station_phy)."""
    params = dict(NUM_PORTS=np_, UPLI_REQ_POOL=2, UPLI_ORIG_POOL=4, UPLI_RD_POOL=4, UPLI_WR_POOL=2, UPLI_VC=1,
                  TL_REQ_Q=4, TL_RSP_Q=4, TL_REQ_DATA=8, TL_RSP_DATA=8, DL_REPLAY=16, DL_R2V=3)
    env = {k: str(v) for k, v in params.items()} | {"PHY": "1"}
    run("tb_station_phy", PHY_SRC + [HERE / "tb/tb_station_phy.sv"], "cocotb_station_phy", params,
        f"station_phy{np_}", env)


def test_station_phy_resil():
    """Link Resiliency and Link Folding over the real PCS: PMD power down / up relocks with RAMs."""
    params = dict(NUM_PORTS=1, UPLI_REQ_POOL=2, UPLI_ORIG_POOL=4, UPLI_RD_POOL=4, UPLI_WR_POOL=2, UPLI_VC=1,
                  TL_REQ_Q=4, TL_RSP_Q=4, TL_REQ_DATA=8, TL_RSP_DATA=8, DL_REPLAY=16, DL_R2V=3, DL_RESIL=1)
    env = {k: str(v) for k, v in params.items()} | {"PHY": "1"}
    run("tb_station_phy", PHY_SRC + [HERE / "tb/tb_station_phy.sv"], "cocotb_station_resil", params,
        "station_phy_resil", env)


ACCEL_SRC = PHY_SRC + [ROOT / "rtl/upli/upli_parity.sv", ROOT / "rtl/top/ualink_csr.sv",
                       ROOT / "rtl/top/ualink_accel.sv"]


@pytest.mark.parametrize("np_", [1, 2, 4])
def test_accel(np_):
    """Two ualink_accel (station + PCS + FEC + UPLI parity + APB registers) managed by register-level
    firmware only: traffic, counters, interrupts, parity poison and Drop Mode (cocotb_accel)."""
    params = dict(NUM_PORTS=np_, UPLI_REQ_POOL=2, UPLI_ORIG_POOL=4, UPLI_RD_POOL=4, UPLI_WR_POOL=2, UPLI_VC=1,
                  TL_REQ_Q=4, TL_RSP_Q=4, TL_REQ_DATA=8, TL_RSP_DATA=8, DL_REPLAY=16, DL_R2V=3)
    env = {k: str(v) for k, v in params.items()} | {"PHY": "1"}
    run("tb_accel", ACCEL_SRC + [HERE / "tb/tb_accel.sv"], "cocotb_accel", params, f"accel{np_}", env)


def test_accel_sec():
    """Two ualink_accel with UALinkSec (SEC = 1) configured through the registers (cocotb_accel.sec)."""
    params = dict(NUM_PORTS=2, UPLI_REQ_POOL=2, UPLI_ORIG_POOL=4, UPLI_RD_POOL=4, UPLI_WR_POOL=2, UPLI_VC=1,
                  TL_REQ_Q=4, TL_RSP_Q=4, TL_REQ_DATA=8, TL_RSP_DATA=8, DL_REPLAY=16, DL_R2V=3, SEC=1)
    env = {k: str(v) for k, v in params.items()} | {"PHY": "1"}
    run("tb_accel", ACCEL_SRC + [HERE / "tb/tb_accel.sv"], "cocotb_accel", params, "accel_sec", env)


@pytest.mark.parametrize("npl", [1, 2, 4])
def test_pcs(npl):
    """PCS / RS-FEC below the RS, looped back through the PMA channel model (cocotb_pcs)."""
    run("ualink_pcs", PCS_SRC, "cocotb_pcs", dict(NPL=npl, AM_PERIOD=64, RAM_PERIOD=16), f"pcs{npl}",
        {"NPL": str(npl)})


@pytest.mark.parametrize("np_", [1, 2, 4])
def test_rs(np_):
    run("tb_rs", RS_SRC + [HERE / "tb/tb_rs.sv"], "cocotb_rs", dict(NP=np_, R2V=3), f"rs_np{np_}", {"NP": str(np_)})


SEC_CORE_SRC = [ROOT / "rtl/sec/sec_pkg.sv", ROOT / "rtl/sec/sec_aes256.sv", ROOT / "rtl/sec/sec_kdf.sv",
                ROOT / "rtl/sec/sec_gcm.sv"]


def test_sec_core():
    run("tb_sec_core", SEC_CORE_SRC + [HERE / "tb/tb_sec_core.sv"], "cocotb_sec_core", {}, "sec_core")


def test_sec_port():
    run("sec_port", SEC_CORE_SRC + [ROOT / "rtl/sec/sec_port.sv"], "cocotb_sec_port", {"NPEER": 2}, "sec_port")
