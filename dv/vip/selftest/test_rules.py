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
              "DL-MSG-1", "DL-SEQ-1",
              "TL-FLIT-1", "TL-INIT-1", "TL-FC-1", "TL-DRAIN-1",
              "SEC-WIRE-1", "SEC-WIRE-2",
              "RS-TX-1", "RS-TX-2", "RS-TX-3", "RS-TX-4",
              "PCS-TX-1", "PCS-TX-2", "PCS-TX-3", "PCS-TX-4",
              "APB-1", "APB-2", "APB-3",
              "COLL-RSP-1", "COLL-REP-1", "COLL-MEM-1", "COLL-BLK-1", "COLL-BLK-2"):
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
    from ualink._gen import TlMsg
    from ualink.sec.engine import sec_tag
    from ualink.sec.fields import KEYROLL_RDRSP, KEYROLL_REQ
    from ualink.tl import (AddrCache, ControlHF, Flit, ListSource, PackerConfig, Slot, TlMessage, TlReq, TlRsp,
                           TlTxPacker, TxSequencer)
    from ualink_vip.checks import Checker
    from ualink_vip.tlflit import TlFlitChecker

    # Valid TL stream with INIT_CREDIT_DONE passes both standard and auth modes
    for auth in (False, True):
        chk = Checker(logging.getLogger("test_tl"), "tl")
        tc = TlFlitChecker("a0", chk, auth=auth, rows=16)
        pk = TlTxPacker(PackerConfig(auth=auth, send_init=True), AddrCache(rows=16))
        pk.push_req(TlReq(cmd=ReqCmd.READ, tag=1, addr=0x1000, len=15, attr=0xFF, dst=1, src=2,
                          auth_tag=0x1234 if auth else 0))
        for f in TxSequencer(pk, auth=auth).run():
            tc.flit(f.raw, int(f.m0) | (int(f.m1) << 1))
        tc.end_check()
        assert chk.errors == []
        assert tc.flits > 0 and tc.init_seen

    # TL-FLIT-1: non-zero upper HF without data (violates mandatory NOP)
    chk = Checker(logging.getLogger("test_tl_bad"), "tl")
    tc = TlFlitChecker("a0", chk, auth=False, rows=16, expect_init=False)
    r = TlReq(cmd=ReqCmd.READ, tag=1, addr=0x1000, len=15, attr=0xFF, dst=1, src=2)
    f0 = TxSequencer(ListSource([ControlHF([Slot(4, r.to_unc_field(), [], 0, "R", r)])])).run()[0]
    tc.flit(Flit.of(f0.lower, 1).raw, 0)
    assert len(chk.errors) == 1 and "[TL-FLIT-1]" in chk.errors[0]

    # TL-INIT-1: transaction before INIT_CREDIT_DONE and undefined message type
    chk = Checker(logging.getLogger("test_tl_init"), "tl")
    tc = TlFlitChecker("a0", chk, auth=False, rows=16, expect_init=True)
    tc.flit(f0.raw, 0)
    assert any("[TL-INIT-1]" in e for e in chk.errors)
    chk2 = Checker(logging.getLogger("test_tl_msg"), "tl")
    tc2 = TlFlitChecker("a0", chk2, auth=False, rows=16, expect_init=False)
    bad_msg = Flit.of(TlMessage(0x55).pack(), 0, m0=True)
    tc2.flit(bad_msg.raw, 1)
    assert any("[TL-INIT-1]" in e for e in chk2.errors)

    # TL-DRAIN-1: truncated multi-HF write left open at end_check
    chk = Checker(logging.getLogger("test_tl_drain"), "tl")
    tc = TlFlitChecker("a0", chk, auth=False, rows=16, expect_init=False)
    w = TlReq(cmd=ReqCmd.WRITE_FULL, tag=2, addr=0x1000, len=15, attr=0, dst=1, src=2, data=[0xAA])
    flits = TxSequencer(ListSource([ControlHF([Slot(4, w.to_unc_field(), w.data_hfs(), 0, "W", w)])])).run()
    tc.flit(flits[0].raw, int(flits[0].m0) | (int(flits[0].m1) << 1))
    tc.end_check()
    assert any("[TL-DRAIN-1]" in e for e in chk.errors)

    # TL-FC-1: illegal credit return (zero count)
    chk = Checker(logging.getLogger("test_tl_fc"), "tl")
    tc = TlFlitChecker("a0", chk, auth=False, rows=16, expect_init=False)
    tc.dec.credits.append(NS(cls="req_cmd", vc=0, count=0))
    tc._check_new()
    assert any("[TL-FC-1]" in e for e in chk.errors)

    # SEC-WIRE-1: reserved SEC tag on non-WriteMsg command
    chk = Checker(logging.getLogger("test_sec1"), "tl")
    tc = TlFlitChecker("a0", chk, auth=True, rows=16, expect_init=False)
    bad_kr = TlReq(cmd=ReqCmd.READ, tag=sec_tag(0, KEYROLL_REQ), addr=0x1000, len=15, attr=0xFF, dst=1, src=2,
                   auth_tag=0xABCD)
    for f in TxSequencer(ListSource([ControlHF([Slot(4, bad_kr.to_unc_field(), [], bad_kr.auth_tag, "K", bad_kr)])]),
                         auth=True).run():
        tc.flit(f.raw, int(f.m0) | (int(f.m1) << 1))
    assert any("[SEC-WIRE-1]" in e for e in chk.errors)

    # SEC-WIRE-1: INC KeyRoll (Attr[1]) exactly on the link KeyRolls an accelerator sends to a switch (8.7)
    for to_sw, idx, attr, ok in ((True, 20, 2, True), (True, 20, 0, False), (True, 0, 2, False), (True, 0, 1, True),
                                 (False, 20, 2, False), (False, 20, 1, True), (True, 20, 3, True), (False, 0, 4, False)):
        chk = Checker(logging.getLogger("test_sec1b"), "tl")
        tc = TlFlitChecker("a0", chk, auth=True, rows=16, expect_init=False, to_switch=to_sw)
        tc._check_sec_req(NS(tag=sec_tag(idx, KEYROLL_REQ), cmd=ReqCmd.UPLI_WRITE_MSG, metadata=KEYROLL_REQ,
                             numbeats=0, data=[0], attr=attr))
        assert (not chk.errors) == ok, (to_sw, idx, attr)

    # SEC-WIRE-2: KEYROLL_RDRSP answered on WrRsp instead of RdRsp
    chk = Checker(logging.getLogger("test_sec2"), "tl")
    tc = TlFlitChecker("a0", chk, auth=True, rows=16, expect_init=False)
    bad_rsp = TlRsp(is_read=False, tag=sec_tag(0, KEYROLL_RDRSP), status=0, dst=1, src=2, auth_tag=0x1234)
    for f in TxSequencer(ListSource([ControlHF([Slot(0, bad_rsp.to_unc_field(), [], bad_rsp.auth_tag, "R", bad_rsp)])]),
                         auth=True).run():
        tc.flit(f.raw, int(f.m0) | (int(f.m1) << 1))
    assert any("[SEC-WIRE-2]" in e for e in chk.errors)


