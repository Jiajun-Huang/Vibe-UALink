"""M4 model: UPLI <-> TL mapping round trips and the tl_tx packing policy (M4Packer)."""
import random

import pytest

from ualink._gen import ReqCmd, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.tl import ControlHF, RxDecoder, TxSequencer
from ualink.tl.items import has_byte_enables
from ualink.tl.m4 import (BYTE_EN_ALL, M4Packer, be_chunk, rdrsp_to_tl, req_to_tl, tl_to_upli_req,
                          tl_to_upli_rsp, wrrsp_to_tl)

RNG = random.Random(4)


def upli_write(cmd, addr, nbeats, rng=RNG, poison=()):
    hdr = UpliReq(cmd=cmd, tag=rng.getrandbits(11), addr=addr, len=16 * nbeats - 1, num_beats=nbeats - 1,
                  vc=rng.getrandbits(2), src_phys_acc_id=1, dst_phys_acc_id=2)
    be = has_byte_enables(cmd)
    beats = [UpliOrigdata(data=0 if i in poison else rng.getrandbits(512),
                          byte_en=rng.getrandbits(64) if be else BYTE_EN_ALL, offset=i,
                          last=int(i == nbeats - 1), error=int(i in poison), vc=hdr.vc)
             for i in range(nbeats)]
    return hdr, beats


@pytest.mark.parametrize("cmd", [ReqCmd.WRITE, ReqCmd.WRITE_FULL, ReqCmd.UPLI_WRITE_MSG, 0x2C])
@pytest.mark.parametrize("chunk0,nbeats", [(0, 4), (1, 2), (3, 1), (2, 2)])
def test_write_round_trip(cmd, chunk0, nbeats):
    hdr, beats = upli_write(cmd, 0x4000_0000 + 64 * chunk0, nbeats, poison=(nbeats - 1,) if nbeats > 1 else ())
    r = req_to_tl(hdr, beats)
    assert tl_to_upli_req(r) == (hdr, beats)


def test_byte_enable_placement():
    """5.1.1 example: the byte enables of a 64-byte write at address 128 occupy BE-HF bytes 16..23."""
    hdr, beats = upli_write(ReqCmd.WRITE, 128, 1)
    assert be_chunk(128, 0) == 2
    assert req_to_tl(hdr, beats).byte_en == beats[0].byte_en << 128


def test_read_response_round_trip():
    common = dict(tag=7, status=3, rsp_type=2, vc=1, src_phys_acc_id=5, dst_phys_acc_id=6)
    multi = [UpliRdrsp(num_beats=2, offset=i, last=int(i == 2), data=i + 1, **common) for i in range(3)]
    single = [UpliRdrsp(num_beats=0, offset=2, last=0, data=9, **common)]
    one = [UpliRdrsp(num_beats=0, offset=0, last=1, data=4, **common)]
    for beats in (multi, single, one):
        assert tl_to_upli_rsp(rdrsp_to_tl(beats)) == beats
    w = UpliWrrsp(**common)
    assert tl_to_upli_rsp(wrrsp_to_tl(w)) == w


def test_m4_packer_layout():
    """One request (sectors 7:4) and two responses (sectors 1:0, 3:2), read/write alternating."""
    p = M4Packer()
    hdr, beats = upli_write(ReqCmd.WRITE, 0, 1)
    p.push_req(req_to_tl(hdr, beats))
    rd = [UpliRdrsp(num_beats=0, offset=0, last=1, data=1, tag=t) for t in range(2)]
    for t in range(2):
        p.push_rsp(rdrsp_to_tl([rd[t]]))
        p.push_rsp(wrrsp_to_tl(UpliWrrsp(tag=t)))
    c = p.next_control(0, False)
    assert [(s.sector, type(s.item).__name__, getattr(s.item, "is_read", None)) for s in c.ordered()] == [
        (0, "TlRsp", True), (2, "TlRsp", False), (4, "TlReq", None)]
    c2 = p.next_control(1, False)
    assert [(s.sector, s.item.is_read) for s in c2.ordered()] == [(0, True), (2, False)]
    assert p.idle()


def test_m4_packer_rate_limit():
    """Two responses per flit fill the 8-response window; then one per flit."""
    p = M4Packer()
    for t in range(40):
        p.push_rsp(wrrsp_to_tl(UpliWrrsp(tag=t)))
    counts = [len(p.next_control(f, False).items()) for f in range(10)]
    assert counts == [2, 2, 2, 2, 2, 2, 2, 1, 1, 1]


def test_m4_stream_decodes():
    rng = random.Random(11)
    p = M4Packer()
    sent_req, sent_rsp = [], []
    for _ in range(200):
        k = rng.random()
        if k < 0.4:
            cmd = rng.choice([ReqCmd.WRITE, ReqCmd.WRITE_FULL, ReqCmd.ATOMIC_R])
            nb = 1 if cmd == ReqCmd.ATOMIC_R else rng.randint(1, 4)
            hdr, beats = upli_write(cmd, 64 * rng.randint(0, 4 - nb), nb, rng)
            if cmd == ReqCmd.ATOMIC_R:
                hdr.len = 1
            r = req_to_tl(hdr, beats)
            p.push_req(r)
            sent_req.append(tl_to_upli_req(r))
        elif k < 0.7:
            n = rng.randint(1, 4)
            beats = [UpliRdrsp(num_beats=n - 1, offset=i, last=int(i == n - 1), data=rng.getrandbits(512),
                               tag=rng.getrandbits(11)) for i in range(n)]
            for b in beats[1:]:
                b.tag = beats[0].tag
            r = rdrsp_to_tl(beats)
            p.push_rsp(r)
            sent_rsp.append(tl_to_upli_rsp(r))
        else:
            r = wrrsp_to_tl(UpliWrrsp(tag=rng.getrandbits(11)))
            p.push_rsp(r)
            sent_rsp.append(tl_to_upli_rsp(r))
    flits = TxSequencer(p).run()
    rx = RxDecoder().feed(flits)
    assert rx.drained()
    assert [tl_to_upli_req(r) for r in rx.reqs] == sent_req
    got = [tl_to_upli_rsp(r) for r in rx.rsps]
    key = lambda u: isinstance(u, list)  # noqa: E731  read and write responses keep their own order
    assert [u for u in got if key(u)] == [u for u in sent_rsp if key(u)]
    assert [u for u in got if not key(u)] == [u for u in sent_rsp if not key(u)]
    assert all(len(c.items()) <= 3 for c in rx.controls if isinstance(c, ControlHF))
