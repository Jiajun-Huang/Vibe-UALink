"""Cryptographic primitives of UALinkSec (CS 8.5), written out from the standards so the RTL can be
compared with them step by step:

* AES-256 encryption (FIPS 197) - only the forward cipher is needed by GCM;
* GCM (NIST SP 800-38D): GHASH, GCTR, 96-bit IVs, 64-bit tags (UALink: MSB64 of the full tag);
* Keccak-f[1600], cSHAKE256 and KMAC256 (FIPS 202, NIST SP 800-185);
* KDF-KMAC256 (NIST SP 800-108r1 4.4) with S = "KDF" and L = 256, as UALink 8.5.7.2 requires;
* the CRC-32 of 8.5.13 (PCRC).

Byte strings are big-endian blocks as in the standards. Tests check everything against pycryptodome.
"""

from __future__ import annotations

# ---------------------------------------------------------------- AES


def _xtime(a: int) -> int:
    a <<= 1
    return (a ^ 0x11B) if a & 0x100 else a


def _gmul8(a: int, b: int) -> int:
    r = 0
    while b:
        if b & 1:
            r ^= a
        a, b = _xtime(a), b >> 1
    return r


def _sbox() -> list[int]:
    inv = [0] * 256
    for a in range(1, 256):
        for b in range(1, 256):
            if _gmul8(a, b) == 1:
                inv[a] = b
                break
    out = []
    for x in range(256):
        b = inv[x]
        s = b
        for k in range(1, 5):
            s ^= ((b << k) | (b >> (8 - k))) & 0xFF
        out.append(s ^ 0x63)
    return out


SBOX = _sbox()


def aes256_round_keys(key: bytes) -> list[bytes]:
    """15 round keys of 16 bytes (FIPS 197 5.2, Nk = 8)."""
    assert len(key) == 32
    w = [list(key[4 * i:4 * i + 4]) for i in range(8)]
    rcon = 1
    for i in range(8, 60):
        t = list(w[i - 1])
        if i % 8 == 0:
            t = [SBOX[b] for b in t[1:] + t[:1]]
            t[0] ^= rcon
            rcon = _xtime(rcon)
        elif i % 8 == 4:
            t = [SBOX[b] for b in t]
        w.append([a ^ b for a, b in zip(w[i - 8], t)])
    return [bytes(sum(w[4 * r:4 * r + 4], [])) for r in range(15)]


def _mix(col: list[int]) -> list[int]:
    a0, a1, a2, a3 = col
    return [_xtime(a0) ^ _xtime(a1) ^ a1 ^ a2 ^ a3,
            a0 ^ _xtime(a1) ^ _xtime(a2) ^ a2 ^ a3,
            a0 ^ a1 ^ _xtime(a2) ^ _xtime(a3) ^ a3,
            _xtime(a0) ^ a0 ^ a1 ^ a2 ^ _xtime(a3)]


def aes_round(s: bytes, rk: bytes, last: bool = False) -> bytes:
    """One AES round on a 16-byte state (column-major, byte 4c+r = row r of column c):
    SubBytes, ShiftRows, MixColumns (not in the last round), AddRoundKey."""
    b = [SBOX[x] for x in s]
    b = [b[(4 * (c + r) + r) % 16] for c in range(4) for r in range(4)]
    if not last:
        b = sum((_mix(b[4 * c:4 * c + 4]) for c in range(4)), [])
    return bytes(x ^ k for x, k in zip(b, rk))


def aes256_encrypt(rks: list[bytes], block: bytes) -> bytes:
    s = bytes(a ^ b for a, b in zip(block, rks[0]))
    for r in range(1, 15):
        s = aes_round(s, rks[r], r == 14)
    return s


# ---------------------------------------------------------------- GCM

R_GCM = 0xE1 << 120