def test_dl_msg_and_seq_checker():
    import logging
    from ualink._gen import DlMcmd, DlOp
    from ualink.dl.flit import DlFlit, FlitHdr, SegHdr, msg
    from ualink_vip.checks import Checker
    from ualink_vip.dl import DlTxChecker

    # Valid CHANNEL message + payload seq 1 passes
    chk = Checker(logging.getLogger("test_dl_ok"), "dl")
    dc = DlTxChecker("a0", chk)
    sec = [0] * 157
    sec[0] = msg("CHANNEL", command=int(DlMcmd.REQUEST), target=0b1000)
    sh = [SegHdr(alt=True).pack()] + [0] * 4
    dc.flit(DlFlit(FlitHdr(DlOp.ORG, True, seq=1), sh, sec).to_bytes())
    assert chk.errors == []

    # DL-MSG-1: undefined message DWord
    chk = Checker(logging.getLogger("test_dl_msg"), "dl")
    dc = DlTxChecker("a0", chk)
    sec = [0] * 157
    sec[0] = 0x0000_00F0
    dc.flit(DlFlit(FlitHdr(DlOp.ORG, True, seq=1), sh, sec).to_bytes())
    assert any("[DL-MSG-1]" in e for e in chk.errors)

    # DL-SEQ-1: command flit with illegal ack_req_seq = 0 and explicit flit with seq = 0
    chk = Checker(logging.getLogger("test_dl_seq"), "dl")
    dc = DlTxChecker("a0", chk)
    dc.flit(DlFlit(FlitHdr(DlOp.REQ, False, seq=1, ack_req_seq=0)).to_bytes())
    assert any("[DL-SEQ-1]" in e for e in chk.errors)
    chk2 = Checker(logging.getLogger("test_dl_seq2"), "dl")
    dc2 = DlTxChecker("a0", chk2)
    dc2.flit(DlFlit(FlitHdr(DlOp.ORG, False, seq=0)).to_bytes())
    assert any("[DL-SEQ-1]" in e for e in chk2.errors)


