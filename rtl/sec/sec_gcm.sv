// AES-256-GCM over UALink transactions (CS 8.5.7.9, 8.5.13; NIST SP 800-38D), 64-bit tag.
//
// Multi-flight pipelined engine (NFLIGHT slots in an in-order ring):
//   - Each slot issues only the exact AES blocks its transaction needs: H = E(0), E(J0) = E(IV || 1), and
//     ceil((msg_len + (pcrc_en ? 4 : 0)) / 16) keystream blocks when encryption or PCRC is enabled.
//   - One shared 15-stage pipelined sec_aes256 accepts 1 block/cycle from the oldest slot still in GS_AES,
//     overlapping AES block issue of newer slots with the AES pipeline latency and CRC/GHASH of older slots.
//   - Slots in GS_CRC and GS_GHASH advance in parallel every cycle and retire strictly in order when
//     done && out_ready.
// With NFLIGHT = 1 and out_ready = 1, busy / done / out / tag are backwards-compatible with single-flight use.
module sec_gcm #(
    parameter int AADB    = 32,
    parameter int MSGB    = 296,
    parameter int NFLIGHT = 1
) (
    input  logic              clk,
    input  logic              rst_n,
    input  logic              start,             // accepted when in_ready (!busy)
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
    input  logic              out_ready,         // retire completed head slot when done
    output logic              in_ready,          // ring has space for a new job
    output logic              active,            // at least one job is in flight
    output logic              busy,              // !in_ready
    output logic              done,              // head slot is ready to retire; out and tag valid
    output logic [8*MSGB-1:0] out,
    output logic [63:0]       tag
);
  import sec_pkg::*;

  localparam int KSB      = (MSGB + 4 + 15) / 16;   // max keystream blocks (PCRC included)
  localparam int NBLK_MAX = KSB + 2;                // max AES blocks per job: H, J0, keystream
  localparam int CW       = $clog2(NBLK_MAX + 1);
  localparam int SLOT_W   = (NFLIGHT > 1) ? $clog2(NFLIGHT) : 1;
  localparam int CNT_W    = $clog2(NFLIGHT + 1);

  typedef enum logic [2:0] {GS_EMPTY, GS_AES, GS_CRC, GS_GHASH, GS_DONE} gst_e;

  typedef struct packed {
    gst_e                st;
    logic                enc;
    logic                ence;
    logic                pcrc;
    logic [255:0]        key;
    logic [95:0]         iv;
    logic [8*AADB-1:0]   aad;
    logic [5:0]          alen;
    logic [8*MSGB-1:0]   msg;
    logic [8*MSGB-1:0]   mask;
    logic [8:0]          mlen;
    logic [CW-1:0]       nblk;
    logic [CW-1:0]       iss_q;
    logic [CW-1:0]       got_q;
    logic [127:0]        h_q;
    logic [63:0]         ej0_q;
    logic [8*16*KSB-1:0] ks_q;
    logic [31:0]         crc_q;
    logic [4:0]          crc_i_q;
    logic [5:0]          gh_i_q;
    logic [127:0]        y_q;
  } slot_t;

  slot_t             slot_q [NFLIGHT];
  logic [SLOT_W-1:0] wr_q, rd_q;
  logic [CNT_W-1:0]  cnt_q;

  function automatic logic [SLOT_W-1:0] ptr_inc(input logic [SLOT_W-1:0] p);
    if (NFLIGHT == 1) return '0;
    else return (int'(p) == NFLIGHT - 1) ? '0 : (p + SLOT_W'(1));
  endfunction

  function automatic logic [CW-1:0] calc_nblk(input logic [8:0] ml, input logic ee, input logic pe);
    int kb;
    kb = (ee || pe) ? ((int'(ml) + (pe ? 4 : 0) + 15) / 16) : 0;
    return CW'(2 + kb);
  endfunction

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

  // ---------------------------------------------------------------- shared AES-256 pipeline
  logic                a_v, a_ov;
  logic [255:0]        a_key;
  logic [127:0]        a_blk, a_out;
  logic [SLOT_W+7:0]   a_id, a_oid;
  logic [SLOT_W-1:0]   a_iss_slot, a_oid_slot;
  logic [7:0]          a_oid_blk;

  always_comb begin
    int idx;
    a_v        = 1'b0;
    a_key      = '0;
    a_blk      = '0;
    a_id       = '0;
    a_iss_slot = '0;
    for (int off = 0; off < NFLIGHT; off++) begin
      idx = (NFLIGHT == 1) ? 0 : (int'(rd_q) + off);
      if (NFLIGHT > 1 && idx >= NFLIGHT) idx = idx - NFLIGHT;
      if (!a_v && slot_q[idx].st == GS_AES && slot_q[idx].iss_q < slot_q[idx].nblk) begin
        a_v        = 1'b1;
        a_iss_slot = SLOT_W'(idx);
        a_key      = slot_q[idx].key;
        a_blk      = (slot_q[idx].iss_q == '0) ? 128'h0
                                               : {slot_q[idx].iv, 32'(slot_q[idx].iss_q)};
        a_id       = {SLOT_W'(idx), 8'(slot_q[idx].iss_q)};
      end
    end
  end

  sec_aes256 #(.IDW(SLOT_W + 8)) u_aes (
      .clk, .rst_n, .in_valid(a_v), .in_key(a_key), .in_blk(a_blk), .in_id(a_id),
      .out_valid(a_ov), .out_blk(a_out), .out_id(a_oid)
  );
  assign {a_oid_slot, a_oid_blk} = a_oid;

  // ---------------------------------------------------------------- per-slot datapaths (parallel CRC / GHASH)
  logic [8*MSGB-1:0]     xo_s    [NFLIGHT];
  logic [5:0]            n_ab_s  [NFLIGHT];
  logic [5:0]            n_cb_s  [NFLIGHT];
  logic [127:0]          gx_s    [NFLIGHT];
  logic [127:0]          crc_b_s [NFLIGHT];

  for (genvar s = 0; s < NFLIGHT; s++) begin : g_slot
    logic [8*MSGB-1:0]     ct, pt;
    logic [8*(MSGB+4)-1:0] cfull;
    logic [8:0]            clen;

    always_comb begin
      xo_s[s] = slot_q[s].msg;
      if (slot_q[s].ence) xo_s[s] = (slot_q[s].msg ^ slot_q[s].ks_q[8*MSGB-1:0]) & slot_q[s].mask;
      ct = slot_q[s].enc ? xo_s[s] : slot_q[s].msg;
      pt = slot_q[s].enc ? slot_q[s].msg : xo_s[s];
    end

    always_comb begin
      logic [31:0] ecrc;
      cfull = {32'b0, ct};
      clen  = slot_q[s].mlen;
      ecrc  = ~slot_q[s].crc_q;
      if (slot_q[s].pcrc) begin
        for (int k = 0; k < 4; k++)
          ecrc[8*k +: 8] = ecrc[8*k +: 8] ^ slot_q[s].ks_q[8*(int'(slot_q[s].mlen) + k) +: 8];
        for (int k = 0; k < 4; k++)
          for (int i = 0; i < MSGB + 4; i++)
            if (i == int'(slot_q[s].mlen) + k) cfull[8*i +: 8] = ecrc[8*k +: 8];
        clen = slot_q[s].mlen + 9'd4;
      end
    end

    assign n_ab_s[s] = 6'((int'(slot_q[s].alen) + 15) / 16);
    assign n_cb_s[s] = 6'((int'(clen) + 15) / 16);

    always_comb begin
      int b;
      gx_s[s] = '0;
      b       = 0;
      if (slot_q[s].gh_i_q < n_ab_s[s]) begin
        b = int'(slot_q[s].gh_i_q);
        for (int k = 0; k < 16; k++)
          if (16 * b + k < int'(slot_q[s].alen)) gx_s[s][127-8*k -: 8] = slot_q[s].aad[8*(16*b+k) +: 8];
      end else if (slot_q[s].gh_i_q < n_ab_s[s] + n_cb_s[s]) begin
        b = int'(slot_q[s].gh_i_q - n_ab_s[s]);
        for (int k = 0; k < 16; k++)
          if (16 * b + k < int'(clen)) gx_s[s][127-8*k -: 8] = cfull[8*(16*b+k) +: 8];
      end else begin
        gx_s[s] = {55'b0, slot_q[s].alen, 3'b0, 52'b0, clen, 3'b0};
      end
    end

    always_comb begin
      crc_b_s[s] = '0;
      for (int k = 0; k < 16; k++)
        for (int i = 0; i < MSGB; i++)
          if (i == 16 * int'(slot_q[s].crc_i_q) + k) crc_b_s[s][8*k +: 8] = pt[8*i +: 8];
    end
  end

  // ---------------------------------------------------------------- ring control & slot state transitions
  logic push, pop;
  assign in_ready = int'(cnt_q) < NFLIGHT;
  assign busy     = !in_ready;
  assign active   = cnt_q != '0;
  assign push     = start && in_ready;

  always_comb begin
    done = 1'b0;
    out  = '0;
    tag  = '0;
    for (int s = 0; s < NFLIGHT; s++) begin
      if ((NFLIGHT == 1) || (rd_q == SLOT_W'(s))) begin
        done = (slot_q[s].st == GS_DONE);
        out  = xo_s[s];
        tag  = slot_q[s].ej0_q ^ slot_q[s].y_q[127:64];
      end
    end
  end
  assign pop = done && out_ready;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      wr_q  <= '0;
      rd_q  <= '0;
      cnt_q <= '0;
      for (int s = 0; s < NFLIGHT; s++) slot_q[s].st <= GS_EMPTY;
    end else begin
      if (push) wr_q <= ptr_inc(wr_q);
      if (pop)  rd_q <= ptr_inc(rd_q);
      case ({push, pop})
        2'b10:   cnt_q <= cnt_q + CNT_W'(1);
        2'b01:   cnt_q <= cnt_q - CNT_W'(1);
        default: ;
      endcase

      for (int s = 0; s < NFLIGHT; s++) begin
        if (push && ((NFLIGHT == 1) || (wr_q == SLOT_W'(s)))) begin
          slot_q[s].st      <= GS_AES;
          slot_q[s].enc     <= encrypt;
          slot_q[s].ence    <= enc_en;
          slot_q[s].pcrc    <= pcrc_en;
          slot_q[s].key     <= key;
          slot_q[s].iv      <= iv;
          slot_q[s].aad     <= aad;
          slot_q[s].alen    <= aad_len;
          slot_q[s].msg     <= msg;
          slot_q[s].mask    <= mask;
          slot_q[s].mlen    <= msg_len;
          slot_q[s].nblk    <= calc_nblk(msg_len, enc_en, pcrc_en);
          slot_q[s].iss_q   <= '0;
          slot_q[s].got_q   <= '0;
          slot_q[s].crc_q   <= 32'hFFFF_FFFF;
          slot_q[s].crc_i_q <= '0;
          slot_q[s].gh_i_q  <= '0;
          slot_q[s].y_q     <= '0;
        end else begin
          case (slot_q[s].st)
            GS_AES: begin
              if (a_v && ((NFLIGHT == 1) || (a_iss_slot == SLOT_W'(s))))
                slot_q[s].iss_q <= slot_q[s].iss_q + CW'(1);
              if (a_ov && ((NFLIGHT == 1) || (a_oid_slot == SLOT_W'(s)))) begin
                slot_q[s].got_q <= slot_q[s].got_q + CW'(1);
                if (a_oid_blk == 8'd0) slot_q[s].h_q <= a_out;
                else if (a_oid_blk == 8'd1) slot_q[s].ej0_q <= a_out[127:64];
                else
                  for (int k = 0; k < 16; k++)
                    slot_q[s].ks_q[8*(16*(int'(a_oid_blk)-2)+k) +: 8] <= a_out[127-8*k -: 8];
                if (slot_q[s].got_q + CW'(1) == slot_q[s].nblk)
                  slot_q[s].st <= slot_q[s].pcrc ? GS_CRC : GS_GHASH;
              end
            end
            GS_CRC: begin
              slot_q[s].crc_q   <= crc16(slot_q[s].crc_q, crc_b_s[s],
                                         int'(slot_q[s].mlen) - 16 * int'(slot_q[s].crc_i_q));
              slot_q[s].crc_i_q <= slot_q[s].crc_i_q + 5'd1;
              if (int'(slot_q[s].crc_i_q) * 16 + 16 >= int'(slot_q[s].mlen))
                slot_q[s].st <= GS_GHASH;
            end
            GS_GHASH: begin
              slot_q[s].y_q    <= gf128_mul(slot_q[s].y_q ^ gx_s[s], slot_q[s].h_q);
              slot_q[s].gh_i_q <= slot_q[s].gh_i_q + 6'd1;
              if (slot_q[s].gh_i_q == n_ab_s[s] + n_cb_s[s])
                slot_q[s].st <= GS_DONE;
            end
            GS_DONE: begin
              if (pop && ((NFLIGHT == 1) || (rd_q == SLOT_W'(s))))
                slot_q[s].st <= GS_EMPTY;
            end
            default: ;
          endcase
        end
      end
    end
  end
endmodule
