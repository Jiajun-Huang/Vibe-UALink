#!/usr/bin/env python3
"""Generates the configuration / status register space from spec/yaml/csr.yaml:
  rtl/top/ualink_csr.sv          APB3 register block
  dv/model/ualink/csr_map.py     register map for testbenches and firmware models
  docs/csr.md                    register reference
Usage: python3 spec/scripts/gen_csr.py [--check]   (--check: exit non-zero if generated files are stale)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "spec" / "yaml" / "csr.yaml"
OUT_SV = ROOT / "rtl" / "top" / "ualink_csr.sv"
OUT_PY = ROOT / "dv" / "model" / "ualink" / "csr_map.py"
OUT_MD = ROOT / "docs" / "csr.md"
HEADER = "Generated file, do not edit. Source: spec/yaml/csr.yaml, generator: spec/scripts/gen_csr.py"
ACCESS = ("rw", "wo", "wp", "ro", "w1c", "cnt", "const")


def expand(spec):
    """Registers with repeat expanded: [(name, addr, desc, [field dicts])], sorted by address."""
    regs = []
    for r in spec["registers"]:
        n = r.get("repeat", 1)
        for i in range(n):
            def sub(x, i=i):
                return x.replace("{i}", str(i)) if isinstance(x, str) else x
            fields = [{k: sub(v) for k, v in f.items()} for f in r["fields"]]
            regs.append((sub(r["name"]), r["addr"] + i * r.get("stride", 4), sub(r.get("desc", "")), fields))
    regs.sort(key=lambda r: r[1])
    seen_a, seen_f = set(), set()
    for name, addr, _, fields in regs:
        assert addr % 4 == 0 and addr < 4096 and addr not in seen_a, f"{name}: bad or duplicate address {addr:#x}"
        seen_a.add(addr)
        used = 0
        for f in fields:
            assert f["access"] in ACCESS, f"{name}.{f['name']}: access {f['access']}"
            assert f["name"] not in seen_f, f"duplicate field {f['name']}"
            seen_f.add(f["name"])
            m = ((1 << f["width"]) - 1) << f["lsb"]
            assert f["lsb"] + f["width"] <= 32 and not used & m, f"{name}.{f['name']}: overlap"
            used |= m
    return regs


def rng(f):
    return f"{f['lsb'] + f['width'] - 1}:{f['lsb']}"


def gen_sv(spec, regs):
    outs, ins = [], []
    for name, addr, _, fields in regs:
        for f in fields:
            if f["access"] in ("rw", "wo", "wp", "w1c"):
                outs.append(f"    output logic [{f['width'] - 1}:0] {f['name']},")
    for n, t in spec["inputs"].items():
        ins.append(f"    input  {t} {n},")
    L = [f"// {HEADER}",
         "// Configuration and status space of an accelerator station (docs/csr.md): an APB3 slave, no wait",
         "// states, pslverr on an unmapped address.",
         f"module {spec['module']} (",
         "    input  logic        clk,",
         "    input  logic        rst_n,",
         "    input  logic        psel,",
         "    input  logic        penable,",
         "    input  logic        pwrite,",
         "    input  logic [11:0] paddr,",
         "    /* verilator lint_off UNUSEDSIGNAL */      // not every bit is writable",
         "    input  logic [31:0] pwdata,",
         "    /* verilator lint_on UNUSEDSIGNAL */",
         "    output logic [31:0] prdata,",
         "    output logic        pready,",
         "    output logic        pslverr,",
         "    // configuration and control"] + outs + ["    // status"] + ins + [
         "    output logic        irq",
         ");",
         "  logic wr;",
         "  assign wr     = psel && penable && pwrite;",
         "  assign pready = 1'b1;",
         ""]
    for name, addr, _, _ in regs:
        L.append(f"  localparam logic [11:0] A_{name} = 12'h{addr:03x};")
    L.append("")
    L += ["  " + ln if ln else "" for ln in spec.get("locals", "").rstrip().split("\n")]
    L.append("")
    cnt_clr = None
    for _, _, _, fields in regs:
        for f in fields:
            if f["name"] == "cnt_clr":
                cnt_clr = "cnt_clr"
    for name, addr, _, fields in regs:
        for f in fields:
            n, w, a, r = f["name"], f["width"], f["access"], rng(f)
            sel = f"wr && paddr == A_{name}"
            if a in ("rw", "wo"):
                L += [f"  always_ff @(posedge clk) begin",
                      f"    if (!rst_n) {n} <= {w}'d{f.get('reset', 0)};",
                      f"    else if ({sel}) {n} <= pwdata[{r}];",
                      "  end"]
            elif a == "wp":
                L += [f"  always_ff @(posedge clk) begin",
                      f"    if (!rst_n) {n} <= '0;",
                      f"    else {n} <= ({sel}) ? pwdata[{r}] : '0;",
                      "  end"]
            elif a == "w1c":
                L += [f"  always_ff @(posedge clk) begin",
                      f"    if (!rst_n) {n} <= '0;",
                      f"    else {n} <= ({n} & ~(({sel}) ? pwdata[{r}] : '0)) | {w}'({f['set']});",
                      "  end"]
            elif a == "cnt":
                assert cnt_clr, "cnt fields need a wp field cnt_clr"
                L += [f"  logic [{w - 1}:0] {n};",
                      f"  always_ff @(posedge clk) begin",
                      f"    if (!rst_n || {cnt_clr}) {n} <= '0;",
                      f"    else if ({f['inc']} && {n} != '1) {n} <= {n} + 1'b1;",
                      "  end"]
    L += ["", f"  assign irq = {spec['irq']};", "",
          "  always_comb begin",
          "    prdata  = '0;",
          "    pslverr = 1'b0;",
          "    unique case (paddr)"]
    for name, addr, _, fields in regs:
        L.append(f"      A_{name}: begin")
        for f in fields:
            a, r = f["access"], rng(f)
            if a == "const":
                v = f"{f['width']}'h{f['value']:x}"
            elif a == "ro":
                v = f["src"]
            elif a in ("wp", "wo"):
                continue
            else:
                v = f["name"]
            L.append(f"        prdata[{r}] = {v};")
        L.append("      end")
    L += ["      default: pslverr = psel && penable;",
          "    endcase",
          "  end",
          "endmodule", ""]
    return "\n".join(L)


def gen_py(regs):
    L = [f'"""{HEADER}', "", "REGS: name -> (byte address, {field: (lsb, width, access)}).", '"""', "", "REGS = {"]
    for name, addr, _, fields in regs:
        fs = ", ".join(f'"{f["name"]}": ({f["lsb"]}, {f["width"]}, "{f["access"]}")' for f in fields)
        L.append(f'    "{name}": (0x{addr:03x}, {{{fs}}}),')
    L += ["}", "FIELDS = {f: (r, *v) for r, (_, fs) in REGS.items() for f, v in fs.items()}", ""]
    return "\n".join(L)


def gen_md(spec, regs):
    L = ["# Register space (ualink_accel)", "", f"<!-- {HEADER} -->", "",
         "APB3 slave with 32-bit registers at byte addresses (12-bit `paddr`), no wait states; an unmapped address "
         "answers `pslverr`. Port and PL fields are 4 wide whatever `NUM_PORTS` is (unused ones read 0). "
         "Access: rw stored, wo stored write-only (reads 0: secrets), wp write-1 pulse (reads 0), ro status, w1c sticky / write 1 to clear, cnt saturating "
         "counter (cleared by CTRL.cnt_clr), const.", "",
         "| Address | Register | Bits | Field | Access | Reset | Description |",
         "|---|---|---|---|---|---|---|"]
    for name, addr, desc, fields in regs:
        for k, f in enumerate(fields):
            reset = f"{f['value']:#x}" if f["access"] == "const" else str(f.get("reset", 0)) \
                if f["access"] in ("rw", "wo", "wp", "w1c", "cnt") else ""
            d = f.get("desc", "") or (f.get("src", f.get("inc", "")) and f"`{f.get('src', f.get('inc'))}`")
            if k == 0 and desc:
                d = f"{desc}. {d}" if d else desc
            a, b = f["lsb"] + f["width"] - 1, f["lsb"]
            L.append(f"| {f'0x{addr:03X}' if k == 0 else ''} | {name if k == 0 else ''} | "
                     f"{f'{a}:{b}' if a != b else b} | {f['name']} | {f['access']} | {reset} | {d} |")
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="only check that generated files are up to date")
    args = ap.parse_args()
    spec = yaml.safe_load(SRC.read_text())
    regs = expand(spec)
    stale = []
    for path, text in ((OUT_SV, gen_sv(spec, regs)), (OUT_PY, gen_py(regs)), (OUT_MD, gen_md(spec, regs))):
        if args.check:
            if not path.exists() or path.read_text() != text:
                stale.append(path)
        else:
            path.write_text(text, newline="\n") if sys.version_info >= (3, 10) else path.write_text(text)
    for p in stale:
        print(f"stale: {p.relative_to(ROOT)}")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