def test_rs_tx_checker():
    import logging
    from ualink.pl.rs import K_IDLE, SH_CTRL, SH_DATA, ctrl_flit, flit_blocks
    from ualink_vip.checks import Checker
    from ualink_vip.pl import RsTxChecker

    # Valid AM control flit + valid data flit pass
    chk = Checker(logging.getLogger("test_rs_ok"), "rs")
    rc = RsTxChecker("a0", chk)
    am_f = ctrl_flit(K_IDLE, start=True, mark=0)
    for w in range(10):
        rc.word(am_f[8 * w:8 * w + 8], w == 0, True)
    data_f = flit_blocks(bytes(640))
    for w in range(10):
        rc.word(data_f[8 * w:8 * w + 8], w == 0, False)
    assert chk.errors == [] and rc.am_flits == 1 and rc.data_flits == 1

    # RS-TX-1: invalid sync header 0b00
    chk = Checker(logging.getLogger("test_rs1"), "rs")
    bad = list(data_f)
    bad[5] = (0, 0)
    RsTxChecker("a0", chk).check_flit(bad, am=False)
    assert any("[RS-TX-1]" in e for e in chk.errors)

    # RS-TX-2: undefined control block type 0xAA
    chk = Checker(logging.getLogger("test_rs2"), "rs")
    bad = list(am_f)
    bad[10] = (SH_CTRL, 0xAA)
    RsTxChecker("a0", chk).check_flit(bad, am=True)
    assert any("[RS-TX-2]" in e for e in chk.errors)

    # RS-TX-3: mixed data and control blocks in one flit
    chk = Checker(logging.getLogger("test_rs3"), "rs")
    bad = list(data_f)
    bad[12] = am_f[12]
    RsTxChecker("a0", chk).check_flit(bad, am=False)
    assert any("[RS-TX-3]" in e for e in chk.errors)

    # RS-TX-4: am asserted on a data flit
    chk = Checker(logging.getLogger("test_rs4"), "rs")
    RsTxChecker("a0", chk).check_flit(data_f, am=True)
    assert any("[RS-TX-4]" in e for e in chk.errors)


def test_pcs_tx_checker():
    import logging
    from ualink.pl.pcs_phy import PcsTx, cw_words
    from ualink.pl.rs import K_IDLE, ctrl_flit, flit_blocks
    from ualink_vip.checks import Checker
    from ualink_vip.pl import PcsTxChecker

    # Valid AM codeword + valid data codeword pass RS(544,514), AM pattern, 256b/257b, scrambler, and RS checks
    chk = Checker(logging.getLogger("test_pcs_ok"), "pcs")
    pc = PcsTxChecker("a", 1, chk)
    tx = PcsTx()
    for blks, am in ((ctrl_flit(K_IDLE, start=True, mark=0), True), (flit_blocks(bytes(640)), False)):
        cw = tx.codeword(blks, am)
        for w in cw_words(cw):
            pc.word(0, w)
    assert chk.errors == [] and pc.cws[0] == 2 and pc.ams[0] == 1 and pc.rs[0].data_flits == 1

    # PCS-TX-1: corrupted parity bit fails RS(544,514) check
    chk = Checker(logging.getLogger("test_pcs1"), "pcs")
    pc = PcsTxChecker("a", 1, chk)
    bad_cw = PcsTx().codeword(flit_blocks(bytes(640)), False) ^ (1 << 5400)
    for w in cw_words(bad_cw):
        pc.word(0, w)
    assert any("[PCS-TX-1]" in e for e in chk.errors)

    # PCS-TX-2: bad AM lane complement byte (re-encoded with valid FEC so PCS-TX-1 passes and PCS-TX-2 catches it)
    from ualink.pl import fec
    chk = Checker(logging.getLogger("test_pcs2"), "pcs")
    pc = PcsTxChecker("a", 1, chk)
    cw_am = PcsTx().codeword(ctrl_flit(K_IDLE, start=True, mark=0), True)
    # flip B3 of lane 1 (not in POST_MASK, so is_marker stays True, but exact AM check catches it)
    msg_bad = (cw_am ^ (1 << (64 + 24))) & ((1 << 5140) - 1)
    cw_bad_am = fec.syms_to_bits(fec.encode(fec.bits_to_syms(msg_bad, fec.K)))
    for w in cw_words(cw_bad_am):
        pc.word(0, w)
    assert any("[PCS-TX-2]" in e for e in chk.errors)

    # PCS-TX-3: valid FEC codeword whose 257-bit block has contradictory header (bit0=0 control, bits[4:1]=0xF all data)
    chk = Checker(logging.getLogger("test_pcs3"), "pcs")
    pc = PcsTxChecker("a", 1, chk)
    cw_bad_x = fec.syms_to_bits(fec.encode(fec.bits_to_syms(0b11110, fec.K)))
    for w in cw_words(cw_bad_x):
        pc.word(0, w)
    assert any("[PCS-TX-3]" in e for e in chk.errors)

    # PCS-TX-4: out-of-order TDM port_id
    chk = Checker(logging.getLogger("test_pcs4"), "pcs")
    pc = PcsTxChecker("a", 2, chk)
    pc.word(0, 0)
    pc.word(0, 0)
    assert any("[PCS-TX-4]" in e for e in chk.errors)


