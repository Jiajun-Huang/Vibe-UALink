// Protocol checker: UPLI credit flow control on one channel (spec 2.6, 2.7.8, 4.3).
//
// Watches the credit-return bus (receiver -> sender) and the beats (sender -> receiver),
// and keeps its own shadow credit count per port and class (0..3 = VC, 4 = pool).
// INIT_HOLD is the minimum number of CreditInitDone cycles before a beat; the
// spec requires the sender to see it for "more than 1" cycle.
module upli_credit_chk #(
    parameter int CNT_W     = 10,
    parameter int INIT_HOLD = 2
) (
    input logic            clk,
    input logic            rst_n,
    input logic            credit_en,   // receiver side may return credits
    input logic            beat_en,     // interface fully connected
    input logic [3:0]      cr_vld,
    input logic [3:0]      cr_pool,
    input logic [3:0][1:0] cr_vc,
    input logic [3:0][1:0] cr_num,
    input logic [3:0]      cr_init_done,
    input logic            beat_vld,
    input logic [1:0]      beat_port,
    input logic [1:0]      beat_vc,
    input logic            beat_pool,
    // shadow state, so a formal harness can relate it to the design (induction strengthening)
    output logic [3:0][4:0][CNT_W-1:0] shadow_cnt,
    output logic [3:0][7:0]            shadow_hold
);
  logic [3:0][4:0][CNT_W-1:0] cnt_q;
  logic [3:0][4:0][CNT_W:0]   sum;
  logic [3:0][4:0]            add;
  logic [3:0][4:0]            sub;
  logic [3:0][7:0]            hold_q;  // saturating count of CreditInitDone cycles
  logic [3:0]                 done_q;

  assign shadow_cnt  = cnt_q;
  assign shadow_hold = hold_q;

  always_comb begin
    for (int p = 0; p < 4; p++) begin
      for (int c = 0; c < 5; c++) begin
        add[p][c] = cr_vld[p] && (c == 4 ? cr_pool[p] : (!cr_pool[p] && cr_vc[p] == 2'(c)));
        sub[p][c] = beat_vld && beat_port == 2'(p) && (c == 4 ? beat_pool : (!beat_pool && beat_vc == 2'(c)));
        sum[p][c] = {1'b0, cnt_q[p][c]} + (add[p][c] ? (CNT_W + 1)'({1'b0, cr_num[p]} + 3'd1) : '0);
      end
    end
  end

  always @(posedge clk) begin
    if (!rst_n) begin
      cnt_q  <= '0;
      hold_q <= '0;
      done_q <= '0;
    end else begin
      for (int p = 0; p < 4; p++) begin
        for (int c = 0; c < 5; c++) begin
          cnt_q[p][c] <= CNT_W'(sum[p][c] - (CNT_W + 1)'(sub[p][c]));
        end
        if (cr_init_done[p] && hold_q[p] != 8'hFF) hold_q[p] <= hold_q[p] + 8'd1;
        done_q[p] <= cr_init_done[p];
      end
    end
  end

  // Per-port / per-class assertions sit in generate loops, not procedural ones, so every copy has its
  // own hierarchical name (a labelled assert unrolled from a procedural loop repeats one name).
  for (genvar p = 0; p < 4; p++) begin : g_port
    always @(posedge clk) begin
      if (rst_n) begin
        // CreditInitDone stays high until reset
        a_init_done_hold : assert (!done_q[p] || cr_init_done[p]);
        // CreditInitDone rises at least one cycle after the last initial credit
        a_init_done_after_last : assert (done_q[p] || !cr_init_done[p] || !cr_vld[p]);
      end
    end
    for (genvar c = 0; c < 5; c++) begin : g_cls
      always @(posedge clk) if (rst_n) a_no_overflow : assert (!sum[p][c][CNT_W]);
    end
  end

  always @(posedge clk) begin
    if (rst_n) begin
      // the receiver may not use its credit-return interface before it is connected
      a_cr_needs_conn : assert (credit_en || (cr_vld == 4'b0 && cr_init_done == 4'b0));
      if (beat_vld) begin
        // beats only on a connected interface, after initial credit release, with a credit
        a_beat_needs_conn : assert (beat_en);
        a_beat_after_init : assert (hold_q[beat_port] >= 8'(INIT_HOLD));
        a_beat_has_credit : assert (cnt_q[beat_port][beat_pool ? 4 : {1'b0, beat_vc}] != '0);
      end
    end
  end
endmodule
