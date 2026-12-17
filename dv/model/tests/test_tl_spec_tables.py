"""Replays the TL flit-sequencing examples of spec 5.2, 5.3, 5.4, 5.6 and 5.7.

Each `expected` list is transcribed from the spec table: one "lower | upper" entry per
64-byte flit. Spec labels map as Data.N -> DN, AtomicOperands.N -> OPN,
(Atomic)ByteEnables -> BE, a control half-flit -> C, an all-NOP control HF -> NOP.
"""
import pytest
from tl_helpers import BASE, C, FC, S, atomic, rd, rrsp, run_table, wf, wr, wrsp

from ualink import ReqCmd
from ualink.tl import RateLimiter, efficiency
from ualink.tl.halfflit import unpack_auth_tags


def seq(prefix, lo, hi):
    """Consecutive data HF pairs: seq('Req0', 1, 6) -> ['Req0.D1 | Req0.D2', 'Req0.D3 | Req0.D4', ...]."""
    return [f"{prefix}.D{i} | {prefix}.D{i + 1}" for i in range(lo, hi, 2)]


# ---------------------------------------------------------------- 5.2
def test_table_5_5_read_then_mandatory_nop():
    run_table([C(S(4, rd(0), "Req0"))], ["C | NOP"])


def test_table_5_6_writefull_256_swaps_last_data_hf():
    run_table([C(S(4, wf(0), "Req0")), C(FC(3))],
              ["C | Req0.D0", *seq("Req0", 1, 7), "C | Req0.D7"])


def test_table_5_7_write_192_appends_byte_enables():
    run_table([C(S(0, wr(0, 3), "Req0"))],
              ["C | Req0.D0", "Req0.D1 | Req0.D2", "Req0.D3 | Req0.D4", "Req0.D5 | Req0.BE"])


def test_table_5_8_write64_fc_atomicr():
    run_table([C(S(0, wr(0, 1), "Req0", cmp=True), FC(3), S(4, atomic(1), "Req1")),
               C(FC(5), FC(3), FC(2))],
              ["C | Req0.D0", "Req0.D1 | Req0.BE", "Req1.OP0 | Req1.OP1", "C | Req1.BE"])


def test_table_5_9_two_atomics():
    run_table([C(S(0, atomic(0, ReqCmd.ATOMIC_NR), "Req0"), S(4, atomic(1), "Req1"))],
              ["C | Req0.OP0", "Req0.OP1 | Req0.BE", "Req1.OP0 | Req1.OP1", "NOP | Req1.BE"])


def _table_5_10_ctrls(req0):
    return [C(S(0, req0, "Req0", cmp=True), S(2, wf(1), "Req1", cmp=True),
              S(4, atomic(2, ReqCmd.ATOMIC_NR), "Req2")),
            C(FC(7))]


def test_table_5_10_write_writefull_atomicnr():
    run_table(_table_5_10_ctrls(wr(0)),
              ["C | Req0.D0", *seq("Req0", 1, 7), "Req0.D7 | Req0.BE", *seq("Req1", 0, 8),
               "Req2.OP0 | Req2.OP1", "C | Req2.BE"])


def test_table_5_11_authentication():
    # The text says Req0 is a WriteFull here (no byte enables), unlike Table 5-10.
    ctrls = [C(S(0, wf(0), "Req0", cmp=True), S(2, wf(1), "Req1", cmp=True),
               S(4, atomic(2, ReqCmd.ATOMIC_NR), "Req2")),
             C(FC(5), FC(3), FC(2))]
    for i, s in enumerate(ctrls[0].items()):
        s.item.auth_tag = s.auth_tag = 0xA0A0_0000_0000_0000 + i
    flits, dec = run_table(ctrls, ["C | AUTH", *seq("Req0", 0, 8), *seq("Req1", 0, 8),
                                   "Req2.OP0 | Req2.OP1", "C | Req2.BE"], auth=True)
    # AuthTag0 is in the lowest bytes; the fourth tag is unused and zero
    assert unpack_auth_tags(flits[0].upper, 3) == [0xA0A0_0000_0000_0000 + i for i in range(3)]
    assert flits[0].upper >> 192 == 0


def test_table_5_12_reads_and_read_responses():
    run_table([C(S(4, rd(2), "Req2"), S(2, rd(1, 128), "Req1", cmp=True), S(0, rd(0, 128), "Req0", cmp=True))],
              ["C | NOP"])
    # Rx side: data follows the response fields in ascending sector order: Rsp0 (s2), Rsp2 (s4), Rsp1 (s6)
    run_table([C(S(6, rrsp(1, 2), "Rsp1"), S(4, rrsp(2, 2), "Rsp2"), S(2, rrsp(0, 2), "Rsp0", cmp=True))],
              ["C | Rsp0.D0", "Rsp0.D1 | Rsp0.D2", "Rsp0.D3 | Rsp2.D0", "Rsp2.D1 | Rsp2.D2",
               "Rsp2.D3 | Rsp1.D0", "Rsp1.D1 | Rsp1.D2", "NOP | Rsp1.D3"])


