// Link Resiliency mux / demux (DL 2.8, DL/PL 3.8; dl_notes D17 - D22, D26): one DL on two PLs.
//
// PL A (index 0, PL ID 0) and PL B (index 1, PL ID 1) each have a DL sub state machine (dl_link, with
// DL PwrDn). The DL core (packer, replay logic, unpacker) sees one virtual link whose state is the best
// sub state: DL Up if any sub machine is in DL Up, else DL NOP if any is, else DL Idle / Fault.
//
// Transmit: the core fills a FIFO of whole DL flits (c_pop / c_first, one beat per cycle of either PL's
// TDM slot). At every codeword a PL's RS asks for (tx_pd_flit_start in its slot) that PL takes the oldest
// complete flit, so the flits go out in the order of the codeword starts: A, B, A, B with the RS's ½-flit
// stagger, or all on one PL. A PL takes core flits when its sub machine is in DL Up (or in DL NOP while
// none is in DL Up); otherwise, or when no complete flit is there, it sends a filler: an explicit NOP
// flit that repeats the sequence number of the last flit sent (dl_notes D18). Beats leave R2V cycles
// after tx_pd_ready, as ualink_dl does.
//
// Receive: a dl_rx per PL judges its flits (CRC, rx_pd_data_err, bad-flit and local-fault events) into a
// per-PL queue, time-stamped. Flits of a PL whose sub machine is in DL Up (or in DL NOP while none is in
// DL Up) go to the core in transmit order: a flit from B counts as received at t - skew + ½ flit, skew =
// arrival time of an AM on B - that of the same AM on A (dl_notes D19); a head is passed on once no flit
// of the other PL can still come before it. Other flits are dropped (they only count for the sub machine).
module dl_resil
  import ualink_pkg::*;
