// DL transmit data path, one DL port: streams 640-byte DL flits as ten 64-byte beats to the PL.
//
// When the PL asks for the first beat of a flit (pop && pop_first), dl_llr decides the source
// (NOP / the built flit from dl_pack / a replay-buffer entry) and the flit header. Beats of a new
// payload flit are copied into the replay buffer as they go out, so a replay re-sends identical
// payload bytes. Beat k = flit bytes 64k..64k+63, byte 64k in beat[511:504] (DL App. B). The flit
// header (bytes 624..626) and CRC (bytes 636..639) are written into beat 9 on the way out
// (dl_notes D1); stored flits keep them zero. A flit in progress is always finished, also across a
// flush: the PL only stops asking for beats at a flit boundary (App. B.2), and dl_pack keeps a built flit
// that is going out (stage_busy).
module dl_tx
  import ualink_pkg::*;
#(
    parameter int DEPTH = 16,
    localparam int AW   = $clog2(DEPTH)
) (
    input  logic                    clk,
    input  logic                    rst_n,
    input  logic                    flush,
    input  logic                    pop,
    input  logic                    pop_first,
    output logic [511:0]            beat,
    output logic                    dec,          // first beat: dl_llr decides now
    input  logic [1:0]              dec_src,
    input  logic [AW-1:0]           dec_idx,
    input  logic [23:0]             dec_hdr,
    input  logic                    stage_valid,
    input  logic [4:0][31:0][31:0]  stage_sec,
    input  logic [4:0][7:0]         stage_sh,
    output logic                    stage_take,
    output logic                    stage_busy,   // a built flit is going out: the stage must hold it
    input  logic                    crc_inv,      // error containment: invert this flit's CRC (2.7.4.2)
    output logic                    flit_end,     // last beat of a flit goes out
    output logic                    err           // pop without a flit start where one was due
);
  localparam int SRC_NEW = 1, SRC_RPY = 2;    // 0 = NOP flit (all-zero payload)

  // ------------------------------------------------------------------ built flit -> 640 bytes
  logic [7:0] fb [DL_FLIT_BYTES];
  for (genvar sg = 0; sg < DL_SEGS; sg++) begin : g_seg
    for (genvar j = 0; j < DL_SEG_SECT[sg]; j++) begin : g_sec
      for (genvar y = 0; y < 4; y++) begin : g_byte
        assign fb[DL_SB_POS[4*(DL_SEG_BASE[sg]+j)+y]] = stage_sec[sg][j][8*y +: 8];
      end
    end
    assign fb[DL_SH_POS[sg]] = stage_sh[sg];
  end
  for (genvar i = 0; i < 3; i++) begin : g_fh
    assign fb[DL_FH_POS[i]] = 8'h00;
  end
  for (genvar i = 0; i < 4; i++) begin : g_crc
    assign fb[DL_CRC_POS[i]] = 8'h00;
  end

  // ------------------------------------------------------------------ beat source
  logic [511:0]  mem [DEPTH*DL_BEATS];
  logic [1:0]    src_q, src;
  logic [AW-1:0] idx_q, idx;
  logic [23:0]   hdr_q, hdr;
  logic [3:0]    b_q, b;
  logic          in_q;
  logic [31:0]   crc_q, crc_in, crc_out;
  logic [511:0]  raw, stage_beat;

  assign dec = pop && pop_first;
  assign src = dec ? dec_src : src_q;
  assign idx = dec ? dec_idx : idx_q;
  assign hdr = dec ? dec_hdr : hdr_q;
  assign b   = dec ? 4'd0 : b_q;

  always_comb begin
    for (int i = 0; i < 64; i++) stage_beat[511-8*i -: 8] = fb[64*int'(b) + i];
    case (src)
      2'(SRC_NEW): raw = stage_beat;
      2'(SRC_RPY): raw = mem[int'(idx)*DL_BEATS + int'(b)];
      default:     raw = '0;
    endcase
    beat = raw;
    crc_in = (b == 4'd0) ? 32'hFFFF_FFFF : crc_q;
    crc_out = '0;
    if (b == 4'd9) begin
      // beat 9 = bytes 576..639: FH0..2 at bytes 48..50, CRC0..3 at bytes 60..63
      beat[511-8*(DL_FH_POS[0]-576) -: 8] = hdr[7:0];
      beat[511-8*(DL_FH_POS[1]-576) -: 8] = hdr[15:8];
      beat[511-8*(DL_FH_POS[2]-576) -: 8] = hdr[23:16];
      crc_out = ~dl_crc_upd(crc_in, beat) ^ {32{crc_inv}};
      for (int i = 0; i < 4; i++) beat[511-8*(DL_CRC_POS[i]-576) -: 8] = crc_out[8*i +: 8];
    end
  end

  assign stage_take = pop && b == 4'd9 && src == 2'(SRC_NEW);
  assign stage_busy = in_q && src_q == 2'(SRC_NEW);
  assign flit_end   = pop && b == 4'd9;
  assign err        = pop && !pop_first && !in_q;

  always_ff @(posedge clk) begin
    if (pop && src == 2'(SRC_NEW)) mem[int'(idx)*DL_BEATS + int'(b)] <= raw;
    if (!rst_n || (flush && !in_q && !pop)) begin
      in_q  <= 1'b0;
      src_q <= '0;
      idx_q <= '0;
      hdr_q <= '0;
      b_q   <= '0;
      crc_q <= '0;
    end else if (pop) begin
      src_q <= src;
      idx_q <= idx;
      hdr_q <= hdr;
      b_q   <= (b == 4'd9) ? 4'd0 : b + 4'd1;
      in_q  <= b != 4'd9;
      crc_q <= dl_crc_upd(crc_in, raw);
    end
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n && !flush) begin
      a_first_at_boundary : assert (!(pop && pop_first && in_q));
      a_new_has_stage : assert (!(pop && src == 2'(SRC_NEW)) || stage_valid);
    end
  end
`endif
endmodule
