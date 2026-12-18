"""INC reductions (CS Table 2-5, 6.2, 6.5, Table 6-1) and the ReadReduce data layout.

ReduceOp/DataType decode -> Op; reduce_elems() folds one element position over the Ranks in a fixed
order (the order the switch uses, ascending Accelerator ID); read_reduce() builds the Read Response data of
a ReadReduce from the Ranks' read data; reduce_status() is Table 6-1.
"""
from __future__ import annotations

from dataclasses import dataclass

from .fp import BF16, E4M3, E5M2, FP16, FP32, FP64, RNA, RNE, RD, RU, RZ, SR, Fmt, convert, minmax

INT_SIZES = (1, 1, 2, 2, 4, 4, 8, 8)          # U8 S8 U16 S16 U32 S32 U64 S64
ROUND_MODES = (RNE, RNA, RZ, RU, RD, SR)
STATUS_OKAY, STATUS_TARGET_ABORT, STATUS_MIXED = 0x0, 0x2, 0xE


@dataclass(frozen=True)
class Op:
    code: int
    kind: str          # imin imax iadd and or xor fadd fminmax
    isz: int           # input element bytes
    osz: int           # output element bytes
    signed: bool = False
    fin: Fmt | None = None
    fmid: Fmt | None = None
    fout: Fmt | None = None
    mm: str = ""       # min/max family (fp.minmax kind)
    is_max: bool = False


