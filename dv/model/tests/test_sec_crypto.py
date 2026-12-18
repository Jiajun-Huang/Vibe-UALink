"""UALinkSec primitives against pycryptodome and published vectors: AES-256, GCM with 64-bit tags,
Keccak / cSHAKE256 / KMAC256, KDF-KMAC256, PCRC."""
import random

from Crypto.Cipher import AES
from Crypto.Hash import KMAC256, SHAKE256, cSHAKE256

from ualink.sec import crypto as c


def test_sbox():
    assert c.SBOX[0x00] == 0x63 and c.SBOX[0x53] == 0xED and len(set(c.SBOX)) == 256


def test_aes256_fips197():
    key = bytes(range(32))
    pt = bytes.fromhex("00112233445566778899aabbccddeeff")
    assert c.aes256_encrypt(c.aes256_round_keys(key), pt).hex() == "8ea2b7ca516745bfeafc49904b496089"


def test_aes256_random():
    rng = random.Random(1)
    for _ in range(20):
        key, pt = rng.randbytes(32), rng.randbytes(16)
        assert c.aes256_encrypt(c.aes256_round_keys(key), pt) == AES.new(key, AES.MODE_ECB).encrypt(pt)


def test_gcm():
    rng = random.Random(2)
    for n_a, n_p in ((16, 4), (16, 76), (4, 64), (20, 140), (0, 0), (4, 0), (36, 152)):
        key, iv, aad, pt = rng.randbytes(32), rng.randbytes(12), rng.randbytes(n_a), rng.randbytes(n_p)
        ct, tag = c.gcm_encrypt(key, iv, aad, pt)
        ref = AES.new(key, AES.MODE_GCM, nonce=iv, mac_len=8)
        ref.update(aad)
        rct, rtag = ref.encrypt_and_digest(pt)
        assert (ct, tag) == (rct, rtag)
        assert c.gcm_decrypt(key, iv, aad, ct, tag) == pt
        bad = bytearray(ct or aad or b"\0")
        if ct:
            bad[0] ^= 1
            assert c.gcm_decrypt(key, iv, aad, bytes(bad), tag) is None


def test_shake_cshake():
    rng = random.Random(3)
    for n in (0, 1, 135, 136, 137, 300):
        x = rng.randbytes(n)
        assert c.cshake256(x, 64) == SHAKE256.new(x).read(64)
        assert c.cshake256(x, 40, b"", b"Email Signature") == \
            cSHAKE256.new(x, custom=b"Email Signature").read(40)


def test_kmac256():
    rng = random.Random(4)
    for n in (0, 11, 200):
        key, x = rng.randbytes(32), rng.randbytes(n)
        for s in (b"", b"KDF", b"My Tagged Application"):
            ref = KMAC256.new(key=key, mac_len=32, custom=s)
            ref.update(x)
            assert c.kmac256(key, x, 256, s) == ref.digest()


def test_kdf_blocks():
    """The RTL KDF absorbs exactly two rate blocks: prefix block, key block, then context block."""
    key, ctx = bytes(range(32)), 0x0123_4567_89AB_CDEF_0011_22
    blocks = c.kmac256_blocks(key, ctx.to_bytes(11, "big"))
    assert len(blocks) == 3
    a = c.keccak_absorb(blocks)
    assert c.squeeze(a, 32) == c.kdf(key, ctx)


def test_pcrc():
    assert c.pcrc(b"123456789") == 0xE3069283        # CRC-32C check value
