"""INC model: FP arithmetic against numpy and exact rationals, reduction table, ReadReduce layout."""
import random
from fractions import Fraction

import numpy as np
import pytest

from ualink.inc.fp import BF16, E4M3, E5M2, FP16, FP32, FP64, RD, RNA, RNE, RU, RZ, SR, convert, minmax
from ualink.inc.reduce import (STATUS_MIXED, STATUS_OKAY, STATUS_TARGET_ABORT, beats_for, decode_ropdt, legal,
                               rand8, read_reduce, reduce_elems, reduce_status, rr_check, rr_member_len)

NP_T = {FP64: (np.float64, np.uint64), FP32: (np.float32, np.uint32), FP16: (np.float16, np.uint16)}


def rnd_bits(rng, f):
    """Random encodings biased to interesting exponents (subnormals, near overflow, specials)."""
    c = rng.random()
    s = rng.getrandbits(1)
    top = (1 << f.ebits) - 1
    if c < 0.1:
        e = 0
    elif c < 0.15:
        e = top
    elif c < 0.25:
        e = top - 1
    elif c < 0.4:
        e = rng.choice([1, 2, f.bias, f.bias + 1])
    else:
        e = rng.randrange(top + 1)
    return (s << (f.width - 1)) | (e << f.mbits) | rng.getrandbits(f.mbits)


def value(f, x):
    s, M, E = f.decode(x)
    return (-1) ** s * Fraction(M) * Fraction(2) ** E


@pytest.mark.parametrize("f", [FP64, FP32, FP16])
def test_add_rne_matches_numpy(f):
    rng = random.Random(1)
    ft, ut = NP_T[f]
    with np.errstate(all="ignore"):
        for _ in range(20000):
            a, b = rnd_bits(rng, f), rnd_bits(rng, f)
            got = f.add(a, b, RNE)
            ref = int((np.array([a], ut).view(ft) + np.array([b], ut).view(ft)).view(ut)[0])
            if f.is_nan(ref):
                assert f.is_nan(got), (hex(a), hex(b), hex(got), hex(ref))
            else:
                assert got == ref, (f.name, hex(a), hex(b), hex(got), hex(ref))


@pytest.mark.parametrize("src,dst", [(FP64, FP32), (FP64, FP16), (FP32, FP16), (FP16, FP32), (FP32, FP64)])
def test_convert_rne_matches_numpy(src, dst):
    rng = random.Random(2)
    with np.errstate(all="ignore"):
        for _ in range(20000):
            x = rnd_bits(rng, src)
            got = convert(x, src, dst, RNE)
            ref = int(np.array([x], NP_T[src][1]).view(NP_T[src][0]).astype(NP_T[dst][0]).view(NP_T[dst][1])[0])
            if src.is_nan(x):
                assert dst.is_nan(got)
            else:
                assert got == ref, (src.name, dst.name, hex(x), hex(got), hex(ref))


@pytest.mark.parametrize("f", [FP32, FP16, BF16, E5M2, E4M3])
@pytest.mark.parametrize("mode", [RNE, RNA, RZ, RU, RD, SR])
def test_add_rounding_modes(f, mode):
    """Every mode: the result is one of the two neighbours of the exact sum, on the side the mode says."""
    rng = random.Random(3 + mode)
    for _ in range(4000):
        a, b = rnd_bits(rng, f), rnd_bits(rng, f)
        if f.is_nan(a) or f.is_nan(b) or f.is_inf(a) or f.is_inf(b):
            continue
        r = rng.getrandbits(8)
        got = f.add(a, b, mode, r)
        exact = value(f, a) + value(f, b)
        big = value(f, f.max_finite(0))
        if f.is_inf(got) or f.is_nan(got):
            assert abs(exact) > big, (f.name, mode, hex(a), hex(b), hex(got))
            continue
        v = value(f, got)
        if abs(exact) > big:                    # rounded back to, or overflowed towards zero to, the largest finite
            assert v == (big if exact > 0 else -big), (f.name, mode, hex(a), hex(b))
            continue
        if exact == 0:
            assert v == 0
            continue
        ulp = Fraction(2) ** (max(abs(exact).numerator.bit_length() - abs(exact).denominator.bit_length() + 1,
                                  f.emin) - f.mbits)
        assert abs(v - exact) < 2 * ulp, (f.name, mode, hex(a), hex(b), hex(got))
        if mode == RZ:
            assert abs(v) <= abs(exact)
        if mode == RU:
            assert v >= exact
        if mode == RD:
            assert v <= exact
        if mode in (RNE, RNA):
            # no representable value is nearer
            assert abs(v - exact) <= abs(value(f, got ^ 1) - exact) or (got & ((1 << (f.width - 1)) - 1)) == 0


def test_fp8_limits():
    assert value(E4M3, E4M3.max_finite(0)) == 448 and E4M3.max_finite(0) == 0x7E
    assert E4M3.is_nan(0x7F) and E4M3.is_nan(0xFF) and not E4M3.is_nan(0x7E)
    assert value(E5M2, E5M2.max_finite(0)) == 57344 and E5M2.is_inf(0x7C)
    assert E4M3.add(0x7E, 0x7E, RNE) == 0x7F          # 896 overflows: no infinity in E4M3 -> NaN
    assert E4M3.add(0x7E, 0x7E, RZ) == 0x7E           # ... except towards zero: largest finite
    assert E5M2.add(0x7B, 0x7B, RNE) == 0x7C          # E5M2 overflows to +inf
    assert convert(0x7C00, FP16, E4M3, RNE) == 0x7F   # +inf -> NaN in E4M3
    assert convert(0x3C00, FP16, E4M3, RNE) == 0x38   # 1.0
    assert convert(0x5F00, FP16, E4M3, RNE) == 0x7E   # 448
    assert convert(0x5F80, FP16, E4M3, RNE) == 0x7F   # 480 rounds to NaN (no 480)
    assert E4M3.add(0x01, 0x01, RNE) == 0x02          # subnormals


