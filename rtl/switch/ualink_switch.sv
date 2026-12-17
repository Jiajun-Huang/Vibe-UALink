// UALink switch (CS chapter 9): NUM_STATIONS stations of NUM_PORTS ports (bifurcation, 9.2), each port
// a full TL + DL (ualink_stack), and a switch core that relays Requests and Responses between ports.
//
// Switch core (the vendor interface of 9.1 is the TL's valid/ready channels; UPLI rules kept: a write's
// data beats follow its Req contiguously, a read response's beats stay contiguous, PortID is regenerated
// per port):
//   ingress p  Req + OrigData form one packet (header, then num_beats+1 data beats for data commands);
//              each RdRsp beat and each WrRsp is routed on its own. The Destination Accelerator ID looks
//              up port p's Route Table (9.7): denied items are dropped silently and counted (9.7).
//   core       three independent crossbars: requests, read responses, write responses, so Requests never
//              block Responses (9.4). Round robin per egress (9.5); order kept per port pair (9.6).
//   egress q   PortID = q's port number; header to the TL's Req queue, data beats to its OrigData queue.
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
    parameter int DL_REPLAY       = 16,
    parameter int DL_R2V          = 3,
    parameter int DL_ACK_TIMEOUT  = 4096,
    parameter int DL_REPLAY_LIMIT = 50,
    parameter int DL_FAULT_DELAY  = 400,
    parameter int DL_LF_HOLD      = 300,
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
    // ---------------- management, per port
    input  logic [N-1:0]                           dl_fw_enable,
    output logic [N-1:0]                           link_up,
    output logic [N-1:0][1:0]                      link_state,
    output logic [N-1:0][7:0]                      dl_ev,
    output logic [N-1:0][9:0]                      tl_err,
    output logic [N-1:0]                           tl_peer_init_done,
    output logic [N-1:0][15:0]                     drop_req_cnt,     // Requests denied routing (saturating)
    output logic [N-1:0][15:0]                     drop_rsp_cnt,     // Responses denied routing
    output logic [N-1:0][9:0]                      drop_last_id      // Destination Accelerator ID of the last
);
  localparam int NS = NUM_STATIONS;
  localparam int NP = NUM_PORTS;
  localparam int RQW = $bits(upli_req_t);
  localparam int ODW = $bits(upli_origdata_t);
  localparam int PW  = (RQW > ODW) ? RQW : ODW;
  localparam int IW  = PW + 1;           // request-path item: {is_data, header or data beat}

  // ------------------------------------------------------------------ stations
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

  for (genvar s = 0; s < NS; s++) begin : g_st
    ualink_stack #(.NUM_PORTS(NP), .TL_REQ_Q(TL_REQ_Q), .TL_RSP_Q(TL_RSP_Q), .TL_REQ_DATA(TL_REQ_DATA),
                   .TL_RSP_DATA(TL_RSP_DATA), .TL_ROW_BITS(TL_ROW_BITS), .DL_REPLAY(DL_REPLAY), .DL_R2V(DL_R2V),
                   .DL_ACK_TIMEOUT(DL_ACK_TIMEOUT), .DL_REPLAY_LIMIT(DL_REPLAY_LIMIT),
                   .DL_FAULT_DELAY(DL_FAULT_DELAY), .DL_LF_HOLD(DL_LF_HOLD)) u_stack (
        .clk, .rst_n,
        .tx_req_valid(eg_req_v[s*NP+:NP]), .tx_req_ready(eg_req_r[s*NP+:NP]), .tx_req(eg_req[s*NP+:NP]),
        .tx_orig_valid(eg_orig_v[s*NP+:NP]), .tx_orig_ready(eg_orig_r[s*NP+:NP]), .tx_orig(eg_orig[s*NP+:NP]),
        .tx_rd_valid(eg_rd_v[s*NP+:NP]), .tx_rd_ready(eg_rd_r[s*NP+:NP]), .tx_rd(eg_rd[s*NP+:NP]),
        .tx_wr_valid(eg_wr_v[s*NP+:NP]), .tx_wr_ready(eg_wr_r[s*NP+:NP]), .tx_wr(eg_wr[s*NP+:NP]),
        .rx_req_valid(in_req_v[s*NP+:NP]), .rx_req_ready(in_req_r[s*NP+:NP]), .rx_req(in_req[s*NP+:NP]),
        .rx_orig_valid(in_orig_v[s*NP+:NP]), .rx_orig_ready(in_orig_r[s*NP+:NP]), .rx_orig(in_orig[s*NP+:NP]),
        .rx_rd_valid(in_rd_v[s*NP+:NP]), .rx_rd_ready(in_rd_r[s*NP+:NP]), .rx_rd(in_rd[s*NP+:NP]),
        .rx_wr_valid(in_wr_v[s*NP+:NP]), .rx_wr_ready(in_wr_r[s*NP+:NP]), .rx_wr(in_wr[s*NP+:NP]),
        .tx_dp_active(tx_dp_active[s]), .tx_dp_valid(tx_dp_valid[s]), .tx_dp_flit_start(tx_dp_flit_start[s]),
        .tx_dp_port_id(tx_dp_port_id[s]), .tx_dp_data(tx_dp_data[s]),
        .tx_pd_ready(tx_pd_ready[s]), .tx_pd_port_id(tx_pd_port_id[s]), .tx_pd_flit_start(tx_pd_flit_start[s]),
        .tx_pd_group_start(tx_pd_group_start[s]),
        .rx_pd_valid(rx_pd_valid[s]), .rx_pd_port_id(rx_pd_port_id[s]), .rx_pd_flit_start(rx_pd_flit_start[s]),
        .rx_pd_data(rx_pd_data[s]), .rx_pd_data_err(rx_pd_data_err[s]), .rx_pd_link_event(rx_pd_link_event[s]),
        .dl_fw_enable(dl_fw_enable[s*NP+:NP]), .cfg_dev_id, .cfg_port_base(12'(s * NP)),
        .link_up(link_up[s*NP+:NP]), .link_state(link_state[s*NP+:NP]), .dl_ev(dl_ev[s*NP+:NP]),
        .tl_err(tl_err[s*NP+:NP]), .tl_peer_init_done(tl_peer_init_done[s*NP+:NP])
    );
  end

  // ------------------------------------------------------------------ ingress: route lookup, packets, drops
  logic [N-1:0]           xq_v, xq_r, xq_last, xr_v, xr_r, xr_last, xw_v, xw_r, xw_last;
  logic [N-1:0][IW-1:0]   xq_d;
  logic [N-1:0][GW-1:0]   xq_dst, xr_dst, xw_dst;

  for (genvar g = 0; g < N; g++) begin : g_in
    logic [2:0]          rt_allow;
    logic [2:0][GW-1:0]  rt_egress;
    sw_route_table #(.ENTRIES(RT_ENTRIES), .NS(NS), .NP(NP), .NL(3)) u_rt (
        .clk, .rst_n,
        .we(cfg_rt_we && cfg_rt_port == GW'(g)), .widx(cfg_rt_idx), .wallow(cfg_rt_allow),
        .wstation(cfg_rt_station), .wport(cfg_rt_egress_port),
        .ridx({in_wr[g].dst_phys_acc_id, in_rd[g].dst_phys_acc_id, in_req[g].dst_phys_acc_id}),
        .rallow(rt_allow), .regress(rt_egress)
    );

    // request packets: the header, then the command's data beats from the OrigData queue
    logic          busy_q, drop_q;
    logic [2:0]    rem_q;
    logic [GW-1:0] dst_q;
    logic [2:0]    nb;
    logic          q_valid, q_drop, q_pop;
    req_data_e     kind;
    assign kind    = req_cmd_data_kind(in_req[g].cmd);
    assign nb      = (kind == REQ_DATA_WRITE || kind == REQ_DATA_ATOMIC) ? {1'b0, in_req[g].num_beats} + 3'd1
                                                                         : 3'd0;
    assign q_valid = busy_q ? in_orig_v[g] : in_req_v[g];
    assign q_drop  = busy_q ? drop_q : !rt_allow[0];
    assign xq_v[g]    = q_valid && !q_drop;
    assign xq_dst[g]  = busy_q ? dst_q : rt_egress[0];
    assign xq_last[g] = busy_q ? (rem_q == 3'd1) : (nb == 3'd0);
    assign xq_d[g]    = busy_q ? {1'b1, PW'(in_orig[g])} : {1'b0, PW'(in_req[g])};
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
          dst_q  <= rt_egress[0];
        end else begin
          rem_q <= rem_q - 3'd1;
          if (rem_q == 3'd1) busy_q <= 1'b0;
        end
      end
    end

    // responses: every beat routes on its own Destination Accelerator ID
    assign xr_v[g]    = in_rd_v[g] && rt_allow[1];
    assign xr_dst[g]  = rt_egress[1];
    assign xr_last[g] = in_rd[g].last;
    assign in_rd_r[g] = in_rd_v[g] && (!rt_allow[1] || xr_r[g]);
    assign xw_v[g]    = in_wr_v[g] && rt_allow[2];
    assign xw_dst[g]  = rt_egress[2];
    assign xw_last[g] = 1'b1;
    assign in_wr_r[g] = in_wr_v[g] && (!rt_allow[2] || xw_r[g]);

    // drop log (9.7): denied Requests (per header) and Responses (per WrRsp, per last RdRsp beat)
    logic d_req, d_rsp;
    assign d_req = q_pop && !busy_q && q_drop;
    assign d_rsp = (in_rd_v[g] && !rt_allow[1] && in_rd[g].last) || (in_wr_v[g] && !rt_allow[2]);
    always_ff @(posedge clk) begin
      if (!rst_n) begin
        drop_req_cnt[g] <= '0;
        drop_rsp_cnt[g] <= '0;
        drop_last_id[g] <= '0;
      end else begin
        if (d_req && drop_req_cnt[g] != 16'hFFFF) drop_req_cnt[g] <= drop_req_cnt[g] + 16'd1;
        if (in_rd_v[g] && !rt_allow[1] && in_rd[g].last && drop_rsp_cnt[g] != 16'hFFFF ||
            in_wr_v[g] && !rt_allow[2] && drop_rsp_cnt[g] != 16'hFFFF)
          drop_rsp_cnt[g] <= drop_rsp_cnt[g] + 16'd1;
        if (d_req) drop_last_id[g] <= in_req[g].dst_phys_acc_id;
        else if (d_rsp) drop_last_id[g] <= in_wr_v[g] && !rt_allow[2] ? in_wr[g].dst_phys_acc_id
                                                                      : in_rd[g].dst_phys_acc_id;
      end
    end
  end

  // ------------------------------------------------------------------ crossbars
  logic [N-1:0]          oq_v, oq_r, or_v, or_r, ow_v, ow_r;
  logic [N-1:0][IW-1:0]  oq_d;
  upli_rdrsp_t [N-1:0]   or_d;
  upli_wrrsp_t [N-1:0]   ow_d;

  sw_xbar #(.N(N), .W(IW)) u_xq (
      .clk, .rst_n, .in_valid(xq_v), .in_ready(xq_r), .in_data(xq_d), .in_dst(xq_dst), .in_last(xq_last),
      .out_valid(oq_v), .out_ready(oq_r), .out_data(oq_d)
  );
  sw_xbar #(.N(N), .W($bits(upli_rdrsp_t))) u_xr (
      .clk, .rst_n, .in_valid(xr_v), .in_ready(xr_r), .in_data(in_rd), .in_dst(xr_dst), .in_last(xr_last),
      .out_valid(or_v), .out_ready(or_r), .out_data(or_d)
  );
  sw_xbar #(.N(N), .W($bits(upli_wrrsp_t))) u_xw (
      .clk, .rst_n, .in_valid(xw_v), .in_ready(xw_r), .in_data(in_wr), .in_dst(xw_dst), .in_last(xw_last),
      .out_valid(ow_v), .out_ready(ow_r), .out_data(ow_d)
  );

  // ------------------------------------------------------------------ egress: PortID, header / data split
  for (genvar g = 0; g < N; g++) begin : g_eg
    localparam logic [1:0] PORT = 2'(g % NP);
    logic is_data;
    assign is_data = oq_d[g][IW-1];
    always_comb begin
      eg_req[g]          = upli_req_t'(oq_d[g][RQW-1:0]);
      eg_req[g].port_id  = PORT;
      eg_orig[g]         = upli_origdata_t'(oq_d[g][ODW-1:0]);
      eg_orig[g].port_id = PORT;
      eg_rd[g]           = or_d[g];
      eg_rd[g].port_id   = PORT;
      eg_wr[g]           = ow_d[g];
      eg_wr[g].port_id   = PORT;
    end
    assign eg_req_v[g]  = oq_v[g] && !is_data;
    assign eg_orig_v[g] = oq_v[g] && is_data;
    assign oq_r[g]      = is_data ? eg_orig_r[g] : eg_req_r[g];
    assign eg_rd_v[g]   = or_v[g];
    assign or_r[g]      = eg_rd_r[g];
    assign eg_wr_v[g]   = ow_v[g];
    assign ow_r[g]      = eg_wr_r[g];
  end
endmodule
