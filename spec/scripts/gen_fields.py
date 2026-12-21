#!/usr/bin/env python3
"""Generates from spec/yaml/*.yaml (Common Spec tables, plus the DL spec flit layout in dl_flit.yaml):
  rtl/common/ualink_pkg.sv          SV package (enums / TL field structs / UPLI payload structs / parity functions)
  dv/model/ualink/_gen.py           bit-exact Python codecs (same bit order as the SV structs)
  dv/vip/tests/tb/ualink_pkg_probe.sv cross-check probe: raw vector -> every subfield, split by the SV struct

The YAML is the single source of truth. Generated files are committed too (so the RTL is usable without Python).
Usage: python3 spec/scripts/gen_fields.py [--check]   (--check: exit non-zero if generated files are stale)
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
YAML_DIR = ROOT / "spec" / "yaml"
OUT_SV = ROOT / "rtl" / "common" / "ualink_pkg.sv"
OUT_PY = ROOT / "dv" / "model" / "ualink" / "_gen.py"
OUT_PROBE = ROOT / "dv" / "vip" / "tests" / "tb" / "ualink_pkg_probe.sv"

HEADER = "Generated file, do not edit. Source: spec/yaml/*.yaml, generator: spec/scripts/gen_fields.py"


class SpecError(Exception):
    pass


def snake(name: str) -> str:
    """PortID -> port_id, SrcPhysAccID -> src_phys_acc_id, ASI -> asi, VC -> vc."""
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    return s.lower()


def camel(name: str) -> str:
    return "".join(p.capitalize() for p in name.split("_"))


# --------------------------------------------------------------------------- loading and validation
def load():
    tl = yaml.safe_load((YAML_DIR / "tl_fields.yaml").read_text(encoding="utf-8"))
    upli = yaml.safe_load((YAML_DIR / "upli_channels.yaml").read_text(encoding="utf-8"))
    en = yaml.safe_load((YAML_DIR / "enums.yaml").read_text(encoding="utf-8"))
    return tl, upli, en


def load_dl():
    return yaml.safe_load((YAML_DIR / "dl_flit.yaml").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- DL flit layout (DL spec 2.3)
def dl_layout(dl) -> dict:
    """Validate dl_flit.yaml and derive the byte-position tables used by RTL and model."""
    rows = dl["grid"]
    nbytes, sb = dl["flit_bytes"], dl["sector_bytes"]
    if len(rows) * 16 != nbytes or any(len(r) != 16 for r in rows):
        raise SpecError("DL grid must be 40 rows of 16 bytes")
    pos: dict[str, int] = {}
    for i, lab in enumerate(l for r in rows for l in r):
        if lab in pos:
            raise SpecError(f"DL grid: {lab} appears twice")
        pos[lab] = i
    segs = dl["segments"]
    nsec = sum(g["sectors"] for g in segs)
    base, table = 0, []
    for i, g in enumerate(segs):
        (a0, a1), (b0, b1) = g["halves"]
        if a0 != base or b0 != a1 + 1 or b1 != base + g["sectors"] - 1 or g["name"] != f"SH{i}":
            raise SpecError(f"DL segment {g['name']}: halves {g['halves']} do not tile sectors from {base}")
        table.append((base, g["sectors"], b0))
        base += g["sectors"]
    want = {f"S{x}.B{y}" for x in range(nsec) for y in range(sb)} | {f"SH{i}" for i in range(len(segs))} \
        | {f"FH{i}" for i in range(3)} | {f"CRC{i}" for i in range(4)}
    if set(pos) != want:
        raise SpecError(f"DL grid labels differ from the expected set: {sorted(set(pos) ^ want)[:8]}")
    msb_first = lambda fl: [{"name": f["name"], "msb": f["bits"][0], "lsb": f["bits"][1]}
                            for f in sorted(fl, key=lambda f: -f["bits"][0])]
    check_layout("segment_header", 8, msb_first(dl["segment_header"]))
    for name in ("explicit", "command"):
        check_layout(f"flit_header.{name}", 24, msb_first(dl["flit_header"][name]))
    return {
        "segs": table,
        "sectors": nsec,
        "sb_pos": [pos[f"S{x}.B{y}"] for x in range(nsec) for y in range(sb)],
        "sh_pos": [pos[f"SH{i}"] for i in range(len(segs))],
        "fh_pos": [pos[f"FH{i}"] for i in range(3)],
        "crc_pos": [pos[f"CRC{i}"] for i in range(4)],
    }


def sv_param_list(vals: list[int], per_line: int = 16) -> list[str]:
    rows = [", ".join(f"{v:3d}" for v in vals[i:i + per_line]) for i in range(0, len(vals), per_line)]
    return ["      " + r + ("," if j < len(rows) - 1 else "") for j, r in enumerate(rows)]


def gen_sv_dl(dl) -> list[str]:
    lay = dl_layout(dl)
    nseg = len(lay["segs"])
    o = ["  // ---------------------------------------------------------------- DL flit (DL spec 2.3, Figure 2-4)",
         "  // Byte index 0..639 of the DL flit, byte 0 first on the wire.",
         f"  localparam int DL_FLIT_BYTES = {dl['flit_bytes']};",
         f"  localparam int DL_BEATS = {dl['flit_bytes'] // 64};",
         f"  localparam int DL_SECTORS = {lay['sectors']};",
         f"  localparam int DL_SEGS = {nseg};"]
    for nm, idx in (("DL_SEG_BASE", 0), ("DL_SEG_SECT", 1), ("DL_SEG_MID", 2)):
        o.append(f"  localparam int {nm} [{nseg}] = '{{{', '.join(str(t[idx]) for t in lay['segs'])}}};")
    o.append(f"  localparam int DL_SH_POS [{nseg}] = '{{{', '.join(map(str, lay['sh_pos']))}}};")
    o.append(f"  localparam int DL_FH_POS [3] = '{{{', '.join(map(str, lay['fh_pos']))}}};")
    o.append(f"  localparam int DL_CRC_POS [4] = '{{{', '.join(map(str, lay['crc_pos']))}}};")
    o.append("  // byte index of payload byte (4*sector + byte)")
    o.append(f"  localparam int DL_SB_POS [{len(lay['sb_pos'])}] = '{{")
    o += sv_param_list(lay["sb_pos"])
    o.append("  };")
    o.append("")
    for nm, fl, w in (("dl_sh_t", dl["segment_header"], 8),
                      ("dl_fh_explicit_t", dl["flit_header"]["explicit"], 24),
                      ("dl_fh_command_t", dl["flit_header"]["command"], 24)):
        o.append("  typedef struct packed {")
        for f in sorted(fl, key=lambda f: -f["bits"][0]):
            hi, lo = f["bits"]
            o.append(f"    logic {'' if hi == lo else f'[{hi - lo}:0] ':<7}{f['name']};  // [{hi}:{lo}]")
        o.append(f"  }} {nm};")
        o.append("")
    for f in dl["flit_header"]["ops"]:
        o.append(f"  localparam logic [2:0] DL_OP_{f['name']} = 3'd{f['value']};")
    m = dl["messages"]
    for c in m["classes"]:
        o.append(f"  localparam logic [3:0] DL_MCLASS_{c['name']} = 4'b{c['value']:04b};")
    for t in m["types"]:
        o.append(f"  localparam logic [2:0] DL_MTYPE_{t['name']} = 3'b{t['value']:03b};")
    for c in m["commands"]:
        o.append(f"  localparam logic [3:0] DL_MCMD_{c['name']} = 4'b{c['value']:04b};")
    o += ["",
          "  // DL CRC (DL 2.3.7, App. A): reflected IEEE 802.3 CRC-32 over the flit in wire order.",
          "  // One DL-PL beat: byte i = beat[511-8*i -: 8] goes first, each byte LSB first (App. B).",
          "  // Start from 32'hFFFF_FFFF; the CRC field value is the bitwise inverse of the final state.",
          "  function automatic logic [31:0] dl_crc_upd(logic [31:0] c, logic [511:0] beat);",
          "    logic [31:0] r;",
          "    r = c;",
          "    for (int i = 0; i < 64; i++) begin",
          "      for (int b = 0; b < 8; b++) begin",
          "        r = {1'b0, r[31:1]} ^ ((r[0] ^ beat[504-8*i+b]) ? 32'hEDB8_8320 : 32'h0);",
          "      end",
          "    end",
          "    return r;",
          "  endfunction",
          ""]
    return o


def gen_py_dl(dl) -> list[str]:
    lay = dl_layout(dl)
    m = dl["messages"]
    bits = lambda fl: "{" + ", ".join(f"{f['name']!r}: ({f['bits'][0]}, {f['bits'][1]})" for f in fl) + "}"
    o = ["# ---------------------------------------------------------------- DL flit (DL spec 2.3, Figure 2-4)",
         f"DL_FLIT_BYTES = {dl['flit_bytes']}",
         f"DL_SECTORS = {lay['sectors']}",
         "# (first sector, sectors, first sector of the second half) per segment",
         f"DL_SEGMENTS = {tuple(lay['segs'])!r}",
         f"DL_SH_POS = {tuple(lay['sh_pos'])!r}",
         f"DL_FH_POS = {tuple(lay['fh_pos'])!r}",
         f"DL_CRC_POS = {tuple(lay['crc_pos'])!r}",
         "# byte index of payload byte 4*sector + byte",
         f"DL_SB_POS = {tuple(lay['sb_pos'])!r}",
         f"DL_SH_FIELDS = {bits(dl['segment_header'])}",
         f"DL_FH_EXPLICIT = {bits(dl['flit_header']['explicit'])}",
         f"DL_FH_COMMAND = {bits(dl['flit_header']['command'])}",
         f"DL_MSG_FIELDS = {bits(m['layouts']['common'] + m['layouts']['basic'] + m['layouts']['control'])}",
         "", "",
         "class DlOp(IntEnum):"]
    o += [f"    {f['name']} = {f['value']}" for f in dl["flit_header"]["ops"]]
    o += ["", "", "class DlMclass(IntEnum):"]
    o += [f"    {c['name']} = 0b{c['value']:04b}" for c in m["classes"]]
    o += ["", "", "class DlMcmd(IntEnum):"]
    o += [f"    {c['name']} = 0b{c['value']:04b}" for c in m["commands"]]
    o += ["", "", "# message type name -> (mclass, mtype)"]
    o.append("DL_MSG_TYPES = {" + ", ".join(f"{t['name']!r}: (DlMclass.{t['cls']}, 0b{t['value']:03b})"
                                            for t in m["types"]) + "}")
    return o


def check_layout(name: str, width: int, bits: list[dict]) -> None:
    """Bit fields must run contiguously from MSB to LSB with no overlap or gap and cover exactly width bits."""
    expect = width - 1
    seen = set()
    for b in bits:
        if b["name"] in seen:
            raise SpecError(f"{name}: duplicate subfield {b['name']}")
        seen.add(b["name"])
        if b["msb"] != expect:
            raise SpecError(f"{name}.{b['name']}: msb={b['msb']}, expected {expect} (gap or overlap)")
        if b["lsb"] > b["msb"]:
            raise SpecError(f"{name}.{b['name']}: lsb > msb")
        expect = b["lsb"] - 1
    if expect != -1:
        raise SpecError(f"{name}: does not reach bit 0 (stops at {expect + 1})")


def validate(tl, upli, en) -> None:
    sb = tl["sector_bits"]
    ftypes = set()
    for f in tl["fields"]:
        w = f["sectors"] * sb
        check_layout(f["name"], w, f["bits"])
        top = f["bits"][0]
        if top["name"] != "ftype" or top["msb"] - top["lsb"] != 3:
            raise SpecError(f"{f['name']}: the top 4 bits must be ftype")
        if f["ftype"] in ftypes:
            raise SpecError(f"{f['name']}: duplicate FTYPE 0x{f['ftype']:x}")
        ftypes.add(f["ftype"])
        if f["sectors"] not in tl["legal_start_sectors"]:
            raise SpecError(f"{f['name']}: illegal sector count {f['sectors']}")
    for c in tl["fc_credit_formats"]:
        check_layout(c["name"], c["width"], c["bits"])
    for e in en["enums"]:
        names = set()
        for v in e["values"]:
            if v["value"] >= (1 << e["width"]):
                raise SpecError(f"{e['name']}.{v['name']}: value does not fit in {e['width']} bits")
            if v["name"] in names:
                raise SpecError(f"{e['name']}.{v['name']}: duplicate name")
            names.add(v["name"])
    for ch in upli["channels"]:
        names = {s["name"] for s in ch["info"]} | {"Vld"}
        for p in ch["parity"]:
            for o in p["over"]:
                if o not in names:
                    raise SpecError(f"{ch['name']}.{p['name']}: covers unknown signal {o}")


# --------------------------------------------------------------------------- derived data
def sv_name(ch, spec_name: str) -> str:
    """UPLI signal name -> name in generated code; the YAML can override it with sv: (to avoid C++/SV keywords)."""
    for s in ch["info"]:
        if s["name"] == spec_name:
            return s.get("sv", snake(spec_name))
    raise SpecError(f"{ch['name']}: has no signal {spec_name}")



def upli_struct(ch) -> tuple[int, list[dict]]:
    """Turn a UPLI channel's info signals into MSB-first bit fields (first in the list = highest bits)."""
    width = sum(s["width"] for s in ch["info"])
    bits, hi = [], width - 1
    for s in ch["info"]:
        bits.append({"name": sv_name(ch, s["name"]), "msb": hi, "lsb": hi - s["width"] + 1})
        hi -= s["width"]
    return width, bits


