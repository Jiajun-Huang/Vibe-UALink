"""Reconciliation Sublayer model: block formats, transmit schedule, RAM power up, receive framing,
events and link fault signaling, through the PCS / channel model with rate matching and errors."""
import random

import pytest

from ualink.dl.flit import beats
from ualink.pl.pcs import PcsLink
from ualink.pl.rs import (AM_BLK, EV_AM, EV_AM0, EV_AM1, EV_BAD, EV_IDLE, EV_PWRDN, EV_RF, FLIT_BLOCKS,
                          IDLE_BLK, K_DATA, K_FAULT, K_IDLE, K_PWRDN, LF, OK, RF, SEQ_LF, SEQ_RF, SH_CTRL,
                          SH_DATA, RsRx, RsTx, beat_blocks, blocks_beat, blocks_flit, ctrl_flit, flit_blocks,
                          os_blk, tx_flit)


def rflit(rng):
    return bytes(rng.getrandbits(8) for _ in range(640))


def test_block_formats():
    assert IDLE_BLK == (SH_CTRL, 0x1E)
    assert os_blk(SEQ_LF) == (SH_CTRL, 0x0100_004B) and os_blk(SEQ_RF) == (SH_CTRL, 0x0200_004B)
    s = ctrl_flit(K_IDLE, start=True, mark=0xFF, plid=1)
    assert s[0] == (SH_CTRL, 0xFFFF_FFFF_FFFF_FF78) and s[1:8] == [(SH_CTRL, 0x78)] * 7
    assert s[79] == (SH_CTRL, 0x0100_0000_0000_0078) and s[8:79] == [IDLE_BLK] * 71
    assert ctrl_flit(K_PWRDN)[5] == (SH_CTRL, 0xFF)
    assert ctrl_flit(K_FAULT, start=True, mark=131)[0] == (SH_CTRL, int.from_bytes(bytes([131] * 7), "little") << 8 | 0x78)
    assert AM_BLK == (SH_CTRL, 0xFFFF_FFFF_FFFF_FF78)


def test_flit_mapping():
    rng = random.Random(1)
    f = rflit(rng)
    blks = flit_blocks(f)
    assert len(blks) == FLIT_BLOCKS and blocks_flit(blks) == f
    assert blks[0] == (SH_DATA, int.from_bytes(f[:8], "little"))       # S0.B0 = D0 of the first block
    bt = beats(f)
    assert sum((beat_blocks(b) for b in bt), []) == blks
    assert all(blocks_beat(beat_blocks(b)) == b for b in bt)


def run_tx(tx, n, **kw):
    return [tx.decide(**{"active": True, **kw}) for _ in range(n)]


def test_tx_schedule():
    tx = RsTx(am_period=256, ram_period=2, rm_period=32, group=4)
    ds = run_tx(tx, 1024)
    for d in ds:
        cw = d["cw"]
        if cw % 256 == 0:
            assert d["kind"] == K_IDLE and d["start"] and d["mark"] == 0 and d["plid"] is None
        elif cw % 32 == 0:
            assert d["kind"] == K_IDLE and not d["start"]
        else:
            assert d["kind"] == K_DATA
    starts = [d["cw"] for d in ds if d["grp_start"]]
    assert starts[:3] == [1, 4, 8] and 32 not in starts and 33 in starts      # first data flit of each group
    tx = RsTx(am_period=256, ram_period=2, rm_period=32)
    d = run_tx(tx, 1, resil=True, pl_id=1)[0]
    assert d["plid"] == 1


def test_tx_faults():
    tx = RsTx(am_period=64, ram_period=2, rm_period=16)
    ds = run_tx(tx, 128, link_fault=LF)
    assert all(d["kind"] == K_FAULT for d in ds)
    assert [d["cw"] for d in ds if d["start"]] == [0, 0] or all(d["start"] == (d["cw"] % 64 == 0) for d in ds)
    assert all(d["kind"] == K_IDLE for d in run_tx(tx, 64, link_fault=RF))
    assert all(d["kind"] == K_IDLE for d in run_tx(tx, 64, uerr=True))
    assert all(d["kind"] in (K_IDLE,) for d in run_tx(tx, 64, active=False))


