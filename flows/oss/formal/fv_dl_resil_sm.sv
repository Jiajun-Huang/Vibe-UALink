// Formal harness: the two sub state machines of a DL with Link Resiliency, the rules of DL spec 2.7.1 that
// depend on the other PL. fv_dl_link.sv proves the rules of one state machine.
//
// dl_rx is a cut point: its link events and flits are free, as are all other inputs, except that
// cfg_recover_en is a static setting and uerr is not set while a PL is in DL Up. Proven without a bound (PDR):
//   p_nop_drop      2.7.1.3  DL NOP -> DL Idle when the other sub state machine leaves DL Up
//   p_pwr_exit      2.7.1.5  DL PwrDn -> DL Fault when the active one is not in DL Up or its RS indicates a fault
//   p_nop_entry     2.7.1.2  DL Idle -> DL NOP only by firmware, or the first time after DL PwrDn with the other
//                            PL in DL Up: after an unfold, or after a Folding Recovery if cfg_recover_en is set
//   p_auto          2.7.1.2  and in that second case it does happen
//   p_replay_reset  2.7.1.1, 2.7.1.2  the replay logic is reset, within two cycles, when the last PL leaves
//                            DL Up for Fault / Idle
module fv_dl_resil_sm (
    input logic         clk,
    input logic         rst_n,
    input logic [1:0]   tx_slot, rx_slot,
    input logic         tx_pd_ready, tx_pd_flit_start, tx_pd_group_start,
    input logic         rx_pd_valid, rx_pd_flit_start, rx_pd_data_err,
    input logic [3:0]   rx_pd_link_event,
    input logic         c_poison, fill_bad, c_ev_rdy, timed_out, contain, uerr,
    input logic [1:0]   fw_enable, pwr_go,
    input logic         unfold, cfg_recover_en
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);
  logic cfg_q;                                 // cfg_recover_en is a static setting
  always @(posedge clk) cfg_q <= cfg_recover_en;
  always @(*) if (!init_q) assume (cfg_recover_en == cfg_q);

  localparam logic [2:0] FAULT = 3'd0, IDLE = 3'd1, NOP = 3'd2, UP = 3'd3, PWR = 3'd4;
  logic [1:0][2:0] sub_state;
  logic [1:0]      c_state;
  logic            c_flush;
  dl_resil #(.FAULT_DELAY(3), .FLIT_TIME(4), .LF_HOLD(4)) u_dut (
      .clk, .rst_n, .tx_slot, .tx_pd_ready, .tx_pd_flit_start, .tx_pd_group_start,
      .tx_dp_active(), .tx_dp_pwrdn(), .tx_dp_valid(), .tx_dp_flit_start(), .tx_dp_data(),
      .rx_slot, .rx_pd_valid, .rx_pd_flit_start, .rx_pd_data('0), .rx_pd_data_err, .rx_pd_link_event,
      .c_tick(), .c_pop(), .c_first(), .c_group(), .c_beat('0), .c_seq('0), .c_poison, .poison_sent(), .fill_bad,
      .c_ev_valid(), .c_ev_rdy, .c_ev_bad(), .c_ev_hdr(), .c_rd_beats(),
      .c_state, .c_flush, .c_up_start(), .timed_out, .contain, .uerr,
      .fw_enable, .pwr_go, .unfold, .cfg_recover_en, .sub_state, .pl_off(), .err());

  // contain takes every PL out of DL Up, and uerr is over long before one is back (UERR_HOLD, ualink_dl)
  always @(*) if (!init_q) assume (!uerr || (sub_state[0] != UP && sub_state[1] != UP));

  logic [1:0] fault;
  assign fault = u_dut.rs_fault;               // the RS indicates a fault (fv_dl_link: p_fault)

  logic [1:0][2:0] s1_q, s2_q;                 // states one and two cycles ago
  logic            v1_q, v2_q;                 // ... with no reset since
  logic [1:0]      fault_q, fw_ok_q, auto_ok_q;
  logic            uerr_q, flush_q;
  logic [1:0]      en_q, first_q, unf_q;       // firmware enable pending; first DL Idle since DL PwrDn; by unfold
  logic [1:0]      auto_ok;
  for (genvar x = 0; x < 2; x++) begin : g_x
    localparam int Y = 1 - x;
    assign auto_ok[x] = first_q[x] && sub_state[Y] == UP && (unf_q[x] || cfg_recover_en);
    always @(posedge clk) begin
      if (!rst_n) begin
        en_q[x]    <= 1'b0;
        first_q[x] <= 1'b0;
        unf_q[x]   <= 1'b0;
      end else begin
        // cleared once used, i.e. the cycle after DL NOP was entered
        if (sub_state[x] == FAULT || sub_state[x] == IDLE) en_q[x] <= en_q[x] || fw_enable[x];
        else en_q[x] <= 1'b0;
        if (sub_state[x] == PWR) begin
          first_q[x] <= unfold || sub_state[Y] != UP || fault[Y];
          unf_q[x]   <= unfold;
        end else if (v1_q && s1_q[x] == IDLE && sub_state[x] != IDLE) begin
          first_q[x] <= 1'b0;
        end
      end
      fw_ok_q[x]   <= en_q[x] || fw_enable[x];
      auto_ok_q[x] <= auto_ok[x] && !(v1_q && s1_q[x] == IDLE && sub_state[x] != IDLE);
    end
    always @(*) begin
      if (!init_q && v1_q) begin
        p_pwr_exit : assert (!(s1_q[x] == PWR && (s1_q[Y] != UP || fault_q[Y])) || sub_state[x] == FAULT);
        p_nop_entry : assert (!(s1_q[x] == IDLE && sub_state[x] == NOP) || fw_ok_q[x] || auto_ok_q[x]);
        p_auto : assert (!(s1_q[x] == IDLE && auto_ok_q[x] && !fault_q[x] && !uerr_q) || sub_state[x] == NOP);
      end
      if (!init_q && v2_q) begin
        p_nop_drop : assert (!(s2_q[Y] == UP && s1_q[Y] != UP && s1_q[x] == NOP)
            || sub_state[x] == IDLE || sub_state[x] == FAULT);
        p_replay_reset : assert (!(s2_q[x] == UP && (s1_q[x] == FAULT || s1_q[x] == IDLE) && s1_q[Y] != UP)
            || c_flush || flush_q);
      end
    end
  end
  always @(posedge clk) begin
    s1_q    <= sub_state;
    s2_q    <= s1_q;
    v1_q    <= rst_n;
    v2_q    <= rst_n && v1_q;
    fault_q <= fault;
    uerr_q  <= uerr;
    flush_q <= c_flush;
  end

  for (genvar x = 0; x < 2; x++) begin : g_h
    always @(*) begin
      if (!init_q) begin
        h_state : assert (sub_state[x] <= PWR);
      end
      if (!init_q && v1_q) c_recovered : cover (s1_q[x] == IDLE && sub_state[x] == NOP && !fw_ok_q[x] && !unf_q[x]);
    end
  end
endmodule
