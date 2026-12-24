// Configurable layer-by-layer B2B testbench (dv/vip/tests/b2b_tests.py).
//
// Parameters:
//   LAYER    0 = UPLI, 1 = TL, 2 = DL, 3 = RS, 4 = PL (PCS/FEC)
//   A_IS_IP  1 = side A is RTL IP, 0 = side A is Python VIP peer
//   B_IS_IP  1 = side B is RTL IP, 0 = side B is Python VIP peer
//
// Every (LAYER, A_IS_IP, B_IS_IP) configuration exposes the exact same four accelerator-side UPLI
// interfaces (a_o, a_c, b_o, b_c) guarded by upli_if_chk SVA, so the same pyuvm stimulus, scoreboard,
// and ordering checker run unchanged in vip2vip, vip2ip, and ip2ip modes at every layer.
module tb_layer_b2b
  import ualink_pkg::*;
  import rs_pkg::*;
#(
    parameter int LAYER          = 4,
    parameter bit A_IS_IP        = 1'b1,
    parameter bit B_IS_IP        = 1'b1,
    parameter int UPLI_REQ_POOL  = 2,
    parameter int UPLI_ORIG_POOL = 4,
    parameter int UPLI_RD_POOL   = 4,
    parameter int UPLI_WR_POOL   = 2,
    parameter int UPLI_VC        = 1,
    parameter int TL_REQ_Q       = 4,
    parameter int TL_RSP_Q       = 4,
    parameter int TL_REQ_DATA    = 8,
    parameter int TL_RSP_DATA    = 8,
    parameter int DL_REPLAY      = 16,
    parameter int DL_R2V         = 3,
    parameter int RS_AM_PERIOD   = 64,
    parameter int RS_RAM_PERIOD  = 2,
    parameter int RS_RM_PERIOD   = 32,
    parameter int RS_GROUP       = 2
) (
    input logic clk,
    input logic rst_n
);
  localparam int NP = 1;

