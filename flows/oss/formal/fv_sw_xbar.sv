// Formal harness: switch crossbar (spec 9.4 - 9.6).
//
// Free inputs: reset, all ingress items and all egress readies (an ingress may even withdraw an item).
// Contract of the ingress: the items of one packet all name the same egress.
// Proven by k-induction, from the wires only:
//   an egress transfer takes exactly one ingress item, that item, unchanged; nothing is taken otherwise (9.4)
//   a packet leaves contiguously: no other ingress gets the egress before its last item
//   starvation-free (9.5): a packet waiting for an egress sees at most N - 1 other packets start there
//   work-conserving: an idle egress with a waiting packet offers one, so a stalled egress blocks no other
// An ingress presents its items in order, so ingress-to-egress order (9.6) follows from the first rule.
// Not a property: out_data may change while out_valid && !out_ready (the arbiter is not locked until the
// first item leaves), so a consumer must sample only on the handshake.
module fv_sw_xbar #(
    parameter int N = 4,
    parameter int W = 4,
    localparam int DW = $clog2(N)
) (
    input logic                 clk,
    input logic                 rst_n,
    input logic [N-1:0]         in_valid,
    input logic [N-1:0][W-1:0]  in_data,
    input logic [N-1:0][DW-1:0] in_dst,
    input logic [N-1:0]         in_last,
    input logic [N-1:0]         out_ready
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);

  logic [N-1:0]        in_ready, out_valid;
  logic [N-1:0][W-1:0] out_data;
  sw_xbar #(.N(N), .W(W)) u_dut (
      .clk, .rst_n, .in_valid, .in_ready, .in_data, .in_dst, .in_last, .out_valid, .out_ready, .out_data);

  // per ingress: in the middle of a packet, and to which egress
  logic [N-1:0]         mid_q;
  logic [N-1:0][DW-1:0] dst_q;
  logic [N-1:0]         take;
  assign take = in_valid & in_ready;
  // from[e][i]: egress e takes an item of ingress i in this cycle
  logic [N-1:0][N-1:0] from;
  // busy[e][i]: ingress i is in the middle of a packet to egress e
  logic [N-1:0][N-1:0] busy;

  for (genvar i = 0; i < N; i++) begin : g_i
    always @(*) begin
      assume (int'(in_dst[i]) < N);
      if (!init_q && mid_q[i]) assume (in_dst[i] == dst_q[i]);
    end
    always @(posedge clk) begin
      if (!rst_n) mid_q[i] <= 1'b0;
      else if (take[i]) begin
        mid_q[i] <= !in_last[i];
        dst_q[i] <= in_dst[i];
      end
    end
    always @(*) if (!init_q && rst_n) p_ready : assert (!in_ready[i] || (in_valid[i] && out_ready[in_dst[i]]));
  end

  for (genvar e = 0; e < N; e++) begin : g_e
    logic [N-1:0] want;
    for (genvar i = 0; i < N; i++) begin : g_i
      assign from[e][i] = take[i] && in_dst[i] == DW'(e);
      assign busy[e][i] = mid_q[i] && dst_q[i] == DW'(e);
      assign want[i]    = in_valid[i] && in_dst[i] == DW'(e);

      // packets of other ingresses that started at e while a packet start of i was waiting for it
      int wait_q;
      logic waiting;
      int   gap;
      assign waiting = want[i] && !mid_q[i];
      assign gap = (i >= int'(u_dut.ptr_q[e])) ? i - int'(u_dut.ptr_q[e]) : i + N - int'(u_dut.ptr_q[e]);
      always @(posedge clk) begin
        if (!rst_n || !waiting || from[e][i]) wait_q <= 0;
        else if (|from[e] && busy[e] == '0) wait_q <= wait_q + 1;
      end
      always @(*) begin
        if (!init_q && rst_n) begin
          p_data : assert (!from[e][i] || out_data[e] == in_data[i]);
          p_contig : assert (!from[e][i] || busy[e] == '0 || busy[e][i]);
          // the count lags the withdrawal of an item by one cycle, hence the guard
          p_fair : assert (!waiting || wait_q <= N - 1);
          // helper invariants: round-robin distance bounds the wait; the lock is the packet in progress
          h_fair : assert (wait_q >= 0 && wait_q + gap <= N - 1);
          h_lock : assert (busy[e][i] == (u_dut.lock_q[e] && int'(u_dut.own_q[e]) == i));
        end
      end
    end
    always @(*) begin
      if (!init_q && rst_n) begin
        p_one : assert ((from[e] & (from[e] - N'(1))) == '0);
        p_xfer : assert ((out_valid[e] && out_ready[e]) == (|from[e]));
        p_work : assert (out_valid[e] == (busy[e] != '0 ? |(busy[e] & in_valid) : |want));
        h_ptr : assert (int'(u_dut.ptr_q[e]) < N && int'(u_dut.own_q[e]) < N);
      end
    end
  end

  always @(*) begin
    if (!init_q && rst_n) begin
      c_parallel : cover (&(out_valid & out_ready));
      c_waited : cover (from[0][0] && g_e[0].g_i[0].wait_q == N - 1);
      c_mid : cover (busy[1][0] && g_e[1].want == N'(3) && from[1][0]);
    end
  end
endmodule
