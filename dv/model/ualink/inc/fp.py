"""Floating-point formats of the INC reductions, with exact arithmetic.

Every operation computes the exact result with Python integers and rounds once to the target format
(IEEE 754 semantics: subnormals, overflow after rounding, signed zeros). Formats: FP64, FP32, FP16, BF16
and the OCP 8-bit formats E5M2 (IEEE-like, with infinities) and E4M3 (no infinities, NaN = S.1111.111).

Rounding modes (Table 2-6): RNE, RNA, RZ, RU, RD and SR (stochastic, implementation defined here): with
the 8-bit random value r, round away from zero iff floor(dropped fraction * 256) + r >= 256.
"""
from __future__ import annotations

from dataclasses import dataclass

RNE, RNA, RZ, RU, RD, SR = 0, 1, 2, 3, 4, 7


@dataclass(frozen=True)
class Fmt:
    name: str
    ebits: int
    mbits: int
    has_inf: bool = True          # False: E4M3 (no infinities, single NaN encoding per sign)

    @property
    def width(self):
        return 1 + self.ebits + self.mbits

    @property
    def bias(self):
        return (1 << (self.ebits - 1)) - 1

    @property
    def p(self):                  # precision incl. the hidden bit
        return self.mbits + 1

    @property
    def emin(self):               # exponent of the smallest normal
        return 1 - self.bias

    @property
    def emax(self):               # exponent of the largest finite value
        top = (1 << self.ebits) - 1
        return (top - 1 if self.has_inf else top) - self.bias

    @property
    def max_sig(self):            # significand (with hidden bit) of the largest finite value
        full = (1 << self.p) - 1
        return full if self.has_inf else full - 1      # E4M3: 1.110 at the top exponent

    def qnan(self, sign=0):
        """Default NaN."""
        top = (1 << self.ebits) - 1
        if not self.has_inf:
            return (sign << (self.width - 1)) | (top << self.mbits) | ((1 << self.mbits) - 1)
        return (sign << (self.width - 1)) | (top << self.mbits) | (1 << (self.mbits - 1))

    def inf(self, sign):
        assert self.has_inf
        return (sign << (self.width - 1)) | (((1 << self.ebits) - 1) << self.mbits)

    def max_finite(self, sign):
        return self.pack(sign, self.max_sig, self.emax - (self.p - 1))

    # ---------------------------------------------------------------- classification
    def fields(self, x):
        return x >> (self.width - 1), (x >> self.mbits) & ((1 << self.ebits) - 1), x & ((1 << self.mbits) - 1)

    def is_nan(self, x):
        s, e, m = self.fields(x)
        top = (1 << self.ebits) - 1
        if not self.has_inf:
            return e == top and m == (1 << self.mbits) - 1
        return e == top and m != 0

    def is_inf(self, x):
        s, e, m = self.fields(x)
        return self.has_inf and e == (1 << self.ebits) - 1 and m == 0

    def is_snan(self, x):
        return self.has_inf and self.is_nan(x) and not (x >> (self.mbits - 1)) & 1

    def quiet(self, x):
        if self.has_inf and self.is_nan(x):
            return x | (1 << (self.mbits - 1))
        return x

    def decode(self, x):
        """Finite x -> (sign, M, E) with value (-1)^sign * M * 2^E."""
        s, e, m = self.fields(x)
        if e == 0:
            return s, m, self.emin - self.mbits
        return s, m | (1 << self.mbits), e - self.bias - self.mbits

    def pack(self, s, M, E):
        """Exact value with p-bit M at LSB exponent E (normal or subnormal) -> bits."""
        if M < (1 << self.mbits):                     # subnormal (or zero)
            assert M == 0 or E == self.emin - self.mbits
            return (s << (self.width - 1)) | M
        e = E + self.mbits + self.bias
        return (s << (self.width - 1)) | (e << self.mbits) | (M - (1 << self.mbits))

    # ---------------------------------------------------------------- rounding
    def round(self, s, M, E, mode, r=0):
        """Round the exact value (-1)^s * M * 2^E (M > 0) to this format."""
        assert M > 0
        k = M.bit_length() - 1
        e = E + k                                      # value in [2^e, 2^(e+1))
        q = max(e, self.emin) - self.mbits             # LSB exponent of the result
        sh = q - E
        if sh <= 0:
            Mq, up = M << -sh, False
        else:
            Mq, rem = M >> sh, M & ((1 << sh) - 1)
            half = 1 << (sh - 1)
            if mode == RNE:
                up = rem > half or (rem == half and Mq & 1)
            elif mode == RNA:
                up = rem >= half
            elif mode == RZ:
                up = False
            elif mode == RU:
                up = rem != 0 and s == 0
            elif mode == RD:
                up = rem != 0 and s == 1
            elif mode == SR:
                up = ((rem << 8) >> sh) + r >= 256
            else:
                raise ValueError(mode)
        if up:
            Mq += 1
            if Mq == 1 << self.p:
                Mq >>= 1
                q += 1
        if Mq != 0 and (q + Mq.bit_length() - 1 > self.emax or
                        (q + Mq.bit_length() - 1 == self.emax and Mq > self.max_sig)):
            return self.overflow(s, mode)
        return self.pack(s, Mq, q)

    def overflow(self, s, mode):
        to_inf = mode in (RNE, RNA, SR) or (mode == RU and s == 0) or (mode == RD and s == 1)
        if to_inf:
            return self.inf(s) if self.has_inf else self.qnan(s)
        return self.max_finite(s)

    # ---------------------------------------------------------------- operations
    def zero(self, s):
        return s << (self.width - 1)

    def is_zero(self, x):
        return x & ((1 << (self.width - 1)) - 1) == 0

    def add(self, a, b, mode, r=0):
        """a + b rounded to this format (both operands in this format)."""
        if self.is_nan(a):
            return self.quiet(a)
        if self.is_nan(b):
            return self.quiet(b)
        if self.is_inf(a) or self.is_inf(b):
            if self.is_inf(a) and self.is_inf(b) and a != b:
                return self.qnan()
            return a if self.is_inf(a) else b
        sa, ma, ea = self.decode(a)
        sb, mb, eb = self.decode(b)
        e = min(ea, eb)
        va = (-1) ** sa * (ma << (ea - e))
        vb = (-1) ** sb * (mb << (eb - e))
        v = va + vb
        if v == 0:
            if self.is_zero(a) and self.is_zero(b) and sa == sb:
                return self.zero(sa)
            return self.zero(1 if mode == RD else 0)
        return self.round(int(v < 0), abs(v), e, mode, r)


