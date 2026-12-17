"""Builders shared by the TL model tests."""
import random

from ualink import FcCmd, FcData, ReqCmd, TlFcNop
from ualink.tl import ControlHF, RxDecoder, Slot, TlReq, TlRsp, TxSequencer, ListSource
from ualink.tl.items import ADDR_HI_SHIFT

RNG = random.Random(5)
DST = 7          # destination accelerator for all table requests (address-cache row)
BASE = 0x40_0000_0000  # some 256-byte aligned base address


def beats(n, rng=RNG):
    return [rng.getrandbits(512) for _ in range(n)]


def rd(tag, nbytes=256, addr=BASE, cmd=ReqCmd.READ):
    return TlReq(cmd=cmd, tag=tag, addr=addr, len=nbytes // 4 - 1, attr=0xFF, src=1, dst=DST)


def wf(tag, nbeats=4, addr=BASE):
    return TlReq(cmd=ReqCmd.WRITE_FULL, tag=tag, addr=addr, len=16 * nbeats - 1, numbeats=nbeats - 1,
                 src=1, dst=DST, data=beats(nbeats))


def wr(tag, nbeats=4, addr=BASE):
    return TlReq(cmd=ReqCmd.WRITE, tag=tag, addr=addr, len=16 * nbeats - 1, numbeats=nbeats - 1,
                 src=1, dst=DST, data=beats(nbeats), byte_en=RNG.getrandbits(256))


def atomic(tag, cmd=ReqCmd.ATOMIC_R):
    return TlReq(cmd=cmd, tag=tag, addr=BASE + 0x80, len=1, attr=0x10, src=1, dst=DST,
                 data=beats(1), byte_en=0xFF << 16)


def rrsp(tag, nbeats=4):
    return TlRsp(is_read=True, tag=tag, numbeats=nbeats - 1, dst=1, data=beats(nbeats))


def wrsp(tag):
    return TlRsp(is_read=False, tag=tag, dst=1, last=0)


def S(sector, item, label, cmp=False, cway=0, cload=0):
    """Place an item in a control HF, uncompressed unless cmp=True."""
    if isinstance(item, TlReq):
        f = item.to_cmp_field(cway) if cmp else item.to_unc_field(cload=cload, cway=cway)
    else:
        f = item.to_cmp_field() if cmp else item.to_unc_field()
    return Slot(sector, f, item.data_hfs(), item.auth_tag, label, item)


_FC_KEYS = iter(range(1, 1000))


def FC(sector):
    """A flow-control field returning VC credits; the VC is derived from the sector so that
    several FC fields in one control HF never share a credit class/VC (5.8 OR rule)."""
    n = next(_FC_KEYS) % 7 + 1
    vc = sector % 4
    return Slot(sector, TlFcNop(req_cmd=FcCmd(t=1, vc=vc, count=n).pack(),
                                rsp_data=FcData(t=1, vc=vc, count=n).pack()), label="FC")


def C(*slots):
    return ControlHF(list(slots))


def run_table(ctrls, expected, auth=False, preload=True):
    """Sequence `ctrls`, compare half-flit labels to the spec table, then decode and compare items."""
    flits = TxSequencer(ListSource(ctrls), auth=auth).run()
    got = [f"{lo} | {up}" for lo, up in (f.labels for f in flits)]
    assert got == expected, "\n" + "\n".join(f"{i:2}: {g:<34} exp {e}" for i, (g, e) in
                                             enumerate(zip(got + [""] * 99, expected + [""] * 99))
                                             if g or e)
    dec = RxDecoder(auth=auth)
    if preload:  # compressed requests in a table assume an earlier CLOAD that the table does not show
        for c in ctrls:
            for s in (c.slots if c else []):
                if s.field.FTYPE == 0x3:
                    dec.cache.load(s.item.dst, s.field.cway, s.item.addr >> ADDR_HI_SHIFT)
    dec.feed(flits)
    assert dec.drained()
    slots = [s for c in ctrls if c for s in c.ordered() if s.is_item]
    assert dec.reqs == [s.item for s in slots if isinstance(s.item, TlReq)]
    assert dec.rsps == [s.item for s in slots if isinstance(s.item, TlRsp)]
    return flits, dec
