#!/usr/bin/env python3
"""Generates rtl/pl/pcs_pkg.sv from the Python PCS model (dv/model/ualink/pl/fec.py, pcs_phy.py): GF(2^10)
exp / log tables, the RS(544, 514) generator polynomial (as logs), alignment-marker constants, and the
scrambler / transcoder functions. The model is the single source of the constants.
Usage: python3 spec/scripts/gen_pcs_pkg.py [--check]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dv" / "model"))

from ualink.pl import fec  # noqa: E402
from ualink.pl.pcs_phy import (AM_XBLKS, HI_NIB, POST_MASK, POST_PAT, SEARCH_BITS, SEARCH_MASK,  # noqa: E402
                               SEARCH_PAT, am_bits)

OUT = ROOT / "rtl" / "pl" / "pcs_pkg.sv"
HEADER = "Generated file, do not edit. Source: dv/model/ualink/pl/{fec,pcs_phy}.py, generator: spec/scripts/gen_pcs_pkg.py"


def table(name, width, vals, per=10):
    rows = []
    for i in range(0, len(vals), per):
        rows.append("      " + ", ".join(f"{width}'h{v:0{(width + 3) // 4}x}" for v in vals[i:i + per]))
    return f"  localparam logic [{width - 1}:0] {name} [{len(vals)}] = '{{\n" + ",\n".join(rows) + "\n  };\n"


def gen() -> str:
    assert all(fec.GEN[1:]), "a zero generator coefficient needs special handling"
    glog = [fec.LOG[c] for c in fec.GEN[1:]]
    hi = [(1 << 4 | HI_NIB[n]) if n in HI_NIB else 0 for n in range(16)]
    am_w = 257 * AM_XBLKS
    return f"""// {HEADER}
// PCS / RS-FEC definitions below the RS (DL/PL 3.3, 3.4; docs/spec_notes/pcs_notes.md P1-P10).

