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
// UALinkSec (CS 8.5, SEC = 1): a sec_port per port between the RAS drop gates and the TL protects the port's
// transactions; the TL runs in authentication mode (AuthTags half-flits). sec_cfg / sec_stat: sec_cfg_pkg.
//
// RAS (CS 3.1, ualink_ras): in TL Drop Mode a port's beats between the UPLI blocks and its TL are dropped
// in both directions (inbound beats still return their credits), and an ISOLATE Write Response goes to the
// Originator on a port whose link went down.
//
// Parameters:
//   NUM_PORTS                         1, 2 or 4 (station bifurcation x4 / x2 / x1)
//   UPLI_<CH>_POOL / UPLI_<CH>_VC     inbound buffers per port: pool credits / credits per VC released to
//                                     the accelerator, for CH = REQ, ORIG, RD, WR; UPLI_NUM_VC VCs
//   UPLI_<CH>_BUFS                    the same per port and class (upli_cfg_pkg), when ports or VCs differ;
//                                     replaces _POOL / _VC. ORIG and RD: pool + VC >= 4 for every VC with
//                                     credits, the beats of a 256-byte transfer (2.7.8)
//   TL_REQ_Q, TL_RSP_Q, TL_REQ_DATA, TL_RSP_DATA
//                                     TL receive buffers per port = TL credits advertised to the link partner
//   DL_*                              see ualink_dl / ualink_stack (DL_RESIL: Link Resiliency, two PLs per
//                                     port, NUM_PORTS <= 2)
module ualink_station
  import ualink_pkg::*;
  import upli_cfg_pkg::*;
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
    parameter bit SEC             = 1'b0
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
    output logic [3:0]                 pl_off,
    input  logic [9:0]                 cfg_dev_id,
    output logic [NUM_PORTS-1:0]       link_up,
    output logic [NUM_PORTS-1:0][1:0]  link_state,
    output logic [NUM_PORTS-1:0][7:0]  dl_ev,
    output logic [NUM_PORTS-1:0][9:0]  tl_err,
    output logic [NUM_PORTS-1:0]       tl_peer_init_done,
    output logic [7:0]                 upli_err,       // sticky: credit / TDM / buffer errors
    // ---------------- RAS (ualink_ras)
    input  ras_pkg::ras_ctl_t          ras_ctl,
    output ras_pkg::ras_stat_t         ras_stat,
    // ---------------- UALinkSec (SEC = 1)
    input  sec_cfg_pkg::sec_cfg_t      sec_cfg,
    output sec_cfg_pkg::sec_stat_t     sec_stat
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
  logic [NP-1:0]                  up_req_v, up_req_r, up_orig_v, up_orig_r, up_rd_v, up_rd_r, up_wr_v, up_wr_r;
  logic [NP-1:0]                  drop;
  upli_req_t      [NP-1:0] tl_req_d;
  upli_origdata_t [NP-1:0] tl_orig_d;
  upli_rdrsp_t    [NP-1:0] tl_rd_d;
  upli_wrrsp_t    [NP-1:0] tl_wr_d;
  logic [3:0] in_err, in_err_ev;

  upli_in_chan #(.W($bits(upli_req_t)), .NUM_PORTS(NP), .NUM_VC(UPLI_NUM_VC),
                 .BUFS(UPLI_REQ_BUFS)) u_in_req (
      .clk, .rst_n, .credit_en(o_credit_en),
      .beat_vld(o_req_vld && o_beat_en), .beat_port(o_req.port_id), .beat_vc(o_req.vc), .beat_pool(o_req.pool),
      .beat_data(o_req), .out_valid(up_req_v), .out_ready(up_req_r), .out_data(tl_req_d),
      .cr_vld(o_req_cr.vld), .cr_pool(o_req_cr.pool), .cr_vc(o_req_cr.vc), .cr_num(o_req_cr.num),
      .cr_init_done(o_req_cr.init_done), .err(in_err[0]), .err_ev(in_err_ev[0])
  );
  upli_in_chan #(.W($bits(upli_origdata_t)), .NUM_PORTS(NP), .NUM_VC(UPLI_NUM_VC), .MIN_BEATS(4),
                 .BUFS(UPLI_ORIG_BUFS)) u_in_orig (
      .clk, .rst_n, .credit_en(o_credit_en),
      .beat_vld(o_orig_vld && o_beat_en), .beat_port(o_orig.port_id), .beat_vc(o_orig.vc), .beat_pool(o_orig.pool),
      .beat_data(o_orig), .out_valid(up_orig_v), .out_ready(up_orig_r), .out_data(tl_orig_d),
      .cr_vld(o_orig_cr.vld), .cr_pool(o_orig_cr.pool), .cr_vc(o_orig_cr.vc), .cr_num(o_orig_cr.num),
      .cr_init_done(o_orig_cr.init_done), .err(in_err[1]), .err_ev(in_err_ev[1])
  );
  upli_in_chan #(.W($bits(upli_rdrsp_t)), .NUM_PORTS(NP), .NUM_VC(UPLI_NUM_VC), .MIN_BEATS(4),
                 .BUFS(UPLI_RD_BUFS)) u_in_rd (
      .clk, .rst_n, .credit_en(c_credit_en),
      .beat_vld(c_rd_vld && c_beat_en), .beat_port(c_rd.port_id), .beat_vc(c_rd.vc), .beat_pool(c_rd.pool),
      .beat_data(c_rd), .out_valid(up_rd_v), .out_ready(up_rd_r), .out_data(tl_rd_d),
      .cr_vld(c_rd_cr.vld), .cr_pool(c_rd_cr.pool), .cr_vc(c_rd_cr.vc), .cr_num(c_rd_cr.num),
      .cr_init_done(c_rd_cr.init_done), .err(in_err[2]), .err_ev(in_err_ev[2])
  );
  upli_in_chan #(.W($bits(upli_wrrsp_t)), .NUM_PORTS(NP), .NUM_VC(UPLI_NUM_VC),
                 .BUFS(UPLI_WR_BUFS)) u_in_wr (
      .clk, .rst_n, .credit_en(c_credit_en),
      .beat_vld(c_wr_vld && c_beat_en), .beat_port(c_wr.port_id), .beat_vc(c_wr.vc), .beat_pool(c_wr.pool),
      .beat_data(c_wr), .out_valid(up_wr_v), .out_ready(up_wr_r), .out_data(tl_wr_d),
      .cr_vld(c_wr_cr.vld), .cr_pool(c_wr_cr.pool), .cr_vc(c_wr_cr.vc), .cr_num(c_wr_cr.num),
      .cr_init_done(c_wr_cr.init_done), .err(in_err[3]), .err_ev(in_err_ev[3])
  );

  // Keep already-admitted write/read-response data beats flowing while the link is up so tl_tx
  // never leaves an open multi-HF transaction wedged on the TL wire when Control-Error Drop Mode fires.
  logic signed [NP-1:0][6:0] orig_bal_q;
  logic        [NP-1:0][2:0] rd_rem_q;
  logic        [NP-1:0]      drop_orig, drop_rd;
  for (genvar p = 0; p < NP; p++) begin : g_drop_fin
    logic req_has_data;
    logic signed [6:0] o_add, o_sub;
    assign req_has_data = req_cmd_data_kind(tl_req_d[p].cmd) != REQ_DATA_NONE;
    assign drop_orig[p] = drop[p] && !(link_up[p] && ($signed(orig_bal_q[p]) > 7'sd0));
    assign drop_rd[p]   = drop[p] && !(link_up[p] && (rd_rem_q[p] != '0));
    assign o_add        = (tl_req_v[p] && tl_req_r[p] && req_has_data)
                        ? $signed({4'b0, tl_req_d[p].num_beats} + 7'd1) : 7'sd0;
    assign o_sub        = (tl_orig_v[p] && tl_orig_r[p]) ? 7'sd1 : 7'sd0;
    always_ff @(posedge clk) begin
      if (!rst_n) begin
        orig_bal_q[p] <= '0;
        rd_rem_q[p]   <= '0;
      end else begin
        orig_bal_q[p] <= $signed(orig_bal_q[p]) + o_add - o_sub;
        if (tl_rd_v[p] && tl_rd_r[p]) begin
          if (rd_rem_q[p] == '0) rd_rem_q[p] <= {1'b0, tl_rd_d[p].num_beats};
          else                   rd_rem_q[p] <= rd_rem_q[p] - 3'd1;
        end
      end
    end
  end

  assign tl_req_v  = up_req_v & ~drop;
  assign tl_orig_v = up_orig_v & ~drop_orig;
  assign tl_rd_v   = up_rd_v & ~drop_rd;
  assign tl_wr_v   = up_wr_v & ~drop;
  assign up_req_r  = tl_req_r | drop;
  assign up_orig_r = tl_orig_r | drop_orig;
  assign up_rd_r   = tl_rd_r | drop_rd;
  assign up_wr_r   = tl_wr_r | drop;

  // TDM checks on the inbound channels (Req locks, OrigData is checked against it; responses each)
  logic [2:0] tdm_err, tdm_err_ev;
  /* verilator lint_off PINCONNECTEMPTY */
  upli_tdm u_tdm_o (
      .clk, .rst_n, .port_mask(PMASK), .lock_vld(o_req_vld), .lock_port(o_req.port_id),
      .chk_vld(o_orig_vld), .chk_port(o_orig.port_id), .locked(), .phase(), .err(tdm_err[0]), .err_ev(tdm_err_ev[0])
  );
  upli_tdm u_tdm_rd (
      .clk, .rst_n, .port_mask(PMASK), .lock_vld(c_rd_vld), .lock_port(c_rd.port_id),
      .chk_vld(1'b0), .chk_port(2'd0), .locked(), .phase(), .err(tdm_err[1]), .err_ev(tdm_err_ev[1])
  );
  upli_tdm u_tdm_wr (
      .clk, .rst_n, .port_mask(PMASK), .lock_vld(c_wr_vld), .lock_port(c_wr.port_id),
      .chk_vld(1'b0), .chk_port(2'd0), .locked(), .phase(), .err(tdm_err[2]), .err_ev(tdm_err_ev[2])
  );
  /* verilator lint_on PINCONNECTEMPTY */

  // ------------------------------------------------------------------ outbound channels
  logic [1:0] phase_q;                 // the station's own TDM phase for its outbound beats
  always_ff @(posedge clk) begin
    if (!rst_n) phase_q <= '0;
    else phase_q <= (phase_q + 2'd1) & PMASK;
  end

  logic [NP-1:0]                 rx_req_v, rx_req_r, rx_orig_v, rx_orig_r, rx_rd_v, rx_rd_r, rx_wr_v, rx_wr_r;
  logic [NP-1:0]                 dn_req_v, dn_req_r, dn_orig_v, dn_orig_r, dn_rd_v, dn_rd_r, dn_wr_v, dn_wr_r;
  logic [NP-1:0]                 iso_v, iso_r;
  upli_wrrsp_t    [NP-1:0]       iso_wr, dn_wr;
  upli_req_t      [NP-1:0]       rx_req;
  upli_origdata_t [NP-1:0]       rx_orig;
  upli_rdrsp_t    [NP-1:0]       rx_rd;
  upli_wrrsp_t    [NP-1:0]       rx_wr;
  logic [1:0] out_err, out_err_ev;

  upli_out_req #(.NUM_PORTS(NP)) u_out_req (
      .clk, .rst_n, .beat_en(c_beat_en), .phase(phase_q),
      .in_req_valid(dn_req_v), .in_req_ready(dn_req_r), .in_req(rx_req),
      .in_orig_valid(dn_orig_v), .in_orig_ready(dn_orig_r), .in_orig(rx_orig),
      .req_vld(c_req_vld), .req(c_req), .orig_vld(c_orig_vld), .orig(c_orig),
      .cr_req(c_req_cr), .cr_orig(c_orig_cr), .err(out_err[0]), .err_ev(out_err_ev[0])
  );
  upli_out_rsp #(.NUM_PORTS(NP)) u_out_rsp (
      .clk, .rst_n, .beat_en(o_beat_en), .phase(phase_q),
      .in_rd_valid(dn_rd_v), .in_rd_ready(dn_rd_r), .in_rd(rx_rd),
      .in_wr_valid(dn_wr_v), .in_wr_ready(dn_wr_r), .in_wr(dn_wr),
      .rd_vld(o_rd_vld), .rd(o_rd), .wr_vld(o_wr_vld), .wr(o_wr),
      .cr_rd(o_rd_cr), .cr_wr(o_wr_cr), .err(out_err[1]), .err_ev(out_err_ev[1])
  );

  // dropped TL output is consumed here; in Drop Mode the write-response path carries only ISOLATE
  assign dn_req_v  = rx_req_v & ~drop;
  assign dn_orig_v = rx_orig_v & ~drop;
  assign dn_rd_v   = rx_rd_v & ~drop;
  assign rx_req_r  = dn_req_r | drop;
  assign rx_orig_r = dn_orig_r | drop;
  assign rx_rd_r   = dn_rd_r | drop;
  assign rx_wr_r   = dn_wr_r | drop;
  for (genvar p = 0; p < NP; p++) begin : g_dn_wr
    assign dn_wr_v[p] = drop[p] ? iso_v[p] : rx_wr_v[p];
    assign dn_wr[p]   = drop[p] ? iso_wr[p] : rx_wr[p];
    assign iso_r[p]   = drop[p] && dn_wr_r[p];
  end

  // ------------------------------------------------------------------ UALinkSec per port
  logic [NP-1:0]           s_req_v, s_req_r, s_orig_v, s_orig_r, s_rd_v, s_rd_r, s_wr_v, s_wr_r;  // -> TL
  logic [NP-1:0]           k_req_v, k_req_r, k_orig_v, k_orig_r, k_rd_v, k_rd_r, k_wr_v, k_wr_r;  // TL ->
  upli_req_t      [NP-1:0] s_req, k_req;
  upli_origdata_t [NP-1:0] s_orig, k_orig;
  upli_rdrsp_t    [NP-1:0] s_rd, k_rd;
  upli_wrrsp_t    [NP-1:0] s_wr, k_wr;
  localparam int NPEER = sec_cfg_pkg::SEC_NPEER;
  logic [NP-1:0]                  sec_ready;
  logic [NP-1:0][15:0]            sec_rolls, sec_swaps, sec_afail;
  logic [NP-1:0][NPEER-1:0]       sec_failed;
  logic [NP-1:0][2:0]             sec_err;
  logic [NP-1:0]                  sec_inc_failed;
  logic [NP-1:0]                  sec_swap_act, sec_swap_to;
  function automatic logic [NPEER-1:0][9:0] peer_port(logic [NPEER-1:0][9:0] base, logic [9:0] p);
    logic [NPEER-1:0][9:0] r;
    for (int i = 0; i < NPEER; i++) r[i] = base[i] + p;
    return r;
  endfunction
  always_comb begin
    sec_stat = '0;
    for (int p = 0; p < NP; p++) begin
      sec_stat.swap_timeout[p] = sec_swap_to[p];
      sec_stat.swap_active[p]  = sec_swap_act[p];
      sec_stat.ready[p]        = sec_ready[p];
      sec_stat.failed[p]       = sec_failed[p];
      sec_stat.err[p]          = sec_err[p][1:0];
      sec_stat.inc_err[p]      = sec_err[p][2];
      sec_stat.inc_failed[p]   = sec_inc_failed[p];
      sec_stat.rolls[p]        = sec_rolls[p];
      sec_stat.swaps[p]        = sec_swaps[p];
      sec_stat.auth_fail[p]    = sec_afail[p];
    end
  end
  if (!SEC) begin : g_sec_unused
    logic unused_sec;
    assign unused_sec = ^sec_cfg;
  end
  for (genvar p = 0; p < NP; p++) begin : g_sec
    if (SEC) begin : g_on
      sec_port #(.NPEER(sec_cfg_pkg::SEC_NPEER)) u_sec (
          .clk, .rst_n, .en(sec_cfg.en), .cfg_enc(sec_cfg.enc), .cfg_auth(sec_cfg.auth), .cfg_pcrc(sec_cfg.pcrc),
          .cfg_inc_en(sec_cfg.inc_en), .cfg_inc_id(sec_cfg.inc_id), .cfg_inc_port(sec_cfg.inc_port_base + 10'(p)),
          .cfg_inc_master(sec_cfg.inc_master),
          .cfg_threshold(sec_cfg.threshold), .cfg_acc_id(sec_cfg.acc_id), .cfg_port_num(10'(p)),
          .cfg_peer_en(sec_cfg.peer_en), .cfg_peer_id(sec_cfg.peer_id),
          .cfg_peer_port(peer_port(sec_cfg.peer_port_base, 10'(p))),
          .cfg_master(sec_cfg.master), .start(sec_cfg.start), .swap_req(sec_cfg.swap),
          .cfg_swap_delay(sec_cfg.swap_delay), .cfg_swap_timeout(sec_cfg.swap_timeout),
          .ready(sec_ready[p]), .st_rolls(sec_rolls[p]), .st_swaps(sec_swaps[p]), .st_auth_fail(sec_afail[p]),
          .st_failed(sec_failed[p]), .st_inc_failed(sec_inc_failed[p]), .st_err(sec_err[p]),
          .st_swap_active(sec_swap_act[p]), .st_swap_timeout(sec_swap_to[p]),
          .a_req_v(tl_req_v[p]), .a_req_r(tl_req_r[p]), .a_req(tl_req_d[p]),
          .a_orig_v(tl_orig_v[p]), .a_orig_r(tl_orig_r[p]), .a_orig(tl_orig_d[p]),
          .a_rd_v(tl_rd_v[p]), .a_rd_r(tl_rd_r[p]), .a_rd(tl_rd_d[p]),
          .a_wr_v(tl_wr_v[p]), .a_wr_r(tl_wr_r[p]), .a_wr(tl_wr_d[p]),
          .a_rd_inc(1'b0), .a_wr_inc(1'b0),
          .t_req_v(s_req_v[p]), .t_req_r(s_req_r[p]), .t_req(s_req[p]),
          .t_orig_v(s_orig_v[p]), .t_orig_r(s_orig_r[p]), .t_orig(s_orig[p]),
          .t_rd_v(s_rd_v[p]), .t_rd_r(s_rd_r[p]), .t_rd(s_rd[p]),
          .t_wr_v(s_wr_v[p]), .t_wr_r(s_wr_r[p]), .t_wr(s_wr[p]),
          .r_req_v(k_req_v[p]), .r_req_r(k_req_r[p]), .r_req(k_req[p]),
          .r_orig_v(k_orig_v[p]), .r_orig_r(k_orig_r[p]), .r_orig(k_orig[p]),
          .r_rd_v(k_rd_v[p]), .r_rd_r(k_rd_r[p]), .r_rd(k_rd[p]),
          .r_wr_v(k_wr_v[p]), .r_wr_r(k_wr_r[p]), .r_wr(k_wr[p]),
          .d_req_v(rx_req_v[p]), .d_req_r(rx_req_r[p]), .d_req(rx_req[p]),
          .d_orig_v(rx_orig_v[p]), .d_orig_r(rx_orig_r[p]), .d_orig(rx_orig[p]),
          .d_rd_v(rx_rd_v[p]), .d_rd_r(rx_rd_r[p]), .d_rd(rx_rd[p]),
          .d_wr_v(rx_wr_v[p]), .d_wr_r(rx_wr_r[p]), .d_wr(rx_wr[p])
      );
    end else begin : g_off
      assign sec_swap_to[p]  = 1'b0;
      assign sec_swap_act[p] = 1'b0;
      assign sec_ready[p]    = 1'b1;
      assign sec_rolls[p]  = '0;
      assign sec_swaps[p]  = '0;
      assign sec_afail[p]  = '0;
      assign sec_failed[p] = '0;
      assign sec_inc_failed[p] = 1'b0;
      assign sec_err[p]    = '0;
      assign s_req_v[p]  = tl_req_v[p];
      assign s_req[p]    = tl_req_d[p];
      assign tl_req_r[p] = s_req_r[p];
      assign s_orig_v[p] = tl_orig_v[p];
      assign s_orig[p]   = tl_orig_d[p];
      assign tl_orig_r[p] = s_orig_r[p];
      assign s_rd_v[p]   = tl_rd_v[p];
      assign s_rd[p]     = tl_rd_d[p];
      assign tl_rd_r[p]  = s_rd_r[p];
      assign s_wr_v[p]   = tl_wr_v[p];
      assign s_wr[p]     = tl_wr_d[p];
      assign tl_wr_r[p]  = s_wr_r[p];
      assign rx_req_v[p]  = k_req_v[p];
      assign rx_req[p]    = k_req[p];
      assign k_req_r[p]   = rx_req_r[p];
      assign rx_orig_v[p] = k_orig_v[p];
      assign rx_orig[p]   = k_orig[p];
      assign k_orig_r[p]  = rx_orig_r[p];
      assign rx_rd_v[p]   = k_rd_v[p];
      assign rx_rd[p]     = k_rd[p];
      assign k_rd_r[p]    = rx_rd_r[p];
      assign rx_wr_v[p]   = k_wr_v[p];
      assign rx_wr[p]     = k_wr[p];
      assign k_wr_r[p]    = rx_wr_r[p];
    end
  end

  // ------------------------------------------------------------------ link side: TL + DL per port
  ualink_stack #(.NUM_PORTS(NP), .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q), .TL_REQ_DATA(TL_REQ_DATA),
                 .TL_RSP_DATA(TL_RSP_DATA), .TL_ROW_BITS(TL_ROW_BITS), .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V),
                 .DL_ACK_TIMEOUT(DL_ACK_TIMEOUT), .DL_REPLAY_LIMIT(DL_REPLAY_LIMIT),
                 .DL_FAULT_DELAY(DL_FAULT_DELAY), .DL_LF_HOLD(DL_LF_HOLD), .DL_RESIL(DL_RESIL),
                 .DL_LW_REQ(1'b1), .DL_UERR_HOLD(DL_UERR_HOLD), .TL_AUTH(SEC)) u_stack (
      .clk, .rst_n,
      .tx_req_valid(s_req_v), .tx_req_ready(s_req_r), .tx_req(s_req),
      .tx_orig_valid(s_orig_v), .tx_orig_ready(s_orig_r), .tx_orig(s_orig),
      .tx_rd_valid(s_rd_v), .tx_rd_ready(s_rd_r), .tx_rd(s_rd),
      .tx_wr_valid(s_wr_v), .tx_wr_ready(s_wr_r), .tx_wr(s_wr),
      .rx_req_valid(k_req_v), .rx_req_ready(k_req_r), .rx_req(k_req),
      .rx_orig_valid(k_orig_v), .rx_orig_ready(k_orig_r), .rx_orig(k_orig),
      .rx_rd_valid(k_rd_v), .rx_rd_ready(k_rd_r), .rx_rd(k_rd),
      .rx_wr_valid(k_wr_v), .rx_wr_ready(k_wr_r), .rx_wr(k_wr),
      .tx_dp_active, .tx_dp_command, .tx_dp_uerr, .tx_dp_valid, .tx_dp_flit_start, .tx_dp_port_id, .tx_dp_data,
      .tx_pd_ready, .tx_pd_port_id, .tx_pd_flit_start, .tx_pd_group_start,
      .rx_pd_valid, .rx_pd_port_id, .rx_pd_flit_start, .rx_pd_data, .rx_pd_data_err, .rx_pd_link_event,
      .dl_fw_enable, .cfg_dev_id, .cfg_port_base(12'd0),
      .link_up, .link_state, .dl_ev, .tl_err, .tl_peer_init_done,
      .dl_err_inject, .lw_req, .lw_tgt, .lw_prio, .lw_lock_clr, .cfg_recover_en, .lw_busy, .lw_lock, .lw_nack,
      .lw_cur, .dl_sub_state, .dl_res_err, .pl_off
  );

  // ------------------------------------------------------------------ status, RAS
  logic [7:0] upli_err_n;
  assign upli_err_n = upli_err | {1'b0, out_err, tdm_err, in_err[3] | in_err[2], in_err[1] | in_err[0]};
  always_ff @(posedge clk) begin
    if (!rst_n) upli_err <= '0;
    else upli_err <= upli_err_n;
  end

  // UPLI Control Errors for RAS: every violation in its cycle (the sticky upli_err bits show only the first
  // of a kind), so Drop Mode starts before the bad beat reaches the TL
  logic upli_err_ev;
  assign upli_err_ev = (|in_err_ev) || (|tdm_err_ev) || (|out_err_ev);

  // A TL Rx error is fatal and stops that tl_rx until reset (CS 5.3). It is a level, so firmware cannot leave
  // Drop Mode with ras_clr while a receiver is stopped: requests would wait forever for their responses.
  logic tl_rx_err;
  assign tl_rx_err = |tl_err;

  logic [5:0] drop_beats;
  always_comb begin
    drop_beats = '0;
    for (int p = 0; p < NP; p++) begin
      drop_beats = drop_beats + 6'(drop[p] && up_req_v[p]) + 6'(drop_orig[p] && up_orig_v[p])
                 + 6'(drop_rd[p] && up_rd_v[p]) + 6'(drop[p] && up_wr_v[p])
                 + 6'(drop[p] && rx_req_v[p]) + 6'(drop[p] && rx_orig_v[p])
                 + 6'(drop[p] && rx_rd_v[p]) + 6'(drop[p] && rx_wr_v[p]);
    end
  end

  ualink_ras #(.NUM_PORTS(NP)) u_ras (
      .clk, .rst_n, .ctl(ras_ctl), .link_up, .int_ctl_err(upli_err_ev || tl_rx_err), .drop_beats,
      .drop, .iso_valid(iso_v), .iso_ready(iso_r), .iso_wr, .stat(ras_stat)
  );

endmodule
