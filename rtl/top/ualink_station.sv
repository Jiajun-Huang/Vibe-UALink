// UALink accelerator station: UPLI towards the accelerator, NUM_PORTS x (TL + DL) towards the links,
// and the App. B DL-PL interface (TDM over the ports) towards the physical layers.
//
// UPLI (CS chapter 2, 4.3), the station seen from the accelerator:
//   interface O: the accelerator's Originator -> station. Inbound Req + OrigData, outbound RdRsp + WrRsp.
//                The station is the Completer in this connection handshake.
//   interface C: station -> the accelerator's Completer. Outbound Req + OrigData, inbound RdRsp + WrRsp.
//                The station is the Originator in this connection handshake.
// Every UPLI beat carries its PortID: port p is UALink port p (its own TL, DL and PL).
//
// Parameters:
//   NUM_PORTS                         1, 2 or 4 (station bifurcation x4 / x2 / x1)
//   UPLI_<CH>_POOL / UPLI_<CH>_VC     inbound buffers per port: pool credits / credits per VC released to
//                                     the accelerator, for CH = REQ, ORIG, RD, WR; UPLI_NUM_VC VCs
//   TL_REQ_Q, TL_RSP_Q, TL_REQ_DATA, TL_RSP_DATA
//                                     TL receive buffers per port = TL credits advertised to the link partner
//   DL_*                              see ualink_dl
module ualink_station
  import ualink_pkg::*;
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
    parameter int DL_LF_HOLD      = 300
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
    // ---------------- DL-PL interface (DL App. B), TDM over the ports
    output logic            tx_dp_active,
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
    input  logic [9:0]                 cfg_dev_id,
    output logic [NUM_PORTS-1:0]       link_up,
    output logic [NUM_PORTS-1:0][1:0]  link_state,
    output logic [NUM_PORTS-1:0][7:0]  dl_ev,
    output logic [NUM_PORTS-1:0][9:0]  tl_err,
    output logic [NUM_PORTS-1:0]       tl_peer_init_done,
    output logic [7:0]                 upli_err        // sticky: credit / TDM / buffer errors
);
  localparam int NP = NUM_PORTS;
  if (NP != 1 && NP != 2 && NP != 4) begin : g_bad_np
    $error("ualink_station: NUM_PORTS must be 1, 2 or 4");
  end
  localparam logic [1:0] PMASK = 2'(NP - 1);

  // ------------------------------------------------------------------ UPLI connection handshakes
  logic o_credit_en, o_beat_en, c_credit_en, c_beat_en;
  upli_conn #(.WAIT_FOR_PEER(1'b1)) u_conn_o (       // station = Completer of the accelerator's Originator
      .clk, .rst_n, .start_i(1'b1), .ready_i(1'b1),
      .req_o(o_comp_clk_req), .ack_o(o_comp_clk_ack), .peer_req_i(o_orig_clk_req), .peer_ack_i(o_orig_clk_ack),
      .credit_en_o(o_credit_en), .beat_en_o(o_beat_en)
  );
  upli_conn #(.WAIT_FOR_PEER(1'b0)) u_conn_c (       // station = Originator towards the accelerator's Completer
      .clk, .rst_n, .start_i(1'b1), .ready_i(1'b1),
      .req_o(c_orig_clk_req), .ack_o(c_orig_clk_ack), .peer_req_i(c_comp_clk_req), .peer_ack_i(c_comp_clk_ack),
      .credit_en_o(c_credit_en), .beat_en_o(c_beat_en)
  );

  // ------------------------------------------------------------------ inbound channels
  logic [NP-1:0]                  tl_req_v, tl_req_r, tl_orig_v, tl_orig_r, tl_rd_v, tl_rd_r, tl_wr_v, tl_wr_r;
  logic [NP-1:0][$bits(upli_req_t)-1:0]      tl_req_d;
  logic [NP-1:0][$bits(upli_origdata_t)-1:0] tl_orig_d;
  logic [NP-1:0][$bits(upli_rdrsp_t)-1:0]    tl_rd_d;
  logic [NP-1:0][$bits(upli_wrrsp_t)-1:0]    tl_wr_d;
  logic [3:0] in_err;

  upli_in_chan #(.W($bits(upli_req_t)), .NUM_PORTS(NP), .POOL_BUFS(UPLI_REQ_POOL), .VC_BUFS(UPLI_REQ_VC),
                 .NUM_VC(UPLI_NUM_VC)) u_in_req (
      .clk, .rst_n, .credit_en(o_credit_en),
      .beat_vld(o_req_vld && o_beat_en), .beat_port(o_req.port_id), .beat_vc(o_req.vc), .beat_pool(o_req.pool),
      .beat_data(o_req), .out_valid(tl_req_v), .out_ready(tl_req_r), .out_data(tl_req_d),
      .cr_vld(o_req_cr.vld), .cr_pool(o_req_cr.pool), .cr_vc(o_req_cr.vc), .cr_num(o_req_cr.num),
      .cr_init_done(o_req_cr.init_done), .err(in_err[0])
  );
  upli_in_chan #(.W($bits(upli_origdata_t)), .NUM_PORTS(NP), .POOL_BUFS(UPLI_ORIG_POOL), .VC_BUFS(UPLI_ORIG_VC),
                 .NUM_VC(UPLI_NUM_VC)) u_in_orig (
      .clk, .rst_n, .credit_en(o_credit_en),
      .beat_vld(o_orig_vld && o_beat_en), .beat_port(o_orig.port_id), .beat_vc(o_orig.vc), .beat_pool(o_orig.pool),
      .beat_data(o_orig), .out_valid(tl_orig_v), .out_ready(tl_orig_r), .out_data(tl_orig_d),
      .cr_vld(o_orig_cr.vld), .cr_pool(o_orig_cr.pool), .cr_vc(o_orig_cr.vc), .cr_num(o_orig_cr.num),
      .cr_init_done(o_orig_cr.init_done), .err(in_err[1])
  );
  upli_in_chan #(.W($bits(upli_rdrsp_t)), .NUM_PORTS(NP), .POOL_BUFS(UPLI_RD_POOL), .VC_BUFS(UPLI_RD_VC),
                 .NUM_VC(UPLI_NUM_VC)) u_in_rd (
      .clk, .rst_n, .credit_en(c_credit_en),
      .beat_vld(c_rd_vld && c_beat_en), .beat_port(c_rd.port_id), .beat_vc(c_rd.vc), .beat_pool(c_rd.pool),
      .beat_data(c_rd), .out_valid(tl_rd_v), .out_ready(tl_rd_r), .out_data(tl_rd_d),
      .cr_vld(c_rd_cr.vld), .cr_pool(c_rd_cr.pool), .cr_vc(c_rd_cr.vc), .cr_num(c_rd_cr.num),
      .cr_init_done(c_rd_cr.init_done), .err(in_err[2])
  );
  upli_in_chan #(.W($bits(upli_wrrsp_t)), .NUM_PORTS(NP), .POOL_BUFS(UPLI_WR_POOL), .VC_BUFS(UPLI_WR_VC),
                 .NUM_VC(UPLI_NUM_VC)) u_in_wr (
      .clk, .rst_n, .credit_en(c_credit_en),
      .beat_vld(c_wr_vld && c_beat_en), .beat_port(c_wr.port_id), .beat_vc(c_wr.vc), .beat_pool(c_wr.pool),
      .beat_data(c_wr), .out_valid(tl_wr_v), .out_ready(tl_wr_r), .out_data(tl_wr_d),
      .cr_vld(c_wr_cr.vld), .cr_pool(c_wr_cr.pool), .cr_vc(c_wr_cr.vc), .cr_num(c_wr_cr.num),
      .cr_init_done(c_wr_cr.init_done), .err(in_err[3])
  );

  // TDM checks on the inbound channels (Req locks, OrigData is checked against it; responses each)
  logic [2:0] tdm_err;
  /* verilator lint_off PINCONNECTEMPTY */
  upli_tdm u_tdm_o (
      .clk, .rst_n, .port_mask(PMASK), .lock_vld(o_req_vld), .lock_port(o_req.port_id),
      .chk_vld(o_orig_vld), .chk_port(o_orig.port_id), .locked(), .phase(), .err(tdm_err[0])
  );
  upli_tdm u_tdm_rd (
      .clk, .rst_n, .port_mask(PMASK), .lock_vld(c_rd_vld), .lock_port(c_rd.port_id),
      .chk_vld(1'b0), .chk_port(2'd0), .locked(), .phase(), .err(tdm_err[1])
  );
  upli_tdm u_tdm_wr (
      .clk, .rst_n, .port_mask(PMASK), .lock_vld(c_wr_vld), .lock_port(c_wr.port_id),
      .chk_vld(1'b0), .chk_port(2'd0), .locked(), .phase(), .err(tdm_err[2])
  );
  /* verilator lint_on PINCONNECTEMPTY */

  // ------------------------------------------------------------------ outbound channels
  logic [1:0] phase_q;                 // the station's own TDM phase for its outbound beats
  always_ff @(posedge clk) begin
    if (!rst_n) phase_q <= '0;
    else phase_q <= (phase_q + 2'd1) & PMASK;
  end

  logic [NP-1:0]                 rx_req_v, rx_req_r, rx_orig_v, rx_orig_r, rx_rd_v, rx_rd_r, rx_wr_v, rx_wr_r;
  upli_req_t      [NP-1:0]       rx_req;
  upli_origdata_t [NP-1:0]       rx_orig;
  upli_rdrsp_t    [NP-1:0]       rx_rd;
  upli_wrrsp_t    [NP-1:0]       rx_wr;
  logic [1:0] out_err;

  upli_out_req #(.NUM_PORTS(NP)) u_out_req (
      .clk, .rst_n, .beat_en(c_beat_en), .phase(phase_q),
      .in_req_valid(rx_req_v), .in_req_ready(rx_req_r), .in_req(rx_req),
      .in_orig_valid(rx_orig_v), .in_orig_ready(rx_orig_r), .in_orig(rx_orig),
      .req_vld(c_req_vld), .req(c_req), .orig_vld(c_orig_vld), .orig(c_orig),
      .cr_req(c_req_cr), .cr_orig(c_orig_cr), .err(out_err[0])
  );
  upli_out_rsp #(.NUM_PORTS(NP)) u_out_rsp (
      .clk, .rst_n, .beat_en(o_beat_en), .phase(phase_q),
      .in_rd_valid(rx_rd_v), .in_rd_ready(rx_rd_r), .in_rd(rx_rd),
      .in_wr_valid(rx_wr_v), .in_wr_ready(rx_wr_r), .in_wr(rx_wr),
      .rd_vld(o_rd_vld), .rd(o_rd), .wr_vld(o_wr_vld), .wr(o_wr),
      .cr_rd(o_rd_cr), .cr_wr(o_wr_cr), .err(out_err[1])
  );

  // ------------------------------------------------------------------ ports: TL + DL
  logic [NP-1:0]          dp_active, dp_valid, dp_fs;
  logic [NP-1:0][511:0]   dp_data;

  for (genvar p = 0; p < NP; p++) begin : g_port
    logic          f_tx_v, f_tx_r, f_tx_m0, f_tx_m1, f_rx_v;
    logic [511:0]  f_tx, f_rx;
    logic [1:0]    f_rx_m;
    /* verilator lint_off PINCONNECTEMPTY */
    ualink_tl #(.ROW_BITS(TL_ROW_BITS), .REQ_Q(TL_REQ_Q), .RSP_Q(TL_RSP_Q), .REQ_DATA(TL_REQ_DATA),
                .RSP_DATA(TL_RSP_DATA)) u_tl (
        .clk, .rst_n,
        .tx_req_valid(tl_req_v[p]), .tx_req_ready(tl_req_r[p]), .tx_req(tl_req_d[p]),
        .tx_orig_valid(tl_orig_v[p]), .tx_orig_ready(tl_orig_r[p]), .tx_orig(tl_orig_d[p]),
        .tx_rdrsp_valid(tl_rd_v[p]), .tx_rdrsp_ready(tl_rd_r[p]), .tx_rdrsp(tl_rd_d[p]),
        .tx_wrrsp_valid(tl_wr_v[p]), .tx_wrrsp_ready(tl_wr_r[p]), .tx_wrrsp(tl_wr_d[p]),
        .rx_req_valid(rx_req_v[p]), .rx_req_ready(rx_req_r[p]), .rx_req(rx_req[p]),
        .rx_orig_valid(rx_orig_v[p]), .rx_orig_ready(rx_orig_r[p]), .rx_orig(rx_orig[p]),
        .rx_rdrsp_valid(rx_rd_v[p]), .rx_rdrsp_ready(rx_rd_r[p]), .rx_rdrsp(rx_rd[p]),
        .rx_wrrsp_valid(rx_wr_v[p]), .rx_wrrsp_ready(rx_wr_r[p]), .rx_wrrsp(rx_wr[p]),
        .tx_flit_valid(f_tx_v), .tx_flit_ready(f_tx_r), .tx_flit(f_tx), .tx_flit_m0(f_tx_m0), .tx_flit_m1(f_tx_m1),
        .rx_flit_valid(f_rx_v), .rx_flit(f_rx), .rx_flit_m0(f_rx_m[0]), .rx_flit_m1(f_rx_m[1]),
        .msg_valid(), .msg_hf(), .peer_init_done(tl_peer_init_done[p]), .err(tl_err[p])
    );

    ualink_dl #(.REPLAY(DL_REPLAY), .R2V(DL_R2V), .ACK_TIMEOUT(DL_ACK_TIMEOUT), .REPLAY_LIMIT(DL_REPLAY_LIMIT),
                .FAULT_DELAY(DL_FAULT_DELAY), .FLIT_TIME(10 * NP), .LF_HOLD(DL_LF_HOLD)) u_dl (
        .clk, .rst_n,
        .tl_tx_valid(f_tx_v), .tl_tx_ready(f_tx_r), .tl_tx_flit(f_tx), .tl_tx_m({f_tx_m1, f_tx_m0}),
        .tl_rx_valid(f_rx_v), .tl_rx_flit(f_rx), .tl_rx_m(f_rx_m),
        .tx_slot(tx_pd_port_id == 2'(p)), .tx_pd_ready, .tx_pd_flit_start, .tx_pd_group_start,
        .tx_dp_active(dp_active[p]), .tx_dp_valid(dp_valid[p]), .tx_dp_flit_start(dp_fs[p]), .tx_dp_data(dp_data[p]),
        .rx_slot(rx_pd_port_id == 2'(p)), .rx_pd_valid, .rx_pd_flit_start, .rx_pd_data, .rx_pd_data_err,
        .rx_pd_link_event,
        .fw_enable(dl_fw_enable[p]), .cfg_dev_id, .cfg_port(12'(p)), .cfg_rate(16'd31250),
        .req_basic(1'b0), .req_type(2'd0), .req_busy(),
        .link_state(link_state[p]), .link_up(link_up[p]),
        .peer_rate(), .peer_dev_id(), .peer_port(), .peer_valid(), .ev(dl_ev[p])
    );
    /* verilator lint_on PINCONNECTEMPTY */
  end

  // ------------------------------------------------------------------ DL-PL Tx TDM (App. B.1 - B.3)
  // tx_dp_* for the port that got tx_pd_ready R2V cycles ago; tx_dp_active follows tx_dp_port_id.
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
    for (int p = 0; p < NP; p++) begin
      if (dp_valid[p]) begin
        tx_dp_valid      = 1'b1;
        tx_dp_flit_start = dp_fs[p];
        tx_dp_data       = dp_data[p];
      end
      if (tx_dp_port_id == 2'(p)) tx_dp_active = dp_active[p];
    end
  end

  // ------------------------------------------------------------------ status
  always_ff @(posedge clk) begin
    if (!rst_n) upli_err <= '0;
    else upli_err <= upli_err | {1'b0, out_err, tdm_err, in_err[3] | in_err[2], in_err[1] | in_err[0]};
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      a_one_tx_port : assert ($onehot0(dp_valid));
      for (int p = 0; p < NP; p++) begin
        a_valid_port : assert (!dp_valid[p] || tx_dp_port_id == 2'(p));   // R2V alignment of the TDM
      end
    end
  end
`endif
endmodule
