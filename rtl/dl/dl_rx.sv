// DL receive front end, one DL port (DL App. B.4, 2.6.6.2).
//
// Collects the ten beats of each DL flit (rx_valid in this port's TDM slot, rx_flit_start on beat 0)
// into one of two flit buffers and runs the CRC with the CRC field zeroed. The flit is judged in the
// port's next slot, where rx_data_err for it is sampled (dl_notes D10): good = CRC match and no FEC
// error. A "bad flit" link event counts as a flit with a bad CRC. A local fault drops a flit in
// progress, and every FLIT_SLOTS slots of local fault count as one bad flit (dl_notes D15), so a long
// fault takes the replay logic to Rx_ambiguous instead of letting 3-bit sequence numbers alias.
// Judged flits go into a small event queue for dl_llr; ev_buf says which buffer holds the flit so
// dl_unpack can read it (rd_sel / rd_beats).
module dl_rx
  import ualink_pkg::*;
#(
    parameter int FLIT_SLOTS = 10        // TDM slots per flit time
) (
    input  logic                  clk,
    input  logic                  rst_n,
    input  logic                  slot,          // this port's TDM slot
    input  logic                  rx_valid,
    input  logic                  rx_flit_start,
    input  logic [511:0]          rx_data,
    input  logic                  rx_data_err,
    input  logic [3:0]            rx_link_event,
    // judged flits -> dl_llr
    output logic                  ev_valid,
    input  logic                  ev_rdy,
    output logic                  ev_bad,
    output logic [23:0]           ev_hdr,
    output logic                  ev_buf,
    // flit buffer read port for dl_unpack
    input  logic                  rd_sel,
    output logic [9:0][511:0]     rd_beats,
    // link events for dl_link (pulses / level)
    output logic                  le_flit,       // a DL flit was judged (good or bad), or a bad-flit event
    output logic                  le_good,
    output logic                  le_idle,       // Idle control flit
    output logic                  le_rf,         // Remote Fault control flit
    output logic                  le_lf,         // local fault (level)
    output logic                  le_ctrl,       // any control flit
    output logic                  err_frame      // flit_start missing / early
);
  localparam logic [3:0] EV_NOP = 4'h0, EV_IDLE = 4'h1, EV_RF = 4'h2, EV_BAD = 4'hE, EV_LF = 4'hF;

  logic [1:0][9:0][511:0] buf_q;
  logic                   w_q;
  logic [3:0]             b_q;
  logic                   in_q;
  logic [31:0]            crc_q;
  logic                   judge_q, judge_ok_q, judge_buf_q;
  logic [23:0]            judge_hdr_q;
  logic [3:0]             lfc_q;         // slots into the current local-fault flit time

  assign rd_beats = buf_q[rd_sel];
  // local fault: lf_slot in this port's slots; le_lf holds it between them, so dl_link sees a level
  // (with NP > 1 its fault-delay count would otherwise restart every cycle)
  logic lf_slot, lf_q;
  assign lf_slot  = slot && rx_link_event == EV_LF;
  assign le_lf    = slot ? lf_slot : lf_q;
  assign le_idle  = slot && rx_link_event == EV_IDLE;
  assign le_rf    = slot && rx_link_event == EV_RF;
  assign le_ctrl  = slot && rx_link_event != EV_NOP && rx_link_event != EV_BAD && rx_link_event != EV_LF;

  // ------------------------------------------------------------------ beat assembly
  logic         beat, first, done, ok, judge, badev;
  logic [511:0] zb;
  logic [31:0]  crc_n, got;
  logic [23:0]  hdr;
  logic [3:0]   b;

  assign beat  = slot && rx_valid && !lf_slot;
  assign first = beat && rx_flit_start;
  assign b     = first ? 4'd0 : b_q;
  assign done  = beat && (in_q || first) && b == 4'd9;
  assign judge = slot && judge_q;
  assign badev = slot && rx_link_event == EV_BAD;

  always_comb begin
    zb = rx_data;
    got = '0;
    hdr = '0;
    for (int i = 0; i < 4; i++) begin
      got[8*i +: 8] = rx_data[511-8*(DL_CRC_POS[i]-576) -: 8];
      zb[511-8*(DL_CRC_POS[i]-576) -: 8] = 8'h00;
    end
    for (int i = 0; i < 3; i++) hdr[8*i +: 8] = rx_data[511-8*(DL_FH_POS[i]-576) -: 8];
    crc_n = dl_crc_upd(b == 4'd0 ? 32'hFFFF_FFFF : crc_q, b == 4'd9 ? zb : rx_data);
    ok = ~crc_n == got;
  end

  assign err_frame = (beat && !rx_flit_start && !in_q) || (first && in_q);

  // ------------------------------------------------------------------ event queue
  logic             push_a, push_b;
  logic [25:0]      d_a, d_b;            // {buf, bad, hdr}
  logic [2:0]       q_cnt, q_space;
  logic [0:0][25:0] q_out;
  logic             q_ovf;

  assign push_a  = judge;                               // the DL flit judged in this slot
  assign d_a     = {judge_buf_q, !(judge_ok_q && !rx_data_err), judge_hdr_q};
  assign push_b  = badev || (lf_slot && lfc_q == 4'd0);   // a bad flit from the PL, or a local-fault flit time
  assign d_b     = {w_q, 1'b1, 24'h0};
  assign le_flit = push_a || badev;
  assign le_good = push_a && judge_ok_q && !rx_data_err;

  ualink_mfifo #(.W(26), .DEPTH(4), .NIN(2), .NOUT(1)) u_evq (
      .clk, .rst_n,
      .in_valid({push_b, push_a}), .in_data({d_b, d_a}),
      .space(q_space), .overflow(q_ovf),
      .out_data(q_out), .count(q_cnt), .pop(ev_valid && ev_rdy)
  );
  assign ev_valid = q_cnt != '0;
  assign {ev_buf, ev_bad, ev_hdr} = q_out[0];

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      w_q         <= 1'b0;
      b_q         <= '0;
      in_q        <= 1'b0;
      crc_q       <= '0;
      judge_q     <= 1'b0;
      judge_ok_q  <= 1'b0;
      judge_buf_q <= 1'b0;
      judge_hdr_q <= '0;
      lfc_q       <= '0;
      lf_q        <= 1'b0;
    end else begin
      if (slot) lf_q <= lf_slot;
      if (lf_slot) begin
        in_q  <= 1'b0;                                  // local fault: drop the flit in progress
        lfc_q <= (int'(lfc_q) == FLIT_SLOTS - 1) ? 4'd0 : lfc_q + 4'd1;
      end else if (slot) begin
        lfc_q <= '0;
      end
      if (beat && (in_q || first)) begin
        buf_q[w_q][b] <= rx_data;
        crc_q <= crc_n;
        b_q   <= b + 4'd1;
        in_q  <= !done;
      end
      if (judge) judge_q <= 1'b0;
      if (done) begin
        judge_q     <= 1'b1;
        judge_ok_q  <= ok;
        judge_buf_q <= w_q;
        judge_hdr_q <= hdr;
        w_q         <= !w_q;
      end
    end
  end

  logic unused;
  assign unused = ^q_space;

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      a_queue_room : assert (!q_ovf);
    end
  end
`endif
endmodule
