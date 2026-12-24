// Formal harness: UPLI credit sender and receiver wired back to back (one channel, 4 ports).
//
// Free inputs (top-level ports are unconstrained in SymbiYosys): reset, connection,
// beat requests and buffer frees. The harness only issues a beat when the sender
// reports a credit for it, and only frees buffers that are occupied, i.e. it
// behaves like a legal UPLI sender and buffer owner.
//
// Proven by k-induction, for every port and class (0..3 = VC, 4 = pool):
//   occupancy <= buffers                                         (no buffer overflow)
//   sender credits + credits on the return bus + receiver pending + occupancy == buffers
//   receiver granted credits == sender credits + credits on the return bus
//   neither side ever flags a protocol error (fv_upli_credit_err proves the detectors with illegal traffic)
//   a pending credit is on the return bus within 5 cycles, whatever the other classes do (bounded liveness:
//   conservation alone also holds for a receiver that never returns anything)
//   a class without buffers never gets a credit, a beat or a return
//
// Buffer counts. ANY = 0: the counts come from the table BUFS (default: POOL_BUFS, VC_BUFS and NUM_VC), and p_reset
// proves that a reset always gives the state at_reset. ANY = 1: the counts are free constants, one per port and class, and the proof
// starts in at_reset. Counts only enter the design through its reset value, so ANY = 1 covers every NUM_VC (a VC
// that is not supported has count 0), every mix of pool and VC credits, and counts that differ per port and VC.
module fv_upli_credit #(
    parameter int POOL_BUFS = 3,
    parameter int VC_BUFS   = 2,
    parameter int NUM_VC    = 2,
    parameter int CNT_W     = 4,
    parameter int INIT_HOLD = 2,
    parameter bit ANY       = 0,
    parameter logic [3:0][4:0][15:0] BUFS = {4{{16'(POOL_BUFS),
                                                {4{16'(VC_BUFS)}} & 64'((65'd1 << (16 * NUM_VC)) - 65'd1)}}}
) (
    input logic            clk,
    input logic            rst_n,
    input logic            conn_in,
    input logic            beat_req,
    input logic [1:0]      beat_port,
    input logic [1:0]      beat_vc,
    input logic            beat_pool,
    input logic [3:0]      free_req,
    input logic [3:0]      free_pool,
    input logic [3:0][1:0] free_vc
);
  // ---------------------------------------------------------------- reset at step 0
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (ANY ? 1'b1 : init_q) assume (rst_n == ANY);

  // ---------------------------------------------------------------- connection: sticky until reset
  logic en_q;
  always @(posedge clk) begin
    if (!rst_n) en_q <= 1'b0;
    else if (conn_in) en_q <= 1'b1;
  end

  // ---------------------------------------------------------------- DUTs
  logic [3:0]                 cr_vld;
  logic [3:0]                 cr_pool;
  logic [3:0][1:0]            cr_vc;
  logic [3:0][1:0]            cr_num;
  logic [3:0]                 cr_init_done;
  logic [3:0]                 init_complete;
  logic [3:0][CNT_W-1:0]      pool_cnt;
  logic [3:0][3:0][CNT_W-1:0] vc_cnt;
  logic [3:0]                 snd_err;
  logic [3:0]                 rcv_err;
  logic [3:0][4:0][CNT_W-1:0] pend;
  logic [3:0][4:0][CNT_W-1:0] grant;
  logic                       beat_vld;
  logic [3:0]                 free_vld;

  upli_credit_sender #(
      .CNT_W    (CNT_W),
      .INIT_HOLD(INIT_HOLD)
  ) u_snd (
      .clk, .rst_n, .cr_vld, .cr_pool, .cr_vc, .cr_num, .cr_init_done,
      .beat_vld, .beat_port, .beat_vc, .beat_pool,
      .init_complete, .pool_cnt, .vc_cnt, .err(snd_err)
  );

  upli_credit_receiver #(
      .POOL_BUFS(POOL_BUFS),
      .VC_BUFS  (VC_BUFS),
      .NUM_VC   (NUM_VC),
      .CNT_W    (CNT_W),
      .BUFS     (BUFS)
  ) u_rcv (
      .clk, .rst_n, .credit_en(en_q),
      .beat_vld, .beat_port, .beat_vc, .beat_pool,
      .free_vld, .free_pool, .free_vc,
      .cr_vld, .cr_pool, .cr_vc, .cr_num, .cr_init_done,
      .err(rcv_err), .dbg_pend(pend), .dbg_grant(grant)
  );

  logic [3:0][4:0][CNT_W-1:0] shadow_cnt;
  logic [3:0][7:0]            shadow_hold;

  upli_credit_chk #(
      .CNT_W    (CNT_W),
      .INIT_HOLD(INIT_HOLD)
  ) u_chk (
      .clk, .rst_n, .credit_en(en_q), .beat_en(en_q),
      .cr_vld, .cr_pool, .cr_vc, .cr_num, .cr_init_done,
      .beat_vld, .beat_port, .beat_vc, .beat_pool,
      .shadow_cnt, .shadow_hold
  );

  // ---------------------------------------------------------------- legal sender + buffer owner
  logic [3:0][4:0][CNT_W-1:0] snd_cnt;
  logic [3:0][4:0][CNT_W-1:0] occ_q;
  logic [3:0][4:0][CNT_W-1:0] in_flight;
  logic [2:0]                 beat_cls;

  assign beat_cls = beat_pool ? 3'd4 : {1'b0, beat_vc};
  assign beat_vld = beat_req && en_q && init_complete[beat_port] && snd_cnt[beat_port][beat_cls] != '0;

  always_comb begin
    for (int p = 0; p < 4; p++) begin
      snd_cnt[p][4] = pool_cnt[p];
      for (int v = 0; v < 4; v++) snd_cnt[p][v] = vc_cnt[p][v];
      free_vld[p] = free_req[p] && occ_q[p][free_pool[p] ? 4 : {1'b0, free_vc[p]}] != '0;
      for (int c = 0; c < 5; c++) begin
        in_flight[p][c] = (cr_vld[p] && (c == 4 ? cr_pool[p] : (!cr_pool[p] && cr_vc[p] == 2'(c))))
                          ? CNT_W'({1'b0, cr_num[p]} + 3'd1) : '0;
      end
    end
  end

  always @(posedge clk) begin
    if (!rst_n) begin
      occ_q <= '0;
    end else begin
      for (int p = 0; p < 4; p++) begin
        for (int c = 0; c < 5; c++) begin
          occ_q[p][c] <= occ_q[p][c]
                         + CNT_W'(beat_vld && beat_port == 2'(p) && beat_cls == 3'(c))
                         - CNT_W'(free_vld[p] && (free_pool[p] ? (c == 4) : (c != 4 && free_vc[p] == 2'(c))));
        end
      end
    end
  end

  // ---------------------------------------------------------------- properties
  logic [3:0][4:0][CNT_W-1:0] cap;       // buffers per port and class
  logic [3:0][4:0][CNT_W-1:0] any_q;     // no initial value: free constants
  always @(posedge clk) any_q <= any_q;
  for (genvar p = 0; p < 4; p++) begin : g_cap_p
    for (genvar c = 0; c < 5; c++) begin : g_cap
      assign cap[p][c] = ANY ? any_q[p][c] : CNT_W'(BUFS[p][c]);
    end
  end

  logic [3:0][4:0][2:0] wait_q;          // see p_return_live

  // the state after a reset
  logic at_reset, was_rst_q;
  assign at_reset = u_rcv.pend_q == cap && u_rcv.grant_q == '0 && u_rcv.rr_q == '0 && rcv_err == '0
                    && cr_vld == '0 && cr_pool == '0 && cr_vc == '0 && cr_num == '0 && cr_init_done == '0
                    && u_snd.cnt_q == '0 && u_snd.hold_q == '0 && init_complete == '0 && snd_err == '0
                    && shadow_cnt == '0 && shadow_hold == '0 && u_chk.done_q == '0
                    && !en_q && occ_q == '0 && wait_q == '0;
  always @(posedge clk) was_rst_q <= !rst_n;
  always @(*) begin
    if (ANY && init_q) assume (at_reset);
    if (!ANY && !init_q && was_rst_q) p_reset : assert (at_reset);
  end

  // generate loops (not procedural ones) so every labelled assert copy has its own name
  for (genvar p = 0; p < 4; p++) begin : g_pp
    for (genvar c = 0; c < 5; c++) begin : g_pc
      always @(*) begin
        if (!init_q && rst_n) begin
          p_no_overflow : assert (occ_q[p][c] <= cap[p][c]);
          p_conserve : assert (32'(snd_cnt[p][c]) + 32'(in_flight[p][c]) + 32'(pend[p][c]) + 32'(occ_q[p][c])
                               == 32'(cap[p][c]));
          p_grant : assert (32'(grant[p][c]) == 32'(snd_cnt[p][c]) + 32'(in_flight[p][c]));
          // the independent checker agrees with the design
          p_chk_cnt : assert (shadow_cnt[p][c] == snd_cnt[p][c]);
          p_no_bufs : assert (cap[p][c] != '0 || (snd_cnt[p][c] == '0 && in_flight[p][c] == '0
                              && !(beat_vld && beat_port == 2'(p) && beat_cls == 3'(c))));
        end
      end
    end
    always @(*) begin
      if (!init_q && rst_n) begin
        p_chk_init : assert (!init_complete[p] || shadow_hold[p] >= 8'(INIT_HOLD));
        h_hold : assert (init_complete[p] || 8'(u_snd.hold_q[p]) == shadow_hold[p]);
        h_en : assert (en_q || (!cr_vld[p] && !cr_init_done[p] && shadow_hold[p] == '0));
        h_done : assert (u_chk.done_q[p] ? cr_init_done[p] : shadow_hold[p] == '0);
      end
    end
  end

  // cycles a class has had pending credits without one of them on the return bus (saturating). The arbiter
  // serves at most 4 other classes first, and the bus is registered: 5 cycles.
  for (genvar p = 0; p < 4; p++) begin : g_wp
    for (genvar c = 0; c < 5; c++) begin : g_wc
      always @(posedge clk) begin
        if (!rst_n || !en_q || pend[p][c] == '0 || in_flight[p][c] != '0) wait_q[p][c] <= '0;
        else if (wait_q[p][c] != 3'd7) wait_q[p][c] <= wait_q[p][c] + 3'd1;
      end
      // classes the arbiter looks at before this one
      logic [2:0] ahead;
      assign ahead = (3'(c) >= u_rcv.rr_q[p]) ? 3'(c) - u_rcv.rr_q[p] : 3'(c) + 3'd5 - u_rcv.rr_q[p];
      always @(*) begin
        if (!init_q && rst_n) begin
          p_return_live : assert (wait_q[p][c] <= 3'd5);
          h_ahead : assert (u_rcv.rr_q[p] < 3'd5 && (in_flight[p][c] != '0 || pend[p][c] == '0
                            || 4'(wait_q[p][c]) + 4'(ahead) <= 4'd4));
        end
      end
    end
  end

  always @(*) begin
    if (!init_q && rst_n) begin
      p_snd_ok : assert (snd_err == 4'b0);
      p_rcv_ok : assert (rcv_err == 4'b0);
    end
  end

  // reachability, for every class that has buffers: fill them all, and after the initial release get a credit back
  always @(*) if (!init_q && rst_n) c_init : cover (init_complete == 4'hF);
  for (genvar c = 0; c < 5; c++) begin : g_cov
    localparam int P = c % 4;
    localparam bit HAS = ANY || BUFS[P][c] != 0;
    logic others_full;                     // the port's other classes have buffers and all of them are occupied
    always_comb begin
      others_full = 1'b1;
      for (int o = 0; o < 5; o++) if (o != c && (occ_q[P][o] != cap[P][o] || cap[P][o] == '0)) others_full = 1'b0;
    end
    if (HAS) begin : g_has
      always @(*) begin
        if (!init_q && rst_n) begin
          c_full : cover (occ_q[P][c] == cap[P][c] && cap[P][c] != '0);
          c_return : cover (init_complete[P] && in_flight[P][c] != '0);
        end
      end
    end
    if (ANY) begin : g_any
      always @(*) begin
        if (!init_q && rst_n) begin
          // the only class with buffers, and a class whose neighbours are all stuck
          c_alone : cover (init_complete[P] && in_flight[P][c] != '0 && cap[P] == ((5 * CNT_W)'(cap[P][c]) << (c * CNT_W)));
          c_others_full : cover (init_complete[P] && in_flight[P][c] != '0 && others_full);
          c_uneven : cover (init_complete == 4'hF && cap[0][c] == CNT_W'(1) && cap[1][c] == CNT_W'(2)
                            && cap[2][c] == '0 && cap[3][c] == '1);
        end
      end
    end
  end
  if (ANY || BUFS[1][4] >= 2) begin : g_co
    always @(*) if (!init_q && rst_n) c_coalesce : cover (cr_vld[1] && cr_pool[1] && cr_num[1] != 2'd0);
  end
endmodule
