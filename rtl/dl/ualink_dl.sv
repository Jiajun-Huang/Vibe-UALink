// UALink Data Link, one port (DL spec chapter 2): TL flit stream <-> DL flits on the DL-PL interface.
//
// The DL-PL side is one port's view of the App. B TDM interface: *_slot marks this port's TDM cycle
// (tx_pd_port_id / rx_pd_port_id == this port); ualink_stack muxes the ports. tx_dp_* follow
// tx_pd_ready by R2V cycles. Building blocks: dl_pack -> dl_tx (with dl_llr) on transmit,
// dl_rx -> dl_llr -> dl_unpack on receive, dl_msg for DL messages, dl_link for the link state.
//
// RESIL = 1 (Link Resiliency, DL 2.8): the DL owns two PLs, A in the tx_slot / rx_slot cycles and B in the
// tx_slot_b / rx_slot_b cycles; dl_resil (mux / demux and one dl_link sub state machine per PL) sits
// between the core and the PLs, and Link Folding works through Link Width Negotiation (lw_*, dl_msg):
// on completion of a fold the side that did not request it takes the PL to power down to DL PwrDn, the
// requester follows on the PwrDn Flits it receives; an unfold takes the PL in DL PwrDn to DL Fault on both
// sides (dl_notes D17 - D26).
//
// Error containment (2.7.4.2, dl_notes D25): err_inject marks the next DL flit built as carrying an
// egress error: it and every DL flit after it go out with an inverted CRC; once it has been sent the DL
// goes to DL Idle and tx_dp_uerr is asserted for UERR_HOLD cycles.
module ualink_dl
  import ualink_pkg::*;