# ---------------------------------------------------------------- 5.3 poisoned data
def test_table_5_13_poisoned_writefull_beat():
    req = wf(0)
    req.poison = [False, True, False, False]
    req.data[1] = 0                     # poisoned data is not transferred
    flits, _ = run_table([C(S(4, req, "Req0")), C(FC(3))],
                         ["C | Req0.D0", "Req0.D1 | POISON(Req0.D2)", "POISON(Req0.D3) | Req0.D4",
                          *seq("Req0", 5, 7), "C | Req0.D7"])
    assert (flits[1].m0, flits[1].m1, flits[2].m0, flits[2].m1) == (False, True, True, False)
    assert flits[1].upper & 0xFF == 0x20


def test_table_5_14_poisoned_atomic_operands():
    a = atomic(1)
    a.poison, a.data = [True], [0]
    run_table([C(S(0, wr(0, 1), "Req0", cmp=True), FC(3), S(4, a, "Req1")), C(FC(5), FC(3), FC(2))],
              ["C | Req0.D0", "Req0.D1 | Req0.BE", "POISON(Req1.OP0) | POISON(Req1.OP1)", "C | Req1.BE"])


# ---------------------------------------------------------------- 5.4 efficiency examples
def test_table_5_15_single_writefull_and_write_response():
    flits, _ = run_table(
        [C(S(4, wf(0), "Req0"), S(2, wrsp(10), "WrRspA"), FC(0)),
         C(S(4, wf(1), "Req1"), S(2, wrsp(11), "WrRspB"), FC(0))],
        ["C | Req0.D0", *seq("Req0", 1, 7), "C | Req0.D7", *seq("Req1", 0, 8)])
    assert len(flits) == 9 and efficiency(flits) == pytest.approx(512 / 576)


def test_table_5_16_writefulls_and_compressed_write_responses():
    flits, _ = run_table(
        [C(S(0, wf(0), "Req0"), S(4, wf(1), "Req1")),
         C(FC(0), S(1, wrsp(10), "CWRA", cmp=True), S(2, wrsp(11), "CWRB", cmp=True),
           S(3, wrsp(12), "CWRC", cmp=True), S(4, wf(2), "Req2"))],
        ["C | Req0.D0", *seq("Req0", 1, 7), "Req0.D7 | Req1.D0", *seq("Req1", 1, 7), "C | Req1.D7",
         *seq("Req2", 0, 8)])
    assert len(flits) == 13 and efficiency(flits) == pytest.approx(768 / 832)


def _cwf(tag):
    return wf(tag)


def test_table_5_17_compressed_writefulls():
    flits, _ = run_table(
        [C(FC(0), S(2, wrsp(10), "CWRA", cmp=True), S(3, wrsp(11), "CWRB", cmp=True),
           S(4, _cwf(0), "Req0", cmp=True), S(6, _cwf(1), "Req1", cmp=True)),
         C(FC(0), S(2, wrsp(12), "CWRC", cmp=True), S(3, wrsp(13), "CWRD", cmp=True),
           S(4, _cwf(2), "Req2", cmp=True), S(6, _cwf(3), "Req3", cmp=True))],
        ["C | Req0.D0", *seq("Req0", 1, 7), "Req0.D7 | Req1.D0", *seq("Req1", 1, 7), "C | Req1.D7",
         *seq("Req2", 0, 8), *seq("Req3", 0, 8)])
    assert len(flits) == 17 and efficiency(flits) == pytest.approx(1024 / 1088)


def test_table_5_18_maximum_efficiency_writefulls():
    flits, _ = run_table(
        [C(S(0, _cwf(0), "Req0", cmp=True), S(2, wrsp(10), "CWRA", cmp=True), S(3, wrsp(11), "CWRB", cmp=True),
           S(4, _cwf(1), "Req1", cmp=True), S(6, _cwf(2), "Req2", cmp=True)),
         C(FC(0), S(1, wrsp(12), "CWRC", cmp=True), S(2, wrsp(13), "CWRD", cmp=True),
           S(3, wrsp(14), "CWRE", cmp=True), S(4, _cwf(3), "Req3", cmp=True), S(6, _cwf(4), "Req4", cmp=True))],
        ["C | Req0.D0", *seq("Req0", 1, 7), "Req0.D7 | Req1.D0", *seq("Req1", 1, 7), "Req1.D7 | Req2.D0",
         *seq("Req2", 1, 7), "C | Req2.D7", *seq("Req3", 0, 8), *seq("Req4", 0, 8)])
    assert len(flits) == 21 and efficiency(flits) == pytest.approx(1280 / 1344)


def test_table_5_19_maximum_efficiency_writefulls_with_auth():
    flits, _ = run_table(
        [C(FC(0), S(2, wrsp(10), "CWRA", cmp=True), S(3, wrsp(11), "CWRB", cmp=True),
           S(4, _cwf(0), "Req0", cmp=True), S(6, _cwf(1), "Req1", cmp=True))],
        ["C | AUTH", *seq("Req0", 0, 8), *seq("Req1", 0, 8)], auth=True)
    assert len(flits) == 9 and efficiency(flits) == pytest.approx(512 / 576)


