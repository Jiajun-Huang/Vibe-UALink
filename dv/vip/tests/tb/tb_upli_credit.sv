// cocotb testbench: one UPLI channel (Req) between an Originator and a Completer.
//
//   Originator: upli_conn (WAIT_FOR_PEER=0) + upli_credit_sender
//   Completer : upli_conn (WAIT_FOR_PEER=COMP_WAIT) + upli_credit_receiver
//   plus a standalone upli_tdm and, when CHK=1, the protocol checkers.
//
// The Python test drives beats and buffer frees and scoreboards against ualink.upli.
module tb_upli_credit #(
    parameter int POOL_BUFS = 6,
    parameter int VC_BUFS   = 2,
    parameter int NUM_VC    = 3,
    parameter int CNT_W     = 8,
    parameter int INIT_HOLD = 3,
    parameter upli_cfg_pkg::upli_bufs_t BUFS = upli_cfg_pkg::upli_bufs_same(POOL_BUFS, VC_BUFS, NUM_VC),
    parameter bit COMP_WAIT = 1'b1,
    parameter bit CHK       = 1'b1
) (
    input  logic                       clk,
    input  logic                       rst_n,
    // connection control
    input  logic                       orig_start,
    input  logic                       orig_ready,
    input  logic                       comp_start,
    input  logic                       comp_ready,
    output logic                       orig_clk_req,
    output logic                       orig_clk_ack,
    output logic                       comp_clk_req,
    output logic                       comp_clk_ack,
    output logic                       orig_credit_en,
    output logic                       orig_beat_en,
    output logic                       comp_credit_en,
    output logic                       comp_beat_en,
    // Req channel beats (Originator -> Completer)
    input  logic                       beat_vld,
    input  logic [1:0]                 beat_port,
    input  logic [1:0]                 beat_vc,
    input  logic                       beat_pool,
    // Completer buffer frees
    input  logic [3:0]                 free_vld,
    input  logic [3:0]                 free_pool,
    input  logic [3:0][1:0]            free_vc,
    // credit return bus (Completer -> Originator)
    output logic [3:0]                 cr_vld,
    output logic [3:0]                 cr_pool,
    output logic [3:0][1:0]            cr_vc,
    output logic [3:0][1:0]            cr_num,
    output logic [3:0]                 cr_init_done,
    // sender / receiver status
    output logic [3:0]                 init_complete,
    output logic [3:0][CNT_W-1:0]      pool_cnt,
    output logic [3:0][3:0][CNT_W-1:0] vc_cnt,
    output logic [3:0]                 snd_err,
    output logic [3:0]                 rcv_err,
    // standalone TDM tracker
    input  logic [1:0]                 tdm_mask,
    input  logic                       tdm_lock_vld,
    input  logic [1:0]                 tdm_lock_port,
    input  logic                       tdm_chk_vld,
    input  logic [1:0]                 tdm_chk_port,
    output logic                       tdm_locked,
    output logic [1:0]                 tdm_phase,
    output logic                       tdm_err
);
  upli_conn #(.WAIT_FOR_PEER(1'b0)) u_orig_conn (
      .clk, .rst_n, .start_i(orig_start), .ready_i(orig_ready),
      .req_o(orig_clk_req), .ack_o(orig_clk_ack), .peer_req_i(comp_clk_req), .peer_ack_i(comp_clk_ack),
      .credit_en_o(orig_credit_en), .beat_en_o(orig_beat_en)
  );

  upli_conn #(.WAIT_FOR_PEER(COMP_WAIT)) u_comp_conn (
      .clk, .rst_n, .start_i(comp_start), .ready_i(comp_ready),
      .req_o(comp_clk_req), .ack_o(comp_clk_ack), .peer_req_i(orig_clk_req), .peer_ack_i(orig_clk_ack),
      .credit_en_o(comp_credit_en), .beat_en_o(comp_beat_en)
  );

  /* verilator lint_off PINCONNECTEMPTY */
  upli_credit_sender #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_snd (
      .clk, .rst_n, .cr_vld, .cr_pool, .cr_vc, .cr_num, .cr_init_done,
      .beat_vld, .beat_port, .beat_vc, .beat_pool,
      .init_complete, .pool_cnt, .vc_cnt, .err(snd_err), .err_ev()
  );

  upli_credit_receiver #(.NUM_VC(NUM_VC), .CNT_W(CNT_W), .BUFS(BUFS)) u_rcv (
      .clk, .rst_n, .credit_en(comp_credit_en),
      .beat_vld, .beat_port, .beat_vc, .beat_pool,
      .free_vld, .free_pool, .free_vc,
      .cr_vld, .cr_pool, .cr_vc, .cr_num, .cr_init_done,
      .err(rcv_err), .err_ev(), .dbg_pend(), .dbg_grant()
  );

  upli_tdm u_tdm (
      .clk, .rst_n, .port_mask(tdm_mask),
      .lock_vld(tdm_lock_vld), .lock_port(tdm_lock_port), .chk_vld(tdm_chk_vld), .chk_port(tdm_chk_port),
      .locked(tdm_locked), .phase(tdm_phase), .err(tdm_err), .err_ev()
  );
  /* verilator lint_on PINCONNECTEMPTY */

  if (CHK) begin : g_chk
    upli_conn_chk u_conn_chk (
        .clk, .rst_n, .orig_clk_req, .comp_clk_ack, .comp_clk_req, .orig_clk_ack
    );
    /* verilator lint_off PINCONNECTEMPTY */
    upli_credit_chk #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_credit_chk (
        .clk, .rst_n, .credit_en(comp_credit_en), .beat_en(orig_beat_en),
        .cr_vld, .cr_pool, .cr_vc, .cr_num, .cr_init_done,
        .beat_vld, .beat_port, .beat_vc, .beat_pool,
        .shadow_cnt(), .shadow_hold()
    );
    /* verilator lint_on PINCONNECTEMPTY */
  end
endmodule
