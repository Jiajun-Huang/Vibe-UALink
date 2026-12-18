"""UPLI transactions: a request (Req + its OrigData beats) and its response (RdRsp beats or one WrRsp).

UpliReqItem is both the stimulus a sequence sends to the Originator driver and what the monitor
publishes for every request it sees; UpliRspItem is what the monitor publishes for every response.
"""
from __future__ import annotations

from pyuvm import uvm_sequence_item

from ualink._gen import REQ_CMD_INFO, ReqCmd, UpliOrigdata, UpliReq

ALL_BE = (1 << 64) - 1


def has_data(cmd) -> bool:
    """Whether the command carries OrigData beats (Table 2-12)."""
    return REQ_CMD_INFO.get(int(cmd), ("none",))[0] != "none"


def is_read(cmd) -> bool:
    return REQ_CMD_INFO.get(int(cmd), ("none", "read"))[1] == "read"


class UpliReqItem(uvm_sequence_item):
    """Stimulus fields: cmd, addr (byte address, 64 B aligned), nb (64 B beats), vc, dst_id, port
    (None: the driver picks), data / byte_en (per beat; writes only). The driver fills in src_id and tag.
    Observed fields: hdr (UpliReq) and beats (UpliOrigdata) as seen on the wire, cycle of the Req beat."""

    def __init__(self, name="upli_req", cmd=ReqCmd.READ, addr=0, nb=1, vc=0, dst_id=0, port=None,
                 data=None, byte_en=None):
        super().__init__(name)
        self.cmd, self.addr, self.nb, self.vc, self.dst_id, self.port = cmd, addr, nb, vc, dst_id, port
        self.data = list(data or [])
        self.byte_en = list(byte_en or [])
        self.src_id = 0
        self.tag = 0
        self.hdr: UpliReq | None = None
        self.beats: list[UpliOrigdata] = []
        self.cycle = None
        # scoreboard bookkeeping
        self.expect = None
        self.rsp = None

    @classmethod
    def from_wire(cls, hdr: UpliReq, cycle):
        nb = hdr.num_beats + 1 if has_data(hdr.cmd) else (hdr.len + 1) // 16
        it = cls("upli_req_mon", cmd=hdr.cmd, addr=hdr.addr, nb=nb, vc=hdr.vc, dst_id=hdr.dst_phys_acc_id,
                 port=hdr.port_id)
        it.src_id, it.tag, it.hdr, it.cycle = hdr.src_phys_acc_id, hdr.tag, hdr, cycle
        return it

    def to_wire(self):
        """-> (UpliReq, [UpliOrigdata]) with PortID / Pool left for the driver to set per beat."""
        rd = not has_data(self.cmd)
        hdr = UpliReq(port_id=0, asi=0, auth_tag=0, src_phys_acc_id=self.src_id, dst_phys_acc_id=self.dst_id,
                      tag=self.tag, num_beats=0 if rd else self.nb - 1, addr=self.addr, cmd=int(self.cmd),
                      len=16 * self.nb - 1, attr=0xFF if rd else 0, meta_data=0, vc=self.vc, pool=0)
        beats = [] if rd else [
            UpliOrigdata(port_id=0, data=self.data[i], byte_en=self.byte_en[i] if self.byte_en else ALL_BE,
                         offset=i, last=int(i == self.nb - 1), error=0, vc=self.vc, pool=0)
            for i in range(self.nb)]
        return hdr, beats

    @property
    def data_beats(self):
        return self.nb if has_data(self.cmd) else 0

    def key(self):
        return (self.port, self.src_id, self.tag)

    def __str__(self):
        return (f"{ReqCmd(self.cmd).name if self.cmd in ReqCmd._value2member_map_ else hex(self.cmd)} "
                f"port {self.port} {self.src_id}->{self.dst_id} tag {self.tag} addr {self.addr:#x} x{self.nb} "
                f"vc {self.vc}")


class UpliRspItem(uvm_sequence_item):
    """A complete response: req (the UpliReqItem it answers), rd (RdRsp beats) or wr (the WrRsp)."""

    def __init__(self, name="upli_rsp", req=None, rd=None, wr=None, cycle=None):
        super().__init__(name)
        self.req, self.rd, self.wr, self.cycle = req, list(rd or []), wr, cycle

    @property
    def status(self):
        return self.wr.status if self.wr is not None else max((b.status for b in self.rd), default=0)

    def __str__(self):
        kind = f"RdRsp x{len(self.rd)}" if self.wr is None else "WrRsp"
        return f"{kind} status {self.status} for {self.req}"