def test_apb_checker():
    import logging
    from ualink_vip.apb import ApbChecker
    from ualink_vip.checks import Checker

    # Valid setup -> access (1 wait state) -> ready with pslverr passes
    chk = Checker(logging.getLogger("test_apb_ok"), "apb")
    ac = ApbChecker("a_apb", chk)
    ac.sample(1, 0, 1, 0x10, 0xDEAD, 0, 0)
    ac.sample(1, 1, 1, 0x10, 0xDEAD, 0, 0)
    ac.sample(1, 1, 1, 0x10, 0xDEAD, 1, 1)
    ac.sample(0, 0, 0, 0, 0, 0, 0)
    assert chk.errors == [] and ac.xfers == 1 and ac.slverrs == 1

    # APB-1: penable without psel
    chk = Checker(logging.getLogger("test_apb1"), "apb")
    ApbChecker("a_apb", chk).sample(0, 1, 0, 0, 0, 0, 0)
    assert any("[APB-1]" in e for e in chk.errors)

    # APB-2: paddr changes between setup and access
    chk = Checker(logging.getLogger("test_apb2"), "apb")
    ac = ApbChecker("a_apb", chk)
    ac.sample(1, 0, 0, 0x10, 0, 0, 0)
    ac.sample(1, 1, 0, 0x14, 0, 1, 0)
    assert any("[APB-2]" in e for e in chk.errors)

    # APB-3: pslverr during setup phase
    chk = Checker(logging.getLogger("test_apb3"), "apb")
    ApbChecker("a_apb", chk).sample(1, 0, 0, 0x10, 0, 1, 1)
    assert any("[APB-3]" in e for e in chk.errors)


