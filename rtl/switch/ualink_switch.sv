// UALink switch (CS chapter 9): NUM_STATIONS stations of NUM_PORTS ports (bifurcation, 9.2), each port
// a full TL + DL (ualink_stack), and a switch core that relays Requests and Responses between ports.
//
// Switch core (the vendor interface of 9.1 is the TL's valid/ready channels; UPLI rules kept: a write's
// data beats follow its Req contiguously, a multi-beat read response's beats stay contiguous, PortID is regenerated
// per port):
//   ingress p  Req + OrigData form one packet (header, then num_beats+1 data beats for data commands);
//              each RdRsp beat and each WrRsp is routed on its own. The Destination Accelerator ID looks
//              up port p's Route Table (9.7): denied items are dropped silently and counted (9.7).
//   core       three independent crossbars: requests, read responses, write responses, so Requests never
//              block Responses (9.4). Round robin per egress (9.5); order kept per port pair (9.6).
//   egress q   PortID = q's port number; header to the TL's Req queue, data beats to its OrigData queue.
//   INC        Collective Primitive Requests (ReadReduce, Write[Full]Multicast, AtomicNRMulticast) and
//              Responses with RspTypeInfo = COLLECTIVE go to the Primitives INC engine (sw_inc, chapter
//              6) instead of the Route Table; it is crossbar port N on all three crossbars.
//   Block      Block Collective Requests (BlockCollAllocate / Deallocate / Invoke) and Responses with
//              RspTypeInfo = BLOCK go to the Block Collectives engine (sw_bc, 6.3): crossbar port N+1.
// Port g = station * NUM_PORTS + port.
module ualink_switch
  import ualink_pkg::*;
