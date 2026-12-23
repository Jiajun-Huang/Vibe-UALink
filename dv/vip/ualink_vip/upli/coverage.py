"""UPLI functional coverage on cocotb-coverage.

Goals come from the spec, not from what the stimulus can do: bins nobody can hit yet (atomics, collective
responses, poisoned data, ...) show up as holes, and the hole list is the to-do list.

Coverage tree: upli_<prefix>.<group>.<point>, groups (spec sections in GROUP_SPEC):
  req     command, beats, start chunk, alignment, port, VC, credit class, atomic OpType / OpSize, crosses
  wdata   ByteEnable pattern, poisoned beats
  rsp     status, RspType, DataError, beats, multi- / single-beat mode, latency, ordering
  credit  credit class used / return size / exhaustion per channel
  flow    outstanding depth, Tag range (wrap), TDM busy runs, Isolation Mode

The monitor calls sample_*(); at the end of the test the component exports its tree to
$COV_DIR/<tag>_<prefix>.yml (tag from ConfigDB "cov_tag"; no tag or no COV_DIR: no export) and removes it
from the global coverage_db, so the next test in the same simulation starts from zero.
ualink_vip.covreport merges the files and reports holes.
"""
from __future__ import annotations

import os

import yaml
from cocotb_coverage.coverage import CoverCross, CoverItem, CoverPoint, coverage_db, coverage_section
from pyuvm import ConfigDB, uvm_component

from ualink._gen import REQ_CMD_HAS_BE, REQ_CMD_INFO, REQ_CMD_VDC_RANGES, ReqCmd, RdrspStatus, RspTypeInfo, WrrspStatus

from . import rules

ALL_BE = (1 << 64) - 1

GROUP_SPEC = {
    "req": "2.7, 2.8, Tables 2-2, 2-7, 2-10 to 2-12",
    "wdata": "2.7, Table 2-21",
    "rsp": "2.7, Tables 2-15 to 2-19",
    "credit": "2.6",
    "flow": "2.5, 2.7, 3.1.3",
    "parity": "3.1.1",
}


def cmd_name(cmd):
    cmd = int(cmd)
    if cmd in ReqCmd._value2member_map_:
        return ReqCmd(cmd).name
    for name, lo, hi, *_ in REQ_CMD_VDC_RANGES:
        if lo <= cmd <= hi:
            return name
    return f"0x{cmd:02x}"


CMD_BINS = [cmd_name(c) for c in sorted(REQ_CMD_INFO)] + [r[0] for r in REQ_CMD_VDC_RANGES]
RW_CMDS = ["READ", "WRITE", "WRITE_FULL", "WRITE_MULTICAST", "WRITE_FULL_MULTICAST"]
BE_BINS = ["all", "none", "single", "contig", "sparse"]
RD_STATUS = [s.name for s in RdrspStatus]
WR_STATUS = [s.name for s in WrrspStatus]
RSP_TYPE = [t.name for t in RspTypeInfo]
LAT_BINS = ["<16", "16-63", "64-255", ">=256"]
DEPTH_BINS = ["1", "2-4", "5-16", "17-64", ">64"]
TAG_BINS = ["0", "1-1023", "1024-2046", "2047"]
RUN_BINS = ["1", "2+", "sustained"]
ALIGN_BINS = ["line", "dw"]             # whole 64 B beats / doubleword-granular start or length
ATOMIC_OPS = {0: "add", 1: "swap", 2: "cas"}
ATOMIC_OP_BINS = ["add", "swap", "cas", "other"]
ATOMIC_SIZE_BINS = ["1", "2", "4", "8"]
CHANNELS = ("req", "orig", "rd", "wr")


def be_kind(be):
    if be == ALL_BE:
        return "all"
    if be == 0:
        return "none"
    if be & (be - 1) == 0:
        return "single"
    low = be & -be
    return "contig" if (be + low) & be == 0 else "sparse"


def bucket(v, edges, labels):
    """labels[i] for the first edge v < edges[i], else the last label."""
    for e, lab in zip(edges, labels):
        if v < e:
            return lab
    return labels[-1]


def _sink(s):
    return None


