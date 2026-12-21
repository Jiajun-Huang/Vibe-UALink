"""Block Collectives model (CS 6.3, inc_notes B1..B10)."""
import random

from ualink.inc.block import (ALL_REDUCE, BLOCK, BROADCAST, IS_INVALID, IS_NO_RESOURCES, IS_OK, IS_TERMINATED,
                              REDUCE, ST_DUPLICATE, ST_INVALID, ST_OK, VENDOR_ALLGATHER, VENDOR_GATHER,
                              VENDOR_REDUCE_SCATTER, VENDOR_SCATTER, BcSwitch, ControlBlock, alloc_addr, block_addrs,
                              blocks, brand8, dealloc_addr, decode_invoke_status, invoke_addr, invoke_status,
                              mask_addr, reduce_block, status_ptr_data)
from ualink.inc.reduce import decode_ropdt

BASE = 0x1_2340_0000_0000


def test_control_block_roundtrip():
    rng = random.Random(1)
    for _ in range(200):
        cb = ControlBlock(ctype=rng.choice([0, 1, 2, 0x80, 0x81, 0x82]), ropdt=rng.getrandbits(8),
                          rmode=rng.getrandbits(8), len=rng.getrandbits(24), i_off=rng.getrandbits(48),
                          o_off=rng.getrandbits(48), s_off=rng.getrandbits(48), xsize=rng.getrandbits(32),
                          ysize=rng.getrandbits(32), ssize=rng.getrandbits(32), sseed=rng.getrandbits(32),
                          ssize2=rng.getrandbits(32), btype=rng.getrandbits(8))
        b = cb.pack()
        assert len(b) == 64 and ControlBlock.unpack(b) == cb
    b = ControlBlock(ctype=0x81, ropdt=0x41, rmode=3, len=0x123456).pack()
    assert b[0] == 0 and b[1] == 0x81 and b[2:5] == bytes([0x56, 0x34, 0x12]) and b[5] == 0x41 and b[6] == 3


def test_field_checks():
    assert ControlBlock(ctype=0).fields_ok()
    assert ControlBlock(ctype=0, ropdt=0xFF, rmode=0xFF).fields_ok()          # BROADCAST ignores them
    assert ControlBlock(ctype=1, ropdt=0x41).fields_ok()
    assert not ControlBlock(ctype=1, ropdt=0x41, btype=1).fields_ok()
    assert not ControlBlock(ctype=3).fields_ok()
    for c in (0x70, 0x71, 0x72, 0xF0, 0xF1, 0xF2):
        assert ControlBlock(ctype=c, ropdt=0xFF, rmode=0xFF).fields_ok()     # non-reducing vendor ignores ropdt/rmode
    for c in (0x73, 0xF3):
        assert ControlBlock(ctype=c, ropdt=0x41, rmode=0).fields_ok()
        assert not ControlBlock(ctype=c, ropdt=0x30).fields_ok()
        assert not ControlBlock(ctype=c, ropdt=0x41, rmode=5).fields_ok()
    for c in (0x74, 0x7F, 0xF4, 0xF5, 0xFF):
        assert not ControlBlock(ctype=c).fields_ok()                         # unallocated vendor sub-opcodes
    assert not ControlBlock(ctype=1, ropdt=0x30).fields_ok()                # reserved code
    assert not ControlBlock(ctype=2, ropdt=0x41 | 0x80).fields_ok()
    assert not ControlBlock(ctype=2, ropdt=0x41, rmode=8).fields_ok()


