"""Two accelerator stations with management (tb_accel: ualink_accel = station + PCS + RS-FEC + UPLI parity +
APB register space), linked at the PMA. Register-level firmware (ualink_vip.apb.Firmware) configures the
stations and brings the links up through the registers only; VIP accelerators run random two-way traffic on
every port (station_tests.StationTest). The register space must report what the stations did (link status,
FEC and DL event counters, RAS, interrupts); UPLI parity errors must poison data or put the TL into Drop
Mode; firmware clears the RAS state. The harness generates the accelerators' parity and checks the
stations' (SYS-ERR-1 on <s>_par_bad).

SEC=1 (tb_accel built with SEC = 1): only the AccelSecTest classes run.
"""
from __future__ import annotations

import os

import cocotb
import pyuvm
from cocotb.triggers import FallingEdge

from ualink_vip.apb import Firmware, addr, field, val
from ualink_vip.env.tap import Tap
from ualink_vip.pl import PmaPl, RsPlCfg
from ualink_vip.sys.station import SEC_INC_MK, SEC_MK, SEC_THRESHOLD, sec_stat
from station_tests import NP, StationTest

SEC = os.environ.get("SEC", "0") == "1"
ALL = (1 << NP) - 1
IDS = {"a": 21, "b": 6}
CTL_IRQ = 0b000011                  # IRQ bits 0 (RAS error) and 1 (UPLI parity)


class AccelLink(PmaPl):
    """PMA link model plus the two stations' firmware (stepped by the station control first)."""
    cfg_pins = ()                   # all configuration goes through the registers
    in_pins = PmaPl.in_pins + ("inj",)

    def __init__(self, dut, np, cfg, rng, chk, init=(), dev_ids=None, auth=False):
        super().__init__(dut, np, cfg, rng, chk, auth=auth)
        self.fw = {s: Firmware(dut, s, np, dev_id=(dev_ids or {}).get(s, 5),
                               init=init[s] if isinstance(init, dict) else init, chk=chk) for s in "ab"}
        self.firmware = self

    def step(self, link_state=None):
        """With no argument: the firmware step; else the link step."""
        if link_state is None:
            for f in self.fw.values():
                f.step()
        else:
            super().step(link_state)

    def station(self, s):
        return getattr(self.dut, f"u_{s}").u_phy.u_rs

    def end_check(self, fail):
        super().end_check(fail)
        for s in "ab":
            if int(self.sig(s, "par_bad").value):
                fail("SYS-ERR-1", f"{s}: wrong outbound UPLI parity")
            for e in self.fw[s].errors:
                fail("SYS-ERR-1", f"{s}: firmware: {e}")


class AccelTest(StationTest):
    INIT = ()                       # register writes after CFG (or {station: writes})
    DEV_IDS = None

    def make_link(self):
        cfg = self.link_cfg()
        return lambda dut, rng, chk: AccelLink(dut, NP, cfg, rng, chk, init=self.INIT, dev_ids=self.DEV_IDS,
                                               auth=SEC)

    def link_cfg(self):
        return RsPlCfg()

    @property
    def fw(self):
        return self.ctl.link.fw


class Inject:
    """One parity error injection (tb_accel P_inj code) at station s at cycle t."""

    def __init__(self, s, t, code):
        self.s, self.t, self.code, self.done = s, t, code, False

    def __call__(self, cyc):
        dut = cocotb.top
        sig = getattr(dut, f"{self.s}_inj")
        if cyc == self.t:
            sig.value = self.code
        elif cyc == self.t + 1:
            sig.value = 0
        elif cyc > self.t + 1 and int(getattr(dut, f"{self.s}_inj_done").value) > 0:
            self.done = True


