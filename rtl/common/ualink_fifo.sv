// Synchronous register FIFO with a look-ahead port and a 0/1/2-entry pop.
//
// out_data/out_valid is the head; out_data1/out_valid1 is the entry behind it.
// pop must not exceed the number of valid entries. DEPTH must be a power of 2.
module ualink_fifo #(
    parameter int W     = 8,
    parameter int DEPTH = 4
) (
    input  logic                       clk,
    input  logic                       rst_n,
    input  logic                       in_valid,
    output logic                       in_ready,
    input  logic [W-1:0]               in_data,
    output logic                       out_valid,
    output logic [W-1:0]               out_data,
    output logic                       out_valid1,
    output logic [W-1:0]               out_data1,
    input  logic [1:0]                 pop,
    output logic [$clog2(DEPTH+1)-1:0] count
);
  localparam int AW = $clog2(DEPTH);
  localparam int CW = $clog2(DEPTH + 1);
  if ((1 << AW) != DEPTH || DEPTH < 2) begin : g_bad_depth
    $error("ualink_fifo: DEPTH must be a power of 2 and >= 2");
  end

  logic [DEPTH-1:0][W-1:0] mem_q;
  logic [AW-1:0]           rd_q;
  logic [AW-1:0]           wr_q;
  logic [CW-1:0]           cnt_q;
  logic                    push;

  assign in_ready   = (cnt_q != CW'(DEPTH));
  assign push       = in_valid && in_ready;
  assign out_valid  = (cnt_q != '0);
  assign out_valid1 = (cnt_q > CW'(1));
  assign out_data   = mem_q[rd_q];
  assign out_data1  = mem_q[rd_q + AW'(1)];
  assign count      = cnt_q;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      rd_q  <= '0;
      wr_q  <= '0;
      cnt_q <= '0;
    end else begin
      if (push) begin
        mem_q[wr_q] <= in_data;
        wr_q        <= wr_q + AW'(1);
      end
      rd_q  <= rd_q + AW'(pop);
      cnt_q <= cnt_q + CW'(push) - CW'(pop);
    end
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      a_pop_le_count : assert (CW'(pop) <= cnt_q);
    end
  end
`endif
endmodule
