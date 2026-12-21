// Two ualink_dl (single port each) for cocotb; the PL between them is modelled in Python
// (dv/vip/tests/blocks/blk_dl_pair.py). Ports of DL a are prefixed a_, of DL b b_.
module tb_dl_pair #(
    parameter int REPLAY       = 16,
    parameter int R2V          = 3,
    parameter int ACK_TIMEOUT  = 4096,
    parameter int REPLAY_LIMIT = 50,
    parameter int FAULT_DELAY  = 400,
    parameter int LF_HOLD      = 300
) (
    input logic clk,
    input logic rst_n
);
`define DL_SIDE(P, ID) \
  logic          P``_tl_tx_valid, P``_tl_tx_ready, P``_tl_rx_valid; \
  logic [511:0]  P``_tl_tx_flit, P``_tl_rx_flit; \
  logic [1:0]    P``_tl_tx_m, P``_tl_rx_m; \
  logic          P``_tx_pd_ready, P``_tx_pd_flit_start, P``_tx_pd_group_start; \
  logic          P``_tx_dp_active, P``_tx_dp_valid, P``_tx_dp_flit_start; \
  logic [511:0]  P``_tx_dp_data; \
  logic          P``_rx_pd_valid, P``_rx_pd_flit_start, P``_rx_pd_data_err; \
  logic [511:0]  P``_rx_pd_data; \
  logic [3:0]    P``_rx_pd_link_event; \
  logic          P``_fw_enable, P``_req_basic, P``_req_busy, P``_link_up; \
  logic [1:0]    P``_req_type, P``_link_state; \
  logic [15:0]   P``_peer_rate; \
  logic [9:0]    P``_peer_dev_id; \
  logic [11:0]   P``_peer_port; \
  logic [2:0]    P``_peer_valid; \
  logic [7:0]    P``_ev; \
  ualink_dl #(.REPLAY(REPLAY), .R2V(R2V), .ACK_TIMEOUT(ACK_TIMEOUT), .REPLAY_LIMIT(REPLAY_LIMIT), \
              .FAULT_DELAY(FAULT_DELAY), .FLIT_TIME(10), .LF_HOLD(LF_HOLD)) u_``P ( \
      .clk, .rst_n, \
      .tl_tx_valid(P``_tl_tx_valid), .tl_tx_ready(P``_tl_tx_ready), .tl_tx_flit(P``_tl_tx_flit), \
      .tl_tx_m(P``_tl_tx_m), .tl_rx_valid(P``_tl_rx_valid), .tl_rx_flit(P``_tl_rx_flit), .tl_rx_m(P``_tl_rx_m), \
      .tx_slot(1'b1), .tx_pd_ready(P``_tx_pd_ready), .tx_pd_flit_start(P``_tx_pd_flit_start), \
      .tx_pd_group_start(P``_tx_pd_group_start), .tx_dp_active(P``_tx_dp_active), .tx_dp_valid(P``_tx_dp_valid), \
      .tx_dp_flit_start(P``_tx_dp_flit_start), .tx_dp_data(P``_tx_dp_data), \
      .rx_slot(1'b1), .rx_pd_valid(P``_rx_pd_valid), .rx_pd_flit_start(P``_rx_pd_flit_start), \
      .rx_pd_data(P``_rx_pd_data), .rx_pd_data_err(P``_rx_pd_data_err), .rx_pd_link_event(P``_rx_pd_link_event), \
      .fw_enable(P``_fw_enable), .cfg_dev_id(10'(ID)), .cfg_port(12'(ID + 7)), .cfg_rate(16'(31250 + ID)), \
      .req_basic(P``_req_basic), .req_type(P``_req_type), .req_busy(P``_req_busy), \
      .link_state(P``_link_state), .link_up(P``_link_up), .peer_rate(P``_peer_rate), \
      .peer_dev_id(P``_peer_dev_id), .peer_port(P``_peer_port), .peer_valid(P``_peer_valid), .ev(P``_ev), \
      .tx_slot_b(1'b0), .rx_slot_b(1'b0), .tx_dp_active_b(), .tx_dp_pwrdn(), .tx_dp_uerr(), .err_inject(1'b0), \
      .lw_req(1'b0), .lw_tgt('0), .lw_prio(1'b0), .lw_lock_clr(1'b0), .cfg_recover_en(1'b1), .lw_busy(), \
      .lw_lock(), .lw_nack(), .lw_cur(), .sub_state(), .pl_off(), .res_err() \
  );

  `DL_SIDE(a, 100)
  `DL_SIDE(b, 200)
`undef DL_SIDE
endmodule
