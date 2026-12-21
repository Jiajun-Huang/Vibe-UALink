"""Deterministic 64-byte line memory model shared by UPLI drivers, scoreboards, and collective checkers."""
from __future__ import annotations

import random


def init_line(key, addr):
    """Contents of a memory line nobody has written: deterministic per (memory, address)."""
    return random.Random(hash((key, addr)) & 0xFFFFFFFF).getrandbits(512)


def be_mask(be):
    """64-bit ByteEnable -> 512-bit bit mask."""
    m = 0
    for i in range(64):
        if (be >> i) & 1:
            m |= 0xFF << (8 * i)
    return m


class Memory:
    """64 B lines, plus the poisoned bytes of each line (written with OrigDataError)."""

    def __init__(self, key):
        self.key, self.lines, self.poison = key, {}, {}

    def read(self, addr):
        return self.lines.get(addr, init_line(self.key, addr))

    def write(self, addr, data, be, poisoned=False):
        m = be_mask(be)
        if poisoned:
            self.poison[addr] = self.poison.get(addr, 0) | m
            return
        self.lines[addr] = (self.read(addr) & ~m) | (data & m)
        if addr in self.poison:
            self.poison[addr] &= ~m

    def poisoned(self, addr, lanes):
        return bool(self.poison.get(addr, 0) & be_mask(lanes))
