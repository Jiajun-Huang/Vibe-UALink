"""TL model: randomized Tx packer -> sequencer -> Rx decoder round trips, and rule-violation checks."""
import random

import pytest
from tl_helpers import C, FC, S, rd, wf, wr

from ualink import ReqCmd, TlMsg
from ualink.tl import (
    ControlHF,
    Flit,
    ListSource,
    PackerConfig,
    ProtocolError,
    RxDecoder,
    TlMessage,
    TlReq,
    TlRsp,
    TlTxPacker,
    TxSequencer,
)
from ualink.tl.halfflit import HF_BITS

CMDS = [ReqCmd.READ, ReqCmd.WRITE, ReqCmd.WRITE_FULL, ReqCmd.ATOMIC_R, ReqCmd.ATOMIC_NR, 0x08, 0x2C]


def rand_req(rng: random.Random, tag: int) -> TlReq:
    cmd = rng.choice(CMDS)
    dst = rng.randrange(2)
    region = rng.choice([0x10, 0x10, 0x10, 0x11, 0x12, 0x13, 0x14, 0x2000])  # 1 MiB regions: hits + misses
    nb = rng.randint(1, 4)
    if cmd in (ReqCmd.ATOMIC_R, ReqCmd.ATOMIC_NR):
        return TlReq(cmd=cmd, tag=tag, addr=(region << 20) | 0x100, len=1, attr=0x10, dst=dst, src=1,
                     data=[rng.getrandbits(512)], byte_en=rng.getrandbits(256))
    off = rng.randrange(0, 5 - nb) * 64 if rng.random() < 0.8 else rng.randrange(0, 64) * 4
    addr = (region << 20) | (rng.randrange(4096) << 8) | off
    is_read = cmd in (ReqCmd.READ, 0x08)
    attr = (0xFF if is_read else 0x00) if rng.random() < 0.7 else 0x3C   # Table 5-32 ATTR for compression
    if is_read:
        return TlReq(cmd=cmd, tag=tag, addr=addr, len=16 * nb - 1, attr=attr, dst=dst, src=1,
                     numbeats=rng.randrange(4) if cmd == 0x08 else 0)
    data = [rng.getrandbits(512) for _ in range(nb)]
    poison = [rng.random() < 0.1 for _ in range(nb)]
    if any(poison):
        data = [0 if p else d for d, p in zip(data, poison)]
    else:
        poison = []
    return TlReq(cmd=cmd, tag=tag, addr=addr, len=16 * nb - 1, numbeats=nb - 1, attr=attr, dst=dst, src=1,
                 data=data, poison=poison,
                 byte_en=rng.getrandbits(256) if cmd != ReqCmd.WRITE_FULL else 0)


