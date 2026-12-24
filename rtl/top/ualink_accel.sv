// UALink accelerator station with its management: ualink_station_phy (UPLI + TL + DL per port, RS, PCS
// + RS-FEC), UPLI parity at the accelerator boundary (upli_parity, CS 3.1.1) and the configuration and
// status space (ualink_csr, an APB3 slave: docs/csr.md) with an interrupt. Configuration, Link Folding
// requests, firmware enables, RAS control and every status and counter go through the registers.
module ualink_accel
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
    // ---------------- UPLI parity (CS 3.1.1): bundles as upli_parity
    input  logic [3:0]      o_req_par,
    input  logic [10:0]     o_orig_par,
    output logic [10:0]     o_rd_par,
    output logic [2:0]      o_wr_par,
    output logic [3:0]      c_req_par,
    output logic [10:0]     c_orig_par,
    input  logic [10:0]     c_rd_par,
    input  logic [2:0]      c_wr_par,
    input  logic [3:0][1:0] cr_par_in,        // {ctl, vld} of c_req_cr, c_orig_cr, o_rd_cr, o_wr_cr
    output logic [3:0][1:0] cr_par_out,       // {ctl, vld} of o_req_cr, o_orig_cr, c_rd_cr, c_wr_cr
    // ---------------- PMA interface, TDM over the PLs (544-bit words, 10 per RS(544, 514) codeword)
    output logic            pma_tx_valid,
    output logic [1:0]      pma_tx_port_id,
    output logic [543:0]    pma_tx_data,
    input  logic            pma_rx_valid,
    input  logic [1:0]      pma_rx_port_id,
    input  logic [543:0]    pma_rx_data,
    input  logic [NPL-1:0]  pma_rx_sd,           // per PL: signal detect
    // ---------------- management: APB3 slave (docs/csr.md), interrupt
    input  logic            psel,
    input  logic            penable,
    input  logic            pwrite,
    input  logic [11:0]     paddr,
    input  logic [31:0]     pwdata,
    output logic [31:0]     prdata,
    output logic            pready,
    output logic            pslverr,
    output logic            irq
);
  localparam int NP = NUM_PORTS;

  // ---------------- station-side UPLI after the parity checks
  logic           s_o_req_vld, s_o_orig_vld, s_c_rd_vld, s_c_wr_vld;
  upli_origdata_t s_o_orig;
  upli_rdrsp_t    s_c_rd;
  upli_credit_t   s_c_req_cr, s_c_orig_cr, s_o_rd_cr, s_o_wr_cr;
  logic [21:0]    par_err;
  logic           par_ctl_err;
  logic [1:0]     par_poison;

  upli_parity u_par (
      .a_o_req_vld(o_req_vld), .a_o_req(o_req), .a_o_req_par(o_req_par),
      .a_o_orig_vld(o_orig_vld), .a_o_orig(o_orig), .a_o_orig_par(o_orig_par),
      .a_c_rd_vld(c_rd_vld), .a_c_rd(c_rd), .a_c_rd_par(c_rd_par),
      .a_c_wr_vld(c_wr_vld), .a_c_wr(c_wr), .a_c_wr_par(c_wr_par),
      .s_o_req_vld, .s_o_orig_vld, .s_o_orig, .s_c_rd_vld, .s_c_rd, .s_c_wr_vld,
      .a_c_req_cr(c_req_cr), .a_c_orig_cr(c_orig_cr), .a_o_rd_cr(o_rd_cr), .a_o_wr_cr(o_wr_cr),
      .a_cr_par(cr_par_in), .s_c_req_cr, .s_c_orig_cr, .s_o_rd_cr, .s_o_wr_cr,
      .o_rd_vld, .o_rd, .o_wr_vld, .o_wr, .c_req_vld, .c_req, .c_orig_vld, .c_orig,
      .o_req_cr, .o_orig_cr, .c_rd_cr, .c_wr_cr,
      .o_rd_par, .o_wr_par, .c_req_par, .c_orig_par, .cr_par(cr_par_out),
      .err(par_err), .ctl_err(par_ctl_err), .poison(par_poison)
  );

  // ---------------- configuration and status (station widths); register bits of absent ports, and
  // the interrupt registers (used inside ualink_csr), are not used here
  /* verilator lint_off UNUSEDSIGNAL */
  logic [3:0]        dl_fw_enable4, dl_err_inject4, lw_req4, lw_lock_clr4, lw_prio4;
  logic [15:0]       lw_tgt16;
  logic [9:0]        cfg_dev_id;
  logic              cfg_rs_ram_en, cfg_recover_en, ras_en, ras_data_as_ctl, ras_clr, fec_cnt_clr, cnt_clr;
  logic [8:0]        irq_en, irq_status;
  logic [21:0]       par_err_log;
  logic              lw_nack0, lw_nack1, lw_nack2, lw_nack3;
  logic [15:0]       sec_swap_delay, sec_swap_timeout;
  logic [NP-1:0]     lw_busy, lw_lock, lw_nack, link_up, tl_peer_init_done;
  logic [NP-1:0][3:0] lw_tgt, lw_cur, dl_res_err;
  logic [NP-1:0][1:0][2:0] dl_sub_state;
  logic [NP-1:0][1:0] link_state;
  logic [NP-1:0][7:0] dl_ev;
  logic [NP-1:0][9:0] tl_err;
  logic [7:0]        upli_err;
  logic [3:0]        pl_off, tx_uerr;
  logic [NPL-1:0][1:0] rs_link_fault, rs_err;
  logic [NPL-1:0]    pcs_lock;
  logic [NPL-1:0][31:0] fec_corr_cw, fec_uncorr_cw, fec_corr_sym;
  ras_pkg::ras_ctl_t  ras_ctl;
  ras_pkg::ras_stat_t ras_stat;
  sec_cfg_pkg::sec_stat_t sec_stat;
  /* verilator lint_on UNUSEDSIGNAL */

  for (genvar p = 0; p < NP; p++) begin : g_lw
    assign lw_tgt[p] = lw_tgt16[4*p +: 4];
  end
  assign ras_ctl = '{en: ras_en, clr: ras_clr, data_err_as_ctl: ras_data_as_ctl,
                     ext_ctl_err: par_ctl_err, ext_poison: par_poison};

  // ---------------- UALinkSec configuration (SEC_* registers; the master keys are write-only)
  logic        sec_en, sec_enc, sec_auth, sec_pcrc, sec_inc_en, sec_start, sec_swap;
  logic [31:0] sec_threshold;
  logic [9:0]  sec_peer_id0, sec_peer_id1, sec_peer_port0, sec_peer_port1;
  logic        sec_peer_en0, sec_peer_en1;
  logic [31:0] sec_mk0, sec_mk1, sec_mk2, sec_mk3, sec_mk4, sec_mk5, sec_mk6, sec_mk7;
  logic [31:0] sec_mk8, sec_mk9, sec_mk10, sec_mk11, sec_mk12, sec_mk13, sec_mk14, sec_mk15;
  logic [9:0]  sec_inc_id, sec_inc_port;
  logic [31:0] sec_inc_mk0, sec_inc_mk1, sec_inc_mk2, sec_inc_mk3, sec_inc_mk4, sec_inc_mk5, sec_inc_mk6;
  logic [31:0] sec_inc_mk7, sec_inc_mk8, sec_inc_mk9, sec_inc_mk10, sec_inc_mk11, sec_inc_mk12, sec_inc_mk13;
  logic [31:0] sec_inc_mk14, sec_inc_mk15;
  sec_cfg_pkg::sec_cfg_t sec_cfg;
  always_comb begin
    sec_cfg                   = '0;
    sec_cfg.en                = sec_en;
    sec_cfg.enc               = sec_enc;
    sec_cfg.auth              = sec_auth;
    sec_cfg.pcrc              = sec_pcrc;
    sec_cfg.inc_en            = sec_inc_en;
    sec_cfg.inc_id            = sec_inc_id;
    sec_cfg.inc_port_base     = sec_inc_port;
    sec_cfg.start             = sec_start;
    sec_cfg.swap              = sec_swap;
    sec_cfg.swap_delay        = sec_swap_delay;
    sec_cfg.swap_timeout      = sec_swap_timeout;
    sec_cfg.threshold         = sec_threshold;
    sec_cfg.acc_id            = cfg_dev_id;
    sec_cfg.peer_id[0]        = sec_peer_id0;
    sec_cfg.peer_id[1]        = sec_peer_id1;
    sec_cfg.peer_port_base[0] = sec_peer_port0;
    sec_cfg.peer_port_base[1] = sec_peer_port1;
    sec_cfg.peer_en           = {sec_peer_en1, sec_peer_en0};
    sec_cfg.master[0] = {sec_mk7, sec_mk6, sec_mk5, sec_mk4, sec_mk3, sec_mk2, sec_mk1, sec_mk0};
    sec_cfg.master[1] = {sec_mk15, sec_mk14, sec_mk13, sec_mk12, sec_mk11, sec_mk10, sec_mk9, sec_mk8};
    sec_cfg.inc_master[0] = {sec_inc_mk7, sec_inc_mk6, sec_inc_mk5, sec_inc_mk4,
                             sec_inc_mk3, sec_inc_mk2, sec_inc_mk1, sec_inc_mk0};
    sec_cfg.inc_master[1] = {sec_inc_mk15, sec_inc_mk14, sec_inc_mk13, sec_inc_mk12,
                             sec_inc_mk11, sec_inc_mk10, sec_inc_mk9, sec_inc_mk8};
  end

  ualink_station_phy #(
      .NUM_PORTS(NUM_PORTS), .UPLI_NUM_VC(UPLI_NUM_VC),
      .UPLI_REQ_BUFS(UPLI_REQ_BUFS), .UPLI_ORIG_BUFS(UPLI_ORIG_BUFS), .UPLI_RD_BUFS(UPLI_RD_BUFS),
      .UPLI_WR_BUFS(UPLI_WR_BUFS), .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q),
      .TL_REQ_DATA(TL_REQ_DATA), .TL_RSP_DATA(TL_RSP_DATA), .TL_ROW_BITS(TL_ROW_BITS),
      .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V), .DL_ACK_TIMEOUT(DL_ACK_TIMEOUT),
      .DL_REPLAY_LIMIT(DL_REPLAY_LIMIT), .DL_FAULT_DELAY(DL_FAULT_DELAY), .DL_LF_HOLD(DL_LF_HOLD),
      .DL_RESIL(DL_RESIL), .DL_UERR_HOLD(DL_UERR_HOLD), .RS_AM_PERIOD(RS_AM_PERIOD),
      .RS_RAM_PERIOD(RS_RAM_PERIOD), .RS_RM_PERIOD(RS_RM_PERIOD), .RS_GROUP(RS_GROUP), .SEC(SEC)
  ) u_phy (
      .clk, .rst_n,
      .o_orig_clk_req, .o_orig_clk_ack, .o_comp_clk_req, .o_comp_clk_ack,
      .o_req_vld(s_o_req_vld), .o_req, .o_orig_vld(s_o_orig_vld), .o_orig(s_o_orig), .o_req_cr, .o_orig_cr,
      .o_rd_vld, .o_rd, .o_wr_vld, .o_wr, .o_rd_cr(s_o_rd_cr), .o_wr_cr(s_o_wr_cr),
      .c_orig_clk_req, .c_orig_clk_ack, .c_comp_clk_req, .c_comp_clk_ack,
      .c_req_vld, .c_req, .c_orig_vld, .c_orig, .c_req_cr(s_c_req_cr), .c_orig_cr(s_c_orig_cr),
      .c_rd_vld(s_c_rd_vld), .c_rd(s_c_rd), .c_wr_vld(s_c_wr_vld), .c_wr, .c_rd_cr, .c_wr_cr,
      .pma_tx_valid, .pma_tx_port_id, .pma_tx_data, .pma_rx_valid, .pma_rx_port_id, .pma_rx_data, .pma_rx_sd,
      .dl_fw_enable(dl_fw_enable4[NP-1:0]), .cfg_dev_id, .cfg_rs_ram_en,
      .dl_err_inject(dl_err_inject4[NP-1:0]), .lw_req(lw_req4[NP-1:0]), .lw_tgt, .lw_prio(lw_prio4[NP-1:0]),
      .lw_lock_clr(lw_lock_clr4[NP-1:0]), .cfg_recover_en, .lw_busy, .lw_lock, .lw_nack, .lw_cur,
      .dl_sub_state, .dl_res_err, .pl_off, .tx_uerr, .link_up, .link_state, .dl_ev, .tl_err,
      .tl_peer_init_done, .upli_err, .rs_link_fault, .rs_err,
      .fec_cnt_clr, .pcs_lock, .fec_corr_cw, .fec_uncorr_cw, .fec_corr_sym, .ras_ctl, .ras_stat, .sec_cfg, .sec_stat
  );

  // ---------------- status padded to the register widths (4 ports, 4 PLs)
  logic [3:0][1:0]      link_state_r, rs_link_fault_r, rs_err_r;
  logic [3:0]           link_up_r, peer_r, busy_r, lock_r, nack_r, pcs_lock_r;
  logic [3:0][3:0]      lw_cur_r, res_err_r;
  logic [3:0][1:0][2:0] sub_r;
  logic [3:0][7:0]      dl_ev_r;
  logic [3:0][9:0]      tl_err_r;
  logic [3:0][31:0]     corr_r, uncorr_r, sym_r;
  always_comb begin
    link_state_r = '0; rs_link_fault_r = '0; rs_err_r = '0; link_up_r = '0; peer_r = '0; busy_r = '0;
    lock_r = '0; nack_r = '0; pcs_lock_r = '0; lw_cur_r = '0; res_err_r = '0; sub_r = '0; dl_ev_r = '0;
    tl_err_r = '0; corr_r = '0; uncorr_r = '0; sym_r = '0;
    for (int p = 0; p < NP; p++) begin
      link_state_r[p] = link_state[p];
      link_up_r[p]    = link_up[p];
      peer_r[p]       = tl_peer_init_done[p];
      busy_r[p]       = lw_busy[p];
      lock_r[p]       = lw_lock[p];
      nack_r[p]       = lw_nack[p];
      lw_cur_r[p]     = lw_cur[p];
      res_err_r[p]    = dl_res_err[p];
      sub_r[p]        = dl_sub_state[p];
      dl_ev_r[p]      = dl_ev[p];
      tl_err_r[p]     = tl_err[p];
    end
    for (int q = 0; q < NPL; q++) begin
      rs_link_fault_r[q] = rs_link_fault[q];
      rs_err_r[q]        = rs_err[q];
      pcs_lock_r[q]      = pcs_lock[q];
      corr_r[q]          = fec_corr_cw[q];
      uncorr_r[q]        = fec_uncorr_cw[q];
      sym_r[q]           = fec_corr_sym[q];
    end
  end

  ualink_csr u_csr (
      .clk, .rst_n, .psel, .penable, .pwrite, .paddr, .pwdata, .prdata, .pready, .pslverr,
      .cfg_dev_id, .cfg_rs_ram_en, .cfg_recover_en, .ras_en, .ras_data_as_ctl,
      .dl_fw_enable(dl_fw_enable4), .dl_err_inject(dl_err_inject4), .lw_req(lw_req4), .lw_lock_clr(lw_lock_clr4),
      .ras_clr, .fec_cnt_clr, .cnt_clr, .lw_tgt(lw_tgt16), .lw_prio(lw_prio4), .irq_en, .irq_status,
      .lw_nack0, .lw_nack1, .lw_nack2, .lw_nack3, .par_err_log,
      .link_state(link_state_r), .link_up(link_up_r), .tl_peer_init_done(peer_r), .lw_busy(busy_r),
      .lw_lock(lock_r), .lw_nack(nack_r), .lw_cur(lw_cur_r), .dl_sub_state(sub_r), .dl_res_err(res_err_r),
      .dl_ev(dl_ev_r), .tl_err(tl_err_r), .upli_err, .rs_link_fault(rs_link_fault_r), .rs_err(rs_err_r),
      .pl_off, .tx_uerr, .pcs_lock(pcs_lock_r), .fec_corr_cw(corr_r), .fec_uncorr_cw(uncorr_r),
      .fec_corr_sym(sym_r), .ras_stat, .par_err, .irq,
      .sec_en, .sec_enc, .sec_auth, .sec_pcrc, .sec_inc_en, .sec_start, .sec_swap,
      .sec_swap_delay, .sec_swap_timeout, .sec_threshold,
      .sec_peer_id0, .sec_peer_id1,
      .sec_peer_port0, .sec_peer_port1, .sec_peer_en0, .sec_peer_en1,
      .sec_mk0, .sec_mk1, .sec_mk2, .sec_mk3, .sec_mk4, .sec_mk5, .sec_mk6,
      .sec_mk7, .sec_mk8, .sec_mk9, .sec_mk10, .sec_mk11, .sec_mk12, .sec_mk13, .sec_mk14, .sec_mk15,
      .sec_inc_id, .sec_inc_port, .sec_inc_mk0, .sec_inc_mk1, .sec_inc_mk2, .sec_inc_mk3, .sec_inc_mk4,
      .sec_inc_mk5, .sec_inc_mk6, .sec_inc_mk7, .sec_inc_mk8, .sec_inc_mk9, .sec_inc_mk10, .sec_inc_mk11,
      .sec_inc_mk12, .sec_inc_mk13, .sec_inc_mk14, .sec_inc_mk15, .sec_stat
  );
endmodule
