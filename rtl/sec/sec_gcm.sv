// AES-256-GCM over one UALink transaction (CS 8.5.7.9, 8.5.13; NIST SP 800-38D), 64-bit tag.
//
// A job: key, 96-bit IV, AAD (up to AADB bytes) and MSG (up to MSGB bytes) with a mask of the bits that
// are fields (padding stays 0 in the ciphertext, sec_notes S4). Byte i of AAD / MSG is in [8i +: 8].
//   1. issue E(0) (= H), E(IV || 1) (tag mask) and E(IV || n), n = 2.. (keystream) back to back into the
//      AES pipeline;
//   2. out = (msg ^ keystream) & mask when enc_en, else msg;
//   3. with PCRC (8.5.13): CRC-32C of the plaintext, 16 bytes per cycle, encrypted with the next 4
//      keystream bytes and appended to the ciphertext;
//   4. GHASH over AAD || 0* || C || 0* || len(A) || len(C), one block per cycle; tag = MSB64(E(J0) ^ S).
// Latency about (keystream blocks + 17 + GHASH blocks) cycles; one job at a time.
module sec_gcm #(
    parameter int AADB = 32,
    parameter int MSGB = 296
) (
    input  logic              clk,
    input  logic              rst_n,
    input  logic              start,             // accepted when !busy
    input  logic              encrypt,           // 1: msg is plaintext; 0: msg is ciphertext
    input  logic              enc_en,            // apply the keystream (encryption mode on)
    input  logic              pcrc_en,
    input  logic [255:0]      key,
    input  logic [95:0]       iv,
    input  logic [8*AADB-1:0] aad,
    input  logic [5:0]        aad_len,           // bytes
    input  logic [8*MSGB-1:0] msg,
    input  logic [8*MSGB-1:0] mask,
    input  logic [8:0]        msg_len,           // bytes
    output logic              busy,
    output logic              done,              // one cycle; out and tag valid until the next start
    output logic [8*MSGB-1:0] out,
    output logic [63:0]       tag
);
  import sec_pkg::*;

  localparam int KSB  = (MSGB + 4 + 15) / 16;   // keystream blocks (PCRC included)
  localparam int NBLK = KSB + 2;                // AES blocks per job: H, J0, keystream
  localparam int CW   = $clog2(NBLK + 1);

  typedef enum logic [2:0] {S_IDLE, S_AES, S_CRC, S_GHASH, S_DONE} st_e;
  st_e st_q;

  logic              enc_q, ence_q, pcrc_q;
  logic [255:0]      key_q;
  logic [95:0]       iv_q;
  logic [8*AADB-1:0] aad_q;
  logic [5:0]        alen_q;
  logic [8*MSGB-1:0] msg_q, mask_q;
  logic [8:0]        mlen_q;
  logic [CW-1:0]     iss_q, got_q;
  logic [127:0]      h_q, y_q;
  logic [63:0]       ej0_q;     // MSB64(E(J0))
  logic [8*16*KSB-1:0] ks_q;                    // keystream bytes, byte i in [8i +: 8]
  logic [31:0]       crc_q;
  logic [4:0]        crc_i_q;                   // 16-byte block of the CRC walk
  logic [5:0]        gh_i_q;                    // GHASH block index

  // ---------------------------------------------------------------- AES
  logic         a_v, a_ov;
  logic [127:0] a_blk, a_out;
  logic [7:0]   a_id, a_oid;
  assign a_v   = st_q == S_AES && int'(iss_q) < NBLK;
  assign a_id  = 8'(iss_q);
  assign a_blk = (iss_q == '0) ? 128'h0 : {iv_q, 32'(iss_q)};   // block n >= 1: IV || n
  sec_aes256 #(.IDW(8)) u_aes (
      .clk, .rst_n, .in_valid(a_v), .in_key(key_q), .in_blk(a_blk), .in_id(a_id),
      .out_valid(a_ov), .out_blk(a_out), .out_id(a_oid)
  );

  // ---------------------------------------------------------------- ciphertext / plaintext
  logic [8*MSGB-1:0] xo;                        // msg ^ keystream, masked
  logic [8*MSGB-1:0] ct, pt;
  always_comb begin
    xo = msg_q;
    if (ence_q) xo = (msg_q ^ ks_q[8*MSGB-1:0]) & mask_q;
    ct = enc_q ? xo : msg_q;
    pt = enc_q ? msg_q : xo;
  end

  // CRC-32C of 16 plaintext bytes (only the first msg_len bytes count)
  function automatic logic [31:0] crc16(input logic [31:0] c, input logic [127:0] b, input int nb);
    logic [31:0] r;
    r = c;
    for (int i = 0; i < 16; i++) begin
      if (i < nb) begin
        r ^= {24'b0, b[8*i +: 8]};
        for (int k = 0; k < 8; k++) r = r[0] ? ((r >> 1) ^ 32'h82F63B78) : (r >> 1);
      end
    end
    return r;
  endfunction

  // C including the ECRC, byte i in [8i +: 8]
  logic [8*(MSGB+4)-1:0] cfull;
  logic [8:0]            clen;
  always_comb begin
    logic [31:0] ecrc;
    cfull = {32'b0, ct};
    clen  = mlen_q;
    ecrc  = ~crc_q;
    if (pcrc_q) begin
      for (int k = 0; k < 4; k++)
        ecrc[8*k +: 8] = ecrc[8*k +: 8] ^ ks_q[8*(int'(mlen_q) + k) +: 8];
      for (int k = 0; k < 4; k++)
        for (int i = 0; i < MSGB + 4; i++)
          if (i == int'(mlen_q) + k) cfull[8*i +: 8] = ecrc[8*k +: 8];
      clen = mlen_q + 9'd4;
    end
  end

  // GHASH input blocks: AAD blocks, C blocks, the length block (big-endian 128-bit, byte 0 first)
  logic [5:0]   n_ab, n_cb;
  logic [127:0] gx;
  assign n_ab = 6'((int'(alen_q) + 15) / 16);
  assign n_cb = 6'((int'(clen) + 15) / 16);
  always_comb begin
    int b;
    gx = '0;
    b  = 0;
    if (gh_i_q < n_ab) begin
      b = int'(gh_i_q);
      for (int k = 0; k < 16; k++)
        if (16 * b + k < int'(alen_q)) gx[127-8*k -: 8] = aad_q[8*(16*b+k) +: 8];
    end else if (gh_i_q < n_ab + n_cb) begin
      b = int'(gh_i_q - n_ab);
      for (int k = 0; k < 16; k++)
        if (16 * b + k < int'(clen)) gx[127-8*k -: 8] = cfull[8*(16*b+k) +: 8];
    end else begin
      gx = {55'b0, alen_q, 3'b0, 52'b0, clen, 3'b0};
    end
  end

  logic [127:0] crc_blk;
  always_comb begin
    crc_blk = '0;
    for (int k = 0; k < 16; k++)
      for (int i = 0; i < MSGB; i++)
        if (i == 16 * int'(crc_i_q) + k) crc_blk[8*k +: 8] = pt[8*i +: 8];
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      st_q <= S_IDLE;
      done <= 1'b0;
    end else begin
      done <= 1'b0;
      case (st_q)
        S_IDLE:  if (start) st_q <= S_AES;
        S_AES:   if (int'(got_q) == NBLK) st_q <= pcrc_q ? S_CRC : S_GHASH;
        S_CRC:   if (int'(crc_i_q) * 16 + 16 >= int'(mlen_q)) st_q <= S_GHASH;
        S_GHASH: if (gh_i_q == n_ab + n_cb) st_q <= S_DONE;
        default: begin
          st_q <= S_IDLE;
          done <= 1'b1;
        end
      endcase
    end
  end

  always_ff @(posedge clk) begin
    case (st_q)
      S_IDLE: if (start) begin
        enc_q  <= encrypt;
        ence_q <= enc_en;
        pcrc_q <= pcrc_en;
        key_q  <= key;
        iv_q   <= iv;
        aad_q  <= aad;
        alen_q <= aad_len;
        msg_q  <= msg;
        mask_q <= mask;
        mlen_q <= msg_len;
        iss_q  <= '0;
        got_q  <= '0;
        crc_q  <= 32'hFFFF_FFFF;
        crc_i_q <= '0;
        gh_i_q <= '0;
        y_q    <= '0;
      end
      S_AES: begin
        if (a_v) iss_q <= iss_q + 1'b1;
        if (a_ov) begin
          got_q <= got_q + 1'b1;
          if (a_oid == 8'd0) h_q <= a_out;
          else if (a_oid == 8'd1) ej0_q <= a_out[127:64];
          else
            for (int k = 0; k < 16; k++) ks_q[8*(16*(int'(a_oid)-2)+k) +: 8] <= a_out[127-8*k -: 8];
        end
      end
      S_CRC: begin
        crc_q   <= crc16(crc_q, crc_blk, int'(mlen_q) - 16 * int'(crc_i_q));
        crc_i_q <= crc_i_q + 1'b1;
      end
      S_GHASH: begin
        y_q    <= gf128_mul(y_q ^ gx, h_q);
        gh_i_q <= gh_i_q + 1'b1;
      end
      default: ;
    endcase
  end

  assign busy = st_q != S_IDLE;
  assign out  = xo;
  assign tag  = ej0_q ^ y_q[127:64];
endmodule
