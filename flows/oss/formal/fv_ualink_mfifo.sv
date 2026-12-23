// Formal harness: ualink_mfifo (several lanes in, several entries out) against a queue model.
//
// Free inputs: reset, lane valids, data and pop. Contract of the user: pop <= min(count, NOUT). Writing more
// lanes than fit is allowed: the lanes that do not fit are dropped, last lanes first, and flagged.
// Proven by k-induction: count / space / overflow follow the model, and visible entry i is the model's i-th
// oldest, i.e. lanes are stored in lane order without gaps, loss or duplication.
module fv_ualink_mfifo #(
    parameter int W     = 3,
    parameter int DEPTH = 8,
    parameter int NIN   = 3,
    parameter int NOUT  = 2,
    localparam int PW   = $clog2(NOUT + 1)
) (
    input logic                  clk,
    input logic                  rst_n,
    input logic [NIN-1:0]        in_valid,
    input logic [NIN-1:0][W-1:0] in_data,
    input logic [PW-1:0]         pop
);
  localparam int AW = $clog2(DEPTH);
  localparam int CW = $clog2(DEPTH + 1);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);

  logic [CW-1:0]          space, count;
  logic                   overflow;
  logic [NOUT-1:0][W-1:0] out_data;
  ualink_mfifo #(.W(W), .DEPTH(DEPTH), .NIN(NIN), .NOUT(NOUT)) u_dut (
      .clk, .rst_n, .in_valid, .in_data, .space, .overflow, .out_data, .count, .pop);

  // model: entry 0 is the oldest. The writes append to it one lane at a time, then the pops shift it.
  logic [DEPTH-1:0][W-1:0] m_q, m_w;
  int                      n_q, n_w;
  logic                    drop;
  always @(*) assume (int'(pop) <= NOUT && int'(pop) <= n_q);
  always_comb begin
    m_w  = m_q;
    n_w  = n_q;
    drop = 1'b0;
    for (int l = 0; l < NIN; l++) begin
      if (in_valid[l]) begin
        if (n_w < DEPTH) begin
          m_w[AW'(unsigned'(n_w))] = in_data[l];
          n_w = n_w + 1;
        end else begin
          drop = 1'b1;
        end
      end
    end
  end
  always @(posedge clk) begin
    if (!rst_n) n_q <= 0;
    else n_q <= n_w - int'(pop);
  end
  for (genvar i = 0; i < DEPTH; i++) begin : g_m
    always @(posedge clk) if (i + int'(pop) < DEPTH) m_q[i] <= m_w[AW'(unsigned'(i + int'(pop)))];
    // helper invariant: the storage holds the model's entries
    always @(*) if (!init_q && rst_n) p_entry : assert (i >= n_q || u_dut.mem_q[u_dut.rd_q + AW'(i)] == m_q[i]);
  end
  for (genvar i = 0; i < NOUT; i++) begin : g_o
    always @(*) if (!init_q && rst_n) p_out : assert (i >= n_q || out_data[i] == m_q[i]);
  end

  always @(*) begin
    if (!init_q && rst_n) begin
      p_range : assert (n_q >= 0 && n_q <= DEPTH);
      p_count : assert (int'(count) == n_q && int'(space) == DEPTH - n_q);
      p_ptr : assert (u_dut.wr_q == u_dut.rd_q + AW'(n_q));
      p_ovf : assert (overflow == drop);
      c_last_fit : cover (in_valid[0] && in_valid[NIN-1] && n_w == DEPTH && !overflow);
      c_ovf : cover (overflow && u_dut.rd_q != '0);
    end
  end
endmodule