@pyuvm.test(skip=SEC)
class AccelTrafficTest(AccelTest):
    """Firmware over APB only; FEC corrections and uncorrectable codewords on the channel; afterwards the
    registers agree with the stations: ID, link status, FEC counters, DL event counters, no RAS error,
    link-change interrupts (pending, masked until enabled, write-1-to-clear), pslverr on an unmapped
    address."""

    def link_cfg(self):
        return RsPlCfg(p_sym=0.2, p_fec=0.01, latency=2)

    async def finish(self):
        dut, link = cocotb.top, self.ctl.link
        for s in "ab":
            fw = self.fw[s]
            exp = lambda c, m: c or self.chk.fail("SYS-ERR-1", f"{s}: {m}")  # noqa: E731
            exp(sum(fw.enables) >= NP, f"DL enables {fw.enables}")
            v, e = await fw.rd("ID")
            exp(v == 0x55AC0200 and not e, f"ID {v:#x}")
            for p in range(NP):
                v, _ = await fw.rd(f"LINK_P{p}")
                exp(field(v, f"link_state{p}") == 3 and field(v, f"link_up{p}") == 1 and
                    field(v, f"peer_init{p}") == 1, f"LINK_P{p} {v:#x}")
                for k, names in enumerate((("bad_rx", "replay"), ("replay_req", "llr_err"),
                                           ("unpack_err", "msg_err"), ("frame_err", "unpack_ovf"))):
                    v, _ = await fw.rd(f"DLEV{k}_P{p}")
                    for j, n in enumerate(names):
                        got, want = field(v, f"ev_{n}{p}"), min(fw.ev[p][2 * k + j], 0xFFFF)
                        exp(got == want, f"port {p} {n}: register {got}, station {want}")
            w0 = link.fec_counts()[s]               # the channel keeps making errors while firmware reads
            regs = [0, 0, 0]
            for q in range(link.npl):
                for i, r in enumerate(("FEC_CORR_Q", "FEC_UNCORR_Q", "FEC_SYM_Q")):
                    regs[i] += (await fw.rd(f"{r}{q}"))[0]
            w1 = link.fec_counts()[s]
            exp(all(a <= r <= b for a, r, b in zip(w0, regs, w1)) and regs[0] > 0,
                f"FEC registers {regs}, station {w0} .. {w1}")
            v, _ = await fw.rd("RAS_STATUS")
            exp(v == 0, f"RAS_STATUS {v:#x}")
            v, e = await fw.rd(0xFFC)
            exp(e == 1 and v == 0, "no pslverr on an unmapped address")
            v, _ = await fw.rd("IRQ_STATUS")
            exp(field(v, "irq_status") >> 2 == ALL, f"link change interrupts {v:#x}")
            exp(int(getattr(dut, f"{s}_irq").value) == 0, "interrupt while masked")
            await fw.wr("IRQ_EN", 0x3C)
            exp(int(getattr(dut, f"{s}_irq").value) == 1, "no interrupt once enabled")
            await fw.wr("IRQ_STATUS", 0x3F)
            await FallingEdge(dut.clk)
            exp(int(getattr(dut, f"{s}_irq").value) == 0, "interrupt not cleared")
            self.logger.info(f"{s}: registers agree; FEC {regs}, DL events {fw.ev}")


@pyuvm.test(skip=SEC)
class AccelPoisonTest(AccelTest):
    """A UPLI Data Error (OrigData data parity) at station a: the beat is poisoned and delivered (b's
    Completer sees OrigDataError), counted, logged; no Drop Mode; the traffic completes."""
    N = 100
    SC = dict(poison_ok=True)

    def build_phase(self):
        super().build_phase()
        self.poisoned = 0

        def count(it):
            self.poisoned += sum(1 for b in it.beats if b.error)
        self.tap = Tap("poison_tap", self, count)

    def connect_phase(self):
        self.env.agent("b_c").monitor.req_ap.connect(self.tap.analysis_export)

    def scenario(self):
        self.ctl.hooks.append(Inject("a", 3300 * NP, 1))

    async def finish(self):
        fw = self.fw["a"]
        if self.poisoned != 1:
            self.chk.fail("SYS-ERR-1", f"b's Completer got {self.poisoned} poisoned beats")
        v, _ = await fw.rd("RAS_POISON_CNT")
        r, _ = await fw.rd("RAS_STATUS")
        p, _ = await fw.rd("PAR_ERR")
        if v != 1 or not (field(r, "ras_poison") == 1 and field(r, "ras_drop") == 0 and
                          not field(r, "ras_first_vld")) or p != 1 << 17:
            self.chk.fail("SYS-ERR-1", f"poison count {v}, RAS_STATUS {r:#x}, PAR_ERR {p:#x}")


