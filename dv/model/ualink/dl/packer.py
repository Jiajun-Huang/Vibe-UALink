"""DL flit packing and unpacking (DL spec 2.3.3 - 2.3.5).

The packer follows the Figure 2-5 flow chart one segment at a time. Each segment takes two packer
ticks (half segments): tick 2s may start TL Flit[0], tick 2s+1 may start TL Flit[1]. Whether a TL flit
is "available on this clock tick" is given by `avail(tick)`; by default every queued flit is available.

The unpacker is an independent decoder that also checks the packing rules: start positions, zero
fill of unallocated sectors, carry-over and the TL Flit[1]-only rule (dl_notes D2).
"""
from __future__ import annotations

from collections import deque
from typing import Callable

from .._gen import DL_SECTORS, DL_SEGMENTS
from .flit import DlRuleError, SegHdr, sectors_to_tl, tl_to_sectors

TL_SECTORS = 16


class DlPacker:
    """Packs queued TL flits (value, msg bits) and DL message DWords into the payload of DL flits."""

    def __init__(self) -> None:
        self.carry: list[int] = []      # sectors of a TL flit still to be placed

    def pending(self, tl_q: deque, msgs: deque) -> bool:
        return bool(self.carry or tl_q or msgs)

    def build(self, tl_q: deque, msgs: deque,
              avail: Callable[[int], int] | None = None) -> tuple[list[int], list[int], int]:
        """Pack one DL flit. Pops what it uses from tl_q / msgs.
        avail(tick) = how many flits from the head of tl_q (as it was at the call) exist at that tick.
        Returns (segment headers, 157 sectors, number of TL flits started)."""
        sec = [0] * DL_SECTORS
        shs: list[int] = []
        taken = 0

        def visible(tick: int) -> bool:
            n = avail(tick) if avail else taken + len(tl_q)
            return n - taken > 0 and bool(tl_q)

        def place(pos: int, end: int) -> int:
            nonlocal taken
            v, m = tl_q.popleft()
            taken += 1
            s = tl_to_sectors(v)
            k = min(TL_SECTORS, end - pos)
            sec[pos:pos + k] = s[:k]
            self.carry = s[k:]
            return m

        for i, (b, n, mid) in enumerate(DL_SEGMENTS):
            end, pos = b + n, b
            alt = f0 = f1 = False
            m0 = m1 = 0
            if msgs:                                      # 2: DL alternative sector first
                sec[pos] = msgs.popleft()
                alt, pos = True, pos + 1
            if self.carry:                                # 3: carry-over in sector order
                k = min(len(self.carry), end - pos)
                sec[pos:pos + k] = self.carry[:k]
                self.carry = self.carry[k:]
                pos += k
            first_half_full = pos >= mid
            if not self.carry and pos < end and visible(2 * i):   # 4: TL Flit[0] on the first tick
                m0, f0 = place(pos, end), True
                pos = min(pos + TL_SECTORS, end)
            elif pos < mid:                               # 4: else zero fill to the end of the half
                pos = mid
            if not self.carry and pos < end and visible(2 * i + 1):   # 6, 7: TL Flit[1] on the second tick
                m = place(pos, end)
                pos = min(pos + TL_SECTORS, end)
                if not f0 and first_half_full:            # special case: designated TL Flit[0]
                    m0, f0 = m, True
                else:
                    m1, f1 = m, True
            shs.append(SegHdr(alt, f0, m0, f1, m1).pack())
        return shs, sec, taken


class DlUnpacker:
    """Rebuilds TL flits and DL messages from accepted payload flits, in order, checking 2.3.4."""

    def __init__(self) -> None:
        self.part: list[int] = []
        self.part_m = 0

    def unpack(self, shs: list[int], sec: list[int]) -> tuple[list[tuple[int, int]], list[int]]:
        out: list[tuple[int, int]] = []
        msgs: list[int] = []
        for i, (b, n, mid) in enumerate(DL_SEGMENTS):
            end, pos = b + n, b
            h = SegHdr.unpack(shs[i])
            used = [False] * DL_SECTORS

            def take(start: int) -> int:
                k = min(TL_SECTORS - len(self.part), end - start)
                self.part += sec[start:start + k]
                for j in range(start, start + k):
                    used[j] = True
                if len(self.part) == TL_SECTORS:
                    out.append((sectors_to_tl(self.part), self.part_m))
                    self.part = []
                return start + k

            if h.alt:
                msgs.append(sec[pos])
                used[pos] = True
                pos += 1
            if self.part:
                pos = take(pos)
            first_half_full = pos >= mid
            if h.flit0:
                if self.part or pos >= end:
                    raise DlRuleError(f"segment {i}: TL Flit[0] starts with no unallocated sector")
                self.part_m = h.msg0
                pos = take(pos)
            if h.flit1:
                if not h.flit0:
                    if first_half_full:
                        raise DlRuleError(f"segment {i}: TL Flit[1] without Flit[0] after a full first half")
                    pos = mid
                if self.part or pos >= end:
                    raise DlRuleError(f"segment {i}: TL Flit[1] starts with no unallocated sector")
                self.part_m = h.msg1
                pos = take(pos)
            for j in range(b, end):
                if not used[j] and sec[j]:
                    raise DlRuleError(f"segment {i}: unallocated sector {j} is not zero")
        return out, msgs
