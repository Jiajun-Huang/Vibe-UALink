// One UALink station's link side: NUM_PORTS x (TL + DL) and the DL-PL interface of DL App. B (TDM over
// the ports). Shared by the accelerator station (ualink_station: UPLI in front) and the switch
// (ualink_switch: switch core in front, CS 9.1).
//
// Per port p, the TL's local side as valid/ready channels:
//   tx_*  beats to send on link p:     Req, OrigData (from an Originator), RdRsp, WrRsp (from a Completer)
//   rx_*  beats received on link p:    Req, OrigData (for a Completer), RdRsp, WrRsp (for an Originator)
//
// Link reset (CS 3.1.4.3, ras_notes A11): while a port's DL is in DL Fault or DL Idle its replay logic is reset, and the
// port's TL with it, so a TL session is one DL session on both sides. Beats for the port are dropped meanwhile, in
// whole transactions (upli_drop_gate); received bursts that were cut off are completed with beats marked as errors
// (tl_rx_gate). Until the link has been up once nothing is dropped, beats wait. IS_SWITCH: beats are also dropped whenever
// link_up is low, so a dead port never blocks the crossbars.
//
// DL_RESIL = 1 (Link Resiliency, DL 2.8): port d's DL owns PL 2d (A) and PL 2d+1 (B); the *_port_id of the
// DL-PL interface number PLs (NUM_PORTS <= 2, App. B.1 calendar 0, 2, 1, 3 from the RS).
module ualink_stack
  import ualink_pkg::*;
