"""Unit tests of the VIP's pure rules (no simulator): geometry, field legality, parity, atomics, ordering."""
from types import SimpleNamespace as NS

from ualink._gen import ReqCmd, UpliOrigdata, UpliReq

from ualink_vip.checks import RULES
from ualink_vip.env.ordering import OrderTracker
from ualink_vip.upli import rules
from ualink_vip.upli.items import UpliReqItem


def req(**kw):
    f = dict(port_id=0, asi=0, auth_tag=0, src_phys_acc_id=7, dst_phys_acc_id=1, tag=0, num_beats=0, addr=0,
             cmd=ReqCmd.READ, len=15, attr=0xFF, meta_data=0, vc=0, pool=0)
    f.update(kw)
    return UpliReq(**f)


def ids(errs):
    return sorted({r for r, _ in errs})


def test_rule_ids_known():
    for e in ("UPLI-REQ-1", "UPLI-ATOM-1", "UPLI-PAR-2", "UPLI-ORD-1", "UPLI-CR-4",
              "TL-FLIT-1", "COLL-RSP-1", "COLL-REP-1", "COLL-MEM-1", "COLL-BLK-1", "COLL-BLK-2"):
        assert e in RULES


def test_coll_checker_rules_report_cleanly():
    import logging
    from ualink_vip.checks import Checker

    chk = Checker(logging.getLogger("test_coll"), "collectives")
    for rule in ("COLL-RSP-1", "COLL-REP-1", "COLL-MEM-1", "COLL-BLK-1", "COLL-BLK-2"):
        chk.fail(rule, f"injected {rule}")
    assert len(chk.errors) == 5
    for rule, msg in zip(("COLL-RSP-1", "COLL-REP-1", "COLL-MEM-1", "COLL-BLK-1", "COLL-BLK-2"), chk.errors):
        assert f"[{rule}]" in msg


def test_tl_flit_checker():
    import logging
    from ualink.tl import AddrCache, ControlHF, Flit, ListSource, PackerConfig, Slot, TlReq, TlTxPacker, TxSequencer
    from ualink_vip.checks import Checker
    from ualink_vip.tlflit import TlFlitChecker

    # Valid TL stream passes both standard and auth modes
    for auth in (False, True):
        chk = Checker(logging.getLogger("test_tl"), "tl")
        tc = TlFlitChecker("a0", chk, auth=auth, rows=16)
        pk = TlTxPacker(PackerConfig(auth=auth), AddrCache(rows=16))
        pk.push_req(TlReq(cmd=ReqCmd.READ, tag=1, addr=0x1000, len=15, attr=0xFF, dst=1, src=2,
                          auth_tag=0x1234 if auth else 0))
        for f in TxSequencer(pk, auth=auth).run():
            tc.flit(f.raw, int(f.m0) | (int(f.m1) << 1))
        assert chk.errors == []
        assert tc.flits > 0

    # Non-zero upper HF without data (violates mandatory NOP) is caught as TL-FLIT-1
    chk = Checker(logging.getLogger("test_tl_bad"), "tl")
    tc = TlFlitChecker("a0", chk, auth=False, rows=16)
    r = TlReq(cmd=ReqCmd.READ, tag=1, addr=0x1000, len=15, attr=0xFF, dst=1, src=2)
    f0 = TxSequencer(ListSource([ControlHF([Slot(4, r.to_unc_field(), [], 0, "R", r)])])).run()[0]
    bad = Flit.of(f0.lower, 1)
    tc.flit(bad.raw, 0)
    assert len(chk.errors) == 1 and "[TL-FLIT-1]" in chk.errors[0]


def test_geometry():
    assert rules.beats_for(0x100, 15) == 1
    assert rules.beats_for(0x104, 15) == 2          # 64 B starting at byte 4: two beats
    assert rules.beats_for(0x13C, 0) == 1
    assert rules.range_be(0x104, 0, 0) == 0xF0
    assert rules.range_be(0x13C, 1, 0) == 0xF << 60 and rules.range_be(0x13C, 1, 1) == 0xF
    # ReqAttr first / last DW byte enables
    assert rules.read_be(0x100, 1, 0x31, 0) == 0x31
    assert rules.read_be(0x100, 0, 0x05, 0) == 0x5


def test_legal_requests():
    assert rules.req_errors(req()) == []
    assert rules.req_errors(req(addr=0x1C4, len=14)) == []                         # ends at 0x200
    assert rules.req_errors(req(cmd=ReqCmd.WRITE, addr=0x104, len=15, num_beats=1, attr=0)) == []
    assert rules.req_errors(req(cmd=ReqCmd.WRITE_FULL, addr=0x140, len=31, num_beats=1, attr=0)) == []
    assert rules.req_errors(req(cmd=ReqCmd.BLOCK_READ, addr=0x300, len=63)) == []
    cas = rules.atomic_attr(2, 8)
    assert rules.req_errors(req(cmd=ReqCmd.ATOMIC_R, addr=0x1E0, len=15, attr=cas)) == []   # 32 B target


