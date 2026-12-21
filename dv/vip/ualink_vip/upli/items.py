"""UPLI transactions: a request (Req + its OrigData beats) and its response (RdRsp beats or one WrRsp).

UpliReqItem is both the stimulus a sequence sends to the Originator driver and what the monitor
publishes for every request it sees; UpliRspItem is what the monitor publishes for every response.
"""
from __future__ import annotations

from pyuvm import uvm_sequence_item

from ualink._gen import ReqCmd, UpliOrigdata, UpliReq

from . import rules
from .rules import ALL_BE, has_data  # noqa: F401  (re-exported)


def is_read(cmd) -> bool:
    return rules.rsp_channel(cmd) == "read"


class UpliReqItem(uvm_sequence_item):
    """Stimulus fields: cmd, addr (byte address, doubleword aligned), ln (ReqLen: doublewords - 1; default
    whole beats: 16 * nb - 1), attr (ReqAttr: read first / last DW byte enables, atomic OpType / OpSize),
    vc, dst_id, port (None: the driver picks one per 256 B region), and per OrigData beat: data, byte_en,
    poison. The driver fills in src_id and tag.
    Observed fields: hdr (UpliReq) and beats (UpliOrigdata) as seen on the wire, cycle of the Req beat."""

    def __init__(self, name="upli_req", cmd=ReqCmd.READ, addr=0, nb=1, vc=0, dst_id=0, port=None,
                 data=None, byte_en=None, ln=None, attr=None, poison=None, meta=0, auth_tag=0):
        super().__init__(name)
        self.cmd, self.addr, self.vc, self.dst_id, self.port = int(cmd), addr, vc, dst_id, port
        self.ln = 16 * nb - 1 if ln is None else ln
        self.attr = (0xFF if not has_data(cmd) else 0) if attr is None else attr
        self.meta = meta
        self.auth_tag = auth_tag
        self.data = list(data or [])
        self.byte_en = list(byte_en or [])
        self.poison = list(poison or [])
        self.src_id = 0
        self.src_field = None                 # ReqSrcPhysAccID when it is not the Requester (ReadReduce: ROPDT)
        self.asi = 0
        self.tag = 0
        self.num_beats = None                 # from the wire; else from the geometry
        self.hdr: UpliReq | None = None
        self.beats: list[UpliOrigdata] = []
        self.cycle = None
        self.data_done = None                 # cycle of the last OrigData beat
        # scoreboard bookkeeping
        self.expect = None
        self.rsp = None

    # ------------------------------------------------------------------ geometry
    @property
    def data_beats(self):
        """OrigData beats."""
        if not has_data(self.cmd):
            return 0
        if self.num_beats is not None:
            return self.num_beats + 1
        return rules.data_beats(self.cmd, self.addr, self.ln) or 1

    @property
    def rsp_beats(self):
        """RdRsp beats expected (None: not defined by the spec)."""
        return rules.rsp_beats(self.cmd, self.addr, self.ln, self.data_beats - 1 if has_data(self.cmd) else 0)

    @property
    def nb(self):
        """Beats of the transfer (data beats for writes / atomics, response beats for reads)."""
        return self.data_beats if has_data(self.cmd) else (self.rsp_beats or 1)

    @classmethod
    def from_wire(cls, hdr: UpliReq, cycle):
        it = cls("upli_req_mon", cmd=hdr.cmd, addr=hdr.addr, vc=hdr.vc, dst_id=hdr.dst_phys_acc_id,
                 port=hdr.port_id, ln=hdr.len, attr=hdr.attr, meta=hdr.meta_data, auth_tag=hdr.auth_tag)
        it.num_beats = hdr.num_beats
        it.src_id, it.tag, it.hdr, it.cycle = hdr.src_phys_acc_id, hdr.tag, hdr, cycle
        it.asi = hdr.asi
        return it

    def to_wire(self):
        """-> (UpliReq, [UpliOrigdata]) with PortID / Pool left for the driver to set per beat."""
        n = self.data_beats
        src = self.src_id if self.src_field is None else self.src_field
        hdr = UpliReq(port_id=0, asi=self.asi, auth_tag=self.auth_tag, src_phys_acc_id=src, dst_phys_acc_id=self.dst_id,
                      tag=self.tag, num_beats=max(n - 1, 0), addr=self.addr, cmd=self.cmd, len=self.ln,
                      attr=self.attr, meta_data=self.meta, vc=self.vc, pool=0)
        dflt = (lambda i: rules.range_be(self.addr, self.ln, i)) if self.cmd in rules.PARTIAL_WRITE_CMDS \
            else (lambda i: ALL_BE)
        beats = [UpliOrigdata(port_id=0, data=self.data[i] if i < len(self.data) else 0,
                              byte_en=self.byte_en[i] if i < len(self.byte_en) else dflt(i), offset=i,
                              last=int(i == n - 1), error=int(bool(self.poison[i])) if i < len(self.poison) else 0,
                              vc=self.vc, pool=0)
                 for i in range(n)]
        return hdr, beats

    def key(self):
        return (self.port, self.src_id, self.tag)

    def __str__(self):
        name = ReqCmd(self.cmd).name if self.cmd in ReqCmd._value2member_map_ else hex(self.cmd)
        return (f"{name} port {self.port} {self.src_id}->{self.dst_id} tag {self.tag} addr {self.addr:#x} "
                f"len {self.ln} vc {self.vc}")


class UpliRspItem(uvm_sequence_item):
    """A complete response: req (the UpliReqItem it answers), rd (RdRsp beats, by Offset) or wr (the WrRsp);
    single: the RdRsp came in single-beat mode."""

    def __init__(self, name="upli_rsp", req=None, rd=None, wr=None, cycle=None, single=False):
        super().__init__(name)
        self.req, self.wr, self.cycle, self.single = req, wr, cycle, single
        self.rd = sorted(rd or [], key=lambda b: b.offset)

    @property
    def status(self):
        return self.wr.status if self.wr is not None else max((b.status for b in self.rd), default=0)

    def __str__(self):
        kind = f"RdRsp x{len(self.rd)}" if self.wr is None else "WrRsp"
        return f"{kind} status {self.status} for {self.req}"
