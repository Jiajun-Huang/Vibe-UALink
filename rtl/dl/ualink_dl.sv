// UALink Data Link, one port (DL spec chapter 2): TL flit stream <-> DL flits on the DL-PL interface.
//
// The DL-PL side is one port's view of the App. B TDM interface: *_slot marks this port's TDM cycle
// (tx_pd_port_id / rx_pd_port_id == this port); ualink_station muxes the ports. tx_dp_* follow
// tx_pd_ready by R2V cycles. Building blocks: dl_pack -> dl_tx (with dl_llr) on transmit,
// dl_rx -> dl_llr -> dl_unpack on receive, dl_msg for DL messages, dl_link for the link state.
module ualink_dl
  import ualink_pkg::*;
#(
    parameter int REPLAY       = 16,      // replay buffer, DL flits (power of 2)
    parameter int R2V          = 3,       // tx_pd_ready -> tx_dp_valid, cycles (>= 1)
    parameter int ACK_TIMEOUT  = 4096,    // flit times
    parameter int REPLAY_LIMIT = 50,
    parameter int FAULT_DELAY  = 64,      // cycles
    parameter int FLIT_TIME    = 10,      // cycles per flit time = 10 x NUM_PORTS
    parameter int LF_HOLD      = 300,     // cycles: "10 us since local fault" (DL 2.7.1.4)
    parameter int TLQ          = 4
) (
    input  logic          clk,
    input  logic          rst_n,
    // TL side
    input  logic          tl_tx_valid,
    output logic          tl_tx_ready,
    input  logic [511:0]  tl_tx_flit,
    input  logic [1:0]    tl_tx_m,
    output logic          tl_rx_valid,
    output logic [511:0]  tl_rx_flit,
    output logic [1:0]    tl_rx_m,
    // DL-PL transmit (App. B.1)
    input  logic          tx_slot,
    input  logic          tx_pd_ready,
    input  logic          tx_pd_flit_start,
    input  logic          tx_pd_group_start,
    output logic          tx_dp_active,
    output logic          tx_dp_valid,
    output logic          tx_dp_flit_start,
    output logic [511:0]  tx_dp_data,
    // DL-PL receive (App. B.4)
    input  logic          rx_slot,
    input  logic          rx_pd_valid,
    input  logic          rx_pd_flit_start,
    input  logic [511:0]  rx_pd_data,
    input  logic          rx_pd_data_err,
    input  logic [3:0]    rx_pd_link_event,
    // control and status
    input  logic          fw_enable,
    input  logic [9:0]    cfg_dev_id,
    input  logic [11:0]   cfg_port,
    input  logic [15:0]   cfg_rate,
    input  logic          req_basic,
    input  logic [1:0]    req_type,
    output logic          req_busy,
    output logic [1:0]    link_state,
    output logic          link_up,       // DL Up and channel 0 online
    output logic [15:0]   peer_rate,
    output logic [9:0]    peer_dev_id,
    output logic [11:0]   peer_port,
    output logic [2:0]    peer_valid,
    output logic [7:0]    ev                 // one-cycle event pulses, see below
);
  localparam int AW = $clog2(REPLAY);

  logic flush, up_start, timed_out, rs_fault;
  logic [1:0] state;
  logic tl_tx_open, tl_rx_open;

  // ------------------------------------------------------------------ transmit
  logic                   pk_valid, pk_take, carry, pk_msg_v, pk_msg_pop;
  logic [4:0][31:0][31:0] pk_sec;
  logic [4:0][7:0]        pk_sh;
  logic [31:0]            pk_msg;
  logic                   pop, dec, flit_end, tx_err;
  logic [1:0]             dec_src;
  logic [AW-1:0]          dec_idx;
  logic [23:0]            dec_hdr;
  logic [511:0]           beat;

  assign pop = tx_slot && tx_pd_ready;

  dl_pack #(.TLQ(TLQ)) u_pack (
      .clk, .rst_n, .flush, .tick(tx_slot), .en(state == 2'd3), .tl_open(tl_tx_open),
      .tl_valid(tl_tx_valid), .tl_ready(tl_tx_ready), .tl_flit(tl_tx_flit), .tl_m(tl_tx_m),
      .msg_valid(pk_msg_v), .msg_dw(pk_msg), .msg_pop(pk_msg_pop),
      .out_valid(pk_valid), .out_sec(pk_sec), .out_sh(pk_sh), .out_take(pk_take), .carry_pend(carry)
  );

  dl_tx #(.DEPTH(REPLAY)) u_tx (
      .clk, .rst_n, .flush, .pop, .pop_first(tx_pd_flit_start), .beat, .dec,
      .dec_src, .dec_idx, .dec_hdr,
      .stage_valid(pk_valid), .stage_sec(pk_sec), .stage_sh(pk_sh), .stage_take(pk_take),
      .flit_end, .err(tx_err)
  );

  // ready -> valid delay line
  logic [R2V-1:0]          d_v, d_fs;
  logic [R2V-1:0][511:0]   d_data;
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      d_v  <= '0;
      d_fs <= '0;
    end else begin
      d_v  <= {d_v[R2V-2:0], pop} ;
      d_fs <= {d_fs[R2V-2:0], pop && tx_pd_flit_start};
    end
    d_data <= {d_data[R2V-2:0], beat};
  end
  assign tx_dp_valid      = d_v[R2V-1];
  assign tx_dp_flit_start = d_fs[R2V-1];
  assign tx_dp_data       = d_data[R2V-1];
  if (R2V < 2) begin : g_bad_r2v
    $error("ualink_dl: R2V must be >= 2");
  end

  // ------------------------------------------------------------------ receive
  logic           ev_valid, ev_rdy, ev_bad, ev_buf, rx_enq, rx_take;
  logic [23:0]    ev_hdr;
  logic [9:0][511:0] rd_beats;
  logic           le_flit, le_good, le_idle, le_rf, le_lf, le_ctrl, err_frame;
  logic           un_busy, un_start, un_err, un_ovf, um_valid;
  logic [31:0]    um_dw;
  logic           ub_q;

  dl_rx #(.FLIT_SLOTS(10)) u_rx (            // counts this port's TDM slots
      .clk, .rst_n, .slot(rx_slot), .rx_valid(rx_pd_valid), .rx_flit_start(rx_pd_flit_start),
      .rx_data(rx_pd_data), .rx_data_err(rx_pd_data_err), .rx_link_event(rx_pd_link_event),
      .ev_valid, .ev_rdy, .ev_bad, .ev_hdr, .ev_buf,
      .rd_sel(ub_q), .rd_beats,
      .le_flit, .le_good, .le_idle, .le_rf, .le_lf, .le_ctrl, .err_frame
  );

  // an event goes to dl_llr when the unpacker is free (a payload flit then unpacks from ev_buf)
  logic llr_rdy;
  assign rx_take  = ev_valid && !un_busy && llr_rdy;
  assign ev_rdy   = rx_take;
  assign un_start = rx_take && rx_enq;
  always_ff @(posedge clk) begin
    if (!rst_n) ub_q <= 1'b0;
    else if (un_start) ub_q <= ev_buf;
  end

  logic st_rx_replay, st_amb, ev_replay, ev_req, ev_err;
  logic [AW:0] st_unacked;
  dl_llr #(.DEPTH(REPLAY), .REPLAY_LIMIT(REPLAY_LIMIT), .ACK_TIMEOUT(ACK_TIMEOUT)) u_llr (
      .clk, .rst_n, .flush,
      .rx_evt(ev_valid && !un_busy), .rx_rdy(llr_rdy), .rx_bad(ev_bad), .rx_hdr(ev_hdr), .rx_enq,
      .tx_dec(dec), .tx_new_group(tx_pd_group_start), .stage_valid(pk_valid && state == 2'd3),
      .dec_src, .dec_idx, .dec_hdr,
      .timed_out, .st_rx_replay, .st_ambiguous(st_amb), .st_unacked,
      .ev_replay, .ev_req, .ev_err
  );

  dl_unpack u_unpack (
      .clk, .rst_n, .flush, .start(un_start), .busy(un_busy),
      .rd_beats,
      .tl_open(tl_rx_open), .tl_valid(tl_rx_valid), .tl_flit(tl_rx_flit), .tl_m(tl_rx_m),
      .msg_valid(um_valid), .msg_dw(um_dw), .err(un_err), .err_ovf(un_ovf)
  );

  logic msg_err;
  dl_msg u_msg (
      .clk, .rst_n, .flush, .up_start,
      .cfg_dev_id, .cfg_dev_type(2'd1), .cfg_port, .cfg_rate,
      .req_basic, .req_type, .req_busy,
      .rx_valid(um_valid), .rx_dw(um_dw),
      .tx_valid(pk_msg_v), .tx_dw(pk_msg), .tx_pop(pk_msg_pop),
      .tl_tx_open, .tl_rx_open,
      .peer_rate, .peer_dev_id, .peer_port, .peer_valid, .err(msg_err)
  );

  dl_link #(.FAULT_DELAY(FAULT_DELAY), .FLIT_TIME(FLIT_TIME), .LF_HOLD(LF_HOLD)) u_link (
      .clk, .rst_n, .fw_enable,
      .le_flit, .le_good, .le_idle, .le_rf, .le_lf, .le_ctrl,
      .nop_sent(dec && state == 2'd2), .timed_out,
      .state, .active(tx_dp_active), .flush, .up_start, .rs_fault
  );

  assign link_state = state;
  assign link_up    = state == 2'd3 && tl_tx_open;
  // events: 0 bad flit received, 1 replay started, 2 replay request sent, 3 LLR error,
  //         4 unpack rule error, 5 message error, 6 framing error (rx or tx), 7 unpack overflow
  // (registered: one cycle after the event)
  always_ff @(posedge clk) begin
    if (!rst_n) ev <= '0;
    else ev <= {un_ovf, err_frame || tx_err, msg_err, un_err, ev_err, ev_req, ev_replay, rx_take && ev_bad};
  end

  logic unused;
  assign unused = ^{carry, flit_end, st_rx_replay, st_amb, st_unacked, rs_fault};
endmodule
