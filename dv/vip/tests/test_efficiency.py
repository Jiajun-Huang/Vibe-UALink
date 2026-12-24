"""pytest entry for UALink stack bandwidth and protocol efficiency verification."""
from __future__ import annotations

import pytest

from srcs import TB, phy_src
from ualink_vip import sim
from ualink_vip.known import known_failure
from ualink_vip.b2b import LAYERS, MODES

HERE = sim.Path(__file__).resolve().parent
LAYER_ID = {name: i for i, name in enumerate(LAYERS)}

EFF_PARAMS = dict(
    UPLI_REQ_POOL=16, UPLI_ORIG_POOL=32, UPLI_RD_POOL=32, UPLI_WR_POOL=16, UPLI_VC=4,
    TL_REQ_Q=32, TL_RSP_Q=32, TL_REQ_DATA=128, TL_RSP_DATA=128,
    DL_REPLAY=32, DL_R2V=3,
    RS_AM_PERIOD=256, RS_RAM_PERIOD=2, RS_RM_PERIOD=128, RS_GROUP=2,
)

EFF_CASES = [
    ("upli", "ip2ip"),
    ("tl", "ip2ip"),
    ("dl", "ip2ip"),
    ("pl", "ip2ip"),
    ("pl", "vip2ip"),
]


@pytest.mark.parametrize("layer,mode", EFF_CASES)
def test_efficiency(layer, mode):
    """Run all 4 saturated efficiency workloads (wr256, wr64, rd256, bidir) and check floors."""
    a_ip, b_ip = MODES[mode]
    params = dict(EFF_PARAMS, LAYER=LAYER_ID[layer], A_IS_IP=int(a_ip), B_IS_IP=int(b_ip))
    sim.run(
        "tb_layer_b2b",
        phy_src() + [TB / "tb_layer_b2b.sv"],
        "efficiency_tests",
        f"vip_eff_{layer}_{mode}",
        params=params,
        env=dict(EFF_LAYER=layer, EFF_MODE=mode),
        testcase=["EffWrite256Test", "EffWrite64Test", "EffRead256Test", "EffBidir256Test"],
        test_dir=HERE,
    )


@known_failure(18, r"TL-FC-2")
def test_response_progress():
    """CS 2.7.8: Write Responses keep returning during a long one-way stream of 64-byte writes (two RTL TLs)."""
    sim.run("tb_layer_b2b", phy_src() + [TB / "tb_layer_b2b.sv"], "starve_tests", "vip_response_progress",
            params=dict(EFF_PARAMS, LAYER=LAYER_ID["tl"], A_IS_IP=1, B_IS_IP=1),
            env=dict(EFF_LAYER="tl", EFF_MODE="ip2ip"), testcase=["ResponseProgressTest"], test_dir=HERE)
