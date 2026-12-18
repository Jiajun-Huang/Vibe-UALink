#!/usr/bin/env python3
"""Generates rtl/sec/sec_pkg.sv from the Python UALinkSec model (dv/model/ualink/sec/crypto.py): the AES
S-box, the Keccak round constants and rotation offsets, the KMAC256 block templates of KDF-KMAC256 and the
GF(2^128) / AES helper functions. The model is the single source of the constants.
Usage: python3 spec/scripts/gen_sec_pkg.py [--check]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dv" / "model"))

from ualink.sec import crypto as c  # noqa: E402

OUT = ROOT / "rtl" / "sec" / "sec_pkg.sv"
HEADER = "Generated file, do not edit. Source: dv/model/ualink/sec/crypto.py, generator: spec/scripts/gen_sec_pkg.py"

KEY_OFF = 5      # key byte 0 sits at byte 5 of KMAC block 1: left_encode(136) left_encode(256) key ...
CTX_OFF = 0      # context byte 0 at byte 0 of block 2


def hexcat(v: int) -> str:
    """A 1088-bit constant as a concatenation of 64-bit words, most significant first."""
    words = [(v >> (64 * i)) & ((1 << 64) - 1) for i in reversed(range(17))]
    return ",\n".join("      " + ", ".join(f"64'h{w:016x}" for w in words[i:i + 4]) for i in range(0, 17, 4))


def table(name, width, vals, per=8):
    rows = []
    for i in range(0, len(vals), per):
        rows.append("      " + ", ".join(f"{width}'h{v:0{(width + 3) // 4}x}" for v in vals[i:i + per]))
    return f"  localparam logic [{width - 1}:0] {name} [{len(vals)}] = '{{\n" + ",\n".join(rows) + "\n  };\n"


def blocks() -> list[int]:
    """The three absorbed blocks for a zero key and context, byte j in bits [8j+7:8j]."""
    b = c.kmac256_blocks(bytes(32), bytes(11))
    assert len(b) == 3
    # the key and the context sit where the RTL puts them
    k = bytes(range(1, 33))
    x = bytes(range(101, 112))
    b2 = c.kmac256_blocks(k, x)
    assert b2[1][KEY_OFF:KEY_OFF + 32] == k and b2[2][CTX_OFF:CTX_OFF + 11] == x
    assert b2[0] == b[0] and b2[1][:KEY_OFF] == b[1][:KEY_OFF] and b2[2][11:] == b[2][11:]
    return [int.from_bytes(blk, "little") for blk in b]


def gen() -> str:
    blk = blocks()
    return f"""// {HEADER}
// UALinkSec crypto definitions (CS 8.5.7; docs/spec_notes/sec_notes.md): AES-256, GCM, KDF-KMAC256.

// definitions-only package: not every constant is referenced
/* verilator lint_off UNUSEDPARAM */
package sec_pkg;