`define DECL_SIDE(P) \
  /* Accelerator-side UPLI O & C */ \
  logic P``_o_orig_clk_req, P``_o_orig_clk_ack, P``_o_comp_clk_req, P``_o_comp_clk_ack; \
  logic P``_c_orig_clk_req, P``_c_orig_clk_ack, P``_c_comp_clk_req, P``_c_comp_clk_ack; \
  logic P``_o_req_vld, P``_o_orig_vld, P``_o_rd_vld, P``_o_wr_vld; \
  logic P``_c_req_vld, P``_c_orig_vld, P``_c_rd_vld, P``_c_wr_vld; \
  upli_req_t P``_o_req, P``_c_req; \
  upli_origdata_t P``_o_orig, P``_c_orig; \
  upli_rdrsp_t P``_o_rd, P``_c_rd; \
  upli_wrrsp_t P``_o_wr, P``_c_wr; \
  upli_credit_t P``_o_req_cr, P``_o_orig_cr, P``_o_rd_cr, P``_o_wr_cr; \
  upli_credit_t P``_c_req_cr, P``_c_orig_cr, P``_c_rd_cr, P``_c_wr_cr; \
  /* Layer 0 (UPLI) internal valid/ready ports */ \
  logic P``_u_tx_req_v, P``_u_tx_req_r, P``_u_tx_orig_v, P``_u_tx_orig_r; \
  logic P``_u_tx_rd_v, P``_u_tx_rd_r, P``_u_tx_wr_v, P``_u_tx_wr_r; \
  logic P``_u_rx_req_v, P``_u_rx_req_r, P``_u_rx_orig_v, P``_u_rx_orig_r; \
  logic P``_u_rx_rd_v, P``_u_rx_rd_r, P``_u_rx_wr_v, P``_u_rx_wr_r; \
  upli_req_t P``_u_tx_req, P``_u_rx_req; \
  upli_origdata_t P``_u_tx_orig, P``_u_rx_orig; \
  upli_rdrsp_t P``_u_tx_rd, P``_u_rx_rd; \
  upli_wrrsp_t P``_u_tx_wr, P``_u_rx_wr; \
  /* Layer 1 (TL) flit ports */ \
  logic P``_tl_tx_valid, P``_tl_tx_ready, P``_tl_tx_m0, P``_tl_tx_m1; \
  logic [511:0] P``_tl_tx_flit, P``_tl_rx_flit; \
  logic P``_tl_rx_valid, P``_tl_rx_m0, P``_tl_rx_m1; \
  /* Layer 2 (DL) App. B DL-PL ports */ \
  logic P``_tx_dp_active, P``_tx_dp_valid, P``_tx_dp_flit_start, P``_tx_pd_ready, P``_tx_pd_flit_start; \
  logic P``_tx_pd_group_start, P``_rx_pd_valid, P``_rx_pd_flit_start, P``_rx_pd_data_err; \
  logic [1:0] P``_tx_dp_port_id, P``_tx_pd_port_id, P``_rx_pd_port_id; \
  logic [511:0] P``_tx_dp_data, P``_rx_pd_data; \
  logic [3:0] P``_rx_pd_link_event; \
  /* Layer 3 (RS) 64B/66B RS-PCS ports */ \
  logic P``_pcs_tx_valid, P``_pcs_tx_flit_start, P``_pcs_tx_am, P``_pcs_rx_valid; \
  logic [1:0] P``_pcs_tx_port_id, P``_pcs_rx_port_id; \
  logic [3:0] P``_pcs_rx_n; \
  blk_t [7:0] P``_pcs_tx_blk, P``_pcs_rx_blk; \
  /* Layer 4 (PL) 544-bit PMA ports */ \
  logic P``_pma_tx_valid, P``_pma_rx_valid; \
  logic [1:0] P``_pma_tx_port_id, P``_pma_rx_port_id; \
  logic [543:0] P``_pma_tx_data, P``_pma_rx_data; \
  logic [0:0] P``_pma_rx_sd, P``_pcs_lock; \
  /* Common management & status */ \
  logic [0:0] P``_dl_fw_enable, P``_link_up, P``_tl_peer_init_done; \
  logic [0:0][1:0] P``_link_state, P``_rs_link_fault, P``_rs_err; \
  logic [0:0][7:0] P``_dl_ev; \
  logic [0:0][9:0] P``_tl_err; \
  logic [7:0] P``_upli_err; \
  upli_if_chk #(.CNT_W(10), .INIT_HOLD(2)) u_``P``_o_chk ( \
      .clk, .rst_n, \
      .orig_clk_req(P``_o_orig_clk_req), .orig_clk_ack(P``_o_orig_clk_ack), \
      .comp_clk_req(P``_o_comp_clk_req), .comp_clk_ack(P``_o_comp_clk_ack), \
      .req_vld(P``_o_req_vld), .req(P``_o_req), .orig_vld(P``_o_orig_vld), .orig(P``_o_orig), \
      .req_cr(P``_o_req_cr), .orig_cr(P``_o_orig_cr), \
      .rd_vld(P``_o_rd_vld), .rd(P``_o_rd), .wr_vld(P``_o_wr_vld), .wr(P``_o_wr), \
      .rd_cr(P``_o_rd_cr), .wr_cr(P``_o_wr_cr) \
  ); \
  upli_if_chk #(.CNT_W(10), .INIT_HOLD(2)) u_``P``_c_chk ( \
      .clk, .rst_n, \
      .orig_clk_req(P``_c_orig_clk_req), .orig_clk_ack(P``_c_orig_clk_ack), \
      .comp_clk_req(P``_c_comp_clk_req), .comp_clk_ack(P``_c_comp_clk_ack), \
      .req_vld(P``_c_req_vld), .req(P``_c_req), .orig_vld(P``_c_orig_vld), .orig(P``_c_orig), \
      .req_cr(P``_c_req_cr), .orig_cr(P``_c_orig_cr), \
      .rd_vld(P``_c_rd_vld), .rd(P``_c_rd), .wr_vld(P``_c_wr_vld), .wr(P``_c_wr), \
      .rd_cr(P``_c_rd_cr), .wr_cr(P``_c_wr_cr) \
  );

  `DECL_SIDE(a)
  `DECL_SIDE(b)
`undef DECL_SIDE

  // Reusable UPLI RTL adapter (matches ualink_station.sv lines 145-256) for LAYER 0 (UPLI) and LAYER 1 (TL)