# --------------------------------------------------------------------------- SV generation
def sv_bits(b) -> str:
    w = b["msb"] - b["lsb"] + 1
    return "logic" if w == 1 else f"logic [{w - 1}:0]"


def gen_sv(tl, upli, en, dl) -> str:
    sb = tl["sector_bits"]
    o = [f"// {HEADER}", "// UALink Common Spec Rev 2.0", "",
         "// definitions-only package: not every constant is referenced, parity functions read part of a struct",
         "/* verilator lint_off UNUSEDPARAM */",
         "/* verilator lint_off UNUSEDSIGNAL */",
         "package ualink_pkg;", ""]

    o += ["  // ---------------------------------------------------------------- constants",
          f"  localparam int unsigned SECTOR_BITS    = {sb};",
          f"  localparam int unsigned HALF_FLIT_BITS = {sb * tl['half_flit_sectors']};",
          f"  localparam int unsigned FLIT_BITS      = {sb * tl['half_flit_sectors'] * 2};",
          f"  localparam int unsigned UPLI_PORTS     = {upli['port_count']};",
          "  localparam int unsigned BEAT_BYTES     = 64;", ""]

    o += ["  // ---------------------------------------------------------------- enums"]
    for e in en["enums"]:
        o.append(f"  // {e['ref']}")
        o.append(f"  typedef enum logic [{e['width'] - 1}:0] {{")
        items = [f"    {e['name'].upper()}_{v['name']} = {e['width']}'h{v['value']:x}" for v in e["values"]]
        o.append(",\n".join(items))
        o.append(f"  }} {e['name']}_e;")
        o.append("")

    o.append("  // TL control field type (FTYPE, Table 5-27)")
    o.append("  typedef enum logic [3:0] {")
    o.append(",\n".join(f"    FTYPE_{f['name'].upper()} = 4'h{f['ftype']:x}" for f in tl["fields"]))
    o.append("  } ftype_e;")
    o.append("")
    o.append("  // TL message half-flit type (Table 5-28)")
    o.append("  typedef enum logic [7:0] {")
    o.append(",\n".join(f"    MSG_{m['name'].upper()} = 8'h{m['value']:02x}" for m in tl["message_types"]))
    o.append("  } tl_msg_e;")
    o.append("")

    o.append("  // sectors occupied by each FTYPE")
    o.append("  function automatic int unsigned ftype_sectors(logic [3:0] ft);")
    o.append("    case (ft)")
    for f in tl["fields"]:
        o.append(f"      4'h{f['ftype']:x}: return {f['sectors']};")
    o.append("      default: return 0;  // illegal FTYPE")
    o.append("    endcase")
    o.append("  endfunction")
    o.append("")

    # ReqCmd attributes (Table 2-12, spec 5.1.1): which commands carry OrigData / byte enables
    rc = next(e for e in en["enums"] if e["name"] == "req_cmd")
    kinds = {"none": "REQ_DATA_NONE", "write": "REQ_DATA_WRITE", "atomic": "REQ_DATA_ATOMIC"}
    o.append("  // ReqCmd data kind (Table 2-12); REQ_DATA_RSVD = reserved command")
    o.append("  typedef enum logic [1:0] {")
    o.append("    REQ_DATA_NONE = 2'd0,\n    REQ_DATA_WRITE = 2'd1,\n    REQ_DATA_ATOMIC = 2'd2,\n    REQ_DATA_RSVD = 2'd3")
    o.append("  } req_data_e;")
    o.append("")
    o.append("  function automatic req_data_e req_cmd_data_kind(logic [5:0] cmd);")
    o.append("    case (cmd)")
    for v in rc["values"]:
        o.append(f"      6'h{v['value']:02x}: return {kinds[v['data']]};")
    for r in rc["ranges"]:
        codes = ", ".join(f"6'h{c:02x}" for c in range(r["lo"], r["hi"] + 1))
        o.append(f"      {codes}: return {kinds[r['data']]};  // {r['name']}")
    o.append("      default: return REQ_DATA_RSVD;")
    o.append("    endcase")
    o.append("  endfunction")
    o.append("")
    o.append("  // the request's data half-flits are followed by a byte-enable half-flit (5.1.1)")
    o.append("  function automatic logic req_cmd_has_be(logic [5:0] cmd);")
    o.append("    case (cmd)")
    be_vals = [f"6'h{v['value']:02x}" for v in rc["values"] if v.get("be")]
    be_rngs = [f"6'h{c:02x}" for r in rc["ranges"] if r.get("be") for c in range(r["lo"], r["hi"] + 1)]
    o.append(f"      {', '.join(be_vals + be_rngs)}: return 1'b1;")
    o.append("      default: return 1'b0;")
    o.append("    endcase")
    o.append("  endfunction")
    o.append("")

    # compressed request commands (Table 5-33)
    cc = next(e for e in en["enums"] if e["name"] == "cmp_cmd")
    rcv = {v["name"]: v["value"] for v in rc["values"]}
    o.append("  // ReqCmd -> compressed CMD (Table 5-33); bit 3 = the command has a compressed form")
    o.append("  function automatic logic [3:0] req_cmd_to_cmp(logic [5:0] cmd);")
    o.append("    case (cmd)")
    for v in cc["values"]:
        o.append(f"      6'h{rcv[v['req_cmd']]:02x}: return 4'h{8 | v['value']:x};")
    o.append("      default: return 4'h0;")
    o.append("    endcase")
    o.append("  endfunction")
    o.append("")
    o.append("  // compressed CMD -> ReqCmd (Table 5-33)")
    o.append("  function automatic logic [5:0] cmp_to_req_cmd(logic [2:0] c);")
    o.append("    case (c)")
    for v in cc["values"]:
        o.append(f"      3'd{v['value']}: return 6'h{rcv[v['req_cmd']]:02x};")
    o.append("      default: return 6'h0;")
    o.append("    endcase")
    o.append("  endfunction")
    o.append("")

    # TL credits (5.8, Tables 5-26 / 5-40)
    o += ["  // ---------------------------------------------------------------- TL credits (5.8)",
          "  // classes in Table 5-26 order; key 0 = pool credit, key 1+v = VC v credit",
          "  localparam int unsigned CR_REQ_CMD  = 0;",
          "  localparam int unsigned CR_RSP_CMD  = 1;",
          "  localparam int unsigned CR_REQ_DATA = 2;",
          "  localparam int unsigned CR_RSP_DATA = 3;",
          "  localparam int unsigned CR_CLASSES  = 4;",
          "  localparam int unsigned CR_KEYS     = 5;",
          "  // credits granted by the peer in one control HF (FC fields OR-ed per class/key, <= 31)",
          "  typedef logic [CR_CLASSES-1:0][CR_KEYS-1:0][4:0] tl_fc_add_t;",
          "  // credits the local Rx frees in one cycle (<= 3 per class/key)",
          "  typedef logic [CR_CLASSES-1:0][CR_KEYS-1:0][1:0] tl_cr_ret_t;",
          ""]

    o += ["  // ---------------------------------------------------------------- TL control field structs"]
    for f in tl["fields"]:
        o.append(f"  // {f['ref']}: {f['desc']}  ({f['sectors']} sector)")
        o.append("  typedef struct packed {")
        for b in f["bits"]:
            o.append(f"    {sv_bits(b):<16} {b['name']};  // [{b['msb']}:{b['lsb']}]")
        o.append(f"  }} tl_{f['name']}_t;")
        o.append("")
    for c in tl["fc_credit_formats"]:
        o.append("  typedef struct packed {")
        for b in c["bits"]:
            o.append(f"    {sv_bits(b):<16} {b['name']};")
        o.append(f"  }} {c['name']}_t;")
        o.append("")

    o += ["  // ---------------------------------------------------------------- UPLI channel payload structs",
          "  // excluding *Vld and parity; the first signal is in the highest bits"]
    for ch in upli["channels"]:
        w, bits = upli_struct(ch)
        o.append(f"  // {ch['ref']}  {ch['prefix']}*  driver={ch['driver']}  ({w} bits)")
        o.append("  typedef struct packed {")
        for b in bits:
            o.append(f"    {sv_bits(b):<16} {b['name']};")
        o.append(f"  }} upli_{ch['name']}_t;")
        o.append("")

    o.append("  // credit return (same shape for all channels, opposite direction)")
    o.append("  typedef struct packed {")
    for c in upli["credit_return"]:
        n = snake(c["name"]).replace("credit_", "")
        if c.get("per_port"):
            o.append(f"    logic [UPLI_PORTS-1:0][{c['width'] - 1}:0] {n};  // CreditPort[n]{c['name'][6:]}")
        else:
            o.append(f"    logic [{c['width'] - 1}:0] {n};")
    o.append("  } upli_credit_t;")
    o.append("")

    o += ["  // ---------------------------------------------------------------- even-parity functions"]
    for ch in upli["channels"]:
        for p in ch["parity"]:
            sigs = [s for s in p["over"] if s != "Vld"]
            if not sigs:
                continue  # *VldParity is simply Vld
            fn = f"{ch['name']}_{snake(p['name'])}"
            if p.get("per_bits"):
                s = sv_name(ch, sigs[0])
                o.append(f"  function automatic logic [{p['width'] - 1}:0] {fn}(upli_{ch['name']}_t p);")
                o.append(f"    for (int i = 0; i < {p['width']}; i++) {fn}[i] = ^p.{s}[i*{p['per_bits']} +: {p['per_bits']}];")
            else:
                o.append(f"  function automatic logic {fn}(upli_{ch['name']}_t p);")
                terms = ["p." + sv_name(ch, s) for s in sigs]
                if len(terms) <= 3:
                    o.append(f"    return ^{{{', '.join(terms)}}};")
                else:  # 4 terms per line to stay within the line-length limit
                    rows = [", ".join(terms[i:i + 4]) for i in range(0, len(terms), 4)]
                    o.append("    return ^{" + rows[0] + (",") * (len(rows) > 1))
                    for j, r in enumerate(rows[1:], 1):
                        o.append("             " + r + ("," if j < len(rows) - 1 else ""))
                    o.append("            };")
            o.append("  endfunction")
    o.append("  function automatic logic credit_parity(upli_credit_t c);")
    o.append("    return ^{c.vc, c.num, c.pool};")
    o.append("  endfunction")
    o.append("")
    o += gen_sv_dl(dl)
    o.append("endpackage : ualink_pkg")
    o.append("/* verilator lint_on UNUSEDSIGNAL */")
    o.append("/* verilator lint_on UNUSEDPARAM */")
    return "\n".join(o) + "\n"