{table("SBOX", 8, c.SBOX, 16)}
{table("KECCAK_RC", 64, c.RC, 4)}
{table("KECCAK_RHO", 6, c._RHO, 13)}
  // KDF-KMAC256 absorbs three 136-byte blocks (byte j in bits [8j+7:8j]); the master key goes into block 1
  // from byte KMAC_KEY_OFF, the 88-bit context into block 2 from byte KMAC_CTX_OFF, both first byte first
  localparam int KMAC_KEY_OFF = {KEY_OFF};
  localparam int KMAC_CTX_OFF = {CTX_OFF};
  localparam logic [1087:0] KMAC_BLK0 = {{
{hexcat(blk[0])}
  }};
  localparam logic [1087:0] KMAC_BLK1 = {{
{hexcat(blk[1])}
  }};
  localparam logic [1087:0] KMAC_BLK2 = {{
{hexcat(blk[2])}
  }};

  // ---------------------------------------------------------------- AES
  // a block is [127:0] with byte 0 (the first byte) in [127:120]; byte 4c+r is row r of column c

  function automatic logic [7:0] xtime(input logic [7:0] a);
    return {{a[6:0], 1'b0}} ^ (a[7] ? 8'h1b : 8'h00);
  endfunction

  function automatic logic [31:0] sub_word(input logic [31:0] w);
    return {{SBOX[w[31:24]], SBOX[w[23:16]], SBOX[w[15:8]], SBOX[w[7:0]]}};
  endfunction

  // one AES round: SubBytes, ShiftRows, MixColumns (not in the last round), AddRoundKey
  function automatic logic [127:0] aes_round(input logic [127:0] s, input logic [127:0] rk, input logic last);
    logic [7:0] b [16];
    logic [7:0] t [16];
    logic [127:0] o;
    for (int j = 0; j < 16; j++) b[j] = SBOX[s[127-8*j -: 8]];
    for (int cc = 0; cc < 4; cc++)
      for (int r = 0; r < 4; r++) t[4*cc+r] = b[(4*(cc+r)+r) % 16];
    for (int cc = 0; cc < 4; cc++) begin
      logic [7:0] a0, a1, a2, a3;
      a0 = t[4*cc]; a1 = t[4*cc+1]; a2 = t[4*cc+2]; a3 = t[4*cc+3];
      if (!last) begin
        t[4*cc]   = xtime(a0) ^ xtime(a1) ^ a1 ^ a2 ^ a3;
        t[4*cc+1] = a0 ^ xtime(a1) ^ xtime(a2) ^ a2 ^ a3;
        t[4*cc+2] = a0 ^ a1 ^ xtime(a2) ^ xtime(a3) ^ a3;
        t[4*cc+3] = xtime(a0) ^ a0 ^ a1 ^ a2 ^ xtime(a3);
      end
    end
    for (int j = 0; j < 16; j++) o[127-8*j -: 8] = t[j];
    return o ^ rk;
  endfunction

  // AES-256 key schedule on the fly: kw holds words w[4r-4 .. 4r+3] (w[i] in [255-32i' -: 32] for the
  // i'-th word of the window); returns w[4r .. 4r+7] for round r (1..13): rk(r) = upper half of the result
  function automatic logic [255:0] key_next(input logic [255:0] kw, input int r);
    logic [31:0] w [12];
    logic [31:0] t;
    logic [7:0] rcon;
    for (int i = 0; i < 8; i++) w[i] = kw[255-32*i -: 32];
    rcon = 8'h01;
    for (int i = 0; i < 7; i++) if (i < (r + 1) / 2 - 1) rcon = xtime(rcon);
    for (int i = 8; i < 12; i++) begin
      t = w[i-1];
      if (i == 8) t = (r % 2 == 1) ? sub_word({{t[23:0], t[31:24]}}) ^ {{rcon, 24'h0}} : sub_word(t);
      w[i] = w[i-8] ^ t;
    end
    return {{w[4], w[5], w[6], w[7], w[8], w[9], w[10], w[11]}};
  endfunction

  // ---------------------------------------------------------------- GHASH
  // GF(2^128) product with GCM's bit order: x[127] is bit 0 of the block (SP 800-38D 6.3)
  function automatic logic [127:0] gf128_mul(input logic [127:0] x, input logic [127:0] y);
    logic [127:0] z, v;
    z = '0;
    v = y;
    for (int i = 127; i >= 0; i--) begin
      if (x[i]) z ^= v;
      v = v[0] ? ((v >> 1) ^ {{8'he1, 120'h0}}) : (v >> 1);
    end
    return z;
  endfunction

  // ---------------------------------------------------------------- Keccak-f[1600]
  // lane x + 5y in [64*(x+5y) +: 64]
  function automatic logic [1599:0] keccak_round(input logic [1599:0] s, input logic [63:0] rc);
    logic [63:0] a [25];
    logic [63:0] b [25];
    logic [63:0] cc [5];
    logic [63:0] d [5];
    logic [1599:0] o;
    for (int i = 0; i < 25; i++) a[i] = s[64*i +: 64];
    for (int x = 0; x < 5; x++) cc[x] = a[x] ^ a[x+5] ^ a[x+10] ^ a[x+15] ^ a[x+20];
    for (int x = 0; x < 5; x++) d[x] = cc[(x+4)%5] ^ {{cc[(x+1)%5][62:0], cc[(x+1)%5][63]}};
    for (int i = 0; i < 25; i++) a[i] ^= d[i%5];
    for (int x = 0; x < 5; x++)
      for (int y = 0; y < 5; y++) begin
        logic [63:0] l;
        int n;
        l = a[x+5*y];
        n = int'(KECCAK_RHO[x+5*y]);
        b[y + 5*((2*x+3*y)%5)] = (n == 0) ? l : ((l << n) | (l >> (64 - n)));
      end
    for (int i = 0; i < 25; i++) a[i] = b[i] ^ (~b[(i%5+1)%5 + 5*(i/5)] & b[(i%5+2)%5 + 5*(i/5)]);
    a[0] ^= rc;
    for (int i = 0; i < 25; i++) o[64*i +: 64] = a[i];
    return o;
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
            print(f"{OUT.relative_to(ROOT)} is stale: run python3 spec/scripts/gen_sec_pkg.py")
            return 1
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text)
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