// definitions-only package: not every constant is referenced
/* verilator lint_off UNUSEDPARAM */
/* verilator lint_off UNUSEDSIGNAL */
package pcs_pkg;
  import rs_pkg::*;

  localparam int NSYM = {fec.N}, KSYM = {fec.K}, NPAR = {fec.NPAR}, TCORR = {fec.T};
  localparam int CW_BITS = {fec.N * 10}, MSG_BITS = {fec.K * 10}, XB = 257, WB = {fec.N}, AM_XBLKS = {AM_XBLKS};
  localparam int AM_BITS = {am_w}, SRCH_BITS = {SEARCH_BITS};

  // GF(2^10), p(x) = x^10 + x^3 + 1: GF_EXP[i] = alpha^i (i < 2046, wraps at 1023), GF_LOG[a] (a != 0)
{table("GF_EXP", 10, fec.EXP[:2048])}
{table("GF_LOG", 10, fec.LOG)}
  // g(x) = prod_(j=0..29) (x - alpha^j): GEN_LOG[k] = log of the coefficient of x^(29-k) (x^30 is 1)
  localparam int GEN_LOG [NPAR] = '{{
      {", ".join(str(v) for v in glog[:15])},
      {", ".join(str(v) for v in glog[15:])}
  }};

  // verilog_lint: waive-start line-length
  // alignment markers with marker byte 0 (P4); marker m: AM0 ^ (m << 24) ^ (m << 56)
  localparam logic [AM_BITS-1:0] AM0 = {am_w}'h{am_bits(0):x};
  // pre-FEC search: M bytes of lanes 0 and 1; post-FEC: M bytes of all 20 lanes
  localparam logic [SRCH_BITS-1:0] SRCH_MASK = {SEARCH_BITS}'h{SEARCH_MASK:x};
  localparam logic [SRCH_BITS-1:0] SRCH_PAT  = {SEARCH_BITS}'h{SEARCH_PAT:x};
  localparam logic [AM_BITS-1:0] POST_MASK = {am_w}'h{POST_MASK:x};
  localparam logic [AM_BITS-1:0] POST_PAT  = {am_w}'h{POST_PAT:x};
  // verilog_lint: waive-stop line-length

  // control block type: low nibble -> {{valid, high nibble}} (the transcoder drops the high nibble, P2)
  localparam logic [4:0] HI_NIB [16] = '{{
      {", ".join(f"5'h{v:02x}" for v in hi[:8])},
      {", ".join(f"5'h{v:02x}" for v in hi[8:])}
  }};

  function automatic logic [9:0] gf_mul(input logic [9:0] a, input logic [9:0] b);
    return (a == '0 || b == '0) ? '0 : GF_EXP[int'(GF_LOG[a]) + int'(GF_LOG[b])];
  endfunction

  // a * b with b given by its log (0 <= lb <= 1022)
  function automatic logic [9:0] gf_mul_l(input logic [9:0] a, input int lb);
    return (a == '0) ? '0 : GF_EXP[int'(GF_LOG[a]) + lb];
  endfunction

  // the log of a nonzero a
  function automatic int gf_log(input logic [9:0] a);
    return int'(GF_LOG[a]);
  endfunction

  // scrambler 1 + x^39 + x^58 (P1): state bit k = the scrambled bit sent 58 - k bits ago (bit 57 newest);
  // returns {{new state, scrambled payload}}
  function automatic logic [121:0] scr64(input logic [57:0] st, input logic [63:0] p);
    logic [63:0] o;
    o[38:0]  = p[38:0] ^ st[57:19] ^ st[38:0];
    o[57:39] = p[57:39] ^ o[18:0] ^ st[57:39];
    o[63:58] = p[63:58] ^ o[24:19] ^ o[5:0];
    return {{o[63:6], o}};
  endfunction

  // descrambler: returns {{new state, payload}}
  function automatic logic [121:0] dscr64(input logic [57:0] st, input logic [63:0] s);
    logic [63:0] d;
    d[38:0]  = s[38:0] ^ st[57:19] ^ st[38:0];
    d[57:39] = s[57:39] ^ s[18:0] ^ st[57:39];
    d[63:58] = s[63:58] ^ s[24:19] ^ s[5:0];
    return {{s[63:6], d}};
  endfunction

  // 4 blocks -> 257 bits (P2): all data: {{p3, p2, p1, p0, 1}}; else bit 0 = 0, bits 4:1 = data flags, then
  // the payloads in order, the first control block without its type's high nibble (bits 7:4)
  function automatic logic [XB-1:0] xcode(input blk_t [3:0] b);
    logic [XB-1:0] v;
    logic [3:0] dat;
    int pos;
    logic fc_seen;
    for (int j = 0; j < 4; j++) dat[j] = (b[j].sh == SH_DATA);
    if (&dat) return {{b[3].p, b[2].p, b[1].p, b[0].p, 1'b1}};
    v = {{252'(0), dat, 1'b0}};
    pos = 5;
    fc_seen = 1'b0;
    for (int j = 0; j < 4; j++) begin
      if (!dat[j] && !fc_seen) begin
        fc_seen = 1'b1;
        v = v | (XB'({{b[j].p[63:8], b[j].p[3:0]}}) << pos);
        pos = pos + 60;
      end else begin
        v = v | (XB'(b[j].p) << pos);
        pos = pos + 64;
      end
    end
    return v;
  endfunction

  // 257 scrambled bits + descrambler state -> {{new state, 4 blocks}} (P2): the first control block's
  // type high nibble is restored from its descrambled low nibble and re-scrambled with the keystream
  // (keystream bits 0-7 depend on the state only); invalid encodings give sync header 00
  function automatic logic [58+4*66-1:0] dxcode(input logic [XB-1:0] v, input logic [57:0] st_in);
    blk_t [3:0] b;
    logic [57:0] st;
    logic [121:0] r;
    logic [3:0] hdr;
    logic [7:0] ks;
    logic [3:0] lo;
    logic bad, fc_seen;
    int pos;
    st = st_in;
    hdr = v[4:1];
    bad = !v[0] && hdr == 4'hF;
    pos = 5;
    fc_seen = 1'b0;
    for (int j = 0; j < 4; j++) begin
      if (v[0]) begin
        b[j].sh = SH_DATA;
        b[j].p  = v[1+64*j +: 64];
      end else if (!bad && !hdr[j] && !fc_seen) begin
        fc_seen = 1'b1;
        ks = st[26:19] ^ st[7:0];
        b[j].p = {{v[pos+4 +: 56], 4'h0, v[pos +: 4]}};
        lo = b[j].p[3:0] ^ ks[3:0];
        b[j].sh = HI_NIB[lo][4] ? SH_CTRL : 2'b00;
        b[j].p[7:4] = HI_NIB[lo][3:0] ^ ks[7:4];
        pos = pos + 60;
      end else begin
        b[j].sh = bad ? 2'b00 : (hdr[j] ? SH_DATA : SH_CTRL);
        b[j].p  = v[pos +: 64];
        pos = pos + 64;
      end
      r = dscr64(st, b[j].p);
      st = r[121:64];
      b[j].p = r[63:0];
    end
    return {{st, b}};
  endfunction

endpackage
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    text = gen()
    if args.check:
        if not OUT.exists() or OUT.read_text() != text:
            print(f"{OUT.relative_to(ROOT)} is stale: run python3 spec/scripts/gen_pcs_pkg.py")
            return 1
        return 0
    OUT.write_text(text)
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