def gf128_mul(x: int, y: int) -> int:
    """Product in GF(2^128) with GCM's bit order (SP 800-38D 6.3): bit 0 of the block is the MSB."""
    z, v = 0, y
    for i in range(127, -1, -1):
        if (x >> i) & 1:
            z ^= v
        v = (v >> 1) ^ R_GCM if v & 1 else v >> 1
    return z


def ghash(h: int, data: bytes) -> int:
    assert len(data) % 16 == 0
    y = 0
    for i in range(0, len(data), 16):
        y = gf128_mul(y ^ int.from_bytes(data[i:i + 16], "big"), h)
    return y


def _pad16(b: bytes) -> bytes:
    return b + bytes(-len(b) % 16)


def ctr_block(iv: bytes, n: int) -> bytes:
    """IV (12 bytes) || 32-bit block counter n."""
    return iv + n.to_bytes(4, "big")


def keystream(rks: list[bytes], iv: bytes, nbytes: int, first: int = 2) -> bytes:
    out = b""
    n = first
    while len(out) < nbytes:
        out += aes256_encrypt(rks, ctr_block(iv, n))
        n += 1
    return out[:nbytes]


def gcm_tag(rks: list[bytes], iv: bytes, aad: bytes, ct: bytes, tag_len: int = 8) -> bytes:
    h = int.from_bytes(aes256_encrypt(rks, bytes(16)), "big")
    lens = (8 * len(aad)).to_bytes(8, "big") + (8 * len(ct)).to_bytes(8, "big")
    s = ghash(h, _pad16(aad) + _pad16(ct) + lens)
    t = int.from_bytes(aes256_encrypt(rks, ctr_block(iv, 1)), "big") ^ s
    return t.to_bytes(16, "big")[:tag_len]


def gcm_encrypt(key: bytes, iv: bytes, aad: bytes, pt: bytes, tag_len: int = 8) -> tuple[bytes, bytes]:
    assert len(iv) == 12
    rks = aes256_round_keys(key)
    ct = bytes(a ^ b for a, b in zip(pt, keystream(rks, iv, len(pt))))
    return ct, gcm_tag(rks, iv, aad, ct, tag_len)


def gcm_decrypt(key: bytes, iv: bytes, aad: bytes, ct: bytes, tag: bytes) -> bytes | None:
    """Plaintext, or None when the tag does not match."""
    rks = aes256_round_keys(key)
    if gcm_tag(rks, iv, aad, ct, len(tag)) != tag:
        return None
    return bytes(a ^ b for a, b in zip(ct, keystream(rks, iv, len(ct))))


# ---------------------------------------------------------------- Keccak / KMAC

_RHO = [0, 1, 62, 28, 27, 36, 44, 6, 55, 20, 3, 10, 43, 25, 39, 41, 45, 15, 21, 8, 18, 2, 61, 56, 14]
M64 = (1 << 64) - 1


def _rc() -> list[int]:
    out, r = [], 1
    for _ in range(24):
        c = 0
        for j in range(7):
            if r & 1:
                c |= 1 << ((1 << j) - 1)
            r = ((r << 1) ^ 0x71) if r & 0x80 else r << 1
            r &= 0xFF
        out.append(c)
    return out


RC = _rc()


def _rol(x: int, n: int) -> int:
    n %= 64
    return ((x << n) | (x >> (64 - n))) & M64 if n else x