#(
    parameter int NUM_STATIONS    = 4,
    parameter int NUM_PORTS       = 1,
    parameter int RT_ENTRIES      = 64,
    parameter int TL_REQ_Q        = 8,
    parameter int TL_RSP_Q        = 8,
    parameter int TL_REQ_DATA     = 16,
    parameter int TL_RSP_DATA     = 16,
    parameter int TL_ROW_BITS     = 4,
    parameter bit TL_AUTH         = 1'b0,
    parameter bit SEC             = 1'b0,
    parameter int DL_REPLAY       = 16,
    parameter int DL_R2V          = 3,
    parameter int DL_ACK_TIMEOUT  = 4096,
    parameter int DL_REPLAY_LIMIT = 50,
    parameter int DL_FAULT_DELAY  = 400,
    parameter int DL_LF_HOLD      = 300,
    parameter int INC_GROUPS      = 16,       // Group Table entries per port
    parameter int INC_SLOTS       = 2,        // Collectives in flight
    parameter int INC_LANES       = 4,        // reduction lanes
    parameter int BC_CBQ          = 8,        // Block Collectives: Control Block Queue entries per port
    parameter int BC_LANES        = 4,        // ... reduction lanes
    localparam int N              = NUM_STATIONS * NUM_PORTS,
    localparam int GW             = (N > 1) ? $clog2(N) : 1
) (
    input  logic                                   clk,
    input  logic                                   rst_n,
    // ---------------- DL-PL interfaces, one per station (DL App. B)
    output logic [NUM_STATIONS-1:0]                tx_dp_active,
    output logic [NUM_STATIONS-1:0]                tx_dp_valid,
    output logic [NUM_STATIONS-1:0]                tx_dp_flit_start,
    output logic [NUM_STATIONS-1:0][1:0]           tx_dp_port_id,
    output logic [NUM_STATIONS-1:0][511:0]         tx_dp_data,
    input  logic [NUM_STATIONS-1:0]                tx_pd_ready,
    input  logic [NUM_STATIONS-1:0][1:0]           tx_pd_port_id,
    input  logic [NUM_STATIONS-1:0]                tx_pd_flit_start,
    input  logic [NUM_STATIONS-1:0]                tx_pd_group_start,
    input  logic [NUM_STATIONS-1:0]                rx_pd_valid,
    input  logic [NUM_STATIONS-1:0][1:0]           rx_pd_port_id,
    input  logic [NUM_STATIONS-1:0]                rx_pd_flit_start,
    input  logic [NUM_STATIONS-1:0][511:0]         rx_pd_data,
    input  logic [NUM_STATIONS-1:0]                rx_pd_data_err,
    input  logic [NUM_STATIONS-1:0][3:0]           rx_pd_link_event,
    // ---------------- configuration (9.8)
    input  logic [9:0]                             cfg_dev_id,
    input  logic                                   cfg_rt_we,        // Route Table write
    input  logic [GW-1:0]                          cfg_rt_port,      //   of this port
    input  logic [9:0]                             cfg_rt_idx,       //   entry = Destination Accelerator ID
    input  logic                                   cfg_rt_allow,
    input  logic [7:0]                             cfg_rt_station,
    input  logic [1:0]                             cfg_rt_egress_port,
    input  logic                                   cfg_gt_we,        // INC Group Table write (6.2.1)
    input  logic [GW-1:0]                          cfg_gt_port,
    input  logic [9:0]                             cfg_gt_idx,       //   entry = GroupID
    input  logic                                   cfg_gt_valid,
    input  logic [N-1:0]                           cfg_gt_mask,      //   bit j = Accelerator ID j
    input  logic                                   cfg_acc_we,       // Accelerator ID register of a port
    input  logic [GW-1:0]                          cfg_acc_port,
    input  logic [9:0]                             cfg_acc_id,
    output logic [15:0]                            inc_coll_cnt,     // Collectives completed
    output logic [15:0]                            inc_abort_cnt,    // ... answered TARGET ABORT by the switch
    output logic [15:0]                            inc_stray_cnt,    // Collective Responses matching nothing
    input  logic [32:0]                            cfg_bc_amask,     // Block Collective Address Mask (6.3.6)
    output logic [15:0]                            bc_coll_cnt,      // Block Collectives completed
    output logic [15:0]                            bc_fail_cnt,      // ... refused, failed or terminated
    output logic [15:0]                            bc_stray_cnt,     // Block Responses matching nothing
    // ---------------- management, per port
    input  logic [N-1:0]                           dl_fw_enable,
    output logic [N-1:0]                           link_up,
    output logic [N-1:0][1:0]                      link_state,
    output logic [N-1:0][7:0]                      dl_ev,
    output logic [N-1:0][9:0]                      tl_err,
    output logic [N-1:0]                           tl_peer_init_done,
    output logic [N-1:0][15:0]                     drop_req_cnt,     // Requests denied routing (saturating)
    output logic [N-1:0][15:0]                     drop_rsp_cnt,     // Responses denied routing
    output logic [N-1:0][9:0]                      drop_last_id,     // Destination Accelerator ID of the last
    // ---------------- INC security (CS 8.6, SEC = 1): one configuration per port, so ports of different Virtual
    // Pods hold different INC master keys. acc_id = Switch ID, inc_id / inc_port_base = the accelerator and
    // its port on this link; the peer resources are not used (no end-to-end keys in a switch)
    input  sec_cfg_pkg::sec_cfg_t  [N-1:0]            sec_cfg,
    output sec_cfg_pkg::sec_stat_t [NUM_STATIONS-1:0] sec_stat
);
  localparam int NS = NUM_STATIONS;
  localparam int NP = NUM_PORTS;
  localparam int RQW = $bits(upli_req_t);
  localparam int ODW = $bits(upli_origdata_t);
  localparam int PW  = (RQW > ODW) ? RQW : ODW;
  localparam int IW  = PW + 1;           // request-path item: {is_data, header or data beat}
  localparam int XN  = N + 2;            // crossbar ports: N switch ports, the INC and Block engines
  localparam int XW  = $clog2(XN);
  localparam int QW  = GW + IW;          // crossbar items carry their ingress port (for the INC engine)
  localparam int RDW = $bits(upli_rdrsp_t);
  localparam int WRW = $bits(upli_wrrsp_t);
  localparam int RW  = GW + 1 + RDW;            // {source port, from an INC engine, beat}
  localparam int WW  = GW + 1 + WRW;

  // ------------------------------------------------------------------ stations & CS 8.6 UALinkSec
  logic           [N-1:0] eg_req_v, eg_req_r, eg_orig_v, eg_orig_r, eg_rd_v, eg_rd_r, eg_wr_v, eg_wr_r;
  upli_req_t      [N-1:0] eg_req;
  upli_origdata_t [N-1:0] eg_orig;
  upli_rdrsp_t    [N-1:0] eg_rd;
  upli_wrrsp_t    [N-1:0] eg_wr;
  logic           [N-1:0] in_req_v, in_req_r, in_orig_v, in_orig_r, in_rd_v, in_rd_r, in_wr_v, in_wr_r;
  upli_req_t      [N-1:0] in_req;
  upli_origdata_t [N-1:0] in_orig;
  upli_rdrsp_t    [N-1:0] in_rd;
  upli_wrrsp_t    [N-1:0] in_wr;

  logic           [N-1:0] st_tx_req_v, st_tx_req_r, st_tx_orig_v, st_tx_orig_r;
  logic           [N-1:0] st_tx_rd_v, st_tx_rd_r, st_tx_wr_v, st_tx_wr_r;
  upli_req_t      [N-1:0] st_tx_req;
  upli_origdata_t [N-1:0] st_tx_orig;
  upli_rdrsp_t    [N-1:0] st_tx_rd;
  upli_wrrsp_t    [N-1:0] st_tx_wr;
  logic           [N-1:0] st_rx_req_v, st_rx_req_r, st_rx_orig_v, st_rx_orig_r;
  logic           [N-1:0] st_rx_rd_v, st_rx_rd_r, st_rx_wr_v, st_rx_wr_r;
  upli_req_t      [N-1:0] st_rx_req;
  upli_origdata_t [N-1:0] st_rx_orig;
  upli_rdrsp_t    [N-1:0] st_rx_rd;
  upli_wrrsp_t    [N-1:0] st_rx_wr;

  logic           [N-1:0] eg_rd_inc, eg_wr_inc;      // the Response is an INC engine's
  logic unused_sec;                                  // SEC = 0; with SEC = 1 the peer resources' fields
  assign unused_sec = ^{sec_cfg, eg_rd_inc, eg_wr_inc};

  for (genvar s = 0; s < NS; s++) begin : g_st
    logic [NP-1:0]            sec_ready, sec_swap_act, sec_swap_to;
    logic [NP-1:0][15:0]      sec_rolls, sec_swaps, sec_afail;
    logic [NP-1:0]            sec_failed;

    always_comb begin
      sec_stat[s] = '0;
      for (int p = 0; p < NP; p++) begin
        sec_stat[s].swap_timeout[p] = sec_swap_to[p];
        sec_stat[s].swap_active[p]  = sec_swap_act[p];
        sec_stat[s].ready[p]        = sec_ready[p];
        sec_stat[s].inc_failed[p]   = sec_failed[p];
        sec_stat[s].rolls[p]        = sec_rolls[p];
        sec_stat[s].swaps[p]        = sec_swaps[p];
        sec_stat[s].auth_fail[p]    = sec_afail[p];
      end
    end

    for (genvar p = 0; p < NP; p++) begin : g_sec
      localparam int G = s * NP + p;
      if (SEC) begin : g_on
        // While the port's link is down nothing enters its sec_port, so that one without keys never blocks the
        // crossbars, and firmware can reset it (en = 0) without cutting a transaction (sec_notes S17)
        logic       s_req_v, s_req_r, s_orig_v, s_orig_r, s_rd_v, s_rd_r, s_wr_v, s_wr_r;
        logic [2:0] nb;
        assign nb = req_cmd_data_kind(eg_req[G].cmd) inside {REQ_DATA_WRITE, REQ_DATA_ATOMIC}
                  ? {1'b0, eg_req[G].num_beats} + 3'd1 : 3'd0;
        /* verilator lint_off PINCONNECTEMPTY */
        upli_drop_gate u_gate (
            .clk, .rst_n, .close(!link_up[G]), .kill(1'b0),
            .in_req_v(eg_req_v[G]), .in_req_r(eg_req_r[G]), .in_req_nb(nb),
            .in_orig_v(eg_orig_v[G]), .in_orig_r(eg_orig_r[G]),
            .in_rd_v(eg_rd_v[G]), .in_rd_r(eg_rd_r[G]), .in_rd_nb(eg_rd[G].num_beats),
            .in_wr_v(eg_wr_v[G]), .in_wr_r(eg_wr_r[G]),
            .out_req_v(s_req_v), .out_req_r(s_req_r), .out_orig_v(s_orig_v), .out_orig_r(s_orig_r),
            .out_rd_v(s_rd_v), .out_rd_r(s_rd_r), .out_wr_v(s_wr_v), .out_wr_r(s_wr_r), .dropped()
        );
        /* verilator lint_on PINCONNECTEMPTY */
        // port number = the port's number in the switch (8.6.1.2)
        /* verilator lint_off PINCONNECTEMPTY */
        sec_port #(.NPEER(1), .IS_SWITCH(1'b1)) u_sec (
            .clk, .rst_n,
            .en(sec_cfg[G].en), .cfg_enc(sec_cfg[G].enc), .cfg_auth(sec_cfg[G].auth), .cfg_pcrc(sec_cfg[G].pcrc),
            .cfg_threshold(sec_cfg[G].threshold), .cfg_acc_id(sec_cfg[G].acc_id), .cfg_port_num(10'(G)),
            .cfg_peer_en(1'b0), .cfg_peer_id('0), .cfg_peer_port('0), .cfg_master('0),
            .cfg_inc_en(sec_cfg[G].inc_en), .cfg_inc_id(sec_cfg[G].inc_id),
            .cfg_inc_port(sec_cfg[G].inc_port_base), .cfg_inc_master(sec_cfg[G].inc_master),
            .start(sec_cfg[G].start), .swap_req(sec_cfg[G].swap),
            .cfg_swap_delay(sec_cfg[G].swap_delay), .cfg_swap_timeout(sec_cfg[G].swap_timeout),
            .ready(sec_ready[p]), .st_rolls(sec_rolls[p]), .st_swaps(sec_swaps[p]), .st_auth_fail(sec_afail[p]),
            .st_failed(), .st_inc_failed(sec_failed[p]), .st_err(),
            .st_swap_active(sec_swap_act[p]), .st_swap_timeout(sec_swap_to[p]),
            .a_req_v(s_req_v), .a_req_r(s_req_r), .a_req(eg_req[G]),
            .a_orig_v(s_orig_v), .a_orig_r(s_orig_r), .a_orig(eg_orig[G]),
            .a_rd_v(s_rd_v), .a_rd_r(s_rd_r), .a_rd(eg_rd[G]),
            .a_wr_v(s_wr_v), .a_wr_r(s_wr_r), .a_wr(eg_wr[G]),
            .a_rd_inc(eg_rd_inc[G]), .a_wr_inc(eg_wr_inc[G]),
            .t_req_v(st_tx_req_v[G]), .t_req_r(st_tx_req_r[G]), .t_req(st_tx_req[G]),
            .t_orig_v(st_tx_orig_v[G]), .t_orig_r(st_tx_orig_r[G]), .t_orig(st_tx_orig[G]),
            .t_rd_v(st_tx_rd_v[G]), .t_rd_r(st_tx_rd_r[G]), .t_rd(st_tx_rd[G]),
            .t_wr_v(st_tx_wr_v[G]), .t_wr_r(st_tx_wr_r[G]), .t_wr(st_tx_wr[G]),
            .r_req_v(st_rx_req_v[G]), .r_req_r(st_rx_req_r[G]), .r_req(st_rx_req[G]),
            .r_orig_v(st_rx_orig_v[G]), .r_orig_r(st_rx_orig_r[G]), .r_orig(st_rx_orig[G]),
            .r_rd_v(st_rx_rd_v[G]), .r_rd_r(st_rx_rd_r[G]), .r_rd(st_rx_rd[G]),
            .r_wr_v(st_rx_wr_v[G]), .r_wr_r(st_rx_wr_r[G]), .r_wr(st_rx_wr[G]),
            .d_req_v(in_req_v[G]), .d_req_r(in_req_r[G]), .d_req(in_req[G]),
            .d_orig_v(in_orig_v[G]), .d_orig_r(in_orig_r[G]), .d_orig(in_orig[G]),
            .d_rd_v(in_rd_v[G]), .d_rd_r(in_rd_r[G]), .d_rd(in_rd[G]),
            .d_wr_v(in_wr_v[G]), .d_wr_r(in_wr_r[G]), .d_wr(in_wr[G])
        );
        /* verilator lint_on PINCONNECTEMPTY */
      end else begin : g_off
        assign sec_swap_to[p]  = 1'b0;
        assign sec_swap_act[p] = 1'b0;
        assign sec_ready[p]    = 1'b1;
        assign sec_rolls[p]    = '0;
        assign sec_swaps[p]    = '0;
        assign sec_afail[p]    = '0;
        assign sec_failed[p]   = '0;
        assign st_tx_req_v[G]  = eg_req_v[G];
        assign st_tx_req[G]    = eg_req[G];
        assign eg_req_r[G]     = st_tx_req_r[G];
        assign st_tx_orig_v[G] = eg_orig_v[G];
        assign st_tx_orig[G]   = eg_orig[G];
        assign eg_orig_r[G]    = st_tx_orig_r[G];
        assign st_tx_rd_v[G]   = eg_rd_v[G];
        assign st_tx_rd[G]     = eg_rd[G];
        assign eg_rd_r[G]      = st_tx_rd_r[G];
        assign st_tx_wr_v[G]   = eg_wr_v[G];
        assign st_tx_wr[G]     = eg_wr[G];
        assign eg_wr_r[G]      = st_tx_wr_r[G];
        assign in_req_v[G]     = st_rx_req_v[G];
        assign in_req[G]       = st_rx_req[G];
        assign st_rx_req_r[G]  = in_req_r[G];
        assign in_orig_v[G]    = st_rx_orig_v[G];
        assign in_orig[G]      = st_rx_orig[G];
        assign st_rx_orig_r[G] = in_orig_r[G];
        assign in_rd_v[G]      = st_rx_rd_v[G];
        assign in_rd[G]        = st_rx_rd[G];
        assign st_rx_rd_r[G]   = in_rd_r[G];
        assign in_wr_v[G]      = st_rx_wr_v[G];
        assign in_wr[G]        = st_rx_wr[G];
        assign st_rx_wr_r[G]   = in_wr_r[G];
      end
    end

    /* verilator lint_off PINCONNECTEMPTY */
    ualink_stack #(.NUM_PORTS(NP), .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q), .TL_REQ_DATA(TL_REQ_DATA),
                   .TL_RSP_DATA(TL_RSP_DATA), .TL_ROW_BITS(TL_ROW_BITS), .TL_AUTH(TL_AUTH || SEC), .IS_SWITCH(1'b1),
                   .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V),
                   .DL_ACK_TIMEOUT(DL_ACK_TIMEOUT), .DL_REPLAY_LIMIT(DL_REPLAY_LIMIT),
                   .DL_FAULT_DELAY(DL_FAULT_DELAY), .DL_LF_HOLD(DL_LF_HOLD), .DL_LW_REQ(1'b0)) u_stack (
        .clk, .rst_n,
        .tx_req_valid(st_tx_req_v[s*NP+:NP]), .tx_req_ready(st_tx_req_r[s*NP+:NP]), .tx_req(st_tx_req[s*NP+:NP]),
        .tx_orig_valid(st_tx_orig_v[s*NP+:NP]), .tx_orig_ready(st_tx_orig_r[s*NP+:NP]), .tx_orig(st_tx_orig[s*NP+:NP]),
        .tx_rd_valid(st_tx_rd_v[s*NP+:NP]), .tx_rd_ready(st_tx_rd_r[s*NP+:NP]), .tx_rd(st_tx_rd[s*NP+:NP]),
        .tx_wr_valid(st_tx_wr_v[s*NP+:NP]), .tx_wr_ready(st_tx_wr_r[s*NP+:NP]), .tx_wr(st_tx_wr[s*NP+:NP]),
        .rx_req_valid(st_rx_req_v[s*NP+:NP]), .rx_req_ready(st_rx_req_r[s*NP+:NP]), .rx_req(st_rx_req[s*NP+:NP]),
        .rx_orig_valid(st_rx_orig_v[s*NP+:NP]), .rx_orig_ready(st_rx_orig_r[s*NP+:NP]), .rx_orig(st_rx_orig[s*NP+:NP]),
        .rx_rd_valid(st_rx_rd_v[s*NP+:NP]), .rx_rd_ready(st_rx_rd_r[s*NP+:NP]), .rx_rd(st_rx_rd[s*NP+:NP]),
        .rx_wr_valid(st_rx_wr_v[s*NP+:NP]), .rx_wr_ready(st_rx_wr_r[s*NP+:NP]), .rx_wr(st_rx_wr[s*NP+:NP]),
        .tx_dp_active(tx_dp_active[s]), .tx_dp_command(), .tx_dp_uerr(), .tx_dp_valid(tx_dp_valid[s]),
        .tx_dp_flit_start(tx_dp_flit_start[s]),
        .tx_dp_port_id(tx_dp_port_id[s]), .tx_dp_data(tx_dp_data[s]),
        .tx_pd_ready(tx_pd_ready[s]), .tx_pd_port_id(tx_pd_port_id[s]), .tx_pd_flit_start(tx_pd_flit_start[s]),
        .tx_pd_group_start(tx_pd_group_start[s]),
        .rx_pd_valid(rx_pd_valid[s]), .rx_pd_port_id(rx_pd_port_id[s]), .rx_pd_flit_start(rx_pd_flit_start[s]),
        .rx_pd_data(rx_pd_data[s]), .rx_pd_data_err(rx_pd_data_err[s]), .rx_pd_link_event(rx_pd_link_event[s]),
        .dl_fw_enable(dl_fw_enable[s*NP+:NP]), .cfg_dev_id, .cfg_port_base(12'(s * NP)),
        .link_up(link_up[s*NP+:NP]), .link_state(link_state[s*NP+:NP]), .dl_ev(dl_ev[s*NP+:NP]),
        .tl_err(tl_err[s*NP+:NP]), .tl_peer_init_done(tl_peer_init_done[s*NP+:NP]),
        .dl_err_inject('0), .lw_req('0), .lw_tgt('0), .lw_prio('0), .lw_lock_clr('0), .cfg_recover_en(1'b1),
        .lw_busy(), .lw_lock(), .lw_nack(), .lw_cur(), .dl_sub_state(), .dl_res_err(), .pl_off()
    );
    /* verilator lint_on PINCONNECTEMPTY */
  end

  // ------------------------------------------------------------------ ingress: route lookup, packets, drops
  logic [XN-1:0]          xq_v, xq_r, xq_last, xr_v, xr_r, xr_last, xw_v, xw_r, xw_last;
  logic [XN-1:0][QW-1:0]  xq_d;
  logic [XN-1:0][RW-1:0]  xr_d;
  logic [XN-1:0][WW-1:0]  xw_d;
  logic [XN-1:0][XW-1:0]  xq_dst, xr_dst, xw_dst;
  logic [9:0]             inc_rt_idx;
  logic [N-1:0]           inc_rt_allow;
  logic [N-1:0][GW-1:0]   inc_rt_egress;
  logic [9:0]             bc_rt_idx;
  logic [N-1:0]           bc_rt_allow;
  logic [N-1:0][GW-1:0]   bc_rt_egress;

  for (genvar g = 0; g < N; g++) begin : g_in
    logic [4:0]          rt_allow;
    logic [4:0][GW-1:0]  rt_egress;
    sw_route_table #(.ENTRIES(RT_ENTRIES), .NS(NS), .NP(NP), .NL(5)) u_rt (
        .clk, .rst_n,
        .we(cfg_rt_we && cfg_rt_port == GW'(g)), .widx(cfg_rt_idx), .wallow(cfg_rt_allow),
        .wstation(cfg_rt_station), .wport(cfg_rt_egress_port),
        .ridx({bc_rt_idx, inc_rt_idx, in_wr[g].dst_phys_acc_id, in_rd[g].dst_phys_acc_id, in_req[g].dst_phys_acc_id}),
        .rallow(rt_allow), .regress(rt_egress)
    );
    assign inc_rt_allow[g]  = rt_allow[3];
    assign inc_rt_egress[g] = rt_egress[3];
    assign bc_rt_allow[g]   = rt_allow[4];
    assign bc_rt_egress[g]  = rt_egress[4];

    // request packets: the header, then the command's data beats from the OrigData queue
    logic          busy_q, drop_q;
    logic [2:0]    rem_q;
    logic [XW-1:0] dst_q;
    logic [2:0]    nb;
    logic          q_valid, q_drop, q_pop, q_inc, q_bc;
    logic [XW-1:0] q_dst;
    req_data_e     kind;
    assign kind    = req_cmd_data_kind(in_req[g].cmd);
    assign q_inc   = in_req[g].cmd == REQ_CMD_READ_REDUCE || in_req[g].cmd == REQ_CMD_WRITE_MULTICAST ||
                     in_req[g].cmd == REQ_CMD_WRITE_FULL_MULTICAST || in_req[g].cmd == REQ_CMD_ATOMIC_NR_MULTICAST;
    assign q_bc    = in_req[g].cmd == REQ_CMD_BLOCK_COLL_INVOKE || in_req[g].cmd == REQ_CMD_BLOCK_COLL_ALLOCATE ||
                     in_req[g].cmd == REQ_CMD_BLOCK_COLL_DEALLOCATE;
    assign q_dst   = q_inc ? XW'(N) : q_bc ? XW'(N + 1) : XW'(rt_egress[0]);
    assign nb      = (kind == REQ_DATA_WRITE || kind == REQ_DATA_ATOMIC) ? {1'b0, in_req[g].num_beats} + 3'd1
                                                                         : 3'd0;
    assign q_valid = busy_q ? in_orig_v[g] : in_req_v[g];
    // CS 3.1.3 / 9.7: drop denied routes and traffic targeting a Link-Down egress port (Switch TL Drop Mode)
    assign q_drop  = busy_q ? drop_q : !q_inc && !q_bc && (!rt_allow[0] || !link_up[rt_egress[0]]);
    assign xq_v[g]    = q_valid && !q_drop;
    assign xq_dst[g]  = busy_q ? dst_q : q_dst;
    assign xq_last[g] = busy_q ? (rem_q == 3'd1) : (nb == 3'd0);
    assign xq_d[g]    = busy_q ? {GW'(g), 1'b1, PW'(in_orig[g])} : {GW'(g), 1'b0, PW'(in_req[g])};
    assign q_pop      = q_valid && (q_drop || xq_r[g]);
    assign in_req_r[g]  = !busy_q && q_pop;
    assign in_orig_r[g] = busy_q && q_pop;

    always_ff @(posedge clk) begin
      if (!rst_n) begin
        busy_q <= 1'b0;
        drop_q <= 1'b0;
        rem_q  <= '0;
        dst_q  <= '0;
      end else if (q_pop) begin
        if (!busy_q) begin
          busy_q <= (nb != 3'd0);
          rem_q  <= nb;
          drop_q <= q_drop;
          dst_q  <= q_dst;
        end else begin
          rem_q <= rem_q - 3'd1;
          if (rem_q == 3'd1) busy_q <= 1'b0;
        end
      end
    end

    // responses: every beat routes on its own Destination Accelerator ID; Collective and Block ones to
    // their engines
    logic rd_inc, wr_inc, rd_bc, wr_bc, rd_ok, wr_ok;
    assign rd_inc     = in_rd[g].rsp_type == RSP_TYPE_INFO_COLLECTIVE;
    assign wr_inc     = in_wr[g].rsp_type == RSP_TYPE_INFO_COLLECTIVE;
    assign rd_bc      = in_rd[g].rsp_type == RSP_TYPE_INFO_BLOCK;
    assign wr_bc      = in_wr[g].rsp_type == RSP_TYPE_INFO_BLOCK;
    // decided at the first beat of a burst: one that is cut off would keep its egress locked in the crossbar
    logic [1:0] rr_q;                      // beats left of the Read Response burst
    logic       rok_q;
    assign rd_ok      = (rr_q != 2'd0) ? rok_q : rd_inc || rd_bc || (rt_allow[1] && link_up[rt_egress[1]]);
    always_ff @(posedge clk) begin
      if (!rst_n) begin
        rr_q  <= '0;
        rok_q <= 1'b0;
      end else if (in_rd_v[g] && in_rd_r[g]) begin
        rr_q  <= (rr_q == 2'd0) ? in_rd[g].num_beats : rr_q - 2'd1;
        rok_q <= rd_ok;
      end
    end
    assign wr_ok      = wr_inc || wr_bc || (rt_allow[2] && link_up[rt_egress[2]]);
    assign xr_v[g]    = in_rd_v[g] && rd_ok;
    assign xr_dst[g]  = rd_inc ? XW'(N) : rd_bc ? XW'(N + 1) : XW'(rt_egress[1]);
    // single-beat mode (NumBeats 0): every beat is a packet, other Responses may come between them (CS 2.7.8)
    assign xr_last[g] = in_rd[g].last || in_rd[g].num_beats == '0;
    assign xr_d[g]    = {GW'(g), 1'b0, in_rd[g]};
    assign in_rd_r[g] = in_rd_v[g] && (!rd_ok || xr_r[g]);
    assign xw_v[g]    = in_wr_v[g] && wr_ok;
    assign xw_dst[g]  = wr_inc ? XW'(N) : wr_bc ? XW'(N + 1) : XW'(rt_egress[2]);
    assign xw_last[g] = 1'b1;
    assign xw_d[g]    = {GW'(g), 1'b0, in_wr[g]};
    assign in_wr_r[g] = in_wr_v[g] && (!wr_ok || xw_r[g]);

    // drop log (9.7): denied Requests (per header) and Responses (per WrRsp, per last RdRsp beat)
    logic d_req, d_rsp;
    assign d_req = q_pop && !busy_q && q_drop;
    assign d_rsp = (in_rd_v[g] && !rd_ok && in_rd[g].last) || (in_wr_v[g] && !wr_ok);
    always_ff @(posedge clk) begin
      if (!rst_n) begin
        drop_req_cnt[g] <= '0;
        drop_rsp_cnt[g] <= '0;
        drop_last_id[g] <= '0;
      end else begin
        if (d_req && drop_req_cnt[g] != 16'hFFFF) drop_req_cnt[g] <= drop_req_cnt[g] + 16'd1;
        if (d_rsp && drop_rsp_cnt[g] != 16'hFFFF) drop_rsp_cnt[g] <= drop_rsp_cnt[g] + 16'd1;
        if (d_req) drop_last_id[g] <= in_req[g].dst_phys_acc_id;
        else if (d_rsp) drop_last_id[g] <= in_wr_v[g] && !wr_ok ? in_wr[g].dst_phys_acc_id
                                                                : in_rd[g].dst_phys_acc_id;
      end
    end
  end

  // ------------------------------------------------------------------ crossbars (port N: INC, N+1: Block)
  logic [XN-1:0]          oq_v, oq_r, or_v, or_r, ow_v, ow_r;
  logic [XN-1:0][QW-1:0]  oq_d;
  logic [XN-1:0][RW-1:0]  or_d;
  logic [XN-1:0][WW-1:0]  ow_d;

  sw_xbar #(.N(XN), .W(QW)) u_xq (
      .clk, .rst_n, .in_valid(xq_v), .in_ready(xq_r), .in_data(xq_d), .in_dst(xq_dst), .in_last(xq_last),
      .out_valid(oq_v), .out_ready(oq_r), .out_data(oq_d)
  );
  sw_xbar #(.N(XN), .W(RW)) u_xr (
      .clk, .rst_n, .in_valid(xr_v), .in_ready(xr_r), .in_data(xr_d), .in_dst(xr_dst), .in_last(xr_last),
      .out_valid(or_v), .out_ready(or_r), .out_data(or_d)
  );
  sw_xbar #(.N(XN), .W(WW)) u_xw (
      .clk, .rst_n, .in_valid(xw_v), .in_ready(xw_r), .in_data(xw_d), .in_dst(xw_dst), .in_last(xw_last),
      .out_valid(ow_v), .out_ready(ow_r), .out_data(ow_d)
  );

  // ------------------------------------------------------------------ Primitives INC engine
  logic [GW-1:0]  ie_q_dst, ie_rd_dst, ie_wr_dst;
  logic [IW-1:0]  ie_q_d;
  upli_rdrsp_t    ie_rd;
  upli_wrrsp_t    ie_wr;
  sw_inc #(.N(N), .GT_ENTRIES(INC_GROUPS), .SLOTS(INC_SLOTS), .LANES(INC_LANES)) u_inc (
      .clk, .rst_n,
      .cfg_gt_we, .cfg_gt_port, .cfg_gt_idx, .cfg_gt_valid, .cfg_gt_mask, .cfg_acc_we, .cfg_acc_port, .cfg_acc_id,
      .rt_idx(inc_rt_idx), .rt_allow(inc_rt_allow), .rt_egress(inc_rt_egress),
      .rq_in_valid(oq_v[N]), .rq_in_ready(oq_r[N]), .rq_in_data(oq_d[N][IW-1:0]), .rq_in_src(oq_d[N][QW-1:IW]),
      .rq_out_valid(xq_v[N]), .rq_out_ready(xq_r[N]), .rq_out_data(ie_q_d), .rq_out_dst(ie_q_dst),
      .rq_out_last(xq_last[N]),
      .rd_in_valid(or_v[N]), .rd_in_ready(or_r[N]), .rd_in(upli_rdrsp_t'(or_d[N][RDW-1:0])),
      .rd_in_src(or_d[N][RW-1:RW-GW]),
      .wr_in_valid(ow_v[N]), .wr_in_ready(ow_r[N]), .wr_in(upli_wrrsp_t'(ow_d[N][WRW-1:0])),
      .wr_in_src(ow_d[N][WW-1:WW-GW]),
      .rd_out_valid(xr_v[N]), .rd_out_ready(xr_r[N]), .rd_out(ie_rd), .rd_out_dst(ie_rd_dst),
      .wr_out_valid(xw_v[N]), .wr_out_ready(xw_r[N]), .wr_out(ie_wr), .wr_out_dst(ie_wr_dst),
      .coll_cnt(inc_coll_cnt), .abort_cnt(inc_abort_cnt), .stray_cnt(inc_stray_cnt)
  );
  assign xq_d[N]    = {GW'(0), ie_q_d};
  assign xq_dst[N]  = XW'(ie_q_dst);
  assign xr_d[N]    = {GW'(0), 1'b1, ie_rd};
  assign xr_dst[N]  = XW'(ie_rd_dst);
  assign xr_last[N] = ie_rd.last;
  assign xw_d[N]    = {GW'(0), 1'b1, ie_wr};
  assign xw_dst[N]  = XW'(ie_wr_dst);
  assign xw_last[N] = 1'b1;

  // ------------------------------------------------------------------ Block Collectives engine
  logic [GW-1:0]  be_q_dst, be_wr_dst;
  logic [IW-1:0]  be_q_d;
  upli_wrrsp_t    be_wr;
  sw_bc #(.N(N), .GT_ENTRIES(INC_GROUPS), .CBQ(BC_CBQ), .LANES(BC_LANES)) u_bc (
      .clk, .rst_n,
      .cfg_gt_we, .cfg_gt_port, .cfg_gt_idx, .cfg_gt_valid, .cfg_gt_mask, .cfg_acc_we, .cfg_acc_port, .cfg_acc_id,
      .cfg_amask(cfg_bc_amask),
      .rt_idx(bc_rt_idx), .rt_allow(bc_rt_allow), .rt_egress(bc_rt_egress),
      .rq_in_valid(oq_v[N+1]), .rq_in_ready(oq_r[N+1]), .rq_in_data(oq_d[N+1][IW-1:0]),
      .rq_in_src(oq_d[N+1][QW-1:IW]),
      .rq_out_valid(xq_v[N+1]), .rq_out_ready(xq_r[N+1]), .rq_out_data(be_q_d), .rq_out_dst(be_q_dst),
      .rq_out_last(xq_last[N+1]),
      .rd_in_valid(or_v[N+1]), .rd_in_ready(or_r[N+1]), .rd_in(upli_rdrsp_t'(or_d[N+1][RDW-1:0])),
      .rd_in_src(or_d[N+1][RW-1:RW-GW]),
      .wr_in_valid(ow_v[N+1]), .wr_in_ready(ow_r[N+1]), .wr_in(upli_wrrsp_t'(ow_d[N+1][WRW-1:0])),
      .wr_in_src(ow_d[N+1][WW-1:WW-GW]),
      .wr_out_valid(xw_v[N+1]), .wr_out_ready(xw_r[N+1]), .wr_out(be_wr), .wr_out_dst(be_wr_dst),
      .coll_cnt(bc_coll_cnt), .fail_cnt(bc_fail_cnt), .stray_cnt(bc_stray_cnt)
  );
  assign xq_d[N+1]    = {GW'(0), be_q_d};
  assign xq_dst[N+1]  = XW'(be_q_dst);
  assign xr_v[N+1]    = 1'b0;            // the Block engine sends no Read Responses
  assign xr_d[N+1]    = '0;
  assign xr_dst[N+1]  = '0;
  assign xr_last[N+1] = 1'b1;
  assign xw_d[N+1]    = {GW'(0), 1'b1, be_wr};
  assign xw_dst[N+1]  = XW'(be_wr_dst);
  assign xw_last[N+1] = 1'b1;

  // ------------------------------------------------------------------ egress: PortID, header / data split
  for (genvar g = 0; g < N; g++) begin : g_eg
    localparam logic [1:0] PORT = 2'(g % NP);
    logic is_data;
    assign is_data = oq_d[g][IW-1];
    assign eg_rd_inc[g] = or_d[g][RDW];
    assign eg_wr_inc[g] = ow_d[g][WRW];
    always_comb begin
      eg_req[g]          = upli_req_t'(oq_d[g][RQW-1:0]);
      eg_req[g].port_id  = PORT;
      eg_orig[g]         = upli_origdata_t'(oq_d[g][ODW-1:0]);
      eg_orig[g].port_id = PORT;
      eg_rd[g]           = upli_rdrsp_t'(or_d[g][RDW-1:0]);
      eg_rd[g].port_id   = PORT;
      eg_wr[g]           = upli_wrrsp_t'(ow_d[g][WRW-1:0]);
      eg_wr[g].port_id   = PORT;
    end
    // ualink_stack drops these while port g's link is down, so it never blocks the healthy ports (CS 3.1.3)
    assign eg_req_v[g]  = oq_v[g] && !is_data;
    assign eg_orig_v[g] = oq_v[g] && is_data;
    assign oq_r[g]      = is_data ? eg_orig_r[g] : eg_req_r[g];
    assign eg_rd_v[g]   = or_v[g];
    assign or_r[g]      = eg_rd_r[g];
    assign eg_wr_v[g]   = ow_v[g];
    assign ow_r[g]      = eg_wr_r[g];
  end
endmodule