class UpliCoverage(uvm_component):
    def build_phase(self):
        self.cfg = self.get_parent().cfg
        try:
            self.tag = ConfigDB().get(self, "", "cov_tag")
        except Exception:
            self.tag = None
        self.root = r = f"upli_{self.cfg.prefix}"
        ports = [str(p) for p in range(self.cfg.num_ports)]
        vcs = [str(v) for v in range(4)]
        cp = CoverPoint

        def pt(name, key, bins):
            return cp(f"{r}.{name}", xf=lambda s, k=key: s.get(k), bins=bins)

        self._req = coverage_section(
            pt("req.cmd", "cmd", CMD_BINS),
            pt("req.rw_cmd", "cmd", RW_CMDS),
            pt("req.beats", "beats", ["1", "2", "3", "4"]),
            pt("req.chunk", "chunk", ["0", "1", "2", "3"]),
            pt("req.port", "port", ports),
            pt("req.vc", "vc", vcs),
            pt("req.cls", "cls", ["vc", "pool"]),
            pt("req.align", "align", ALIGN_BINS),
            pt("req.asi", "asi", ["0", "1", "2", "3"]),
            pt("req.meta", "meta", ["0", "nonzero"]),
            pt("req.rd_attr", "rd_attr", ["all", "partial"]),
            pt("req.auth_tag", "auth_tag", ["zero", "nonzero"]),
            pt("req.atomic_op", "atomic_op", ATOMIC_OP_BINS),
            pt("req.atomic_size", "atomic_size", ATOMIC_SIZE_BINS),
            CoverCross(f"{r}.req.atomic_op_x_size", items=[f"{r}.req.atomic_op", f"{r}.req.atomic_size"],
                       ign_bins=[("other", s) for s in ATOMIC_SIZE_BINS]),
            CoverCross(f"{r}.req.rw_cmd_x_beats", items=[f"{r}.req.rw_cmd", f"{r}.req.beats"]),
            # WriteFull is whole 64 B beats only (CS 2.7.4.7): doubleword-granular WriteFull is illegal
            CoverCross(f"{r}.req.rw_cmd_x_align", items=[f"{r}.req.rw_cmd", f"{r}.req.align"],
                       ign_bins=[("WRITE_FULL", "dw"), ("WRITE_FULL_MULTICAST", "dw")]),
            CoverCross(f"{r}.req.port_x_vc_x_cls", items=[f"{r}.req.port", f"{r}.req.vc", f"{r}.req.cls"]),
        )(_sink)
        self._wdata = coverage_section(
            pt("wdata.be", "be", BE_BINS),
            pt("wdata.poison", "poison", ["clean", "poisoned"]),
            CoverCross(f"{r}.wdata.be_x_poison", items=[f"{r}.wdata.be", f"{r}.wdata.poison"]),
        )(_sink)
        self._rsp = coverage_section(
            pt("rsp.rd_status", "rd_status", RD_STATUS),
            pt("rsp.wr_status", "wr_status", WR_STATUS),
            pt("rsp.rsp_type", "rsp_type", RSP_TYPE),
            pt("rsp.data_error", "data_error", ["clean", "error"]),
            pt("rsp.rd_beats", "rd_beats", ["1", "2", "3", "4"]),
            pt("rsp.rd_mode", "rd_mode", ["multi", "single"]),
            pt("rsp.auth_tag", "auth_tag", ["zero", "nonzero"]),
            pt("rsp.latency", "latency", LAT_BINS),
            pt("rsp.order", "order", ["in_order", "out_of_order"]),
            pt("rsp.kind", "kind", ["read", "write"]),
            CoverCross(f"{r}.rsp.kind_x_order", items=[f"{r}.rsp.kind", f"{r}.rsp.order"]),
            # Single-beat mode (NumBeats=0 with Offset!=0 or Last=0) requires >= 2 beats (CS 2.7.5.3)
            CoverCross(f"{r}.rsp.rd_mode_x_beats", items=[f"{r}.rsp.rd_mode", f"{r}.rsp.rd_beats"],
                       ign_bins=[("single", "1")]),
        )(_sink)
        self._credit = coverage_section(*[
            pt(f"credit.{ch}_{what}", f"{ch}_{what}", bins)
            for ch in CHANNELS
            for what, bins in (("cls", ["vc", "pool"]), ("ret", ["1", "2", "3", "4"]),
                               ("exhaust", ["vc", "pool"]))
        ])(_sink)
        self._init = coverage_section(
            pt("credit.init_port", "port", ["pool_only", "vc_only", "both"]),
            pt("credit.init_vcs", "vcs", ["equal", "uneven"]),
            pt("credit.init_ports", "ports", ["equal", "uneven"]),
        )(_sink)
        self._flow = coverage_section(
            pt("flow.depth", "depth", DEPTH_BINS),
            pt("flow.tag", "tag", TAG_BINS),
            pt("flow.req_run", "req_run", RUN_BINS),
            pt("flow.iso", "iso", ["isolated"]),
        )(_sink)
        self._parity = coverage_section(
            pt("parity.channel", "channel", list(CHANNELS) + ["credit"]),
            pt("parity.result", "result", ["clean", "ctl_err", "data_err"]),
        )(_sink)

    # ------------------------------------------------------------------ sampling (called by the monitor)
    def sample_req(self, it, cls, depth):
        name = cmd_name(it.cmd)
        s = {"cmd": name, "beats": str(it.nb), "chunk": str((it.addr >> 6) & 3), "port": str(it.port),
             "vc": str(it.vc), "cls": cls,
             "asi": str(it.hdr.asi), "meta": "nonzero" if it.meta else "0",
             "auth_tag": "nonzero" if it.hdr.auth_tag else "zero",
             "align": "line" if it.addr % 64 == 0 and (it.ln + 1) % 16 == 0 else "dw"}
        if int(it.cmd) == int(ReqCmd.READ):
            s["rd_attr"] = "all" if it.attr == 0xFF else "partial"
        if rules.data_kind(it.cmd) == "atomic":
            s["atomic_op"] = ATOMIC_OPS.get(rules.op_type(it.attr), "other")
            s["atomic_size"] = str(rules.op_size(it.attr))
        self._req(s)
        self._flow({"depth": bucket(depth + 1, (2, 5, 17, 65), DEPTH_BINS),
                    "tag": bucket(it.tag, (1, 1024, 2047, 2048), TAG_BINS)})

    def sample_wdata(self, it, beat):
        s = {"poison": "poisoned" if beat.error else "clean"}
        if int(it.cmd) in REQ_CMD_HAS_BE:
            s["be"] = be_kind(beat.byte_en)
        self._wdata(s)

    def sample_rsp(self, r, ooo):
        s = {"order": "out_of_order" if ooo else "in_order",
             "latency": bucket(r.cycle - r.req.cycle, (16, 64, 256), LAT_BINS)}
        if r.wr is not None:
            s.update(kind="write", wr_status=_name(WrrspStatus, r.wr.status), rsp_type=_name(RspTypeInfo, r.wr.rsp_type),
                     auth_tag="nonzero" if r.wr.auth_tag else "zero")
        elif r.rd:
            s.update(kind="read", rd_mode="single" if r.single else "multi", rd_status=_name(RdrspStatus, max(b.status for b in r.rd)),
                     rsp_type=_name(RspTypeInfo, r.rd[0].rsp_type), rd_beats=str(len(r.rd)),
                     auth_tag="nonzero" if any(b.auth_tag for b in r.rd) else "zero",
                     data_error="error" if any(b.data_error for b in r.rd) else "clean")
        self._rsp(s)

    def sample_parity(self, channel, result):
        self._parity({"channel": channel, "result": result})

    def sample_credit(self, ch, used=None, returns=(), exhausted=None):
        if used is not None:
            self._credit({f"{ch}_cls": used})
        for n in returns:
            self._credit({f"{ch}_ret": str(n)})
        if exhausted is not None:
            self._credit({f"{ch}_exhaust": exhausted})

    def sample_init_credit(self, ch, ports):
        """The initial release of a channel, [port][class]: which credit types, and whether counts are equal."""
        for r in ports:
            if any(r):
                self._init({"port": "both" if r[4] and any(r[:4]) else "pool_only" if r[4] else "vc_only"})
                if any(r[:4]):
                    self._init({"vcs": "equal" if len(set(r[:4])) == 1 else "uneven"})
        if len(ports) > 1:
            self._init({"ports": "equal" if all(r == ports[0] for r in ports) else "uneven"})

    def sample_iso(self):
        self._flow({"iso": "isolated"})
        self._rsp({"wr_status": "ISOLATE"})             # answers no request: status only

    def sample_run(self, n):
        self._flow({"req_run": "sustained" if n >= 2 * self.cfg.num_ports and n >= 4 else ("1" if n == 1 else "2+")})

    # ------------------------------------------------------------------ end of test
    def items(self):
        r = self.root
        return {k: v for k, v in coverage_db.items() if k == r or k.startswith(r + ".")}

    def report_phase(self):
        its = self.items()
        parts = []
        for g in GROUP_SPEC:
            node = its.get(f"{self.root}.{g}")
            if node is not None and node.size:
                parts.append(f"{g} {node.coverage}/{node.size}")
        self.logger.info(f"UPLI {self.cfg.prefix} coverage: " + ", ".join(parts))
        out = os.environ.get("COV_DIR")
        if out and self.tag:
            os.makedirs(out, exist_ok=True)
            data = {"meta": {"tag": self.tag, "prefix": self.cfg.prefix, "num_ports": self.cfg.num_ports},
                    "items": {}}
            for k, it in its.items():
                if type(it) is CoverItem:
                    continue
                data["items"][k] = {"at_least": it.at_least,
                                    "bins": {_key(b): h for b, h in it.detailed_coverage.items()}}
            with open(os.path.join(out, f"{self.tag}_{self.cfg.prefix}.yml"), "w") as f:
                yaml.safe_dump(data, f, sort_keys=True)
        for k in its:                                   # the next test in this simulation starts from zero
            del coverage_db[k]


def _name(enum, v):
    return enum(v).name if v in enum._value2member_map_ else f"0x{v:x}"


def _key(b):
    return " x ".join(b) if isinstance(b, tuple) else str(b)
