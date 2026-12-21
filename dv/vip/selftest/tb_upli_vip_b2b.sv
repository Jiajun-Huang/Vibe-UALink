// VIP self-test harness: one UPLI interface (prefix u_) with no DUT. The VIP's Originator and Completer
// agents drive it from cocotb; the RTL protocol checkers (dv/sva) watch it, so the VIP's Python checks and
// the SVA cross-check each other, and the parity the VIP drives (Python, ualink_vip.upli.rules) is checked
// against the RTL parity functions of ualink_pkg. CHK = 0 leaves the checkers out (negative tests, where
// the VIP injects violations on purpose and the Python monitor must catch them).
module tb_upli_vip_b2b
  import ualink_pkg::*;
#(
    parameter bit CHK = 1'b1
) (
    input logic clk,
    input logic rst_n
);
  logic           u_orig_clk_req, u_orig_clk_ack, u_comp_clk_req, u_comp_clk_ack;
  logic           u_req_vld, u_orig_vld, u_rd_vld, u_wr_vld;
  upli_req_t      u_req;
  upli_origdata_t u_orig;
  upli_rdrsp_t    u_rd;
  upli_wrrsp_t    u_wr;
  upli_credit_t   u_req_cr, u_orig_cr, u_rd_cr, u_wr_cr;
  // parity (CS 3.1.1), layout as rtl/upli/upli_parity.sv; credit returns: {ctl, vld}
  logic [2:0]     u_req_par;
  logic [10:0]    u_orig_par;
  logic [9:0]     u_rd_par;
  logic [1:0]     u_wr_par;
  logic [1:0]     u_req_cr_par, u_orig_cr_par, u_rd_cr_par, u_wr_cr_par;

  if (CHK) begin : g_chk
    upli_if_chk #(.CNT_W(10), .INIT_HOLD(2)) u_if_chk (
        .clk, .rst_n,
        .orig_clk_req(u_orig_clk_req), .orig_clk_ack(u_orig_clk_ack),
        .comp_clk_req(u_comp_clk_req), .comp_clk_ack(u_comp_clk_ack),
        .req_vld(u_req_vld), .req(u_req), .orig_vld(u_orig_vld), .orig(u_orig),
        .req_cr(u_req_cr), .orig_cr(u_orig_cr),
        .rd_vld(u_rd_vld), .rd(u_rd), .wr_vld(u_wr_vld), .wr(u_wr),
        .rd_cr(u_rd_cr), .wr_cr(u_wr_cr)
    );

    // the VIP's parity encoding equals the RTL's
    function automatic logic [1:0] cr_par(upli_credit_t c);
      return {(|c.vld) & credit_parity(c), ^c.vld};
    endfunction
    a_req_par: assert property (@(posedge clk) disable iff (!rst_n)
        u_req_par == {req_addr_parity(u_req) & u_req_vld, req_parity(u_req) & u_req_vld, u_req_vld});
    a_orig_par: assert property (@(posedge clk) disable iff (!rst_n)
        u_orig_par[0] == u_orig_vld && (!u_orig_vld || u_orig_par[10:1] ==
        {origdata_parity(u_orig), origdata_byte_en_parity(u_orig), origdata_fields_parity(u_orig)}));
    a_rd_par: assert property (@(posedge clk) disable iff (!rst_n)
        u_rd_par[0] == u_rd_vld && (!u_rd_vld || u_rd_par[9:1] == {rdrsp_data_parity(u_rd), rdrsp_parity(u_rd)}));
    a_wr_par: assert property (@(posedge clk) disable iff (!rst_n)
        u_wr_par == {wrrsp_parity(u_wr) & u_wr_vld, u_wr_vld});
    a_cr_par: assert property (@(posedge clk) disable iff (!rst_n)
        u_req_cr_par == cr_par(u_req_cr) && u_orig_cr_par == cr_par(u_orig_cr) &&
        u_rd_cr_par == cr_par(u_rd_cr) && u_wr_cr_par == cr_par(u_wr_cr));
  end
endmodule
