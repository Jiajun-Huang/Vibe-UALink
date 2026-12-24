"""DL reference model against the DL spec examples, plus random round trips and lossy-link runs."""
import random
from collections import deque

import pytest

from ualink._gen import DL_SECTORS, DL_SEGMENTS, DlOp, DlMcmd
from ualink.dl.flit import DlFlit, FlitHdr, DlRuleError, SegHdr, beats, from_beats, msg, msg_field, msg_type
from ualink.dl.link import DlEndpoint, LossyLink
from ualink.dl.llr import Llr, seq_inc
from ualink.dl.packer import DlPacker, DlUnpacker


def rnd_tl(rng):
    return rng.getrandbits(512), rng.randrange(4)


# ------------------------------------------------------------------ layout and CRC
def test_table_2_1_sector_counts():
    assert [n for _, n, _ in DL_SEGMENTS] == [32, 32, 32, 31, 30]
    assert DL_SECTORS * 4 + 5 + 3 + 4 == 640          # 628 payload bytes (2.4.2.2 note)


def test_appendix_a_crc_example():
    # Flit header 0x4FFF00: op = Ack, payload = 0 (NOP), ackReqSeq = 0x1FF; all-zero payload.
    h = FlitHdr(DlOp.ACK, False, seq=7, ack_req_seq=0x1FF)
    assert h.pack() == 0x4FFF00
    b = DlFlit(h).to_bytes()
    crc = int.from_bytes(b[636:640], "little")
    assert crc == 0x4009BC57                            # value per IEEE 802.3 FCS
    wire = "".join(f"{x:08b}"[::-1] for x in b[636:640])   # each byte LSB first on the wire
    assert wire == f"{0xEA3D9002:032b}"                 # "transmitted ... 1110 1010 0011 ..."
    f, ok = DlFlit.from_bytes(b)
    assert ok and f.hdr == FlitHdr.unpack(0x4FFF00)


def test_crc_detects_any_single_bit_flip():
    rng = random.Random(3)
    f = DlFlit(FlitHdr(DlOp.ORG, True, 5), [rng.getrandbits(8) for _ in range(5)],
               [rng.getrandbits(32) for _ in range(DL_SECTORS)])
    b = f.to_bytes()
    for _ in range(200):
        c = bytearray(b)
        c[rng.randrange(640)] ^= 1 << rng.randrange(8)
        assert not DlFlit.from_bytes(c)[1]
    assert DlFlit.from_bytes(from_beats(beats(b)))[1]


# ------------------------------------------------------------------ packing (2.3.4, 2.3.5)
def test_figures_2_6_and_2_7():
    a, b = (0x1111 << 0) | (0xAAAA << 480), (0x2222 << 0) | (0xBBBB << 480)
    q = deque([(a, 1), (b, 2)])
    sh, sec, n = DlPacker().build(q, deque())
    assert n == 2 and SegHdr.unpack(sh[0]) == SegHdr(False, True, 1, True, 2)
    assert sec[0] == 0x1111 and sec[15] == 0xAAAA << 0   # TL sector 0 -> S0, sector 15 -> S15
    assert sec[16] == 0x2222 and sec[31] == 0xAAAA * 0 + 0xBBBB  # Figure 2-7: TL Flit[1] sector 0 -> S16
    assert all(x == 0 for x in sh[1:])


class LateMsgs(deque):
    """A message queue that only shows its message from segment `seg` on (truth-tested once per segment)."""
    def __init__(self, dw, seg):
        super().__init__([dw])
        self.tests, self.seg = 0, seg

    def __bool__(self):
        self.tests += 1
        return self.tests > self.seg and len(self) > 0


def test_figure_2_8_flit0_in_segment_4_carries_into_next_flit():
    # A 14-sector carry-over repeats through segments 0..3 (carry, Flit[0], 2 sectors of Flit[1]),
    # leaving 15 carried sectors for segment 4. With an alternative sector at 127 and the carry-over
    # up to 142, TL Flit[0] starts at sector 143 and carries 2 sectors into the next DL flit.
    rng = random.Random(8)
    p = DlPacker()
    p.carry = [7] * 14
    src = [rnd_tl(rng) for _ in range(12)]
    m = msg("TX_READY")
    sh, sec, n = p.build(deque(src), LateMsgs(m, 4))
    h4 = SegHdr.unpack(sh[4])
    assert n == 9 and h4.alt and h4.flit0 and not h4.flit1
    assert sec[127] == m and sec[128:143] == [(src[7][0] >> (32 * k)) & 0xFFFFFFFF for k in range(1, 16)]
    assert sec[143] == src[8][0] & 0xFFFFFFFF and len(p.carry) == 2   # 143..156 = 14 sectors, 2 carried
    sh2, sec2, _ = p.build(deque(), deque())
    assert sec2[0:2] == [(src[8][0] >> 448) & 0xFFFFFFFF, src[8][0] >> 480] and sh2 == [0] * 5