def convert(x, src: Fmt, dst: Fmt, mode, r=0):
    """x in src -> dst (exact when dst holds it, else rounded)."""
    if src.is_nan(x):
        s = x >> (src.width - 1)
        if not dst.has_inf:
            return dst.qnan(s)
        if not src.has_inf:
            return dst.qnan(s)
        pay = x & ((1 << src.mbits) - 1)
        pay = pay << (dst.mbits - src.mbits) if dst.mbits >= src.mbits else pay >> (src.mbits - dst.mbits)
        top = (1 << dst.ebits) - 1
        return (s << (dst.width - 1)) | (top << dst.mbits) | pay | (1 << (dst.mbits - 1))
    if src.is_inf(x):
        s = x >> (src.width - 1)
        return dst.inf(s) if dst.has_inf else dst.qnan(s)
    if src.is_zero(x):
        return dst.zero(x >> (src.width - 1))
    s, M, E = src.decode(x)
    return dst.round(s, M, E, mode, r)


FP64 = Fmt("FP64", 11, 52)
FP32 = Fmt("FP32", 8, 23)
FP16 = Fmt("FP16", 5, 10)
BF16 = Fmt("BF16", 8, 7)
E5M2 = Fmt("E5M2", 5, 2)
E4M3 = Fmt("E4M3", 4, 3, has_inf=False)
FORMATS = {f.name: f for f in (FP64, FP32, FP16, BF16, E5M2, E4M3)}


# -------------------------------------------------------------------- min / max (Tables 2-3, 2-4)
def _less(f: Fmt, a, b):
    """a < b for non-NaN a, b, with -0 < +0."""
    sa, sb = a >> (f.width - 1), b >> (f.width - 1)
    if sa != sb:
        return sa == 1
    return a > b if sa else a < b


def minmax(f: Fmt, kind: str, is_max: bool, a, b):
    """kind: 'num2008' (maxNum/minNum), 'ieee2019' (maximum/minimum), 'number2019'
    (maximumNumber/minimumNumber), 'fp8' (FP8maximum/minimum), 'fp8num' (FP8maximumNumber/minimumNumber).
    When both operands are NaN, or the rule returns a NaN, the first NaN (a before b) is returned, quieted
    for the IEEE formats."""
    na, nb = f.is_nan(a), f.is_nan(b)
    if kind == "num2008":
        if f.is_snan(a) or f.is_snan(b):
            return f.quiet(a if na else b)
        if na and nb:
            return f.quiet(a)
        if na:
            return b
        if nb:
            return a
    elif kind in ("ieee2019", "fp8"):
        if na or nb:
            return f.quiet(a if na else b)
    elif kind in ("number2019", "fp8num"):
        if na and nb:
            return f.quiet(a)
        if na:
            return b
        if nb:
            return a
    else:
        raise ValueError(kind)
    if a == b:
        return a
    lt = _less(f, a, b)
    return (b if lt else a) if is_max else (a if lt else b)