def test_illegal_requests():
    assert ids(rules.req_errors(req(addr=0x102))) == ["UPLI-REQ-1"]
    assert ids(rules.req_errors(req(addr=0x1C0, len=31))) == ["UPLI-REQ-2"]
    assert ids(rules.req_errors(req(num_beats=1))) == ["UPLI-REQ-3"]
    assert ids(rules.req_errors(req(cmd=ReqCmd.WRITE, addr=0x104, len=15, num_beats=0, attr=0))) == ["UPLI-REQ-3"]
    assert "UPLI-REQ-4" in ids(rules.req_errors(req(cmd=ReqCmd.WRITE_FULL, addr=0x104, len=15, attr=0)))
    assert ids(rules.req_errors(req(cmd=ReqCmd.BLOCK_READ, addr=0x300, len=63, attr=0))) == ["UPLI-REQ-4"]
    assert ids(rules.req_errors(req(cmd=0x01))) == ["UPLI-REQ-5"]
    assert ids(rules.req_errors(req(auth_tag=3))) == ["UPLI-REQ-6"]
    assert rules.req_errors(req(auth_tag=3), auth=True) == []
    a8 = rules.atomic_attr(0, 8)
    assert ids(rules.req_errors(req(cmd=ReqCmd.ATOMIC_NR, addr=0x104, len=1, attr=a8))) == ["UPLI-ATOM-1"]


def test_byte_enables():
    w = req(cmd=ReqCmd.WRITE, addr=0x104, len=0, attr=0)
    assert rules.orig_be_errors(w, 0, 0xF0) == [] and rules.orig_be_errors(w, 0, 0x0) == []
    assert ids(rules.orig_be_errors(w, 0, 0x1F0)) == ["UPLI-WBE-1"]
    f = req(cmd=ReqCmd.WRITE_FULL, addr=0x100, len=15, attr=0)
    assert ids(rules.orig_be_errors(f, 0, rules.ALL_BE ^ 1)) == ["UPLI-WBE-1"]
    a = req(cmd=ReqCmd.ATOMIC_R, addr=0x100, len=15, attr=rules.atomic_attr(0, 8))
    assert rules.orig_be_errors(a, 0, 0xFF00) == []
    assert ids(rules.orig_be_errors(a, 0, 0x0F00)) == ["UPLI-ATOM-1"]


def test_status():
    assert rules.rd_status_error(5, ReqCmd.READ)[0] == "UPLI-RSP-1"
    assert rules.rd_status_error(rules.INC_MIXED, ReqCmd.READ)[0] == "UPLI-RSP-1"
    assert rules.rd_status_error(rules.INC_MIXED, ReqCmd.BLOCK_READ) is None
    assert rules.wr_status_error(0, ReqCmd.WRITE) is None


def test_parity():
    h = req(tag=1)
    p = rules.req_par(h, True)
    assert p & 1 == 1 and (p >> 1) & 1 == 1 and (p >> 2) & 1 == 0
    b = UpliOrigdata(port_id=0, data=1 | (3 << 64), byte_en=1, offset=0, last=1, error=0, vc=0, pool=0)
    q = rules.orig_par(b, True)
    assert (q >> 3) & 0xFF == 0b01 and (q >> 2) & 1 == 1 and (q >> 1) & 1 == 1
    assert rules.credit_par(0) == 0
    assert rules.credit_par(1 << 20 | 1) == 0b11     # one Vld, Num = 1


def test_vip_atomic():
    line = 5 | (7 << 32)
    add4 = rules.atomic_attr(0, 4)
    assert rules.vip_atomic(line, 0x100, add4, 3, 0xF) == 8 | (7 << 32)
    swap8 = rules.atomic_attr(1, 8)
    assert rules.vip_atomic(line, 0x100, swap8, 9, 0xFF) == 9
    cas4 = rules.atomic_attr(2, 4)
    data = 5 | (11 << 256)                            # compare 5, swap 11 (lanes 32..)
    assert rules.vip_atomic(line, 0x100, cas4, data, rules.ALL_BE) == 11 | (7 << 32)
    assert rules.vip_atomic(line, 0x100, rules.atomic_attr(3, 4), 0, 0xF) is None
    assert rules.vip_atomic(line, 0x100, rules.atomic_attr(0, 2), 0, 0xF) is None


def _it(addr, data, vc=0, src=7, dst=1):
    it = UpliReqItem("t", cmd=ReqCmd.WRITE_FULL, addr=addr, vc=vc, dst_id=dst)
    it.src_id = src
    it.beats = [NS(data=data, byte_en=rules.ALL_BE)]
    return it


def test_ordering():
    t = OrderTracker("region")
    a, b, c = _it(0x100, 1), _it(0x140, 2), _it(0x200, 3)
    for x in (a, b, c):
        t.ingress(x)
    assert t.egress(c) == []                          # other region: may pass
    assert [r for r, _ in t.egress(b)] == ["UPLI-ORD-1"]   # overtook a in its region
    assert t.egress(a) == []
    assert t.leftover() == []
    assert [r for r, _ in t.egress(_it(0x100, 9))] == ["UPLI-ORD-1"]
    s = OrderTracker("all")
    s.ingress(a)
    s.ingress(c)
    assert s.egress(c) != []                          # SO mode: everything in order
    assert [r for r, _ in s.leftover()] == ["UPLI-ORD-1"]  # a never left
