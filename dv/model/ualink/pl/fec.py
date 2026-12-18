"""RS(544, 514) "KP4" FEC over GF(2^10) (DL/PL 3.4.2.4 / 3.4.3.3 -> IEEE 802.3 91.5.2.7, 91.5.3.3).

Field: GF(2^10) with p(x) = x^10 + x^3 + 1, alpha = x (0x002). Generator g(x) = prod_{j=0}^{29} (x - alpha^j).
Codeword symbols c[0..543] in transmit order, c(x) = sum c[i] x^(543 - i): message symbols first (514),
then the 30 parity symbols, parity = m(x) x^30 mod g(x). Corrects up to t = 15 symbol errors.

Decoder: syndromes S_j = r(alpha^j), j = 0..29; inversionless Berlekamp-Massey; Chien search over the 544
positions; Forney with first consecutive root alpha^0: e = X * Omega(X^-1) / Lambda'(X^-1). A codeword is
uncorrectable when the locator degree exceeds 15 or the number of roots found differs from it.
"""
from __future__ import annotations

M, N, K = 10, 544, 514
NPAR = N - K                    # 30
T = NPAR // 2                   # 15
POLY = 0x409                    # x^10 + x^3 + 1
Q = 1 << M

EXP = [0] * (2 * Q)
LOG = [0] * Q
_x = 1
for _i in range(Q - 1):
    EXP[_i] = _x
    LOG[_x] = _i
    _x <<= 1
    if _x & Q:
        _x ^= POLY
for _i in range(Q - 1, 2 * Q):
    EXP[_i] = EXP[_i - (Q - 1)]


def mul(a, b):
    return 0 if a == 0 or b == 0 else EXP[LOG[a] + LOG[b]]


def inv(a):
    assert a
    return EXP[(Q - 1) - LOG[a]]


def pw(j):
    """alpha^j for any integer j."""
    return EXP[j % (Q - 1)]


def _gen():
    g = [1]                                     # coefficients, g[0] = highest degree
    for j in range(NPAR):
        r = pw(j)
        ng = g + [0]
        for i in range(1, len(ng)):
            ng[i] ^= mul(g[i - 1], r)
        g = ng
    return g


GEN = _gen()                                    # 31 coefficients, GEN[0] = 1 (x^30)


def encode(msg):
    """514 message symbols -> 544-symbol codeword (systematic)."""
    assert len(msg) == K
    rem = [0] * NPAR                            # rem[0] = coefficient of x^29
    for s in msg:
        fb = s ^ rem[0]
        rem = rem[1:] + [0]
        if fb:
            for i in range(NPAR):
                rem[i] ^= mul(fb, GEN[i + 1])
    return list(msg) + rem


def syndromes(r):
    out = []
    for j in range(NPAR):
        a, s = pw(j), 0
        for c in r:
            s = mul(s, a) ^ c
        out.append(s)
    return out


def berlekamp_massey(S):
    """Inversionless Berlekamp-Massey (as the RTL). Returns (Lambda coefficients low -> high, L)."""
    lam = [1] + [0] * NPAR
    B = [1] + [0] * NPAR
    gamma, L = 1, 0
    for r in range(NPAR):
        d = 0
        for i in range(0, min(L, r) + 1):
            d ^= mul(lam[i], S[r - i])
        xB = [0] + B[:-1]
        new = [mul(gamma, lam[i]) ^ mul(d, xB[i]) for i in range(NPAR + 1)]
        if d != 0 and 2 * L <= r:
            B, L, gamma = lam, r + 1 - L, d
        else:
            B = xB
        lam = new
    return lam, L


def poly_eval(p, x):
    """p low->high at x."""
    y = 0
    for c in reversed(p):
        y = mul(y, x) ^ c
    return y


def decode(r):
    """544 received symbols -> (corrected codeword, n_errors) or (r, None) if uncorrectable."""
    assert len(r) == N
    S = syndromes(r)
    if not any(S):
        return list(r), 0
    lam, L = berlekamp_massey(S)
    lam = lam[:T + 1] if L <= T else lam
    if L > T or any(lam[T + 1:]):
        return list(r), None
    # error evaluator Omega = S(x) Lambda(x) mod x^30, S(x) = sum S_j x^j
    om = [0] * NPAR
    for i in range(NPAR):
        for k in range(min(i, T) + 1):
            om[i] ^= mul(S[i - k], lam[k])
    dlam = [lam[i] if i % 2 == 1 else 0 for i in range(1, len(lam))]   # formal derivative, low->high
    out, n = list(r), 0
    for i in range(N):
        X = pw(N - 1 - i)                      # error locator of position i
        xi = inv(X)
        if poly_eval(lam, xi) == 0:
            n += 1
            # Forney, first consecutive root alpha^b with b = 0: e = X^(1-b) Omega(X^-1) / Lambda'(X^-1)
            e = mul(X, mul(poly_eval(om, xi), inv(poly_eval(dlam, xi))))
            out[i] ^= e
    if n != L:
        return list(r), None
    return out, n


# bits <-> symbols: symbol i = codeword bits [10i + 9 : 10i], bit 10i first in time (pcs_notes P3)
def bits_to_syms(v, n):
    return [(v >> (10 * i)) & 0x3FF for i in range(n)]


def syms_to_bits(s):
    v = 0
    for i, c in enumerate(s):
        v |= c << (10 * i)
    return v
