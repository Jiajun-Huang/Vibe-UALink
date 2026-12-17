"""cocotb: SV struct 与 Python 编解码的位序交叉验证 (由 test_pkg_probe.py 调起)。"""
import random

import cocotb
from cocotb.triggers import Timer

import ualink as u

STRUCTS = {
    "fc_nop": u.TlFcNop, "unc_req": u.TlUncReq, "unc_rsp": u.TlUncRsp, "cmp_req": u.TlCmpReq,
    "cmp_rsp_sb": u.TlCmpRspSb, "cmp_rsp_mb": u.TlCmpRspMb,
    "cmp_rsp_sb_blk": u.TlCmpRspSbBlk, "cmp_rsp_mb_blk": u.TlCmpRspMbBlk,
    "req": u.UpliReq, "rdrsp": u.UpliRdrsp, "wrrsp": u.UpliWrrsp, "origdata": u.UpliOrigdata,
}


def patterns(width: int, rng: random.Random):
    yield 0
    yield (1 << width) - 1
    for i in range(width):  # walking one: 每一位单独置 1, 能抓出任何位错位
        yield 1 << i
    for _ in range(50):
        yield rng.getrandbits(width)


@cocotb.test()
async def struct_bit_order_matches_python(dut):
    rng = random.Random(2026)
    checked = 0
    for name, cls in STRUCTS.items():
        port = getattr(dut, f"i_{name}")
        for raw in patterns(cls.WIDTH, rng):
            port.value = raw
            await Timer(1, unit="ns")
            exp = cls.unpack(raw).fields()
            for sub, val in exp.items():
                got = int(getattr(dut, f"o_{name}__{sub}").value)
                assert got == val, f"{name}.{sub}: SV={got:#x} Python={val:#x} raw={raw:#x}"
                checked += 1
    dut._log.info("比对了 %d 个子字段值, 全部一致", checked)
