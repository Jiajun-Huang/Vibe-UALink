"""Collectives through a switch (CS chapter 6): In-Network Collectives and Block Collectives.

  CollWorld            shared configuration and expectations (IDs, Groups, misbehaving regions)
  CollCompleterDriver  VIP Completer that also answers INC replicas and Block reads / writes
  IncSeq, BcSeq        Collective stimulus per accelerator port, outcomes from ualink.inc (Python model)
  CollChecker          responses, replicas, multicast memory, Block requests, status buffers and outputs
"""
from .checker import CollChecker
from .completer import CollCompleterDriver
from .seq import BcSeq, IncSeq
from .world import AMASK, CollWorld, SWITCH_CMDS

__all__ = ["AMASK", "BcSeq", "CollChecker", "CollCompleterDriver", "CollWorld", "IncSeq", "SWITCH_CMDS"]