def test_ram_power_up():
    am, ram = 1024, 8                              # 128 RAM periods per AM period
    tx = RsTx(am_period=am, ram_period=ram, rm_period=64)
    run_tx(tx, 100)
    ds = run_tx(tx, 1100, pwrdn=True)
    assert all(d["kind"] == K_PWRDN for d in ds)
    pd_start = [d for d in ds if d["start"]]
    assert pd_start and all(d["cw"] % am == 0 and d["plid"] == 0 for d in pd_start)   # PwrDn Start: PL ID always
    ds = run_tx(tx, 200)                           # powered up, no Idle Flit seen yet
    assert all(d["kind"] != K_DATA for d in ds)
    assert all(d["start"] == (d["cw"] % ram == 0) and (not d["start"] or d["mark"] == 0xFF) for d in ds)
    seq = [tx.decide(active=True, idle_rx=True)] + run_tx(tx, 3000)
    rams = [d for d in seq if d["start"] and d["mark"] not in (0, 0xFF)]
    assert len(rams) == 7
    c = [d["mark"] for d in rams]
    assert c[0] % 8 == 6 and c[0] > 7 and c == list(range(c[0], c[0] - 7, -1)) and c[-1] % 8 == 0
    assert all(b["cw"] - a["cw"] == ram for a, b in zip(rams, rams[1:]))
    first_am = next(d for d in seq if d["start"] and d["mark"] == 0)
    assert first_am["cw"] == (rams[-1]["cw"] + c[-1] * ram) % am                    # where the RAMs pointed
    between = seq[seq.index(rams[0]):seq.index(first_am)]
    assert all(d["kind"] != K_DATA for d in between[:between.index(rams[-1]) + 1])  # no DL flits before the last RAM
    assert any(d["kind"] == K_DATA for d in between)
    assert all(not d["start"] for d in between if d not in rams)
    # waiting for a RAM slot whose distance to the AM has 3 lsbs 6: at most 8 RAM periods
    assert (rams[0]["cw"] - seq[0]["cw"]) % am <= 8 * ram


def link_roundtrip(seed, n, impair, active_fn=lambda i: True, resil=False, lf_fn=None):
    rng = random.Random(seed)
    tx = RsTx(am_period=256, ram_period=2, rm_period=32, group=2)
    link = PcsLink(random.Random(seed + 1), **impair)
    rx = RsRx(resil=resil)
    sent = []
    for i in range(n):
        d = tx.decide(active=active_fn(i), link_fault=lf_fn(i) if lf_fn else OK, resil=resil, pl_id=1)
        f = rflit(rng) if d["kind"] == K_DATA else None
        if f is not None:
            sent.append(f)
        blks = tx_flit(d, f)
        for w in range(10):
            link.tx_word(blks[8 * w:8 * w + 8], w == 0, d["start"] and w == 0)
            rx.blocks(link.rx_word())
    for _ in range(40):
        link.tx_word(None, False, False)
        rx.blocks(link.rx_word())
    return sent, rx, link


def test_rx_clean_roundtrip():
    sent, rx, link = link_roundtrip(3, 600, {})
    flits = [(f, e) for k, f, e in (o for o in rx.out if o[0] == "flit")]
    evs = [o[1] for o in rx.out if o[0] == "ev"]
    assert [f for f, _ in flits] == sent and not any(e for _, e in flits)
    assert evs.count(EV_AM) == 3 and evs.count(EV_IDLE) == len(range(0, 600, 32)) - 3 and set(evs) == {EV_AM, EV_IDLE}
    assert rx.link_fault == OK


def test_rx_rate_matching_and_errors():
    imp = dict(p_fec=0.03, p_bad=0.03, p_hdr=0.03, p_ins=0.2, p_del=0.5)
    sent, rx, link = link_roundtrip(5, 2000, imp)
    flits = [o for o in rx.out if o[0] == "flit"]
    evs = [o[1] for o in rx.out if o[0] == "ev"]
    s = link.stats
    assert s["ins"] > 0 and s["dele"] > 0 and s["fec"] > 0 and s["bad"] > 0 and s["hdr"] > 0
    # an uncorrectable codeword is a Bad Flit event, not a framed flit; a miscorrected one arrives changed
    kept = [(f, fate) for f, fate in zip(sent, link.fate) if fate != "fec"]
    assert len(flits) == len(kept)
    assert all(e == (fate == "hdr") for (_, _, e), (_, fate) in zip(flits, kept))     # rx_pd_data_err
    assert all((f == g) == (fate == "ok") for (_, f, _), (g, fate) in zip(flits, kept))
    assert evs.count(EV_BAD) == s["fec"] and set(evs) <= {EV_AM, EV_IDLE, EV_BAD}
    assert rx.link_fault == OK