def _fadd(code, fin, fmid, fout):
    return Op(code, "fadd", fin.width // 8, fout.width // 8, fin=fin, fmid=fmid, fout=fout)


def _fmm(code, f, mm, is_max):
    return Op(code, "fminmax", f.width // 8, f.width // 8, fin=f, fmid=f, fout=f, mm=mm, is_max=is_max)


def decode_ropdt(code: int) -> Op | None:
    """ReduceOp/DataType[6:0] (Table 2-5) -> Op, None if reserved / vendor defined."""
    if code < 0x08:
        return Op(code, "imin", INT_SIZES[code], INT_SIZES[code], signed=bool(code & 1))
    if code < 0x10:
        c = code - 0x08
        return Op(code, "imax", INT_SIZES[c], INT_SIZES[c], signed=bool(c & 1))
    if code < 0x14:
        sz = 1 << (code - 0x10)
        return Op(code, "iadd", sz, sz)
    if code <= 0x16:
        return Op(code, ("and", "or", "xor")[code - 0x14], 1, 1)     # bitwise: any data type, bytewise
    four = (FP64, FP32, FP16, BF16)
    if 0x40 <= code <= 0x43:
        f = four[code - 0x40]
        return _fadd(code, f, f, f)
    mixed = {0x44: (FP16, FP32, FP16), 0x45: (BF16, FP32, BF16),
             0x46: (E5M2, FP16, E5M2), 0x47: (E5M2, BF16, E5M2), 0x48: (E5M2, FP32, E5M2),
             0x49: (E4M3, FP16, E4M3), 0x4A: (E4M3, BF16, E4M3), 0x4B: (E4M3, FP32, E4M3),
             0x4C: (E5M2, FP16, FP16), 0x4D: (E5M2, BF16, BF16), 0x4E: (E5M2, FP32, FP32),
             0x4F: (E4M3, FP16, FP16), 0x50: (E4M3, BF16, BF16), 0x51: (E4M3, FP32, FP32),
             0x52: (FP16, FP32, FP32), 0x53: (BF16, FP32, FP32)}
    if code in mixed:
        return _fadd(code, *mixed[code])
    fams = {0x54: ("num2008", True), 0x58: ("num2008", False), 0x5C: ("ieee2019", True),
            0x60: ("ieee2019", False), 0x64: ("number2019", True), 0x68: ("number2019", False)}
    for base, (mm, is_max) in fams.items():
        if base <= code < base + 4:
            return _fmm(code, four[code - base], mm, is_max)
    fp8 = {0x6C: (E5M2, "fp8", True), 0x6D: (E5M2, "fp8", False), 0x6E: (E4M3, "fp8", True),
           0x6F: (E4M3, "fp8", False), 0x70: (E5M2, "fp8num", True), 0x71: (E5M2, "fp8num", False),
           0x72: (E4M3, "fp8num", True), 0x73: (E4M3, "fp8num", False)}     # see inc_notes I2
    if code in fp8:
        f, mm, is_max = fp8[code]
        return _fmm(code, f, mm, is_max)
    return None


def legal(code: int, rmode: int) -> bool:
    """A ReadReduce's ReduceOp/DataType and RoundMode are legal (else TARGET ABORT, 6.2.1)."""
    op = decode_ropdt(code)
    if op is None:
        return False
    if op.kind == "fadd":
        return rmode in ROUND_MODES
    return rmode == 0                                  # reserved (b'000') for any other reduction


def rand8(seed: int, elem: int, step: int) -> int:
    """Stochastic-rounding random value for rounding step `step` of element `elem` (inc_notes I4)."""
    key = ((seed & 0xFF) << 16) | ((elem & 0xFF) << 8) | (step & 0xFF)
    return ((key * 0x9E3779B1) & 0xFFFFFFFF) >> 24


STEP_FINAL = 0xFF


def reduce_elems(op: Op, xs, rmode=RNE, seed=0, elem=0, rnd=None):
    """Fold the input elements xs (Ranks in reduction order) -> output element. rnd(step) gives the
    stochastic-rounding value of a rounding step (default rand8(seed, elem, step); Block Collectives: B9)."""
    if rnd is None:
        def rnd(step):
            return rand8(seed, elem, step)
    n = 8 * op.isz
    mask = (1 << n) - 1
    if op.kind in ("and", "or", "xor"):
        acc = xs[0]
        for x in xs[1:]:
            acc = acc & x if op.kind == "and" else acc | x if op.kind == "or" else acc ^ x
        return acc
    if op.kind == "iadd":
        return sum(xs) & mask
    if op.kind in ("imin", "imax"):
        def val(x):
            return x - (1 << n) if op.signed and x >> (n - 1) else x
        acc = xs[0]
        for x in xs[1:]:
            if (val(x) > val(acc)) if op.kind == "imax" else (val(x) < val(acc)):
                acc = x
        return acc
    if op.kind == "fminmax":
        acc = xs[0]
        for x in xs[1:]:
            acc = minmax(op.fin, op.mm, op.is_max, acc, x)
        return acc
    # fadd: up-convert to the intermediate format (exact), add there, convert to the output format
    m = op.fmid
    acc = convert(xs[0], op.fin, m, RNE)
    for i, x in enumerate(xs[1:], start=1):
        acc = m.add(acc, convert(x, op.fin, m, RNE), rmode, rnd(i))
    if op.fout is m:
        return acc
    return convert(acc, m, op.fout, rmode, rnd(STEP_FINAL))


# -------------------------------------------------------------------- ReadReduce layout (inc_notes I3)
def rr_check(op: Op | None, addr: int, len_dw: int) -> bool:
    """Requester's ReqAddr / ReqLen describe an aligned, whole number of output elements in one 256-byte
    block (6.2.1, Table 2-9 text)."""
    if op is None:
        return False
    ob = 4 * (len_dw + 1)
    return addr % max(4, op.osz) == 0 and ob % op.osz == 0 and (addr % 256) + ob <= 256


def rr_member_len(op: Op, len_dw: int) -> int:
    """ReqLen of the replicated ReadReduce (2.7.4.5): input elements only, whole doublewords."""
    n = 4 * (len_dw + 1) // op.osz
    return -(-(n * op.isz) // 4) - 1


def beats_for(addr: int, len_dw: int) -> int:
    return -(-((addr % 64) + 4 * (len_dw + 1)) // 64)


def read_reduce(op: Op, rmode: int, seed: int, addr: int, len_dw: int, inputs):
    """inputs: the Ranks' read data in reduction order, each a bytes-like of the response beats
    (beat b = bytes 64b..64b+63, the line holding addr first). -> output bytes (all response beats);
    bytes outside the requested range are zero."""
    rel = addr % 64
    nb = beats_for(addr, len_dw)
    out = bytearray(64 * nb)
    n = 4 * (len_dw + 1) // op.osz
    for i in range(n):
        xs = [int.from_bytes(d[rel + i * op.isz: rel + (i + 1) * op.isz], "little") for d in inputs]
        y = reduce_elems(op, xs, rmode, seed, i)
        out[rel + i * op.osz: rel + (i + 1) * op.osz] = y.to_bytes(op.osz, "little")
    return bytes(out)


def read_reduce_errors(op: Op, addr: int, len_dw: int, in_errs):
    """RdRspDataError of the reduced response (6.2.2, I3): output beat of element i is marked when any Rank
    marked the beat holding input element i. in_errs: per Rank, a set of marked beat numbers."""
    rel = addr % 64
    out = set()
    for i in range(4 * (len_dw + 1) // op.osz):
        if any((rel + i * op.isz) // 64 in e for e in in_errs):
            out.add((rel + i * op.osz) // 64)
    return out


def reduce_status(a: int, b: int) -> int:
    """Table 6-1."""
    if a == STATUS_OKAY:
        return b
    if b == STATUS_OKAY or a == b:
        return a
    return STATUS_MIXED
