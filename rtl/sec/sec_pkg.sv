// Generated file, do not edit. Source: dv/model/ualink/sec/crypto.py, generator: spec/scripts/gen_sec_pkg.py
// UALinkSec crypto definitions (CS 8.5.7; docs/spec_notes/sec_notes.md): AES-256, GCM, KDF-KMAC256.

// definitions-only package: not every constant is referenced
/* verilator lint_off UNUSEDPARAM */
package sec_pkg;

  localparam logic [7:0] SBOX [256] = '{
      8'h63, 8'h7c, 8'h77, 8'h7b, 8'hf2, 8'h6b, 8'h6f, 8'hc5, 8'h30, 8'h01, 8'h67, 8'h2b, 8'hfe, 8'hd7, 8'hab, 8'h76,
      8'hca, 8'h82, 8'hc9, 8'h7d, 8'hfa, 8'h59, 8'h47, 8'hf0, 8'had, 8'hd4, 8'ha2, 8'haf, 8'h9c, 8'ha4, 8'h72, 8'hc0,
      8'hb7, 8'hfd, 8'h93, 8'h26, 8'h36, 8'h3f, 8'hf7, 8'hcc, 8'h34, 8'ha5, 8'he5, 8'hf1, 8'h71, 8'hd8, 8'h31, 8'h15,
      8'h04, 8'hc7, 8'h23, 8'hc3, 8'h18, 8'h96, 8'h05, 8'h9a, 8'h07, 8'h12, 8'h80, 8'he2, 8'heb, 8'h27, 8'hb2, 8'h75,
      8'h09, 8'h83, 8'h2c, 8'h1a, 8'h1b, 8'h6e, 8'h5a, 8'ha0, 8'h52, 8'h3b, 8'hd6, 8'hb3, 8'h29, 8'he3, 8'h2f, 8'h84,
      8'h53, 8'hd1, 8'h00, 8'hed, 8'h20, 8'hfc, 8'hb1, 8'h5b, 8'h6a, 8'hcb, 8'hbe, 8'h39, 8'h4a, 8'h4c, 8'h58, 8'hcf,
      8'hd0, 8'hef, 8'haa, 8'hfb, 8'h43, 8'h4d, 8'h33, 8'h85, 8'h45, 8'hf9, 8'h02, 8'h7f, 8'h50, 8'h3c, 8'h9f, 8'ha8,
      8'h51, 8'ha3, 8'h40, 8'h8f, 8'h92, 8'h9d, 8'h38, 8'hf5, 8'hbc, 8'hb6, 8'hda, 8'h21, 8'h10, 8'hff, 8'hf3, 8'hd2,
      8'hcd, 8'h0c, 8'h13, 8'hec, 8'h5f, 8'h97, 8'h44, 8'h17, 8'hc4, 8'ha7, 8'h7e, 8'h3d, 8'h64, 8'h5d, 8'h19, 8'h73,
      8'h60, 8'h81, 8'h4f, 8'hdc, 8'h22, 8'h2a, 8'h90, 8'h88, 8'h46, 8'hee, 8'hb8, 8'h14, 8'hde, 8'h5e, 8'h0b, 8'hdb,
      8'he0, 8'h32, 8'h3a, 8'h0a, 8'h49, 8'h06, 8'h24, 8'h5c, 8'hc2, 8'hd3, 8'hac, 8'h62, 8'h91, 8'h95, 8'he4, 8'h79,
      8'he7, 8'hc8, 8'h37, 8'h6d, 8'h8d, 8'hd5, 8'h4e, 8'ha9, 8'h6c, 8'h56, 8'hf4, 8'hea, 8'h65, 8'h7a, 8'hae, 8'h08,
      8'hba, 8'h78, 8'h25, 8'h2e, 8'h1c, 8'ha6, 8'hb4, 8'hc6, 8'he8, 8'hdd, 8'h74, 8'h1f, 8'h4b, 8'hbd, 8'h8b, 8'h8a,
      8'h70, 8'h3e, 8'hb5, 8'h66, 8'h48, 8'h03, 8'hf6, 8'h0e, 8'h61, 8'h35, 8'h57, 8'hb9, 8'h86, 8'hc1, 8'h1d, 8'h9e,
      8'he1, 8'hf8, 8'h98, 8'h11, 8'h69, 8'hd9, 8'h8e, 8'h94, 8'h9b, 8'h1e, 8'h87, 8'he9, 8'hce, 8'h55, 8'h28, 8'hdf,
      8'h8c, 8'ha1, 8'h89, 8'h0d, 8'hbf, 8'he6, 8'h42, 8'h68, 8'h41, 8'h99, 8'h2d, 8'h0f, 8'hb0, 8'h54, 8'hbb, 8'h16
  };

  localparam logic [63:0] KECCAK_RC [24] = '{
      64'h0000000000000001, 64'h0000000000008082, 64'h800000000000808a, 64'h8000000080008000,
      64'h000000000000808b, 64'h0000000080000001, 64'h8000000080008081, 64'h8000000000008009,
      64'h000000000000008a, 64'h0000000000000088, 64'h0000000080008009, 64'h000000008000000a,
      64'h000000008000808b, 64'h800000000000008b, 64'h8000000000008089, 64'h8000000000008003,
      64'h8000000000008002, 64'h8000000000000080, 64'h000000000000800a, 64'h800000008000000a,
      64'h8000000080008081, 64'h8000000000008080, 64'h0000000080000001, 64'h8000000080008008
  };

  localparam logic [5:0] KECCAK_RHO [25] = '{
      6'h00, 6'h01, 6'h3e, 6'h1c, 6'h1b, 6'h24, 6'h2c, 6'h06, 6'h37, 6'h14, 6'h03, 6'h0a, 6'h2b,
      6'h19, 6'h27, 6'h29, 6'h2d, 6'h0f, 6'h15, 6'h08, 6'h12, 6'h02, 6'h3d, 6'h38, 6'h0e
  };

  // KDF-KMAC256 absorbs three 136-byte blocks (byte j in bits [8j+7:8j]); the master key goes into block 1
  // from byte KMAC_KEY_OFF, the 88-bit context into block 2 from byte KMAC_CTX_OFF, both first byte first
  localparam int KMAC_KEY_OFF = 5;
  localparam int KMAC_CTX_OFF = 0;
  localparam logic [1087:0] KMAC_BLK0 = {
      64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000,
      64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000,
      64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000,
      64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000, 64'h00000046444b1801,
      64'h43414d4b20018801
  };
  localparam logic [1087:0] KMAC_BLK1 = {
      64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000,
      64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000,
      64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000,
      64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000,
      64'h0000000001028801
  };
  localparam logic [1087:0] KMAC_BLK2 = {
      64'h8000000000000000, 64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000,
      64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000,
      64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000,
      64'h0000000000000000, 64'h0000000000000000, 64'h0000000000000000, 64'h0004020001000000,
      64'h0000000000000000
  };

  // ---------------------------------------------------------------- AES
  // a block is [127:0] with byte 0 (the first byte) in [127:120]; byte 4c+r is row r of column c

  function automatic logic [7:0] xtime(input logic [7:0] a);
    return {a[6:0], 1'b0} ^ (a[7] ? 8'h1b : 8'h00);
  endfunction

  function automatic logic [31:0] sub_word(input logic [31:0] w);
    return {SBOX[w[31:24]], SBOX[w[23:16]], SBOX[w[15:8]], SBOX[w[7:0]]};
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
      if (i == 8) t = (r % 2 == 1) ? sub_word({t[23:0], t[31:24]}) ^ {rcon, 24'h0} : sub_word(t);
      w[i] = w[i-8] ^ t;
    end
    return {w[4], w[5], w[6], w[7], w[8], w[9], w[10], w[11]};
  endfunction

  // ---------------------------------------------------------------- GHASH
  // GF(2^128) product with GCM's bit order: x[127] is bit 0 of the block (SP 800-38D 6.3)
  function automatic logic [127:0] gf128_mul(input logic [127:0] x, input logic [127:0] y);
    logic [127:0] z, v;
    z = '0;
    v = y;
    for (int i = 127; i >= 0; i--) begin
      if (x[i]) z ^= v;
      v = v[0] ? ((v >> 1) ^ {8'he1, 120'h0}) : (v >> 1);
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
    for (int x = 0; x < 5; x++) d[x] = cc[(x+4)%5] ^ {cc[(x+1)%5][62:0], cc[(x+1)%5][63]};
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
