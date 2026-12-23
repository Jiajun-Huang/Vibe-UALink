// Formal harness: ualink_fifo against a queue model (order, no loss, no duplication, flags).
//
// Free inputs: reset, push, data and pop. Contract of the user: pop 0..2, never more than count.
// Proven by k-induction: count / in_ready / out_valid* follow the model and the two visible entries are the
// model's two oldest. W is small because the FIFO never looks at the data.
module fv_ualink_fifo #(
    parameter int W     = 4,
    parameter int DEPTH = 8
) (
    input logic         clk,
    input logic         rst_n,
    input logic         in_valid,
    input logic [W-1:0] in_data,
    input logic [1:0]   pop
);
  localparam int AW = $clog2(DEPTH);
  localparam int CW = $clog2(DEPTH + 1);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);

  logic          in_ready, out_valid, out_valid1;
  logic [W-1:0]  out_data, out_data1;
  logic [CW-1:0] count;
  ualink_fifo #(.W(W), .DEPTH(DEPTH)) u_dut (
      .clk, .rst_n, .in_valid, .in_ready, .in_data, .out_valid, .out_data, .out_valid1, .out_data1, .pop, .count);

  // model: entry 0 is the oldest
  logic [DEPTH-1:0][W-1:0] m_q;
  int                      n_q;
  logic                    push;
  assign push = in_valid && n_q != DEPTH;
  always @(*) assume (pop <= 2'd2 && int'(pop) <= n_q);
  always @(posedge clk) begin
    if (!rst_n) n_q <= 0;
    else n_q <= n_q + int'(push) - int'(pop);
  end
  for (genvar i = 0; i < DEPTH; i++) begin : g_m
    always @(posedge clk) begin
      if (push && i + int'(pop) == n_q) m_q[i] <= in_data;
      else if (i + int'(pop) < DEPTH) m_q[i] <= m_q[AW'(unsigned'(i + int'(pop)))];
    end
    // helper invariant: the storage holds the model's entries
    always @(*) if (!init_q && rst_n) p_entry : assert (i >= n_q || u_dut.mem_q[u_dut.rd_q + AW'(i)] == m_q[i]);
  end

  always @(*) begin
    if (!init_q && rst_n) begin
      p_range : assert (n_q >= 0 && n_q <= DEPTH);
      p_count : assert (int'(count) == n_q);
      p_ptr : assert (u_dut.wr_q == u_dut.rd_q + AW'(n_q));
      p_ready : assert (in_ready == (n_q != DEPTH));
      p_valid : assert (out_valid == (n_q > 0) && out_valid1 == (n_q > 1));
      p_head : assert (!out_valid || out_data == m_q[0]);
      p_next : assert (!out_valid1 || out_data1 == m_q[1]);
      c_full : cover (n_q == DEPTH && u_dut.rd_q != '0);
      c_pop2_push : cover (pop == 2'd2 && push && n_q == 2);
    end
  end
endmodule
