// Four accelerators (ualink_station a0..a3) and one ualink_switch of four stations (s0..s3), NUM_PORTS
// ports each, for cocotb (dv/vip/tests/switch_tests.py). Port p of accelerator a is linked to port p of
// switch station PERM[a] through a Python PL model; Python agents drive the accelerators' UPLI and
// Python programs the switch Route Tables.
module tb_switch_sys
  import ualink_pkg::*;
#(
    parameter int NUM_PORTS      = 1,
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
    parameter int RT_ENTRIES     = 16,
    parameter bit SEC            = 1'b0
) (
    input logic clk,
    input logic rst_n
);
  localparam int NS = 4;
  localparam int N  = NS * NUM_PORTS;
  localparam int GW = (N > 1) ? $clog2(N) : 1;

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
      .NUM_PORTS(NUM_PORTS), .UPLI_NUM_VC(4), .SEC(SEC), \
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


  `STATION(a0)
  `STATION(a1)
  `STATION(a2)
  `STATION(a3)
`undef STATION

  // ------------------------------------------------------------------ switch
  logic [NS-1:0]          sw_tx_dp_active, sw_tx_dp_valid, sw_tx_dp_flit_start, sw_tx_pd_ready, sw_tx_pd_flit_start;
  logic [NS-1:0]          sw_tx_pd_group_start, sw_rx_pd_valid, sw_rx_pd_flit_start, sw_rx_pd_data_err;
  logic [NS-1:0][1:0]     sw_tx_dp_port_id, sw_tx_pd_port_id, sw_rx_pd_port_id;
  logic [NS-1:0][511:0]   sw_tx_dp_data, sw_rx_pd_data;
  logic [NS-1:0][3:0]     sw_rx_pd_link_event;
  logic [N-1:0]           sw_dl_fw_enable, sw_link_up, sw_tl_peer_init_done;
  logic [N-1:0][1:0]      sw_link_state;
  logic [N-1:0][7:0]      sw_dl_ev;
  logic [N-1:0][9:0]      sw_tl_err;
  logic [N-1:0][15:0]     drop_req_cnt, drop_rsp_cnt;
  logic [N-1:0][9:0]      drop_last_id;
  logic                   cfg_rt_we, cfg_rt_allow;
  logic [GW-1:0]          cfg_rt_port;
  logic [9:0]             cfg_rt_idx;
  logic [7:0]             cfg_rt_station;
  logic [1:0]             cfg_rt_egress_port;
  logic                   cfg_gt_we, cfg_gt_valid, cfg_acc_we;
  logic [GW-1:0]          cfg_gt_port, cfg_acc_port;
  logic [9:0]             cfg_gt_idx, cfg_acc_id;
  logic [N-1:0]           cfg_gt_mask;
  logic [15:0]            inc_coll_cnt, inc_abort_cnt, inc_stray_cnt;
  logic [32:0]            cfg_bc_amask;
  logic [15:0]            bc_coll_cnt, bc_fail_cnt, bc_stray_cnt;
  sec_cfg_pkg::sec_cfg_t  [NS*NUM_PORTS-1:0] sw_sec_cfg;
  sec_cfg_pkg::sec_stat_t [NS-1:0] sw_sec_stat;

  ualink_switch #(
      .NUM_STATIONS(NS), .NUM_PORTS(NUM_PORTS), .RT_ENTRIES(RT_ENTRIES), .SEC(SEC),
      .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q), .TL_REQ_DATA(TL_REQ_DATA), .TL_RSP_DATA(TL_RSP_DATA),
      .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V), .DL_ACK_TIMEOUT(8192), .DL_FAULT_DELAY(800), .DL_LF_HOLD(600)
  ) u_sw (
      .clk, .rst_n,
      .tx_dp_active(sw_tx_dp_active), .tx_dp_valid(sw_tx_dp_valid), .tx_dp_flit_start(sw_tx_dp_flit_start),
      .tx_dp_port_id(sw_tx_dp_port_id), .tx_dp_data(sw_tx_dp_data),
      .tx_pd_ready(sw_tx_pd_ready), .tx_pd_port_id(sw_tx_pd_port_id), .tx_pd_flit_start(sw_tx_pd_flit_start),
      .tx_pd_group_start(sw_tx_pd_group_start),
      .rx_pd_valid(sw_rx_pd_valid), .rx_pd_port_id(sw_rx_pd_port_id), .rx_pd_flit_start(sw_rx_pd_flit_start),
      .rx_pd_data(sw_rx_pd_data), .rx_pd_data_err(sw_rx_pd_data_err), .rx_pd_link_event(sw_rx_pd_link_event),
      .cfg_dev_id(10'd900), .cfg_rt_we, .cfg_rt_port, .cfg_rt_idx, .cfg_rt_allow, .cfg_rt_station,
      .cfg_rt_egress_port,
      .cfg_gt_we, .cfg_gt_port, .cfg_gt_idx, .cfg_gt_valid, .cfg_gt_mask, .cfg_acc_we, .cfg_acc_port, .cfg_acc_id,
      .inc_coll_cnt, .inc_abort_cnt, .inc_stray_cnt, .cfg_bc_amask, .bc_coll_cnt, .bc_fail_cnt, .bc_stray_cnt,
      .dl_fw_enable(sw_dl_fw_enable), .link_up(sw_link_up), .link_state(sw_link_state), .dl_ev(sw_dl_ev),
      .tl_err(sw_tl_err), .tl_peer_init_done(sw_tl_peer_init_done),
      .drop_req_cnt, .drop_rsp_cnt, .drop_last_id,
      .sec_cfg(sw_sec_cfg), .sec_stat(sw_sec_stat)
  );

  // per switch station, the same signal names as an accelerator station (s0..s3) for the PL model
`define SWST(P, I) \
  logic P``_tx_dp_active, P``_tx_dp_valid, P``_tx_dp_flit_start, P``_tx_pd_ready, P``_tx_pd_flit_start; \
  logic P``_tx_pd_group_start, P``_rx_pd_valid, P``_rx_pd_flit_start, P``_rx_pd_data_err; \
  logic [1:0] P``_tx_dp_port_id, P``_tx_pd_port_id, P``_rx_pd_port_id; \
  logic [511:0] P``_tx_dp_data, P``_rx_pd_data; \
  logic [3:0] P``_rx_pd_link_event; \
  logic [NUM_PORTS-1:0] P``_dl_fw_enable, P``_link_up; \
  logic [NUM_PORTS-1:0][1:0] P``_link_state; \
  logic [NUM_PORTS-1:0][7:0] P``_dl_ev; \
  sec_cfg_pkg::sec_cfg_t P``_sec_cfg; \
  sec_cfg_pkg::sec_cfg_t P``_sec_cfg1;                  /* for the ports in sec_sel: one port on its own */ \
  logic [NUM_PORTS-1:0] P``_sec_sel = '0; \
  sec_cfg_pkg::sec_stat_t P``_sec_stat; \
  for (genvar p = 0; p < NUM_PORTS; p++) begin : g_``P``_sec \
    always_comb begin \
      sw_sec_cfg[I*NUM_PORTS+p] = P``_sec_sel[p] ? P``_sec_cfg1 : P``_sec_cfg; \
      sw_sec_cfg[I*NUM_PORTS+p].inc_port_base = P``_sec_cfg.inc_port_base + 10'(p); \
    end \
  end \
  assign P``_sec_stat = sw_sec_stat[I]; \
  assign P``_tx_dp_active = sw_tx_dp_active[I]; \
  assign P``_tx_dp_valid = sw_tx_dp_valid[I]; \
  assign P``_tx_dp_flit_start = sw_tx_dp_flit_start[I]; \
  assign P``_tx_dp_port_id = sw_tx_dp_port_id[I]; \
  assign P``_tx_dp_data = sw_tx_dp_data[I]; \
  assign sw_tx_pd_ready[I] = P``_tx_pd_ready; \
  assign sw_tx_pd_port_id[I] = P``_tx_pd_port_id; \
  assign sw_tx_pd_flit_start[I] = P``_tx_pd_flit_start; \
  assign sw_tx_pd_group_start[I] = P``_tx_pd_group_start; \
  assign sw_rx_pd_valid[I] = P``_rx_pd_valid; \
  assign sw_rx_pd_port_id[I] = P``_rx_pd_port_id; \
  assign sw_rx_pd_flit_start[I] = P``_rx_pd_flit_start; \
  assign sw_rx_pd_data[I] = P``_rx_pd_data; \
  assign sw_rx_pd_data_err[I] = P``_rx_pd_data_err; \
  assign sw_rx_pd_link_event[I] = P``_rx_pd_link_event; \
  assign sw_dl_fw_enable[I*NUM_PORTS+:NUM_PORTS] = P``_dl_fw_enable; \
  assign P``_link_up = sw_link_up[I*NUM_PORTS+:NUM_PORTS]; \
  assign P``_link_state = sw_link_state[I*NUM_PORTS+:NUM_PORTS]; \
  assign P``_dl_ev = sw_dl_ev[I*NUM_PORTS+:NUM_PORTS];

  `SWST(s0, 0)
  `SWST(s1, 1)
  `SWST(s2, 2)
  `SWST(s3, 3)
`undef SWST
endmodule
