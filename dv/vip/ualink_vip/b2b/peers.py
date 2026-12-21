"""Composable Python VIP protocol peers for layer-by-layer B2B interop (vip2vip and vip2ip).

Each peer wraps the layer above it and builds directly on dv/model/ualink:
  TlPeer   UPLI items  <-> 512-bit TL flits + m[1:0]      (ualink.tl)
  DlPeer   TlPeer      <-> 640-byte DL flits              (ualink.dl.DlEndpoint)
  RsPeer   DlPeer      <-> 80 x 64B/66B blocks + am       (ualink.pl.rs.{RsTx, RsRx})
  PlPeer   RsPeer      <-> 5440-bit RS(544,514) codewords (ualink.pl.pcs_phy.{PcsTx, PcsRx})
"""
from __future__ import annotations

from collections import deque

from ualink._gen import TlMsg, UpliOrigdata, UpliRdrsp, UpliReq, UpliWrrsp
from ualink.dl.link import DlEndpoint
from ualink.dl.llr import LlrConfig
from ualink.pl.pcs_phy import PcsRx, PcsTx, cw_words
from ualink.pl.rs import EV_IDLE, K_DATA, OK, RsRx, RsTx, tx_flit
from ualink.tl import AddrCache, Flit, PackerConfig, RxDecoder, TlTxPacker, TxCredits, TxSequencer
from ualink.tl.resources import POOL
from ualink.tl.upli import rdrsp_to_tl, req_to_tl, tl_to_upli_req, tl_to_upli_rsp, wrrsp_to_tl


class TlPeer:
    """Full interactive UALink Transaction Layer VIP peer (CS chapter 5)."""

    def __init__(self, name: str = "tl_vip", auth: bool = False, rows: int = 16,
                 req_q: int = 4, rsp_q: int = 4, req_data: int = 8, rsp_data: int = 8):
        self.name = name
        self.auth = auth
        self.tx_credits = TxCredits()
        self.packer = TlTxPacker(
            PackerConfig(auth=auth, send_init=True, rsp_in_order=True),
            AddrCache(rows=rows),
            self.tx_credits,
        )
        self.packer.credits.add("req_cmd", POOL, req_q)
        self.packer.credits.add("rsp_cmd", POOL, rsp_q)
        self.packer.credits.add("req_data", POOL, req_data)
        self.packer.credits.add("rsp_data", POOL, rsp_data)
        self.seq = TxSequencer(self.packer, auth=auth)
        self.dec = RxDecoder(auth=auth, cache=AddrCache(rows=rows))
        self.peer_init_done = False
        self._n_msgs = self._n_fc = self._n_reqs = self._n_rsps = 0
        self.out_reqs: deque[tuple[UpliReq, list[UpliOrigdata]]] = deque()
        self.out_rsps: deque[list[UpliRdrsp] | UpliWrrsp] = deque()

    def push_req(self, hdr: UpliReq, beats: list[UpliOrigdata]) -> None:
        self.packer.push_req(req_to_tl(hdr, beats))

    def push_rsp(self, rsp: list[UpliRdrsp] | UpliWrrsp) -> None:
        self.packer.push_rsp(rdrsp_to_tl(rsp) if isinstance(rsp, list) else wrrsp_to_tl(rsp))

    def _has_tx_work(self) -> bool:
        if self.seq.pending or self.packer.credits or self.packer.init_pending:
            return True
        if not self.peer_init_done:
            return False
        if self.packer.reqs and self.packer._credit(self.packer.reqs[0]) is not None:
            return True
        if self.packer.rsps and self.packer._credit(self.packer.rsps[0]) is not None:
            return True
        return False

    def pop_tx_flit(self) -> tuple[int, int] | None:
        """Emit the next (raw512, m2) TL flit if ready, else None."""
        if not self._has_tx_work():
            return None
        f = self.seq.step()
        return f.raw, int(f.m0) | (int(f.m1) << 1)

    def push_rx_flit(self, raw: int, m: int) -> None:
        """Receive one (raw512, m2) TL flit from the peer."""
        self.dec.push(Flit(raw, bool(m & 1), bool((m >> 1) & 1)))
        d = self.dec
        while self._n_msgs < len(d.messages):
            _, msg = d.messages[self._n_msgs]
            self._n_msgs += 1
            if int(msg.mtype) == int(TlMsg.INIT_CREDIT_DONE):
                self.peer_init_done = True
        while self._n_fc < len(d.credits):
            cr = d.credits[self._n_fc]
            self._n_fc += 1
            self.tx_credits.grant(cr.cls, cr.vc, cr.count)
        while self._n_reqs < len(d.reqs):
            r = d.reqs[self._n_reqs]
            self._n_reqs += 1
            self.out_reqs.append(tl_to_upli_req(r))
            key = POOL if r.pool else r.vc
            self.packer.credits.add("req_cmd", key, 1)
            if r.beats:
                self.packer.credits.add("req_data", key, r.beats)
        while self._n_rsps < len(d.rsps):
            r = d.rsps[self._n_rsps]
            self._n_rsps += 1
            self.out_rsps.append(tl_to_upli_rsp(r))
            key = POOL if r.pool else r.vc
            self.packer.credits.add("rsp_cmd", key, 1)
            if r.beats:
                self.packer.credits.add("rsp_data", key, r.beats)