def test_addresses():
    cb = ControlBlock(ctype=0, len=2, i_off=0x10, o_off=0x20)
    assert blocks(cb, BASE) == [(b, BASE + 0x1000 + 256 * b, [BASE + 0x2000 + 256 * b]) for b in range(3)]
    # strided, 2 x 3 tile, skip 1 (+1) on input, 4 (+1) on output
    cb = ControlBlock(ctype=0x80, xsize=1, ysize=2, ssize=1, ssize2=4, i_off=0, o_off=0x100)
    got = blocks(cb, BASE)
    assert [g[1] - BASE for g in got] == [256 * a for a in (0, 1, 4, 5, 8, 9)]
    assert [g[2][0] - BASE - 0x10000 for g in got] == [256 * a for a in (0, 1, 7, 8, 14, 15)]
    # widening reduction: 4 output blocks per input block, rows of 4 * (x + 1)
    cb = ControlBlock(ctype=0x81, ropdt=0x4E, xsize=1, ysize=1, ssize=0, ssize2=0, o_off=0x100)
    assert cb.ratio() == 4
    got = blocks(cb, BASE)
    assert [[a - BASE - 0x10000 for a in g[2]] for g in got][2] == [256 * a for a in (9, 10, 11, 12)]
    # masking keeps the generated address inside the Base's region
    amask = (1 << 33) - (1 << 20)                                     # bits 56..44
    assert mask_addr(BASE + (1 << 48), BASE, amask) == BASE
    cb = ControlBlock(ctype=0, len=0, i_off=1 << 40)
    assert blocks(cb, BASE, amask)[0][1] == BASE + ((1 << 48) & ((1 << 44) - 1))


def test_brand8():
    vals = [brand8(7, b, e, 1) for b in range(4) for e in range(256)]
    assert all(0 <= v < 256 for v in vals) and len(set(vals)) > 200
    assert brand8(7, 0, 0, 1) == brand8(7, 0, 0, 1) != brand8(8, 0, 0, 1)


