"""Analysis subscriber adapter that forwards every received transaction to a callback."""
from __future__ import annotations

from pyuvm import uvm_subscriber


class Tap(uvm_subscriber):
    def __init__(self, name, parent, fn):
        super().__init__(name, parent)
        self.fn = fn

    def write(self, t):
        self.fn(t)