def keccak_round(a: list[int], rc: int) -> list[int]:
    """One Keccak-f[1600] round on 25 lanes, lane index x + 5y."""
    c = [a[x] ^ a[x + 5] ^ a[x + 10] ^ a[x + 15] ^ a[x + 20] for x in range(5)]
    d = [c[(x - 1) % 5] ^ _rol(c[(x + 1) % 5], 1) for x in range(5)]
    a = [a[i] ^ d[i % 5] for i in range(25)]
    b = [0] * 25
    for x in range(5):
        for y in range(5):
            b[y + 5 * ((2 * x + 3 * y) % 5)] = _rol(a[x + 5 * y], _RHO[x + 5 * y])
    a = [b[i] ^ (~b[(i % 5 + 1) % 5 + 5 * (i // 5)] & b[(i % 5 + 2) % 5 + 5 * (i // 5)]) for i in range(25)]
    a[0] ^= rc
    return a


def keccak_f(a: list[int]) -> list[int]:
    for r in range(24):
        a = keccak_round(a, RC[r])
    return a


RATE256 = 136   # bytes, capacity 512


def left_encode(x: int) -> bytes:
    n = max(1, (x.bit_length() + 7) // 8)
    return bytes([n]) + x.to_bytes(n, "big")


def right_encode(x: int) -> bytes:
    n = max(1, (x.bit_length() + 7) // 8)
    return x.to_bytes(n, "big") + bytes([n])


def encode_string(s: bytes) -> bytes:
    return left_encode(8 * len(s)) + s


def bytepad(x: bytes, w: int) -> bytes:
    z = left_encode(w) + x
    return z + bytes(-len(z) % w)


def sponge_blocks(msg: bytes, suffix: int) -> list[bytes]:
    """Padded rate-size blocks: msg || suffix bits || pad10*1."""
    p = bytearray(msg + bytes([suffix]))
    p += bytes(-len(p) % RATE256)
    p[-1] |= 0x80
    return [bytes(p[i:i + RATE256]) for i in range(0, len(p), RATE256)]


def keccak_absorb(blocks: list[bytes]) -> list[int]:
    a = [0] * 25
    for blk in blocks:
        for i in range(RATE256 // 8):
            a[i] ^= int.from_bytes(blk[8 * i:8 * i + 8], "little")
        a = keccak_f(a)
    return a


def squeeze(a: list[int], nbytes: int) -> bytes:
    out = b""
    while True:
        out += b"".join(a[i].to_bytes(8, "little") for i in range(RATE256 // 8))
        if len(out) >= nbytes:
            return out[:nbytes]
        a = keccak_f(a)


def cshake256(x: bytes, nbytes: int, n: bytes = b"", s: bytes = b"") -> bytes:
    if not n and not s:
        return squeeze(keccak_absorb(sponge_blocks(x, 0x1F)), nbytes)       # SHAKE256
    pre = bytepad(encode_string(n) + encode_string(s), RATE256)
    return squeeze(keccak_absorb(sponge_blocks(pre + x, 0x04)), nbytes)


def kmac256_input(key: bytes, x: bytes, nbits: int) -> bytes:
    """The cSHAKE256 input of KMAC256 (before the cSHAKE prefix)."""
    return bytepad(encode_string(key), RATE256) + x + right_encode(nbits)


def kmac256(key: bytes, x: bytes, nbits: int, s: bytes = b"") -> bytes:
    return cshake256(kmac256_input(key, x, nbits), nbits // 8, b"KMAC", s)


def kmac256_blocks(key: bytes, x: bytes, nbits: int = 256, s: bytes = b"KDF") -> list[bytes]:
    """The padded blocks KMAC256 absorbs (what the RTL KDF feeds its permutation)."""
    pre = bytepad(encode_string(b"KMAC") + encode_string(s), RATE256)
    return sponge_blocks(pre + kmac256_input(key, x, nbits), 0x04)


def kdf(master: bytes, context: int) -> bytes:
    """KDF-KMAC256(K, X) = KMAC256(K, X, 256, "KDF"); X is the 88-bit context (Table 8-7), 11 bytes,
    most significant byte first."""
    return kmac256(master, context.to_bytes(11, "big"), 256, b"KDF")


# ---------------------------------------------------------------- PCRC

def pcrc(data: bytes) -> int:
    """CRC-32 with polynomial 1EDC6F41h (8.5.13), seed FFFFFFFFh, bits of each byte LSB first, result
    complemented (the reflected CRC-32C)."""
    c = 0xFFFFFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
    return c ^ 0xFFFFFFFF
