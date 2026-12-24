"""Master key swaps of sec_port and the key they leave behind (CS 8.5.7.1.1).

A swap makes the alternate master key the active one and the old one stale. Until software has written a new key
over it, a stale key must never become active again: a further swap has to stop the traffic of that destination
and report an error. Going back to it repeats derived keys and IVs, since the epoch and the IV counters start
from 0 after every swap.

The model peers record the key and the IV of everything that X (the DUT) protected; no pair may come twice.
Traffic: blk_sec_port.
"""
import cocotb
import pyuvm
from cocotb.triggers import FallingEdge

import blk_sec_port as sp
from ualink.sec.engine import SecCfg, SecPort
from ualink_vip.block import BlockTest

NEW_KEY = bytes(range(160, 192))


async def swaps_done(dut, n):
    for _ in range(100_000):
        await FallingEdge(dut.clk)
        if dut.st_swaps.value.is_resolvable and int(dut.st_swaps.value) == n:
            return
    raise AssertionError(f"key swap {n} did not finish")


async def two_swaps(dut, new_key: bool):
    seen, repeated, peers = set(), [], []
    gcm, enable = SecPort._gcm, SecPort.enable

    def spy_gcm(self, key, iv, aad, data, encrypt, *a, **kw):
        if not encrypt:
            if (key, iv) in seen:
                repeated.append(iv.hex())
            seen.add((key, iv))
        return gcm(self, key, iv, aad, data, encrypt, *a, **kw)

    def spy_enable(self, *a):
        peers.append(self)
        return enable(self, *a)

    SecPort._gcm, SecPort.enable = spy_gcm, spy_enable
    try:
        traffic = cocotb.start_soon(sp.run(dut, SecCfg(enc=True, auth=True, threshold=7), n=5000, swap_at=60))
        await swaps_done(dut, 1)
        while any(p.stats["swaps"] != 1 for p in peers):
            await FallingEdge(dut.clk)
        for _ in range(500):
            await FallingEdge(dut.clk)
        assert not repeated, f"key and IV used twice after one swap: {repeated[:4]}"
        if new_key:                          # software replaces the stale key 0 at both ends
            v = int(dut.cfg_master.value)
            dut.cfg_master.value = v >> 256 << 256 | int.from_bytes(NEW_KEY, "big")
            for p in peers:
                p.master = [NEW_KEY, p.master[1]]
        await FallingEdge(dut.clk)
        dut.swap_req.value = 1
        await FallingEdge(dut.clk)
        dut.swap_req.value = 0
        if new_key:
            await swaps_done(dut, 2)
        before = len(seen)
        for _ in range(5000):
            await FallingEdge(dut.clk)
        dut._log.info("%d transactions protected by X, %d after the second swap; key and IV repeated: %d",
                      len(seen) + len(repeated), len(seen) + len(repeated) - before, len(repeated))
        assert not repeated, f"SEC-STALE-1: stale master key used again, {len(repeated)} IVs repeated: {repeated[:3]}"
        assert not new_key or len(seen) > before + 50, "no traffic after a swap to a new key"
        traffic.cancel()
    finally:
        SecPort._gcm, SecPort.enable = gcm, enable


@pyuvm.test()
class SwapToNewKeyTest(BlockTest):
    BODY = staticmethod(lambda dut: two_swaps(dut, True))


@pyuvm.test()
class SwapToStaleKeyTest(BlockTest):
    BODY = staticmethod(lambda dut: two_swaps(dut, False))
