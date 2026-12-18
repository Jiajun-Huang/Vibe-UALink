"""Two accelerator stations down to the PMA (tb_station_phy: UPLI + TL + DL + RS + PCS + RS-FEC each),
linked PL by PL through the PMA / SerDes channel model (phy_pl.PmaPl). Random reads and writes both ways on
every port at once, while the receivers lock at random bit offsets, correct symbol errors, flag
uncorrectable codewords, and lose the signal. Every read returns the reference data, every write completes,
every transmitted DL flit passes the DL rule checker, credits come home, and the FEC counters agree with
the channel.

RAS (CS 3.1): with Drop Mode enabled a Link Down or a UPLI Control Error puts the station's TL into Drop
Mode; a Link Down also sends ISOLATE to the Originator, a Control Error leaves the Originators to time out
(watchdog); either way both accelerators' Originators end in Isolation Mode.
"""
import cocotb

import cocotb_station as cs
from cocotb.triggers import FallingEdge
from cocotb_station_rs import containment, link_states, run
from rs_pl import RsPlCfg


def fec_ok(pl, need_corr=False, need_unc=False):
    cnt = pl.fec_counts()
    ch = pl.stats
    for s in "ab":
        corr, unc, sym = cnt[s]
        assert sym >= corr and (corr > 0 or not need_corr) and (unc > 0 or not need_unc), \
            f"{s}: FEC counters {cnt[s]}, channel {ch}"
    tot_corr = sum(c[0] for c in cnt.values())
    tot_unc = sum(c[1] for c in cnt.values())
    assert tot_corr <= ch["err_cw"] and tot_unc <= ch["err_cw"], f"counters {cnt} beyond the channel {ch}"
    return cnt


@cocotb.test()
async def clean(dut):
    """Error-free channel: every PL locks at its own random bit offset; no FEC corrections."""
    ag, pl = await run(dut, "phy_clean", RsPlCfg(skew={1: 2, 3: 1}))
    cnt = fec_ok(pl)
    assert all(c == (0, 0, 0) for c in cnt.values()), cnt
    for s in "ab":
        assert int(getattr(dut, f"{s}_pcs_lock").value) == (1 << pl.npl) - 1


@cocotb.test()
async def fec(dut):
    """A third of the codewords with 1-15 symbol errors: all corrected, the DL sees no bad flit."""
    ag, pl = await run(dut, "phy_fec", RsPlCfg(p_sym=0.35, latency=3))
    fec_ok(pl, need_corr=True)
    for s in "ab":
        for p in range(cs.NP):
            assert pl.chk[(s, p)].replayed == 0, f"{s}{p}: replays on a fully corrected channel"


@cocotb.test()
async def lossy(dut):
    """Corrected codewords and uncorrectable ones (sync headers 00: Bad Flits and flit data errors): the
    DL replays, nothing is lost."""
    ag, pl = await run(dut, "phy_lossy", RsPlCfg(p_sym=0.2, p_fec=0.03, latency=2))
    fec_ok(pl, need_corr=True, need_unc=True)


@cocotb.test()
async def los(dut):
    """Loss of signal on PL 0 of b's receiver, after the traffic (a DL reset loses transactions in
    flight): b's PCS loses lock and sends Local Fault, both DLs go down after the fault delay, the signal
    returns at a new bit offset, the PCS relocks, firmware re-enables the DLs and the links come back."""
    ag, pl = await run(dut, "phy_los", RsPlCfg(), n_req=20)
    l = pl.link[("a", 0)]                    # a transmits on PL 0, b receives
    l.los.append((l.words + 10, 600))
    down, t_up, lock_lost = set(), None, False
    fw_wait = {(s, p): 0 for s in "ab" for p in range(cs.NP)}
    for cyc in range(80000):
        await FallingEdge(dut.clk)
        ls = link_states(dut)
        pl.step(ls)
        lock_lost |= not int(dut.b_pcs_lock.value) & 1
        for s in "ab":
            fw = 0
            for p in range(cs.NP):
                if ls[(s, p)] < 2:
                    down.add((s, p))
                if ls[(s, p)] == 1:
                    fw_wait[(s, p)] += 1
                    if fw_wait[(s, p)] == 20:
                        fw |= 1 << p
                else:
                    fw_wait[(s, p)] = 0
            getattr(dut, f"{s}_dl_fw_enable").value = fw
        if ("a", 0) in down and ("b", 0) in down and \
                all(int(getattr(dut, f"{s}_link_up").value) == (1 << cs.NP) - 1 for s in "ab"):
            t_up = cyc
            break
    assert lock_lost, "b's PCS kept lock without a signal"
    assert t_up is not None, f"links not back up; down {down}, states {link_states(dut)}"
    assert l.stats["off"] == 1
    assert int(dut.b_pcs_lock.value) == (1 << pl.npl) - 1
    assert down <= {("a", 0), ("b", 0)}, f"other DLs went down: {down}"
    pl.end_check()
    dut._log.info(f"loss of signal: lock lost, DL 0 down on both sides, relocked and up after {t_up} cycles")


