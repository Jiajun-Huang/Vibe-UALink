"""pytest entry for configurable layer-by-layer B2B verification.

Runs the exact same pyuvm stimulus (B2bTrafficTest) across all 5 protocol layers and all 3 topologies:
  layer in {upli, tl, dl, rs, pl}  x  mode in {vip2vip, vip2ip, ip2ip}  (15 parameterized cases).
"""
from __future__ import annotations

import pytest

from srcs import STATION_PARAMS, TB, phy_src
from ualink_vip import sim
from ualink_vip.b2b import LAYERS, MODES

HERE = sim.Path(__file__).resolve().parent
LAYER_ID = {name: i for i, name in enumerate(LAYERS)}


@pytest.mark.parametrize("layer", LAYERS)
@pytest.mark.parametrize("mode", tuple(MODES.keys()))
def test_layer_b2b(layer, mode):
    """Run B2bTrafficTest on tb_layer_b2b configured for (layer, mode)."""
    a_ip, b_ip = MODES[mode]
    params = dict(
        STATION_PARAMS,
        LAYER=LAYER_ID[layer],
        A_IS_IP=int(a_ip),
        B_IS_IP=int(b_ip),
    )
    sim.run(
        "tb_layer_b2b",
        phy_src() + [TB / "tb_layer_b2b.sv"],
        "b2b_tests",
        f"vip_b2b_{layer}_{mode}",
        params=params,
        env=dict(B2B_LAYER=layer, B2B_MODE=mode),
        testcase=["B2bTrafficTest"],
        test_dir=HERE,
    )
