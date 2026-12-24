// UPLI credit receiver (spec 2.6): the receiving side of one UPLI channel.
//
// After credit_en (our credit-return interface is connected, spec 4.3) it releases
// the initial credits for its buffers: BUFS[port][class] credits (upli_cfg_pkg), which
// may differ per port and per VC. The default is the same on every port: POOL_BUFS pool
// credits and VC_BUFS credits for each of VCs 0..NUM_VC-1. A port then raises its CreditInitDone, at least
// one cycle after its last initial credit. From then on, every buffer the owner
// frees (free_*) is returned. Up to 4 credits of one class are coalesced into a
// single return (Num+1); each port returns one class per cycle, round-robin.
//
// The receiver also tracks granted-but-unused credits per class and flags a beat
// that arrives without one: err_ev in the cycle of every such beat, err sticky. The beat used no
// credit, so the counts stay right; the owner must not store it.
//
// Class index: 0..3 = VC credit for that VC, 4 = pool credit.
module upli_credit_receiver #(
    parameter int POOL_BUFS = 8,
    parameter int VC_BUFS   = 2,
    parameter int NUM_VC    = 4,
    parameter int CNT_W     = 8,
    parameter logic [3:0][4:0][15:0] BUFS = {4{{16'(POOL_BUFS),
                                                {4{16'(VC_BUFS)}} & 64'((65'd1 << (16 * NUM_VC)) - 65'd1)}}}
) (
    input  logic                       clk,
    input  logic                       rst_n,
    input  logic                       credit_en,
    // beat received on the channel
    input  logic                       beat_vld,
    input  logic [1:0]                 beat_port,
    input  logic [1:0]                 beat_vc,
    input  logic                       beat_pool,
    // buffer entries freed by the owner, at most one per port per cycle
    input  logic [3:0]                 free_vld,
    input  logic [3:0]                 free_pool,
    input  logic [3:0][1:0]            free_vc,
    // credit return to the sender (registered)
    output logic [3:0]                 cr_vld,
    output logic [3:0]                 cr_pool,
    output logic [3:0][1:0]            cr_vc,
    output logic [3:0][1:0]            cr_num,
    output logic [3:0]                 cr_init_done,
    output logic [3:0]                 err,
    output logic [3:0]                 err_ev,
    // visibility for checkers and formal
    output logic [3:0][4:0][CNT_W-1:0] dbg_pend,
    output logic [3:0][4:0][CNT_W-1:0] dbg_grant
);
  if (NUM_VC < 0 || NUM_VC > 4) begin : g_bad_vc
    $error("NUM_VC must be 0..4");
  end
  if (CNT_W < 3 || CNT_W > 16 || POOL_BUFS >= (1 << CNT_W) || VC_BUFS >= (1 << CNT_W)) begin : g_bad_cnt
    $error("CNT_W too small for the buffer counts");
  end

  for (genvar p = 0; p < 4; p++) begin : g_chk_p
    for (genvar c = 0; c < 5; c++) begin : g_chk_c
      if (int'(BUFS[p][c]) >= (1 << CNT_W)) begin : g_bad_bufs
        $error("CNT_W too small for BUFS of port %0d class %0d", p, c);
      end
    end
  end

  logic [3:0][4:0][CNT_W-1:0] pend_q;
  logic [3:0][4:0][CNT_W-1:0] grant_q;
  logic [3:0][2:0]            rr_q;
  logic [3:0]                 err_q;

  for (genvar p = 0; p < 4; p++) begin : g_port
    logic             use_p;
    logic             sel_vld;
    logic [2:0]       sel;
    logic [CNT_W-1:0] sel_pend;
    logic [2:0]       take;

    assign use_p = beat_vld && (beat_port == 2'(p));

    // round-robin pick of a class with pending credits, starting at rr_q
    always_comb begin
      logic [3:0] idx;                     // rr_q + k reaches 8: one bit wider than a class index
      sel_vld = 1'b0;
      sel     = '0;
      for (int k = 0; k < 5; k++) begin
        idx = {1'b0, rr_q[p]} + 4'(k);
        if (idx >= 4'd5) idx = idx - 4'd5;
        if (!sel_vld && pend_q[p][idx[2:0]] != '0) begin
          sel_vld = 1'b1;
          sel     = idx[2:0];
        end
      end
    end
    assign sel_pend = pend_q[p][sel];

    // liveness of credit return: any pending credit is picked, whatever the round-robin position
`ifdef FORMAL
    always @(posedge clk) begin
      if (rst_n) a_pending_picked : assert (!(pend_q[p] != '0) || sel_vld);
    end
`elsif SYNTHESIS
`else
    always_ff @(posedge clk) begin
      if (rst_n) a_pending_picked : assert (!(pend_q[p] != '0) || sel_vld);
    end
`endif
    assign take     = (sel_pend >= CNT_W'(4)) ? 3'd4 : sel_pend[2:0];

    for (genvar c = 0; c < 5; c++) begin : g_cls
      localparam bit IS_POOL = (c == 4);
      localparam logic [CNT_W-1:0] INIT = CNT_W'(BUFS[p][c]);
      logic             rel;
      logic             freed;
      logic             used;
      logic [CNT_W-1:0] rel_n;
      assign rel   = credit_en && sel_vld && sel == 3'(c);
      assign rel_n = rel ? {{(CNT_W - 3){1'b0}}, take} : '0;
      assign freed = free_vld[p] && (IS_POOL ? free_pool[p] : (!free_pool[p] && free_vc[p] == 2'(c)));
      assign used  = use_p && (IS_POOL ? beat_pool : (!beat_pool && beat_vc == 2'(c)));

      always_ff @(posedge clk) begin
        if (!rst_n) begin
          pend_q[p][c]  <= INIT;
          grant_q[p][c] <= '0;
        end else begin
          pend_q[p][c]  <= pend_q[p][c] - rel_n + {{(CNT_W - 1){1'b0}}, freed};
          grant_q[p][c] <= grant_q[p][c] + rel_n - {{(CNT_W - 1){1'b0}}, used && grant_q[p][c] != '0};
        end
      end
    end

    // a beat for a class with no granted credit is a protocol violation by the sender
    logic bad_beat;
    always_comb begin
      bad_beat = 1'b0;
      if (use_p) begin
        if (beat_pool) bad_beat = (grant_q[p][4] == '0);
        else bad_beat = (grant_q[p][beat_vc] == '0);
      end
    end

    assign err_ev[p] = bad_beat;

    always_ff @(posedge clk) begin
      if (!rst_n) begin
        rr_q[p]         <= '0;
        cr_vld[p]       <= 1'b0;
        cr_pool[p]      <= 1'b0;
        cr_vc[p]        <= '0;
        cr_num[p]       <= '0;
        cr_init_done[p] <= 1'b0;
        err_q[p]        <= 1'b0;
      end else begin
        cr_vld[p] <= credit_en && sel_vld;
        if (credit_en && sel_vld) begin
          cr_pool[p] <= (sel == 3'd4);
          cr_vc[p]   <= (sel == 3'd4) ? 2'd0 : sel[1:0];
          cr_num[p]  <= 2'(take - 3'd1);
          rr_q[p]    <= (sel == 3'd4) ? 3'd0 : sel + 3'd1;
        end
        // all initial credits were released by the previous edge: last cr_vld is now visible,
        // so CreditInitDone rises one cycle after it
        if (credit_en && pend_q[p] == '0) cr_init_done[p] <= 1'b1;
        if (bad_beat) err_q[p] <= 1'b1;
      end
    end
  end

  assign err       = err_q;
  assign dbg_pend  = pend_q;
  assign dbg_grant = grant_q;

`ifdef FORMAL
  // generate loop, so every labelled copy has its own name
  for (genvar p = 0; p < 4; p++) begin : g_fv_rr
    always @(posedge clk) if (rst_n) a_rr_range : assert (rr_q[p] < 3'd5);
  end
`endif
endmodule