# --------------------------------------------------------------------------- Python generation
def gen_py(tl, upli, en, dl) -> str:
    sb = tl["sector_bits"]
    o = [f'"""{HEADER}"""', "# ruff: noqa", "from enum import IntEnum", "",
         "from .bits import BitStruct", "",
         f"SECTOR_BITS = {sb}",
         f"HALF_FLIT_BITS = {sb * tl['half_flit_sectors']}",
         f"FLIT_BITS = {sb * tl['half_flit_sectors'] * 2}",
         f"UPLI_PORTS = {upli['port_count']}",
         f"LEGAL_START_SECTORS = {dict(tl['legal_start_sectors'])!r}",
         "", ""]

    for e in en["enums"]:
        o.append(f"class {camel(e['name'])}(IntEnum):")
        o.append(f'    """{e["ref"]}"""')
        for v in e["values"]:
            o.append(f"    {v['name']} = 0x{v['value']:x}")
        o += ["", ""]
    o.append("class Ftype(IntEnum):")
    for f in tl["fields"]:
        o.append(f"    {f['name'].upper()} = 0x{f['ftype']:x}")
    o += ["", ""]
    o.append("class TlMsg(IntEnum):")
    for m in tl["message_types"]:
        o.append(f"    {m['name'].upper()} = 0x{m['value']:02x}")
    o += ["", ""]

    # command attribute table
    rc = next(e for e in en["enums"] if e["name"] == "req_cmd")
    o.append("# ReqCmd -> (data kind, response channel), Table 2-12")
    o.append("REQ_CMD_INFO = {")
    for v in rc["values"]:
        o.append(f"    0x{v['value']:02x}: ({v['data']!r}, {v['rsp']!r}),")
    o.append("}")
    o.append(f"REQ_CMD_VDC_RANGES = {[(r['name'], r['lo'], r['hi'], r['data'], r['rsp']) for r in rc['ranges']]!r}")
    be = [v["value"] for v in rc["values"] if v.get("be")]
    be += [c for r in rc["ranges"] if r.get("be") for c in range(r["lo"], r["hi"] + 1)]
    o.append("# commands whose data half-flits are followed by a byte-enable half-flit (5.1.1)")
    o.append("REQ_CMD_HAS_BE = frozenset({" + ", ".join(f"0x{c:02x}" for c in sorted(be)) + "})")
    cc = next(e for e in en["enums"] if e["name"] == "cmp_cmd")
    o.append("# compressed command <-> ReqCmd, Table 5-33")
    o.append("CMP_CMD_TO_REQ_CMD = {" + ", ".join(
        f"{v['value']}: ReqCmd.{v['req_cmd']}" for v in cc["values"]) + "}")
    o.append("REQ_CMD_TO_CMP_CMD = {v: k for k, v in CMP_CMD_TO_REQ_CMD.items()}")
    o += ["", ""]

    def emit_struct(cls, width, bits, extra=()):
        o.append(f"class {cls}(BitStruct):")
        for line in extra:
            o.append(f"    {line}")
        o.append(f"    WIDTH = {width}")
        o.append("    LAYOUT = (")
        for b in bits:
            o.append(f"        ({b['name']!r}, {b['msb']}, {b['lsb']}),")
        o.append("    )")
        o.extend(["", ""])

    tl_classes = []
    for f in tl["fields"]:
        cls = "Tl" + camel(f["name"])
        tl_classes.append((f["ftype"], cls))
        emit_struct(cls, f["sectors"] * sb, f["bits"],
                    [f'"""{f["ref"]}: {f["desc"]}"""', f"FTYPE = 0x{f['ftype']:x}", f"SECTORS = {f['sectors']}"])
    for c in tl["fc_credit_formats"]:
        emit_struct(camel(c["name"]), c["width"], c["bits"])
    o.append("TL_FIELD_BY_FTYPE = {" + ", ".join(f"0x{ft:x}: {cls}" for ft, cls in tl_classes) + "}")
    o += ["", ""]

    for ch in upli["channels"]:
        w, bits = upli_struct(ch)
        emit_struct("Upli" + camel(ch["name"]), w, bits, [f'"""{ch["ref"]} payload (excluding Vld/parity)"""'])
    o += ["", ""] + gen_py_dl(dl)
    return "\n".join(o).rstrip() + "\n"


