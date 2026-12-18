// UALink accelerator station down to the RS-PCS interface: ualink_station (UPLI + TL + DL per port)
// with its App. B DL-PL interface connected to ualink_rs (Reconciliation Sublayer, DL/PL 3.2).
// Towards the PCS: words of 8 64B/66B blocks, TDM over the ports (see ualink_rs).
//
// The DL does not drive tx_dp_command (PwrDn) or tx_dp_uerr yet (rs_notes R14): both are tied off.
module ualink_station_rs
  import ualink_pkg::*;
  import rs_pkg::*;
#(
    parameter int NUM_PORTS       = 4,
    parameter int UPLI_NUM_VC     = 4,
    parameter int UPLI_REQ_POOL   = 4,
    parameter int UPLI_REQ_VC     = 1,
    parameter int UPLI_ORIG_POOL  = 8,
    parameter int UPLI_ORIG_VC    = 1,
    parameter int UPLI_RD_POOL    = 8,
    parameter int UPLI_RD_VC      = 1,
    parameter int UPLI_WR_POOL    = 4,
    parameter int UPLI_WR_VC      = 1,
    parameter int TL_REQ_Q        = 8,
    parameter int TL_RSP_Q        = 8,
    parameter int TL_REQ_DATA     = 16,
    parameter int TL_RSP_DATA     = 16,
    parameter int TL_ROW_BITS     = 4,
    parameter int DL_REPLAY       = 16,
    parameter int DL_R2V          = 3,
    parameter int DL_ACK_TIMEOUT  = 4096,
    parameter int DL_REPLAY_LIMIT = 50,
    parameter int DL_FAULT_DELAY  = 400,
    parameter int DL_LF_HOLD      = 300,
    parameter int RS_AM_PERIOD    = 4096,
    parameter int RS_RAM_PERIOD   = 32,
    parameter int RS_RM_PERIOD    = 1024,
    parameter int RS_GROUP        = 4
) (
    input  logic            clk,
    input  logic            rst_n,
    // ---------------- UPLI interface O (accelerator Originator)
    input  logic            o_orig_clk_req,
    input  logic            o_orig_clk_ack,
    output logic            o_comp_clk_req,
    output logic            o_comp_clk_ack,
    input  logic            o_req_vld,
    input  upli_req_t       o_req,
    input  logic            o_orig_vld,
    input  upli_origdata_t  o_orig,
    output upli_credit_t    o_req_cr,
    output upli_credit_t    o_orig_cr,
    output logic            o_rd_vld,
    output upli_rdrsp_t     o_rd,
    output logic            o_wr_vld,
    output upli_wrrsp_t     o_wr,
    input  upli_credit_t    o_rd_cr,
    input  upli_credit_t    o_wr_cr,
    // ---------------- UPLI interface C (accelerator Completer)
    output logic            c_orig_clk_req,
    output logic            c_orig_clk_ack,
    input  logic            c_comp_clk_req,
    input  logic            c_comp_clk_ack,
    output logic            c_req_vld,
    output upli_req_t       c_req,
    output logic            c_orig_vld,
    output upli_origdata_t  c_orig,
    input  upli_credit_t    c_req_cr,
    input  upli_credit_t    c_orig_cr,
    input  logic            c_rd_vld,
    input  upli_rdrsp_t     c_rd,
    input  logic            c_wr_vld,
    input  upli_wrrsp_t     c_wr,
    output upli_credit_t    c_rd_cr,
    output upli_credit_t    c_wr_cr,
    // ---------------- RS-PCS interface, TDM over the ports
    output logic            pcs_tx_valid,
    output logic [1:0]      pcs_tx_port_id,
    output blk_t [7:0]      pcs_tx_blk,
    output logic            pcs_tx_flit_start,
    output logic            pcs_tx_am,
    input  logic            pcs_rx_valid,
    input  logic [1:0]      pcs_rx_port_id,
    input  logic [3:0]      pcs_rx_n,
    input  blk_t [7:0]      pcs_rx_blk,
    // ---------------- management
    input  logic [NUM_PORTS-1:0]       dl_fw_enable,
    input  logic [9:0]                 cfg_dev_id,
    input  logic                       cfg_rs_resil,
    input  logic [NUM_PORTS-1:0]       cfg_rs_pl_id,
    input  logic                       cfg_rs_ram_en,
    output logic [NUM_PORTS-1:0]       link_up,
    output logic [NUM_PORTS-1:0][1:0]  link_state,
    output logic [NUM_PORTS-1:0][7:0]  dl_ev,
    output logic [NUM_PORTS-1:0][9:0]  tl_err,
    output logic [NUM_PORTS-1:0]       tl_peer_init_done,
    output logic [7:0]                 upli_err,
    output logic [NUM_PORTS-1:0][1:0]  rs_link_fault,
    output logic [NUM_PORTS-1:0][1:0]  rs_err
);
  logic         tx_dp_active, tx_dp_valid, tx_dp_flit_start, tx_pd_ready, tx_pd_flit_start, tx_pd_group_start;
  logic         rx_pd_valid, rx_pd_flit_start, rx_pd_data_err;
  logic [1:0]   tx_dp_port_id, tx_pd_port_id, rx_pd_port_id;
  logic [511:0] tx_dp_data, rx_pd_data;
  logic [3:0]   rx_pd_link_event;

  ualink_station #(
      .NUM_PORTS(NUM_PORTS), .UPLI_NUM_VC(UPLI_NUM_VC),
      .UPLI_REQ_POOL(UPLI_REQ_POOL), .UPLI_REQ_VC(UPLI_REQ_VC), .UPLI_ORIG_POOL(UPLI_ORIG_POOL),
      .UPLI_ORIG_VC(UPLI_ORIG_VC), .UPLI_RD_POOL(UPLI_RD_POOL), .UPLI_RD_VC(UPLI_RD_VC),
      .UPLI_WR_POOL(UPLI_WR_POOL), .UPLI_WR_VC(UPLI_WR_VC),
      .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q), .TL_REQ_DATA(TL_REQ_DATA), .TL_RSP_DATA(TL_RSP_DATA),
      .TL_ROW_BITS(TL_ROW_BITS), .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V), .DL_ACK_TIMEOUT(DL_ACK_TIMEOUT),
      .DL_REPLAY_LIMIT(DL_REPLAY_LIMIT), .DL_FAULT_DELAY(DL_FAULT_DELAY), .DL_LF_HOLD(DL_LF_HOLD)
  ) u_station (
      .clk, .rst_n,
      .o_orig_clk_req, .o_orig_clk_ack, .o_comp_clk_req, .o_comp_clk_ack,
      .o_req_vld, .o_req, .o_orig_vld, .o_orig, .o_req_cr, .o_orig_cr,
      .o_rd_vld, .o_rd, .o_wr_vld, .o_wr, .o_rd_cr, .o_wr_cr,
      .c_orig_clk_req, .c_orig_clk_ack, .c_comp_clk_req, .c_comp_clk_ack,
      .c_req_vld, .c_req, .c_orig_vld, .c_orig, .c_req_cr, .c_orig_cr,
      .c_rd_vld, .c_rd, .c_wr_vld, .c_wr, .c_rd_cr, .c_wr_cr,
      .tx_dp_active, .tx_dp_valid, .tx_dp_flit_start, .tx_dp_port_id, .tx_dp_data,
      .tx_pd_ready, .tx_pd_port_id, .tx_pd_flit_start, .tx_pd_group_start,
      .rx_pd_valid, .rx_pd_port_id, .rx_pd_flit_start, .rx_pd_data, .rx_pd_data_err, .rx_pd_link_event,
      .dl_fw_enable, .cfg_dev_id, .link_up, .link_state, .dl_ev, .tl_err, .tl_peer_init_done, .upli_err
  );

  ualink_rs #(
      .NP(NUM_PORTS), .R2V(DL_R2V), .AM_PERIOD(RS_AM_PERIOD), .RAM_PERIOD(RS_RAM_PERIOD),
      .RM_PERIOD(RS_RM_PERIOD), .GROUP(RS_GROUP)
  ) u_rs (
      .clk, .rst_n,
      .tx_dp_active, .tx_dp_valid, .tx_dp_flit_start, .tx_dp_port_id, .tx_dp_data,
      .tx_dp_command(3'd0), .tx_dp_uerr(1'b0),
      .tx_pd_ready, .tx_pd_port_id, .tx_pd_flit_start, .tx_pd_group_start,
      .rx_pd_valid, .rx_pd_port_id, .rx_pd_flit_start, .rx_pd_data, .rx_pd_data_err, .rx_pd_link_event,
      .pcs_tx_valid, .pcs_tx_port_id, .pcs_tx_blk, .pcs_tx_flit_start, .pcs_tx_am,
      .pcs_rx_valid, .pcs_rx_port_id, .pcs_rx_n, .pcs_rx_blk,
      .cfg_resil(cfg_rs_resil), .cfg_pl_id(cfg_rs_pl_id), .cfg_ram_en(cfg_rs_ram_en),
      .link_fault(rs_link_fault), .err(rs_err)
  );
endmodule