#(
    parameter int R2V         = 3,
    parameter int FAULT_DELAY = 64,
    parameter int FLIT_TIME   = 20,     // cycles per flit time on one PL (10 x the TDM ports)
    parameter int LF_HOLD     = 300,
    parameter int FQ          = 4,      // transmit FIFO, DL flits (power of 2)
    parameter int RQ          = 4,      // receive queue per PL, DL flits (power of 2)
    parameter int SKEW_MAX    = 8       // flit times: AMs further apart than this are not paired
) (
    input  logic                  clk,
    input  logic                  rst_n,
    // ---------------- PL side (App. B), this DL's two PLs
    input  logic [1:0]            tx_slot,
    input  logic                  tx_pd_ready,
    input  logic                  tx_pd_flit_start,
    input  logic                  tx_pd_group_start,
    output logic [1:0]            tx_dp_active,
    output logic [1:0]            tx_dp_pwrdn,     // tx_dp_command = PwrDn
    output logic                  tx_dp_valid,
    output logic                  tx_dp_flit_start,
    output logic [511:0]          tx_dp_data,
    input  logic [1:0]            rx_slot,
    input  logic                  rx_pd_valid,
    input  logic                  rx_pd_flit_start,
    input  logic [511:0]          rx_pd_data,
    input  logic                  rx_pd_data_err,
    input  logic [3:0]            rx_pd_link_event,
    // ---------------- core transmit
    output logic                  c_tick,          // the core's slot (dl_pack)
    output logic                  c_pop,
    output logic                  c_first,
    output logic                  c_group,
    input  logic [511:0]          c_beat,
    input  logic [8:0]            c_seq,           // dl_llr dec_seq, with c_pop && c_first
    input  logic                  c_poison,        // with c_pop && c_first: the flit carries an egress error
    output logic                  poison_sent,     // pulse: its last beat went to a PL
    input  logic                  fill_bad,        // fillers with an inverted CRC (error containment)
    // ---------------- core receive
    output logic                  c_ev_valid,
    input  logic                  c_ev_rdy,
    output logic                  c_ev_bad,
    output logic [23:0]           c_ev_hdr,
    output logic [9:0][511:0]     c_rd_beats,
    // ---------------- core state
    output logic [1:0]            c_state,         // 0 Fault, 1 Idle, 2 NOP, 3 Up
    output logic                  c_flush,
    output logic                  c_up_start,
    input  logic                  timed_out,
    input  logic                  contain,
    input  logic                  uerr,           // hold the sub machines in DL Idle
    // ---------------- management, Link Folding
    input  logic [1:0]            fw_enable,
    input  logic [1:0]            pwr_go,          // pulse: this PL's sub machine DL Up -> DL PwrDn
    input  logic                  unfold,          // pulse: DL PwrDn -> DL Fault
    input  logic                  cfg_recover_en,
    output logic [1:0][2:0]       sub_state,
    output logic [1:0]            pl_off,
    output logic [3:0]            err              // sticky: [0] rx queue overflow, [1] rx framing,
                                                   // [2] filler while in DL Up (FIFO empty), [3] tx beat order
);
  localparam logic [2:0] S_IDLE = 3'd1, S_NOP = 3'd2, S_UP = 3'd3, S_PWR = 3'd4;
  localparam logic [31:0] CRC9 = 32'hBC13_E70C;      // CRC state after 9 zero beats from 32'hFFFF_FFFF
  localparam int FW = $clog2(FQ);
  localparam int QW = $clog2(RQ);
  localparam int H  = FLIT_TIME / 2;
  localparam int M  = FLIT_TIME / 4;                  // ordering margin, cycles
  if ((1 << FW) != FQ || (1 << QW) != RQ || FQ < 2 || RQ < 2) begin : g_bad_depth
    $error("dl_resil: FQ and RQ must be powers of 2, >= 2");
  end

  // ------------------------------------------------------------------ sub state machines
  logic [1:0]      le_flit, le_good, le_idle, le_rf, le_lf, le_ctrl, le_pwrdn, nop_sent, up_ready, up_start;
  logic [1:0]      active, sflush, rs_fault, pwrdn, recover, auto_nop, pex_q, idle_q, up_ok, pwr_rx_ok;
  logic [1:0][2:0] st;
  logic            any_up, any_up_q, up_drop, any_nop, any_idle, skew_v, plid_err, contain_all;

  assign any_up      = st[0] == S_UP || st[1] == S_UP;
  assign any_nop     = st[0] == S_NOP || st[1] == S_NOP;
  assign any_idle    = st[0] == S_IDLE || st[1] == S_IDLE;
  assign contain_all = contain || plid_err;
  // The last sub machine in DL Up has left it: one in DL NOP goes back to DL Idle (2.7.1.3), so the core is
  // reset (2.7.1.1, 2.7.1.2). The partner has to see that, or it goes on with its old replay state: it leaves DL
  // Up on four consecutive Idle control flits, but not within LF_HOLD of a local fault (2.7.1.4), which a PL
  // just powered up by Folding Recovery has had. So each PL is held in DL Idle for longer, counted without a
  // fault on it (dl_notes D20). That also outlasts the flit the FIFO producer is in (fifo_rst).
  localparam int IDLE_HOLD = LF_HOLD + 10 * FLIT_TIME;
  localparam int IHW = $clog2(IDLE_HOLD + 1);
  logic [1:0]     idle_hold;
  assign up_drop     = any_up_q && !any_up;
  logic           sess_q, sess_end;         // the core was running: in DL NOP too it takes flits (2.7.1.3)
  assign sess_end    = sess_q && c_flush;

  for (genvar x = 0; x < 2; x++) begin : g_sub
    localparam int Y = 1 - x;
    logic [IHW-1:0] ih_q;                     // cycles in DL Idle still to come
    assign idle_hold[x] = up_drop || sess_end || ih_q != '0;
    always_ff @(posedge clk) begin
      if (!rst_n) ih_q <= '0;
      else if (up_drop || sess_end || (ih_q != '0 && rs_fault[x])) ih_q <= IHW'(IDLE_HOLD);
      else if (ih_q != '0 && st[x] == S_IDLE) ih_q <= ih_q - 1'b1;
    end
    // Folding Recovery: the active PL faults or leaves DL Up (2.7.1.5, dl_notes D22)
    assign recover[x]   = st[Y] != S_UP || rs_fault[Y];
    assign auto_nop[x]  = pex_q[x] && st[Y] == S_UP;
    assign pwr_rx_ok[x] = st[Y] == S_UP;
    // Initial link up and unfold alignment both require fresh receive skew (DL 2.8, 2.8.4). Not while the PL in
    // DL Up has a fault: it receives no DL flits to be ordered with and maybe no AM, and this PL must take over
    // before the fault delay ends the link (2.9.4.1, dl_notes D27).
    assign up_ok[x]     = any_up ? skew_v || rs_fault[Y] : up_ready[Y] && skew_v;
    dl_link #(.FAULT_DELAY(FAULT_DELAY), .FLIT_TIME(FLIT_TIME), .LF_HOLD(LF_HOLD)) u_link (
        .clk, .rst_n, .fw_enable(fw_enable[x]), .auto_nop(auto_nop[x]), .up_ok(up_ok[x]),
        .le_flit(le_flit[x]), .le_good(le_good[x]), .le_idle(le_idle[x]), .le_rf(le_rf[x]), .le_lf(le_lf[x]),
        .le_ctrl(le_ctrl[x]), .le_pwrdn(le_pwrdn[x]), .nop_sent(nop_sent[x]), .timed_out,
        .contain(contain_all || up_drop), .uerr(uerr || idle_hold[x]),
        .pwr_go(pwr_go[x]), .pwr_rx_ok(pwr_rx_ok[x]), .unfold, .recover(recover[x]),
        .state(st[x]), .active(active[x]), .flush(sflush[x]), .up_ready(up_ready[x]), .up_start(up_start[x]),
        .rs_fault(rs_fault[x]), .pwrdn(pwrdn[x]), .pl_off(pl_off[x])
    );
    // a PwrDn exit by unfold, or by recovery if enabled, lets the first DL Idle after it (only that one) go on to
    // DL NOP by itself (2.7.1.2, dl_notes D21)
    always_ff @(posedge clk) begin
      if (!rst_n) begin
        pex_q[x]  <= 1'b0;
        idle_q[x] <= 1'b0;
      end else begin
        idle_q[x] <= st[x] == S_IDLE;
        if (st[x] == S_PWR && (unfold || recover[x])) pex_q[x] <= unfold || cfg_recover_en;
        else if (idle_q[x] && st[x] != S_IDLE) pex_q[x] <= 1'b0;
      end
    end
  end
  assign sub_state    = st;
  assign tx_dp_active = active;
  assign tx_dp_pwrdn  = pwrdn;

  always_ff @(posedge clk) begin
    if (!rst_n) any_up_q <= 1'b0;
    else any_up_q <= any_up;
    sess_q <= rst_n && !c_flush;
  end
  assign c_state    = any_up ? 2'd3 : any_nop ? 2'd2 : any_idle ? 2'd1 : 2'd0;
  assign c_flush    = !any_up && !any_nop;
  assign c_up_start = any_up && !any_up_q;
  logic unused_sub;
  assign unused_sub = ^{sflush, up_start};

  // ------------------------------------------------------------------ transmit FIFO (core -> PLs)
  logic [511:0]      mem [FQ*DL_BEATS];
  logic [8:0]        fseq [FQ];
  logic [FQ-1:0]     fpois;
  logic [FQ-1:0]     done_q;
  logic [FW:0]       wr_q, as_q, fr_q;        // flit being written; next to assign; oldest not freed
  logic [3:0]        pb_q;                    // producer beat
  logic              ep_q;                    // FIFO epoch (flush)
  logic              grp_q;
  logic [FW:0]       used;
  logic              fifo_rst, prod_on;

  assign c_tick   = tx_slot != 2'b00;
  assign used     = wr_q - fr_q;
  assign fifo_rst = c_flush && pb_q == 4'd0;
  assign prod_on  = (c_state >= 2'd2 && !uerr) || pb_q != 4'd0;
  assign c_pop    = c_tick && prod_on && (pb_q != 4'd0 || int'(used) < FQ);
  assign c_first  = pb_q == 4'd0;
  assign c_group  = grp_q || tx_pd_group_start;

  // ------------------------------------------------------------------ per PL consumers
  logic [1:0]        cv_q, cfill_q, cep_q;
  logic [1:0][FW-1:0] cidx_q;
  logic [1:0][3:0]   cb_q;
  logic [1:0][8:0]   cseq_q;
  logic [8:0]        lseq_q;                  // sequence number of the last flit sent (fillers)
  logic [1:0]        pop, start, data_ok;
  logic              avail;

  assign avail = wr_q != as_q;
  for (genvar x = 0; x < 2; x++) begin : g_cons
    assign pop[x]     = tx_slot[x] && tx_pd_ready;
    assign start[x]   = pop[x] && tx_pd_flit_start;
    assign data_ok[x] = st[x] == S_UP || (st[x] == S_NOP && !any_up);
    assign nop_sent[x] = start[x] && st[x] == S_NOP;
  end

  // the beat of the PL that pops this cycle (at most one: the slots are disjoint)
  logic          o_pop, o_first, o_fill, o_new;
  logic [FW-1:0] o_idx;
  logic [3:0]    o_b;
  logic [8:0]    o_seq;
  logic [511:0]  o_beat;
  logic [23:0]   fhdr;
  logic [31:0]   fcrc;
  int            ox;
  always_comb begin
    o_pop = 1'b0;  o_first = 1'b0;  o_fill = 1'b1;  o_new = 1'b0;  o_idx = '0;  o_b = '0;  o_seq = lseq_q;
    ox = 0;
    for (int x = 0; x < 2; x++) begin
      if (pop[x]) begin
        ox      = x;
        o_pop   = 1'b1;
        o_first = start[x];
        if (start[x]) begin
          o_new  = data_ok[x] && avail;
          o_fill = !o_new;
          o_idx  = as_q[FW-1:0];
          o_b    = '0;
          o_seq  = o_new ? fseq[as_q[FW-1:0]] : lseq_q;
        end else begin
          o_fill = cfill_q[x];
          o_idx  = cidx_q[x];
          o_b    = cb_q[x];
          o_seq  = cseq_q[x];
        end
      end
    end
    fhdr   = {DL_OP_ORG, 1'b0, 3'b000, o_seq, 8'h00};
    o_beat = '0;
    fcrc   = '0;
    if (!o_fill) begin
      o_beat = mem[int'(o_idx) * DL_BEATS + int'(o_b)];
    end else if (o_b == 4'd9) begin
      for (int i = 0; i < 3; i++) o_beat[511-8*(DL_FH_POS[i]-576) -: 8] = fhdr[8*i +: 8];
      fcrc = ~dl_crc_upd(CRC9, o_beat) ^ {32{fill_bad}};   // no good flit after an egress error
      for (int i = 0; i < 4; i++) o_beat[511-8*(DL_CRC_POS[i]-576) -: 8] = fcrc[8*i +: 8];
    end
  end

  always_ff @(posedge clk) begin
    if (c_pop) begin
      mem[int'(wr_q[FW-1:0]) * DL_BEATS + int'(pb_q)] <= c_beat;
      if (c_first) begin
        fseq[wr_q[FW-1:0]]  <= c_seq;
        fpois[wr_q[FW-1:0]] <= c_poison;
      end
    end
    if (!rst_n) begin
      wr_q <= '0;  as_q <= '0;  fr_q <= '0;  pb_q <= '0;  ep_q <= 1'b0;  grp_q <= 1'b0;  done_q <= '0;
      cv_q <= '0;  cfill_q <= '0;  cep_q <= '0;  cidx_q <= '0;  cb_q <= '0;  cseq_q <= '0;  lseq_q <= 9'h1FF;
    end else begin
      // producer
      if (c_pop) begin
        pb_q <= (pb_q == 4'd9) ? 4'd0 : pb_q + 4'd1;
        if (pb_q == 4'd9) wr_q <= wr_q + 1'b1;
        if (c_first) grp_q <= 1'b0;
      end
      if (tx_pd_group_start && !(c_pop && c_first)) grp_q <= 1'b1;
      // consumers
      for (int x = 0; x < 2; x++) begin
        if (pop[x]) begin
          if (start[x]) begin
            cfill_q[x] <= o_fill;
            cidx_q[x]  <= o_idx;
            cseq_q[x]  <= o_seq;
            cep_q[x]   <= ep_q;
          end
          cv_q[x] <= o_b != 4'd9;
          cb_q[x] <= (o_b == 4'd9) ? 4'd0 : o_b + 4'd1;
        end
      end
      if (o_new) begin
        as_q   <= as_q + 1'b1;
        lseq_q <= o_seq;
      end
      // a FIFO flit is freed once its last beat went out; flits are freed in order
      for (int x = 0; x < 2; x++) begin
        if (pop[x] && o_b == 4'd9 && !o_fill && (start[x] ? 1'b1 : cep_q[x] == ep_q)) done_q[o_idx] <= 1'b1;
      end
      if (done_q[fr_q[FW-1:0]]) begin
        done_q[fr_q[FW-1:0]] <= 1'b0;
        fr_q <= fr_q + 1'b1;
      end
      if (fifo_rst) begin
        wr_q <= '0;  as_q <= '0;  fr_q <= '0;  done_q <= '0;  ep_q <= !ep_q;  lseq_q <= 9'h1FF;
      end
    end
  end

  assign poison_sent = o_pop && o_b == 4'd9 && !o_fill && fpois[o_idx] && (o_first ? 1'b1 : cep_q[ox] == ep_q);

  // ready -> valid delay line
  logic [R2V-1:0]        d_v, d_fs;
  logic [R2V-1:0][511:0] d_data;
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      d_v  <= '0;
      d_fs <= '0;
    end else begin
      d_v  <= {d_v[R2V-2:0], o_pop};
      d_fs <= {d_fs[R2V-2:0], o_pop && o_first};
    end
    d_data <= {d_data[R2V-2:0], o_beat};
  end
  assign tx_dp_valid      = d_v[R2V-1];
  assign tx_dp_flit_start = d_fs[R2V-1];
  assign tx_dp_data       = d_data[R2V-1];
  if (R2V < 2) begin : g_bad_r2v
    $error("dl_resil: R2V must be >= 2");
  end

  // ------------------------------------------------------------------ receive: per PL front end + queue
  logic [31:0]           now_q;
  logic [1:0]            ev_valid, ev_bad, ev_buf, frame_err, q_ovf;
  logic [1:0][23:0]      ev_hdr;
  logic [1:0][9:0][511:0] rdb;
  logic [1:0][QW:0]      qh_q, qt_q;
  logic [1:0][9:0][511:0] hd;                 // queue heads: data, {bad, hdr}, arrival time
  logic [1:0][24:0]      hhb;
  logic [1:0]            q_v, q_pop, fwd;
  logic [1:0][31:0]      q_t;
  logic [1:0]            am, am0, am1, am_id;

  for (genvar x = 0; x < 2; x++) begin : g_rx
    /* verilator lint_off PINCONNECTEMPTY */
    dl_rx #(.FLIT_SLOTS(10)) u_rx (
        .clk, .rst_n, .slot(rx_slot[x]), .rx_valid(rx_pd_valid), .rx_flit_start(rx_pd_flit_start),
        .rx_data(rx_pd_data), .rx_data_err(rx_pd_data_err), .rx_link_event(rx_pd_link_event),
        .ev_valid(ev_valid[x]), .ev_rdy(1'b1), .ev_bad(ev_bad[x]), .ev_hdr(ev_hdr[x]), .ev_buf(ev_buf[x]),
        .rd_sel(ev_buf[x]), .rd_beats(rdb[x]),
        .le_flit(le_flit[x]), .le_good(le_good[x]), .le_idle(le_idle[x]), .le_rf(le_rf[x]), .le_lf(le_lf[x]),
        .le_ctrl(le_ctrl[x]), .err_frame(frame_err[x])
    );
    /* verilator lint_on PINCONNECTEMPTY */
    assign le_pwrdn[x] = rx_slot[x] && rx_pd_link_event == 4'h3;
    assign am0[x]      = rx_slot[x] && rx_pd_link_event == 4'h4;
    assign am1[x]      = rx_slot[x] && rx_pd_link_event == 4'h5;
    assign am[x]       = am0[x] || am1[x];
    assign am_id[x]    = am1[x];
    assign fwd[x]      = st[x] == S_UP || (st[x] == S_NOP && !any_up);
    assign q_v[x]      = qh_q[x] != qt_q[x];
    assign q_ovf[x]    = ev_valid[x] && (qt_q[x] - qh_q[x]) == (QW+1)'(RQ);

    logic [9:0][511:0] qd  [RQ];
    logic [31:0]       qtm [RQ];
    logic [24:0]       qhb [RQ];
    assign hd[x]  = qd[qh_q[x][QW-1:0]];
    assign hhb[x] = qhb[qh_q[x][QW-1:0]];
    assign q_t[x] = qtm[qh_q[x][QW-1:0]];

    always_ff @(posedge clk) begin
      if (ev_valid[x] && !q_ovf[x]) begin
        qd[qt_q[x][QW-1:0]]  <= rdb[x];
        qtm[qt_q[x][QW-1:0]] <= now_q;
        qhb[qt_q[x][QW-1:0]] <= {ev_bad[x], ev_hdr[x]};
      end
      if (!rst_n) begin
        qh_q[x] <= '0;
        qt_q[x] <= '0;
      end else begin
        if (ev_valid[x] && !q_ovf[x]) qt_q[x] <= qt_q[x] + 1'b1;
        if (q_pop[x]) qh_q[x] <= qh_q[x] + 1'b1;
      end
    end
  end

  // ------------------------------------------------------------------ PL-ID validation (DL 2.7.4.2) & skew (DL 2.8.4)
  logic [1:0]       plid_v_q, plid_q, nop_dl_q;
  logic [1:0][31:0] amt_q;
  logic [1:0]       amv_q;
  logic [31:0]      skew_q;
  logic             meas_ok;
  // On unfold (one PL S_UP, one S_NOP), ignore RAMs until the waking PL has received a good DL flit (ram_gap)
  assign meas_ok = (st[0] == S_UP && st[1] == S_UP) ||
                   (st[0] == S_NOP && st[1] == S_NOP && !any_up) ||
                   (st[0] == S_UP && st[1] == S_NOP && nop_dl_q[1]) ||
                   (st[1] == S_UP && st[0] == S_NOP && nop_dl_q[0]);
  always_comb begin
    plid_err = 1'b0;
    for (int x = 0; x < 2; x++) begin
      if (am[x]) begin
        if (plid_v_q[x] && plid_q[x] != am_id[x]) plid_err = 1'b1;
        if (plid_v_q[1-x] && plid_q[1-x] == am_id[x]) plid_err = 1'b1;
      end
    end
  end
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      now_q    <= '0;
      plid_v_q <= '0;
      plid_q   <= '0;
      nop_dl_q <= '0;
      amt_q    <= '0;
      amv_q    <= '0;
      skew_q   <= '0;
      skew_v   <= 1'b0;
    end else begin
      now_q <= now_q + 32'd1;
      for (int x = 0; x < 2; x++) begin
        if (st[x] != S_NOP) nop_dl_q[x] <= 1'b0;
        else if (le_flit[x] && le_good[x]) nop_dl_q[x] <= 1'b1;
        if (le_lf[x] || st[x] == 3'd0 || st[x] == S_PWR || contain_all) begin
          plid_v_q[x] <= 1'b0;
        end else if (am[x] && !plid_err) begin
          plid_v_q[x] <= 1'b1;
          plid_q[x]   <= am_id[x];
        end
      end
      if (!meas_ok) begin
        amv_q  <= '0;
        skew_v <= 1'b0;
      end else begin
        for (int x = 0; x < 2; x++) begin
          if (am[x]) begin
            amt_q[x] <= now_q;
            amv_q[x] <= 1'b1;
            if (amv_q[1-x] && now_q - amt_q[1-x] <= 32'(SKEW_MAX * FLIT_TIME)) begin
              skew_q <= (x == 1) ? now_q - amt_q[0] : amt_q[1] - now_q;
              skew_v <= 1'b1;
            end
          end
        end
      end
    end
  end

  // ------------------------------------------------------------------ merge in transmit order
  logic [31:0] kb, lim_a, lim_b;
  logic        sel_v, sel;              // a head goes to the core; from PL sel
  always_comb begin
    kb    = q_t[1] - skew_q + 32'(H);   // B's head on A's time line
    lim_a = now_q - skew_q + 32'(H);    // any B flit judged from now on counts as at least this
    lim_b = now_q;                      // any A flit judged from now on counts as at least this
    sel_v = 1'b0;
    sel   = 1'b0;
    if (q_v[0] && fwd[0] && q_v[1] && fwd[1]) begin
      sel_v = 1'b1;
      sel   = skew_v ? $signed(kb - q_t[0]) < 0 : $signed(q_t[1] - q_t[0]) < 0;
    end else if (q_v[0] && fwd[0]) begin
      sel_v = !fwd[1] || !skew_v || $signed(lim_a - 32'(M) - q_t[0]) > 0;
      sel   = 1'b0;
    end else if (q_v[1] && fwd[1]) begin
      sel_v = !fwd[0] || !skew_v || $signed(lim_b - 32'(M) - kb) > 0;
      sel   = 1'b1;
    end
  end
  always_comb begin
    q_pop = '0;
    // flits of a PL not passed on are dropped
    for (int x = 0; x < 2; x++) if (q_v[x] && !fwd[x]) q_pop[x] = 1'b1;
    if (sel_v && c_ev_rdy) q_pop[sel] = 1'b1;
  end
  assign c_ev_valid = sel_v;
  assign {c_ev_bad, c_ev_hdr} = hhb[sel];

  logic [9:0][511:0] cur_q;
  always_ff @(posedge clk) begin
    if (sel_v && c_ev_rdy) cur_q <= hd[sel];
  end
  assign c_rd_beats = cur_q;

  // ------------------------------------------------------------------ errors
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      err <= '0;
    end else begin
      if (q_ovf != '0) err[0] <= 1'b1;
      if (frame_err != '0) err[1] <= 1'b1;
      if (o_pop && o_first && o_fill && st[ox] == S_UP && !c_flush) err[2] <= 1'b1;
      if (o_pop && !o_first && !cv_q[ox]) err[3] <= 1'b1;
    end
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      a_one_pop : assert (!(pop[0] && pop[1]));
      a_fifo_order : assert (int'(wr_q - as_q) <= FQ && int'(as_q - fr_q) <= FQ);
    end
  end
`endif
endmodule
