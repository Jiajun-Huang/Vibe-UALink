"""Link Resiliency and Link Folding end to end (tb_station_rs with DL_RESIL = 1: NUM_PORTS DLs, each on two
PLs). Two accelerators run random reads and writes both ways on every port at once while the links
alternate DL flits over PL A and PL B, lose a PL, fold to one PL and unfold, recover from a fault on the
remaining PL, and resolve conflicting / priority width requests. Every read returns the reference data,
every write completes, every DL flit (both PLs, in transmit order) passes the DL rule checker, all credits
come home, and no DL goes down unless the test says so.

Scenarios run as generators (Flow) next to the traffic, one step per cycle."""
import os

import cocotb

import cocotb_station as cs
from cocotb_station_rs import containment, run
from rs_pl import RsPlCfg

FULL, PL0, PL1 = 0b0000, 0b0001, 0b1001
UP, PWRDN = 3, 4
NP = cs.NP


class Flow:
    """A scenario generator stepped once per cycle by cocotb_station.run (hook)."""

    def __init__(self, dut, gen_fn):
        self.dut, self.done = dut, False
        self.gen = gen_fn(dut)

    def __call__(self, cyc):
        if not self.done:
            try:
                next(self.gen)
            except StopIteration:
                self.done = True


def sig(dut, s, n):
    return int(getattr(dut, f"{s}_{n}").value)


def subs(dut, s, p):
    return cs.sub_states(dut, s, p)


def cur(dut, s, p):
    return sig(dut, s, "lw_cur") >> (4 * p) & 0xF


def all_up(dut):
    return all(sig(dut, s, "link_up") == (1 << NP) - 1 for s in "ab")


def wait(cond, n, what):
    """Generator: wait until cond() (at most n cycles)."""
    for _ in range(n):
        if cond():
            return
        yield
    raise AssertionError(f"timeout waiting for {what}")


def pause(n):
    for _ in range(n):
        yield


def request(dut, s, tgt, prio=0, ports=None):
    """Generator: one-cycle lw_req on the ports (all by default) of station s."""
    ports = range(NP) if ports is None else ports
    getattr(dut, f"{s}_lw_tgt").value = sum(tgt << (4 * p) for p in range(NP))
    getattr(dut, f"{s}_lw_prio").value = sum(prio << p for p in ports)
    getattr(dut, f"{s}_lw_req").value = sum(1 << p for p in ports)
    yield
    getattr(dut, f"{s}_lw_req").value = 0
    getattr(dut, f"{s}_lw_prio").value = 0


def at_width(dut, w):
    """Both stations, every DL at link width w: the sub machines Up / PwrDn and the PMD off accordingly."""
    want = {FULL: [UP, UP], PL0: [UP, PWRDN], PL1: [PWRDN, UP]}[w]
    off = 0
    for p in range(NP):
        if w != FULL:
            off |= 1 << (2 * p + (1 if w == PL0 else 0))
    return all(subs(dut, s, p) == want and cur(dut, s, p) == w for s in "ab" for p in range(NP)) and \
        all(sig(dut, s, "pl_off") == off for s in "ab")


def change(dut, s, w, prio=0):
    """Generator: station s requests width w on every DL, both sides get there."""
    yield from request(dut, s, w, prio)
    yield from wait(lambda: at_width(dut, w), 60000, f"width {w:04b} after {s}'s request")
    dut._log.info(f"width {w:04b} reached ({s} requested{', priority' if prio else ''})")


TRAFFIC = dict(n_req=300, agent_kw=dict(gap=0.3))


def flit_split(pl):
    return {k: v for k, v in pl.pl_flits.items()}


@cocotb.test()
async def clean(dut):
    """Both PLs of every DL carry DL flits (A, B alternating); clean channel with lane skew between PLs."""
    ag, pl = await run(dut, "resil_clean", RsPlCfg(skew={1: 3, 2: 1}))
    for k, n in pl.pl_flits.items():
        assert n > 100, f"PL {k} carried only {n} DL flits"
    dut._log.info(f"resil_clean: DL flits per PL {flit_split(pl)}")


@cocotb.test()
async def lossy(dut):
    """FEC failures, CRC errors, bad sync headers and rate matching on all PLs: replay over two PLs. The
    Idle insertions add at most 16 blocks of delay to a PL (lanes of one link drift little apart)."""
    await run(dut, "resil_lossy", RsPlCfg(p_fec=0.01, p_bad=0.02, p_hdr=0.01, p_ins=0.2, p_del=0.3, latency=3,
                                          skew={0: 2}, late_max=16))


