"""cocotb tests for the M3 UPLI RTL: connection handshake, credit flow control, TDM.

Inputs are driven on the falling edge and sampled by the design on the next rising
edge; outputs are read on the falling edge (registered values of the current cycle).
"""
import os
import random

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly

from ualink.upli.credit import POOL, CreditSenderModel, parse_sv_bufs, port_capacity

CFG = {k: int(os.environ.get(k, d)) for k, d in
       dict(POOL_BUFS=6, VC_BUFS=2, NUM_VC=3, CNT_W=8, INIT_HOLD=3, COMP_WAIT=1).items()}
CAP = (parse_sv_bufs(os.environ["BUFS"]) if "BUFS" in os.environ else        # [port][class]
       port_capacity((CFG["POOL_BUFS"], CFG["VC_BUFS"]), CFG["NUM_VC"]))
W = CFG["CNT_W"]


# ----------------------------------------------------------------------------- helpers
def field(sig, i: int, w: int = 1) -> int:
    return (int(sig.value) >> (i * w)) & ((1 << w) - 1)


def rtl_counts(dut) -> list[list[int]]:
    return [[field(dut.vc_cnt, 4 * p + v, W) for v in range(4)] + [field(dut.pool_cnt, p, W)] for p in range(4)]


def credit_returns(dut) -> list[tuple[int, int, int]]:
    out = []
    for p in range(4):
        if field(dut.cr_vld, p):
            cls = POOL if field(dut.cr_pool, p) else field(dut.cr_vc, p, 2)
            out.append((p, cls, field(dut.cr_num, p, 2) + 1))
    return out


def drive_idle(dut) -> None:
    for name in ("beat_vld", "beat_port", "beat_vc", "beat_pool", "free_vld", "free_pool", "free_vc",
                 "tdm_lock_vld", "tdm_lock_port", "tdm_chk_vld", "tdm_chk_port"):
        getattr(dut, name).value = 0


async def reset(dut, start_clock=True) -> None:
    if start_clock:
        cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for name in ("orig_start", "comp_start", "orig_ready", "comp_ready"):
        getattr(dut, name).value = 0
    dut.tdm_mask.value = 3
    drive_idle(dut)
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


async def connect(dut, order: str = "concurrent", gap: int = 5) -> list[dict]:
    """Bring the interface up; returns a per-cycle trace of the handshake and credit bus."""
    trace = []
    dut.orig_ready.value = 1
    dut.comp_ready.value = 1
    for cyc in range(60):
        if order == "orig_first":
            dut.orig_start.value = 1
            dut.comp_start.value = int(cyc >= gap)
        elif order == "comp_first":
            dut.comp_start.value = 1
            dut.orig_start.value = int(cyc >= gap)
        else:
            dut.orig_start.value = 1
            dut.comp_start.value = 1
        await FallingEdge(dut.clk)
        trace.append({k: int(getattr(dut, k).value) for k in (
            "orig_clk_req", "comp_clk_ack", "comp_clk_req", "orig_clk_ack", "comp_credit_en", "orig_beat_en",
            "cr_vld", "cr_init_done", "init_complete")})
        if trace[-1]["init_complete"] == 0xF:
            break
    return trace


# ----------------------------------------------------------------------------- tests
async def test_connect_orders(dut):
    """Spec 4.3: all three handshake orders connect; credits only flow on a connected interface."""
    await reset(dut)
    for order in ("orig_first", "comp_first", "concurrent"):
        if order != "orig_first":
            dut.rst_n.value = 0
            await ClockCycles(dut.clk, 2)
            await FallingEdge(dut.clk)
            dut.rst_n.value = 1
        tr = await connect(dut, order)
        assert tr[-1]["init_complete"] == 0xF, f"{order}: init never completed"
        assert tr[0]["orig_clk_req"] == 0 and tr[0]["comp_clk_req"] == 0, "ClkReq in the first cycle after reset"
        for t in tr:
            up = t["orig_clk_req"] and t["comp_clk_ack"] and t["comp_clk_req"] and t["orig_clk_ack"]
            assert t["orig_beat_en"] == up
            assert t["comp_credit_en"] == (t["comp_clk_req"] and t["orig_clk_ack"])
            if not t["comp_credit_en"]:
                assert t["cr_vld"] == 0 and t["cr_init_done"] == 0, f"{order}: credit before connection"
        first = {k: next(i for i, t in enumerate(tr) if t[k]) for k in ("orig_clk_req", "comp_clk_req")}
        if CFG["COMP_WAIT"]:
            # the Completer waits until the Originator->Completer half is up
            comp_after = next(i for i, t in enumerate(tr) if t["orig_clk_req"] and t["comp_clk_ack"])
            assert first["comp_clk_req"] > comp_after, f"{order}: Completer did not wait"
        if order == "orig_first":
            assert first["orig_clk_req"] < first["comp_clk_req"]
        dut._log.info("%s: OrigClkReq@%d CompClkReq@%d, init complete after %d cycles",
                      order, first["orig_clk_req"], first["comp_clk_req"], len(tr))


