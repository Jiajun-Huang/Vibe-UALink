"""Shared system-test helpers: DL event / enable tracking and pyuvm factory teardown."""
from __future__ import annotations

from pyuvm import uvm_factory


def clear_factory_overrides():
    """Remove all type and instance overrides from the global pyuvm factory between tests in one sim."""
    f = uvm_factory()
    if hasattr(f, "type_overrides"):
        f.type_overrides.clear()
    if hasattr(f, "inst_overrides"):
        f.inst_overrides.clear()


def step_dl_port(ev_vec, ls, fw_wait, ev_acc, idx, port, delay_bias=0, extra_idle=False):
    """Accumulate 8 DL event bits for one port and step its DL-enable firmware counter.

    Returns (fw_enable_bit, new_fw_wait).
    """
    e = (ev_vec >> (8 * port)) & 0xFF
    for i in range(8):
        ev_acc[i] += (e >> i) & 1
    if ls == 1 or extra_idle:
        fw_wait += 1
        if fw_wait == 20 + 3 * port + delay_bias:
            return 1, fw_wait
        return 0, fw_wait
    return 0, 0
