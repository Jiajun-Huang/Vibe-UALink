// Two ualink_station (a, b) for cocotb. Port p of station a is linked to port p of station b through
// a Python PL model; pyuvm accelerator agents drive both UPLI sides (dv/vip/tests/station_tests.py).
module tb_station_pair
  import ualink_pkg::*;
  import upli_cfg_pkg::*;
#(
    parameter int NUM_PORTS      = 2,
    parameter int UPLI_REQ_POOL  = 2,
    parameter int UPLI_ORIG_POOL = 4,
    parameter int UPLI_RD_POOL   = 4,
    parameter int UPLI_WR_POOL   = 2,
    parameter int UPLI_VC        = 1,
    parameter int UPLI_NUM_VC    = 4,
    parameter upli_bufs_t UPLI_REQ_BUFS = upli_bufs_same(UPLI_REQ_POOL, UPLI_VC, UPLI_NUM_VC),
    parameter upli_bufs_t UPLI_ORIG_BUFS = upli_bufs_same(UPLI_ORIG_POOL, UPLI_VC, UPLI_NUM_VC),
    parameter upli_bufs_t UPLI_RD_BUFS = upli_bufs_same(UPLI_RD_POOL, UPLI_VC, UPLI_NUM_VC),
    parameter upli_bufs_t UPLI_WR_BUFS = upli_bufs_same(UPLI_WR_POOL, UPLI_VC, UPLI_NUM_VC),
    parameter int TL_REQ_Q       = 4,
    parameter int TL_RSP_Q       = 4,
    parameter int TL_REQ_DATA    = 8,
    parameter int TL_RSP_DATA    = 8,
    parameter int DL_REPLAY      = 16,
    parameter int DL_R2V         = 3,
    parameter bit SEC            = 1'b0    // UALinkSec; cocotb drives <x>_sec_cfg
) (
    input logic clk,
    input logic rst_n
);
`define STATION(P) \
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
  logic P``_tx_dp_active, P``_tx_dp_valid, P``_tx_dp_flit_start, P``_tx_pd_ready, P``_tx_pd_flit_start; \
  logic P``_tx_pd_group_start, P``_rx_pd_valid, P``_rx_pd_flit_start, P``_rx_pd_data_err; \
  logic [1:0] P``_tx_dp_port_id, P``_tx_pd_port_id, P``_rx_pd_port_id; \
  logic [511:0] P``_tx_dp_data, P``_rx_pd_data; \
  logic [3:0] P``_rx_pd_link_event; \
  logic [NUM_PORTS-1:0] P``_dl_fw_enable, P``_link_up, P``_tl_peer_init_done; \
  logic [NUM_PORTS-1:0][1:0] P``_link_state; \
  logic [NUM_PORTS-1:0][7:0] P``_dl_ev; \
  logic [NUM_PORTS-1:0][9:0] P``_tl_err; \
  logic [7:0] P``_upli_err; \
  ras_pkg::ras_stat_t P``_ras_stat; \
  sec_cfg_pkg::sec_cfg_t P``_sec_cfg; \
  sec_cfg_pkg::sec_stat_t P``_sec_stat; \
  ualink_station #( \
      .NUM_PORTS(NUM_PORTS), .UPLI_NUM_VC(UPLI_NUM_VC), \
      .UPLI_REQ_BUFS(UPLI_REQ_BUFS), .UPLI_ORIG_BUFS(UPLI_ORIG_BUFS), \
      .UPLI_RD_BUFS(UPLI_RD_BUFS), .UPLI_WR_BUFS(UPLI_WR_BUFS), \
      .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q), .TL_REQ_DATA(TL_REQ_DATA), .TL_RSP_DATA(TL_RSP_DATA), \
      .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V), .DL_ACK_TIMEOUT(8192), .DL_FAULT_DELAY(800), .DL_LF_HOLD(600), \
      .SEC(SEC) \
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
      .tx_dp_active(P``_tx_dp_active), .tx_dp_valid(P``_tx_dp_valid), .tx_dp_flit_start(P``_tx_dp_flit_start), \
      .tx_dp_port_id(P``_tx_dp_port_id), .tx_dp_data(P``_tx_dp_data), \
      .tx_pd_ready(P``_tx_pd_ready), .tx_pd_port_id(P``_tx_pd_port_id), .tx_pd_flit_start(P``_tx_pd_flit_start), \
      .tx_pd_group_start(P``_tx_pd_group_start), \
      .rx_pd_valid(P``_rx_pd_valid), .rx_pd_port_id(P``_rx_pd_port_id), .rx_pd_flit_start(P``_rx_pd_flit_start), \
      .rx_pd_data(P``_rx_pd_data), .rx_pd_data_err(P``_rx_pd_data_err), .rx_pd_link_event(P``_rx_pd_link_event), \
      .dl_fw_enable(P``_dl_fw_enable), .cfg_dev_id(10'd5), \
      .dl_err_inject('0), .lw_req('0), .lw_tgt('0), .lw_prio('0), .lw_lock_clr('0), .cfg_recover_en(1'b1), \
      .lw_busy(), .lw_lock(), .lw_nack(), .lw_cur(), .dl_sub_state(), .dl_res_err(), .pl_off(), \
      .tx_dp_command(), .tx_dp_uerr(), \
      .link_up(P``_link_up), .link_state(P``_link_state), .dl_ev(P``_dl_ev), .tl_err(P``_tl_err), \
      .tl_peer_init_done(P``_tl_peer_init_done), .upli_err(P``_upli_err), .ras_ctl('0), .ras_stat(P``_ras_stat), \
      .sec_cfg(P``_sec_cfg), .sec_stat(P``_sec_stat) \
  ); \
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

  `STATION(a)
  `STATION(b)
`undef STATION
endmodule
