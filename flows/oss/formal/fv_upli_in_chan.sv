// Formal harness: station receive side of one UPLI channel (spec 2.6), upli_in_chan.
//
// Free inputs: reset, connection, beats, output readies. The payload is a beat number per port; the DUT never
// looks at it. Credits are counted on the wires, per port and class (0..3 = VC, 4 = pool).
// ILLEGAL = 0: the sender is legal, it sends a beat only for a port with a credit seen on the wires, after the
//              initial release (upli_credit_chk checks the harness here).
// ILLEGAL = 1: any beat at any time: without a credit, on a VC without buffers, for a port outside the bifurcation.
// Buffer counts. ANY = 0: the counts come from the table BUFS (default: POOL_BUFS, VC_BUFS and NUM_VC), and p_reset
// proves that a reset always gives the state at_reset. ANY = 1: the counts are free constants, one per port and class, and the proof
// starts in at_reset. Counts only enter the design through its reset value, so ANY = 1 covers every NUM_VC (a VC
// that is not supported has count 0), every mix of pool and VC credits, and counts that differ per port and VC.
// With ANY = 1 the counts of a port add up to at most the size of its FIFO (upli_in_chan sizes the FIFO from them).
//
// MIN_BEATS = 0 switches off the elaboration limit of the channel: any table is proven here.
//
// Proven by k-induction:
//   no beat is lost, duplicated or reordered, and no buffer overflows
//   credit playback, per port and class: credits with the sender + on the bus + pending return + buffered
//   beats of that class == that class's buffers, so each beat's credit returns with the VC / Pool it used
//   ports outside the bifurcation never get a credit or CreditInitDone
//   err_ev marks exactly the illegal beats, in their cycle; err rises within 2 cycles, and never without one
//   an illegal beat is dropped: it never leaves the channel, and all of the above keep holding after it, on its own
//   port too
module fv_upli_in_chan #(
    parameter int NUM_PORTS = 2,
    parameter int POOL_BUFS = 2,
    parameter int VC_BUFS   = 1,
    parameter int NUM_VC    = 4,
    parameter int CNT_W     = 4,
    parameter bit ANY       = 0,
    parameter bit ILLEGAL   = 0,
    parameter logic [3:0][4:0][15:0] BUFS = {4{{16'(POOL_BUFS),
                                                {4{16'(VC_BUFS)}} & 64'((65'd1 << (16 * NUM_VC)) - 65'd1)}}}
) (
    input logic                 clk,
    input logic                 rst_n,
    input logic                 conn_in,
    input logic                 beat_req,
    input logic [1:0]           beat_port,
    input logic [1:0]           beat_vc,
    input logic                 beat_pool,
    input logic [NUM_PORTS-1:0] out_ready
);
  function automatic int total_of(int p);
    return int'(BUFS[p][0]) + int'(BUFS[p][1]) + int'(BUFS[p][2]) + int'(BUFS[p][3]) + int'(BUFS[p][4]);
  endfunction
  function automatic int depth_of(int p);
    return (total_of(p) <= 2) ? 2 : (1 << $clog2(total_of(p)));
  endfunction
  localparam int SW    = 6;              // beat numbers: unique within the largest FIFO (16)
  typedef logic [SW-1:0] seq_t;

  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (ANY ? 1'b1 : init_q) assume (rst_n == ANY);
  logic en_q;
  always @(posedge clk) en_q <= rst_n && (en_q || conn_in);

  logic [3:0]                 cr_vld, cr_pool, cr_init_done;
  logic [3:0][1:0]            cr_vc, cr_num;
  logic [3:0][4:0][CNT_W-1:0] cnt_q;     // credits the sender holds, from the wires
  logic [3:0][4:0][2:0]       bus;       // credits on the return bus
  logic                       beat_vld, err, err_ev;
  logic [2:0]                 beat_cls;
  seq_t                       beat_data;
  logic [NUM_PORTS-1:0]       out_valid;
  seq_t [NUM_PORTS-1:0]       out_data;
  seq_t [3:0]                 i_seq_q;
  logic                       has_cr, legal_ok, illegal;
  logic [3:0]                 bad_q;     // the port has seen an illegal beat (for err and the covers)
  assign beat_cls  = beat_pool ? 3'd4 : {1'b0, beat_vc};
  assign has_cr    = cnt_q[beat_port][beat_cls] != '0;
  assign beat_vld  = beat_req && (ILLEGAL || (has_cr && legal_ok));
  assign beat_data = i_seq_q[beat_port];
  // a credit on the bus in the same cycle counts for the receiver, which has released it
  assign illegal   = beat_vld && !has_cr && bus[beat_port][beat_cls] == '0;

  upli_in_chan #(.W(SW), .NUM_PORTS(NUM_PORTS), .POOL_BUFS(POOL_BUFS), .VC_BUFS(VC_BUFS), .NUM_VC(NUM_VC),
                 .CNT_W(CNT_W), .MIN_BEATS(0), .BUFS(BUFS)) u_dut (
      .clk, .rst_n, .credit_en(en_q), .beat_vld, .beat_port, .beat_vc, .beat_pool, .beat_data,
      .out_valid, .out_ready, .out_data, .cr_vld, .cr_pool, .cr_vc, .cr_num, .cr_init_done, .err, .err_ev);

  logic chk_zero;                        // the checker is in its reset state
  if (!ILLEGAL) begin : g_chk
    logic [3:0][4:0][CNT_W-1:0] cnt;
    logic [3:0][7:0]            hold;
    upli_credit_chk #(.CNT_W(CNT_W), .INIT_HOLD(2)) u_chk (
        .clk, .rst_n, .credit_en(en_q), .beat_en(en_q), .cr_vld, .cr_pool, .cr_vc, .cr_num, .cr_init_done,
        .beat_vld, .beat_port, .beat_vc, .beat_pool, .shadow_cnt(cnt), .shadow_hold(hold));
    assign legal_ok = en_q && hold[beat_port] >= 8'd2;
    assign chk_zero = cnt == '0 && hold == '0 && u_chk.done_q == '0;
    for (genvar p = 0; p < 4; p++) begin : g_h
      always @(*) begin
        if (!init_q && rst_n) begin
          h_done : assert (hold[p] == '0 || cr_init_done[p]);
          h_en : assert (en_q || (!cr_vld[p] && !cr_init_done[p] && hold[p] == '0));
          h_chk : assert (cnt[p] == cnt_q[p] && (u_chk.done_q[p] ? cr_init_done[p] : hold[p] == '0));
          h_unused : assert (p < NUM_PORTS || hold[p] == '0);
        end
      end
    end
  end else begin : g_nochk
    assign legal_ok = 1'b1;
    assign chk_zero = 1'b1;
  end

  // ---------------------------------------------------------------- buffer counts and the state after a reset
  logic [3:0][4:0][CNT_W-1:0] cap;       // buffers per port and class
  logic [3:0][4:0][CNT_W-1:0] any_q;     // no initial value: free constants
  always @(posedge clk) any_q <= any_q;
  logic [3:0] fifo_zero;
  seq_t [NUM_PORTS-1:0] o_seq_q;
  for (genvar p = 0; p < 4; p++) begin : g_cap_p
    localparam int DEPTH = depth_of(p);
    for (genvar c = 0; c < 5; c++) begin : g_cap
      assign cap[p][c] = ANY ? any_q[p][c] : CNT_W'(BUFS[p][c]);
      assign bus[p][c] = (cr_vld[p] && (c == 4 ? cr_pool[p] : (!cr_pool[p] && cr_vc[p] == 2'(c))))
                         ? {1'b0, cr_num[p]} + 3'd1 : 3'd0;
      always @(posedge clk) begin
        if (!rst_n) cnt_q[p][c] <= '0;
        else cnt_q[p][c] <= cnt_q[p][c] + CNT_W'(bus[p][c])
                            - CNT_W'(beat_vld && !illegal && beat_port == 2'(p) && beat_cls == 3'(c));
      end
    end
    // helper invariant, assumed of the free constants: the FIFO holds every buffer
    logic [CNT_W+2:0] total;
    assign total = (CNT_W + 3)'(cap[p][0]) + (CNT_W + 3)'(cap[p][1]) + (CNT_W + 3)'(cap[p][2])
                   + (CNT_W + 3)'(cap[p][3]) + (CNT_W + 3)'(cap[p][4]);
    if (ANY) begin : g_any
      always @(*) assume (total <= (CNT_W + 3)'(DEPTH));
    end else begin : g_fix
      always @(*) if (!init_q) p_depth : assert (total <= (CNT_W + 3)'(DEPTH));
    end
    if (p < NUM_PORTS) begin : g_on
      assign fifo_zero[p] = u_dut.g_port[p].u_buf.cnt_q == '0 && u_dut.g_port[p].u_buf.rd_q == '0
                            && u_dut.g_port[p].u_buf.wr_q == '0 && o_seq_q[p] == '0;
    end else begin : g_off
      assign fifo_zero[p] = 1'b1;
    end
    always @(posedge clk) begin
      if (!rst_n) i_seq_q[p] <= '0;
      else if (beat_vld && !illegal && beat_port == 2'(p)) i_seq_q[p] <= i_seq_q[p] + seq_t'(1);
      if (!rst_n) bad_q[p] <= 1'b0;
      else if (illegal && beat_port == 2'(p)) bad_q[p] <= 1'b1;
    end
  end
  logic [3:0] cls_zero;
  for (genvar p = NUM_PORTS; p < 4; p++) begin : g_cz
    assign cls_zero[p] = 1'b1;
  end
  logic at_reset, was_rst_q;
  assign at_reset = u_dut.u_rcv.pend_q == cap && u_dut.u_rcv.grant_q == '0 && u_dut.u_rcv.rr_q == '0
                    && u_dut.rcv_err == '0 && u_dut.r_vld == '0 && cr_pool == '0 && cr_vc == '0 && cr_num == '0
                    && u_dut.r_init_done == '0 && !err && fifo_zero == '1 && cls_zero == '1 && chk_zero
                    && !en_q && cnt_q == '0 && i_seq_q == '0 && bad_q == '0;
  always @(posedge clk) was_rst_q <= !rst_n;
  always @(*) begin
    if (ANY && init_q) assume (at_reset);
    if (!ANY && !init_q && was_rst_q) p_reset : assert (at_reset);
  end

  // ---------------------------------------------------------------- per port
  for (genvar p = 0; p < 4; p++) begin : g_p
    always @(*) begin
      if (!init_q && rst_n) begin
        h_rr : assert (u_dut.u_rcv.rr_q[p] < 3'd5);
        h_rcv_bad : assert (bad_q[p] || !u_dut.u_rcv.err_q[p]);
      end
    end
    if (p >= NUM_PORTS) begin : g_off
      always @(*) if (!init_q && rst_n) begin
        p_unused : assert (!cr_vld[p] && !cr_init_done[p] && cnt_q[p] == '0);
      end
    end else begin : g_on
      localparam int DEPTH = depth_of(p);
      localparam int AW    = $clog2(DEPTH);
      logic [AW:0] occ;
      logic [DEPTH-1:0][SW+2:0] ent;     // {pool, vc, data}, oldest first
      assign occ = u_dut.g_port[p].u_buf.cnt_q;
      always @(posedge clk) begin
        if (!rst_n) o_seq_q[p] <= '0;
        else if (out_valid[p] && out_ready[p]) o_seq_q[p] <= o_seq_q[p] + seq_t'(1);
      end
      always @(*) begin
        if (!init_q && rst_n) begin
          p_order : assert (!out_valid[p] || out_data[p] == o_seq_q[p]);
          p_none_lost : assert (out_valid[p] == (i_seq_q[p] != o_seq_q[p]));
          p_no_ovf : assert (!(beat_vld && beat_port == 2'(p) && !illegal) || u_dut.in_rdy[p]);
          h_occ : assert (occ <= (AW + 1)'(DEPTH) && seq_t'(i_seq_q[p] - o_seq_q[p]) == seq_t'(occ));
          h_ptr : assert (u_dut.g_port[p].u_buf.wr_q == u_dut.g_port[p].u_buf.rd_q + occ[AW-1:0]);
        end
      end
      logic [4:0][DEPTH-1:0] is_c;
      for (genvar i = 0; i < DEPTH; i++) begin : g_e
        logic [AW-1:0] ix;
        assign ix = u_dut.g_port[p].u_buf.rd_q + AW'(unsigned'(i));
        assign ent[i] = u_dut.g_port[p].u_buf.mem_q[ix];
        always @(*) if (!init_q && rst_n)
          h_ent : assert ((AW + 1)'(i) >= occ || ent[i][SW-1:0] == o_seq_q[p] + seq_t'(i));
        for (genvar c = 0; c < 5; c++) begin : g_ic
          // by FIFO slot, not by age: a push or pop then changes one bit
          logic [AW-1:0] age;
          logic [SW+2:0] slot;
          assign age  = AW'(unsigned'(i)) - u_dut.g_port[p].u_buf.rd_q;
          assign slot = u_dut.g_port[p].u_buf.mem_q[i];
          assign is_c[c][i] = {1'b0, age} < occ && (c == 4 ? slot[SW+2] : (!slot[SW+2] && slot[SW+1:SW] == 2'(c)));
        end
      end
      logic [4:0][7:0] in_q;             // buffered beats per class, counted at the FIFO's ports
      assign cls_zero[p] = in_q == '0;
      logic [2:0] out_cls;
      assign out_cls = ent[0][SW+2] ? 3'd4 : {1'b0, ent[0][SW+1:SW]};
      always @(*) if (!init_q && rst_n)
        h_sum : assert (8'(occ) == in_q[0] + in_q[1] + in_q[2] + in_q[3] + in_q[4]);
      for (genvar c = 0; c < 5; c++) begin : g_c
        logic [7:0] held;
        always @(posedge clk) begin
          if (!rst_n) in_q[c] <= '0;
          else in_q[c] <= in_q[c] + 8'(beat_vld && !illegal && beat_port == 2'(p) && beat_cls == 3'(c))
                          - 8'(out_valid[p] && out_ready[p] && out_cls == 3'(c));
        end
        always_comb begin
          held = '0;
          for (int i = 0; i < DEPTH; i++) held = held + 8'(is_c[c][i]);
        end
        always @(*) begin
          if (!init_q && rst_n) begin
            p_playback : assert (10'(cnt_q[p][c]) + 10'(bus[p][c]) + 10'(u_dut.u_rcv.pend_q[p][c]) + 10'(in_q[c]) == 10'(cap[p][c]));
            h_held : assert (held == in_q[c]);
            h_grant : assert (10'(u_dut.u_rcv.grant_q[p][c]) == 10'(cnt_q[p][c]) + 10'(bus[p][c]));
          end
        end
        // reachability for every class with buffers: all of them occupied; a credit back after the initial release
        if (ANY || BUFS[p][c] != 0) begin : g_cov
          always @(*) begin
            if (!init_q && rst_n && !bad_q[p]) begin
              c_class_full : cover (cap[p][c] != '0 && 8'(cap[p][c]) == held);
              c_ret : cover (cr_init_done[p] && bus[p][c] != '0);
            end
          end
        end
      end
      if (!ANY) begin : g_full
        always @(*) if (!init_q && rst_n && !bad_q[p]) c_full : cover (occ == (AW + 1)'(total_of(p)));
      end
    end
  end

  // ---------------------------------------------------------------- errors
  logic illegal_q;                       // an illegal beat, one cycle ago
  always @(posedge clk) illegal_q <= rst_n && illegal;
  always @(*) begin
    if (!init_q && rst_n) begin
      p_err_ev : assert (err_ev == illegal);
      p_err_only : assert (!err || bad_q != '0);
      p_err_seen : assert (bad_q == '0 || illegal_q || err);
      h_bad : assert (!illegal_q || bad_q != '0);
      h_flag : assert (!illegal_q || err || u_dut.rcv_err != '0);
    end
  end
  if (!ILLEGAL) begin : g_legal
    always @(*) if (!init_q && rst_n) p_err : assert (!illegal && bad_q == '0 && !u_dut.ovf && !u_dut.bad_port);
  end else begin : g_ill
    for (genvar v = 0; v < 5; v++) begin : g_v
      always @(*) if (!init_q && rst_n) begin
        c_no_credit : cover (illegal && bad_q == '0 && cr_init_done[0] && beat_port == 2'd0 && beat_cls == 3'(v));
      end
    end
    if (NUM_PORTS < 4) begin : g_bp
      always @(*) if (!init_q && rst_n) c_bad_port : cover (illegal && bad_q == '0 && beat_port == 2'd3);
    end
    if (NUM_PORTS > 1) begin : g_iso
      // one port is broken, the other one keeps working
      always @(*) if (!init_q && rst_n) c_isolated : cover (bad_q == 4'b0001 && o_seq_q[1] == seq_t'(3));
      // the port itself goes on after the illegal beat
      always @(*) if (!init_q && rst_n) c_goes_on : cover (bad_q == 4'b0001 && i_seq_q[0] == '0 && !illegal_q && beat_vld && beat_port == '0 && !illegal);
    end
  end
endmodule
