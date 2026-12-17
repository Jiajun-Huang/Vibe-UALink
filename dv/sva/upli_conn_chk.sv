// Protocol checker: UPLI connection handshake (spec 4.1, 4.3).
// Immediate assertions in a clocked block: checked by Verilator (--assert) and SymbiYosys.
module upli_conn_chk (
    input logic clk,
    input logic rst_n,
    input logic orig_clk_req,
    input logic comp_clk_ack,
    input logic comp_clk_req,
    input logic orig_clk_ack
);
  logic       live_q;
  logic [3:0] prev_q;
  logic [3:0] cur;
  assign cur = {orig_clk_req, comp_clk_ack, comp_clk_req, orig_clk_ack};

  always @(posedge clk) begin
    if (!rst_n) begin
      live_q <= 1'b0;
      prev_q <= '0;
    end else begin
      live_q <= 1'b1;
      prev_q <= cur;
    end
  end

  always @(posedge clk) begin
    if (rst_n) begin
      // *ClkReq / *ClkAck, once asserted, stay asserted until reset
      a_conn_hold : assert ((prev_q & ~cur) == 4'b0);
      // no reconnect attempt in the first cycle after reset deassertion
      a_req_after_reset : assert (live_q || (!orig_clk_req && !comp_clk_req));
      // an ack answers a request
      a_comp_ack_needs_req : assert (!comp_clk_ack || orig_clk_req);
      a_orig_ack_needs_req : assert (!orig_clk_ack || comp_clk_req);
    end
  end
endmodule
