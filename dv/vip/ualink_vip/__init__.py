"""UALink verification IP (pyuvm on cocotb).

DUT-independent, configurable agents for the UALink interfaces, with protocol checks that name the spec
section they come from (see checks.py and README.md).

  ualink_vip.upli     UPLI agent (CS chapter 2, 4.3): Originator / Completer, active or passive
  ualink_vip.tlflit   TL <-> DL 64 B flit checker and stimulus helpers (CS chapter 5)
  ualink_vip.env      scoreboard, ordering checker, Tap, and UpliEnv
  ualink_vip.seq_lib  sequences
"""
from .cfg import UpliCfg
from .checks import RULES

__all__ = ["UpliCfg", "RULES"]
