"""Shared simulator options for the pytest runners.

WAVES=1 records an FST waveform (Verilator --trace-fst, structs kept as structs) into
build/<test>/dump.fst; open it with `make waves T=<test>` (Surfer). The cocotb runner reads WAVES
itself to turn tracing on; this only picks the format.
"""
import os

SIM = os.environ.get("SIM", "verilator")
WAVES = os.environ.get("WAVES", "0") not in ("", "0")


def wave_args():
    """Extra Verilator build arguments for FST waveforms (empty unless WAVES=1)."""
    if WAVES and SIM == "verilator":
        return ["--trace-fst", "--trace-structs"]
    return []
