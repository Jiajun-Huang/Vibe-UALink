// Formal harness: the error detectors of the UPLI credit sender and receiver (spec 2.6), with illegal traffic.
//
// fv_upli_credit only drives legal traffic, so there err must stay 0 and a detector tied to 0 would pass.
// Here the two blocks are independent and their inputs are free, including beats without a credit, beats
// before the initial release is complete, a glitching CreditInitDone and too many returned credits.
// The only constraint: the receiver's buffer owner frees only occupied buffers (local logic, not the peer).
//
// The references use only the interface wires. Proven by k-induction, per port:
//   sender:   init_complete rises once CreditInitDone was high for INIT_HOLD consecutive cycles, then stays
//             err == a beat before that, a beat without a credit, or a counter overflow was seen (sticky)
//   receiver: err == a beat was seen for a class with no unused credit released on the bus (sticky). A beat on a
//             VC without buffers is always such a beat
//             illegal beats never disturb a credit count: conservation holds for every class at all times
// A credit returned in the same cycle as a beat counts for that beat (upli_credit_chk is stricter).
// err_ev shows every one of these errors in its cycle. A return that would overflow a counter is dropped and leaves
// the count right. After the sender's own beat without a credit its count is undefined, so it is compared until then.
// Buffer counts. ANY = 0: the counts come from the table BUFS (default: POOL_BUFS, VC_BUFS and NUM_VC), and p_reset
// proves that a reset always gives the state at_reset. ANY = 1: the counts are free constants, one per port and class, and the proof
// starts in at_reset. Counts only enter the design through its reset value, so ANY = 1 covers every NUM_VC (a VC
// that is not supported has count 0), every mix of pool and VC credits, and counts that differ per port and VC.
module fv_upli_credit_err #(
    parameter int POOL_BUFS = 3,
    parameter int VC_BUFS   = 2,
    parameter int NUM_VC    = 3,
    parameter int CNT_W     = 4,
    parameter int INIT_HOLD = 3,
    parameter bit ANY       = 0,
    parameter logic [3:0][4:0][15:0] BUFS = {4{{16'(POOL_BUFS),
                                                {4{16'(VC_BUFS)}} & 64'((65'd1 << (16 * NUM_VC)) - 65'd1)}}}
) (
    input logic            clk,
    input logic            rst_n,
    // sender side
    input logic [3:0]      s_cr_vld,
    input logic [3:0]      s_cr_pool,
    input logic [3:0][1:0] s_cr_vc,
    input logic [3:0][1:0] s_cr_num,
    input logic [3:0]      s_init_done,
    input logic            s_beat_vld,
    input logic [1:0]      s_beat_port,
    input logic [1:0]      s_beat_vc,
    input logic            s_beat_pool,
    // receiver side
    input logic            r_credit_en,
    input logic            r_beat_vld,
    input logic [1:0]      r_beat_port,
    input logic [1:0]      r_beat_vc,
    input logic            r_beat_pool,
    input logic [3:0]      r_free_req,
    input logic [3:0]      r_free_pool,
    input logic [3:0][1:0] r_free_vc
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (ANY ? 1'b1 : init_q) assume (rst_n == ANY);
  logic [3:0][4:0][CNT_W-1:0] cap;         // the receiver's buffers per port and class
  logic [3:0][4:0][CNT_W-1:0] any_q;       // no initial value: free constants
  always @(posedge clk) any_q <= any_q;

  // ---------------------------------------------------------------- DUTs
  logic [3:0]                 s_complete, s_err, s_err_ev, r_err_ev;
  logic [3:0][CNT_W-1:0]      s_pool_cnt;
  logic [3:0][3:0][CNT_W-1:0] s_vc_cnt;
  upli_credit_sender #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_snd (
      .clk, .rst_n, .cr_vld(s_cr_vld), .cr_pool(s_cr_pool), .cr_vc(s_cr_vc), .cr_num(s_cr_num),
      .cr_init_done(s_init_done),
      .beat_vld(s_beat_vld), .beat_port(s_beat_port), .beat_vc(s_beat_vc), .beat_pool(s_beat_pool),
      .init_complete(s_complete), .pool_cnt(s_pool_cnt), .vc_cnt(s_vc_cnt), .err(s_err), .err_ev(s_err_ev)
  );

  logic [3:0]                 r_free_vld, r_cr_vld, r_cr_pool, r_init_done, r_err;
  logic [3:0][1:0]            r_cr_vc, r_cr_num;
  logic [3:0][4:0][CNT_W-1:0] r_pend, r_grant;
  upli_credit_receiver #(.POOL_BUFS(POOL_BUFS), .VC_BUFS(VC_BUFS), .NUM_VC(NUM_VC), .CNT_W(CNT_W), .BUFS(BUFS)) u_rcv (
      .clk, .rst_n, .credit_en(r_credit_en),
      .beat_vld(r_beat_vld), .beat_port(r_beat_port), .beat_vc(r_beat_vc), .beat_pool(r_beat_pool),
      .free_vld(r_free_vld), .free_pool(r_free_pool), .free_vc(r_free_vc),
      .cr_vld(r_cr_vld), .cr_pool(r_cr_pool), .cr_vc(r_cr_vc), .cr_num(r_cr_num), .cr_init_done(r_init_done),
      .err(r_err), .err_ev(r_err_ev), .dbg_pend(r_pend), .dbg_grant(r_grant)
  );

  // ---------------------------------------------------------------- references, one per port
  logic [3:0]      sx_err_q, rx_err_q;                  // reference errors
  logic [3:0]      sx_early, sx_nocred, sx_ovf, rx_bad; // why, this cycle

  for (genvar p = 0; p < 4; p++) begin : g_p
    // sender: initial release complete after INIT_HOLD consecutive CreditInitDone cycles
    logic [7:0] run_q;
    logic       done_q;
    always @(*) if (!init_q && rst_n) h_run : assert (done_q || (run_q == 8'(u_snd.hold_q[p]) && run_q < 8'(INIT_HOLD)));
    logic       s_use, r_use;
    logic [2:0] s_cls, r_cls;
    assign s_use = s_beat_vld && s_beat_port == 2'(p);
    assign s_cls = s_beat_pool ? 3'd4 : {1'b0, s_beat_vc};
    assign r_use = r_beat_vld && r_beat_port == 2'(p);
    assign r_cls = r_beat_pool ? 3'd4 : {1'b0, r_beat_vc};
    assign sx_early[p] = s_use && !done_q;

    logic [4:0] s_c_nocred, s_c_ovf, r_c_bad, r_c_occ;
    logic [4:0] s_c_lost;                // a beat without a credit was sent on the class
    assign sx_nocred[p]  = |s_c_nocred;
    assign sx_ovf[p]     = |s_c_ovf;
    assign rx_bad[p]     = |r_c_bad;
    assign r_free_vld[p] = r_free_req[p] && r_c_occ[r_free_pool[p] ? 3'd4 : {1'b0, r_free_vc[p]}];

    always @(posedge clk) begin
      if (!rst_n) begin
        run_q       <= '0;
        done_q      <= 1'b0;
        sx_err_q[p] <= 1'b0;
        rx_err_q[p] <= 1'b0;
      end else begin
        run_q <= !s_init_done[p] ? 8'd0 : ((run_q == 8'hFF) ? run_q : run_q + 8'd1);
        if (s_init_done[p] && run_q >= 8'(INIT_HOLD - 1)) done_q <= 1'b1;
        if (sx_early[p] || sx_nocred[p] || sx_ovf[p]) sx_err_q[p] <= 1'b1;
        if (rx_bad[p]) rx_err_q[p] <= 1'b1;
      end
    end

    for (genvar c = 0; c < 5; c++) begin : g_c
      assign cap[p][c] = ANY ? any_q[p][c] : CNT_W'(BUFS[p][c]);
      // credits the sender holds, counted from the wires; wide enough to see an overflow
      logic [9:0] s_cnt_q, s_avail;
      assign s_avail = s_cnt_q + ((s_cr_vld[p] && (c == 4 ? s_cr_pool[p] : (!s_cr_pool[p] && s_cr_vc[p] == 2'(c))))
                                  ? 10'(s_cr_num[p]) + 10'd1 : 10'd0);
      assign s_c_nocred[c] = s_use && s_cls == 3'(c) && s_avail == 10'd0;
      assign s_c_ovf[c]    = s_avail >= 10'(1 << CNT_W);

      // credits the receiver has released on the bus and that no beat has used yet; occupied buffers
      logic [9:0] r_cnt_q, r_avail, r_occ_q;
      logic       r_take, r_freed;
      assign r_avail = r_cnt_q + ((r_cr_vld[p] && (c == 4 ? r_cr_pool[p] : (!r_cr_pool[p] && r_cr_vc[p] == 2'(c))))
                                  ? 10'(r_cr_num[p]) + 10'd1 : 10'd0);
      assign r_take     = r_use && r_cls == 3'(c) && r_avail != 10'd0;
      assign r_c_bad[c] = r_use && r_cls == 3'(c) && r_avail == 10'd0;
      assign r_c_occ[c] = r_occ_q != 10'd0;
      assign r_freed    = r_free_vld[p] && (c == 4 ? r_free_pool[p] : (!r_free_pool[p] && r_free_vc[p] == 2'(c)));

      always @(posedge clk) s_c_lost[c] <= rst_n && (s_c_lost[c] || s_c_nocred[c]);
      always @(posedge clk) begin
        if (!rst_n) begin
          s_cnt_q <= '0;
          r_cnt_q <= '0;
          r_occ_q <= '0;
        end else begin
          s_cnt_q <= (s_c_ovf[c] ? s_cnt_q : s_avail) - 10'(s_use && s_cls == 3'(c));     // excess return dropped
          r_cnt_q <= r_avail - 10'(r_take);
          r_occ_q <= r_occ_q + 10'(r_take) - 10'(r_freed);
        end
      end

      // helper invariants: the design's counters equal the wire-level references
      always @(*) begin
        if (!init_q && rst_n) begin
          p_snd_cnt : assert (s_c_lost[c] || 10'(c == 4 ? s_pool_cnt[p] : s_vc_cnt[p][c % 4]) == s_cnt_q);
          p_rcv_grant : assert (10'(r_grant[p][c]) == r_avail);
          p_rcv_conserve : assert (12'(r_avail) + 12'(r_pend[p][c]) + 12'(r_occ_q) == 12'(cap[p][c]));
          p_rcv_no_bufs : assert (!(r_use && r_cls == 3'(c) && cap[p][c] == '0) || rx_bad[p]);

        end
      end
    end

    always @(*) begin
      if (!init_q && rst_n) begin
        p_snd_init : assert (s_complete[p] == done_q);
        h_rr : assert (u_rcv.rr_q[p] < 3'd5);
        p_snd_err : assert (s_c_lost != '0 ? s_err[p] : s_err[p] == sx_err_q[p]);
        p_rcv_err : assert (r_err[p] == rx_err_q[p]);
        p_rcv_ev : assert (r_err_ev[p] == rx_bad[p]);
        p_snd_ev : assert (s_c_lost != '0 || s_err_ev[p] == (sx_early[p] || sx_nocred[p] || sx_ovf[p]));
        h_lost : assert (s_c_lost == '0 || sx_err_q[p]);
      end
    end
  end

  // ---------------------------------------------------------------- the state after a reset
  logic [3:0] ref_zero;
  for (genvar p = 0; p < 4; p++) begin : g_z
    logic [4:0] z;
    for (genvar c = 0; c < 5; c++) begin : g_zc
      assign z[c] = g_p[p].g_c[c].s_cnt_q == '0 && g_p[p].g_c[c].r_cnt_q == '0 && g_p[p].g_c[c].r_occ_q == '0;
    end
    assign ref_zero[p] = &z && g_p[p].run_q == '0 && !g_p[p].done_q && g_p[p].s_c_lost == '0;
  end
  logic at_reset, was_rst_q;
  assign at_reset = u_rcv.pend_q == cap && u_rcv.grant_q == '0 && u_rcv.rr_q == '0 && r_err == '0
                    && r_cr_vld == '0 && r_cr_pool == '0 && r_cr_vc == '0 && r_cr_num == '0 && r_init_done == '0
                    && u_snd.cnt_q == '0 && u_snd.hold_q == '0 && s_complete == '0 && s_err == '0
                    && ref_zero == '1 && sx_err_q == '0 && rx_err_q == '0;
  always @(posedge clk) was_rst_q <= !rst_n;
  always @(*) begin
    if (ANY && init_q) assume (at_reset);
    if (!ANY && !init_q && was_rst_q) p_reset : assert (at_reset);
  end

  // ---------------------------------------------------------------- each cause is reachable on its own
  for (genvar c = 0; c < 5; c++) begin : g_cov
    localparam int P = c % 4;
    localparam bit NONE = BUFS[P][c] == 0;
    always @(*) begin
      if (!init_q && rst_n) begin
        c_snd_cls : cover (sx_err_q == '0 && sx_nocred[P] && !sx_early[P] && g_p[P].s_cls == 3'(c));
        c_rcv_cls : cover (rx_err_q == '0 && rx_bad[P] && r_init_done[P] && g_p[P].r_cls == 3'(c));
      end
    end
    if (ANY || NONE) begin : g_none
      always @(*) if (!init_q && rst_n) c_rcv_none : cover (rx_err_q == '0 && rx_bad[P] && r_init_done[P]
                                                            && g_p[P].r_cls == 3'(c) && cap[P][c] == '0);
    end
  end
  always @(*) begin
    if (!init_q && rst_n) begin
      c_early : cover (sx_err_q == 4'b0 && sx_early[0] && !sx_nocred[0] && !sx_ovf[0]);
      c_nocred : cover (sx_err_q == 4'b0 && sx_nocred[1] && !sx_early[1]);
      c_ovf : cover (sx_err_q == 4'b0 && sx_ovf[2]);
      c_rcv_bad : cover (rx_err_q == 4'b0 && rx_bad[3] && r_init_done[3]);
      c_one_port : cover (s_err == 4'b0010 && r_err == 4'b1000);  // an error stays on its own port
    end
  end
endmodule