def test_reduce_block():
    rng = random.Random(2)
    ins = [rng.randbytes(BLOCK) for _ in range(3)]
    out, e = reduce_block(ControlBlock(ctype=0), 0, ins[:1], [{2}])
    assert out == ins[0] and e == {2}
    # an integer add
    code = next(c for c in range(128) if decode_ropdt(c) and decode_ropdt(c).kind == "iadd" and decode_ropdt(c).isz == 4)
    out, e = reduce_block(ControlBlock(ctype=1, ropdt=code), 0, ins, [set(), {1}, set()])
    op = decode_ropdt(code)
    m = (1 << (8 * op.isz)) - 1
    for i in range(BLOCK // op.isz):
        want = sum(int.from_bytes(d[i * op.isz:(i + 1) * op.isz], "little") for d in ins) & m
        assert int.from_bytes(out[i * op.osz:(i + 1) * op.osz], "little") == want
    assert e == {1}
    # widening: E4M3 -> FP32 (x4): 1024 output bytes, input beat 1 -> output beats 4..7
    out, e = reduce_block(ControlBlock(ctype=2, ropdt=0x4E), 5, ins, [{1}, set(), set()])
    assert len(out) == 4 * BLOCK and e == {4, 5, 6, 7}


def test_status_layout():
    s = invoke_status(v0=1, v1=1, istatus=3, w=1, bstatus=0xA, accid=0x2C5, fail_addr=0x1_2345_6789_AB00)
    v = int.from_bytes(s[:16], "little")
    assert len(s) == BLOCK and not any(s[16:])
    assert v >> 127 == 1 and v >> 126 & 1 and v >> 88 & 0xF == 3 and v >> 80 & 1 and v >> 76 & 0xF == 0xA
    assert v >> 64 & 0x3FF == 0x2C5 and v & ((1 << 57) - 1) == 0x1_2345_6789_AB00
    assert decode_invoke_status(s) == dict(v0=1, v1=1, istatus=3, w=1, bstatus=0xA, accid=0x2C5,
                                           fail_addr=0x1_2345_6789_AB00)


def mem_read(acc, addr):
    return random.Random(acc * 1_000_003 + addr).randbytes(BLOCK), set(), 0


def test_submission_queues():
    sw = BcSwitch(n_ports=2, cbq=8)
    sp = 0x5_0000_0000
    assert sw.allocate(0, 1, alloc_addr(3, 5), status_ptr_data(sp)) == ST_OK
    assert sw.allocate(0, 1, alloc_addr(3, 1), status_ptr_data(sp)) == ST_DUPLICATE
    assert sw.allocate(0, 1, alloc_addr(4, 4), status_ptr_data(sp)) == ST_INVALID       # 3 free
    assert sw.allocate(1, 2, alloc_addr(4, 8), status_ptr_data(sp)) == ST_OK            # other port
    assert [w.data[0] for w in sw.writes] == [0x80, 0x82, 0x81, 0x80]
    cb = ControlBlock(ctype=2, ropdt=0x41, len=1, s_off=0x40).pack()
    ia = invoke_addr(BASE, 3)
    assert sw.invoke(0, 1, invoke_addr(BASE, 9), cb, [0, 1]) == IS_INVALID              # SQ not allocated
    assert sw.invoke(0, 1, ia, cb, [0, 2]) == IS_INVALID                                 # not a member
    assert sw.invoke(0, 1, ia, cb, [1]) == IS_INVALID                                    # one member
    for _ in range(5):
        assert sw.invoke(0, 1, ia, cb, [0, 1]) == IS_OK
    assert sw.invoke(0, 1, ia, cb, [0, 1]) == IS_NO_RESOURCES
    st = [decode_invoke_status(w.data)["istatus"] for w in sw.writes[4:]]
    assert st == [IS_INVALID] * 3 + [IS_NO_RESOURCES]
    assert all(w.addr == BASE + 0x4000 for w in sw.writes[5:])
    # run two, deallocate (drain only): the three queued end Terminated, then the Deallocate status
    n = len(sw.writes)
    for _ in range(2):
        sw.run(sw.queue[0].pop(0), mem_read, lambda a, b: 0)
    assert sw.deallocate(0, 1, dealloc_addr(3, True), status_ptr_data(sp + 256)) == ST_OK
    stat = [w for w in sw.writes[n:] if w.status]
    assert [decode_invoke_status(w.data)["istatus"] for w in stat[:5]] == [IS_OK] * 2 + [IS_TERMINATED] * 3
    assert stat[5].addr == sp + 256 and stat[5].data[0] == 0x80
    # drain only: the SQ stays allocated with its quota
    assert sw.invoke(0, 1, ia, cb, [0, 1]) == IS_OK
    assert sw.allocate(0, 1, alloc_addr(3, 1), status_ptr_data(sp)) == ST_DUPLICATE
    # full deallocate while one is queued: it is terminated, entries return
    sw.deallocate(0, 1, dealloc_addr(3, False), status_ptr_data(sp))
    assert sw.free[0] == 8 and 3 not in sw.sqs[0]
    assert sw.deallocate(0, 1, dealloc_addr(3, False), status_ptr_data(sp)) == ST_INVALID


def test_run_writes_and_errors():
    sw = BcSwitch(n_ports=1, cbq=4)
    sw.allocate(0, 1, alloc_addr(0, 4), status_ptr_data(0x100))
    members = [0, 1, 2]
    cbs = [ControlBlock(ctype=BROADCAST, len=1, o_off=0x10, s_off=0x30),
           ControlBlock(ctype=REDUCE, ropdt=0x41, len=1, o_off=0x10, s_off=0x30),
           ControlBlock(ctype=ALL_REDUCE, ropdt=0x4E, len=1, o_off=0x10, s_off=0x30, sseed=99)]
    for cb in cbs:
        assert sw.invoke(0, 1, invoke_addr(BASE, 0), cb.pack(), members) == IS_OK
    n = len(sw.writes)
    for _ in cbs:
        sw.run(sw.queue[0].pop(0), mem_read, lambda a, b: 0)
    data = [w for w in sw.writes[n:] if not w.status]
    # BROADCAST: 2 blocks x 3 members; REDUCE: 2 x requester; ALL-REDUCE x4 widening: 2 x 4 x 3
    assert len(data) == 6 + 2 + 24
    assert {w.acc for w in data[6:8]} == {1}
    assert data[0].data == mem_read(1, BASE)[0]
    stat = [decode_invoke_status(w.data) for w in sw.writes[n:] if w.status]
    assert stat == [dict(v0=1, v1=0, istatus=0, w=0, bstatus=0, accid=0, fail_addr=0)] * 3
    # a read error from member 2 on block 1: no writes for it, V1 with the failing read
    sw.invoke(0, 1, invoke_addr(BASE, 0), cbs[1].pack(), members)
    n = len(sw.writes)

    def bad_read(acc, addr):
        d, e, _ = mem_read(acc, addr)
        return d, e, 0x3 if (acc == 2 and addr == BASE + 256) else 0
    sw.run(sw.queue[0].pop(0), bad_read, lambda a, b: 0)
    assert len([w for w in sw.writes[n:] if not w.status]) == 1
    assert decode_invoke_status(sw.writes[-1].data) == dict(v0=0, v1=1, istatus=0, w=0, bstatus=3, accid=2,
                                                            fail_addr=BASE + 256)
    # a write error
    sw.invoke(0, 1, invoke_addr(BASE, 0), cbs[0].pack(), members)
    sw.run(sw.queue[0].pop(0), mem_read, lambda a, b: 2 if a == 0 else 0)
    assert decode_invoke_status(sw.writes[-1].data) == dict(v0=0, v1=1, istatus=0, w=1, bstatus=2, accid=0,
                                                            fail_addr=BASE + 0x1000)


def test_vendor_ctypes_model():
    amask = ((1 << 13) - 1) << 20                                           # bits [56:44]
    sw = BcSwitch(n_ports=1, cbq=8, amask=amask)
    sw.allocate(0, 0, alloc_addr(0, 8), status_ptr_data(0x100))
    m3 = [0, 2, 4]
    m5 = [0, 1, 2, 3, 4]

    # M > 4 rejected for SCATTER / GATHER / ALLGATHER, accepted for REDUCE_SCATTER
    for ct in (VENDOR_SCATTER, VENDOR_GATHER, VENDOR_ALLGATHER,
               VENDOR_SCATTER | 0x80, VENDOR_GATHER | 0x80, VENDOR_ALLGATHER | 0x80):
        cb = ControlBlock(ctype=ct, len=0, s_off=0x30)
        assert sw.invoke(0, 0, invoke_addr(BASE, 0), cb.pack(), m5) == IS_INVALID
    for ct in (0x74, 0xF5):
        cb = ControlBlock(ctype=ct, len=0, s_off=0x30)
        assert sw.invoke(0, 0, invoke_addr(BASE, 0), cb.pack(), m3) == IS_INVALID
    cb_rs5 = ControlBlock(ctype=VENDOR_REDUCE_SCATTER, ropdt=0x41, len=4, o_off=0x10, s_off=0x30)
    assert sw.invoke(0, 0, invoke_addr(BASE, 0), cb_rs5.pack(), m5) == IS_OK
    n = len(sw.writes)
    sw.run(sw.queue[0].pop(0), mem_read, lambda a, b: 0)
    ws = [w for w in sw.writes[n:] if not w.status]
    assert [w.acc for w in ws] == m5                                        # b % 5 -> 0, 1, 2, 3, 4
    assert decode_invoke_status(sw.writes[-1].data)["v0"] == 1

    # Strided VENDOR_SCATTER (M=3): in_blks=3, out_blks=1, address mask folding
    escape = 1 << 46
    cb_sc = ControlBlock(ctype=VENDOR_SCATTER | 0x80, ropdt=0xFF, rmode=0xFF,
                         i_off=(0x1000 + escape) >> 8, o_off=(0x10000 + escape) >> 8, s_off=0x30,
                         xsize=1, ysize=1, ssize=1, ssize2=2)
    ba = block_addrs(cb_sc, BASE, amask, nmem=3)
    # Row 0: x=0 -> in 0,1,2 out 0; x=1 -> in 3,4,5 out 1
    # Row 1: in_step = 3*2 + 1 + 1 = 8 -> x=0 in 8,9,10 out 5 (out_step = 1*2 + 2 + 1 = 5); x=1 in 11,12,13 out 6
    assert [[a - (BASE + 0x1000) for a in ias] for _, ias, _ in ba] == [
        [256 * k for k in r] for r in ((0, 1, 2), (3, 4, 5), (8, 9, 10), (11, 12, 13))
    ]
    assert [[a - (BASE + 0x10000) for a in oas] for _, _, oas in ba] == [
        [256 * k] for k in (0, 1, 5, 6)
    ]

    def err_read(acc, addr):
        d, _, _ = mem_read(acc, addr)
        de = {1} if (acc == 0 and addr == BASE + 0x1000 + 256) else set()
        return d, de, 0

    assert sw.invoke(0, 0, invoke_addr(BASE, 0), cb_sc.pack(), m3) == IS_OK
    n = len(sw.writes)
    sw.run(sw.queue[0].pop(0), err_read, lambda a, b: 0)
    ws = [w for w in sw.writes[n:] if not w.status]
    assert len(ws) == 4 * 3
    # Step 0 writes rank 0,1,2 blocks from requester 0 to members 0,2,4 at BASE+0x10000
    assert [(w.acc, w.addr, w.errs) for w in ws[:3]] == [
        (0, BASE + 0x10000, set()),
        (2, BASE + 0x10000, {1}),
        (4, BASE + 0x10000, set()),
    ]
    assert ws[1].data == mem_read(0, BASE + 0x1000 + 256)[0]

    # VENDOR_SCATTER read error on rank 1 reports requester accid=0 and in_cur+256*1
    def scatter_fail(acc, addr):
        d, e, _ = mem_read(acc, addr)
        return d, e, 3 if (acc == 0 and addr == BASE + 0x1000 + 256) else 0

    assert sw.invoke(0, 0, invoke_addr(BASE, 0), cb_sc.pack(), m3) == IS_OK
    sw.run(sw.queue[0].pop(0), scatter_fail, lambda a, b: 0)
    assert decode_invoke_status(sw.writes[-1].data) == dict(
        v0=0, v1=1, istatus=0, w=0, bstatus=3, accid=0, fail_addr=BASE + 0x1000 + 256
    )

    # Strided VENDOR_GATHER and VENDOR_ALLGATHER (M=3): in_blks=1, out_blks=3
    for ct, exp_accs in ((VENDOR_GATHER | 0x80, [0]), (VENDOR_ALLGATHER | 0x80, m3)):
        cb_g = ControlBlock(ctype=ct, i_off=0x10, o_off=0x100, s_off=0x30,
                            xsize=1, ysize=1, ssize=1, ssize2=2)
        assert sw.invoke(0, 0, invoke_addr(BASE, 0), cb_g.pack(), m3) == IS_OK
        n = len(sw.writes)
        sw.run(sw.queue[0].pop(0), mem_read, lambda a, b: 0)
        ws = [w for w in sw.writes[n:] if not w.status]
        assert len(ws) == 4 * len(exp_accs) * 3
        assert [w.data for w in ws[:3]] == [mem_read(m, BASE + 0x1000)[0] for m in m3]
        assert [w.addr - (BASE + 0x10000) for w in ws[:3]] == [0, 256, 512]
        assert decode_invoke_status(sw.writes[-1].data)["v0"] == 1

    # Strided widening VENDOR_REDUCE_SCATTER (M=3, ratio=4): b % 3 cycles 0 -> 2 -> 4 -> 0
    cb_rs = ControlBlock(ctype=VENDOR_REDUCE_SCATTER | 0x80, ropdt=0x4E, rmode=7, sseed=1234,
                         i_off=0x10, o_off=0x100, s_off=0x30, xsize=1, ysize=1, ssize=0, ssize2=1)
    assert sw.invoke(0, 0, invoke_addr(BASE, 0), cb_rs.pack(), m3) == IS_OK
    n = len(sw.writes)
    sw.run(sw.queue[0].pop(0), mem_read, lambda a, b: 0)
    ws = [w for w in sw.writes[n:] if not w.status]
    assert len(ws) == 4 * 4
    assert [ws[4 * b].acc for b in range(4)] == [0, 2, 4, 0]
    assert decode_invoke_status(sw.writes[-1].data)["v0"] == 1
