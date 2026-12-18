"""Two accelerator stations with management (tb_accel: ualink_accel = station + PCS + RS-FEC + UPLI parity +
APB register space), linked at the PMA. The firmware (apb_fw.Firmware) configures the stations and brings
the links up through the registers only; random two-way traffic on every port; the register space must
report what the stations did (link status, FEC and DL event counters, RAS, interrupts), UPLI parity errors
must poison data or put the TL into Drop Mode, and firmware clears the RAS state.
"""
import os

import cocotb
from cocotb.triggers import FallingEdge

import cocotb_station as cs
from apb_fw import Firmware, addr, field, val
from phy_pl import PmaPl
from rs_pl import RsPlCfg

NP = cs.NP
ALL = (1 << NP) - 1
SEC = os.environ.get("SEC") == "1"     # tb_accel built with SEC = 1: only the UALinkSec test runs
IDS = {"a": 21, "b": 6}                # accelerator IDs (the agents' PhysAccIDs)
CTL_IRQ = 0b000011                  # IRQ bits 0 (RAS error) and 1 (UPLI parity)


class AccelPl(PmaPl):
    cfg_pins = ()                   # all configuration goes through the registers

    def __init__(self, *a, init=(), dev_ids=None, **kw):
        """init: register writes after CFG, the same for both stations, or {station: writes}."""
        super().__init__(*a, **kw)
        self.fw = {s: Firmware(self.dut, s, self.np, dev_id=(dev_ids or {}).get(s, 5),
                               init=init[s] if isinstance(init, dict) else init) for s in "ab"}
        self.firmware = self                  # cs.run calls firmware.step() every cycle
        for s in "ab":
            self.sig(s, "inj").value = 0

    def step(self, link_state=None):
        """Called twice per cycle by cs.run: as the firmware (no argument) and as the PL model."""
        if link_state is None:
            for f in self.fw.values():
                f.step()
        else:
            super().step(link_state)

    def station(self, s):
        return getattr(self.dut, f"u_{s}").u_phy.u_rs

    def end_check(self):
        super().end_check()
        for s in "ab":
            assert int(self.sig(s, "par_bad").value) == 0, f"{s}: wrong outbound UPLI parity"


async def run(dut, name, cfg, n_req=60, hook=None, init=(), dev_ids=None, **kw):
    box = []

    def make_pl(d, rng):
        pl = AccelPl(d, NP, cfg, rng, init=init, dev_ids=dev_ids)
        box.append(pl)
        return pl
    ag, pl = await cs.run(dut, name, n_req, None, make_pl=make_pl, hook=hook, **kw)
    pl.end_check()
    return ag, pl


class Inject:
    """Run hook: one parity error injection (tb P_inj code) at station s at cycle t."""

    def __init__(self, dut, s, t, code):
        self.dut, self.s, self.t, self.code, self.done = dut, s, t, code, False

    def __call__(self, cyc):
        sig = getattr(self.dut, f"{self.s}_inj")
        if cyc == self.t:
            sig.value = self.code
        elif cyc == self.t + 1:
            sig.value = 0
        elif cyc > self.t + 1 and int(getattr(self.dut, f"{self.s}_inj_done").value) > 0:
            self.done = True