def test_minmax_rules():
    f = FP32
    qn, sn, one, two = 0x7FC00001, 0x7F800001, 0x3F800000, 0x40000000
    pz, nz = 0x00000000, 0x80000000
    assert minmax(f, "num2008", True, qn, one) == one
    assert minmax(f, "num2008", True, sn, one) == f.quiet(sn)
    assert minmax(f, "ieee2019", True, qn, one) == qn
    assert minmax(f, "ieee2019", False, one, sn) == f.quiet(sn)
    assert minmax(f, "number2019", True, sn, one) == one
    assert minmax(f, "number2019", True, one, two) == two
    assert minmax(f, "number2019", False, one, two) == one
    assert minmax(f, "ieee2019", True, nz, pz) == pz and minmax(f, "ieee2019", False, pz, nz) == nz
    assert minmax(E4M3, "fp8num", True, 0x7F, 0x38) == 0x38
    assert minmax(E4M3, "fp8", True, 0x38, 0x7F) == 0x7F


def test_ropdt_table():
    legal_codes = [c for c in range(128) if decode_ropdt(c) is not None]
    assert legal_codes == list(range(0x17)) + list(range(0x40, 0x74))
    assert decode_ropdt(0x05).kind == "imin" and decode_ropdt(0x05).signed and decode_ropdt(0x05).isz == 4
    assert decode_ropdt(0x0E).kind == "imax" and not decode_ropdt(0x0E).signed and decode_ropdt(0x0E).isz == 8
    op = decode_ropdt(0x51)
    assert (op.fin, op.fmid, op.fout, op.isz, op.osz) == (E4M3, FP32, FP32, 1, 4)
    op = decode_ropdt(0x44)
    assert (op.fin, op.fmid, op.fout, op.isz, op.osz) == (FP16, FP32, FP16, 2, 2)
    assert legal(0x41, SR) and not legal(0x41, 5) and not legal(0x05, RZ) and legal(0x05, RNE)
    assert not legal(0x30, 0) and not legal(0x74, 0)


def test_reduce_ops():
    op = decode_ropdt(0x01)                                  # Min/S8
    assert reduce_elems(op, [0x05, 0xFE, 0x7F]) == 0xFE      # -2
    op = decode_ropdt(0x08)                                  # Max/U8
    assert reduce_elems(op, [0x05, 0xFE, 0x7F]) == 0xFE
    assert reduce_elems(decode_ropdt(0x10), [0xF0, 0x20]) == 0x10
    assert reduce_elems(decode_ropdt(0x16), [0xF0, 0x3C, 0x01]) == 0xCD
    # FP16 add in FP32: 2048 + 1 + 1 is exact in FP32 then rounds to FP16 2050; in FP16 each add rounds
    a, b = 0x6800, 0x3C00                                    # 2048.0, 1.0
    assert reduce_elems(decode_ropdt(0x42), [a, b, b]) == 0x6800       # FP16: 2048+1 -> 2048 (tie, even)
    assert reduce_elems(decode_ropdt(0x44), [a, b, b]) == 0x6801       # via FP32: 2050
    # widening: E4M3 inputs, FP32 accumulate and output
    assert reduce_elems(decode_ropdt(0x51), [0x38, 0x38, 0x38]) == 0x40400000      # 3.0


def test_stochastic_is_reproducible_and_unbiased():
    f = FP16
    a, b = 0x6800, 0x3C00                       # 2048 + 1: exactly half an ulp
    ups = sum(f.add(a, b, SR, rand8(s, 0, 1)) == 0x6801 for s in range(256))
    assert 100 < ups < 156
    assert f.add(a, b, SR, rand8(7, 3, 1)) == f.add(a, b, SR, rand8(7, 3, 1))


def test_read_reduce_layout():
    op = decode_ropdt(0x51)                     # E4M3 in, FP32 out
    assert rr_check(op, 0x1000, 15) and not rr_check(op, 0x1002, 15) and not rr_check(op, 0x10C0, 31)
    assert not rr_check(decode_ropdt(0x00), 0x1001, 0)       # regions start on a doubleword (ReqLen in DW)
    assert not rr_check(decode_ropdt(0x40), 0x1004, 1) and rr_check(decode_ropdt(0x40), 0x1008, 1)
    assert rr_member_len(op, 15) == 3           # 16 outputs <- 16 input bytes = 4 DW
    assert rr_member_len(op, 0) == 0            # 1 output  <- 1 input byte -> one whole DW
    assert beats_for(0x1030, 15) == 2
    ins = [bytes([0x38] * 64 + [0] * 192), bytes([0x40] * 64 + [0] * 192)]   # 1.0 and 2.0
    out = read_reduce(op, RNE, 0, 0x1000, 15, ins)
    assert len(out) == 64 and out[:64] == (0x40400000).to_bytes(4, "little") * 16
    out = read_reduce(op, RNE, 0, 0x1020, 3, ins)                            # 4 outputs at byte 32
    assert out[:32] == bytes(32) and out[32:48] == (0x40400000).to_bytes(4, "little") * 4 and out[48:] == bytes(16)


def test_status_table():
    ta, de, mx = STATUS_TARGET_ABORT, 0x3, STATUS_MIXED
    assert reduce_status(STATUS_OKAY, STATUS_OKAY) == STATUS_OKAY
    assert reduce_status(STATUS_OKAY, ta) == ta and reduce_status(ta, STATUS_OKAY) == ta
    assert reduce_status(ta, ta) == ta and reduce_status(ta, de) == mx and reduce_status(mx, STATUS_OKAY) == mx
