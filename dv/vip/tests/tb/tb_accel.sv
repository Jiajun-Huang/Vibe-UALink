// Two ualink_accel (a, b) for cocotb, linked PL by PL at the PMA (ualink_vip.pl.PmaPl). Management only
// through each station's APB register space (firmware model: ualink_vip.apb.Firmware). The testbench adds UPLI
// parity for the accelerator agents' beats and credit returns, checks the parity the stations generate
// (P_par_bad, sticky), and injects one parity error on request (P_inj: 1 = OrigData data parity on the
// next OrigData beat, 2 = Req control parity on the next Req beat; P_inj_done counts injections).
// Station status the shared test code reads is mirrored from inside (P_link_state, ...).
module tb_accel
  import ualink_pkg::*;
#(
    parameter int NUM_PORTS      = 2,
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
    parameter bit SEC            = 1'b0,
    localparam int NPL           = NUM_PORTS
) (
    input logic clk,
    input logic rst_n
);
  function automatic logic [1:0] cr_par(upli_credit_t c);
    return {credit_parity(c), ^c.vld};
  endfunction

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
  logic P``_pma_tx_valid, P``_pma_rx_valid; \
  logic [1:0] P``_pma_tx_port_id, P``_pma_rx_port_id; \
  logic [543:0] P``_pma_tx_data, P``_pma_rx_data; \
  logic [NPL-1:0] P``_pma_rx_sd; \
  logic P``_psel, P``_penable, P``_pwrite, P``_pready, P``_pslverr, P``_irq; \
  logic [11:0] P``_paddr; \
  logic [31:0] P``_pwdata, P``_prdata; \
  logic [3:0] P``_o_req_par, P``_c_req_par; \
  logic [10:0] P``_o_orig_par, P``_c_orig_par; \
  logic [10:0] P``_o_rd_par, P``_c_rd_par; \
  logic [2:0] P``_o_wr_par, P``_c_wr_par; \
  logic [3:0][1:0] P``_cr_par_in, P``_cr_par_out; \
  logic [3:0] P``_inj; \
  logic [1:0] P``_inj_pend; \
  logic [7:0] P``_inj_done; \
  logic P``_par_bad; \
  always_ff @(posedge clk) begin \
    if (!rst_n) begin \
      P``_inj_pend <= '0; \
      P``_inj_done <= '0; \
    end else begin \
      if (P``_inj == 4'd1) P``_inj_pend[0] <= 1'b1; \
      else if (P``_inj_pend[0] && P``_o_orig_vld) begin \
        P``_inj_pend[0] <= 1'b0; \
        P``_inj_done <= P``_inj_done + 8'd1; \
      end \
      if (P``_inj == 4'd2) P``_inj_pend[1] <= 1'b1; \
      else if (P``_inj_pend[1] && P``_o_req_vld) begin \
        P``_inj_pend[1] <= 1'b0; \
        P``_inj_done <= P``_inj_done + 8'd1; \
      end \
    end \
  end \
  assign P``_o_req_par = {req_auth_tag_parity(P``_o_req), req_addr_parity(P``_o_req), \
                          req_parity(P``_o_req) ^ (P``_inj_pend[1] && P``_o_req_vld), P``_o_req_vld}; \
  assign P``_o_orig_par = {origdata_parity(P``_o_orig) ^ 8'(P``_inj_pend[0] && P``_o_orig_vld), \
                           origdata_byte_en_parity(P``_o_orig), origdata_fields_parity(P``_o_orig), P``_o_orig_vld}; \
  assign P``_c_rd_par = {rdrsp_auth_tag_parity(P``_c_rd), rdrsp_data_parity(P``_c_rd), rdrsp_parity(P``_c_rd), P``_c_rd_vld}; \
  assign P``_c_wr_par = {wrrsp_auth_tag_parity(P``_c_wr), wrrsp_parity(P``_c_wr), P``_c_wr_vld}; \
  assign P``_cr_par_in = {cr_par(P``_o_wr_cr), cr_par(P``_o_rd_cr), cr_par(P``_c_orig_cr), cr_par(P``_c_req_cr)}; \
  always_ff @(posedge clk) begin \
    if (!rst_n) P``_par_bad <= 1'b0; \
    else if ((P``_o_rd_par[0] != P``_o_rd_vld) || (P``_o_rd_vld && P``_o_rd_par != \
               {rdrsp_auth_tag_parity(P``_o_rd), rdrsp_data_parity(P``_o_rd), rdrsp_parity(P``_o_rd), 1'b1}) || \
             (P``_o_wr_par[0] != P``_o_wr_vld) || (P``_o_wr_vld && P``_o_wr_par != \
               {wrrsp_auth_tag_parity(P``_o_wr), wrrsp_parity(P``_o_wr), 1'b1}) || \
             (P``_c_req_par[0] != P``_c_req_vld) || (P``_c_req_vld && P``_c_req_par != \
               {req_auth_tag_parity(P``_c_req), req_addr_parity(P``_c_req), req_parity(P``_c_req), 1'b1}) || \
             (P``_c_orig_par[0] != P``_c_orig_vld) || (P``_c_orig_vld && P``_c_orig_par != \
               {origdata_parity(P``_c_orig), origdata_byte_en_parity(P``_c_orig), \
                origdata_fields_parity(P``_c_orig), 1'b1}) || \
             (P``_cr_par_out != {cr_par(P``_c_wr_cr), cr_par(P``_c_rd_cr), cr_par(P``_o_orig_cr), \
                                 cr_par(P``_o_req_cr)})) \
      P``_par_bad <= 1'b1; \
  end \
  ualink_accel #( \
      .NUM_PORTS(NUM_PORTS), .UPLI_NUM_VC(4), \
      .UPLI_REQ_POOL(UPLI_REQ_POOL), .UPLI_REQ_VC(UPLI_VC), .UPLI_ORIG_POOL(UPLI_ORIG_POOL), .UPLI_ORIG_VC(UPLI_VC), \
      .UPLI_RD_POOL(UPLI_RD_POOL), .UPLI_RD_VC(UPLI_VC), .UPLI_WR_POOL(UPLI_WR_POOL), .UPLI_WR_VC(UPLI_VC), \
      .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q), .TL_REQ_DATA(TL_REQ_DATA), .TL_RSP_DATA(TL_RSP_DATA), \
      .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V), .DL_ACK_TIMEOUT(8192), .DL_FAULT_DELAY(800), .DL_LF_HOLD(600), \
      .DL_UERR_HOLD(2000), .RS_AM_PERIOD(256), .RS_RAM_PERIOD(2), .RS_RM_PERIOD(32), .RS_GROUP(2), .SEC(SEC) \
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
      .o_req_par(P``_o_req_par), .o_orig_par(P``_o_orig_par), .o_rd_par(P``_o_rd_par), .o_wr_par(P``_o_wr_par), \
      .c_req_par(P``_c_req_par), .c_orig_par(P``_c_orig_par), .c_rd_par(P``_c_rd_par), .c_wr_par(P``_c_wr_par), \
      .cr_par_in(P``_cr_par_in), .cr_par_out(P``_cr_par_out), \
      .pma_tx_valid(P``_pma_tx_valid), .pma_tx_port_id(P``_pma_tx_port_id), .pma_tx_data(P``_pma_tx_data), \
      .pma_rx_valid(P``_pma_rx_valid), .pma_rx_port_id(P``_pma_rx_port_id), .pma_rx_data(P``_pma_rx_data), \
      .pma_rx_sd(P``_pma_rx_sd), \
      .psel(P``_psel), .penable(P``_penable), .pwrite(P``_pwrite), .paddr(P``_paddr), .pwdata(P``_pwdata), \
      .prdata(P``_prdata), .pready(P``_pready), .pslverr(P``_pslverr), .irq(P``_irq) \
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
  ); \
  logic [NUM_PORTS-1:0][1:0] P``_link_state; \
  logic [NUM_PORTS-1:0] P``_link_up; \
  logic [NUM_PORTS-1:0][7:0] P``_dl_ev; \
  logic [NUM_PORTS-1:0][9:0] P``_tl_err; \
  logic [7:0] P``_upli_err; \
  logic [NPL-1:0][1:0] P``_rs_err; \
  logic [NPL-1:0][31:0] P``_fec_corr_cw, P``_fec_uncorr_cw, P``_fec_corr_sym; \
  ras_pkg::ras_stat_t P``_ras_stat; \
  sec_cfg_pkg::sec_stat_t P``_sec_stat; \
  logic [3:0] P``_pl_off; \
  logic [NPL-1:0][1:0] P``_rs_link_fault; \
  logic [NPL-1:0] P``_pcs_lock; \
  assign P``_pl_off = u_``P.u_phy.pl_off; \
  assign P``_rs_link_fault = u_``P.u_phy.rs_link_fault; \
  assign P``_pcs_lock = u_``P.u_phy.pcs_lock; \
  assign P``_link_state = u_``P.u_phy.link_state; \
  assign P``_link_up = u_``P.u_phy.link_up; \
  assign P``_dl_ev = u_``P.u_phy.dl_ev; \
  assign P``_tl_err = u_``P.u_phy.tl_err; \
  assign P``_upli_err = u_``P.u_phy.upli_err; \
  assign P``_rs_err = u_``P.u_phy.rs_err; \
  assign P``_fec_corr_cw = u_``P.u_phy.fec_corr_cw; \
  assign P``_fec_uncorr_cw = u_``P.u_phy.fec_uncorr_cw; \
  assign P``_fec_corr_sym = u_``P.u_phy.fec_corr_sym; \
  assign P``_ras_stat = u_``P.u_phy.ras_stat; \
  assign P``_sec_stat = u_``P.sec_stat;

  `STATION(a)
  `STATION(b)
`undef STATION
endmodule