#(
    parameter int NUM_PORTS       = 4,
    parameter bit DL_RESIL        = 1'b0,
    parameter bit DL_LW_REQ       = 1'b1,
    parameter int DL_UERR_HOLD    = 1000,
    parameter int TL_REQ_Q        = 8,
    parameter int TL_RSP_Q        = 8,
    parameter int TL_REQ_DATA     = 16,
    parameter int TL_RSP_DATA     = 16,
    parameter int TL_ROW_BITS     = 4,
    parameter bit TL_AUTH         = 1'b0,
    parameter bit IS_SWITCH       = 1'b0,
    parameter bit TX_CACHE_BY_SRC = 1'b0,
    parameter bit RX_CACHE_BY_SRC = 1'b0,
    parameter int DL_REPLAY       = 16,
    parameter int DL_R2V          = 3,
    parameter int DL_ACK_TIMEOUT  = 4096,
    parameter int DL_REPLAY_LIMIT = 50,
    parameter int DL_FAULT_DELAY  = 400,
    parameter int DL_LF_HOLD      = 300
) (
    input  logic                             clk,
    input  logic                             rst_n,
    // ---------------- TL local side, per port
    input  logic           [NUM_PORTS-1:0]   tx_req_valid,
    output logic           [NUM_PORTS-1:0]   tx_req_ready,
    input  upli_req_t      [NUM_PORTS-1:0]   tx_req,
    input  logic           [NUM_PORTS-1:0]   tx_orig_valid,
    output logic           [NUM_PORTS-1:0]   tx_orig_ready,
    input  upli_origdata_t [NUM_PORTS-1:0]   tx_orig,
    input  logic           [NUM_PORTS-1:0]   tx_rd_valid,
    output logic           [NUM_PORTS-1:0]   tx_rd_ready,
    input  upli_rdrsp_t    [NUM_PORTS-1:0]   tx_rd,
    input  logic           [NUM_PORTS-1:0]   tx_wr_valid,
    output logic           [NUM_PORTS-1:0]   tx_wr_ready,
    input  upli_wrrsp_t    [NUM_PORTS-1:0]   tx_wr,
    output logic           [NUM_PORTS-1:0]   rx_req_valid,
    input  logic           [NUM_PORTS-1:0]   rx_req_ready,
    output upli_req_t      [NUM_PORTS-1:0]   rx_req,
    output logic           [NUM_PORTS-1:0]   rx_orig_valid,
    input  logic           [NUM_PORTS-1:0]   rx_orig_ready,
    output upli_origdata_t [NUM_PORTS-1:0]   rx_orig,
    output logic           [NUM_PORTS-1:0]   rx_rd_valid,
    input  logic           [NUM_PORTS-1:0]   rx_rd_ready,
    output upli_rdrsp_t    [NUM_PORTS-1:0]   rx_rd,
    output logic           [NUM_PORTS-1:0]   rx_wr_valid,
    input  logic           [NUM_PORTS-1:0]   rx_wr_ready,
    output upli_wrrsp_t    [NUM_PORTS-1:0]   rx_wr,
    // ---------------- DL-PL interface (DL App. B), TDM over the ports
    output logic            tx_dp_active,
    output logic [2:0]      tx_dp_command,
    output logic            tx_dp_uerr,
    output logic            tx_dp_valid,
    output logic            tx_dp_flit_start,
    output logic [1:0]      tx_dp_port_id,
    output logic [511:0]    tx_dp_data,
    input  logic            tx_pd_ready,
    input  logic [1:0]      tx_pd_port_id,
    input  logic            tx_pd_flit_start,
    input  logic            tx_pd_group_start,
    input  logic            rx_pd_valid,
    input  logic [1:0]      rx_pd_port_id,
    input  logic            rx_pd_flit_start,
    input  logic [511:0]    rx_pd_data,
    input  logic            rx_pd_data_err,
    input  logic [3:0]      rx_pd_link_event,
    // ---------------- management
    input  logic [NUM_PORTS-1:0]       dl_fw_enable,   // DL Idle -> DL NOP, one pulse per transition
    input  logic [9:0]                 cfg_dev_id,     // DL Device ID message field
    input  logic [11:0]                cfg_port_base,  // DL Port ID message field of port 0
    output logic [NUM_PORTS-1:0]       link_up,
    output logic [NUM_PORTS-1:0][1:0]  link_state,
    output logic [NUM_PORTS-1:0][7:0]  dl_ev,
    output logic [NUM_PORTS-1:0][9:0]  tl_err,
    output logic [NUM_PORTS-1:0]       tl_peer_init_done,
    // ---------------- error containment and Link Folding, per port (dl_notes D17 - D26)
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
    output logic [3:0]                 pl_off           // per PL
);
  localparam int NP  = NUM_PORTS;
  localparam int NPL = DL_RESIL ? 2 * NP : NP;
  if (NP != 1 && NP != 2 && NP != 4) begin : g_bad_np
    $error("ualink_stack: NUM_PORTS must be 1, 2 or 4");
  end
  if (NPL > 4) begin : g_bad_npl
    $error("ualink_stack: with DL_RESIL NUM_PORTS must be 1 or 2");
  end

  // ------------------------------------------------------------------ ports: TL + DL
  logic [NP-1:0]          dp_active, dp_active_b, dp_valid, dp_fs, dp_uerr;
  logic [NP-1:0][1:0]     dp_pwrdn, dl_pl_off;
  logic [NP-1:0][511:0]   dp_data;

  for (genvar p = 0; p < NP; p++) begin : g_port
    logic          f_tx_v, f_tx_r, f_tx_m0, f_tx_m1, f_rx_v;
    logic [511:0]  f_tx, f_rx;
    logic [1:0]    f_rx_m;
    logic          link_rst, ran_q, kill, hold, t_rst_n;   // ran_q: the link has been up since reset
    assign link_rst = link_state[p] <= 2'd1;        // DL Fault, DL Idle
    assign kill    = link_rst && ran_q;
    assign hold    = !link_up[p] && !ran_q;          // in DL NOP too: from there it can go back to DL Fault
    assign t_rst_n = rst_n && !link_rst;
    always_ff @(posedge clk) begin
      if (!rst_n) ran_q <= 1'b0;
      else if (link_up[p]) ran_q <= 1'b1;
    end

    // ---------------- to the TL
    logic       g_req_v, g_req_r, g_orig_v, g_orig_r, g_rd_v, g_rd_r, g_wr_v, g_wr_r;
    logic [2:0] tx_nb;
    assign tx_nb = req_cmd_data_kind(tx_req[p].cmd) inside {REQ_DATA_WRITE, REQ_DATA_ATOMIC}
                 ? {1'b0, tx_req[p].num_beats} + 3'd1 : 3'd0;
    /* verilator lint_off PINCONNECTEMPTY */
    upli_drop_gate u_txg (
        .clk, .rst_n, .close(IS_SWITCH && !link_up[p]), .kill,
        .in_req_v(tx_req_valid[p]), .in_req_r(tx_req_ready[p]), .in_req_nb(tx_nb),
        .in_orig_v(tx_orig_valid[p]), .in_orig_r(tx_orig_ready[p]),
        .in_rd_v(tx_rd_valid[p]), .in_rd_r(tx_rd_ready[p]), .in_rd_nb(tx_rd[p].num_beats),
        .in_wr_v(tx_wr_valid[p]), .in_wr_r(tx_wr_ready[p]),
        .out_req_v(g_req_v), .out_req_r(g_req_r && !hold), .out_orig_v(g_orig_v), .out_orig_r(g_orig_r && !hold),
        .out_rd_v(g_rd_v), .out_rd_r(g_rd_r && !hold), .out_wr_v(g_wr_v), .out_wr_r(g_wr_r && !hold), .dropped()
    );
    /* verilator lint_on PINCONNECTEMPTY */

    // ---------------- from the TL
    logic           l_req_v, l_req_r, l_orig_v, l_orig_r, l_rd_v, l_rd_r, l_wr_v, l_wr_r;
    upli_req_t      l_req;
    upli_origdata_t l_orig;
    upli_rdrsp_t    l_rd;
    tl_rx_gate u_rxg (
        .clk, .rst_n, .kill(link_rst),
        .in_req_v(l_req_v), .in_req_r(l_req_r), .in_req(l_req),
        .in_orig_v(l_orig_v), .in_orig_r(l_orig_r), .in_orig(l_orig),
        .in_rd_v(l_rd_v), .in_rd_r(l_rd_r), .in_rd(l_rd), .in_wr_v(l_wr_v), .in_wr_r(l_wr_r),
        .out_req_v(rx_req_valid[p]), .out_req_r(rx_req_ready[p]), .out_req(rx_req[p]),
        .out_orig_v(rx_orig_valid[p]), .out_orig_r(rx_orig_ready[p]), .out_orig(rx_orig[p]),
        .out_rd_v(rx_rd_valid[p]), .out_rd_r(rx_rd_ready[p]), .out_rd(rx_rd[p]),
        .out_wr_v(rx_wr_valid[p]), .out_wr_r(rx_wr_ready[p])
    );
    /* verilator lint_off PINCONNECTEMPTY */
    ualink_tl #(.ROW_BITS(TL_ROW_BITS), .AUTH(TL_AUTH), .REQ_Q(TL_REQ_Q), .RSP_Q(TL_RSP_Q), .REQ_DATA(TL_REQ_DATA),
                .RSP_DATA(TL_RSP_DATA), .TX_CACHE_BY_SRC(TX_CACHE_BY_SRC), .RX_CACHE_BY_SRC(RX_CACHE_BY_SRC)) u_tl (
        .clk, .rst_n(t_rst_n),
        .tx_req_valid(g_req_v && !hold), .tx_req_ready(g_req_r), .tx_req(tx_req[p]),
        .tx_orig_valid(g_orig_v && !hold), .tx_orig_ready(g_orig_r), .tx_orig(tx_orig[p]),
        .tx_rdrsp_valid(g_rd_v && !hold), .tx_rdrsp_ready(g_rd_r), .tx_rdrsp(tx_rd[p]),
        .tx_wrrsp_valid(g_wr_v && !hold), .tx_wrrsp_ready(g_wr_r), .tx_wrrsp(tx_wr[p]),
        .rx_req_valid(l_req_v), .rx_req_ready(l_req_r), .rx_req(l_req),
        .rx_orig_valid(l_orig_v), .rx_orig_ready(l_orig_r), .rx_orig(l_orig),
        .rx_rdrsp_valid(l_rd_v), .rx_rdrsp_ready(l_rd_r), .rx_rdrsp(l_rd),
        .rx_wrrsp_valid(l_wr_v), .rx_wrrsp_ready(l_wr_r), .rx_wrrsp(rx_wr[p]),
        .tx_flit_valid(f_tx_v), .tx_flit_ready(f_tx_r), .tx_flit(f_tx), .tx_flit_m0(f_tx_m0), .tx_flit_m1(f_tx_m1),
        .rx_flit_valid(f_rx_v), .rx_flit(f_rx), .rx_flit_m0(f_rx_m[0]), .rx_flit_m1(f_rx_m[1]),
        .msg_valid(), .msg_hf(), .peer_init_done(tl_peer_init_done[p]), .err(tl_err[p])
    );

    localparam int PA = DL_RESIL ? 2 * p : p;      // the DL's PL (A)
    ualink_dl #(.REPLAY(DL_REPLAY), .R2V(DL_R2V), .ACK_TIMEOUT(DL_ACK_TIMEOUT), .REPLAY_LIMIT(DL_REPLAY_LIMIT),
                .FAULT_DELAY(DL_FAULT_DELAY), .FLIT_TIME(10 * NPL), .LF_HOLD(DL_LF_HOLD), .RESIL(DL_RESIL),
                .LW_REQ(DL_LW_REQ), .UERR_HOLD(DL_UERR_HOLD), .DEV_TYPE(IS_SWITCH ? 2'd0 : 2'd1)) u_dl (
        .clk, .rst_n,
        .tl_tx_valid(f_tx_v), .tl_tx_ready(f_tx_r), .tl_tx_flit(f_tx), .tl_tx_m({f_tx_m1, f_tx_m0}),
        .tl_rx_valid(f_rx_v), .tl_rx_flit(f_rx), .tl_rx_m(f_rx_m),
        .tx_slot(tx_pd_port_id == 2'(PA)), .tx_slot_b(DL_RESIL && tx_pd_port_id == 2'(PA + 1)),
        .tx_pd_ready, .tx_pd_flit_start, .tx_pd_group_start,
        .tx_dp_active(dp_active[p]), .tx_dp_active_b(dp_active_b[p]), .tx_dp_pwrdn(dp_pwrdn[p]),
        .tx_dp_uerr(dp_uerr[p]), .tx_dp_valid(dp_valid[p]), .tx_dp_flit_start(dp_fs[p]), .tx_dp_data(dp_data[p]),
        .rx_slot(rx_pd_port_id == 2'(PA)), .rx_slot_b(DL_RESIL && rx_pd_port_id == 2'(PA + 1)),
        .rx_pd_valid, .rx_pd_flit_start, .rx_pd_data, .rx_pd_data_err, .rx_pd_link_event,
        .fw_enable(dl_fw_enable[p]), .cfg_dev_id, .cfg_port(cfg_port_base + 12'(p)), .cfg_rate(16'd31250),
        .req_basic(1'b0), .req_type(2'd0), .req_busy(),
        .link_state(link_state[p]), .link_up(link_up[p]),
        .peer_rate(), .peer_dev_id(), .peer_port(), .peer_valid(), .ev(dl_ev[p]),
        .err_inject(dl_err_inject[p]), .lw_req(lw_req[p]), .lw_tgt(lw_tgt[p]), .lw_prio(lw_prio[p]),
        .lw_lock_clr(lw_lock_clr[p]), .cfg_recover_en, .lw_busy(lw_busy[p]), .lw_lock(lw_lock[p]),
        .lw_nack(lw_nack[p]), .lw_cur(lw_cur[p]), .sub_state(dl_sub_state[p]), .pl_off(dl_pl_off[p]),
        .res_err(dl_res_err[p])
    );
    /* verilator lint_on PINCONNECTEMPTY */
  end

  always_comb begin
    pl_off = '0;
    for (int p = 0; p < NP; p++) begin
      if (DL_RESIL) pl_off[2*p +: 2] = dl_pl_off[p];
      else pl_off[p] = dl_pl_off[p][0];
    end
  end

  // ------------------------------------------------------------------ DL-PL Tx TDM (App. B.1 - B.3)
  // tx_dp_* for the PL that got tx_pd_ready R2V cycles ago; tx_dp_active / command / uerr follow
  // tx_dp_port_id.
  logic [DL_R2V-1:0][1:0] pid_d;
  always_ff @(posedge clk) begin
    if (!rst_n) pid_d <= '0;
    else pid_d <= {pid_d[DL_R2V-2:0], tx_pd_port_id};
  end
  assign tx_dp_port_id = pid_d[DL_R2V-1];
  always_comb begin
    tx_dp_valid      = 1'b0;
    tx_dp_flit_start = 1'b0;
    tx_dp_data       = '0;
    tx_dp_active     = 1'b0;
    tx_dp_command    = 3'd0;
    tx_dp_uerr       = 1'b0;
    for (int p = 0; p < NP; p++) begin
      if (dp_valid[p]) begin
        tx_dp_valid      = 1'b1;
        tx_dp_flit_start = dp_fs[p];
        tx_dp_data       = dp_data[p];
      end
      if (tx_dp_port_id == 2'(DL_RESIL ? 2 * p : p)) begin
        tx_dp_active  = dp_active[p];
        tx_dp_command = {2'b00, dp_pwrdn[p][0]};
        tx_dp_uerr    = dp_uerr[p];
      end
      if (DL_RESIL && tx_dp_port_id == 2'(2 * p + 1)) begin
        tx_dp_active  = dp_active_b[p];
        tx_dp_command = {2'b00, dp_pwrdn[p][1]};
        tx_dp_uerr    = dp_uerr[p];
      end
    end
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      a_one_tx_port : assert ($onehot0(dp_valid));
      for (int p = 0; p < NP; p++) begin
        // R2V alignment of the TDM
        a_valid_port : assert (!dp_valid[p] || tx_dp_port_id == 2'(DL_RESIL ? 2 * p : p) ||
                               (DL_RESIL && tx_dp_port_id == 2'(2 * p + 1)));
      end
    end
  end
`endif
endmodule
