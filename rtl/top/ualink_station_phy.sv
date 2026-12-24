// UALink accelerator station down to the PMA: ualink_station_rs (UPLI + TL + DL per port, RS) on
// ualink_pcs (PCS + RS(544, 514) FEC per PL, DL/PL 3.3-3.4). Towards the PMA / SerDes: 544-bit words,
// TDM over the PLs (see ualink_pcs). The PCS counters and lock status are for RAS / management.
module ualink_station_phy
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
    // ---------------- PMA interface, TDM over the PLs (544-bit words, 10 per RS(544, 514) codeword)
    output logic            pma_tx_valid,
    output logic [1:0]      pma_tx_port_id,
    output logic [543:0]    pma_tx_data,
    input  logic            pma_rx_valid,
    input  logic [1:0]      pma_rx_port_id,
    input  logic [543:0]    pma_rx_data,
    input  logic [NPL-1:0]  pma_rx_sd,           // per PL: signal detect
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
    // ---------------- PCS status (per PL)
    input  logic                       fec_cnt_clr,
    output logic [NPL-1:0]             pcs_lock,
    output logic [NPL-1:0][31:0]       fec_corr_cw,
    output logic [NPL-1:0][31:0]       fec_uncorr_cw,
    output logic [NPL-1:0][31:0]       fec_corr_sym,
    // ---------------- RAS (ualink_ras)
    input  ras_pkg::ras_ctl_t          ras_ctl,
    output ras_pkg::ras_stat_t         ras_stat,
    input  sec_cfg_pkg::sec_cfg_t      sec_cfg,
    output sec_cfg_pkg::sec_stat_t     sec_stat
);
  logic         pcs_tx_valid, pcs_tx_flit_start, pcs_tx_am, pcs_rx_valid;
  logic [1:0]   pcs_tx_port_id, pcs_rx_port_id;
  logic [3:0]   pcs_rx_n;
  blk_t [7:0]   pcs_tx_blk, pcs_rx_blk;

  ualink_station_rs #(
      .NUM_PORTS(NUM_PORTS), .UPLI_NUM_VC(UPLI_NUM_VC),
      .UPLI_REQ_BUFS(UPLI_REQ_BUFS), .UPLI_ORIG_BUFS(UPLI_ORIG_BUFS), .UPLI_RD_BUFS(UPLI_RD_BUFS),
      .UPLI_WR_BUFS(UPLI_WR_BUFS), .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q),
      .TL_REQ_DATA(TL_REQ_DATA), .TL_RSP_DATA(TL_RSP_DATA), .TL_ROW_BITS(TL_ROW_BITS),
      .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V), .DL_ACK_TIMEOUT(DL_ACK_TIMEOUT),
      .DL_REPLAY_LIMIT(DL_REPLAY_LIMIT), .DL_FAULT_DELAY(DL_FAULT_DELAY), .DL_LF_HOLD(DL_LF_HOLD),
      .DL_RESIL(DL_RESIL), .DL_UERR_HOLD(DL_UERR_HOLD), .RS_AM_PERIOD(RS_AM_PERIOD),
      .RS_RAM_PERIOD(RS_RAM_PERIOD), .RS_RM_PERIOD(RS_RM_PERIOD), .RS_GROUP(RS_GROUP), .SEC(SEC)
  ) u_rs (.*);

  ualink_pcs #(.NPL(NPL), .AM_PERIOD(RS_AM_PERIOD), .RAM_PERIOD(RS_RAM_PERIOD)) u_pcs (.*);
endmodule
