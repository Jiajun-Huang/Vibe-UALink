"""Tests that show an open bug: they stay on main, marked with the issue, until the fix lands.

@known_failure(15, r"TL-RXERR-1") is a strict pytest xfail for issue #15. Only the known failure counts:
  - every failing test of the simulation must have a message that matches the pattern;
  - a build error, a simulator crash or any other failure still fails the pytest case;
  - when the bug is fixed the case passes, which strict reports as a failure until the marker is removed.

Use one bug per pytest case. The fix PR removes the marker and leaves the test as it is.
"""
from __future__ import annotations

import functools
import re

import pytest

from .sim import SimFailure


def known_failure(issue: int, match: str):
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kw):
            try:
                fn(*args, **kw)
            except SimFailure as e:
                other = [f"{name}: {msg}" for name, msg in e.failures if not re.search(match, msg)]
                if other:
                    raise AssertionError(f"not the known failure of #{issue}: {other}") from e
                raise
        return pytest.mark.xfail(raises=SimFailure, strict=True, reason=f"#{issue}")(wrapper)
    return deco
