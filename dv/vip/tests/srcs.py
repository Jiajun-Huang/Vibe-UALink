"""RTL source lists and default parameters of the DUT test benches (one place for every pytest entry)."""
from __future__ import annotations

from ualink_vip.sim import ROOT

RTL = ROOT / "rtl"
TB = ROOT / "dv/vip/tests/tb"


def rtl(d, *mods):
    return [RTL / d / f"{m}.sv" for m in mods]


COMMON = rtl("common", "ualink_pkg", "upli_cfg_pkg", "ras_pkg", "ualink_fifo", "ualink_mfifo") + rtl("sec", "sec_cfg_pkg")
TL_SRC = rtl("tl", "tl_tx", "tl_rx", "ualink_tl", "tl_rx_gate")
DL_SRC = rtl("dl", "dl_pack", "dl_llr", "dl_tx", "dl_rx", "dl_unpack", "dl_msg", "dl_link", "dl_resil", "ualink_dl")
UPLI_SRC = rtl("upli", "upli_conn", "upli_credit_receiver", "upli_credit_sender", "upli_tdm", "upli_in_chan",
               "upli_out_req", "upli_out_rsp", "upli_drop_gate")
SEC_CORE_SRC = rtl("sec", "sec_pkg", "sec_aes256", "sec_kdf", "sec_gcm")
RS_SRC = rtl("pl", "rs_pkg", "rs_tx", "rs_rx", "ualink_rs")
PCS_SRC = rtl("pl", "rs_pkg", "pcs_pkg", "pcs_tx_lane", "pcs_rx_lane", "ualink_pcs")
INC_SRC = rtl("inc", "inc_pkg")
SVA_SRC = [ROOT / "dv/sva" / f"{m}.sv" for m in ("upli_conn_chk", "upli_credit_chk", "upli_if_chk")]

STATION_PARAMS = dict(UPLI_REQ_POOL=2, UPLI_ORIG_POOL=4, UPLI_RD_POOL=4, UPLI_WR_POOL=2, UPLI_VC=1,
                      TL_REQ_Q=4, TL_RSP_Q=4, TL_REQ_DATA=8, TL_RSP_DATA=8, DL_REPLAY=16, DL_R2V=3)


def station_src():
    return COMMON + TL_SRC + DL_SRC + UPLI_SRC + SEC_CORE_SRC + rtl("sec", "sec_port") + \
        rtl("top", "ualink_stack", "ualink_ras", "ualink_station") + SVA_SRC


def station_rs_src():
    return station_src() + RS_SRC + rtl("top", "ualink_station_rs")


def phy_src():
    return station_rs_src() + PCS_SRC[1:] + rtl("top", "ualink_station_phy")


def accel_src():
    return phy_src() + rtl("upli", "upli_parity") + rtl("top", "ualink_csr", "ualink_accel")


def switch_src():
    return station_src() + INC_SRC + rtl("switch", "sw_xbar", "sw_route_table", "sw_inc", "sw_bc", "ualink_switch")