def test_b2b_peers_vip2vip():
    """Pure-Python VIP-to-VIP round-trip of TlPeer, DlPeer, RsPeer, and PlPeer with full-stack checkers."""
    import logging
    from ualink._gen import UpliOrigdata, UpliWrrsp
    from ualink_vip.b2b import DlPeer, PlPeer, RsPeer, TlPeer
    from ualink_vip.checks import Checker
    from ualink_vip.dl import DlTxChecker
    from ualink_vip.pl import PcsTxChecker, RsTxChecker
    from ualink_vip.tlflit import TlFlitChecker

    w_hdr = req(cmd=ReqCmd.WRITE_FULL, addr=0x100, len=15, num_beats=0, attr=0, tag=3, dst_phys_acc_id=9, src_phys_acc_id=5)
    w_beat = UpliOrigdata(port_id=0, data=0xDEAD_BEEF_CAFE_BABE, byte_en=rules.ALL_BE, offset=0, last=1, error=0, vc=0, pool=0)
    w_rsp = UpliWrrsp(port_id=0, auth_tag=0, src_phys_acc_id=9, dst_phys_acc_id=5, tag=3, status=0, rsp_type=0, vc=0, pool=0)

    # 1. TlPeer <-> TlPeer
    chk = Checker(logging.getLogger("b2b_tl"), "tl")
    a, b = TlPeer("a"), TlPeer("b")
    tc_a, tc_b = TlFlitChecker("a", chk), TlFlitChecker("b", chk)
    a.push_req(w_hdr, [w_beat])
    for _ in range(40):
        fa, fb = a.pop_tx_flit(), b.pop_tx_flit()
        if fa:
            tc_a.flit(*fa)
            b.push_rx_flit(*fa)
        if fb:
            tc_b.flit(*fb)
            a.push_rx_flit(*fb)
        while b.out_reqs:
            got_h, got_b = b.out_reqs.popleft()
            assert got_h.tag == 3 and got_b[0].data == w_beat.data
            b.push_rsp(w_rsp)
    assert a.out_rsps and a.out_rsps.popleft().tag == 3
    tc_a.end_check()
    tc_b.end_check()
    assert chk.errors == []

    # 2. DlPeer <-> DlPeer
    chk = Checker(logging.getLogger("b2b_dl"), "dl")
    a, b = DlPeer("a"), DlPeer("b")
    dc_a = DlTxChecker("a", chk, tl_chk=TlFlitChecker("a", chk))
    dc_b = DlTxChecker("b", chk, tl_chk=TlFlitChecker("b", chk))
    a.tl.push_req(w_hdr, [w_beat])
    for t in range(80):
        _, fa = a.tx_flit(t % 4 == 0)
        _, fb = b.tx_flit(t % 4 == 0)
        if fa:
            dc_a.flit(fa)
            b.rx_flit(fa)
        if fb:
            dc_b.flit(fb)
            a.rx_flit(fb)
        while b.tl.out_reqs:
            got_h, got_b = b.tl.out_reqs.popleft()
            assert got_h.tag == 3 and got_b[0].data == w_beat.data
            b.tl.push_rsp(w_rsp)
    assert a.link_up and b.link_up and a.tl.out_rsps and a.tl.out_rsps.popleft().tag == 3
    dc_a.end_check()
    dc_b.end_check()
    assert chk.errors == []

    # 3. RsPeer <-> RsPeer
    chk = Checker(logging.getLogger("b2b_rs"), "rs")
    a, b = RsPeer("a"), RsPeer("b")
    rc_a, rc_b = RsTxChecker("a", chk), RsTxChecker("b", chk)
    a.tl.push_req(w_hdr, [w_beat])
    for _ in range(100):
        ba, ama = a.tx_flit_blocks()
        bb, amb = b.tx_flit_blocks()
        rc_a.check_flit(ba, am=ama)
        rc_b.check_flit(bb, am=amb)
        b.rx_flit_blocks(ba)
        a.rx_flit_blocks(bb)
        while b.tl.out_reqs:
            got_h, got_b = b.tl.out_reqs.popleft()
            assert got_h.tag == 3 and got_b[0].data == w_beat.data
            b.tl.push_rsp(w_rsp)
    assert a.link_up and b.link_up and a.tl.out_rsps and a.tl.out_rsps.popleft().tag == 3
    assert chk.errors == []

    # 4. PlPeer <-> PlPeer
    chk = Checker(logging.getLogger("b2b_pl"), "pl")
    a, b = PlPeer("a"), PlPeer("b")
    pc_a, pc_b = PcsTxChecker("a", 1, chk), PcsTxChecker("b", 1, chk)
    a.tl.push_req(w_hdr, [w_beat])
    for _ in range(100):
        wa, wb = a.tx_cw_words(), b.tx_cw_words()
        for w in wa:
            pc_a.word(0, w)
            b.rx_word(w)
        for w in wb:
            pc_b.word(0, w)
            a.rx_word(w)
        while b.tl.out_reqs:
            got_h, got_b = b.tl.out_reqs.popleft()
            assert got_h.tag == 3 and got_b[0].data == w_beat.data
            b.tl.push_rsp(w_rsp)
    assert a.link_up and b.link_up and a.tl.out_rsps and a.tl.out_rsps.popleft().tag == 3
    assert chk.errors == []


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


