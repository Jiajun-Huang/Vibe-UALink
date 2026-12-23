// Formal harness: station receive side of one UPLI channel (spec 2.6), upli_in_chan.
//
// Free inputs: reset, connection, beats, output readies. The sender is legal: it sends a beat only for a port
// with a credit seen on the wires, after the initial release (upli_credit_chk checks the harness here).
// The payload is a beat number per port; the DUT never looks at it.
// Proven by k-induction:
//   no beat is lost, duplicated or reordered, and err stays 0 (no buffer overflow)
//   credit playback, per port and class: credits with the sender + on the bus + pending return + buffered
//   beats of that class == that class's buffers, so each beat's credit returns with the VC / Pool it used
//   ports outside the bifurcation never get a credit or CreditInitDone
module fv_upli_in_chan #(
    parameter int NUM_PORTS = 2,
    parameter int POOL_BUFS = 2,
    parameter int VC_BUFS   = 1,
    parameter int NUM_VC    = 4,
    parameter int CNT_W     = 4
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
  localparam int DEPTH = 8;
  if (POOL_BUFS + NUM_VC * VC_BUFS > 8 || POOL_BUFS + NUM_VC * VC_BUFS <= 4) $error("harness expects DEPTH 8");
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);
  logic en_q;
  always @(posedge clk) en_q <= rst_n && (en_q || conn_in);

  logic [3:0]                 cr_vld, cr_pool, cr_init_done;
  logic [3:0][1:0]            cr_vc, cr_num;
  logic [3:0][4:0][CNT_W-1:0] cnt;
  logic [3:0][7:0]            hold;
  logic                       beat_vld, err;
  logic [3:0]                 beat_data;
  logic [NUM_PORTS-1:0]       out_valid;
  logic [NUM_PORTS-1:0][3:0]  out_data;
  logic [3:0][3:0]            i_seq_q;
  assign beat_vld  = beat_req && en_q && hold[beat_port] >= 8'd2 && cnt[beat_port][beat_pool ? 3'd4 : {1'b0, beat_vc}] != '0;
  assign beat_data = i_seq_q[beat_port];

  upli_in_chan #(.W(4), .NUM_PORTS(NUM_PORTS), .POOL_BUFS(POOL_BUFS), .VC_BUFS(VC_BUFS), .NUM_VC(NUM_VC),
                 .CNT_W(CNT_W)) u_dut (
      .clk, .rst_n, .credit_en(en_q), .beat_vld, .beat_port, .beat_vc, .beat_pool, .beat_data,
      .out_valid, .out_ready, .out_data, .cr_vld, .cr_pool, .cr_vc, .cr_num, .cr_init_done, .err);
  upli_credit_chk #(.CNT_W(CNT_W), .INIT_HOLD(2)) u_chk (
      .clk, .rst_n, .credit_en(en_q), .beat_en(en_q), .cr_vld, .cr_pool, .cr_vc, .cr_num, .cr_init_done,
      .beat_vld, .beat_port, .beat_vc, .beat_pool, .shadow_cnt(cnt), .shadow_hold(hold));

  for (genvar p = 0; p < 4; p++) begin : g_p
    always @(posedge clk) begin
      if (!rst_n) i_seq_q[p] <= '0;
      else if (beat_vld && beat_port == 2'(p)) i_seq_q[p] <= i_seq_q[p] + 4'd1;
    end
    if (p >= NUM_PORTS) begin : g_off
      always @(*) if (!init_q && rst_n) begin
        p_unused : assert (!cr_vld[p] && !cr_init_done[p]);
        h_unused : assert (cnt[p] == '0 && hold[p] == '0);
      end
    end else begin : g_on
      logic [3:0]      o_seq_q, occ;
      logic [7:0][6:0] ent;            // {pool, vc, data}, oldest first
      assign occ = u_dut.g_port[p].u_buf.cnt_q;
      always @(posedge clk) begin
        if (!rst_n) o_seq_q <= '0;
        else if (out_valid[p] && out_ready[p]) o_seq_q <= o_seq_q + 4'd1;
      end
      always @(*) begin
        if (!init_q && rst_n) begin
          p_order : assert (!out_valid[p] || out_data[p] == o_seq_q);
          p_none_lost : assert (out_valid[p] == (i_seq_q[p] != o_seq_q));
          h_occ : assert (occ <= 4'(DEPTH) && 4'(i_seq_q[p] - o_seq_q) == occ);
          h_ptr : assert (u_dut.g_port[p].u_buf.wr_q == u_dut.g_port[p].u_buf.rd_q + occ[2:0]);
          h_done : assert (hold[p] == '0 || cr_init_done[p]);
        end
      end
      logic [4:0][7:0] is_c;
      for (genvar i = 0; i < 8; i++) begin : g_e
        assign ent[i] = u_dut.g_port[p].u_buf.mem_q[u_dut.g_port[p].u_buf.rd_q + 3'(unsigned'(i))];
        always @(*) if (!init_q && rst_n) h_ent : assert (4'(i) >= occ || ent[i][3:0] == o_seq_q + 4'(i));
        for (genvar c = 0; c < 5; c++) begin : g_ic
          assign is_c[c][i] = 4'(i) < occ && (c == 4 ? ent[i][6] : (!ent[i][6] && ent[i][5:4] == 2'(c)));
        end
      end
      for (genvar c = 0; c < 5; c++) begin : g_c
        localparam int CAP = (c == 4) ? POOL_BUFS : ((c < NUM_VC) ? VC_BUFS : 0);
        logic [7:0] bus, held;
        assign bus = (cr_vld[p] && (c == 4 ? cr_pool[p] : (!cr_pool[p] && cr_vc[p] == 2'(c)))) ? 8'(cr_num[p]) + 8'd1 : 8'd0;
        always_comb begin
          held = '0;
          for (int i = 0; i < 8; i++) held = held + 8'(is_c[c][i]);
        end
        always @(*) begin
          if (!init_q && rst_n) begin
            p_playback : assert (8'(cnt[p][c]) + bus + 8'(u_dut.u_rcv.pend_q[p][c]) + held == 8'(CAP));
            h_grant : assert (8'(u_dut.u_rcv.grant_q[p][c]) == 8'(cnt[p][c]) + bus);
          end
        end
      end
      always @(*) begin
        if (!init_q && rst_n) begin
          c_full : cover (occ == 4'(POOL_BUFS + NUM_VC * VC_BUFS));
          c_ret_vc3 : cover (hold[p] > 8'd2 && cr_vld[p] && !cr_pool[p] && cr_vc[p] == 2'(NUM_VC - 1));
        end
      end
    end
  end
  always @(*) if (!init_q && rst_n) p_err : assert (!err && !u_dut.ovf && !u_dut.bad_port && u_dut.rcv_err == '0);
endmodule