@pyuvm.test(skip=SEC)
class AccelCtlErrTest(AccelTest):
    """A UPLI Control Error (Req parity) at station a: the beat is dropped, a's TL drops all ports, the
    interrupt fires; both Originators time out into Isolation Mode. Firmware reads the log, clears the
    parity log, the interrupt and Drop Mode."""
    N = 300
    INIT = [("IRQ_EN", CTL_IRQ)]
    SC = dict(allow_drop=True, watchdog=8000 * NP, cr4_skip={"a_o": ("req",), "b_o": ("req", "orig")})

    def scenario(self):
        self.ctl.hooks.append(Inject("a", 3300 * NP, 2))

    async def finish(self):
        dut, fw = cocotb.top, self.fw["a"]
        exp = lambda c, m: c or self.chk.fail("SYS-ERR-1", m)  # noqa: E731
        for s in "ab":
            drv = self.agent(f"{s}_o").driver
            if drv.iso is None or drv.iso[0] != "watchdog":
                self.chk.fail("UPLI-ISO-1", f"{s}: Originator {drv.iso}")
        exp(int(dut.a_irq.value) == 1 and int(dut.b_irq.value) == 0, "interrupts")
        v, _ = await fw.rd("RAS_STATUS")
        exp(field(v, "ras_drop") == ALL and field(v, "ras_ctl_err") and field(v, "ras_first_type") == 1 and
            field(v, "ras_iso_sent") == 0, f"RAS_STATUS {v:#x}")
        v, _ = await fw.rd("PAR_ERR")
        exp(v == 1 << 1, f"PAR_ERR {v:#x}")
        v, _ = await fw.rd("IRQ_STATUS")
        exp(field(v, "irq_status") & CTL_IRQ == CTL_IRQ, f"IRQ_STATUS {v:#x}")
        dropped, _ = await fw.rd("RAS_DROP_CNT")
        await fw.wr("PAR_ERR", 0x7FFFF)                  # recovery
        await fw.wr("CTRL", val(ras_clr=1))
        await fw.wr("IRQ_STATUS", 0x3F)
        await FallingEdge(dut.clk)
        v, _ = await fw.rd("RAS_STATUS")
        exp(v == 0, f"RAS_STATUS after clearing {v:#x}")
        exp((await fw.rd("PAR_ERR"))[0] == 0, "PAR_ERR not cleared")
        exp(int(dut.a_irq.value) == 0, "interrupt not cleared")
        self.logger.info(f"control error: {dropped} beats dropped; Drop Mode, logs and interrupt cleared")


def sec_init(s, inc=None):
    """Firmware writes that turn UALinkSec on at station s: master keys (write-only), peer, threshold, modes,
    then the initial key derivation. inc: (Switch ID, its port on our port 0) with INC security (CS 8.6)."""
    on = dict(sec_en=1, sec_enc=1, sec_auth=1, sec_inc_en=int(inc is not None))
    peer = IDS["b" if s == "a" else "a"]
    w = []
    for reg, keys in (("SEC_MK", SEC_MK), ("SEC_INC_MK", SEC_INC_MK if inc else ())):
        for k, key in enumerate(keys):
            v = int.from_bytes(key, "big")
            w += [(f"{reg}{8 * k + i}", (v >> (32 * i)) & 0xFFFF_FFFF) for i in range(8)]
    if inc:
        w += [("SEC_INC_PEER", val(sec_inc_id=inc[0], sec_inc_port=inc[1]))]
    w += [("SEC_THRESHOLD", SEC_THRESHOLD), ("SEC_PEER0", val(sec_peer_id0=peer, sec_peer_port0=0, sec_peer_en0=1)),
          ("SEC_CTRL", val(**on)), ("SEC_CTRL", val(**on, sec_start=1))]
    return w


SWAP_AT = 4000 * NP                 # cycle of the key swap request
# A swap waits for the KeyDerive flow that is open and then needs one of its own. A flow took up to about 3600 cycles
# on this link (three Request / Response round trips with symbol errors): two flows, times two as margin.
SWAP_MAX = 2 * 2 * 3600


async def swap_wait(test, s, reg, name, want, what):
    """Firmware polls a per-port status field at station s until it reads want: the traffic can end before the swap
    has had its effect. Fails with what SWAP_MAX cycles after the swap request."""
    while (v := field((await test.fw[s].rd(reg))[0], name)) != want:
        if test.ctl.cyc > SWAP_AT + SWAP_MAX:
            test.chk.fail("SYS-SEC-1", f"{s}: {what}: {name} {v:#b}, not {want:#b}, {SWAP_MAX} cycles after the "
                                       "swap request")
            return


class Swap:
    """A master key swap requested through SEC_CTRL at cycle t (both stations, or only one)."""

    def __init__(self, test, t, only="ab", **ctrl):
        self.test, self.t, self.only, self.done = test, t, only, False
        self.ctrl = dict(sec_en=1, sec_enc=1, sec_auth=1, sec_swap=1, **ctrl)

    def __call__(self, cyc):
        if cyc == self.t:
            for s in self.only:
                self.test.fw[s].apb.write(addr("SEC_CTRL"), val(**self.ctrl))
            self.done = True