@cocotb.test()
async def contain(dut):
    """Error containment through the PCS: inverted CRCs, both DLs to DL Idle, back up."""
    ag, pl = await run(dut, "phy_contain", RsPlCfg(), n_req=20)
    await containment(dut, pl)


# ras_pkg::ras_ctl_t bits and ras_stat_t fields (packed, first field highest)
RAS_EN, RAS_CLR, RAS_CTL_ERR, RAS_POISON = 8, 4, 2, 1
RAS_FIELDS = [("drop", 4), ("link_down", 4), ("iso_sent", 4), ("ctl_err", 1), ("poison", 1), ("first_vld", 1),
              ("first_type", 1), ("first_port", 2), ("drop_cnt", 32), ("poison_cnt", 32)]


def ras_stat(dut, s):
    v, out = int(getattr(dut, f"{s}_ras_stat").value), {}
    for name, w in reversed(RAS_FIELDS):
        out[name] = v & ((1 << w) - 1)
        v >>= w
    return out


class RasHook:
    """Run hook: Drop Mode enabled in both stations from cycle 1 (run() clears the pins at reset); with
    ctl_err_at, one UPLI Control Error pulse at station a at that cycle."""

    def __init__(self, dut, ctl_err_at=None):
        self.dut, self.t, self.done = dut, ctl_err_at, ctl_err_at is None

    def __call__(self, cyc):
        if cyc == 1:
            self.dut.a_ras_ctl.value = self.dut.b_ras_ctl.value = RAS_EN
        if cyc == self.t:
            self.dut.a_ras_ctl.value = RAS_EN | RAS_CTL_ERR
        if self.t is not None and cyc == self.t + 1:
            self.dut.a_ras_ctl.value = RAS_EN
            self.done = True


ALL = (1 << cs.NP) - 1


@cocotb.test()
async def ras_link_down(dut):
    """Link Down with traffic in flight: both stations' TLs go to Drop Mode on all ports and send ISOLATE
    to their Originator on port 0; both Originators enter Isolation Mode and complete everything outstanding
    with dummy CMPTOs; every credit still comes home."""
    t0 = 3600                                # words of PL 0 (one per NP cycles): just after the link-up
    ag, pl = await run(dut, "phy_ras_ld", RsPlCfg(lf=[("b", 0, t0, 600)]), allow_resets=True, n_req=400,
                       hook=RasHook(dut), agent_kw={"watchdog": 20000 * cs.NP})
    for s in "ab":
        r = ras_stat(dut, s)
        dut._log.info(f"{s}: RAS {r}; Originator {ag[s].iso}, dummy CMPTO {ag[s].cmpto}, discarded {ag[s].discarded}")
        assert r["drop"] == ALL and r["link_down"] & 1 and r["iso_sent"] == 1 and not r["ctl_err"], r
        assert r["first_vld"] and r["first_type"] == 0 and r["first_port"] == 0, r
        assert ag[s].iso is not None and ag[s].iso[0] == "ISOLATE response", ag[s].iso
        assert sum(ag[s].cmpto.values()) > 0, "nothing was outstanding at the Link Down"
    # firmware recovery: clear Drop Mode and the log
    dut.a_ras_ctl.value = RAS_CLR
    await FallingEdge(dut.clk)
    dut.a_ras_ctl.value = 0
    await FallingEdge(dut.clk)
    r = ras_stat(dut, "a")
    assert r["drop"] == 0 and not r["first_vld"] and r["drop_cnt"] == 0, r


@cocotb.test()
async def ras_ctl_err(dut):
    """A UPLI Control Error at station a: a's TL drops all ports (no ISOLATE: the link is fine); b's
    requests to a and a's own requests go unanswered, so both Originators' watchdogs expire into
    Isolation Mode. Station b stays out of Drop Mode; the links stay up."""
    # a's TL drops everything, so it returns no TL credits to b: b's last requests wait in b's UPLI buffers
    # (their UPLI credits stay out) until the recovery resets the stations
    ag, pl = await run(dut, "phy_ras_ctl", RsPlCfg(), n_req=400, hook=RasHook(dut, ctl_err_at=3600 * cs.NP),
                       agent_kw={"watchdog": 8000 * cs.NP}, credits_lost=[("b", "req"), ("b", "orig")])
    ra, rb = ras_stat(dut, "a"), ras_stat(dut, "b")
    for s in "ab":
        dut._log.info(f"{s}: RAS {ras_stat(dut, s)}; Originator {ag[s].iso}, dummy CMPTO {ag[s].cmpto}")
        assert ag[s].iso is not None and ag[s].iso[0] == "watchdog", ag[s].iso
    assert ra["drop"] == ALL and ra["ctl_err"] and ra["iso_sent"] == 0 and ra["first_type"] == 1, ra
    assert rb["drop"] == 0 and not rb["first_vld"], rb
    assert ra["drop_cnt"] > 0, ra
    assert all(int(getattr(dut, f"{s}_link_up").value) == ALL for s in "ab")
