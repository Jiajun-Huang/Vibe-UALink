// Transmit PCS, one PL (DL/PL 3.3, 3.4.2; docs/spec_notes/pcs_notes.md P1-P6).
//
// Per Flit Code Sequence from the RS (10 words of 8 64B/66B blocks, pcs_tx_flit_start on the first,
// pcs_tx_am on Start Flits): scramble the payloads (the first 20 blocks of a Start Flit bypass the
// scrambler without advancing it), transcode each 4 blocks to 257 bits, overwrite the first five 257-bit
// blocks of a Start Flit with the alignment markers (its marker byte XOR'd into lane 0, P4), and RS(544,
// 514)-encode: 5440 bits, sent as 10 PMA words of 544 bits, bit 0 first.
//
// Timing: word w of a codeword goes to the PMA (registered) when RS word w + 1 arrives; the last word
// (message tail and parity) when the next codeword's first word arrives. The encoder consumes the 514
// message bits of each RS word as they come (a 10-bit symbol gearbox: 51 or 52 symbols per word).
module pcs_tx_lane
  import rs_pkg::*;
  import pcs_pkg::*;
(
    input  logic             clk,
    input  logic             rst_n,
    input  logic             en,            // a word of this PL from the RS
    input  blk_t [7:0]       blk,
    input  logic             flit_start,
    input  logic             am,
    output logic             pma_valid,     // the cycle after en
    output logic [WB-1:0]    pma_data
);
  localparam int MB = 2 * XB;               // message bits per RS word (514)

  logic             run_q, amcw_q, have_tail_q;
  logic [3:0]       wc_q;
  logic [7:0]       mk_q;                   // marker byte of the Start Flit
  logic [57:0]      scr_q;
  logic [MSG_BITS-1:0] msg_q;
  logic [NPAR-1:0][9:0] rem_q;
  logic [9:0]       gear_q;
  logic [3:0]       gn_q;
  logic [WB-1:0]    tail_q;

  // ---------------- this word: scramble, transcode, AM overwrite
  logic [3:0]       wc;
  logic             amcw;
  logic [7:0]       mk;
  logic [57:0]      scr_n;
  blk_t [7:0]       sb;
  logic [MB-1:0]    mw;
  logic [MSG_BITS-1:0] msg_n;
  logic [AM_BITS-1:0] amv;
  always_comb begin
    logic [121:0] r;
    logic [XB-1:0] x;
    r    = '0;
    x    = '0;
    mw   = '0;
    wc   = flit_start ? 4'd0 : wc_q;
    amcw = flit_start ? am : amcw_q;
    mk   = (flit_start && am) ? blk[0].p[15:8] : mk_q;
    amv  = AM0 ^ (AM_BITS'(mk) << 24) ^ (AM_BITS'(mk) << 56);
    scr_n = scr_q;
    for (int b = 0; b < 8; b++) begin
      sb[b] = blk[b];
      if (!(amcw && 8 * int'(wc) + b < 20)) begin
        r = scr64(scr_n, blk[b].p);
        scr_n = r[121:64];
        sb[b].p = r[63:0];
      end
    end
    for (int h = 0; h < 2; h++) begin
      x = xcode(sb[4*h +: 4]);
      if (amcw && 2 * int'(wc) + h < AM_XBLKS) x = amv[XB*(2*int'(wc)+h) +: XB];
      mw[XB*h +: XB] = x;
    end
    msg_n = msg_q;
    msg_n[MB*int'(wc) +: MB] = mw;
  end

  // ---------------- encoder: symbols of this word through the LFSR
  logic [NPAR-1:0][9:0] rem_n;
  logic [9:0]       gear_n;
  logic [3:0]       gn_n;
  always_comb begin
    logic [MB+9:0] cat;
    logic [9:0] fb;
    int gn, nb, ns, lf;
    fb  = '0;
    lf  = 0;
    gn  = (wc == 4'd0) ? 0 : int'(gn_q);
    cat = ((MB + 10)'(mw) << gn) | (MB + 10)'((wc == 4'd0) ? 10'd0 : gear_q);
    nb  = gn + MB;
    ns  = nb / 10;
    rem_n = (wc == 4'd0) ? '0 : rem_q;
    for (int s = 0; s < 52; s++) begin
      if (s < ns) begin
        fb = cat[10*s +: 10] ^ rem_n[0];
        for (int k = 0; k < NPAR - 1; k++) rem_n[k] = rem_n[k+1];
        rem_n[NPAR-1] = '0;
        if (fb != '0) begin
          lf = gf_log(fb);
          for (int k = 0; k < NPAR; k++) rem_n[k] = rem_n[k] ^ GF_EXP[lf + GEN_LOG[k]];
        end
      end
    end
    gn_n   = 4'(nb - 10 * ns);
    gear_n = 10'(cat >> (10 * ns));
  end

  // the codeword's last PMA word: message bits [5139:4896] and the parity (symbol 514 + k = rem[k])
  logic [WB-1:0] tail_n;
  always_comb begin
    tail_n = '0;
    tail_n[MSG_BITS-9*WB-1:0] = msg_n[MSG_BITS-1:9*WB];
    for (int k = 0; k < NPAR; k++) tail_n[MSG_BITS-9*WB+10*k +: 10] = rem_n[k];
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      run_q       <= 1'b0;
      amcw_q      <= 1'b0;
      have_tail_q <= 1'b0;
      wc_q        <= '0;
      mk_q        <= '0;
      scr_q       <= '1;
      msg_q       <= '0;
      rem_q       <= '0;
      gear_q      <= '0;
      gn_q        <= '0;
      tail_q      <= '0;
      pma_valid   <= 1'b0;
      pma_data    <= '0;
    end else begin
      pma_valid <= 1'b0;
      if (en && (run_q || flit_start)) begin
        run_q  <= 1'b1;
        amcw_q <= amcw;
        mk_q   <= mk;
        scr_q  <= scr_n;
        msg_q  <= msg_n;
        rem_q  <= rem_n;
        gear_q <= gear_n;
        gn_q   <= gn_n;
        wc_q   <= (wc == 4'd9) ? 4'd0 : wc + 4'd1;
        if (wc == 4'd0) begin
          pma_valid <= have_tail_q;
          pma_data  <= tail_q;
        end else begin
          pma_valid <= 1'b1;
          pma_data  <= msg_n[WB*(int'(wc)-1) +: WB];
        end
        if (wc == 4'd9) begin
          tail_q      <= tail_n;
          have_tail_q <= 1'b1;
        end
      end
    end
  end

`ifndef SYNTHESIS
  // the RS starts every codeword with pcs_tx_flit_start
  a_frame: assert property (@(posedge clk) disable iff (!rst_n) en && run_q |-> flit_start == (wc_q == 4'd0));
`endif
endmodule