async def test_initial_credit_release(dut):
    """Spec 2.6: the receiver releases exactly its buffer count, then CreditInitDone >= 1 cycle later;
    the sender starts after INIT_HOLD cycles of CreditInitDone."""
    await reset(dut)
    dut.orig_ready.value = dut.comp_ready.value = 1
    dut.orig_start.value = dut.comp_start.value = 1
    got = [[0] * 5 for _ in range(4)]
    last_rel = [-1] * 4
    done_at: list[int | None] = [None] * 4
    complete_at: list[int | None] = [None] * 4
    for cyc in range(80):
        await FallingEdge(dut.clk)
        for p, cls, n in credit_returns(dut):
            assert not field(dut.cr_init_done, p), "credit released after CreditInitDone with no buffer freed"
            got[p][cls] += n
            last_rel[p] = cyc
        for p in range(4):
            if field(dut.cr_init_done, p) and done_at[p] is None:
                done_at[p] = cyc
            if field(dut.init_complete, p) and complete_at[p] is None:
                complete_at[p] = cyc
        if None not in complete_at:
            break
    for p in range(4):
        assert got[p] == CAP[p], f"port {p}: released {got[p]}, buffers {CAP[p]}"
        assert done_at[p] is not None and done_at[p] > last_rel[p], f"port {p}: CreditInitDone too early"
        assert complete_at[p] - done_at[p] == CFG["INIT_HOLD"], f"port {p}: sender init hold"
    dut._log.info("initial release: %s credits per port, CreditInitDone at cycle %s", CAP, done_at)


async def test_random_traffic(dut):
    """Random beats (only with a model credit) and random buffer frees, scoreboarded every cycle."""
    rng = random.Random(int(os.environ.get("SEED", 1)))
    await reset(dut)
    model = CreditSenderModel(init_hold=CFG["INIT_HOLD"])
    dut.orig_ready.value = dut.comp_ready.value = 1
    dut.orig_start.value = dut.comp_start.value = 1
    buffers: list[list[int]] = [[] for _ in range(4)]   # classes of occupied receiver buffers, per port
    stats = {"beats": 0, "frees": 0, "returns": 0}
    top = [[0] * 5 for _ in range(4)]                   # highest occupancy per port and class

    async def run(cycles: int, p_beat: float, p_free: float) -> None:
        for _ in range(cycles):
            await FallingEdge(dut.clk)
            assert int(dut.snd_err.value) == 0 and int(dut.rcv_err.value) == 0
            assert rtl_counts(dut) == model.cnt, f"sender counts {rtl_counts(dut)} != model {model.cnt}"
            assert [bool(field(dut.init_complete, p)) for p in range(4)] == model.init_complete
            returns = credit_returns(dut)
            init_done = [bool(field(dut.cr_init_done, p)) for p in range(4)]

            beat = None
            if rng.random() < p_beat:
                options = [(p, c) for p in range(4) for c in range(5) if model.can_send(p, c)]
                if options:
                    beat = rng.choice(options)
            dut.beat_vld.value = int(beat is not None)
            if beat:
                p, c = beat
                dut.beat_port.value = p
                dut.beat_pool.value = int(c == POOL)
                dut.beat_vc.value = 0 if c == POOL else c

            fv = fp = fvc = 0
            for p in range(4):
                if buffers[p] and rng.random() < p_free:
                    c = buffers[p].pop(rng.randrange(len(buffers[p])))
                    fv |= 1 << p
                    fp |= int(c == POOL) << p
                    fvc |= (0 if c == POOL else c) << (2 * p)
                    stats["frees"] += 1
            dut.free_vld.value, dut.free_pool.value, dut.free_vc.value = fv, fp, fvc

            model.cycle(returns, init_done, beat)
            if beat:
                buffers[beat[0]].append(beat[1])
                stats["beats"] += 1
            stats["returns"] += len(returns)
            for p in range(4):
                for c in range(5):
                    occ = buffers[p].count(c)
                    assert occ <= CAP[p][c], f"port {p} class {c}: {occ} buffers used, {CAP[p][c]} exist"
                    top[p][c] = max(top[p][c], occ)

    await run(800, p_beat=0.9, p_free=0.02)      # receiver-limited: buffers fill to capacity
    await run(1500, p_beat=0.9, p_free=0.35)     # mixed
    await run(1500, p_beat=0.4, p_free=0.8)      # receiver drains faster
    await run(300, p_beat=0.0, p_free=1.0)       # drain
    assert all(not b for b in buffers)
    assert model.cnt == CAP, f"credits not all returned: {model.cnt}"
    dut._log.info("random traffic: %s", stats)
    assert stats["beats"] > 1000 and top == CAP, f"every buffer used once: {top}, buffers {CAP}"


