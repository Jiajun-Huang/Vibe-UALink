// Generated file, do not edit. Source: spec/yaml/csr.yaml, generator: spec/scripts/gen_csr.py
// Configuration and status space of an accelerator station (docs/csr.md): an APB3 slave, no wait
// states, pslverr on an unmapped address.
module ualink_csr (
    input  logic        clk,
    input  logic        rst_n,
    input  logic        psel,
    input  logic        penable,
    input  logic        pwrite,
    input  logic [11:0] paddr,
    /* verilator lint_off UNUSEDSIGNAL */      // not every bit is writable
    input  logic [31:0] pwdata,
    /* verilator lint_on UNUSEDSIGNAL */
    output logic [31:0] prdata,
    output logic        pready,
    output logic        pslverr,
    // configuration and control
    output logic [9:0] cfg_dev_id,
    output logic [0:0] cfg_rs_ram_en,
    output logic [0:0] cfg_recover_en,
    output logic [0:0] ras_en,
    output logic [0:0] ras_data_as_ctl,
    output logic [3:0] dl_fw_enable,
    output logic [3:0] dl_err_inject,
    output logic [3:0] lw_req,
    output logic [3:0] lw_lock_clr,
    output logic [0:0] ras_clr,
    output logic [0:0] fec_cnt_clr,
    output logic [0:0] cnt_clr,
    output logic [15:0] lw_tgt,
    output logic [3:0] lw_prio,
    output logic [8:0] irq_en,
    output logic [8:0] irq_status,
    output logic [0:0] lw_nack0,
    output logic [0:0] lw_nack1,
    output logic [0:0] lw_nack2,
    output logic [0:0] lw_nack3,
    output logic [21:0] par_err_log,
    output logic [0:0] sec_en,
    output logic [0:0] sec_enc,
    output logic [0:0] sec_auth,
    output logic [0:0] sec_pcrc,
    output logic [0:0] sec_inc_en,
    output logic [0:0] sec_start,
    output logic [0:0] sec_swap,
    output logic [31:0] sec_threshold,
    output logic [9:0] sec_peer_id0,
    output logic [9:0] sec_peer_port0,
    output logic [0:0] sec_peer_en0,
    output logic [9:0] sec_peer_id1,
    output logic [9:0] sec_peer_port1,
    output logic [0:0] sec_peer_en1,
    output logic [15:0] sec_swap_delay,
    output logic [15:0] sec_swap_timeout,
    output logic [31:0] sec_mk0,
    output logic [31:0] sec_mk1,
    output logic [31:0] sec_mk2,
    output logic [31:0] sec_mk3,
    output logic [31:0] sec_mk4,
    output logic [31:0] sec_mk5,
    output logic [31:0] sec_mk6,
    output logic [31:0] sec_mk7,
    output logic [31:0] sec_mk8,
    output logic [31:0] sec_mk9,
    output logic [31:0] sec_mk10,
    output logic [31:0] sec_mk11,
    output logic [31:0] sec_mk12,
    output logic [31:0] sec_mk13,
    output logic [31:0] sec_mk14,
    output logic [31:0] sec_mk15,
    output logic [9:0] sec_inc_id,
    output logic [9:0] sec_inc_port,
    output logic [31:0] sec_inc_mk0,
    output logic [31:0] sec_inc_mk1,
    output logic [31:0] sec_inc_mk2,
    output logic [31:0] sec_inc_mk3,
    output logic [31:0] sec_inc_mk4,
    output logic [31:0] sec_inc_mk5,
    output logic [31:0] sec_inc_mk6,
    output logic [31:0] sec_inc_mk7,
    output logic [31:0] sec_inc_mk8,
    output logic [31:0] sec_inc_mk9,
    output logic [31:0] sec_inc_mk10,
    output logic [31:0] sec_inc_mk11,
    output logic [31:0] sec_inc_mk12,
    output logic [31:0] sec_inc_mk13,
    output logic [31:0] sec_inc_mk14,
    output logic [31:0] sec_inc_mk15,
    // status
    input  logic [3:0][1:0] link_state,
    input  logic [3:0] link_up,
    input  logic [3:0] tl_peer_init_done,
    input  logic [3:0] lw_busy,
    input  logic [3:0] lw_lock,
    input  logic [3:0] lw_nack,
    input  logic [3:0][3:0] lw_cur,
    input  logic [3:0][1:0][2:0] dl_sub_state,
    input  logic [3:0][3:0] dl_res_err,
    input  logic [3:0][7:0] dl_ev,
    input  logic [3:0][9:0] tl_err,
    input  logic [7:0] upli_err,
    input  logic [3:0][1:0] rs_link_fault,
    input  logic [3:0][1:0] rs_err,
    input  logic [3:0] pl_off,
    input  logic [3:0] tx_uerr,
    input  logic [3:0] pcs_lock,
    input  logic [3:0][31:0] fec_corr_cw,
    input  logic [3:0][31:0] fec_uncorr_cw,
    input  logic [3:0][31:0] fec_corr_sym,
    input  sec_cfg_pkg::sec_stat_t sec_stat,
    input  ras_pkg::ras_stat_t ras_stat,
    input  logic [21:0] par_err,
    output logic        irq
);
  logic wr;
  assign wr     = psel && penable && pwrite;
  assign pready = 1'b1;

  localparam logic [11:0] A_ID = 12'h000;
  localparam logic [11:0] A_CFG = 12'h004;
  localparam logic [11:0] A_CTRL = 12'h008;
  localparam logic [11:0] A_LW_CFG = 12'h00c;
  localparam logic [11:0] A_IRQ_EN = 12'h010;
  localparam logic [11:0] A_IRQ_STATUS = 12'h014;
  localparam logic [11:0] A_UPLI_ERR = 12'h018;
  localparam logic [11:0] A_LINK_P0 = 12'h040;
  localparam logic [11:0] A_LINK_P1 = 12'h044;
  localparam logic [11:0] A_LINK_P2 = 12'h048;
  localparam logic [11:0] A_LINK_P3 = 12'h04c;
  localparam logic [11:0] A_TL_ERR_P0 = 12'h060;
  localparam logic [11:0] A_TL_ERR_P1 = 12'h064;
  localparam logic [11:0] A_TL_ERR_P2 = 12'h068;
  localparam logic [11:0] A_TL_ERR_P3 = 12'h06c;
  localparam logic [11:0] A_PL_Q0 = 12'h080;
  localparam logic [11:0] A_PL_Q1 = 12'h084;
  localparam logic [11:0] A_PL_Q2 = 12'h088;
  localparam logic [11:0] A_PL_Q3 = 12'h08c;
  localparam logic [11:0] A_FEC_CORR_Q0 = 12'h100;
  localparam logic [11:0] A_FEC_UNCORR_Q0 = 12'h104;
  localparam logic [11:0] A_FEC_SYM_Q0 = 12'h108;
  localparam logic [11:0] A_FEC_CORR_Q1 = 12'h110;
  localparam logic [11:0] A_FEC_UNCORR_Q1 = 12'h114;
  localparam logic [11:0] A_FEC_SYM_Q1 = 12'h118;
  localparam logic [11:0] A_FEC_CORR_Q2 = 12'h120;
  localparam logic [11:0] A_FEC_UNCORR_Q2 = 12'h124;
  localparam logic [11:0] A_FEC_SYM_Q2 = 12'h128;
  localparam logic [11:0] A_FEC_CORR_Q3 = 12'h130;
  localparam logic [11:0] A_FEC_UNCORR_Q3 = 12'h134;
  localparam logic [11:0] A_FEC_SYM_Q3 = 12'h138;
  localparam logic [11:0] A_DLEV0_P0 = 12'h200;
  localparam logic [11:0] A_DLEV1_P0 = 12'h204;
  localparam logic [11:0] A_DLEV2_P0 = 12'h208;
  localparam logic [11:0] A_DLEV3_P0 = 12'h20c;
  localparam logic [11:0] A_DLEV0_P1 = 12'h210;
  localparam logic [11:0] A_DLEV1_P1 = 12'h214;
  localparam logic [11:0] A_DLEV2_P1 = 12'h218;
  localparam logic [11:0] A_DLEV3_P1 = 12'h21c;
  localparam logic [11:0] A_DLEV0_P2 = 12'h220;
  localparam logic [11:0] A_DLEV1_P2 = 12'h224;
  localparam logic [11:0] A_DLEV2_P2 = 12'h228;
  localparam logic [11:0] A_DLEV3_P2 = 12'h22c;
  localparam logic [11:0] A_DLEV0_P3 = 12'h230;
  localparam logic [11:0] A_DLEV1_P3 = 12'h234;
  localparam logic [11:0] A_DLEV2_P3 = 12'h238;
  localparam logic [11:0] A_DLEV3_P3 = 12'h23c;
  localparam logic [11:0] A_RAS_STATUS = 12'h300;
  localparam logic [11:0] A_RAS_DROP_CNT = 12'h304;
  localparam logic [11:0] A_RAS_POISON_CNT = 12'h308;
  localparam logic [11:0] A_PAR_ERR = 12'h30c;
  localparam logic [11:0] A_SEC_CTRL = 12'h400;
  localparam logic [11:0] A_SEC_THRESHOLD = 12'h404;
  localparam logic [11:0] A_SEC_PEER0 = 12'h408;
  localparam logic [11:0] A_SEC_PEER1 = 12'h40c;
  localparam logic [11:0] A_SEC_STATUS = 12'h410;
  localparam logic [11:0] A_SEC_SWAPS = 12'h414;
  localparam logic [11:0] A_SEC_SWAPS2 = 12'h418;
  localparam logic [11:0] A_SEC_SWAP_DELAY = 12'h41c;
  localparam logic [11:0] A_SEC_CNT_P0 = 12'h420;
  localparam logic [11:0] A_SEC_CNT_P1 = 12'h424;
  localparam logic [11:0] A_SEC_CNT_P2 = 12'h428;
  localparam logic [11:0] A_SEC_CNT_P3 = 12'h42c;
  localparam logic [11:0] A_SEC_MK0 = 12'h440;
  localparam logic [11:0] A_SEC_MK1 = 12'h444;
  localparam logic [11:0] A_SEC_MK2 = 12'h448;
  localparam logic [11:0] A_SEC_MK3 = 12'h44c;
  localparam logic [11:0] A_SEC_MK4 = 12'h450;
  localparam logic [11:0] A_SEC_MK5 = 12'h454;
  localparam logic [11:0] A_SEC_MK6 = 12'h458;
  localparam logic [11:0] A_SEC_MK7 = 12'h45c;
  localparam logic [11:0] A_SEC_MK8 = 12'h460;
  localparam logic [11:0] A_SEC_MK9 = 12'h464;
  localparam logic [11:0] A_SEC_MK10 = 12'h468;
  localparam logic [11:0] A_SEC_MK11 = 12'h46c;
  localparam logic [11:0] A_SEC_MK12 = 12'h470;
  localparam logic [11:0] A_SEC_MK13 = 12'h474;
  localparam logic [11:0] A_SEC_MK14 = 12'h478;
  localparam logic [11:0] A_SEC_MK15 = 12'h47c;
  localparam logic [11:0] A_SEC_INC_PEER = 12'h480;
  localparam logic [11:0] A_SEC_INC_STATUS = 12'h484;
  localparam logic [11:0] A_SEC_INC_MK0 = 12'h4c0;
  localparam logic [11:0] A_SEC_INC_MK1 = 12'h4c4;
  localparam logic [11:0] A_SEC_INC_MK2 = 12'h4c8;
  localparam logic [11:0] A_SEC_INC_MK3 = 12'h4cc;
  localparam logic [11:0] A_SEC_INC_MK4 = 12'h4d0;
  localparam logic [11:0] A_SEC_INC_MK5 = 12'h4d4;
  localparam logic [11:0] A_SEC_INC_MK6 = 12'h4d8;
  localparam logic [11:0] A_SEC_INC_MK7 = 12'h4dc;
  localparam logic [11:0] A_SEC_INC_MK8 = 12'h4e0;
  localparam logic [11:0] A_SEC_INC_MK9 = 12'h4e4;
  localparam logic [11:0] A_SEC_INC_MK10 = 12'h4e8;
  localparam logic [11:0] A_SEC_INC_MK11 = 12'h4ec;
  localparam logic [11:0] A_SEC_INC_MK12 = 12'h4f0;
  localparam logic [11:0] A_SEC_INC_MK13 = 12'h4f4;
  localparam logic [11:0] A_SEC_INC_MK14 = 12'h4f8;
  localparam logic [11:0] A_SEC_INC_MK15 = 12'h4fc;

  // [8:7]: the sources are sticky per port and kind, the first error of each interrupts;
  // [6]: auth_fail counts failures per port and wraps; it is also cleared when UALinkSec is disabled
  logic       first_q;
  logic [3:0][15:0] sec_af_q;
  logic [3:0][9:0]  tl_e_q;
  logic [3:0][1:0]  rs_e_q;
  logic [3:0][3:0]  res_e_q;
  logic [3:0] up_q;
  logic [8:0] irq_set;
  logic       sec_af_new, tl_e_new, rs_e_new;
  always_comb begin
    sec_af_new = 1'b0;
    for (int p = 0; p < 4; p++) begin
      if (sec_stat.auth_fail[p] != sec_af_q[p] && (sec_stat.auth_fail[p] != '0 || sec_af_q[p] == '1)) sec_af_new = 1'b1;
    end
  end
  assign tl_e_new   = |(tl_err & ~tl_e_q);
  assign rs_e_new   = (|(rs_err & ~rs_e_q)) || (|(dl_res_err & ~res_e_q));
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      first_q  <= 1'b0;
      sec_af_q <= '0;
      tl_e_q   <= '0;
      rs_e_q   <= '0;
      res_e_q  <= '0;
      up_q     <= '0;
    end else begin
      first_q  <= ras_stat.first_vld;
      sec_af_q <= sec_stat.auth_fail;
      tl_e_q   <= tl_err;
      rs_e_q   <= rs_err;
      res_e_q  <= dl_res_err;
      up_q     <= link_up;
    end
  end
  assign irq_set = {rs_e_new, tl_e_new, sec_af_new,
                    link_up ^ up_q, |par_err, ras_stat.first_vld && !first_q};

  always_ff @(posedge clk) begin
    if (!rst_n) cfg_dev_id <= 10'd0;
    else if (wr && paddr == A_CFG) cfg_dev_id <= pwdata[9:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) cfg_rs_ram_en <= 1'd1;
    else if (wr && paddr == A_CFG) cfg_rs_ram_en <= pwdata[16:16];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) cfg_recover_en <= 1'd1;
    else if (wr && paddr == A_CFG) cfg_recover_en <= pwdata[17:17];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) ras_en <= 1'd1;
    else if (wr && paddr == A_CFG) ras_en <= pwdata[18:18];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) ras_data_as_ctl <= 1'd0;
    else if (wr && paddr == A_CFG) ras_data_as_ctl <= pwdata[19:19];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) dl_fw_enable <= '0;
    else dl_fw_enable <= (wr && paddr == A_CTRL) ? pwdata[3:0] : '0;
  end
  always_ff @(posedge clk) begin
    if (!rst_n) dl_err_inject <= '0;
    else dl_err_inject <= (wr && paddr == A_CTRL) ? pwdata[7:4] : '0;
  end
  always_ff @(posedge clk) begin
    if (!rst_n) lw_req <= '0;
    else lw_req <= (wr && paddr == A_CTRL) ? pwdata[11:8] : '0;
  end
  always_ff @(posedge clk) begin
    if (!rst_n) lw_lock_clr <= '0;
    else lw_lock_clr <= (wr && paddr == A_CTRL) ? pwdata[15:12] : '0;
  end
  always_ff @(posedge clk) begin
    if (!rst_n) ras_clr <= '0;
    else ras_clr <= (wr && paddr == A_CTRL) ? pwdata[16:16] : '0;
  end
  always_ff @(posedge clk) begin
    if (!rst_n) fec_cnt_clr <= '0;
    else fec_cnt_clr <= (wr && paddr == A_CTRL) ? pwdata[17:17] : '0;
  end
  always_ff @(posedge clk) begin
    if (!rst_n) cnt_clr <= '0;
    else cnt_clr <= (wr && paddr == A_CTRL) ? pwdata[18:18] : '0;
  end
  always_ff @(posedge clk) begin
    if (!rst_n) lw_tgt <= 16'd0;
    else if (wr && paddr == A_LW_CFG) lw_tgt <= pwdata[15:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) lw_prio <= 4'd0;
    else if (wr && paddr == A_LW_CFG) lw_prio <= pwdata[19:16];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) irq_en <= 9'd0;
    else if (wr && paddr == A_IRQ_EN) irq_en <= pwdata[8:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) irq_status <= '0;
    else irq_status <= (irq_status & ~((wr && paddr == A_IRQ_STATUS) ? pwdata[8:0] : '0)) | 9'(irq_set);
  end
  always_ff @(posedge clk) begin
    if (!rst_n) lw_nack0 <= '0;
    else lw_nack0 <= (lw_nack0 & ~((wr && paddr == A_LINK_P0) ? pwdata[6:6] : '0)) | 1'(lw_nack[0]);
  end
  always_ff @(posedge clk) begin
    if (!rst_n) lw_nack1 <= '0;
    else lw_nack1 <= (lw_nack1 & ~((wr && paddr == A_LINK_P1) ? pwdata[6:6] : '0)) | 1'(lw_nack[1]);
  end
  always_ff @(posedge clk) begin
    if (!rst_n) lw_nack2 <= '0;
    else lw_nack2 <= (lw_nack2 & ~((wr && paddr == A_LINK_P2) ? pwdata[6:6] : '0)) | 1'(lw_nack[2]);
  end
  always_ff @(posedge clk) begin
    if (!rst_n) lw_nack3 <= '0;
    else lw_nack3 <= (lw_nack3 & ~((wr && paddr == A_LINK_P3) ? pwdata[6:6] : '0)) | 1'(lw_nack[3]);
  end
  logic [15:0] ev_bad_rx0;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_bad_rx0 <= '0;
    else if (dl_ev[0][0] && ev_bad_rx0 != '1) ev_bad_rx0 <= ev_bad_rx0 + 1'b1;
  end
  logic [15:0] ev_replay0;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_replay0 <= '0;
    else if (dl_ev[0][1] && ev_replay0 != '1) ev_replay0 <= ev_replay0 + 1'b1;
  end
  logic [15:0] ev_replay_req0;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_replay_req0 <= '0;
    else if (dl_ev[0][2] && ev_replay_req0 != '1) ev_replay_req0 <= ev_replay_req0 + 1'b1;
  end
  logic [15:0] ev_llr_err0;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_llr_err0 <= '0;
    else if (dl_ev[0][3] && ev_llr_err0 != '1) ev_llr_err0 <= ev_llr_err0 + 1'b1;
  end
  logic [15:0] ev_unpack_err0;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_unpack_err0 <= '0;
    else if (dl_ev[0][4] && ev_unpack_err0 != '1) ev_unpack_err0 <= ev_unpack_err0 + 1'b1;
  end
  logic [15:0] ev_msg_err0;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_msg_err0 <= '0;
    else if (dl_ev[0][5] && ev_msg_err0 != '1) ev_msg_err0 <= ev_msg_err0 + 1'b1;
  end
  logic [15:0] ev_frame_err0;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_frame_err0 <= '0;
    else if (dl_ev[0][6] && ev_frame_err0 != '1) ev_frame_err0 <= ev_frame_err0 + 1'b1;
  end
  logic [15:0] ev_unpack_ovf0;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_unpack_ovf0 <= '0;
    else if (dl_ev[0][7] && ev_unpack_ovf0 != '1) ev_unpack_ovf0 <= ev_unpack_ovf0 + 1'b1;
  end
  logic [15:0] ev_bad_rx1;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_bad_rx1 <= '0;
    else if (dl_ev[1][0] && ev_bad_rx1 != '1) ev_bad_rx1 <= ev_bad_rx1 + 1'b1;
  end
  logic [15:0] ev_replay1;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_replay1 <= '0;
    else if (dl_ev[1][1] && ev_replay1 != '1) ev_replay1 <= ev_replay1 + 1'b1;
  end
  logic [15:0] ev_replay_req1;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_replay_req1 <= '0;
    else if (dl_ev[1][2] && ev_replay_req1 != '1) ev_replay_req1 <= ev_replay_req1 + 1'b1;
  end
  logic [15:0] ev_llr_err1;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_llr_err1 <= '0;
    else if (dl_ev[1][3] && ev_llr_err1 != '1) ev_llr_err1 <= ev_llr_err1 + 1'b1;
  end
  logic [15:0] ev_unpack_err1;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_unpack_err1 <= '0;
    else if (dl_ev[1][4] && ev_unpack_err1 != '1) ev_unpack_err1 <= ev_unpack_err1 + 1'b1;
  end
  logic [15:0] ev_msg_err1;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_msg_err1 <= '0;
    else if (dl_ev[1][5] && ev_msg_err1 != '1) ev_msg_err1 <= ev_msg_err1 + 1'b1;
  end
  logic [15:0] ev_frame_err1;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_frame_err1 <= '0;
    else if (dl_ev[1][6] && ev_frame_err1 != '1) ev_frame_err1 <= ev_frame_err1 + 1'b1;
  end
  logic [15:0] ev_unpack_ovf1;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_unpack_ovf1 <= '0;
    else if (dl_ev[1][7] && ev_unpack_ovf1 != '1) ev_unpack_ovf1 <= ev_unpack_ovf1 + 1'b1;
  end
  logic [15:0] ev_bad_rx2;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_bad_rx2 <= '0;
    else if (dl_ev[2][0] && ev_bad_rx2 != '1) ev_bad_rx2 <= ev_bad_rx2 + 1'b1;
  end
  logic [15:0] ev_replay2;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_replay2 <= '0;
    else if (dl_ev[2][1] && ev_replay2 != '1) ev_replay2 <= ev_replay2 + 1'b1;
  end
  logic [15:0] ev_replay_req2;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_replay_req2 <= '0;
    else if (dl_ev[2][2] && ev_replay_req2 != '1) ev_replay_req2 <= ev_replay_req2 + 1'b1;
  end
  logic [15:0] ev_llr_err2;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_llr_err2 <= '0;
    else if (dl_ev[2][3] && ev_llr_err2 != '1) ev_llr_err2 <= ev_llr_err2 + 1'b1;
  end
  logic [15:0] ev_unpack_err2;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_unpack_err2 <= '0;
    else if (dl_ev[2][4] && ev_unpack_err2 != '1) ev_unpack_err2 <= ev_unpack_err2 + 1'b1;
  end
  logic [15:0] ev_msg_err2;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_msg_err2 <= '0;
    else if (dl_ev[2][5] && ev_msg_err2 != '1) ev_msg_err2 <= ev_msg_err2 + 1'b1;
  end
  logic [15:0] ev_frame_err2;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_frame_err2 <= '0;
    else if (dl_ev[2][6] && ev_frame_err2 != '1) ev_frame_err2 <= ev_frame_err2 + 1'b1;
  end
  logic [15:0] ev_unpack_ovf2;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_unpack_ovf2 <= '0;
    else if (dl_ev[2][7] && ev_unpack_ovf2 != '1) ev_unpack_ovf2 <= ev_unpack_ovf2 + 1'b1;
  end
  logic [15:0] ev_bad_rx3;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_bad_rx3 <= '0;
    else if (dl_ev[3][0] && ev_bad_rx3 != '1) ev_bad_rx3 <= ev_bad_rx3 + 1'b1;
  end
  logic [15:0] ev_replay3;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_replay3 <= '0;
    else if (dl_ev[3][1] && ev_replay3 != '1) ev_replay3 <= ev_replay3 + 1'b1;
  end
  logic [15:0] ev_replay_req3;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_replay_req3 <= '0;
    else if (dl_ev[3][2] && ev_replay_req3 != '1) ev_replay_req3 <= ev_replay_req3 + 1'b1;
  end
  logic [15:0] ev_llr_err3;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_llr_err3 <= '0;
    else if (dl_ev[3][3] && ev_llr_err3 != '1) ev_llr_err3 <= ev_llr_err3 + 1'b1;
  end
  logic [15:0] ev_unpack_err3;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_unpack_err3 <= '0;
    else if (dl_ev[3][4] && ev_unpack_err3 != '1) ev_unpack_err3 <= ev_unpack_err3 + 1'b1;
  end
  logic [15:0] ev_msg_err3;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_msg_err3 <= '0;
    else if (dl_ev[3][5] && ev_msg_err3 != '1) ev_msg_err3 <= ev_msg_err3 + 1'b1;
  end
  logic [15:0] ev_frame_err3;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_frame_err3 <= '0;
    else if (dl_ev[3][6] && ev_frame_err3 != '1) ev_frame_err3 <= ev_frame_err3 + 1'b1;
  end
  logic [15:0] ev_unpack_ovf3;
  always_ff @(posedge clk) begin
    if (!rst_n || cnt_clr) ev_unpack_ovf3 <= '0;
    else if (dl_ev[3][7] && ev_unpack_ovf3 != '1) ev_unpack_ovf3 <= ev_unpack_ovf3 + 1'b1;
  end
  always_ff @(posedge clk) begin
    if (!rst_n) par_err_log <= '0;
    else par_err_log <= (par_err_log & ~((wr && paddr == A_PAR_ERR) ? pwdata[21:0] : '0)) | 22'(par_err);
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_en <= 1'd0;
    else if (wr && paddr == A_SEC_CTRL) sec_en <= pwdata[0:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_enc <= 1'd1;
    else if (wr && paddr == A_SEC_CTRL) sec_enc <= pwdata[1:1];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_auth <= 1'd1;
    else if (wr && paddr == A_SEC_CTRL) sec_auth <= pwdata[2:2];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_pcrc <= 1'd0;
    else if (wr && paddr == A_SEC_CTRL) sec_pcrc <= pwdata[3:3];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_en <= 1'd0;
    else if (wr && paddr == A_SEC_CTRL) sec_inc_en <= pwdata[4:4];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_start <= '0;
    else sec_start <= (wr && paddr == A_SEC_CTRL) ? pwdata[8:8] : '0;
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_swap <= '0;
    else sec_swap <= (wr && paddr == A_SEC_CTRL) ? pwdata[9:9] : '0;
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_threshold <= 32'd4294967295;
    else if (wr && paddr == A_SEC_THRESHOLD) sec_threshold <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_peer_id0 <= 10'd0;
    else if (wr && paddr == A_SEC_PEER0) sec_peer_id0 <= pwdata[9:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_peer_port0 <= 10'd0;
    else if (wr && paddr == A_SEC_PEER0) sec_peer_port0 <= pwdata[25:16];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_peer_en0 <= 1'd0;
    else if (wr && paddr == A_SEC_PEER0) sec_peer_en0 <= pwdata[31:31];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_peer_id1 <= 10'd0;
    else if (wr && paddr == A_SEC_PEER1) sec_peer_id1 <= pwdata[9:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_peer_port1 <= 10'd0;
    else if (wr && paddr == A_SEC_PEER1) sec_peer_port1 <= pwdata[25:16];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_peer_en1 <= 1'd0;
    else if (wr && paddr == A_SEC_PEER1) sec_peer_en1 <= pwdata[31:31];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_swap_delay <= 16'd0;
    else if (wr && paddr == A_SEC_SWAP_DELAY) sec_swap_delay <= pwdata[15:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_swap_timeout <= 16'd0;
    else if (wr && paddr == A_SEC_SWAP_DELAY) sec_swap_timeout <= pwdata[31:16];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk0 <= 32'd0;
    else if (wr && paddr == A_SEC_MK0) sec_mk0 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk1 <= 32'd0;
    else if (wr && paddr == A_SEC_MK1) sec_mk1 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk2 <= 32'd0;
    else if (wr && paddr == A_SEC_MK2) sec_mk2 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk3 <= 32'd0;
    else if (wr && paddr == A_SEC_MK3) sec_mk3 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk4 <= 32'd0;
    else if (wr && paddr == A_SEC_MK4) sec_mk4 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk5 <= 32'd0;
    else if (wr && paddr == A_SEC_MK5) sec_mk5 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk6 <= 32'd0;
    else if (wr && paddr == A_SEC_MK6) sec_mk6 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk7 <= 32'd0;
    else if (wr && paddr == A_SEC_MK7) sec_mk7 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk8 <= 32'd0;
    else if (wr && paddr == A_SEC_MK8) sec_mk8 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk9 <= 32'd0;
    else if (wr && paddr == A_SEC_MK9) sec_mk9 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk10 <= 32'd0;
    else if (wr && paddr == A_SEC_MK10) sec_mk10 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk11 <= 32'd0;
    else if (wr && paddr == A_SEC_MK11) sec_mk11 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk12 <= 32'd0;
    else if (wr && paddr == A_SEC_MK12) sec_mk12 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk13 <= 32'd0;
    else if (wr && paddr == A_SEC_MK13) sec_mk13 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk14 <= 32'd0;
    else if (wr && paddr == A_SEC_MK14) sec_mk14 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_mk15 <= 32'd0;
    else if (wr && paddr == A_SEC_MK15) sec_mk15 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_id <= 10'd0;
    else if (wr && paddr == A_SEC_INC_PEER) sec_inc_id <= pwdata[9:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_port <= 10'd0;
    else if (wr && paddr == A_SEC_INC_PEER) sec_inc_port <= pwdata[25:16];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk0 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK0) sec_inc_mk0 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk1 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK1) sec_inc_mk1 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk2 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK2) sec_inc_mk2 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk3 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK3) sec_inc_mk3 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk4 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK4) sec_inc_mk4 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk5 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK5) sec_inc_mk5 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk6 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK6) sec_inc_mk6 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk7 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK7) sec_inc_mk7 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk8 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK8) sec_inc_mk8 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk9 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK9) sec_inc_mk9 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk10 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK10) sec_inc_mk10 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk11 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK11) sec_inc_mk11 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk12 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK12) sec_inc_mk12 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk13 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK13) sec_inc_mk13 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk14 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK14) sec_inc_mk14 <= pwdata[31:0];
  end
  always_ff @(posedge clk) begin
    if (!rst_n) sec_inc_mk15 <= 32'd0;
    else if (wr && paddr == A_SEC_INC_MK15) sec_inc_mk15 <= pwdata[31:0];
  end

  assign irq = |(irq_status & irq_en);

  always_comb begin
    prdata  = '0;
    pslverr = 1'b0;
    unique case (paddr)
      A_ID: begin
        prdata[31:0] = 32'h55ac0200;
      end
      A_CFG: begin
        prdata[9:0] = cfg_dev_id;
        prdata[16:16] = cfg_rs_ram_en;
        prdata[17:17] = cfg_recover_en;
        prdata[18:18] = ras_en;
        prdata[19:19] = ras_data_as_ctl;
      end
      A_CTRL: begin
      end
      A_LW_CFG: begin
        prdata[15:0] = lw_tgt;
        prdata[19:16] = lw_prio;
      end
      A_IRQ_EN: begin
        prdata[8:0] = irq_en;
      end
      A_IRQ_STATUS: begin
        prdata[8:0] = irq_status;
      end
      A_UPLI_ERR: begin
        prdata[7:0] = upli_err;
      end
      A_LINK_P0: begin
        prdata[1:0] = link_state[0];
        prdata[2:2] = link_up[0];
        prdata[3:3] = tl_peer_init_done[0];
        prdata[4:4] = lw_busy[0];
        prdata[5:5] = lw_lock[0];
        prdata[6:6] = lw_nack0;
        prdata[11:8] = lw_cur[0];
        prdata[14:12] = dl_sub_state[0][0];
        prdata[18:16] = dl_sub_state[0][1];
        prdata[23:20] = dl_res_err[0];
      end
      A_LINK_P1: begin
        prdata[1:0] = link_state[1];
        prdata[2:2] = link_up[1];
        prdata[3:3] = tl_peer_init_done[1];
        prdata[4:4] = lw_busy[1];
        prdata[5:5] = lw_lock[1];
        prdata[6:6] = lw_nack1;
        prdata[11:8] = lw_cur[1];
        prdata[14:12] = dl_sub_state[1][0];
        prdata[18:16] = dl_sub_state[1][1];
        prdata[23:20] = dl_res_err[1];
      end
      A_LINK_P2: begin
        prdata[1:0] = link_state[2];
        prdata[2:2] = link_up[2];
        prdata[3:3] = tl_peer_init_done[2];
        prdata[4:4] = lw_busy[2];
        prdata[5:5] = lw_lock[2];
        prdata[6:6] = lw_nack2;
        prdata[11:8] = lw_cur[2];
        prdata[14:12] = dl_sub_state[2][0];
        prdata[18:16] = dl_sub_state[2][1];
        prdata[23:20] = dl_res_err[2];
      end
      A_LINK_P3: begin
        prdata[1:0] = link_state[3];
        prdata[2:2] = link_up[3];
        prdata[3:3] = tl_peer_init_done[3];
        prdata[4:4] = lw_busy[3];
        prdata[5:5] = lw_lock[3];
        prdata[6:6] = lw_nack3;
        prdata[11:8] = lw_cur[3];
        prdata[14:12] = dl_sub_state[3][0];
        prdata[18:16] = dl_sub_state[3][1];
        prdata[23:20] = dl_res_err[3];
      end
      A_TL_ERR_P0: begin
        prdata[9:0] = tl_err[0];
      end
      A_TL_ERR_P1: begin
        prdata[9:0] = tl_err[1];
      end
      A_TL_ERR_P2: begin
        prdata[9:0] = tl_err[2];
      end
      A_TL_ERR_P3: begin
        prdata[9:0] = tl_err[3];
      end
      A_PL_Q0: begin
        prdata[1:0] = rs_link_fault[0];
        prdata[3:2] = rs_err[0];
        prdata[4:4] = pl_off[0];
        prdata[5:5] = tx_uerr[0];
        prdata[6:6] = pcs_lock[0];
      end
      A_PL_Q1: begin
        prdata[1:0] = rs_link_fault[1];
        prdata[3:2] = rs_err[1];
        prdata[4:4] = pl_off[1];
        prdata[5:5] = tx_uerr[1];
        prdata[6:6] = pcs_lock[1];
      end
      A_PL_Q2: begin
        prdata[1:0] = rs_link_fault[2];
        prdata[3:2] = rs_err[2];
        prdata[4:4] = pl_off[2];
        prdata[5:5] = tx_uerr[2];
        prdata[6:6] = pcs_lock[2];
      end
      A_PL_Q3: begin
        prdata[1:0] = rs_link_fault[3];
        prdata[3:2] = rs_err[3];
        prdata[4:4] = pl_off[3];
        prdata[5:5] = tx_uerr[3];
        prdata[6:6] = pcs_lock[3];
      end
      A_FEC_CORR_Q0: begin
        prdata[31:0] = fec_corr_cw[0];
      end
      A_FEC_UNCORR_Q0: begin
        prdata[31:0] = fec_uncorr_cw[0];
      end
      A_FEC_SYM_Q0: begin
        prdata[31:0] = fec_corr_sym[0];
      end
      A_FEC_CORR_Q1: begin
        prdata[31:0] = fec_corr_cw[1];
      end
      A_FEC_UNCORR_Q1: begin
        prdata[31:0] = fec_uncorr_cw[1];
      end
      A_FEC_SYM_Q1: begin
        prdata[31:0] = fec_corr_sym[1];
      end
      A_FEC_CORR_Q2: begin
        prdata[31:0] = fec_corr_cw[2];
      end
      A_FEC_UNCORR_Q2: begin
        prdata[31:0] = fec_uncorr_cw[2];
      end
      A_FEC_SYM_Q2: begin
        prdata[31:0] = fec_corr_sym[2];
      end
      A_FEC_CORR_Q3: begin
        prdata[31:0] = fec_corr_cw[3];
      end
      A_FEC_UNCORR_Q3: begin
        prdata[31:0] = fec_uncorr_cw[3];
      end
      A_FEC_SYM_Q3: begin
        prdata[31:0] = fec_corr_sym[3];
      end
      A_DLEV0_P0: begin
        prdata[15:0] = ev_bad_rx0;
        prdata[31:16] = ev_replay0;
      end
      A_DLEV1_P0: begin
        prdata[15:0] = ev_replay_req0;
        prdata[31:16] = ev_llr_err0;
      end
      A_DLEV2_P0: begin
        prdata[15:0] = ev_unpack_err0;
        prdata[31:16] = ev_msg_err0;
      end
      A_DLEV3_P0: begin
        prdata[15:0] = ev_frame_err0;
        prdata[31:16] = ev_unpack_ovf0;
      end
      A_DLEV0_P1: begin
        prdata[15:0] = ev_bad_rx1;
        prdata[31:16] = ev_replay1;
      end
      A_DLEV1_P1: begin
        prdata[15:0] = ev_replay_req1;
        prdata[31:16] = ev_llr_err1;
      end
      A_DLEV2_P1: begin
        prdata[15:0] = ev_unpack_err1;
        prdata[31:16] = ev_msg_err1;
      end
      A_DLEV3_P1: begin
        prdata[15:0] = ev_frame_err1;
        prdata[31:16] = ev_unpack_ovf1;
      end
      A_DLEV0_P2: begin
        prdata[15:0] = ev_bad_rx2;
        prdata[31:16] = ev_replay2;
      end
      A_DLEV1_P2: begin
        prdata[15:0] = ev_replay_req2;
        prdata[31:16] = ev_llr_err2;
      end
      A_DLEV2_P2: begin
        prdata[15:0] = ev_unpack_err2;
        prdata[31:16] = ev_msg_err2;
      end
      A_DLEV3_P2: begin
        prdata[15:0] = ev_frame_err2;
        prdata[31:16] = ev_unpack_ovf2;
      end
      A_DLEV0_P3: begin
        prdata[15:0] = ev_bad_rx3;
        prdata[31:16] = ev_replay3;
      end
      A_DLEV1_P3: begin
        prdata[15:0] = ev_replay_req3;
        prdata[31:16] = ev_llr_err3;
      end
      A_DLEV2_P3: begin
        prdata[15:0] = ev_unpack_err3;
        prdata[31:16] = ev_msg_err3;
      end
      A_DLEV3_P3: begin
        prdata[15:0] = ev_frame_err3;
        prdata[31:16] = ev_unpack_ovf3;
      end
      A_RAS_STATUS: begin
        prdata[3:0] = ras_stat.drop;
        prdata[7:4] = ras_stat.link_down;
        prdata[11:8] = ras_stat.iso_sent;
        prdata[12:12] = ras_stat.ctl_err;
        prdata[13:13] = ras_stat.poison;
        prdata[16:16] = ras_stat.first_vld;
        prdata[17:17] = ras_stat.first_type;
        prdata[19:18] = ras_stat.first_port;
      end
      A_RAS_DROP_CNT: begin
        prdata[31:0] = ras_stat.drop_cnt;
      end
      A_RAS_POISON_CNT: begin
        prdata[31:0] = ras_stat.poison_cnt;
      end
      A_PAR_ERR: begin
        prdata[21:0] = par_err_log;
      end
      A_SEC_CTRL: begin
        prdata[0:0] = sec_en;
        prdata[1:1] = sec_enc;
        prdata[2:2] = sec_auth;
        prdata[3:3] = sec_pcrc;
        prdata[4:4] = sec_inc_en;
      end
      A_SEC_THRESHOLD: begin
        prdata[31:0] = sec_threshold;
      end
      A_SEC_PEER0: begin
        prdata[9:0] = sec_peer_id0;
        prdata[25:16] = sec_peer_port0;
        prdata[31:31] = sec_peer_en0;
      end
      A_SEC_PEER1: begin
        prdata[9:0] = sec_peer_id1;
        prdata[25:16] = sec_peer_port1;
        prdata[31:31] = sec_peer_en1;
      end
      A_SEC_STATUS: begin
        prdata[3:0] = sec_stat.ready;
        prdata[11:4] = sec_stat.failed;
        prdata[19:12] = sec_stat.err;
        prdata[23:20] = sec_stat.swap_active;
        prdata[27:24] = sec_stat.swap_timeout;
      end
      A_SEC_SWAPS: begin
        prdata[15:0] = sec_stat.swaps[0];
        prdata[31:16] = sec_stat.swaps[1];
      end
      A_SEC_SWAPS2: begin
        prdata[15:0] = sec_stat.swaps[2];
        prdata[31:16] = sec_stat.swaps[3];
      end
      A_SEC_SWAP_DELAY: begin
        prdata[15:0] = sec_swap_delay;
        prdata[31:16] = sec_swap_timeout;
      end
      A_SEC_CNT_P0: begin
        prdata[15:0] = sec_stat.rolls[0];
        prdata[31:16] = sec_stat.auth_fail[0];
      end
      A_SEC_CNT_P1: begin
        prdata[15:0] = sec_stat.rolls[1];
        prdata[31:16] = sec_stat.auth_fail[1];
      end
      A_SEC_CNT_P2: begin
        prdata[15:0] = sec_stat.rolls[2];
        prdata[31:16] = sec_stat.auth_fail[2];
      end
      A_SEC_CNT_P3: begin
        prdata[15:0] = sec_stat.rolls[3];
        prdata[31:16] = sec_stat.auth_fail[3];
      end
      A_SEC_MK0: begin
      end
      A_SEC_MK1: begin
      end
      A_SEC_MK2: begin
      end
      A_SEC_MK3: begin
      end
      A_SEC_MK4: begin
      end
      A_SEC_MK5: begin
      end
      A_SEC_MK6: begin
      end
      A_SEC_MK7: begin
      end
      A_SEC_MK8: begin
      end
      A_SEC_MK9: begin
      end
      A_SEC_MK10: begin
      end
      A_SEC_MK11: begin
      end
      A_SEC_MK12: begin
      end
      A_SEC_MK13: begin
      end
      A_SEC_MK14: begin
      end
      A_SEC_MK15: begin
      end
      A_SEC_INC_PEER: begin
        prdata[9:0] = sec_inc_id;
        prdata[25:16] = sec_inc_port;
      end
      A_SEC_INC_STATUS: begin
        prdata[3:0] = sec_stat.inc_failed;
        prdata[7:4] = sec_stat.inc_err;
      end
      A_SEC_INC_MK0: begin
      end
      A_SEC_INC_MK1: begin
      end
      A_SEC_INC_MK2: begin
      end
      A_SEC_INC_MK3: begin
      end
      A_SEC_INC_MK4: begin
      end
      A_SEC_INC_MK5: begin
      end
      A_SEC_INC_MK6: begin
      end
      A_SEC_INC_MK7: begin
      end
      A_SEC_INC_MK8: begin
      end
      A_SEC_INC_MK9: begin
      end
      A_SEC_INC_MK10: begin
      end
      A_SEC_INC_MK11: begin
      end
      A_SEC_INC_MK12: begin
      end
      A_SEC_INC_MK13: begin
      end
      A_SEC_INC_MK14: begin
      end
      A_SEC_INC_MK15: begin
      end
      default: pslverr = psel && penable;
    endcase
  end
endmodule
