"""Block-level tests: one RTL block against its Python model (dv/model), as pyuvm tests.

A block test's body is a coroutine body(dut) or body(dut, chk). It runs in run_phase under an objection.
Anything it raises, and any rule violation in chk (a Checker), fails the test in check_phase, like the
violations the agents' checkers collect.
"""
from __future__ import annotations

import inspect

import cocotb
from pyuvm import uvm_test

from .checks import Checker


class BlockTest(uvm_test):
    BODY = None                       # staticmethod(async def body(dut[, chk]))

    def build_phase(self):
        self.chk = Checker(self.logger, "block")
        self.exc = None

    async def run_phase(self):
        self.raise_objection()
        try:
            body = type(self).BODY
            n = len(inspect.signature(body).parameters)
            await (body(cocotb.top, self.chk) if n > 1 else body(cocotb.top))
        except Exception as e:        # noqa: BLE001  (re-raised in check_phase)
            self.exc = e
        finally:
            self.drop_objection()

    def check_phase(self):
        if self.exc is not None:
            raise self.exc
        assert not self.chk.errors, f"{len(self.chk.errors)} errors, first: {self.chk.errors[0]}"