class DlPeer:
    """Full interactive TL + DL VIP peer (DL spec chapter 2), producing/consuming 640 B DL flits."""

    def __init__(self, name: str = "dl_vip", replay_depth: int = 16, idle_flits: int = 4, **tl_kw):
        self.name = name
        self.tl = TlPeer(f"{name}_tl", **tl_kw)
        self.dl = DlEndpoint(LlrConfig(replay_depth=replay_depth), name=name)
        self.idle_left = idle_flits

    @property
    def link_up(self) -> bool:
        return self.dl.state == "UP" and self.dl.msgs.tx_channel_open(0) and self.dl.msgs.rx_channel_open(0)

    @property
    def peer_init_done(self) -> bool:
        return self.tl.peer_init_done

    def tx_flit(self, new_group: bool) -> tuple[bool, bytearray | None]:
        """One flit-time TX step -> (tx_dp_active, 640-byte DL flit or None when Idle)."""
        if self.idle_left > 0:
            self.idle_left -= 1
            return False, None
        # Pump up to 10 ready TL flits into the DL TX queue once channel 0 is online
        if self.dl.state == "UP" and self.dl.msgs.tx_channel_open(0):
            while len(self.dl.tl_q) < 12:
                f = self.tl.pop_tx_flit()
                if f is None:
                    break
                self.dl.tl_q.append(f)
        return True, self.dl.tx(new_group)

    def rx_flit(self, b: bytearray | None) -> None:
        """One flit-time RX step (None = lost / bad FEC / idle)."""
        if b is None:
            return
        self.dl.rx(b)
        if self.dl.tl_out:
            for raw, m in self.dl.tl_out:
                self.tl.push_rx_flit(raw, m)
            self.dl.tl_out.clear()


class RsPeer:
    """Full interactive TL + DL + RS VIP peer (DL/PL 3.2), producing/consuming 80-block 64B/66B flits."""

    def __init__(self, name: str = "rs_vip", am_period: int = 64, ram_period: int = 2,
                 rm_period: int = 32, group: int = 2, **dl_kw):
        self.name = name
        self.dl_peer = DlPeer(f"{name}_dl", **dl_kw)
        self.tl = self.dl_peer.tl
        self.rs_tx = RsTx(am_period=am_period, ram_period=ram_period, rm_period=rm_period, group=group)
        self.rs_rx = RsRx()
        self.idle_rx = False
        self.last_dl_tx: bytearray | None = None

    @property
    def link_up(self) -> bool:
        return self.dl_peer.link_up

    @property
    def peer_init_done(self) -> bool:
        return self.tl.peer_init_done

    def tx_flit_blocks(self) -> tuple[list[tuple[int, int]], bool]:
        """Produce one 80-block 64B/66B Flit Code Sequence and its Start-Flit/AM flag."""
        active = self.dl_peer.idle_left == 0 and self.rs_rx.link_fault == OK
        d = self.rs_tx.decide(active=active, link_fault=self.rs_rx.link_fault, idle_rx=self.idle_rx)
        self.idle_rx = False
        flit = None
        if d["kind"] == K_DATA:
            _, flit = self.dl_peer.tx_flit(d["grp_start"])
        elif self.dl_peer.idle_left > 0:
            self.dl_peer.idle_left -= 1
        self.last_dl_tx = flit
        return tx_flit(d, flit), d["start"]

    def rx_flit_blocks(self, blks: list[tuple[int, int]]) -> None:
        """Consume 80 received 64B/66B blocks and feed recovered DL flits up to DlPeer."""
        self.rs_rx.blocks(blks)
        for item in self.rs_rx.out:
            if item[0] == "ev":
                if item[1] == EV_IDLE:
                    self.idle_rx = True
            elif item[0] == "flit":
                _, data, err = item
                if not err:
                    self.dl_peer.rx_flit(bytearray(data))
        self.rs_rx.out.clear()


class PlPeer:
    """Full interactive TL + DL + RS + PCS/RS(544,514) FEC VIP peer (DL/PL 3.3-3.4) at the 544b PMA bus."""

    def __init__(self, name: str = "pl_vip", **rs_kw):
        self.name = name
        self.rs_peer = RsPeer(f"{name}_rs", **rs_kw)
        self.dl_peer = self.rs_peer.dl_peer
        self.tl = self.rs_peer.tl
        self.pcs_tx = PcsTx()
        self.pcs_rx = PcsRx()
        self._rx_buf: list[int] = []

    @property
    def link_up(self) -> bool:
        return self.rs_peer.link_up

    @property
    def peer_init_done(self) -> bool:
        return self.tl.peer_init_done

    def tx_cw_words(self) -> list[int]:
        """Produce the 10 x 544-bit PMA words of the next RS(544,514) codeword."""
        blks, am = self.rs_peer.tx_flit_blocks()
        return cw_words(self.pcs_tx.codeword(blks, am))

    def rx_word(self, word544: int) -> None:
        """Consume one 544-bit PMA word; every 10 words decode RS(544,514) -> 80 blocks -> RsPeer."""
        self._rx_buf.append(word544)
        if len(self._rx_buf) == 10:
            cw = 0
            for i, w in enumerate(self._rx_buf):
                cw |= w << (544 * i)
            self._rx_buf.clear()
            blks, _ = self.pcs_rx.codeword(cw)
            self.rs_peer.rx_flit_blocks(blks)
