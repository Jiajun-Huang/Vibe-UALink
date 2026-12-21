"""UALinkSec crypto cores (sec_aes256, sec_kdf, sec_pkg::gf128_mul) bit-exact against the model."""
import random

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

from ualink.sec import crypto as c


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for n in ("aes_in_valid", "kdf_start", "g_start"):
        getattr(dut, n).value = 0
    dut.rst_n.value = 0
    for _ in range(3):
        await FallingEdge(dut.clk)
    dut.rst_n.value = 1


async def aes(dut):
    """Back-to-back blocks, a different random key for each, plus the FIPS-197 vector."""
    await setup(dut)
    rng = random.Random(1)
    vec = [(bytes(range(32)), bytes.fromhex("00112233445566778899aabbccddeeff"))]
    vec += [(rng.randbytes(32), rng.randbytes(16)) for _ in range(200)]
    exp = [c.aes256_encrypt(c.aes256_round_keys(k), b) for k, b in vec]
    got = []

    async def mon():
        while len(got) < len(vec):
            await RisingEdge(dut.clk)
            if int(dut.aes_out_valid.value):
                got.append((int(dut.aes_out_id.value), int(dut.aes_out.value)))
    m = cocotb.start_soon(mon())
    for i, (k, b) in enumerate(vec):
        await FallingEdge(dut.clk)
        while i and rng.random() < 0.1:          # bubbles
            dut.aes_in_valid.value = 0
            await FallingEdge(dut.clk)
        dut.aes_in_valid.value = 1
        dut.aes_key.value = int.from_bytes(k, "big")
        dut.aes_blk.value = int.from_bytes(b, "big")
        dut.aes_id.value = i & 0xFF
    await FallingEdge(dut.clk)
    dut.aes_in_valid.value = 0
    await m
    for i, (gid, g) in enumerate(got):
        assert gid == i & 0xFF and g == int.from_bytes(exp[i], "big"), f"block {i}: id {gid}, {g:032x} != {exp[i].hex()}"
    assert got[0][1] == 0x8ea2b7ca516745bfeafc49904b496089


async def kdf(dut):
    await setup(dut)
    rng = random.Random(2)
    for i in range(12):
        k = rng.randbytes(32)
        ctx = rng.getrandbits(88)
        await FallingEdge(dut.clk)
        dut.kdf_master.value = int.from_bytes(k, "big")
        dut.kdf_ctx.value = ctx
        dut.kdf_start.value = 1
        await FallingEdge(dut.clk)
        dut.kdf_start.value = 0
        n = 0
        while not int(dut.kdf_done.value):
            await FallingEdge(dut.clk)
            n += 1
            assert n < 100
        assert int(dut.kdf_key.value) == int.from_bytes(c.kdf(k, ctx), "big"), f"derivation {i}"
    dut._log.info(f"KDF latency {n + 1} cycles")


async def gf128(dut):
    await setup(dut)
    rng = random.Random(3)
    for _ in range(300):
        x, y = rng.getrandbits(128), rng.getrandbits(128)
        dut.gx.value, dut.gy.value = x, y
        await FallingEdge(dut.clk)
        assert int(dut.gz.value) == c.gf128_mul(x, y)


def ref_gcm(key, iv, aad, data, mask, encrypt, enc, auth, pcrc):
    """Same rules as SecPort._gcm (engine.py): masked keystream, ECRC appended for the tag."""
    rks = c.aes256_round_keys(key)
    n = len(data)
    extra = 4 if pcrc else 0
    ks = c.keystream(rks, iv, n + extra)
    out = bytes((a ^ b) & m for a, b, m in zip(data, ks, mask)) if enc else data
    ct = out if encrypt else data
    pt = data if encrypt else out
    if extra:
        ct = ct + (c.pcrc(pt) ^ int.from_bytes(ks[n:], "little")).to_bytes(4, "little")
    return out, int.from_bytes(c.gcm_tag(rks, iv, aad, ct, 8), "big") if auth else 0


async def gcm(dut):
    """Random transactions of every size, both directions, enc / auth / PCRC combinations."""
    await setup(dut)
    rng = random.Random(3)
    sizes = [0, 4, 16, 64, 68, 76, 132, 148, 280, 296] + [rng.randint(0, 296) for _ in range(30)]
    for i, n in enumerate(sizes):
        key, iv = rng.randbytes(32), rng.randbytes(12)
        aad = rng.randbytes(rng.choice([0, 4, 14, 15, 16, 17, 32] + [rng.randint(0, 32)]))
        data = rng.randbytes(n)
        mask = bytes(rng.choice([0xFF, 0xFF, 0x3F, 0xF0, 0]) for _ in range(n))
        enc, encrypt, pcrc = (i % 2 == 0) or i < 10, rng.random() < 0.5, rng.random() < 0.5
        if not encrypt:
            data = bytes(a & m for a, m in zip(data, mask)) if enc else data
        out, tag = ref_gcm(key, iv, aad, data, mask, encrypt, enc, True, pcrc)
        await FallingEdge(dut.clk)
        dut.g_start.value = 1
        dut.g_encrypt.value = int(encrypt)
        dut.g_enc_en.value = int(enc)
        dut.g_pcrc_en.value = int(pcrc)
        dut.g_key.value = int.from_bytes(key, "big")
        dut.g_iv.value = int.from_bytes(iv, "big")
        dut.g_aad.value = int.from_bytes(aad, "little")
        dut.g_aad_len.value = len(aad)
        dut.g_msg.value = int.from_bytes(data, "little")
        dut.g_mask.value = int.from_bytes(mask, "little")
        dut.g_msg_len.value = n
        await FallingEdge(dut.clk)
        dut.g_start.value = 0
        cyc = 0
        while not int(dut.g_done.value):
            await FallingEdge(dut.clk)
            cyc += 1
            assert cyc < 200, "gcm hang"
        g_out = int(dut.g_out.value) & ((1 << (8 * n)) - 1)
        assert g_out == int.from_bytes(out, "little"), f"job {i}: data (n={n} enc={enc} encrypt={encrypt})"
        assert int(dut.g_tag.value) == tag, f"job {i}: tag (n={n} aad={len(aad)} pcrc={pcrc})"
        if i < 10:
            dut._log.info("gcm n=%d: %d cycles", n, cyc)


# ---------------------------------------------------------------------- pyuvm tests
from ualink_vip.block import BlockTest  # noqa: E402


@pyuvm.test()
class AesTest(BlockTest):
    BODY = staticmethod(aes)


@pyuvm.test()
class KdfTest(BlockTest):
    BODY = staticmethod(kdf)


@pyuvm.test()
class Gf128Test(BlockTest):
    BODY = staticmethod(gf128)


@pyuvm.test()
class GcmTest(BlockTest):
    BODY = staticmethod(gcm)
