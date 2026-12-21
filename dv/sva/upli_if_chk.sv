// Reusable SVA protocol checker wrapper for one UPLI interface (CS 2.6, 2.7.8, 4.1, 4.3).
// Wraps upli_conn_chk and four upli_credit_chk instances (Req, OrigData, RdRsp, WrRsp).
module upli_if_chk
  import ualink_pkg::*;
#(
    parameter int CNT_W     = 10,
    parameter int INIT_HOLD = 2
) (
    input logic           clk,
    input logic           rst_n,
    input logic           orig_clk_req,
    input logic           orig_clk_ack,
    input logic           comp_clk_req,
    input logic           comp_clk_ack,
    input logic           req_vld,
    input upli_req_t      req,
    input logic           orig_vld,
    input upli_origdata_t orig,
    input upli_credit_t   req_cr,
    input upli_credit_t   orig_cr,
    input logic           rd_vld,
    input upli_rdrsp_t    rd,
    input logic           wr_vld,
    input upli_wrrsp_t    wr,
    input upli_credit_t   rd_cr,
    input upli_credit_t   wr_cr
);
  logic orig_out, comp_out, full;
  assign orig_out = orig_clk_req && comp_clk_ack;
  assign comp_out = comp_clk_req && orig_clk_ack;
  assign full     = orig_out && comp_out;

  upli_conn_chk u_conn_chk (
      .clk, .rst_n,
      .orig_clk_req, .comp_clk_ack,
      .comp_clk_req, .orig_clk_ack
  );

  /* verilator lint_off PINCONNECTEMPTY */
  upli_credit_chk #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_req_chk (
      .clk, .rst_n, .credit_en(comp_out), .beat_en(full),
      .cr_vld(req_cr.vld), .cr_pool(req_cr.pool), .cr_vc(req_cr.vc), .cr_num(req_cr.num),
      .cr_init_done(req_cr.init_done),
      .beat_vld(req_vld), .beat_port(req.port_id), .beat_vc(req.vc), .beat_pool(req.pool),
      .shadow_cnt(), .shadow_hold()
  );
  upli_credit_chk #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_orig_chk (
      .clk, .rst_n, .credit_en(comp_out), .beat_en(full),
      .cr_vld(orig_cr.vld), .cr_pool(orig_cr.pool), .cr_vc(orig_cr.vc), .cr_num(orig_cr.num),
      .cr_init_done(orig_cr.init_done),
      .beat_vld(orig_vld), .beat_port(orig.port_id), .beat_vc(orig.vc), .beat_pool(orig.pool),
      .shadow_cnt(), .shadow_hold()
  );
  upli_credit_chk #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_rd_chk (
      .clk, .rst_n, .credit_en(orig_out), .beat_en(full),
      .cr_vld(rd_cr.vld), .cr_pool(rd_cr.pool), .cr_vc(rd_cr.vc), .cr_num(rd_cr.num),
      .cr_init_done(rd_cr.init_done),
      .beat_vld(rd_vld), .beat_port(rd.port_id), .beat_vc(rd.vc), .beat_pool(rd.pool),
      .shadow_cnt(), .shadow_hold()
  );
  upli_credit_chk #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_wr_chk (
      .clk, .rst_n, .credit_en(orig_out), .beat_en(full),
      .cr_vld(wr_cr.vld), .cr_pool(wr_cr.pool), .cr_vc(wr_cr.vc), .cr_num(wr_cr.num),
      .cr_init_done(wr_cr.init_done),
      .beat_vld(wr_vld), .beat_port(wr.port_id), .beat_vc(wr.vc), .beat_pool(wr.pool),
      .shadow_cnt(), .shadow_hold()
  );
  /* verilator lint_on PINCONNECTEMPTY */

  logic unused;
  assign unused = ^{req, orig, rd, wr};
endmodule
