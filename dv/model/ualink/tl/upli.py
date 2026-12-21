"""UPLI <-> TL item adapters (CS chapter 2 & chapter 5).

UPLI payloads use the generated BitStructs (UpliReq, UpliOrigdata, UpliRdrsp, UpliWrrsp).
"""
from __future__ import annotations

from .._gen import UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from .items import TlReq, TlRsp, has_byte_enables

BYTE_EN_ALL = (1 << 64) - 1
TL_POOL = 1


def be_chunk(addr: int, beat: int) -> int:
    """64-byte chunk of the 256-byte block that beat `beat` of a request at `addr` covers (5.1.1)."""
    return ((addr >> 6) + beat) & 3


def req_to_tl(hdr: UpliReq, beats: list[UpliOrigdata]) -> TlReq:
    poison = [bool(b.error) for b in beats]
    be = 0
    if has_byte_enables(hdr.cmd):
        for i, b in enumerate(beats):
            be |= b.byte_en << (64 * be_chunk(hdr.addr, i))
    return TlReq(cmd=hdr.cmd, tag=hdr.tag, addr=hdr.addr, len=hdr.len, attr=hdr.attr, metadata=hdr.meta_data,
                 asi=hdr.asi, vc=hdr.vc, pool=TL_POOL, src=hdr.src_phys_acc_id, dst=hdr.dst_phys_acc_id,
                 numbeats=hdr.num_beats, data=[0 if p else b.data for b, p in zip(beats, poison)],
                 byte_en=be, poison=poison if any(poison) else [])


def tl_to_upli_req(r: TlReq) -> tuple[UpliReq, list[UpliOrigdata]]:
    hdr = UpliReq(port_id=0, asi=r.asi, auth_tag=0, src_phys_acc_id=r.src, dst_phys_acc_id=r.dst, tag=r.tag,
                  num_beats=r.numbeats, addr=r.addr, cmd=r.cmd, len=r.len, attr=r.attr, meta_data=r.metadata,
                  vc=r.vc, pool=0)
    be = has_byte_enables(r.cmd)
    beats = []
    for i, d in enumerate(r.data):
        bad = bool(r.poison and r.poison[i])
        beats.append(UpliOrigdata(
            port_id=0, data=0 if bad else d,
            byte_en=(r.byte_en >> (64 * be_chunk(r.addr, i))) & BYTE_EN_ALL if be else BYTE_EN_ALL,
            offset=i, last=int(i == len(r.data) - 1), error=int(bad), vc=r.vc, pool=0))
    return hdr, beats


def rdrsp_to_tl(beats: list[UpliRdrsp]) -> TlRsp:
    f = beats[0]
    single = f.num_beats == 0 and (f.offset != 0 or f.last == 0)
    poison = [bool(b.data_error) for b in beats]
    return TlRsp(is_read=True, tag=f.tag, status=f.status, vc=f.vc, pool=TL_POOL, src=f.src_phys_acc_id,
                 dst=f.dst_phys_acc_id, rsptype=f.rsp_type, numbeats=f.num_beats, single=single,
                 offset=f.offset if single else 0, last=f.last if single else 1,
                 data=[0 if p else b.data for b, p in zip(beats, poison)],
                 poison=poison if any(poison) else []).canonical()


def wrrsp_to_tl(w: UpliWrrsp) -> TlRsp:
    return TlRsp(is_read=False, tag=w.tag, status=w.status, vc=w.vc, pool=TL_POOL, src=w.src_phys_acc_id,
                 dst=w.dst_phys_acc_id, rsptype=w.rsp_type, last=0)


def tl_to_upli_rsp(r: TlRsp) -> list[UpliRdrsp] | UpliWrrsp:
    if not r.is_read:
        return UpliWrrsp(port_id=0, auth_tag=0, src_phys_acc_id=r.src, dst_phys_acc_id=r.dst, tag=r.tag,
                         status=r.status, rsp_type=r.rsptype, vc=r.vc, pool=0)
    out = []
    n = len(r.data)
    for i, d in enumerate(r.data):
        bad = bool(r.poison and r.poison[i])
        out.append(UpliRdrsp(
            port_id=0, auth_tag=0, src_phys_acc_id=r.src, dst_phys_acc_id=r.dst, tag=r.tag,
            num_beats=0 if r.single else r.numbeats, data=0 if bad else d, status=r.status,
            offset=r.offset if r.single else i, last=r.last if r.single else int(i == n - 1),
            data_error=int(bad), rsp_type=r.rsptype, vc=r.vc, pool=0))
    return out
