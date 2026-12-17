// N x N packet crossbar of the switch core (CS 9.4, 9.5).
//
// Every ingress presents a stream of items, each with its egress (in_dst) and an end-of-packet mark
// (in_last). An egress picks a packet by round robin over the ingresses that want it (starvation-free,
// 9.5) and then stays with that ingress until the packet's last item, so a packet's items leave
// contiguous (a write header and its data beats; the beats of one read response). Items of one ingress
// leave in order, so every ingress-egress pair keeps its order (9.6). An ingress wants one egress at a
// time; egresses are independent of each other.
module sw_xbar #(
    parameter int N = 4,
    parameter int W = 8,
    localparam int DW = (N > 1) ? $clog2(N) : 1
) (
    input  logic                  clk,
    input  logic                  rst_n,
    input  logic [N-1:0]          in_valid,
    output logic [N-1:0]          in_ready,
    input  logic [N-1:0][W-1:0]   in_data,
    input  logic [N-1:0][DW-1:0]  in_dst,
    input  logic [N-1:0]          in_last,
    output logic [N-1:0]          out_valid,
    input  logic [N-1:0]          out_ready,
    output logic [N-1:0][W-1:0]   out_data
);
  logic [N-1:0]          lock_q;   // egress in the middle of a packet
  logic [N-1:0][DW-1:0]  own_q;    // ... from this ingress
  logic [N-1:0][DW-1:0]  ptr_q;    // round-robin start
  logic [N-1:0][DW-1:0]  sel;
  logic [N-1:0]          sel_v;

  always_comb begin
    int idx;
    idx       = 0;
    sel_v     = '0;
    sel       = own_q;
    out_valid = '0;
    for (int e = 0; e < N; e++) begin
      if (lock_q[e]) begin
        sel_v[e] = in_valid[own_q[e]];
      end else begin
        for (int k = 0; k < N; k++) begin
          idx = int'(ptr_q[e]) + k;
          if (idx >= N) idx = idx - N;
          if (!sel_v[e] && in_valid[idx] && in_dst[idx] == DW'(e)) begin
            sel_v[e] = 1'b1;
            sel[e]   = DW'(idx);
          end
        end
      end
      out_valid[e] = sel_v[e];
      out_data[e]  = in_data[sel[e]];
    end
  end

  // separate block: in_ready depends on out_ready, which a receiver may derive from out_data
  always_comb begin
    in_ready = '0;
    for (int e = 0; e < N; e++) begin
      if (sel_v[e] && out_ready[e]) in_ready[sel[e]] = 1'b1;
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      lock_q <= '0;
      own_q  <= '0;
      ptr_q  <= '0;
    end else begin
      for (int e = 0; e < N; e++) begin
        if (out_valid[e] && out_ready[e]) begin
          lock_q[e] <= !in_last[sel[e]];
          own_q[e]  <= sel[e];
          if (!lock_q[e]) ptr_q[e] <= (int'(sel[e]) == N - 1) ? '0 : sel[e] + DW'(1);
        end
      end
    end
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      for (int e = 0; e < N; e++) begin
        // a packet in progress keeps its egress
        a_lock_dst : assert (!(lock_q[e] && in_valid[own_q[e]]) || in_dst[own_q[e]] == DW'(e));
      end
      for (int i = 0; i < N; i++) begin
        // an ingress is granted by at most its own egress
        a_ready_dst : assert (!in_ready[i] || (in_valid[i] && sel_v[in_dst[i]] && sel[in_dst[i]] == DW'(i)));
      end
    end
  end
`endif
endmodule
