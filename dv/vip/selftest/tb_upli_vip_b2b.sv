// VIP self-test harness: one UPLI interface (prefix u_) with no DUT. The VIP's Originator and Completer
// agents drive it from cocotb; the RTL protocol checkers (dv/sva) watch it, so the VIP's Python checks and
// the SVA cross-check each other. CHK = 0 leaves the checkers out (negative tests, where the VIP injects
// violations on purpose and the Python monitor must catch them).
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

  if (CHK) begin : g_chk
    logic orig_out, comp_out, full;
    assign orig_out = u_orig_clk_req && u_comp_clk_ack;   // Originator may return credits
    assign comp_out = u_comp_clk_req && u_orig_clk_ack;   // Completer may return credits
    assign full     = orig_out && comp_out;

    upli_conn_chk u_conn_chk (
        .clk, .rst_n, .orig_clk_req(u_orig_clk_req), .comp_clk_ack(u_comp_clk_ack),
        .comp_clk_req(u_comp_clk_req), .orig_clk_ack(u_orig_clk_ack)
    );

`define CR_CHK(NAME, CR, CR_EN, VLD, PORT, VC, POOL) \
    upli_credit_chk #(.CNT_W(10), .INIT_HOLD(2)) NAME ( \
        .clk, .rst_n, .credit_en(CR_EN), .beat_en(full), \
        .cr_vld(CR.vld), .cr_pool(CR.pool), .cr_vc(CR.vc), .cr_num(CR.num), .cr_init_done(CR.init_done), \
        .beat_vld(VLD), .beat_port(PORT), .beat_vc(VC), .beat_pool(POOL), \
        .shadow_cnt(), .shadow_hold() \
    );
    /* verilator lint_off PINCONNECTEMPTY */
    `CR_CHK(u_req_chk, u_req_cr, comp_out, u_req_vld, u_req.port_id, u_req.vc, u_req.pool)
    `CR_CHK(u_orig_chk, u_orig_cr, comp_out, u_orig_vld, u_orig.port_id, u_orig.vc, u_orig.pool)
    `CR_CHK(u_rd_chk, u_rd_cr, orig_out, u_rd_vld, u_rd.port_id, u_rd.vc, u_rd.pool)
    `CR_CHK(u_wr_chk, u_wr_cr, orig_out, u_wr_vld, u_wr.port_id, u_wr.vc, u_wr.pool)
    /* verilator lint_on PINCONNECTEMPTY */
`undef CR_CHK
  end
endmodule