`define UPLI_RTL(P, TX_REQ_V, TX_REQ_R, TX_REQ_D, TX_ORIG_V, TX_ORIG_R, TX_ORIG_D, TX_RD_V, TX_RD_R, TX_RD_D, TX_WR_V, TX_WR_R, TX_WR_D, RX_REQ_V, RX_REQ_R, RX_REQ_D, RX_ORIG_V, RX_ORIG_R, RX_ORIG_D, RX_RD_V, RX_RD_R, RX_RD_D, RX_WR_V, RX_WR_R, RX_WR_D) \
  logic P``_o_cr_en, P``_o_bt_en, P``_c_cr_en, P``_c_bt_en; \
  logic [3:0] P``_in_err; \
  logic [2:0] P``_tdm_err; \
  logic [1:0] P``_out_err; \
  upli_conn #(.WAIT_FOR_PEER(1'b1)) u_``P``_conn_o ( \
      .clk, .rst_n, .start_i(1'b1), .ready_i(1'b1), \
      .req_o(P``_o_comp_clk_req), .ack_o(P``_o_comp_clk_ack), \
      .peer_req_i(P``_o_orig_clk_req), .peer_ack_i(P``_o_orig_clk_ack), \
      .credit_en_o(P``_o_cr_en), .beat_en_o(P``_o_bt_en) \
  ); \
  upli_conn #(.WAIT_FOR_PEER(1'b0)) u_``P``_conn_c ( \
      .clk, .rst_n, .start_i(1'b1), .ready_i(1'b1), \
      .req_o(P``_c_orig_clk_req), .ack_o(P``_c_orig_clk_ack), \
      .peer_req_i(P``_c_comp_clk_req), .peer_ack_i(P``_c_comp_clk_ack), \
      .credit_en_o(P``_c_cr_en), .beat_en_o(P``_c_bt_en) \
  ); \
  upli_in_chan #(.W($bits(upli_req_t)), .NUM_PORTS(1), .POOL_BUFS(UPLI_REQ_POOL), .VC_BUFS(UPLI_VC), .NUM_VC(4)) \
    u_``P``_in_req (.clk, .rst_n, .credit_en(P``_o_cr_en), .beat_vld(P``_o_req_vld && P``_o_bt_en), \
      .beat_port(P``_o_req.port_id), .beat_vc(P``_o_req.vc), .beat_pool(P``_o_req.pool), .beat_data(P``_o_req), \
      .out_valid(TX_REQ_V), .out_ready(TX_REQ_R), .out_data(TX_REQ_D), \
      .cr_vld(P``_o_req_cr.vld), .cr_pool(P``_o_req_cr.pool), .cr_vc(P``_o_req_cr.vc), .cr_num(P``_o_req_cr.num), \
      .cr_init_done(P``_o_req_cr.init_done), .err(P``_in_err[0]), .err_ev()); \
  upli_in_chan #(.W($bits(upli_origdata_t)), .NUM_PORTS(1), .POOL_BUFS(UPLI_ORIG_POOL), .VC_BUFS(UPLI_VC), .NUM_VC(4)) \
    u_``P``_in_orig (.clk, .rst_n, .credit_en(P``_o_cr_en), .beat_vld(P``_o_orig_vld && P``_o_bt_en), \
      .beat_port(P``_o_orig.port_id), .beat_vc(P``_o_orig.vc), .beat_pool(P``_o_orig.pool), .beat_data(P``_o_orig), \
      .out_valid(TX_ORIG_V), .out_ready(TX_ORIG_R), .out_data(TX_ORIG_D), \
      .cr_vld(P``_o_orig_cr.vld), .cr_pool(P``_o_orig_cr.pool), .cr_vc(P``_o_orig_cr.vc), .cr_num(P``_o_orig_cr.num), \
      .cr_init_done(P``_o_orig_cr.init_done), .err(P``_in_err[1]), .err_ev()); \
  upli_in_chan #(.W($bits(upli_rdrsp_t)), .NUM_PORTS(1), .POOL_BUFS(UPLI_RD_POOL), .VC_BUFS(UPLI_VC), .NUM_VC(4)) \
    u_``P``_in_rd (.clk, .rst_n, .credit_en(P``_c_cr_en), .beat_vld(P``_c_rd_vld && P``_c_bt_en), \
      .beat_port(P``_c_rd.port_id), .beat_vc(P``_c_rd.vc), .beat_pool(P``_c_rd.pool), .beat_data(P``_c_rd), \
      .out_valid(TX_RD_V), .out_ready(TX_RD_R), .out_data(TX_RD_D), \
      .cr_vld(P``_c_rd_cr.vld), .cr_pool(P``_c_rd_cr.pool), .cr_vc(P``_c_rd_cr.vc), .cr_num(P``_c_rd_cr.num), \
      .cr_init_done(P``_c_rd_cr.init_done), .err(P``_in_err[2]), .err_ev()); \
  upli_in_chan #(.W($bits(upli_wrrsp_t)), .NUM_PORTS(1), .POOL_BUFS(UPLI_WR_POOL), .VC_BUFS(UPLI_VC), .NUM_VC(4)) \
    u_``P``_in_wr (.clk, .rst_n, .credit_en(P``_c_cr_en), .beat_vld(P``_c_wr_vld && P``_c_bt_en), \
      .beat_port(P``_c_wr.port_id), .beat_vc(P``_c_wr.vc), .beat_pool(P``_c_wr.pool), .beat_data(P``_c_wr), \
      .out_valid(TX_WR_V), .out_ready(TX_WR_R), .out_data(TX_WR_D), \
      .cr_vld(P``_c_wr_cr.vld), .cr_pool(P``_c_wr_cr.pool), .cr_vc(P``_c_wr_cr.vc), .cr_num(P``_c_wr_cr.num), \
      .cr_init_done(P``_c_wr_cr.init_done), .err(P``_in_err[3]), .err_ev()); \
  upli_tdm u_``P``_tdm_o (.clk, .rst_n, .port_mask(2'd0), .lock_vld(P``_o_req_vld), .lock_port(P``_o_req.port_id), \
      .chk_vld(P``_o_orig_vld), .chk_port(P``_o_orig.port_id), .locked(), .phase(), .err(P``_tdm_err[0]), .err_ev()); \
  upli_tdm u_``P``_tdm_rd (.clk, .rst_n, .port_mask(2'd0), .lock_vld(P``_c_rd_vld), .lock_port(P``_c_rd.port_id), \
      .chk_vld(1'b0), .chk_port(2'd0), .locked(), .phase(), .err(P``_tdm_err[1]), .err_ev()); \
  upli_tdm u_``P``_tdm_wr (.clk, .rst_n, .port_mask(2'd0), .lock_vld(P``_c_wr_vld), .lock_port(P``_c_wr.port_id), \
      .chk_vld(1'b0), .chk_port(2'd0), .locked(), .phase(), .err(P``_tdm_err[2]), .err_ev()); \
  upli_out_req #(.NUM_PORTS(1)) u_``P``_out_req ( \
      .clk, .rst_n, .beat_en(P``_c_bt_en), .phase(2'd0), \
      .in_req_valid(RX_REQ_V), .in_req_ready(RX_REQ_R), .in_req(RX_REQ_D), \
      .in_orig_valid(RX_ORIG_V), .in_orig_ready(RX_ORIG_R), .in_orig(RX_ORIG_D), \
      .req_vld(P``_c_req_vld), .req(P``_c_req), .orig_vld(P``_c_orig_vld), .orig(P``_c_orig), \
      .cr_req(P``_c_req_cr), .cr_orig(P``_c_orig_cr), .err(P``_out_err[0]), .err_ev()); \
  upli_out_rsp #(.NUM_PORTS(1)) u_``P``_out_rsp ( \
      .clk, .rst_n, .beat_en(P``_o_bt_en), .phase(2'd0), \
      .in_rd_valid(RX_RD_V), .in_rd_ready(RX_RD_R), .in_rd(RX_RD_D), \
      .in_wr_valid(RX_WR_V), .in_wr_ready(RX_WR_R), .in_wr(RX_WR_D), \
      .rd_vld(P``_o_rd_vld), .rd(P``_o_rd), .wr_vld(P``_o_wr_vld), .wr(P``_o_wr), \
      .cr_rd(P``_o_rd_cr), .cr_wr(P``_o_wr_cr), .err(P``_out_err[1]), .err_ev()); \
  always_ff @(posedge clk) begin \
    if (!rst_n) P``_upli_err <= '0; \
    else P``_upli_err <= P``_upli_err | {1'b0, P``_out_err, P``_tdm_err, P``_in_err[3] | P``_in_err[2], P``_in_err[1] | P``_in_err[0]}; \
  end

`define INST_SIDE(P, IS_IP) \
  if (IS_IP) begin : g_``P``_ip \
    if (LAYER == 0) begin : g_upli \
      `UPLI_RTL(P, P``_u_tx_req_v, P``_u_tx_req_r, P``_u_tx_req, P``_u_tx_orig_v, P``_u_tx_orig_r, P``_u_tx_orig, P``_u_tx_rd_v, P``_u_tx_rd_r, P``_u_tx_rd, P``_u_tx_wr_v, P``_u_tx_wr_r, P``_u_tx_wr, P``_u_rx_req_v, P``_u_rx_req_r, P``_u_rx_req, P``_u_rx_orig_v, P``_u_rx_orig_r, P``_u_rx_orig, P``_u_rx_rd_v, P``_u_rx_rd_r, P``_u_rx_rd, P``_u_rx_wr_v, P``_u_rx_wr_r, P``_u_rx_wr) \
    end else if (LAYER == 1) begin : g_tl \
      logic s_rq_v, s_rq_r, s_or_v, s_or_r, s_rd_v, s_rd_r, s_wr_v, s_wr_r; \
      logic k_rq_v, k_rq_r, k_or_v, k_or_r, k_rd_v, k_rd_r, k_wr_v, k_wr_r; \
      upli_req_t s_rq, k_rq; upli_origdata_t s_or, k_or; upli_rdrsp_t s_rd, k_rd; upli_wrrsp_t s_wr, k_wr; \
      `UPLI_RTL(P, s_rq_v, s_rq_r, s_rq, s_or_v, s_or_r, s_or, s_rd_v, s_rd_r, s_rd, s_wr_v, s_wr_r, s_wr, k_rq_v, k_rq_r, k_rq, k_or_v, k_or_r, k_or, k_rd_v, k_rd_r, k_rd, k_wr_v, k_wr_r, k_wr) \
      ualink_tl #(.ROW_BITS(4), .REQ_Q(TL_REQ_Q), .RSP_Q(TL_RSP_Q), .REQ_DATA(TL_REQ_DATA), .RSP_DATA(TL_RSP_DATA)) u_tl ( \
          .clk, .rst_n, \
          .tx_req_valid(s_rq_v), .tx_req_ready(s_rq_r), .tx_req(s_rq), \
          .tx_orig_valid(s_or_v), .tx_orig_ready(s_or_r), .tx_orig(s_or), \
          .tx_rdrsp_valid(s_rd_v), .tx_rdrsp_ready(s_rd_r), .tx_rdrsp(s_rd), \
          .tx_wrrsp_valid(s_wr_v), .tx_wrrsp_ready(s_wr_r), .tx_wrrsp(s_wr), \
          .rx_req_valid(k_rq_v), .rx_req_ready(k_rq_r), .rx_req(k_rq), \
          .rx_orig_valid(k_or_v), .rx_orig_ready(k_or_r), .rx_orig(k_or), \
          .rx_rdrsp_valid(k_rd_v), .rx_rdrsp_ready(k_rd_r), .rx_rdrsp(k_rd), \
          .rx_wrrsp_valid(k_wr_v), .rx_wrrsp_ready(k_wr_r), .rx_wrrsp(k_wr), \
          .tx_flit_valid(P``_tl_tx_valid), .tx_flit_ready(P``_tl_tx_ready), .tx_flit(P``_tl_tx_flit), \
          .tx_flit_m0(P``_tl_tx_m0), .tx_flit_m1(P``_tl_tx_m1), \
          .rx_flit_valid(P``_tl_rx_valid), .rx_flit(P``_tl_rx_flit), \
          .rx_flit_m0(P``_tl_rx_m0), .rx_flit_m1(P``_tl_rx_m1), \
          .msg_valid(), .msg_hf(), .peer_init_done(P``_tl_peer_init_done[0]), .err(P``_tl_err[0]) \
      ); \
    end else if (LAYER == 2) begin : g_dl \
      ualink_station #( \
          .NUM_PORTS(1), .UPLI_NUM_VC(4), \
          .UPLI_REQ_POOL(UPLI_REQ_POOL), .UPLI_REQ_VC(UPLI_VC), .UPLI_ORIG_POOL(UPLI_ORIG_POOL), .UPLI_ORIG_VC(UPLI_VC), \
          .UPLI_RD_POOL(UPLI_RD_POOL), .UPLI_RD_VC(UPLI_VC), .UPLI_WR_POOL(UPLI_WR_POOL), .UPLI_WR_VC(UPLI_VC), \
          .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q), .TL_REQ_DATA(TL_REQ_DATA), .TL_RSP_DATA(TL_RSP_DATA), \
          .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V), .DL_ACK_TIMEOUT(8192), .DL_FAULT_DELAY(800), .DL_LF_HOLD(600) \
      ) u_``P ( \
          .clk, .rst_n, \
          .o_orig_clk_req(P``_o_orig_clk_req), .o_orig_clk_ack(P``_o_orig_clk_ack), \
          .o_comp_clk_req(P``_o_comp_clk_req), .o_comp_clk_ack(P``_o_comp_clk_ack), \
          .o_req_vld(P``_o_req_vld), .o_req(P``_o_req), .o_orig_vld(P``_o_orig_vld), .o_orig(P``_o_orig), \
          .o_req_cr(P``_o_req_cr), .o_orig_cr(P``_o_orig_cr), \
          .o_rd_vld(P``_o_rd_vld), .o_rd(P``_o_rd), .o_wr_vld(P``_o_wr_vld), .o_wr(P``_o_wr), \
          .o_rd_cr(P``_o_rd_cr), .o_wr_cr(P``_o_wr_cr), \
          .c_orig_clk_req(P``_c_orig_clk_req), .c_orig_clk_ack(P``_c_orig_clk_ack), \
          .c_comp_clk_req(P``_c_comp_clk_req), .c_comp_clk_ack(P``_c_comp_clk_ack), \
          .c_req_vld(P``_c_req_vld), .c_req(P``_c_req), .c_orig_vld(P``_c_orig_vld), .c_orig(P``_c_orig), \
          .c_req_cr(P``_c_req_cr), .c_orig_cr(P``_c_orig_cr), \
          .c_rd_vld(P``_c_rd_vld), .c_rd(P``_c_rd), .c_wr_vld(P``_c_wr_vld), .c_wr(P``_c_wr), \
          .c_rd_cr(P``_c_rd_cr), .c_wr_cr(P``_c_wr_cr), \
          .tx_dp_active(P``_tx_dp_active), .tx_dp_command(), .tx_dp_uerr(), \
          .tx_dp_valid(P``_tx_dp_valid), .tx_dp_flit_start(P``_tx_dp_flit_start), \
          .tx_dp_port_id(P``_tx_dp_port_id), .tx_dp_data(P``_tx_dp_data), \
          .tx_pd_ready(P``_tx_pd_ready), .tx_pd_port_id(P``_tx_pd_port_id), \
          .tx_pd_flit_start(P``_tx_pd_flit_start), .tx_pd_group_start(P``_tx_pd_group_start), \
          .rx_pd_valid(P``_rx_pd_valid), .rx_pd_port_id(P``_rx_pd_port_id), .rx_pd_flit_start(P``_rx_pd_flit_start), \
          .rx_pd_data(P``_rx_pd_data), .rx_pd_data_err(P``_rx_pd_data_err), .rx_pd_link_event(P``_rx_pd_link_event), \
          .dl_fw_enable(P``_dl_fw_enable), .cfg_dev_id(10'd5), \
          .dl_err_inject('0), .lw_req('0), .lw_tgt('0), .lw_prio('0), .lw_lock_clr('0), .cfg_recover_en(1'b1), \
          .lw_busy(), .lw_lock(), .lw_nack(), .lw_cur(), .dl_sub_state(), .dl_res_err(), .pl_off(), \
          .link_up(P``_link_up), .link_state(P``_link_state), .dl_ev(P``_dl_ev), .tl_err(P``_tl_err), \
          .tl_peer_init_done(P``_tl_peer_init_done), .upli_err(P``_upli_err), \
          .ras_ctl('0), .ras_stat(), .sec_cfg('0), .sec_stat() \
      ); \
    end else if (LAYER == 3) begin : g_rs \
      ualink_station_rs #( \
          .NUM_PORTS(1), .UPLI_NUM_VC(4), \
          .UPLI_REQ_POOL(UPLI_REQ_POOL), .UPLI_REQ_VC(UPLI_VC), .UPLI_ORIG_POOL(UPLI_ORIG_POOL), .UPLI_ORIG_VC(UPLI_VC), \
          .UPLI_RD_POOL(UPLI_RD_POOL), .UPLI_RD_VC(UPLI_VC), .UPLI_WR_POOL(UPLI_WR_POOL), .UPLI_WR_VC(UPLI_VC), \
          .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q), .TL_REQ_DATA(TL_REQ_DATA), .TL_RSP_DATA(TL_RSP_DATA), \
          .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V), .DL_ACK_TIMEOUT(8192), .DL_FAULT_DELAY(800), .DL_LF_HOLD(600), \
          .RS_AM_PERIOD(RS_AM_PERIOD), .RS_RAM_PERIOD(RS_RAM_PERIOD), .RS_RM_PERIOD(RS_RM_PERIOD), .RS_GROUP(RS_GROUP) \
      ) u_``P ( \
          .clk, .rst_n, \
          .o_orig_clk_req(P``_o_orig_clk_req), .o_orig_clk_ack(P``_o_orig_clk_ack), \
          .o_comp_clk_req(P``_o_comp_clk_req), .o_comp_clk_ack(P``_o_comp_clk_ack), \
          .o_req_vld(P``_o_req_vld), .o_req(P``_o_req), .o_orig_vld(P``_o_orig_vld), .o_orig(P``_o_orig), \
          .o_req_cr(P``_o_req_cr), .o_orig_cr(P``_o_orig_cr), \
          .o_rd_vld(P``_o_rd_vld), .o_rd(P``_o_rd), .o_wr_vld(P``_o_wr_vld), .o_wr(P``_o_wr), \
          .o_rd_cr(P``_o_rd_cr), .o_wr_cr(P``_o_wr_cr), \
          .c_orig_clk_req(P``_c_orig_clk_req), .c_orig_clk_ack(P``_c_orig_clk_ack), \
          .c_comp_clk_req(P``_c_comp_clk_req), .c_comp_clk_ack(P``_c_comp_clk_ack), \
          .c_req_vld(P``_c_req_vld), .c_req(P``_c_req), .c_orig_vld(P``_c_orig_vld), .c_orig(P``_c_orig), \
          .c_req_cr(P``_c_req_cr), .c_orig_cr(P``_c_orig_cr), \
          .c_rd_vld(P``_c_rd_vld), .c_rd(P``_c_rd), .c_wr_vld(P``_c_wr_vld), .c_wr(P``_c_wr), \
          .c_rd_cr(P``_c_rd_cr), .c_wr_cr(P``_c_wr_cr), \
          .pcs_tx_valid(P``_pcs_tx_valid), .pcs_tx_port_id(P``_pcs_tx_port_id), .pcs_tx_blk(P``_pcs_tx_blk), \
          .pcs_tx_flit_start(P``_pcs_tx_flit_start), .pcs_tx_am(P``_pcs_tx_am), \
          .pcs_rx_valid(P``_pcs_rx_valid), .pcs_rx_port_id(P``_pcs_rx_port_id), \
          .pcs_rx_n(P``_pcs_rx_n), .pcs_rx_blk(P``_pcs_rx_blk), \
          .dl_fw_enable(P``_dl_fw_enable), .cfg_dev_id(10'd5), .cfg_rs_ram_en(1'b1), \
          .dl_err_inject('0), .lw_req('0), .lw_tgt('0), .lw_prio('0), .lw_lock_clr('0), .cfg_recover_en(1'b1), \
          .lw_busy(), .lw_lock(), .lw_nack(), .lw_cur(), .dl_sub_state(), .dl_res_err(), .pl_off(), .tx_uerr(), \
          .link_up(P``_link_up), .link_state(P``_link_state), .dl_ev(P``_dl_ev), .tl_err(P``_tl_err), \
          .tl_peer_init_done(P``_tl_peer_init_done), .upli_err(P``_upli_err), \
          .rs_link_fault(P``_rs_link_fault), .rs_err(P``_rs_err), \
          .ras_ctl('0), .ras_stat(), .sec_cfg('0), .sec_stat() \
      ); \
    end else begin : g_pl \
      ualink_station_phy #( \
          .NUM_PORTS(1), .UPLI_NUM_VC(4), \
          .UPLI_REQ_POOL(UPLI_REQ_POOL), .UPLI_REQ_VC(UPLI_VC), .UPLI_ORIG_POOL(UPLI_ORIG_POOL), .UPLI_ORIG_VC(UPLI_VC), \
          .UPLI_RD_POOL(UPLI_RD_POOL), .UPLI_RD_VC(UPLI_VC), .UPLI_WR_POOL(UPLI_WR_POOL), .UPLI_WR_VC(UPLI_VC), \
          .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q), .TL_REQ_DATA(TL_REQ_DATA), .TL_RSP_DATA(TL_RSP_DATA), \
          .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V), .DL_ACK_TIMEOUT(8192), .DL_FAULT_DELAY(800), .DL_LF_HOLD(600), \
          .RS_AM_PERIOD(RS_AM_PERIOD), .RS_RAM_PERIOD(RS_RAM_PERIOD), .RS_RM_PERIOD(RS_RM_PERIOD), .RS_GROUP(RS_GROUP) \
      ) u_``P ( \
          .clk, .rst_n, \
          .o_orig_clk_req(P``_o_orig_clk_req), .o_orig_clk_ack(P``_o_orig_clk_ack), \
          .o_comp_clk_req(P``_o_comp_clk_req), .o_comp_clk_ack(P``_o_comp_clk_ack), \
          .o_req_vld(P``_o_req_vld), .o_req(P``_o_req), .o_orig_vld(P``_o_orig_vld), .o_orig(P``_o_orig), \
          .o_req_cr(P``_o_req_cr), .o_orig_cr(P``_o_orig_cr), \
          .o_rd_vld(P``_o_rd_vld), .o_rd(P``_o_rd), .o_wr_vld(P``_o_wr_vld), .o_wr(P``_o_wr), \
          .o_rd_cr(P``_o_rd_cr), .o_wr_cr(P``_o_wr_cr), \
          .c_orig_clk_req(P``_c_orig_clk_req), .c_orig_clk_ack(P``_c_orig_clk_ack), \
          .c_comp_clk_req(P``_c_comp_clk_req), .c_comp_clk_ack(P``_c_comp_clk_ack), \
          .c_req_vld(P``_c_req_vld), .c_req(P``_c_req), .c_orig_vld(P``_c_orig_vld), .c_orig(P``_c_orig), \
          .c_req_cr(P``_c_req_cr), .c_orig_cr(P``_c_orig_cr), \
          .c_rd_vld(P``_c_rd_vld), .c_rd(P``_c_rd), .c_wr_vld(P``_c_wr_vld), .c_wr(P``_c_wr), \
          .c_rd_cr(P``_c_rd_cr), .c_wr_cr(P``_c_wr_cr), \
          .pma_tx_valid(P``_pma_tx_valid), .pma_tx_port_id(P``_pma_tx_port_id), .pma_tx_data(P``_pma_tx_data), \
          .pma_rx_valid(P``_pma_rx_valid), .pma_rx_port_id(P``_pma_rx_port_id), .pma_rx_data(P``_pma_rx_data), \
          .pma_rx_sd(P``_pma_rx_sd), .fec_cnt_clr(1'b0), .pcs_lock(P``_pcs_lock), \
          .fec_corr_cw(), .fec_uncorr_cw(), .fec_corr_sym(), \
          .dl_fw_enable(P``_dl_fw_enable), .cfg_dev_id(10'd5), .cfg_rs_ram_en(1'b1), \
          .dl_err_inject('0), .lw_req('0), .lw_tgt('0), .lw_prio('0), .lw_lock_clr('0), .cfg_recover_en(1'b1), \
          .lw_busy(), .lw_lock(), .lw_nack(), .lw_cur(), .dl_sub_state(), .dl_res_err(), .pl_off(), .tx_uerr(), \
          .link_up(P``_link_up), .link_state(P``_link_state), .dl_ev(P``_dl_ev), .tl_err(P``_tl_err), \
          .tl_peer_init_done(P``_tl_peer_init_done), .upli_err(P``_upli_err), \
          .rs_link_fault(P``_rs_link_fault), .rs_err(P``_rs_err), \
          .ras_ctl('0), .ras_stat(), .sec_cfg('0), .sec_stat() \
      ); \
    end \
  end

  `INST_SIDE(a, A_IS_IP)
  `INST_SIDE(b, B_IS_IP)
