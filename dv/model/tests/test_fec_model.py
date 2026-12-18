"""RS(544, 514) model: field, generator, encode / decode up to 15 symbol errors, detection beyond."""
import random

import pytest

from ualink.pl import fec


def test_field():
    assert fec.EXP[0] == 1 and fec.LOG[1] == 0
    seen = set(fec.EXP[:1023])
    assert len(seen) == 1023 and 0 not in seen          # alpha is primitive
    assert fec.EXP[10] == 0x009                          # alpha^10 = alpha^3 + 1
    for a in (1, 2, 0x155, 0x3FF):
        assert fec.mul(a, fec.inv(a)) == 1


def test_generator():
    g = fec.GEN
    assert len(g) == 31 and g[0] == 1
    for j in range(30):                                  # roots alpha^0 .. alpha^29
        x, y = fec.pw(j), 0
        for c in g:
            y = fec.mul(y, x) ^ c
        assert y == 0


def test_encode_is_codeword():
    rng = random.Random(1)
    for _ in range(5):
        c = fec.encode([rng.getrandbits(10) for _ in range(fec.K)])
        assert not any(fec.syndromes(c))
        assert fec.decode(c) == (c, 0)


@pytest.mark.parametrize("ne", [1, 2, 7, 14, 15])
def test_correct(ne):
    rng = random.Random(ne)
    for _ in range(6):
        c = fec.encode([rng.getrandbits(10) for _ in range(fec.K)])
        r = list(c)
        for i in rng.sample(range(fec.N), ne):
            r[i] ^= rng.randrange(1, 1024)
        out, n = fec.decode(r)
        assert n == ne and out == c


@pytest.mark.parametrize("ne", [16, 20, 40])
def test_detect(ne):
    rng = random.Random(100 + ne)
    for _ in range(6):
        c = fec.encode([rng.getrandbits(10) for _ in range(fec.K)])
        r = list(c)
        for i in rng.sample(range(fec.N), ne):
            r[i] ^= rng.randrange(1, 1024)
        out, n = fec.decode(r)
        assert n is None and out == r                    # miscorrection beyond t is ~1e-12 likely


def test_bits():
    rng = random.Random(3)
    s = [rng.getrandbits(10) for _ in range(fec.N)]
    assert fec.bits_to_syms(fec.syms_to_bits(s), fec.N) == s
