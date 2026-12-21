"""Glue between the RTL 64B/66B words (8 blocks of {sh[1:0], payload[63:0]}, block m in bits [66m+65:66m])
and the Python RS / PCS models."""
from ualink.pl.rs import SH_DATA

M64 = (1 << 64) - 1


def unpack_word(v, n=8):
    out = []
    for m in range(n):
        b = (v >> (66 * m)) & ((1 << 66) - 1)
        out.append((b >> 64, b & M64))
    return out


def pack_word(blks):
    v = 0
    for m, (sh, p) in enumerate(blks):
        v |= ((sh << 64) | p) << (66 * m)
    return v


def is_data(blks):
    return all(sh == SH_DATA for sh, _ in blks)