def test_full_stack_coverage_merge(tmp_path):
    """Verify every layer coverage collector samples, exports YAML, and merges via covreport."""
    import logging
    from ualink._gen import DlOp, ReqCmd, TlMsg
    from ualink.dl.flit import DlFlit, FlitHdr, SegHdr, msg as dl_msg
    from ualink.inc.block import ControlBlock, alloc_status, invoke_status
    from ualink.pl.pcs_phy import PcsTx, cw_words
    from ualink.pl.rs import IDLE_BLK, RsTx, tx_flit
    from ualink.tl import AddrCache, PackerConfig, TlReq, TlTxPacker, TxSequencer
    from ualink_vip import covreport
    from ualink_vip.apb import ApbChecker
    from ualink_vip.checks import Checker
    from ualink_vip.coll.coverage import CollCoverage
    from ualink_vip.dl import DlTxChecker
    from ualink_vip.pl import PcsTxChecker, RsTxChecker
    from ualink_vip.tlflit import TlFlitChecker

    chk = Checker(logging.getLogger("test_cov"), "cov")
    out = str(tmp_path)

    # 1. TL + SEC coverage via TlFlitChecker
    tc = TlFlitChecker("a0", chk, auth=True, rows=16)
    pk = TlTxPacker(PackerConfig(auth=True, send_init=True), AddrCache(rows=16))
    pk.push_req(TlReq(cmd=ReqCmd.READ, tag=1, addr=0x1000, len=15, attr=0xFF, dst=1, src=2, auth_tag=0x55))
    for f in TxSequencer(pk, auth=True).run():
        tc.flit(f.raw, int(f.m0) | (int(f.m1) << 1))
    tc.cov.export("unit", out)

    # 2. DL coverage via DlTxChecker
    dc = DlTxChecker("a0", chk)
    dc.flit(DlFlit(FlitHdr(DlOp.ORG, False, 1), [0] * 5, [0] * 157).to_bytes())
    sec = [0] * 157
    sec[0] = dl_msg("DEVICE_ID", id=5, dev_type=0, valid=1)
    dc.flit(DlFlit(FlitHdr(DlOp.ORG, True, 1), [SegHdr(alt=True).pack()] + [0] * 4, sec).to_bytes())
    dc.cov.export("unit", out)

    # 3. RS + PCS coverage via RsTxChecker & PcsTxChecker
    rc = RsTxChecker("a0", chk)
    rc.check_flit([IDLE_BLK] * 80, am=False)
    rc.cov.export("unit", out)
    pc = PcsTxChecker("a", 1, chk)
    ptx = PcsTx()
    for w in cw_words(ptx.codeword([IDLE_BLK] * 80, False)):
        pc.word(0, w)
    pc.cov.export("unit", out)

    # 4. Collectives (INC + BC) coverage
    cc = CollCoverage("sw")
    cc.sample_inc_rsp(ReqCmd.READ_REDUCE, "rr", (0 << 7) | 0x00, 0, False)
    cc.sample_bc_req(ReqCmd.BLOCK_COLL_INVOKE, ControlBlock(ctype=0x00).pack())
    cc.sample_block_access(ReqCmd.BLOCK_READ)
    cc.sample_bc_status(alloc_status(0))
    cc.sample_bc_status(invoke_status())
    cc.export("unit", out)

    # 5. APB + CSR coverage via ApbChecker
    ac = ApbChecker("a_apb", chk)
    ac.sample(1, 0, 0, 0x000, 0, 0, 0, 0)
    ac.sample(1, 1, 0, 0x000, 0, 1, 0, 1)
    ac.sample(1, 0, 1, 0xFFC, 0, 0, 0, 2)
    ac.sample(1, 1, 1, 0xFFC, 0, 1, 1, 3)
    ac.cov.export("unit", out)

    assert chk.errors == []
    files = sorted(str(p) for p in tmp_path.glob("*.yml"))
    assert len(files) == 6
    runs, items = covreport.merge(files)
    assert runs == ["unit"]
    md = covreport.report(runs, items)
    for lay in ("| TL |", "| SEC |", "| DL |", "| RS |", "| PCS |", "| INC |", "| BC |", "| APB |", "| CSR |"):
        assert lay in md, f"missing layer {lay} in report:\n{md}"
    c, n = covreport.totals(items)
    assert c > 0 and n > c
    assert covreport.main(files + ["--min-pct", "1"]) == 0
    assert covreport.main(files + ["--min-pct", "99.9"]) == 1

    # Verify VCS URG-style HTML report + optional LCOV RTL info integration
    fake_info = tmp_path / "rtl.info"
    fake_info.write_text("TN:\nSF:/repo/rtl/tl/tl_tx.sv\nDA:1,5\nDA:2,0\nLF:2\nLH:1\nBRF:2\nBRH:1\nend_of_record\n")
    html_dir = tmp_path / "html"
    assert covreport.main(files + ["--html", str(html_dir), "--rtl-info", str(fake_info)]) == 0
    index_html = (html_dir / "index.html").read_text(encoding="utf-8")
    assert "UALink 2.0 Verification Coverage Report" in index_html
    assert "rtl/tl/tl_tx.sv" in index_html
    assert "__COV_DATA__" not in index_html