def test_flit1_only_starts_at_second_half():
    p = DlPacker()
    tl = rnd_tl(random.Random(9))
    sh, sec, _ = p.build(deque([tl]), deque(), avail=lambda t: 1 if t >= 1 else 0)
    assert SegHdr.unpack(sh[0]) == SegHdr(False, False, 0, True, tl[1])
    assert sec[:16] == [0] * 16 and sec[16] == tl[0] & 0xFFFFFFFF
    out, _ = DlUnpacker().unpack(sh, sec)
    assert out == [tl]


@pytest.mark.parametrize("seed", range(5))
def test_random_pack_unpack_round_trip(seed):
    rng = random.Random(seed)
    src = [rnd_tl(rng) for _ in range(300)]
    mq = [rng.getrandbits(32) & ~1 for _ in range(40)]
    q, msgs = deque(src), deque()
    p, u = DlPacker(), DlUnpacker()
    got, got_m = [], []
    while q or p.carry or msgs or mq:
        if mq and rng.random() < 0.3:
            msgs.append(mq.pop())
        base = rng.randrange(3)
        sh, sec, _ = p.build(q, msgs, avail=lambda t, b=base: b + t // rng.choice([1, 2, 9]))
        out, m = u.unpack(sh, sec)
        got += out
        got_m += m
    assert got == src and len(got_m) == 40


def test_unpacker_rejects_rule_violations():
    sh, sec, _ = DlPacker().build(deque([rnd_tl(random.Random(1))]), deque())
    bad = list(sec)
    bad[20] = 5                                           # unallocated sector not zero
    with pytest.raises(DlRuleError):
        DlUnpacker().unpack(sh, bad)
    u = DlUnpacker()                                      # Flit[1] only, but alt + carry filled the first half
    u.part = [1]
    with pytest.raises(DlRuleError):
        u.unpack([SegHdr(True, False, 0, True, 0).pack(), 0, 0, 0, 0], [1] * 32 + [0] * (DL_SECTORS - 32))


# ------------------------------------------------------------------ link level replay (2.6)
def test_figure_2_19_ack_and_replay_request_ranges():
    def llr():
        x = Llr()
        x.rx_last_ack, x.tx_last_seq = 4, 9
        x.buf = deque((s, None) for s in range(5, 10))
        return x
    for a, ok in [(3, False), (4, True), (9, True), (10, False)]:
        x = llr()
        x._ack_or_replay(FlitHdr(DlOp.ACK, False, 0, a))
        assert (x.rx_last_ack == a) == ok and len(x.buf) == (5 - (a - 4) if ok else 5)
    for a, ok in [(4, False), (5, True), (9, True), (10, False)]:
        x = llr()
        x._ack_or_replay(FlitHdr(DlOp.REQ, False, 0, a))
        assert x.tx_replay == ok and (not ok or x.buf[x.replay_next][0] == a)


def test_rx_seq_calc_across_the_511_wrap():
    x = Llr()
    x.rx_last_seq_calc = 510
    seen = []
    for s in [511, 1, 2]:
        assert x.rx_flit(FlitHdr(DlOp.ACK, True, s, 0x1FF), True)
        seen.append(x.rx_last_seq_calc)
    assert seen == [511, 1, 2] and seq_inc(511) == 1


def test_three_replay_requests_in_different_code_word_groups():
    x = Llr()
    x.rx_flit(FlitHdr(DlOp.ORG, True, 5), True)          # unexpected: expected 1
    assert x.rx_replay and x.tx_replay_req_count == 3
    reqs = []
    for t in range(12):
        h, _, _ = x.tx_flit(new_group=(t % 4 == 0), stream=None)
        if h.op == DlOp.REQ:
            reqs.append((t // 4, h.ack_req_seq))
    assert reqs == [(0, 1), (1, 1), (2, 1)]


def test_explicit_flit_every_seven():
    x = Llr()
    ops = [x.tx_flit(True, None)[0].op for _ in range(21)]
    assert [i for i, o in enumerate(ops) if o == DlOp.ORG] == [6, 13, 20]


# ------------------------------------------------------------------ messages (2.4)
def test_message_fields():
    d = msg("CHANNEL", target=0b1000, command=DlMcmd.REQUEST)
    assert msg_type(d) == "CHANNEL" and msg_field(d, "mclass") == 0b1000 and msg_field(d, "mtype") == 0b100
    assert msg_field(d, "compressed") == 0 and (d >> 16) & 0xF == 0b1000 and (d >> 20) & 0xF == 0b0100


# ------------------------------------------------------------------ end to end over a lossy link
def run_link(seed, n=400, **kw):
    rng = random.Random(seed)
    a, b = DlEndpoint(name="a"), DlEndpoint(name="b")
    sa, sb = [rnd_tl(rng) for _ in range(n)], [rnd_tl(rng) for _ in range(n)]
    a.tl_q.extend(sa)
    b.tl_q.extend(sb)
    link = LossyLink(a, b, rng=random.Random(seed + 100), **kw)
    for _ in range(40):
        link.step()
    a.msgs.request_basic("DEVICE_ID")
    b.msgs.request_basic("TL_RATE")
    for _ in range(20000):
        link.step()
        if len(b.tl_out) == n and len(a.tl_out) == n and not a.llr.buf and not b.llr.buf:
            break
    return a, b, sa, sb


@pytest.mark.parametrize("seed", range(3))
def test_clean_link_delivers_everything(seed):
    a, b, sa, sb = run_link(seed)
    assert b.tl_out == sa and a.tl_out == sb
    assert a.llr.stats["replays"] == 0 and not a.llr.errors and not a.msgs.errors
    assert a.msgs.basic_out is None and b.msgs.basic_out is None
    assert a.msgs.peer["rate"] == 31250 and "id" in a.msgs.peer and "id" in b.msgs.peer


@pytest.mark.parametrize("seed", range(6))
def test_lossy_link_recovers_by_replay(seed):
    a, b, sa, sb = run_link(seed, p_bad_crc=0.05, p_lost=0.03, latency=6)
    assert b.tl_out == sa and a.tl_out == sb
    assert a.llr.stats["replays"] + b.llr.stats["replays"] > 0
    assert not (a.llr.timed_out or b.llr.timed_out)


def test_error_burst_makes_rx_ambiguous_then_recovers():
    a, b, sa, sb = run_link(7, p_bad_crc=0.35, latency=3)
    assert b.tl_out == sa and a.tl_out == sb
    assert a.llr.stats["ambiguous"] + b.llr.stats["ambiguous"] > 0


def test_msg_noop_ch4_and_conf_mismatch():
    from ualink.dl.msg import DlMsgService
    s = DlMsgService(my_id=5, my_type=0)
    # Basic No-Op silently accepted
    s.rx(msg("NOOP"))
    assert not s.errors and not s.out
    # Channel 4 Online unsupported -> NACK without error
    s.rx(msg("CHANNEL", command=DlMcmd.REQUEST, target=0b1100, response=0))
    assert not s.errors and len(s.out) == 1 and msg_field(s.out.popleft(), "command") == DlMcmd.NACK
    # Confirming ACK with wrong rsp must fail
    s.rx(msg("CHANNEL", command=DlMcmd.REQUEST, target=0b1000, response=0))
    s.out.clear()
    s.rx(msg("CHANNEL", command=DlMcmd.ACK, target=0b1000, response=0b0000))
    assert not s.online[0] and s.errors


def test_replay_pace_after_unfold():
    """2.6.6.11, dl_notes D28: a NOP after each replayed flit that was created at a folded width, in sequence."""
    a, b = Llr(), Llr()
    a.folded = True
    for i in range(4):
        a.tx_flit(True, i)                                  # lost
    a.folded, a.paced = False, True
    a.tx_flit(True, 4)                                      # created at full width, lost
    a.rx_flit(FlitHdr(DlOp.REQ, False, 511, 1), True)
    got, sent = [], []
    for i in range(10):
        h, p, _ = a.tx_flit(True, None)
        sent.append(p)
        if b.rx_flit(h, True):
            got.append(p)
    assert sent == [0, None, 1, None, 2, None, 3, None, 4, None]
    assert got == [0, 1, 2, 3, 4] and not b.rx_replay