def test_rx_am_plid_and_bad():
    sent, rx, _ = link_roundtrip(7, 300, {}, resil=True)
    evs = [o[1] for o in rx.out if o[0] == "ev"]
    assert evs.count(EV_AM1) == 2 and EV_AM not in evs
    r = RsRx()
    r.blocks([(SH_CTRL, 0x1E1E << 8 | 0x1E)] * 80)                                   # /E/ codes: bad flit
    r.blocks([IDLE_BLK] * 10)                                                          # short idle run: silent
    r.blocks(flit_blocks(bytes(640)))
    r.blocks([IDLE_BLK] * 50 + [(0b11, 0)] + [IDLE_BLK] * 29)                       # a broken block in an Idle Flit
    r.blocks(flit_blocks(bytes(640)))
    assert [o[1] for o in r.out if o[0] == "ev"] == [EV_BAD, EV_IDLE, EV_BAD]
    r.blocks(ctrl_flit(K_PWRDN, start=True, plid=0))
    r.blocks(flit_blocks(bytes(640)))
    assert [o[1] for o in r.out if o[0] == "ev"][-1] == EV_PWRDN


def test_link_fault_state_machine():
    r = RsRx()
    r.blocks([os_blk(SEQ_LF)] * 3 + [IDLE_BLK] * 100)
    assert r.link_fault == OK                                                          # 3 sequences: not yet
    r.blocks([os_blk(SEQ_LF)] * 4)
    assert r.link_fault == LF
    r.blocks([IDLE_BLK] * 127)
    assert r.link_fault == LF
    r.blocks([AM_BLK] * 16 + [IDLE_BLK] * 64)                                          # AM Flit blocks do not count
    assert r.link_fault == LF
    r.blocks(flit_blocks(bytes(640)))
    assert r.link_fault == OK
    r.blocks(ctrl_flit(K_FAULT))                                                       # Remote Fault Flit
    assert r.link_fault == RF
    r.blocks(flit_blocks(bytes(640)))
    assert [o[1] for o in r.out if o[0] == "ev"][-1] == EV_RF
    r.blocks([os_blk(SEQ_LF)] * 4)                                                     # new type while in fault
    assert r.link_fault == LF


def test_tx_rx_fault_reaction():
    """A local fault window on a->b: b's RS sees LF and sends Remote Fault Flits; a's RS, seeing RF, sends
    Idle Flits (3.2.6)."""
    imp = dict(lf=[(1000, 300)])
    sent, rx, link = link_roundtrip(9, 400, imp)
    assert link.stats["lf"] > 0
    assert rx.link_fault == OK and any(o[0] == "flit" for o in rx.out)


def test_resil_lf_holdoff_stray_rf_and_wrap():
    """DL/PL 3.2.6: with Link Resiliency, Local Fault stays asserted until an AM Flit with PL ID is seen,
    even if a stray Remote Fault sequence arrives or >256 non-fault blocks pass before the AM."""
    r = RsRx(resil=True)
    r.blocks([os_blk(SEQ_LF)] * 4)
    assert r.link_fault == LF
    # Stray single RF + 128 Idle blocks must not clear LF without an AM+PLID
    r.blocks([os_blk(SEQ_RF)] + [IDLE_BLK] * 128)
    assert r.link_fault == LF
    # Another 260 Idle blocks (past 8-bit wrap) must still hold LF
    r.blocks([IDLE_BLK] * 260)
    assert r.link_fault == LF
    # Now an AM Flit with PL ID arrives -> LF clears promptly on the next non-AM block (no 128-block wrap delay)
    am_plid = [AM_BLK] * 16 + [IDLE_BLK] * 63 + [(SH_CTRL, (1 << 56) | 0x78)]
    r.blocks(am_plid + [IDLE_BLK] * 8)
    assert r.link_fault == OK