@cocotb.test(skip=SEC)
async def traffic(dut):
    """Firmware over APB only; FEC corrections and Bad Flits on the channel; afterwards the registers agree
    with the stations: ID, link status, FEC counters, DL event counters, no RAS error, link-change
    interrupts (pending, masked until enabled, write-1-to-clear), pslverr on an unmapped address."""
    ag, pl = await run(dut, "accel_traffic", RsPlCfg(p_sym=0.2, p_fec=0.01, latency=2))
    for s in "ab":
        fw = pl.fw[s]
        assert sum(fw.enables) >= NP
        v, e = await fw.rd("ID")
        assert v == 0x55AC0200 and not e, hex(v)
        for p in range(NP):
            v, _ = await fw.rd(f"LINK_P{p}")
            assert field(v, f"link_state{p}") == 3 and field(v, f"link_up{p}") == 1, hex(v)
            assert field(v, f"peer_init{p}") == 1
            for k, names in enumerate((("bad_rx", "replay"), ("replay_req", "llr_err"), ("unpack_err", "msg_err"),
                                       ("frame_err", "unpack_ovf"))):
                v, _ = await fw.rd(f"DLEV{k}_P{p}")
                for j, n in enumerate(names):
                    got, exp = field(v, f"ev_{n}{p}"), min(fw.ev[p][2 * k + j], 0xFFFF)
                    assert got == exp, f"{s} port {p} {n}: register {got}, station {exp}"
        w0 = pl.fec_counts()[s]                 # the channel keeps making errors while firmware reads
        regs = [0, 0, 0]
        for q in range(pl.npl):
            for i, r in enumerate(("FEC_CORR_Q", "FEC_UNCORR_Q", "FEC_SYM_Q")):
                regs[i] += (await fw.rd(f"{r}{q}"))[0]
        w1 = pl.fec_counts()[s]
        assert all(a <= r <= b for a, r, b in zip(w0, regs, w1)) and regs[0] > 0, \
            f"{s}: FEC registers {regs}, station {w0} .. {w1}"
        v, _ = await fw.rd("RAS_STATUS")
        assert v == 0, hex(v)
        v, e = await fw.rd(0xFFC)
        assert e == 1 and v == 0
        v, _ = await fw.rd("IRQ_STATUS")
        assert field(v, "irq_status") >> 2 == ALL, f"{s}: link change interrupts {v:#x}"
        assert int(getattr(dut, f"{s}_irq").value) == 0
        await fw.wr("IRQ_EN", 0x3C)
        assert int(getattr(dut, f"{s}_irq").value) == 1
        await fw.wr("IRQ_STATUS", 0x3F)
        await FallingEdge(dut.clk)
        assert int(getattr(dut, f"{s}_irq").value) == 0
        dut._log.info(f"{s}: registers agree; FEC {regs}, DL events {fw.ev}")


@cocotb.test(skip=SEC)
async def parity_poison(dut):
    """A UPLI Data Error (OrigData data parity) at station a: the beat is poisoned and delivered (b's
    Completer sees OrigDataError), counted, logged; no Drop Mode; the traffic completes."""
    ag, pl = await run(dut, "accel_poison", RsPlCfg(), n_req=100, hook=Inject(dut, "a", 3300 * NP, 1))
    fw = pl.fw["a"]
    assert ag["b"].poisoned == 1, ag["b"].poisoned
    v, _ = await fw.rd("RAS_POISON_CNT")
    assert v == 1
    v, _ = await fw.rd("RAS_STATUS")
    assert field(v, "ras_poison") == 1 and field(v, "ras_drop") == 0 and not field(v, "ras_first_vld"), hex(v)
    v, _ = await fw.rd("PAR_ERR")
    assert v == 1 << 17, hex(v)


@cocotb.test(skip=SEC)
async def parity_ctl(dut):
    """A UPLI Control Error (Req parity) at station a: the beat is dropped, a's TL drops all ports, the
    interrupt fires; both Originators time out into Isolation Mode. Firmware reads the log, clears the
    parity log, the interrupt and Drop Mode."""
    ag, pl = await run(dut, "accel_ctl", RsPlCfg(), n_req=300, hook=Inject(dut, "a", 3300 * NP, 2),
                       init=[("IRQ_EN", CTL_IRQ)], agent_kw={"watchdog": 8000 * NP}, credits_lost=[("a", "req"), ("b", "req"), ("b", "orig")])
    fw = pl.fw["a"]
    for s in "ab":
        assert ag[s].iso is not None and ag[s].iso[0] == "watchdog", ag[s].iso
    assert int(dut.a_irq.value) == 1 and int(dut.b_irq.value) == 0
    v, _ = await fw.rd("RAS_STATUS")
    assert field(v, "ras_drop") == ALL and field(v, "ras_ctl_err") and field(v, "ras_first_type") == 1, hex(v)
    assert field(v, "ras_iso_sent") == 0
    v, _ = await fw.rd("PAR_ERR")
    assert v == 1 << 1, hex(v)
    v, _ = await fw.rd("IRQ_STATUS")
    assert field(v, "irq_status") & CTL_IRQ == CTL_IRQ, hex(v)
    dropped, _ = await fw.rd("RAS_DROP_CNT")
    # recovery
    await fw.wr("PAR_ERR", 0x7FFFF)
    await fw.wr("CTRL", val(ras_clr=1))
    await fw.wr("IRQ_STATUS", 0x3F)
    await FallingEdge(dut.clk)
    v, _ = await fw.rd("RAS_STATUS")
    assert v == 0, hex(v)
    assert (await fw.rd("PAR_ERR"))[0] == 0
    assert int(dut.a_irq.value) == 0
    dut._log.info(f"control error: {dropped} beats dropped; Drop Mode, logs and interrupt cleared by firmware")


