// Route Table of one switch port (CS 9.7, 9.7.1): indexed by the 10-bit Destination Accelerator ID,
// each entry allows or denies routing and names the egress Station and Port. All entries deny after
// reset. IDs beyond the table, and entries naming a station or port the switch does not have, deny.
// NL lookups per cycle (one per channel that routes on this port).
module sw_route_table #(
    parameter int ENTRIES = 64,     // >= number of switch ports (9.7), <= 1024
    parameter int NS      = 4,      // stations
    parameter int NP      = 4,      // ports per station (bifurcation)
    parameter int NL      = 3,
    localparam int GW     = (NS * NP > 1) ? $clog2(NS * NP) : 1
) (
    input  logic                  clk,
    input  logic                  rst_n,
    input  logic                  we,
    input  logic [9:0]            widx,
    input  logic                  wallow,
    input  logic [7:0]            wstation,
    input  logic [1:0]            wport,
    input  logic [NL-1:0][9:0]    ridx,
    output logic [NL-1:0]         rallow,
    output logic [NL-1:0][GW-1:0] regress      // station * NP + port
);
  localparam int N  = NS * NP;
  localparam int IW = (ENTRIES > 1) ? $clog2(ENTRIES) : 1;
  if (ENTRIES < N || ENTRIES > 1024) begin : g_bad_entries
    $error("sw_route_table: ENTRIES must be >= NS * NP and <= 1024");
  end

  logic [ENTRIES-1:0]         allow_q;
  logic [ENTRIES-1:0][GW-1:0] egress_q;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      allow_q  <= '0;
      egress_q <= '0;
    end else if (we && int'(widx) < ENTRIES) begin
      allow_q[widx[IW-1:0]]  <= wallow && int'(wstation) < NS && int'(wport) < NP;
      egress_q[widx[IW-1:0]] <= GW'(int'(wstation) * NP + int'(wport));
    end
  end

  always_comb begin
    for (int l = 0; l < NL; l++) begin
      rallow[l]  = 1'b0;
      regress[l] = '0;
      if (int'(ridx[l]) < ENTRIES) begin
        rallow[l]  = allow_q[ridx[l][IW-1:0]];
        regress[l] = egress_q[ridx[l][IW-1:0]];
      end
    end
  end
endmodule