`undef UPLI_RTL
`undef INST_SIDE

  // Direct wire hookups for UPLI vip2vip (a_o <-> b_c, b_o <-> a_c) and UPLI ip2ip (a_u_tx <-> b_u_rx)
  if (LAYER == 0 && !A_IS_IP && !B_IS_IP) begin : g_upli_v2v
    assign b_c_orig_clk_req = a_o_orig_clk_req;
    assign b_c_orig_clk_ack = a_o_orig_clk_ack;
    assign a_o_comp_clk_req = b_c_comp_clk_req;
    assign a_o_comp_clk_ack = b_c_comp_clk_ack;
    assign b_c_req_vld      = a_o_req_vld;
    assign b_c_req          = a_o_req;
    assign b_c_orig_vld     = a_o_orig_vld;
    assign b_c_orig         = a_o_orig;
    assign a_o_req_cr       = b_c_req_cr;
    assign a_o_orig_cr      = b_c_orig_cr;
    assign a_o_rd_vld       = b_c_rd_vld;
    assign a_o_rd           = b_c_rd;
    assign a_o_wr_vld       = b_c_wr_vld;
    assign a_o_wr           = b_c_wr;
    assign b_c_rd_cr        = a_o_rd_cr;
    assign b_c_wr_cr        = a_o_wr_cr;

    assign a_c_orig_clk_req = b_o_orig_clk_req;
    assign a_c_orig_clk_ack = b_o_orig_clk_ack;
    assign b_o_comp_clk_req = a_c_comp_clk_req;
    assign b_o_comp_clk_ack = a_c_comp_clk_ack;
    assign a_c_req_vld      = b_o_req_vld;
    assign a_c_req          = b_o_req;
    assign a_c_orig_vld     = b_o_orig_vld;
    assign a_c_orig         = b_o_orig;
    assign b_o_req_cr       = a_c_req_cr;
    assign b_o_orig_cr      = a_c_orig_cr;
    assign b_o_rd_vld       = a_c_rd_vld;
    assign b_o_rd           = a_c_rd;
    assign b_o_wr_vld       = a_c_wr_vld;
    assign b_o_wr           = a_c_wr;
    assign a_c_rd_cr        = b_o_rd_cr;
    assign a_c_wr_cr        = b_o_wr_cr;
  end else if (LAYER == 0 && A_IS_IP && B_IS_IP) begin : g_upli_i2i
    assign b_u_rx_req_v  = a_u_tx_req_v;  assign a_u_tx_req_r  = b_u_rx_req_r;  assign b_u_rx_req  = a_u_tx_req;
    assign b_u_rx_orig_v = a_u_tx_orig_v; assign a_u_tx_orig_r = b_u_rx_orig_r; assign b_u_rx_orig = a_u_tx_orig;
    assign b_u_rx_rd_v   = a_u_tx_rd_v;   assign a_u_tx_rd_r   = b_u_rx_rd_r;   assign b_u_rx_rd   = a_u_tx_rd;
    assign b_u_rx_wr_v   = a_u_tx_wr_v;   assign a_u_tx_wr_r   = b_u_rx_wr_r;   assign b_u_rx_wr   = a_u_tx_wr;

    assign a_u_rx_req_v  = b_u_tx_req_v;  assign b_u_tx_req_r  = a_u_rx_req_r;  assign a_u_rx_req  = b_u_tx_req;
    assign a_u_rx_orig_v = b_u_tx_orig_v; assign b_u_tx_orig_r = a_u_rx_orig_r; assign a_u_rx_orig = b_u_tx_orig;
    assign a_u_rx_rd_v   = b_u_tx_rd_v;   assign b_u_tx_rd_r   = a_u_rx_rd_r;   assign a_u_rx_rd   = b_u_tx_rd;
    assign a_u_rx_wr_v   = b_u_tx_wr_v;   assign b_u_tx_wr_r   = a_u_rx_wr_r;   assign a_u_rx_wr   = b_u_tx_wr;
  end
endmodule
