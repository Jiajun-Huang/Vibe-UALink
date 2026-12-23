// Standalone APB3 CSR testbench for ualink_csr (dv/vip/tests/blocks/blk_apb_csr.py).
// Exposes the APB3 slave interface (prefix a_), all status inputs, and all CSR control/secret/irq outputs.
module tb_apb_csr (
    input logic clk,
    input logic rst_n
);
  logic        a_psel, a_penable, a_pwrite, a_pready, a_pslverr;
  logic [11:0] a_paddr;
  logic [31:0] a_pwdata, a_prdata;

  // CSR outputs
  logic [9:0]  cfg_dev_id;
  logic [0:0]  cfg_rs_ram_en, cfg_recover_en, ras_en, ras_data_as_ctl;
  logic [3:0]  dl_fw_enable, dl_err_inject, lw_req, lw_lock_clr;
  logic [0:0]  ras_clr, fec_cnt_clr, cnt_clr;
  logic [15:0] lw_tgt;
  logic [3:0]  lw_prio;
  logic [8:0]  irq_en, irq_status;
  logic [0:0]  lw_nack0, lw_nack1, lw_nack2, lw_nack3;
  logic [21:0] par_err_log;
  logic [0:0]  sec_en, sec_enc, sec_auth, sec_pcrc, sec_inc_en, sec_start, sec_swap;
  logic [15:0] sec_swap_delay, sec_swap_timeout;
  logic [31:0] sec_threshold;
  logic [9:0]  sec_peer_id0, sec_peer_port0, sec_peer_id1, sec_peer_port1;
  logic [0:0]  sec_peer_en0, sec_peer_en1;
  logic [31:0] sec_mk0, sec_mk1, sec_mk2, sec_mk3, sec_mk4, sec_mk5, sec_mk6, sec_mk7;
  logic [31:0] sec_mk8, sec_mk9, sec_mk10, sec_mk11, sec_mk12, sec_mk13, sec_mk14, sec_mk15;
  logic [9:0]  sec_inc_id, sec_inc_port;
  logic [31:0] sec_inc_mk0, sec_inc_mk1, sec_inc_mk2, sec_inc_mk3, sec_inc_mk4, sec_inc_mk5, sec_inc_mk6;
  logic [31:0] sec_inc_mk7, sec_inc_mk8, sec_inc_mk9, sec_inc_mk10, sec_inc_mk11, sec_inc_mk12, sec_inc_mk13;
  logic [31:0] sec_inc_mk14, sec_inc_mk15;
  logic        irq;

  // Status inputs driven from cocotb
  logic [3:0][1:0]      link_state;
  logic [3:0]           link_up, tl_peer_init_done, lw_busy, lw_lock, lw_nack;
  logic [3:0][3:0]      lw_cur, dl_res_err;
  logic [3:0][1:0][2:0] dl_sub_state;
  logic [3:0][7:0]      dl_ev;
  logic [3:0][9:0]      tl_err;
  logic [7:0]           upli_err;
  logic [3:0][1:0]      rs_link_fault, rs_err;
  logic [3:0]           pl_off, tx_uerr, pcs_lock;
  logic [3:0][31:0]     fec_corr_cw, fec_uncorr_cw, fec_corr_sym;
  sec_cfg_pkg::sec_stat_t sec_stat;
  ras_pkg::ras_stat_t     ras_stat;
  logic [21:0]          par_err;

  ualink_csr u_dut (
      .clk, .rst_n,
      .psel(a_psel), .penable(a_penable), .pwrite(a_pwrite), .paddr(a_paddr),
      .pwdata(a_pwdata), .prdata(a_prdata), .pready(a_pready), .pslverr(a_pslverr),
      .cfg_dev_id, .cfg_rs_ram_en, .cfg_recover_en, .ras_en, .ras_data_as_ctl,
      .dl_fw_enable, .dl_err_inject, .lw_req, .lw_lock_clr,
      .ras_clr, .fec_cnt_clr, .cnt_clr, .lw_tgt, .lw_prio,
      .irq_en, .irq_status, .lw_nack0, .lw_nack1, .lw_nack2, .lw_nack3, .par_err_log,
      .sec_en, .sec_enc, .sec_auth, .sec_pcrc, .sec_inc_en, .sec_start, .sec_swap,
      .sec_swap_delay, .sec_swap_timeout,
      .sec_threshold,
      .sec_peer_id0, .sec_peer_port0, .sec_peer_en0,
      .sec_peer_id1, .sec_peer_port1, .sec_peer_en1,
      .sec_mk0, .sec_mk1, .sec_mk2, .sec_mk3, .sec_mk4, .sec_mk5, .sec_mk6, .sec_mk7,
      .sec_mk8, .sec_mk9, .sec_mk10, .sec_mk11, .sec_mk12, .sec_mk13, .sec_mk14, .sec_mk15,
      .sec_inc_id, .sec_inc_port,
      .sec_inc_mk0, .sec_inc_mk1, .sec_inc_mk2, .sec_inc_mk3, .sec_inc_mk4, .sec_inc_mk5, .sec_inc_mk6, .sec_inc_mk7,
      .sec_inc_mk8, .sec_inc_mk9, .sec_inc_mk10, .sec_inc_mk11, .sec_inc_mk12, .sec_inc_mk13, .sec_inc_mk14,
      .sec_inc_mk15,
      .link_state, .link_up, .tl_peer_init_done, .lw_busy, .lw_lock, .lw_nack, .lw_cur,
      .dl_sub_state, .dl_res_err, .dl_ev, .tl_err, .upli_err,
      .rs_link_fault, .rs_err, .pl_off, .tx_uerr, .pcs_lock,
      .fec_corr_cw, .fec_uncorr_cw, .fec_corr_sym,
      .sec_stat, .ras_stat, .par_err, .irq
  );
endmodule