def sec_init(s):
    """Firmware writes that turn UALinkSec on at station s: master keys (write-only), peer, threshold, modes,
    then the initial key derivation."""
    peer = IDS["b" if s == "a" else "a"]
    w = []
    for k, key in enumerate(cs.SEC_MK):
        v = int.from_bytes(key, "big")
        w += [(f"SEC_MK{8 * k + i}", (v >> (32 * i)) & 0xFFFF_FFFF) for i in range(8)]
    w += [("SEC_THRESHOLD", cs.SEC_THRESHOLD), ("SEC_PEER0", val(sec_peer_id0=peer, sec_peer_port0=0, sec_peer_en0=1)),
          ("SEC_CTRL", val(sec_en=1, sec_enc=1, sec_auth=1)),
          ("SEC_CTRL", val(sec_en=1, sec_enc=1, sec_auth=1, sec_start=1))]
    return w


@cocotb.test(skip=not SEC)
async def sec(dut):
    """UALinkSec configured by firmware only (SEC_* registers): encrypted and authenticated traffic both ways on
    every port over the PCS / FEC / PMA, KeyDerive flows under traffic, a master key swap requested through
    SEC_CTRL; the keys read back as 0; the status registers agree with the stations."""
    class Swap:
        done = False                  # cs.run ends only after the swap was asked

        def __call__(self, cyc):
            if cyc == 4000 * NP:
                for s in "ab":
                    box[0].fw[s].apb.write(addr("SEC_CTRL"), val(sec_en=1, sec_enc=1, sec_auth=1, sec_swap=1))
                self.done = True
    box = []

    def make_pl(d, rng):
        pl = AccelPl(d, NP, RsPlCfg(p_sym=0.1, latency=2), rng, init={s: sec_init(s) for s in "ab"},
                     dev_ids=IDS)
        box.append(pl)
        return pl
    # the accelerators start once firmware turned UALinkSec on (else the first requests would leave in clear)
    ag, pl = await cs.run(dut, "accel_sec", 120, None, make_pl=make_pl, hook=Swap(), agent_kw={"start_at": 1000})
    pl.end_check()
    for s in "ab":
        fw = pl.fw[s]
        v, _ = await fw.rd("SEC_STATUS")
        assert field(v, "sec_ready") == ALL and field(v, "sec_failed") == 0 and field(v, "sec_err") == 0, hex(v)
        v, _ = await fw.rd("SEC_SWAPS")
        assert all(field(v, f"sec_swaps{p}") == 1 for p in range(min(NP, 2))), f"{s}: swaps {v:#x}"
        for p in range(NP):
            v, _ = await fw.rd(f"SEC_CNT_P{p}")
            assert field(v, f"sec_rolls{p}") >= 2 and field(v, f"sec_auth_fail{p}") == 0, hex(v)
        for i in range(16):
            v, e = await fw.rd(f"SEC_MK{i}")
            assert v == 0 and not e, f"{s}: SEC_MK{i} reads {v:#x}"
        st = cs.sec_stat(dut, s)
        dut._log.info(f"{s}: UALinkSec registers agree; {st}")
