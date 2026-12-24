// UALink accelerator station down to the RS-PCS interface: ualink_station (UPLI + TL + DL per port)
// with its App. B DL-PL interface connected to ualink_rs (Reconciliation Sublayer, DL/PL 3.2).
// Towards the PCS: words of 8 64B/66B blocks, TDM over the PLs (see ualink_rs).
//
// DL_RESIL = 1: Link Resiliency, NUM_PORTS DLs (1 or 2) on 2 x NUM_PORTS PLs; the RS runs with
// cfg_resil and PL IDs 0 / 1 for each DL's PLs A / B. The DL drives tx_dp_command (PwrDn, Link Folding)
// and tx_dp_uerr (error containment).
module ualink_station_rs
  import ualink_pkg::*;
  import upli_cfg_pkg::*;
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
    parameter upli_bufs_t UPLI_REQ_BUFS = upli_bufs_same(UPLI_REQ_POOL, UPLI_REQ_VC, UPLI_NUM_VC),
    parameter upli_bufs_t UPLI_ORIG_BUFS = upli_bufs_same(UPLI_ORIG_POOL, UPLI_ORIG_VC, UPLI_NUM_VC),
    parameter upli_bufs_t UPLI_RD_BUFS = upli_bufs_same(UPLI_RD_POOL, UPLI_RD_VC, UPLI_NUM_VC),
    parameter upli_bufs_t UPLI_WR_BUFS = upli_bufs_same(UPLI_WR_POOL, UPLI_WR_VC, UPLI_NUM_VC),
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
    parameter bit DL_RESIL        = 1'b0,
    parameter int DL_UERR_HOLD    = 1000,
    parameter int RS_AM_PERIOD    = 4096,
    parameter int RS_RAM_PERIOD   = 32,
    parameter int RS_RM_PERIOD    = 1024,
    parameter int RS_GROUP        = 4,
    parameter bit SEC             = 1'b0,    // UALinkSec (ualink_station)
    localparam int NPL            = DL_RESIL ? 2 * NUM_PORTS : NUM_PORTS    // PLs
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
    input  logic                       cfg_rs_ram_en,
    // ---------------- error containment and Link Folding, per port (ualink_dl)
    input  logic [NUM_PORTS-1:0]       dl_err_inject,
    input  logic [NUM_PORTS-1:0]       lw_req,
    input  logic [NUM_PORTS-1:0][3:0]  lw_tgt,
    input  logic [NUM_PORTS-1:0]       lw_prio,
    input  logic [NUM_PORTS-1:0]       lw_lock_clr,
    input  logic                       cfg_recover_en,
    output logic [NUM_PORTS-1:0]       lw_busy,
    output logic [NUM_PORTS-1:0]       lw_lock,
    output logic [NUM_PORTS-1:0]       lw_nack,
    output logic [NUM_PORTS-1:0][3:0]  lw_cur,
    output logic [NUM_PORTS-1:0][1:0][2:0] dl_sub_state,
    output logic [NUM_PORTS-1:0][3:0]  dl_res_err,
    output logic [3:0]                 pl_off,          // per PL: PMD low power
    output logic [3:0]                 tx_uerr,         // per PL: tx_dp_uerr seen by the RS (sticky until reset)
    output logic [NUM_PORTS-1:0]       link_up,
    output logic [NUM_PORTS-1:0][1:0]  link_state,
    output logic [NUM_PORTS-1:0][7:0]  dl_ev,
    output logic [NUM_PORTS-1:0][9:0]  tl_err,
    output logic [NUM_PORTS-1:0]       tl_peer_init_done,
    output logic [7:0]                 upli_err,
    output logic [NPL-1:0][1:0]        rs_link_fault,   // per PL
    output logic [NPL-1:0][1:0]        rs_err,
    // ---------------- RAS (ualink_ras)
    input  ras_pkg::ras_ctl_t          ras_ctl,
    output ras_pkg::ras_stat_t         ras_stat,
    input  sec_cfg_pkg::sec_cfg_t      sec_cfg,
    output sec_cfg_pkg::sec_stat_t     sec_stat
);
  logic         tx_dp_active, tx_dp_valid, tx_dp_flit_start, tx_pd_ready, tx_pd_flit_start, tx_pd_group_start;
  logic [2:0]   tx_dp_command;
  logic         tx_dp_uerr;
  logic         rx_pd_valid, rx_pd_flit_start, rx_pd_data_err;
  logic [1:0]   tx_dp_port_id, tx_pd_port_id, rx_pd_port_id;
  logic [511:0] tx_dp_data, rx_pd_data;
  logic [3:0]   rx_pd_link_event;

  ualink_station #(
      .NUM_PORTS(NUM_PORTS), .UPLI_NUM_VC(UPLI_NUM_VC),
      .UPLI_REQ_BUFS(UPLI_REQ_BUFS), .UPLI_ORIG_BUFS(UPLI_ORIG_BUFS), .UPLI_RD_BUFS(UPLI_RD_BUFS),
      .UPLI_WR_BUFS(UPLI_WR_BUFS),
      .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q), .TL_REQ_DATA(TL_REQ_DATA), .TL_RSP_DATA(TL_RSP_DATA),
      .TL_ROW_BITS(TL_ROW_BITS), .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V), .DL_ACK_TIMEOUT(DL_ACK_TIMEOUT),
      .DL_REPLAY_LIMIT(DL_REPLAY_LIMIT), .DL_FAULT_DELAY(DL_FAULT_DELAY), .DL_LF_HOLD(DL_LF_HOLD),
      .DL_RESIL(DL_RESIL), .DL_UERR_HOLD(DL_UERR_HOLD), .SEC(SEC)
  ) u_station (
      .clk, .rst_n,
      .o_orig_clk_req, .o_orig_clk_ack, .o_comp_clk_req, .o_comp_clk_ack,
      .o_req_vld, .o_req, .o_orig_vld, .o_orig, .o_req_cr, .o_orig_cr,
      .o_rd_vld, .o_rd, .o_wr_vld, .o_wr, .o_rd_cr, .o_wr_cr,
      .c_orig_clk_req, .c_orig_clk_ack, .c_comp_clk_req, .c_comp_clk_ack,
      .c_req_vld, .c_req, .c_orig_vld, .c_orig, .c_req_cr, .c_orig_cr,
      .c_rd_vld, .c_rd, .c_wr_vld, .c_wr, .c_rd_cr, .c_wr_cr,
      .tx_dp_active, .tx_dp_command, .tx_dp_uerr, .tx_dp_valid, .tx_dp_flit_start, .tx_dp_port_id, .tx_dp_data,
      .tx_pd_ready, .tx_pd_port_id, .tx_pd_flit_start, .tx_pd_group_start,
      .rx_pd_valid, .rx_pd_port_id, .rx_pd_flit_start, .rx_pd_data, .rx_pd_data_err, .rx_pd_link_event,
      .dl_fw_enable, .dl_err_inject, .lw_req, .lw_tgt, .lw_prio, .lw_lock_clr, .cfg_recover_en, .lw_busy,
      .lw_lock, .lw_nack, .lw_cur, .dl_sub_state, .dl_res_err, .pl_off,
      .cfg_dev_id, .link_up, .link_state, .dl_ev, .tl_err, .tl_peer_init_done, .upli_err, .ras_ctl, .ras_stat,
      .sec_cfg, .sec_stat
  );

  always_ff @(posedge clk) begin
    if (!rst_n) tx_uerr <= '0;
    else if (tx_dp_uerr) tx_uerr[tx_dp_port_id] <= 1'b1;
  end

  logic [NPL-1:0] pl_id;
  for (genvar q = 0; q < NPL; q++) begin : g_plid
    assign pl_id[q] = DL_RESIL && q % 2 == 1;
  end

  ualink_rs #(
      .NP(NPL), .R2V(DL_R2V), .AM_PERIOD(RS_AM_PERIOD), .RAM_PERIOD(RS_RAM_PERIOD),
      .RM_PERIOD(RS_RM_PERIOD), .GROUP(RS_GROUP)
  ) u_rs (
      .clk, .rst_n,
      .tx_dp_active, .tx_dp_valid, .tx_dp_flit_start, .tx_dp_port_id, .tx_dp_data,
      .tx_dp_command, .tx_dp_uerr,
      .tx_pd_ready, .tx_pd_port_id, .tx_pd_flit_start, .tx_pd_group_start,
      .rx_pd_valid, .rx_pd_port_id, .rx_pd_flit_start, .rx_pd_data, .rx_pd_data_err, .rx_pd_link_event,
      .pcs_tx_valid, .pcs_tx_port_id, .pcs_tx_blk, .pcs_tx_flit_start, .pcs_tx_am,
      .pcs_rx_valid, .pcs_rx_port_id, .pcs_rx_n, .pcs_rx_blk,
      .cfg_resil(DL_RESIL), .cfg_pl_id(pl_id), .cfg_ram_en(cfg_rs_ram_en),
      .link_fault(rs_link_fault), .err(rs_err)
  );
endmodule