@cocotb.test()
async def pl_fault(dut):
    """A long Local Fault on PL B of DL 0 (b's receiver) while traffic runs: PL B's sub machine goes to
    DL Fault, the DL stays up on PL A, PL B comes back (firmware enable) and the DL uses both again."""
    left = []

    def gen(d):
        yield from wait(lambda: all_up(d), 100000, "link up")
        yield from wait(lambda: subs(d, "b", 0)[1] != UP, 60000, "PL B of b0 leaving DL Up")
        left.append(subs(d, "b", 0))
        yield from wait(lambda: subs(d, "b", 0) == [UP, UP] and subs(d, "a", 0) == [UP, UP], 100000,
                        "PL B back in DL Up")
        yield from pause(3000)

    words = 2600 * 2 * NP // 2            # longer than the fault delay (in words of the PL)
    t0 = 7000 if os.environ.get("PHY") == "1" else 3000   # after the link-up (later through the PCS)
    ag, pl = await run(dut, "resil_pl_fault", RsPlCfg(lf=[("b", 1, t0, words)]), hook=Flow(dut, gen), **TRAFFIC)
    assert left, "PL B never left DL Up"
    dut._log.info(f"resil_pl_fault: b0 sub states after the fault {left[0]}; DL flits per PL {flit_split(pl)}")


@cocotb.test()
async def fold_unfold(dut):
    """Link Folding with traffic running: a folds to PL0 (PL B powers down on both sides, PMDs off), a
    unfolds, b folds to PL1, b unfolds. No DL reset, nothing lost."""
    def gen(d):
        yield from wait(lambda: all_up(d), 100000, "link up")
        yield from pause(2000)
        yield from change(d, "a", PL0)
        yield from pause(4000)
        yield from change(d, "a", FULL)
        yield from pause(3000)
        yield from change(d, "b", PL1)
        yield from pause(4000)
        yield from change(d, "b", FULL)
        yield from pause(3000)

    ag, pl = await run(dut, "resil_fold", RsPlCfg(skew={1: 2}), hook=Flow(dut, gen), **TRAFFIC)
    st = pl.stats
    assert st["off"] >= 4 * NP, f"PMD power-downs {st['off']}"
    dut._log.info(f"resil_fold: DL flits per PL {flit_split(pl)}, channel {st}")


@cocotb.test()
async def recover(dut):
    """Link Folding Recovery: folded to PL0, a short Local Fault on PL A: both sides power PL B up again at
    once, PL B comes up while PL A is still in DL Up, the link is back at full width without a DL reset."""
    box = []

    def gen(d):
        yield from wait(lambda: all_up(d), 100000, "link up")
        yield from pause(1500)
        yield from change(d, "a", PL0)
        yield from pause(1000)
        pl = box[0]
        lf_at = pl.c
        for p in range(NP):                     # a -> b on PL A: b's receiver sees a Local Fault
            lk = pl.link[("a", 2 * p)]
            lk.lf.append((lk.t + 10, 60))
        yield from wait(lambda: at_width(d, FULL), 60000, "full width after the recovery")
        d._log.info(f"recovered to full width {pl.c - lf_at} cycles after the fault")
        yield from pause(3000)

    await run(dut, "resil_recover", RsPlCfg(), hook=Flow(dut, gen), box=box, **TRAFFIC)


@cocotb.test()
async def negotiation(dut):
    """Width requests: conflicting requests (a: PL0 active, b: PL1 active at once -> PL0 wins, b NACKed);
    a priority fold sets the soft lockout on both sides; an unfold without priority is then NACKed until
    b's firmware clears the lockout; then the unfold succeeds."""
    nacks = {"a": 0, "b": 0}

    def count():
        for s in "ab":
            nacks[s] += bin(sig(dut, s, "lw_nack")).count("1")

    def gen(d):
        yield from wait(lambda: all_up(d), 100000, "link up")
        yield from pause(1500)
        # conflict
        d.a_lw_tgt.value = sum(PL0 << (4 * p) for p in range(NP))
        d.b_lw_tgt.value = sum(PL1 << (4 * p) for p in range(NP))
        d.a_lw_req.value = d.b_lw_req.value = (1 << NP) - 1
        yield
        d.a_lw_req.value = d.b_lw_req.value = 0
        yield from wait(lambda: (count(), at_width(d, PL0))[1], 60000, "PL0 after the conflict")
        assert nacks["b"] == NP and nacks["a"] == 0, f"conflict: NACKs {nacks}"
        yield from pause(2000)
        yield from change(d, "a", FULL)
        # priority fold: soft lockout on both sides
        yield from pause(2000)
        yield from change(d, "a", PL1, prio=1)
        assert all(sig(d, s, "lw_lock") == (1 << NP) - 1 for s in "ab"), "soft lockout not set"
        yield from pause(2000)
        n0 = nacks["a"]
        yield from request(d, "a", FULL)
        yield from wait(lambda: (count(), nacks["a"] == n0 + NP)[1], 20000, "unfold NACKed under the lockout")
        assert at_width(d, PL1)
        d.b_lw_lock_clr.value = (1 << NP) - 1
        yield
        d.b_lw_lock_clr.value = 0
        yield from change(d, "a", FULL)
        yield from pause(3000)

    await run(dut, "resil_negotiation", RsPlCfg(), hook=Flow(dut, gen), **TRAFFIC)


@cocotb.test()
async def contain(dut):
    """Error containment with Link Resiliency: both PLs of each DL get tx_dp_uerr, both sides go to DL Idle
    and come back up on both PLs."""
    ag, pl = await run(dut, "resil_contain", RsPlCfg(), n_req=20)
    await containment(dut, pl)
