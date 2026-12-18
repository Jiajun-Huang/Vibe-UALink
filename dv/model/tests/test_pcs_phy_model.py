"""PCS model below the RS: scrambler, transcoder, AM overwrite, codeword round trip through the FEC."""
import random

from ualink.pl import fec
from ualink.pl.pcs_phy import (AM_BLKS, CW_BITS, M58, POST_MASK, PcsRx, PcsTx, am_bits, descramble,
                               detranscode, scramble, transcode)
from ualink.pl.rs import (AM_BLK, FLIT_BLOCKS, IDLE_BLK, K_FAULT, K_IDLE, K_PWRDN, SEQ_LF, ctrl_flit,
                          flit_blocks, os_blk)


def rflit(rng):
    return flit_blocks(bytes(rng.getrandbits(8) for _ in range(640)))


def test_scrambler_self_sync():
    rng = random.Random(1)
    tx, rx = M58, 0x123456789                        # receiver starts out of step
    for k in range(4):
        p = rng.getrandbits(64)
        s, tx = scramble(tx, p)
        d, rx = descramble(rx, s)
        if k:                                        # in step after 58 bits
            assert d == p


def test_transcode():
    rng = random.Random(2)
    blocks = [IDLE_BLK, os_blk(SEQ_LF), (0b10, 0x78 | rng.getrandbits(56) << 8), (0b10, 0xFF)]
    for _ in range(200):
        b = [rng.choice([(0b01, rng.getrandbits(64))] + blocks) for _ in range(4)]
        v = transcode(b)
        assert v < 1 << 257
        assert detranscode(v)[0] == b


def test_transcode_scrambled():
    rng = random.Random(5)
    tx, rx = M58, M58
    for _ in range(200):
        b = [rng.choice([(0b01, rng.getrandbits(64)), IDLE_BLK, os_blk(SEQ_LF), (0b10, 0xFF)]) for _ in range(4)]
        sb = []
        for sh, p in b:
            s, tx = scramble(tx, p)
            sb.append((sh, s))
        got, rx = detranscode(transcode(sb), rx)
        assert got == b and rx == tx


def test_am_bits():
    a = am_bits(0)
    assert a < 1 << 1285 and a & 0xFFFFFF == 0x2168C1
    assert am_bits(0x83) ^ a == (0x83 << 24) | (0x83 << 56)


def codewords(rng, n):
    out = []
    for k in range(n):
        if k % 5 == 0:
            out.append((ctrl_flit(K_IDLE, start=True, mark=rng.choice([0, 0xFF, 9]), plid=k % 2), True))
        else:
            out.append((rng.choice([rflit(rng), rflit(rng), ctrl_flit(K_IDLE), ctrl_flit(K_PWRDN),
                                    ctrl_flit(K_FAULT)]), False))
    return out


def expect(blks, am):
    return [AM_BLK] * AM_BLKS + blks[AM_BLKS:] if am else blks


def test_round_trip_with_errors():
    rng = random.Random(3)
    tx, rx = PcsTx(), PcsRx(state=M58)
    for k, (b, am) in enumerate(codewords(rng, 30)):
        cw = tx.codeword(b, am)
        assert cw < 1 << CW_BITS
        if am:
            assert cw & POST_MASK == am_bits(0) & POST_MASK
        ne = rng.choice([0, 0, 3, 15])
        syms = fec.bits_to_syms(cw, fec.N)
        for i in rng.sample(range(fec.N), ne):
            syms[i] ^= rng.randrange(1, 1024)
        got, info = rx.codeword(fec.syms_to_bits(syms))
        assert info["n_err"] == ne and info["am"] == am
        assert got == expect(b, am), k


def test_uncorrectable():
    rng = random.Random(4)
    tx, rx = PcsTx(), PcsRx(state=M58)
    b = rflit(rng)
    syms = fec.bits_to_syms(tx.codeword(b, False), fec.N)
    for i in rng.sample(range(fec.N), 25):
        syms[i] ^= rng.randrange(1, 1024)
    got, info = rx.codeword(fec.syms_to_bits(syms))
    assert info["n_err"] is None and all(sh == 0 for sh, _ in got)
    assert len(got) == FLIT_BLOCKS
