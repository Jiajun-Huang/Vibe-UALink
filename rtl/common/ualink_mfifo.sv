// Multi-port synchronous FIFO.
//
// Write side: NIN lanes; every lane with in_valid set is written in one cycle, in lane
// order (lanes need not be contiguous). The writer checks `space`; lanes that do not
// fit are dropped and flagged on `overflow`.
// Read side: out_data[i] is entry i from the head (valid while i < count). Up to NOUT
// entries are popped per cycle; pop must not exceed count. DEPTH must be a power of 2.
module ualink_mfifo #(
    parameter int W     = 8,
    parameter int DEPTH = 8,
    parameter int NIN   = 1,
    parameter int NOUT  = 1,
    localparam int CW   = $clog2(DEPTH + 1),
    localparam int PW   = $clog2(NOUT + 1)
) (
    input  logic                     clk,
    input  logic                     rst_n,
    input  logic [NIN-1:0]           in_valid,
    input  logic [NIN-1:0][W-1:0]    in_data,
    output logic [CW-1:0]            space,
    output logic                     overflow,
    output logic [NOUT-1:0][W-1:0]   out_data,
    output logic [CW-1:0]            count,
    input  logic [PW-1:0]            pop
);
  localparam int AW = $clog2(DEPTH);
  if ((1 << AW) != DEPTH || DEPTH < 2 || NOUT > DEPTH) begin : g_bad_param
    $error("ualink_mfifo: DEPTH must be a power of 2, >= 2 and >= NOUT");
  end

  logic [DEPTH-1:0][W-1:0] mem_q;
  logic [AW-1:0]           rd_q;
  logic [AW-1:0]           wr_q;
  logic [CW-1:0]           cnt_q;

  // lane -> slot offset (prefix count of valid lanes)
  logic [NIN-1:0][CW-1:0]  off;
  logic [CW:0]             npush_all;
  logic [CW-1:0]           npush;
  always_comb begin
    npush_all = '0;
    for (int i = 0; i < NIN; i++) begin
      off[i] = npush_all[CW-1:0];
      if (in_valid[i]) npush_all = npush_all + (CW + 1)'(1);
    end
  end

  assign space    = CW'(DEPTH) - cnt_q;
  assign overflow = (npush_all > {1'b0, space});
  assign npush    = overflow ? space : npush_all[CW-1:0];
  assign count    = cnt_q;

  for (genvar i = 0; i < NOUT; i++) begin : g_out
    assign out_data[i] = mem_q[rd_q + AW'(i)];
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      rd_q  <= '0;
      wr_q  <= '0;
      cnt_q <= '0;
    end else begin
      for (int i = 0; i < NIN; i++) begin
        if (in_valid[i] && off[i] < space) mem_q[wr_q + AW'(off[i])] <= in_data[i];
      end
      wr_q  <= wr_q + AW'(npush);
      rd_q  <= rd_q + AW'(pop);
      cnt_q <= cnt_q + npush - CW'(pop);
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