def rand_rsp(rng: random.Random, tag: int) -> TlRsp:
    read = rng.random() < 0.6
    status = 0 if rng.random() < 0.8 else rng.choice([2, 3])
    rsptype = rng.choice([0, 2, 3])
    if not read:
        return TlRsp(is_read=False, tag=tag, status=status, dst=2, src=0 if not status else 5,
                     rsptype=rsptype, last=0)
    if rng.random() < 0.3:
        off, last = rng.randrange(4), rng.randrange(2)
        r = TlRsp(is_read=True, tag=tag, status=status, dst=2, src=0 if not status else 5, rsptype=rsptype,
                  single=True, offset=off, last=last, data=[rng.getrandbits(512)])
    else:
        nb = rng.randint(1, 4)
        r = TlRsp(is_read=True, tag=tag, status=status, dst=2, src=0 if not status else 5, rsptype=rsptype,
                  numbeats=nb - 1, data=[rng.getrandbits(512) for _ in range(nb)])
    return r.canonical()


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("auth", [False, True])
def test_random_round_trip(seed, auth):
    rng = random.Random(seed * 2 + auth)
    cfg = PackerConfig(auth=auth, use_addr_cache=seed % 4 != 3, compress_rsp=seed % 5 != 4)
    pk = TlTxPacker(cfg)
    reqs = [rand_req(rng, i) for i in range(60)]
    rsps = [rand_rsp(rng, i) for i in range(60)]
    for r in reqs:
        r.auth_tag = rng.getrandbits(64) if auth else 0
        pk.push_req(r)
    for r in rsps:
        r.auth_tag = rng.getrandbits(64) if auth else 0
        pk.push_rsp(r)
    for _ in range(10):
        pk.credits.add(rng.choice(["req_cmd", "rsp_cmd", "req_data", "rsp_data"]),
                       rng.choice([None, 0, 1, 2, 3]), rng.randint(1, 40))
    msgs = {i: TlMessage(TlMsg.NOP, rng.getrandbits(248)) for i in rng.sample(range(40), 3)}
    flits = TxSequencer(pk, auth=auth, messages=msgs).run()

    dec = RxDecoder(auth=auth).feed(flits)
    assert dec.drained()
    assert dec.reqs == reqs                          # requests stay in order
    key = lambda r: r.tag                            # noqa: E731  responses may be reordered
    for r in rsps:
        if r.status == 0 and cfg.compress_rsp:
            r.src = 0                                # compressed responses drop SrcAccID
    assert sorted(dec.rsps, key=key) == sorted(rsps, key=key)
    assert sorted(m.payload for _, m in dec.messages) == sorted(m.payload for m in msgs.values())
    total = {}
    for c in dec.credits:
        total[(c.cls, c.vc)] = total.get((c.cls, c.vc), 0) + c.count
    assert not pk.credits
    assert sum(total.values()) > 0


def test_packer_uses_address_cache():
    pk = TlTxPacker()
    for i in range(4):
        pk.push_req(rd(i, 64, 0x40_0000_0000 + 64 * i))
    flits = TxSequencer(pk).run()
    dec = RxDecoder().feed(flits)
    kinds = [type(s.field).__name__ for c in dec.controls for s in c.ordered()]
    assert kinds == ["TlUncReq", "TlCmpReq", "TlCmpReq"] + ["TlCmpReq"]
    assert [r.addr for r in dec.reqs] == [0x40_0000_0000 + 64 * i for i in range(4)]


def test_packer_respects_request_rate_limit():
    pk = TlTxPacker()
    for i in range(12):
        pk.push_req(rd(i, 64))
    TxSequencer(pk).run()  # the packer's own limiter raises ProtocolError on violation
    assert pk.lim_req.outstanding <= 4


# ---------------------------------------------------------------- Rx rule checks
def _seq(ctrls, **kw):
    return TxSequencer(ListSource(ctrls), **kw).run()


def test_rx_rejects_non_nop_upper_without_data():
    f = _seq([C(S(4, rd(0), "R"))])
    f[0] = Flit.of(f[0].lower, 1)
    with pytest.raises(ProtocolError, match="MANDATORY NOP"):
        RxDecoder().feed(f)


def test_rx_rejects_misaligned_field():
    raw = rd(0).to_unc_field().pack() << (32 * 2)     # 4-sector field starting at sector 2
    with pytest.raises(ProtocolError):
        RxDecoder().feed([Flit.of(raw, 0)])


def test_rx_rejects_rate_violation():
    ctrls = [C(*(S(2 * i, rd(i, 64), "R", cmp=True) for i in range(4))), C(S(0, rd(4), "R"), S(4, rd(5), "R"))]
    dec = RxDecoder()
    for c in ctrls:
        for s in c.slots:
            if s.field.FTYPE == 3:
                dec.cache.load(s.item.dst, 0, s.item.addr >> 20)
    with pytest.raises(ProtocolError, match="rate limit"):
        dec.feed(_seq(ctrls))


def test_rx_rejects_compressed_miss():
    with pytest.raises(ProtocolError, match="empty Rx address-cache"):
        RxDecoder().feed(_seq([C(S(0, rd(0, 64), "R", cmp=True))]))


def test_rx_rejects_half_poisoned_beat():
    f = _seq([C(S(4, wf(0, 1), "R"))])               # C | D0, NOP | D1 (swap)
    f[1] = Flit.of(f[1].lower, TlMessage(TlMsg.DATA_POISONED).pack(), m1=True)
    with pytest.raises(ProtocolError, match="poisoned together"):
        RxDecoder().feed(f)