async def test_reset_midstream(dut):
    """Spec 4.1: reset drops all credits and connection state; the interface comes back cleanly."""
    await reset(dut)
    await connect(dut)
    for p in range(4):                       # leave some buffers occupied and credits in flight
        await FallingEdge(dut.clk)
        cls = max(range(5), key=lambda c: CAP[p][c])
        dut.beat_vld.value, dut.beat_port.value, dut.beat_pool.value = 1, p, int(cls == POOL)
        dut.beat_vc.value = cls & 3
    await FallingEdge(dut.clk)
    drive_idle(dut)
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 2)
    await FallingEdge(dut.clk)
    for name in ("orig_clk_req", "comp_clk_req", "orig_clk_ack", "comp_clk_ack", "cr_vld", "cr_init_done",
                 "init_complete", "pool_cnt", "vc_cnt", "snd_err", "rcv_err"):
        assert int(getattr(dut, name).value) == 0, f"{name} not cleared by reset"
    dut.rst_n.value = 1
    tr = await connect(dut)
    assert tr[-1]["init_complete"] == 0xF
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    assert rtl_counts(dut) == CAP, "after reconnect the sender must hold exactly the buffer count again"


async def test_beat_without_credit(dut):
    """Negative test (built with CHK=0): illegal beats are flagged by sender and receiver."""
    if int(os.environ.get("CHK", 1)):
        return  # the protocol checkers would (correctly) stop the simulation
    await reset(dut)
    await FallingEdge(dut.clk)
    dut.beat_vld.value, dut.beat_port.value, dut.beat_pool.value = 1, 1, 1   # port 1, before any credit
    await FallingEdge(dut.clk)
    drive_idle(dut)
    await connect(dut)
    dut.beat_vld.value, dut.beat_port.value, dut.beat_pool.value, dut.beat_vc.value = 1, 0, 0, 3  # VC3: no buffers
    await FallingEdge(dut.clk)
    drive_idle(dut)
    await FallingEdge(dut.clk)
    assert int(dut.snd_err.value) == 0b0011, f"snd_err={int(dut.snd_err.value):04b}"
    assert int(dut.rcv_err.value) == 0b0011, f"rcv_err={int(dut.rcv_err.value):04b}"


async def tdm_run(dut, mask: int, events: dict[int, tuple[int | None, int | None]], cycles: int):
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 2)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    dut.tdm_mask.value = mask
    phases, errs = [], []
    for cyc in range(cycles):
        lock, chk = events.get(cyc, (None, None))
        dut.tdm_lock_vld.value = int(lock is not None)
        dut.tdm_lock_port.value = lock or 0
        dut.tdm_chk_vld.value = int(chk is not None)
        dut.tdm_chk_port.value = chk or 0
        await ReadOnly()              # phase/locked are combinational on this cycle's inputs
        phases.append(int(dut.tdm_phase.value) if int(dut.tdm_locked.value) else None)
        errs.append(int(dut.tdm_err.value))
        await FallingEdge(dut.clk)
    drive_idle(dut)
    return phases, errs


async def test_tdm(dut):
    """Spec 2.5: the first Req beat sets the phase; PortIDs must then follow it, for x1/x2/x4."""
    await reset(dut)
    # x1, first Req on port 2 (the spec example: 2, 3, 0, 1, 2, ...); OrigData follows the same phase
    ph, err = await tdm_run(dut, 3, {1: (2, 2), 3: (0, None), 5: (None, 2), 8: (1, 1)}, 10)
    assert ph[1:9] == [2, 3, 0, 1, 2, 3, 0, 1] and ph[0] is None
    assert not any(err), err
    # a PortID that does not match the phase is flagged (sticky, visible the next cycle)
    ph, err = await tdm_run(dut, 3, {0: (1, None), 2: (0, None)}, 4)
    assert err == [0, 0, 0, 1]
    # x2: 0, 1, 0, 1 after a first beat on port 1
    ph, err = await tdm_run(dut, 1, {2: (1, None), 3: (0, 0), 4: (1, None)}, 6)
    assert ph[2:6] == [1, 0, 1, 0] and not any(err)
    # x4: only port 0 exists
    ph, err = await tdm_run(dut, 0, {1: (0, 0), 2: (0, None), 4: (1, None)}, 6)
    assert ph[1:4] == [0, 0, 0] and err[5] == 1 and not any(err[:5])
    # OrigData before any Req has no phase
    ph, err = await tdm_run(dut, 3, {1: (None, 0)}, 3)
    assert err == [0, 0, 1]


# ---------------------------------------------------------------------- pyuvm tests
from ualink_vip.block import BlockTest  # noqa: E402


@pyuvm.test()
class ConnectOrdersTest(BlockTest):
    BODY = staticmethod(test_connect_orders)


@pyuvm.test()
class InitialCreditReleaseTest(BlockTest):
    BODY = staticmethod(test_initial_credit_release)


@pyuvm.test()
class RandomTrafficTest(BlockTest):
    BODY = staticmethod(test_random_traffic)


@pyuvm.test()
class ResetMidstreamTest(BlockTest):
    BODY = staticmethod(test_reset_midstream)


@pyuvm.test()
class BeatWithoutCreditTest(BlockTest):
    BODY = staticmethod(test_beat_without_credit)


@pyuvm.test()
class TdmTest(BlockTest):
    BODY = staticmethod(test_tdm)