#(
    parameter int REPLAY       = 16,      // replay buffer, DL flits (power of 2)
    parameter int R2V          = 3,       // tx_pd_ready -> tx_dp_valid, cycles (>= 1)
    parameter int ACK_TIMEOUT  = 4096,    // flit times
    parameter int REPLAY_LIMIT = 50,
    parameter int FAULT_DELAY  = 64,      // cycles
    parameter int FLIT_TIME    = 10,      // cycles per flit time on one PL = 10 x the TDM ports
    parameter int LF_HOLD      = 300,     // cycles: "10 us since local fault" (DL 2.7.1.4)
    parameter int TLQ          = 4,
    parameter bit RESIL        = 1'b0,
    parameter bit LW_REQ       = 1'b1,    // may request link width changes (accelerators)
    parameter int UERR_HOLD    = 1000,    // cycles (spec: >= 100 ms)
    parameter logic [1:0] DEV_TYPE = 2'd1 // DL Table 2-5: 0 = Switch, 1 = Accelerator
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
    input  logic          tx_slot_b,         // RESIL: PL B's slot
    input  logic          tx_pd_ready,
    input  logic          tx_pd_flit_start,
    input  logic          tx_pd_group_start,
    output logic          tx_dp_active,      // in tx_slot
    output logic          tx_dp_active_b,    // RESIL: in tx_slot_b
    output logic [1:0]    tx_dp_pwrdn,       // tx_dp_command = PwrDn, [0] PL A / the PL, [1] PL B
    output logic          tx_dp_uerr,
    output logic          tx_dp_valid,
    output logic          tx_dp_flit_start,
    output logic [511:0]  tx_dp_data,
    // DL-PL receive (App. B.4)
    input  logic          rx_slot,
    input  logic          rx_slot_b,
    input  logic          rx_pd_valid,
    input  logic          rx_pd_flit_start,
    input  logic [511:0]  rx_pd_data,
    input  logic          rx_pd_data_err,
    input  logic [3:0]    rx_pd_link_event,
    // control and status
    input  logic          fw_enable,         // both PLs with RESIL (2.8.5)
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
    output logic [7:0]    ev,                // one-cycle event pulses, see below
    // error containment
    input  logic          err_inject,
    // Link Folding (RESIL)
    input  logic          lw_req,            // pulse: request link width lw_tgt (0000 full, 0001 / 1001 PL0 / PL1)
    input  logic [3:0]    lw_tgt,
    input  logic          lw_prio,
    input  logic          lw_lock_clr,
    input  logic          cfg_recover_en,    // Link Folding Recovery (default on)
    output logic          lw_busy,
    output logic          lw_lock,
    output logic          lw_nack,           // pulse
    output logic [3:0]    lw_cur,            // current link width, 4'hF while changing
    output logic [1:0][2:0] sub_state,       // per PL (RESIL), 4 = DL PwrDn
    output logic [1:0]    pl_off,            // PMD low power
    output logic [3:0]    res_err            // dl_resil sticky errors
);
  localparam int AW = $clog2(REPLAY);

  logic flush, up_start, timed_out;
  logic [1:0] state;
  logic tl_tx_open, tl_rx_open;
  logic contain, uerr_q;

  // ------------------------------------------------------------------ transmit core
  logic                   tick, pk_valid, pk_take, pk_busy, carry, pk_msg_v, pk_msg_pop;
  logic [4:0][31:0][31:0] pk_sec;
  logic [4:0][7:0]        pk_sh;
  logic [31:0]            pk_msg;
  logic                   pop, pop_first, new_group, dec, flit_end, tx_err;
  logic [1:0]             dec_src;
  logic [AW-1:0]          dec_idx;
  logic [23:0]            dec_hdr;
  logic [8:0]             dec_seq;
  logic [511:0]           beat;
  logic                   inj_q, poison_q, poison, cpt_q, poison_sent;

  dl_pack #(.TLQ(TLQ)) u_pack (
      .clk, .rst_n, .flush, .tick, .en(state == 2'd3), .tl_open(tl_tx_open),
      .peer_rate, .peer_rate_v(peer_valid[0]),
      .tl_valid(tl_tx_valid), .tl_ready(tl_tx_ready), .tl_flit(tl_tx_flit), .tl_m(tl_tx_m),
      .msg_valid(pk_msg_v), .msg_dw(pk_msg), .msg_pop(pk_msg_pop),
      .out_valid(pk_valid), .out_sec(pk_sec), .out_sh(pk_sh), .out_take(pk_take), .out_busy(pk_busy),
      .carry_pend(carry)
  );

  dl_tx #(.DEPTH(REPLAY)) u_tx (
      .clk, .rst_n, .flush, .pop, .pop_first, .beat, .dec,
      .dec_src, .dec_idx, .dec_hdr,
      .stage_valid(pk_valid), .stage_sec(pk_sec), .stage_sh(pk_sh), .stage_take(pk_take), .stage_busy(pk_busy),
      .crc_inv(poison || cpt_q || uerr_q), .flit_end, .err(tx_err)
  );

  // ------------------------------------------------------------------ error containment (D25)
  localparam int UHW = $clog2(UERR_HOLD + 1);
  logic [UHW-1:0] uh_q;
  assign poison  = dec ? inj_q : poison_q;
  assign contain = RESIL ? poison_sent : flit_end && poison;
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      inj_q    <= 1'b0;
      poison_q <= 1'b0;
      cpt_q    <= 1'b0;
      uerr_q   <= 1'b0;
      uh_q     <= '0;
    end else begin
      if (err_inject) inj_q <= 1'b1;
      if (dec) begin
        poison_q <= inj_q;
        if (inj_q && !err_inject) inj_q <= 1'b0;
      end
      if (flit_end) poison_q <= 1'b0;
      // from the poisoned flit on, until it has been sent (or the DL went down meanwhile)
      if (dec && inj_q) cpt_q <= 1'b1;
      else if (contain || (flush && !dec)) cpt_q <= 1'b0;
      if (contain) begin
        uerr_q <= 1'b1;
        uh_q   <= UHW'(UERR_HOLD);
      end else if (uh_q != '0) begin
        uh_q <= uh_q - 1'b1;
      end else begin
        uerr_q <= 1'b0;
      end
    end
  end
  assign tx_dp_uerr = uerr_q;

  // ------------------------------------------------------------------ receive core
  logic           ev_valid, ev_rdy, ev_bad, rx_enq, rx_take;
  logic [23:0]    ev_hdr;
  logic [9:0][511:0] rd_beats;
  logic           un_busy, un_start, un_err, un_ovf, um_valid;
  logic [31:0]    um_dw;
  logic           err_frame;

  // an event goes to dl_llr when the unpacker is free (a payload flit then unpacks from rd_beats)
  logic llr_rdy;
  assign rx_take  = ev_valid && !un_busy && llr_rdy;
  assign ev_rdy   = rx_take;
  assign un_start = rx_take && rx_enq;

  logic st_rx_replay, st_amb, ev_replay, ev_req, ev_err;
  logic [AW:0] st_unacked;
  logic lw_folded, lw_paced;             // replay rate after an unfold (2.6.6.11)
  dl_llr #(.DEPTH(REPLAY), .REPLAY_LIMIT(REPLAY_LIMIT), .ACK_TIMEOUT(ACK_TIMEOUT)) u_llr (
      .clk, .rst_n, .flush,
      .rx_evt(ev_valid && !un_busy), .rx_rdy(llr_rdy), .rx_bad(ev_bad), .rx_hdr(ev_hdr), .rx_enq,
      .tx_dec(dec), .tx_new_group(new_group), .stage_valid(pk_valid && state == 2'd3),
      .folded(lw_folded), .paced(lw_paced),
      .dec_src, .dec_idx, .dec_hdr, .dec_seq,
      .timed_out, .st_rx_replay, .st_ambiguous(st_amb), .st_unacked,
      .ev_replay, .ev_req, .ev_err
  );

  dl_unpack u_unpack (
      .clk, .rst_n, .flush, .start(un_start), .busy(un_busy),
      .rd_beats,
      .tl_open(tl_rx_open), .tl_valid(tl_rx_valid), .tl_flit(tl_rx_flit), .tl_m(tl_rx_m),
      .msg_valid(um_valid), .msg_dw(um_dw), .err(un_err), .err_ovf(un_ovf)
  );

  // ------------------------------------------------------------------ messages, Link Width Negotiation
  logic       msg_err, lw_done, lw_done_ini;
  logic [3:0] lw_done_tgt;
  logic [1:0] pwr_go;
  logic       unfold;
  dl_msg #(.LW(RESIL), .LW_REQ(LW_REQ)) u_msg (
      .clk, .rst_n, .flush, .up_start,
      .cfg_dev_id, .cfg_dev_type(DEV_TYPE), .cfg_port, .cfg_rate,
      .req_basic, .req_type, .req_busy,
      .rx_valid(um_valid), .rx_dw(um_dw),
      .tx_valid(pk_msg_v), .tx_dw(pk_msg), .tx_pop(pk_msg_pop),
      .tl_tx_open, .tl_rx_open,
      .peer_rate, .peer_dev_id, .peer_port, .peer_valid,
      .lw_req, .lw_tgt, .lw_prio, .lw_cur, .lw_lock_clr, .lw_busy, .lw_lock,
      .lw_done, .lw_done_tgt, .lw_done_ini, .lw_nack, .err(msg_err)
  );
  // the side that did not request a fold powers its PL down first (2.7.1.4); an unfold wakes both sides
  assign pwr_go[0] = lw_done && lw_done_tgt == 4'b1001 && !lw_done_ini;
  assign pwr_go[1] = lw_done && lw_done_tgt == 4'b0001 && !lw_done_ini;
  assign unfold    = lw_done && lw_done_tgt == 4'b0000;

  // ------------------------------------------------------------------ DL-PL side
  if (RESIL) begin : g_resil
    logic c_pop, c_first, c_group, c_ev_bad;
    logic [23:0] c_ev_hdr;
    dl_resil #(.R2V(R2V), .FAULT_DELAY(FAULT_DELAY), .FLIT_TIME(FLIT_TIME), .LF_HOLD(LF_HOLD)) u_res (
        .clk, .rst_n,
        .tx_slot({tx_slot_b, tx_slot}), .tx_pd_ready, .tx_pd_flit_start, .tx_pd_group_start,
        .tx_dp_active({tx_dp_active_b, tx_dp_active}), .tx_dp_pwrdn, .tx_dp_valid, .tx_dp_flit_start,
        .tx_dp_data,
        .rx_slot({rx_slot_b, rx_slot}), .rx_pd_valid, .rx_pd_flit_start, .rx_pd_data, .rx_pd_data_err,
        .rx_pd_link_event,
        .c_tick(tick), .c_pop, .c_first, .c_group, .c_beat(beat), .c_seq(dec_seq),
        .c_poison(inj_q), .poison_sent, .fill_bad(cpt_q || uerr_q),
        .c_ev_valid(ev_valid), .c_ev_rdy(ev_rdy), .c_ev_bad, .c_ev_hdr, .c_rd_beats(rd_beats),
        .c_state(state), .c_flush(flush), .c_up_start(up_start), .timed_out, .contain, .uerr(uerr_q),
        .fw_enable({2{fw_enable}}), .pwr_go, .unfold, .cfg_recover_en,
        .sub_state, .pl_off, .err(res_err)
    );
    assign pop       = c_pop;
    assign pop_first = c_first;
    assign new_group = c_group;
    assign ev_bad    = c_ev_bad;
    assign ev_hdr    = c_ev_hdr;
    // the framing error is sticky in dl_resil: one event when it is first seen
    logic ef_q;
    always_ff @(posedge clk) ef_q <= rst_n && res_err[1];
    assign err_frame = res_err[1] && !ef_q;
    // paced from DL NOP of the second PL on: what the core decides then may wait in dl_resil's FIFO until that
    // PL is in DL Up (dl_notes D28)
    assign lw_folded = !(sub_state[0] == 3'd3 && sub_state[1] == 3'd3);
    assign lw_paced  = (sub_state[0] == 3'd3 || sub_state[0] == 3'd2) && (sub_state[1] == 3'd3 || sub_state[1] == 3'd2);
    always_comb begin
      lw_cur = 4'hF;
      if (sub_state[0] == 3'd3 && sub_state[1] == 3'd3) lw_cur = 4'b0000;
      else if (sub_state[0] == 3'd3 && sub_state[1] == 3'd4) lw_cur = 4'b0001;
      else if (sub_state[1] == 3'd3 && sub_state[0] == 3'd4) lw_cur = 4'b1001;
    end
  end else begin : g_one
    assign tick      = tx_slot;
    assign pop       = tx_slot && tx_pd_ready;
    assign pop_first = tx_pd_flit_start;
    assign new_group = tx_pd_group_start;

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

    logic ev_buf, ub_q;
    logic le_flit, le_good, le_idle, le_rf, le_lf, le_ctrl;
    dl_rx #(.FLIT_SLOTS(10)) u_rx (            // counts this port's TDM slots
        .clk, .rst_n, .slot(rx_slot), .rx_valid(rx_pd_valid), .rx_flit_start(rx_pd_flit_start),
        .rx_data(rx_pd_data), .rx_data_err(rx_pd_data_err), .rx_link_event(rx_pd_link_event),
        .ev_valid, .ev_rdy, .ev_bad, .ev_hdr, .ev_buf,
        .rd_sel(ub_q), .rd_beats,
        .le_flit, .le_good, .le_idle, .le_rf, .le_lf, .le_ctrl, .err_frame
    );
    always_ff @(posedge clk) begin
      if (!rst_n) ub_q <= 1'b0;
      else if (un_start) ub_q <= ev_buf;
    end

    logic [2:0] st;
    // The partner must see this side in DL Idle before the link comes up again, or it goes on with its old replay
    // and TL state: as dl_resil does it (dl_notes D20)
    localparam int IDLE_HOLD = LF_HOLD + 10 * FLIT_TIME;
    localparam int IHW = $clog2(IDLE_HOLD + 1);
    logic [IHW-1:0] ih_q;
    logic           fl_q, rs_fault;
    always_ff @(posedge clk) begin
      if (!rst_n) begin
        ih_q <= '0;
        fl_q <= 1'b1;
      end else begin
        fl_q <= flush;
        if ((flush && !fl_q) || (ih_q != '0 && rs_fault)) ih_q <= IHW'(IDLE_HOLD);
        else if (ih_q != '0 && st == 3'd1) ih_q <= ih_q - 1'b1;
      end
    end
    /* verilator lint_off PINCONNECTEMPTY */
    dl_link #(.FAULT_DELAY(FAULT_DELAY), .FLIT_TIME(FLIT_TIME), .LF_HOLD(LF_HOLD)) u_link (
        .clk, .rst_n, .fw_enable, .auto_nop(1'b0), .up_ok(1'b1),
        .le_flit, .le_good, .le_idle, .le_rf, .le_lf, .le_ctrl, .le_pwrdn(1'b0),
        .nop_sent(dec && state == 2'd2), .timed_out, .contain, .uerr(uerr_q || (flush && !fl_q) || ih_q != '0),
        .pwr_go(1'b0), .pwr_rx_ok(1'b0), .unfold(1'b0), .recover(1'b0),
        .state(st), .active(tx_dp_active), .flush, .up_ready(), .up_start, .rs_fault,
        .pwrdn(), .pl_off()
    );
    /* verilator lint_on PINCONNECTEMPTY */
    assign state          = st[1:0];
    assign tx_dp_active_b = 1'b0;
    assign tx_dp_pwrdn    = '0;
    assign sub_state      = {3'd0, st};
    assign pl_off         = '0;
    assign res_err        = '0;
    assign lw_cur         = 4'hF;
    assign lw_folded      = 1'b0;
    assign lw_paced       = 1'b0;
    assign poison_sent    = 1'b0;
    logic unused_one;
    assign unused_one = ^{tx_slot_b, rx_slot_b, pwr_go, unfold, cfg_recover_en, dec_seq};
  end

  assign link_state = state;
  assign link_up    = state == 2'd3 && tl_tx_open;
  // events: 0 bad flit received, 1 replay started, 2 replay request sent, 3 LLR error,
  //         4 unpack rule error, 5 message error, 6 framing error (rx or tx), 7 unpack overflow
  // (registered: one cycle after the event). In DL Fault / DL Idle the partner may still send flits of the session that
  // is over here: their sequence numbers mean nothing, so they are no LLR error
  always_ff @(posedge clk) begin
    if (!rst_n) ev <= '0;
    else ev <= {un_ovf, err_frame || tx_err, msg_err, un_err, ev_err && !flush, ev_req, ev_replay, rx_take && ev_bad};
  end

  logic unused;
  assign unused = ^{carry, st_rx_replay, st_amb, st_unacked};
endmodule
