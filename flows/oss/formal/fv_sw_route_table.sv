// Formal harness: Route Table of one switch port (spec 9.7) against a one-entry model of a symbolic ID.
//
// Free inputs: reset, every write, every lookup, and the watched Destination Accelerator ID (constant, any of
// the 1024 values), so the result holds for every entry. Proven by k-induction:
//   after reset every lookup denies; an entry allows and names an egress exactly as last written
//   an ID beyond the table denies; an entry naming a station or port the switch does not have denies
module fv_sw_route_table #(
    parameter int ENTRIES = 64,
    parameter int NS      = 3,
    parameter int NP      = 4,
    parameter int NL      = 3,
    localparam int GW     = $clog2(NS * NP)
) (
    input logic               clk,
    input logic               rst_n,
    input logic               we,
    input logic [9:0]         widx,
    input logic               wallow,
    input logic [7:0]         wstation,
    input logic [1:0]         wport,
    input logic [NL-1:0][9:0] ridx,
    input logic [9:0]         sym
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);
  logic [9:0] sym_q;
  always @(posedge clk) sym_q <= sym;
  always @(*) if (!init_q) assume (sym == sym_q);

  logic [NL-1:0]         rallow;
  logic [NL-1:0][GW-1:0] regress;
  sw_route_table #(.ENTRIES(ENTRIES), .NS(NS), .NP(NP), .NL(NL)) u_dut (
      .clk, .rst_n, .we, .widx, .wallow, .wstation, .wport, .ridx, .rallow, .regress);

  logic       m_allow_q;
  logic [7:0] m_station_q;
  logic [1:0] m_port_q;
  always @(posedge clk) begin
    if (!rst_n) m_allow_q <= 1'b0;
    else if (we && widx == sym) begin
      m_allow_q   <= wallow;
      m_station_q <= wstation;
      m_port_q    <= wport;
    end
  end
  logic ok;
  assign ok = m_allow_q && int'(sym) < ENTRIES && int'(m_station_q) < NS && int'(m_port_q) < NP;

  // helper invariant: the table entry of the watched ID follows the model
  localparam int IW = $clog2(ENTRIES);
  always @(*) begin
    if (!init_q && rst_n && int'(sym) < ENTRIES) begin
      h_allow : assert (u_dut.allow_q[IW'(sym)] == ok);
      h_egress : assert (!ok || int'(u_dut.egress_q[IW'(sym)]) == int'(m_station_q) * NP + int'(m_port_q));
    end
  end

  for (genvar l = 0; l < NL; l++) begin : g_l
    always @(*) begin
      if (!init_q && rst_n && ridx[l] == sym) begin
        p_allow : assert (rallow[l] == ok);
        p_egress : assert (!ok || int'(regress[l]) == int'(m_station_q) * NP + int'(m_port_q));
      end
    end
  end
  always @(*) begin
    if (!init_q && rst_n) begin
      c_allow : cover (rallow[0] && ridx[0] == sym && int'(regress[0]) == NS * NP - 1);
      c_beyond : cover (ENTRIES == 1024 || int'(sym) >= ENTRIES && m_allow_q && ridx[0] == sym);
      c_bad_station : cover (m_allow_q && int'(sym) < ENTRIES && int'(m_station_q) == NS && ridx[0] == sym);
    end
  end
endmodule
