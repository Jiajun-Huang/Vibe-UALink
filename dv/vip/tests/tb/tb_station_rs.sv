// Two ualink_station_rs (a, b) for cocotb: like tb_station_pair, but each station ends at its own
// Reconciliation Sublayer, and Python links port p of a and b at the RS-PCS interface through the PCS /
// channel model (64B/66B blocks: ualink_vip.pl.RsPl). Blocks are flattened for cocotb.
// DL_RESIL = 1: Link Resiliency, each DL on two PLs (2 x NUM_PORTS PLs, PL q of a linked to PL q of b).
module tb_station_rs
  import ualink_pkg::*;
  import upli_cfg_pkg::*;
#(
    parameter int NUM_PORTS      = 2,
    parameter int UPLI_REQ_POOL  = 2,
    parameter int UPLI_ORIG_POOL = 4,
    parameter int UPLI_RD_POOL   = 4,
    parameter int UPLI_WR_POOL   = 2,
    parameter int UPLI_VC        = 1,
    parameter upli_bufs_t UPLI_REQ_BUFS = upli_bufs_same(UPLI_REQ_POOL, UPLI_VC, 4),
    parameter upli_bufs_t UPLI_ORIG_BUFS = upli_bufs_same(UPLI_ORIG_POOL, UPLI_VC, 4),
    parameter upli_bufs_t UPLI_RD_BUFS = upli_bufs_same(UPLI_RD_POOL, UPLI_VC, 4),
    parameter upli_bufs_t UPLI_WR_BUFS = upli_bufs_same(UPLI_WR_POOL, UPLI_VC, 4),
    parameter int TL_REQ_Q       = 4,
    parameter int TL_RSP_Q       = 4,
    parameter int TL_REQ_DATA    = 8,
    parameter int TL_RSP_DATA    = 8,
    parameter int DL_REPLAY      = 16,
    parameter int DL_R2V         = 3,
    parameter bit DL_RESIL       = 1'b0,
    localparam int NPL           = DL_RESIL ? 2 * NUM_PORTS : NUM_PORTS,
    // with Link Resiliency a Local Fault lasts until an AM with PL ID (rs_notes R15): the fault delay
    // exceeds an AM period (256 codewords of 10 x NPL cycles)
    localparam int FAULT_DELAY   = DL_RESIL ? 2600 * NPL + 1000 : 800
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
  logic P``_pcs_tx_valid, P``_pcs_tx_flit_start, P``_pcs_tx_am, P``_pcs_rx_valid; \
  logic [1:0] P``_pcs_tx_port_id, P``_pcs_rx_port_id; \
  logic [3:0] P``_pcs_rx_n; \
  logic [527:0] P``_pcs_tx_blk, P``_pcs_rx_blk; \
  rs_pkg::blk_t [7:0] P``_tblk, P``_rblk; \
  logic [NPL-1:0][1:0] P``_rs_link_fault, P``_rs_err; \
  logic [NUM_PORTS-1:0] P``_dl_err_inject, P``_lw_req, P``_lw_prio, P``_lw_lock_clr, P``_lw_busy, P``_lw_lock; \
  logic [NUM_PORTS-1:0] P``_lw_nack; \
  logic [NUM_PORTS-1:0][3:0] P``_lw_tgt, P``_lw_cur, P``_dl_res_err; \
  logic [NUM_PORTS-1:0][1:0][2:0] P``_dl_sub_state; \
  logic [3:0] P``_pl_off, P``_tx_uerr; \
  logic P``_cfg_recover_en; \
  assign P``_pcs_tx_blk = P``_tblk; \
  assign P``_rblk = P``_pcs_rx_blk; \
  logic [NUM_PORTS-1:0] P``_dl_fw_enable, P``_link_up, P``_tl_peer_init_done; \
  logic [NUM_PORTS-1:0][1:0] P``_link_state; \
  logic [NUM_PORTS-1:0][7:0] P``_dl_ev; \
  logic [NUM_PORTS-1:0][9:0] P``_tl_err; \
  logic [7:0] P``_upli_err; \
  ras_pkg::ras_ctl_t P``_ras_ctl; \
  ras_pkg::ras_stat_t P``_ras_stat; \
  ualink_station_rs #( \
      .NUM_PORTS(NUM_PORTS), .UPLI_NUM_VC(4), \
      .UPLI_REQ_BUFS(UPLI_REQ_BUFS), .UPLI_ORIG_BUFS(UPLI_ORIG_BUFS), \
      .UPLI_RD_BUFS(UPLI_RD_BUFS), .UPLI_WR_BUFS(UPLI_WR_BUFS), \
      .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q), .TL_REQ_DATA(TL_REQ_DATA), .TL_RSP_DATA(TL_RSP_DATA), \
      .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V), .DL_ACK_TIMEOUT(8192), .DL_FAULT_DELAY(FAULT_DELAY), .DL_LF_HOLD(600), \
      .DL_RESIL(DL_RESIL), .DL_UERR_HOLD(2000), \
      .RS_AM_PERIOD(256), .RS_RAM_PERIOD(2), .RS_RM_PERIOD(32), .RS_GROUP(2) \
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
      .pcs_tx_valid(P``_pcs_tx_valid), .pcs_tx_port_id(P``_pcs_tx_port_id), .pcs_tx_blk(P``_tblk), \
      .pcs_tx_flit_start(P``_pcs_tx_flit_start), .pcs_tx_am(P``_pcs_tx_am), \
      .pcs_rx_valid(P``_pcs_rx_valid), .pcs_rx_port_id(P``_pcs_rx_port_id), .pcs_rx_n(P``_pcs_rx_n), \
      .pcs_rx_blk(P``_rblk), \
      .dl_fw_enable(P``_dl_fw_enable), .cfg_dev_id(10'd5), \
      .cfg_rs_ram_en(1'b1), \
      .dl_err_inject(P``_dl_err_inject), .lw_req(P``_lw_req), .lw_tgt(P``_lw_tgt), .lw_prio(P``_lw_prio), \
      .lw_lock_clr(P``_lw_lock_clr), .cfg_recover_en(P``_cfg_recover_en), .lw_busy(P``_lw_busy), \
      .lw_lock(P``_lw_lock), .lw_nack(P``_lw_nack), .lw_cur(P``_lw_cur), .dl_sub_state(P``_dl_sub_state), \
      .dl_res_err(P``_dl_res_err), .pl_off(P``_pl_off), .tx_uerr(P``_tx_uerr), \
      .link_up(P``_link_up), .link_state(P``_link_state), .dl_ev(P``_dl_ev), .tl_err(P``_tl_err), \
      .tl_peer_init_done(P``_tl_peer_init_done), .upli_err(P``_upli_err), \
      .ras_ctl(P``_ras_ctl), .ras_stat(P``_ras_stat), .sec_cfg('0), .sec_stat(), \
      .rs_link_fault(P``_rs_link_fault), .rs_err(P``_rs_err) \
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
