"""Random UPLI-level stimulus for TL block tests, plus cocotb stream drivers and monitors.

Transactions are UPLI payloads (generated BitStructs); ualink.tl.upli maps them to TL items.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from cocotb.triggers import FallingEdge

from ualink._gen import REQ_CMD_TO_CMP_CMD, ReqCmd, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.tl.items import cmd_info, has_byte_enables

ALL_BE = (1 << 64) - 1

# commands with their relative weights; VDC codes exercise the generated range decode
REQ_CMDS = [
    (ReqCmd.READ, 6), (ReqCmd.READ_REDUCE, 1), (ReqCmd.BLOCK_READ, 1), (0x09, 1),
    (ReqCmd.WRITE, 4), (ReqCmd.WRITE_FULL, 4), (ReqCmd.WRITE_MULTICAST, 1), (ReqCmd.BLOCK_WRITE_FULL, 1),
    (ReqCmd.UPLI_WRITE_MSG, 1), (0x2D, 1),
    (ReqCmd.ATOMIC_R, 2), (ReqCmd.ATOMIC_NR, 2), (0x3E, 1),
]


@dataclass
class Req:
    hdr: UpliReq
    beats: list[UpliOrigdata] = field(default_factory=list)


def rand_req(rng: random.Random, poison_p: float = 0.05) -> Req:
    cmd = rng.choices([c for c, _ in REQ_CMDS], [w for _, w in REQ_CMDS])[0]
    kind = cmd_info(cmd)[0]
    if kind == "atomic":
        nbeats = 1
    elif kind == "write":
        nbeats = rng.randint(1, 4)
    else:
        nbeats = 0
    chunk0 = rng.randint(0, 4 - max(nbeats, 1))
    addr = (rng.getrandbits(49) << 8) | (chunk0 << 6)
    if kind == "atomic":
        addr |= rng.choice([0, 8, 16, 32])
    numbeats = nbeats - 1 if nbeats else (rng.randint(0, 3) if 0x08 <= cmd <= 0x0F else 0)
    hdr = UpliReq(port_id=0, asi=rng.getrandbits(2), auth_tag=0, src_phys_acc_id=rng.getrandbits(10),
                  dst_phys_acc_id=rng.getrandbits(10), tag=rng.getrandbits(11), num_beats=numbeats, addr=addr,
                  cmd=cmd, len=(16 * nbeats - 1) if kind == "write" else rng.getrandbits(6),
                  attr=rng.getrandbits(8), meta_data=rng.getrandbits(8), vc=rng.getrandbits(2), pool=0)
    be = has_byte_enables(cmd)
    beats = [UpliOrigdata(port_id=0, data=rng.getrandbits(512),
                          byte_en=rng.getrandbits(64) if be else ALL_BE, offset=i, last=int(i == nbeats - 1),
                          error=int(rng.random() < poison_p), vc=hdr.vc, pool=0)
             for i in range(nbeats)]
    for b in beats:          # a poisoned beat carries no data
        if b.error:
            b.data = 0
    return Req(hdr, beats)


def rand_rdrsp(rng: random.Random, poison_p: float = 0.05) -> list[UpliRdrsp]:
    common = dict(port_id=0, auth_tag=0, src_phys_acc_id=rng.getrandbits(10), dst_phys_acc_id=rng.getrandbits(10),
                  tag=rng.getrandbits(11), status=rng.getrandbits(4), rsp_type=rng.choice([0, 2, 3]),
                  vc=rng.getrandbits(2), pool=0)
    if rng.random() < 0.25:                      # single-beat mode: one beat at any offset
        nb, offs, lasts = 0, [rng.randint(0, 3)], [rng.getrandbits(1)]
    else:
        n = rng.randint(1, 4)
        nb, offs, lasts = n - 1, list(range(n)), [int(i == n - 1) for i in range(n)]
    out = []
    for o, last in zip(offs, lasts):
        bad = rng.random() < poison_p
        out.append(UpliRdrsp(num_beats=nb, data=0 if bad else rng.getrandbits(512), offset=o, last=last,
                             data_error=int(bad), **common))
    return out


def rand_wrrsp(rng: random.Random) -> UpliWrrsp:
    return UpliWrrsp(port_id=0, auth_tag=0, src_phys_acc_id=rng.getrandbits(10), dst_phys_acc_id=rng.getrandbits(10),
                     tag=rng.getrandbits(11), status=rng.getrandbits(4), rsp_type=rng.choice([0, 2, 3]),
                     vc=rng.getrandbits(2), pool=0)


# commands with a compressed form (Table 5-33); READ twice to weight it
CMP_CMDS = [ReqCmd.READ] + sorted(REQ_CMD_TO_CMP_CMD)
# accelerator IDs: 5 and 21 share a cache row when the cache has 16 rows
DSTS = [5, 21, 9]
REGIONS = [0x1_0000_0000 + (i << 20) for i in range(6)]   # 6 x 1 MB regions: 4 ways -> evictions


def rand_req_m5(rng: random.Random, poison_p: float = 0.03, cmp_p: float = 0.8) -> Req:
    """Mostly compressible requests (Table 5-32) to a few regions / destinations, else rand_req()."""
    if rng.random() > cmp_p:
        return rand_req(rng, poison_p)
    cmd = rng.choice(CMP_CMDS)
    is_rd = cmd_info(cmd)[0] == "none"
    nb = rng.randint(1, 4)
    chunk0 = rng.randint(0, 4 - nb)
    addr = rng.choice(REGIONS) + 256 * rng.randint(0, 4095) + 64 * chunk0
    hdr = UpliReq(port_id=0, asi=rng.getrandbits(2), auth_tag=0, src_phys_acc_id=rng.getrandbits(10),
                  dst_phys_acc_id=rng.choice(DSTS), tag=rng.getrandbits(11), num_beats=0 if is_rd else nb - 1,
                  addr=addr, cmd=cmd, len=16 * nb - 1, attr=0xFF if is_rd else 0x00,
                  meta_data=rng.getrandbits(3), vc=rng.getrandbits(2), pool=0)
    be = has_byte_enables(cmd)
    beats = [] if is_rd else [
        UpliOrigdata(port_id=0, data=rng.getrandbits(512), byte_en=rng.getrandbits(64) if be else ALL_BE,
                     offset=i, last=int(i == nb - 1), error=int(rng.random() < poison_p), vc=hdr.vc, pool=0)
        for i in range(nb)]
    for b in beats:
        if b.error:
            b.data = 0
    return Req(hdr, beats)


def rand_rsp_m5(rng: random.Random, okay_p: float = 0.7, poison_p: float = 0.03):
    """("rd", [UpliRdrsp]) or ("wr", UpliWrrsp), mostly with OKAY status (compressible)."""
    if rng.random() < 0.5:
        beats = rand_rdrsp(rng, poison_p)
        if rng.random() < okay_p:
            for b in beats:
                b.status = 0
        return "rd", beats
    w = rand_wrrsp(rng)
    if rng.random() < okay_p:
        w.status = 0
    return "wr", w


# ----------------------------------------------------------------------------- cocotb helpers
async def drive_stream(clk, valid, ready, data, items: list[int], rng: random.Random | None = None,
                       gap_p: float = 0.0, sent: list | None = None) -> None:
    """valid/ready source. Drives on the falling edge; `ready` never depends on `valid` here."""
    i = 0
    while i < len(items):
        await FallingEdge(clk)
        if rng is not None and rng.random() < gap_p:
            valid.value = 0
            continue
        valid.value = 1
        data.value = items[i]
        if int(ready.value):
            if sent is not None:
                sent.append(items[i])
            i += 1
    await FallingEdge(clk)
    valid.value = 0


def bits(sig) -> int:
    return int(sig.value)
