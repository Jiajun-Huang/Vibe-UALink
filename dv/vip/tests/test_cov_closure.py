"""pytest entries for directed coverage-closure block tests (TL VC FC, Shared Data, AUTH slots, DL messages)."""
from __future__ import annotations

from srcs import COMMON, DL_SRC, TB, TL_SRC
from ualink_vip import sim

R = sim.ROOT
BLOCKS = sim.Path(__file__).resolve().parent / "blocks"


def _run(top, sources, name, params=None, testcase=None):
    sim.run(top, COMMON + sources, "blk_cov_closure", name, params=params, testcase=testcase, test_dir=BLOCKS)


def test_tl_vc_and_sb_blk_cov():
    _run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "cov_tl_vc_special",
         dict(REQ_DEPTH=16, ORIG_DEPTH=32, RSP_DEPTH=16, RD_DEPTH=32),
         testcase=["TlVcSpecialCovTest"])


def test_tl_shared_and_nop_msg_cov():
    _run("ualink_tl", TL_SRC, "cov_tl_shared_msg",
         dict(REQ_Q=8, RSP_Q=8, REQ_DATA=16, RSP_DATA=16, SHARED_DATA_BUF=1),
         testcase=["TlSharedMsgCovTest"])


def test_tl_auth_slots_cov():
    _run("tl_tx", [R / "rtl/tl/tl_tx.sv"], "cov_tl_auth_slots",
         dict(AUTH=1, REQ_DEPTH=16, ORIG_DEPTH=32, RSP_DEPTH=16, RD_DEPTH=32),
         testcase=["TlAuthSlotsCovTest"])


def test_dl_msg_cov():
    _run("tb_dl_pair", DL_SRC + [TB / "tb_dl_pair.sv"], "cov_dl_msg",
         dict(REPLAY=16, R2V=3, ACK_TIMEOUT=4096, REPLAY_LIMIT=50, FAULT_DELAY=400, LF_HOLD=300),
         testcase=["DlMsgCovTest"])
