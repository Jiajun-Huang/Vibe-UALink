"""DL message service (DL spec 2.4): basic requests/responses and Channel On/Offline negotiation.

Channel 0 (TL flits) starts offline (2.4.3.2). Negotiation states follow the generic flows of 2.4.3.1;
when each side switches is dl_notes D8. Link Width requests are NACKed (no folding support) and UART
messages are discarded (channel 4 stays offline).
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .._gen import DlMcmd
from .flit import msg, msg_field, msg_type

ONLINE = 0b1000


@dataclass
class DlMsgService:
    my_id: int = 0
    my_type: int = 1              # 1 = accelerator (Table 2-5)
    my_port: int = 0
    my_rate: int = 31250          # 1562.5 MHz in 50 kHz units (2.4.2.2)
    out: deque = field(default_factory=deque)
    online: dict = field(default_factory=lambda: {0: False, 4: False})
    own_req: int | None = None    # TargetState of our outstanding channel request
    await_conf: int | None = None  # TargetState we Acked, waiting for the confirming Ack
    basic_out: str | None = None  # outstanding basic request (one per mclass, 2.4.2)
    peer: dict = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    # ------------------------------------------------------------------ requests from local control
    def request_channel(self, ch: int = 0, online: bool = True) -> bool:
        if self.own_req is not None:
            return False
        tgt = (ONLINE if online else 0) | ch
        self.own_req = tgt
        self.out.append(msg("CHANNEL", target=tgt, command=DlMcmd.REQUEST))
        return True

    def request_basic(self, name: str) -> bool:
        if self.basic_out is not None:
            return False
        self.basic_out = name
        if name == "TL_RATE":
            self.out.append(msg(name, rate=self.my_rate))
        elif name == "DEVICE_ID":
            self.out.append(msg(name, id=self.my_id, dev_type=self.my_type, valid=1))
        elif name == "PORT_NUM":
            self.out.append(msg(name, port=self.my_port, valid=1))
        else:
            self.out.append(msg(name))
        return True

    def tx_channel_open(self, ch: int = 0) -> bool:
        """Channel data may be sent: the channel is online (dl_notes D8)."""
        return self.online[ch]

    def rx_channel_open(self, ch: int = 0) -> bool:
        """Channel data is accepted once online, or once we have Acked the peer's online request:
        the peer may send right after our Ack, even in the segment that carries its confirming Ack."""
        return self.online[ch] or self.await_conf == (ONLINE | ch)

    # ------------------------------------------------------------------ received messages
    def rx(self, dw: int) -> None:
        t = msg_type(dw)
        if t is None or msg_field(dw, "compressed"):
            self.errors.append(f"bad message {dw:#010x}")
            return
        if t == "NOOP":
            return
        if t in ("TL_RATE", "DEVICE_ID", "PORT_NUM", "TX_READY"):
            self._basic(t, dw)
        elif t == "CHANNEL":
            self._channel(dw)
        elif t == "LINK_WIDTH":
            if msg_field(dw, "command") == DlMcmd.REQUEST:
                self.out.append(msg("LINK_WIDTH", command=DlMcmd.NACK, response=msg_field(dw, "target")))
        # UART messages: channel 4 is offline, discarded (2.4.3.2)

    def _basic(self, t: str, dw: int) -> None:
        if not msg_field(dw, "ack"):                       # a request: respond within 1 us
            if t == "TL_RATE":
                self.peer["rate"] = msg_field(dw, "rate")
                self.out.append(msg(t, ack=1))
            elif t == "DEVICE_ID":
                if msg_field(dw, "valid"):
                    self.peer["id"] = msg_field(dw, "id")
                    self.peer["dev_type"] = msg_field(dw, "dev_type")
                self.out.append(msg(t, ack=1, id=self.my_id, dev_type=self.my_type, valid=1))
            elif t == "PORT_NUM":
                if msg_field(dw, "valid"):
                    self.peer["port"] = msg_field(dw, "port")
                self.out.append(msg(t, ack=1, port=self.my_port, valid=1))
            else:
                self.out.append(msg(t, ack=1))
            return
        if self.basic_out != t:
            self.errors.append(f"unexpected {t} response")
            return
        self.basic_out = None
        if t == "DEVICE_ID" and msg_field(dw, "valid"):
            self.peer["id"] = msg_field(dw, "id")
            self.peer["dev_type"] = msg_field(dw, "dev_type")
        if t == "PORT_NUM" and msg_field(dw, "valid"):
            self.peer["port"] = msg_field(dw, "port")

    def _channel(self, dw: int) -> None:
        cmd, tgt, rsp = msg_field(dw, "command"), msg_field(dw, "target"), msg_field(dw, "response")
        if cmd == DlMcmd.REQUEST:
            ch = tgt & 7
            if ch != 0:
                self.out.append(msg("CHANNEL", command=DlMcmd.NACK, target=tgt, response=tgt))
                return
            if self.online[ch] == bool(tgt & ONLINE):
                self.errors.append(f"channel {ch} request for the current state")   # Ack'd and logged
            self.await_conf = tgt
            self.out.append(msg("CHANNEL", command=DlMcmd.ACK, target=tgt, response=tgt))
        elif cmd == DlMcmd.ACK:
            if self.own_req is not None and rsp == self.own_req:
                self.online[self.own_req & 7] = bool(self.own_req & ONLINE)
                self.out.append(msg("CHANNEL", command=DlMcmd.ACK, target=self.own_req, response=tgt))
                self.own_req = None
            elif self.await_conf is not None and rsp == self.await_conf:
                self.online[self.await_conf & 7] = bool(self.await_conf & ONLINE)
                self.await_conf = None
            else:
                self.errors.append("unexpected channel Ack")
        elif cmd == DlMcmd.NACK:
            self.own_req = None
        elif cmd == DlMcmd.PENDING:
            self.own_req = None        # the peer re-requests within 10 ms (2.4.3.1.3)