def test_rx_rejects_fc_or_rule():
    from ualink import TlFcNop
    c = ControlHF([S(0, rd(0), "R")])
    c.slots.append(FC(4).__class__(4, TlFcNop(req_cmd=1)))
    c.slots.append(FC(5).__class__(5, TlFcNop(req_cmd=2)))
    with pytest.raises(ProtocolError, match="more than one FC field"):
        RxDecoder().feed(_seq([c]))


def test_auth_mode_rejects_items_in_swap_control():
    with pytest.raises(ProtocolError, match="auth mode"):
        # C|AUTH, D0|D1, then BE is swapped into the upper HF: that control may not carry a request
        _seq([C(S(4, wr(0, 1), "R")), C(S(0, rd(1), "R"))], auth=True)


def test_inserted_message_delays_data():
    msgs = {1: TlMessage(TlMsg.INIT_CREDIT_DONE, 1)}
    f = _seq([C(S(0, wr(0, 1), "R"))], messages=msgs)
    assert [x.labels for x in f] == [("C", "MSG0x01"), ("R.D0", "R.D1"), ("NOP", "R.BE")]
    dec = RxDecoder().feed(f)
    assert dec.messages == [(1, msgs[1])] and len(dec.reqs) == 1


def test_message_in_control_slot():
    msgs = {0: TlMessage(TlMsg.NOP)}
    f = _seq([C(S(4, rd(0), "R"))], messages=msgs)
    assert [x.labels for x in f] == [("MSG0x00", "NOP"), ("C", "NOP")]
    assert f[0].m0 and RxDecoder().feed(f).reqs[0].tag == 0


def test_flit_layout():
    f = Flit.of(1, 2)
    assert f.raw == 1 | (2 << HF_BITS) and f.lower == 1 and f.upper == 2


# ---------------------------------------------------------------- UPLI <-> TL adapters
def _upli_write(cmd, addr, nbeats, rng, poison=()):
    from ualink._gen import UpliOrigdata, UpliReq
    from ualink.tl import BYTE_EN_ALL, has_byte_enables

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
def test_upli_write_round_trip(cmd, chunk0, nbeats):
    from ualink.tl import req_to_tl, tl_to_upli_req

    rng = random.Random(4)
    hdr, beats = _upli_write(cmd, 0x4000_0000 + 64 * chunk0, nbeats, rng,
                             poison=(nbeats - 1,) if nbeats > 1 else ())
    assert tl_to_upli_req(req_to_tl(hdr, beats)) == (hdr, beats)


def test_upli_byte_enable_placement():
    """5.1.1 example: the byte enables of a 64-byte write at address 128 occupy BE-HF bytes 16..23."""
    from ualink.tl import be_chunk, req_to_tl

    hdr, beats = _upli_write(ReqCmd.WRITE, 128, 1, random.Random(5))
    assert be_chunk(128, 0) == 2
    assert req_to_tl(hdr, beats).byte_en == beats[0].byte_en << 128


def test_upli_read_response_round_trip():
    from ualink._gen import UpliRdrsp, UpliWrrsp
    from ualink.tl import rdrsp_to_tl, tl_to_upli_rsp, wrrsp_to_tl

    common = dict(tag=7, status=3, rsp_type=2, vc=1, src_phys_acc_id=5, dst_phys_acc_id=6)
    multi = [UpliRdrsp(num_beats=2, offset=i, last=int(i == 2), data=i + 1, **common) for i in range(3)]
    single = [UpliRdrsp(num_beats=0, offset=2, last=0, data=9, **common)]
    one = [UpliRdrsp(num_beats=0, offset=0, last=1, data=4, **common)]
    for beats in (multi, single, one):
        assert tl_to_upli_rsp(rdrsp_to_tl(beats)) == beats
    w = UpliWrrsp(**common)
    assert tl_to_upli_rsp(wrrsp_to_tl(w)) == w