def test_table_5_20_maximum_efficiency_reads():
    crr = [rrsp(20 + i) for i in range(5)]
    flits, _ = run_table(
        [C(FC(0), S(1, crr[0], "Rsp0", cmp=True), S(2, crr[1], "Rsp1", cmp=True), S(3, crr[2], "Rsp2", cmp=True),
           S(4, rd(0), "ReqA", cmp=True), S(6, rd(1), "ReqB", cmp=True)),
         C(S(0, rd(2), "ReqC", cmp=True), S(2, crr[3], "Rsp3", cmp=True), S(3, crr[4], "Rsp4", cmp=True),
           S(4, rd(3), "ReqD", cmp=True), S(6, rd(4), "ReqE", cmp=True))],
        ["C | Rsp0.D0", *seq("Rsp0", 1, 7), "Rsp0.D7 | Rsp1.D0", *seq("Rsp1", 1, 7), "Rsp1.D7 | Rsp2.D0",
         *seq("Rsp2", 1, 7), "C | Rsp2.D7", *seq("Rsp3", 0, 8), *seq("Rsp4", 0, 8)])
    assert len(flits) == 21 and efficiency(flits) == pytest.approx(1280 / 1344)


def test_table_5_21_maximum_efficiency_reads_with_auth():
    run_table(
        [C(FC(0), S(2, rrsp(20), "Rsp0", cmp=True), S(3, rrsp(21), "Rsp1", cmp=True),
           S(4, rd(0), "ReqA", cmp=True), S(6, rd(1), "ReqB", cmp=True))],
        ["C | AUTH", *seq("Rsp0", 0, 8), *seq("Rsp1", 0, 8)], auth=True)


def test_table_5_22_mixed_reads_and_writes():
    flits, _ = run_table(
        [C(S(0, rd(0), "CRdReq0", cmp=True), S(2, rrsp(20), "RspA", cmp=True), S(3, wrsp(21), "CWrRspB", cmp=True),
           S(4, _cwf(1), "Req1", cmp=True), S(6, _cwf(2), "Req2", cmp=True)),
         C(FC(0), S(1, rrsp(22), "RspC", cmp=True), S(2, wrsp(23), "CWrRspD", cmp=True),
           S(3, wrsp(24), "CWrRspE", cmp=True), S(4, rd(3), "CRdReq3", cmp=True), S(6, _cwf(4), "Req4", cmp=True))],
        ["C | RspA.D0", *seq("RspA", 1, 7), "RspA.D7 | Req1.D0", *seq("Req1", 1, 7), "Req1.D7 | Req2.D0",
         *seq("Req2", 1, 7), "C | Req2.D7", *seq("RspC", 0, 8), *seq("Req4", 0, 8)])
    assert len(flits) == 21 and efficiency(flits) == pytest.approx(1280 / 1344)


# ---------------------------------------------------------------- 5.6 address cache
def test_table_5_23_cload_is_visible_within_the_same_control_hf():
    # No preloading: Req1..Req3 can only decode because Req0's CLOAD=1 loads the Rx cache first.
    a = BASE + 0x1_0000  # "Rd A" region
    run_table([C(S(0, rd(0, 256, a), "Req0", cload=1, cway=2), S(4, rd(1, 64, a), "Req1", cmp=True, cway=2),
                 S(6, rd(2, 64, a + 64), "Req2", cmp=True, cway=2)),
               C(S(0, rd(3, 128, a + 128), "Req3", cmp=True, cway=2))],
              ["C | NOP", "C | NOP"], preload=False)


# ---------------------------------------------------------------- 5.7 source rate limits
def _req_counts(issues, nflits):
    lim, out = RateLimiter(4), []
    for f in range(nflits):
        out.append(lim.allow(f))
        lim.issue(f, issues.get(f, 0))
    return out


def test_table_5_24_request_count_without_data():
    assert _req_counts({0: 4, 1: 1, 2: 1, 3: 0, 4: 2, 5: 1}, 6) == [4, 1, 1, 1, 2, 1]
    run_table([C(*(S(2 * i, rd(i, 64), f"Req{i}", cmp=True) for i in range(4))),
               C(S(4, rd(4, 64), "Req4", cmp=True)), C(S(0, rd(5, 64), "Req5", cmp=True)), None,
               C(S(2, rd(6, 64), "Req6", cmp=True), S(4, rd(7), "Req7")), C(S(4, rd(8), "Req8"))],
              ["C | NOP"] * 3 + ["NOP | NOP"] + ["C | NOP"] * 2)


def test_table_5_25_request_count_with_data():
    assert _req_counts({0: 4}, 6) == [4, 1, 2, 3, 4, 4]
    run_table([C(S(0, wf(0, 1), "Req0", cmp=True), S(2, wf(1, 1), "Req1", cmp=True),
                 S(4, wr(2, 1), "Req2", cmp=True), S(6, wr(3, 1), "Req3", cmp=True))],
              ["C | Req0.D0", "Req0.D1 | Req1.D0", "Req1.D1 | Req2.D0", "Req2.D1 | Req2.BE",
               "Req3.D0 | Req3.D1", "NOP | Req3.BE"])