# --------------------------------------------------------------------------- probe generation
def gen_probe(tl, upli) -> str:
    """One raw input per struct and one output per subfield: o_<struct>__<sub>."""
    sb = tl["sector_bits"]
    structs = [(f"tl_{f['name']}_t", f["name"], f["sectors"] * sb, f["bits"]) for f in tl["fields"]]
    for ch in upli["channels"]:
        w, bits = upli_struct(ch)
        structs.append((f"upli_{ch['name']}_t", ch["name"], w, bits))
    ports, body = [], []
    for t, n, w, bits in structs:
        ports.append(f"  input  logic [{w - 1}:0] i_{n}")
        body.append(f"  {t} s_{n};")
        body.append(f"  assign s_{n} = {t}'(i_{n});")
        for b in bits:
            bw = b["msb"] - b["lsb"] + 1
            ports.append(f"  output logic [{bw - 1}:0] o_{n}__{b['name']}")
            body.append(f"  assign o_{n}__{b['name']} = s_{n}.{b['name']};")
    return "\n".join([f"// {HEADER}", "// cross-check: for the same raw vector, the subfields split by the SV struct must match the Python decode",
                      "module ualink_pkg_probe import ualink_pkg::*; (",
                      ",\n".join(ports), ");", *body, "endmodule", ""])


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="only check that generated files are up to date")
    args = ap.parse_args()
    tl, upli, en = load()
    dl = load_dl()
    try:
        validate(tl, upli, en)
        dl_layout(dl)
    except SpecError as e:
        print(f"YAML validation failed: {e}", file=sys.stderr)
        return 2
    outs = {OUT_SV: gen_sv(tl, upli, en, dl), OUT_PY: gen_py(tl, upli, en, dl), OUT_PROBE: gen_probe(tl, upli)}
    stale = []
    for path, text in outs.items():
        old = path.read_text(encoding="utf-8") if path.exists() else None
        if old != text:
            stale.append(path.relative_to(ROOT))
            if not args.check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8", newline="\n")
    if args.check:
        if stale:
            print("generated files are stale, run make gen:", *stale, sep="\n  ", file=sys.stderr)
            return 1
        print("generated files are up to date")
    else:
        print("generated:", *(stale or ["(no changes)"]), sep="\n  ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