@pyuvm.test(skip=not SEC)
class AccelSecTest(AccelTest):
    """UALinkSec configured by firmware only (SEC_* registers): encrypted and authenticated traffic both
    ways on every port over the PCS / FEC / PMA, KeyDerive flows under traffic, a master key swap through
    SEC_CTRL; the keys read back as 0; the status registers agree with the stations. The accelerators start
    once firmware turned UALinkSec on."""
    N = 120
    INIT = {s: sec_init(s) for s in "ab"}
    DEV_IDS = IDS
    SC = dict(sec=False, start_at=1000)

    def link_cfg(self):
        return RsPlCfg(p_sym=0.1, latency=2)

    def scenario(self):
        self.ctl.hooks.append(Swap(self, SWAP_AT))

    async def finish(self):
        for s in "ab":
            fw = self.fw[s]
            exp = lambda c, m: c or self.chk.fail("SYS-SEC-1", f"{s}: {m}")  # noqa: E731
            await swap_wait(self, s, "SEC_STATUS", "sec_swap_active", 0, "key swap stuck")
            v, _ = await fw.rd("SEC_STATUS")
            exp(field(v, "sec_ready") == ALL and field(v, "sec_failed") == 0 and field(v, "sec_err") == 0,
                f"SEC_STATUS {v:#x}")
            v, _ = await fw.rd("SEC_SWAPS")
            exp(all(field(v, f"sec_swaps{p}") == 1 for p in range(min(NP, 2))), f"SEC_SWAPS {v:#x}")
            for p in range(NP):
                v, _ = await fw.rd(f"SEC_CNT_P{p}")
                exp(field(v, f"sec_rolls{p}") >= 2 and field(v, f"sec_auth_fail{p}") == 0, f"SEC_CNT_P{p} {v:#x}")
            for i in range(16):
                v, e = await fw.rd(f"SEC_MK{i}")
                exp(v == 0 and not e, f"SEC_MK{i} reads {v:#x}")
            self.logger.info(f"{s}: UALinkSec registers agree; {sec_stat(cocotb.top, s)}")


@pyuvm.test(skip=not SEC)
class AccelIncSecTest(AccelTest):
    """INC security (CS 8.6) configured by firmware only (SEC_INC_* registers) at station a, next to the end-to-end
    keys. The link partner b is an accelerator, not a switch: when the key swap makes a's link resource send its
    INC KeyRoll, b has to drop it and report it (8.7), a's swap can never complete on the link (the watchdog
    reports that, 8.5.7.4.2), and the end-to-end traffic must go on undisturbed."""
    N = 120
    INC = (900, 4)
    INIT = {"a": [("SEC_SWAP_DELAY", val(sec_swap_delay=0, sec_swap_timeout=3000)), *sec_init("a", INC)],
            "b": sec_init("b")}
    DEV_IDS = IDS
    SC = dict(sec=False, start_at=1600)

    def link_cfg(self):
        return RsPlCfg(latency=2)

    def scenario(self):
        for (s, _), c in self.ctl.link.chk.items():
            c.tl_chk.to_switch = s == "a"
        self.ctl.hooks.append(Swap(self, SWAP_AT, only="a", sec_inc_en=1))

    async def finish(self):
        for s in "ab":
            fw, at_a = self.fw[s], s == "a"
            exp = lambda c, m: c or self.chk.fail("SYS-SEC-1", f"{s}: {m}")  # noqa: E731
            if at_a:
                await swap_wait(self, s, "SEC_STATUS", "sec_swap_to", ALL, "no key swap timeout")
            else:
                await swap_wait(self, s, "SEC_INC_STATUS", "sec_inc_err", ALL, "INC KeyRoll not reported")
            v, _ = await fw.rd("SEC_INC_STATUS")
            exp(field(v, "sec_inc_err") == (0 if at_a else ALL) and field(v, "sec_inc_failed") == 0,
                f"SEC_INC_STATUS {v:#x}")
            v, _ = await fw.rd("SEC_STATUS")
            exp(field(v, "sec_ready") == ALL and field(v, "sec_failed") == 0 and field(v, "sec_err") == 0 and
                field(v, "sec_swap_to") == (ALL if at_a else 0), f"SEC_STATUS {v:#x}")
            v, _ = await fw.rd("SEC_INC_PEER")
            exp((field(v, "sec_inc_id"), field(v, "sec_inc_port")) == (self.INC if at_a else (0, 0)),
                f"SEC_INC_PEER {v:#x}")
            for p in range(NP):
                v, _ = await fw.rd(f"SEC_CNT_P{p}")
                exp(field(v, f"sec_rolls{p}") >= 2 and field(v, f"sec_auth_fail{p}") == 0, f"SEC_CNT_P{p} {v:#x}")
            for i in range(16):
                v, e = await fw.rd(f"SEC_INC_MK{i}")
                exp(v == 0 and not e, f"SEC_INC_MK{i} reads {v:#x}")
