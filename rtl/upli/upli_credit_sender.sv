// UPLI credit sender (spec 2.6): the sending side of one UPLI channel.
//
// Holds the credits released by the channel receiver, per port: one pool counter
// and one counter per VC. A returned group adds Num+1 credits; each issued beat
// spends one. CreditInitDone is watched until it has been high for INIT_HOLD
// consecutive cycles (the spec requires "more than 1"), then ignored.
// A return that would overflow a counter is an error and is dropped; every error shows on err_ev in its
// cycle and stays on err.
//
// Class index used internally: 0..3 = VC credit for that VC, 4 = pool credit.
// UPLI polarity: *Pool = 1 means a pool credit.
module upli_credit_sender #(
    parameter int CNT_W     = 8,
    parameter int INIT_HOLD = 4
) (
    input  logic                       clk,
    input  logic                       rst_n,
    // credit return from the receiver (not TDM'd: any port, any cycle)
    input  logic [3:0]                 cr_vld,
    input  logic [3:0]                 cr_pool,
    input  logic [3:0][1:0]            cr_vc,
    input  logic [3:0][1:0]            cr_num,
    input  logic [3:0]                 cr_init_done,
    // beat issued on the channel this cycle
    input  logic                       beat_vld,
    input  logic [1:0]                 beat_port,
    input  logic [1:0]                 beat_vc,
    input  logic                       beat_pool,
    // status
    output logic [3:0]                 init_complete,
    output logic [3:0][CNT_W-1:0]      pool_cnt,
    output logic [3:0][3:0][CNT_W-1:0] vc_cnt,
    output logic [3:0]                 err,            // sticky: beat without credit, early beat, overflow
    output logic [3:0]                 err_ev          // the same, in the cycle of every one
);
  if (INIT_HOLD < 2) begin : g_bad_hold
    $error("INIT_HOLD must be > 1 (spec 2.6)");
  end
  if (CNT_W < 3) begin : g_bad_cnt
    $error("CNT_W must be >= 3");
  end

  localparam int HOLD_W = $clog2(INIT_HOLD + 1);

  logic [3:0][4:0][CNT_W-1:0] cnt_q;
  logic [3:0][4:0]            cls_err, cls_err_q;
  logic [3:0]                 early_q;
  logic [3:0][HOLD_W-1:0]     hold_q;

  for (genvar p = 0; p < 4; p++) begin : g_port
    logic       use_p;
    logic [2:0] ret_n;
    assign use_p = beat_vld && (beat_port == 2'(p));
    assign ret_n = {1'b0, cr_num[p]} + 3'd1;

    always_ff @(posedge clk) begin
      if (!rst_n) begin
        hold_q[p]        <= '0;
        init_complete[p] <= 1'b0;
        early_q[p]       <= 1'b0;
      end else begin
        if (!init_complete[p]) begin
          if (!cr_init_done[p]) begin
            hold_q[p] <= '0;
          end else if (hold_q[p] == HOLD_W'(INIT_HOLD - 1)) begin
            init_complete[p] <= 1'b1;
          end else begin
            hold_q[p] <= hold_q[p] + 1'b1;
          end
        end
        if (use_p && !init_complete[p]) early_q[p] <= 1'b1;
      end
    end

    for (genvar c = 0; c < 5; c++) begin : g_cls
      localparam bit IS_POOL = (c == 4);
      logic           add;
      logic           sub;
      logic           ovf;
      logic [CNT_W:0] sum, avail;
      assign add = cr_vld[p] && (IS_POOL ? cr_pool[p] : (!cr_pool[p] && cr_vc[p] == 2'(c)));
      assign sub = use_p && (IS_POOL ? beat_pool : (!beat_pool && beat_vc == 2'(c)));
      assign sum = {1'b0, cnt_q[p][c]} + (add ? {{(CNT_W - 2){1'b0}}, ret_n} : '0);
      assign ovf = sum[CNT_W];
      assign avail = ovf ? {1'b0, cnt_q[p][c]} : sum;
      assign cls_err[p][c] = ovf || (sub && sum == '0);

      always_ff @(posedge clk) begin
        if (!rst_n) begin
          cnt_q[p][c]     <= '0;
          cls_err_q[p][c] <= 1'b0;
        end else begin
          cnt_q[p][c] <= CNT_W'(avail - {{CNT_W{1'b0}}, sub});
          if (cls_err[p][c]) cls_err_q[p][c] <= 1'b1;
        end
      end
    end

    assign pool_cnt[p] = cnt_q[p][4];
    for (genvar v = 0; v < 4; v++) begin : g_vc
      assign vc_cnt[p][v] = cnt_q[p][v];
    end
    assign err[p]    = (|cls_err_q[p]) || early_q[p];
    assign err_ev[p] = (|cls_err[p]) || (use_p && !init_complete[p]);
  end

`ifdef FORMAL
  // generate loop, so every labelled copy has its own name
  for (genvar p = 0; p < 4; p++) begin : g_fv_hold
    always @(posedge clk) if (rst_n) a_hold_range : assert (hold_q[p] < HOLD_W'(INIT_HOLD));
  end
`endif
endmodule
