"""Station-side UPLI BFM for VIP peers in layer B2B tests (CS chapter 2, 4.3).

Binds to the same SV wires a ualink_station owns on side `s` ("a" or "b"):
  <s>_o_*   station plays Completer to accelerator Originator <s>_o (receives Req+OrigData, sends RdRsp/WrRsp)
  <s>_c_*   station plays Originator to accelerator Completer <s>_c (sends Req+OrigData, receives RdRsp/WrRsp)

Obeys upli_if_chk SVA (connection handshake, CreditInitDone + hold, per-beat VC+pool credits, contiguous
OrigData beats, TDM phase) so the exact same UpliOriginatorDriver / UpliCompleterDriver / UpliMonitor /
UpliScoreboard / SVA work identically whether side `s` is RTL IP or a Python VIP peer.
"""
from __future__ import annotations

import random
from collections import deque

from ualink._gen import UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.upli.credit import POOL

from ..cfg import UpliCfg
from ..upli import rules
from ..upli.credit import CreditRx, CreditTx
from ..upli.vif import COMP_OUT, ORIG_OUT, UpliVif


class UpliStationPort:
    """Cycle-stepped station-side UPLI endpoint (one port, NUM_PORTS=1)."""

    def __init__(self, dut, side: str, seed: int = 1,
                 req_pool: int = 4, orig_pool: int = 8, rd_pool: int = 8, wr_pool: int = 4, vc_bufs: int = 1):
        self.dut, self.side = dut, side
        self.rng = random.Random(seed)
        self.vo = UpliVif(dut, UpliCfg(f"{side}_o", num_ports=1))
        self.vc = UpliVif(dut, UpliCfg(f"{side}_c", num_ports=1))
        self.vo.zero(COMP_OUT)
        self.vc.zero(ORIG_OUT)

        # Inbound UPLI credits we grant to local accelerator Originator (o) and Completer (c)
        self.rx_o = {
            "req": CreditRx(1, (req_pool, vc_bufs), 4, self.rng, (1, 2)),
            "orig": CreditRx(1, (orig_pool, vc_bufs), 4, self.rng, (1, 2)),
        }
        self.rx_c = {
            "rd": CreditRx(1, (rd_pool, vc_bufs), 4, self.rng, (1, 2)),
            "wr": CreditRx(1, (wr_pool, vc_bufs), 4, self.rng, (1, 2)),
        }
        # Outbound UPLI credits granted to us by local accelerator Originator (o) and Completer (c)
        self.tx_o = {"rd": CreditTx(2), "wr": CreditTx(2)}
        self.tx_c = {"req": CreditTx(2), "orig": CreditTx(2)}

        # Queues facing the protocol peer below us
        self.in_reqs: deque[tuple[UpliReq, list[UpliOrigdata]]] = deque()
        self.in_rsps: deque[list[UpliRdrsp] | UpliWrrsp] = deque()
        self.out_reqs: deque[tuple[UpliReq, list[UpliOrigdata]]] = deque()
        self.out_rd: deque[list[UpliRdrsp]] = deque()
        self.out_wr: deque[UpliWrrsp] = deque()

        # Reassembly & multi-beat transmit state
        self._in_req_slots: deque[list] = deque()   # [hdr, beats, done] preserving strict req_vld order
        self._rx_wr: list | None = None
        self._rx_rd: list[UpliRdrsp] = []
        self._tx_orig: deque[tuple[UpliOrigdata, int]] = deque()
        self._tx_rd: deque[tuple[UpliRdrsp, int]] = deque()

        self.c = 0
        self.o_ack = False
        self.c_ack = False

    def push_rx_req(self, hdr: UpliReq, beats: list[UpliOrigdata]):
        """Enqueue a request arriving from the link to emit on <s>_c (towards local Completer)."""
        self.out_reqs.append((hdr, beats))

    def push_rx_rsp(self, rsp: list[UpliRdrsp] | UpliWrrsp):
        """Enqueue a response arriving from the link to emit on <s>_o (towards local Originator)."""
        if isinstance(rsp, list):
            self.out_rd.append(rsp)
        else:
            self.out_wr.append(rsp)

    def _handshake(self, vif: UpliVif, me: str, peer: str, ack_attr: str):
        vif.set(f"{me}_clk_req", self.c >= 2)
        peer_req, peer_ack = vif.get(f"{peer}_clk_req"), vif.get(f"{peer}_clk_ack")
        out_en = self.c >= 3 and bool(peer_ack)
        ack = getattr(self, ack_attr)
        up = out_en and bool(peer_req) and ack
        ack = ack or bool(peer_req)
        setattr(self, ack_attr, ack)
        vif.set(f"{me}_clk_ack", ack)
        return out_en, up

    def step(self):
        """Step one clock cycle at FallingEdge (matches UpliOriginatorDriver / UpliCompleterDriver timing)."""
        o_en, o_up = self._handshake(self.vo, "comp", "orig", "o_ack")
        c_en, c_up = self._handshake(self.vc, "orig", "comp", "c_ack")

        # 1. Sample inbound credit buses BEFORE driving new beats (applied after send to avoid 0-cycle spend)
        o_cr_in = {ch: self.vo.get(f"{ch}_cr") for ch in ("rd", "wr")}
        c_cr_in = {ch: self.vc.get(f"{ch}_cr") for ch in ("req", "orig")}

        # 2. Sample inbound requests on <s>_o (from local Originator).
        # A read Req may arrive on the SAME cycle as a continuation OrigData beat of an earlier write.
        if o_up:
            req = UpliReq.unpack(self.vo.get("req")) if self.vo.get("req_vld") else None
            orig = UpliOrigdata.unpack(self.vo.get("orig")) if self.vo.get("orig_vld") else None
            if req is not None:
                self.rx_o["req"].beat(0, POOL if req.pool else req.vc)
                if rules.has_data(req.cmd):
                    assert orig is not None, f"{self.side}_o: write/atomic Req without first OrigData beat"
                    self.rx_o["orig"].beat(0, POOL if orig.pool else orig.vc)
                    slot = [req, [orig], bool(orig.last)]
                    self._in_req_slots.append(slot)
                    self._rx_wr = None if orig.last else slot
                    orig = None
                else:
                    self._in_req_slots.append([req, [], True])
            if orig is not None:
                self.rx_o["orig"].beat(0, POOL if orig.pool else orig.vc)
                assert self._rx_wr is not None, f"{self.side}_o: orphan OrigData beat"
                self._rx_wr[1].append(orig)
                if orig.last:
                    self._rx_wr[2] = True
                    self._rx_wr = None
            while self._in_req_slots and self._in_req_slots[0][2]:
                hdr, beats_l, _ = self._in_req_slots.popleft()
                self.in_reqs.append((hdr, beats_l))

        # 3. Sample inbound responses on <s>_c (from local Completer)
        if c_up:
            if self.vc.get("rd_vld"):
                rd = UpliRdrsp.unpack(self.vc.get("rd"))
                self.rx_c["rd"].beat(0, POOL if rd.pool else rd.vc)
                single = rd.num_beats == 0 and (rd.offset != 0 or rd.last == 0)
                if single:
                    self.in_rsps.append([rd])
                else:
                    self._rx_rd.append(rd)
                    if rd.last:
                        self.in_rsps.append(self._rx_rd)
                        self._rx_rd = []
            if self.vc.get("wr_vld"):
                wr = UpliWrrsp.unpack(self.vc.get("wr"))
                self.rx_c["wr"].beat(0, POOL if wr.pool else wr.vc)
                self.in_rsps.append(wr)

        # 4. Drive outbound requests on <s>_c (towards local Completer)
        req_out = orig_out = None
        if c_up:
            if self._tx_orig:
                b, cls = self._tx_orig.popleft()
                b.port_id, b.pool = 0, int(cls == POOL)
                self.tx_c["orig"].spend(0, cls)
                orig_out = b
            elif self.out_reqs:
                hdr, beats = self.out_reqs[0]
                rc = self.tx_c["req"].pick(0, hdr.vc)
                oc = self.tx_c["orig"].pick_beats(0, hdr.vc, len(beats)) if beats else []
                if rc is not None and oc is not None:
                    self.out_reqs.popleft()
                    hdr.port_id, hdr.pool = 0, int(rc == POOL)
                    self.tx_c["req"].spend(0, rc)
                    req_out = hdr
                    if beats:
                        b0, c0 = beats[0], oc[0]
                        b0.port_id, b0.pool = 0, int(c0 == POOL)
                        self.tx_c["orig"].spend(0, c0)
                        orig_out = b0
                        for b, cl in zip(beats[1:], oc[1:]):
                            self._tx_orig.append((b, cl))
        self.vc.set("req_vld", req_out is not None)
        if req_out is not None:
            self.vc.set("req", req_out.pack())
        self.vc.set("orig_vld", orig_out is not None)
        if orig_out is not None:
            self.vc.set("orig", orig_out.pack())

        # 5. Drive outbound responses on <s>_o (towards local Originator)
        rd_out = wr_out = None
        if o_up:
            if self._tx_rd:
                b, cls = self._tx_rd.popleft()
                b.port_id, b.pool = 0, int(cls == POOL)
                self.tx_o["rd"].spend(0, cls)
                rd_out = b
            elif self.out_rd:
                beats = self.out_rd[0]
                clss = self.tx_o["rd"].pick_beats(0, beats[0].vc, len(beats))
                if clss is not None:
                    self.out_rd.popleft()
                    b0, c0 = beats[0], clss[0]
                    b0.port_id, b0.pool = 0, int(c0 == POOL)
                    self.tx_o["rd"].spend(0, c0)
                    rd_out = b0
                    for b, cl in zip(beats[1:], clss[1:]):
                        self._tx_rd.append((b, cl))
            if self.out_wr:
                w = self.out_wr[0]
                wc = self.tx_o["wr"].pick(0, w.vc)
                if wc is not None:
                    self.out_wr.popleft()
                    w.port_id, w.pool = 0, int(wc == POOL)
                    self.tx_o["wr"].spend(0, wc)
                    wr_out = w
        self.vo.set("rd_vld", rd_out is not None)
        if rd_out is not None:
            self.vo.set("rd", rd_out.pack())
        self.vo.set("wr_vld", wr_out is not None)
        if wr_out is not None:
            self.vo.set("wr", wr_out.pack())

        # 6. Apply sampled inbound credits AFTER send (no 0-cycle spend)
        for ch, bus in o_cr_in.items():
            self.tx_o[ch].sample(bus)
        for ch, bus in c_cr_in.items():
            self.tx_c[ch].sample(bus)

        # 7. Drive outbound credit returns
        for ch, rx in self.rx_o.items():
            self.vo.set(f"{ch}_cr", rx.drive(o_en))
        for ch, rx in self.rx_c.items():
            self.vc.set(f"{ch}_cr", rx.drive(c_en))

        self.c += 1
