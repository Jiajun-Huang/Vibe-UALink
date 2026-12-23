// Formal harness: one DL link state machine against the transitions of DL spec 2.7.1.1 - 2.7.1.5.
//
// Every input is free. The next state is computed from the spec's transition list and from event counters kept
// here. Interpretations: dl_notes D9 (a Remote Fault lasts two flit times), D11 (10 us = LF_HOLD, counted from
// the end of the last local fault; the four Idles come after it), D12 (two consecutive good flits), D22, D25.
// Proven by k-induction: p_next, the state after every cycle; and what the state tells the RS and the replay logic.
module fv_dl_link #(
    parameter int FAULT_DELAY = 5,
    parameter int FLIT_TIME   = 2,
    parameter int LF_HOLD     = 6
) (
    input logic clk,
    input logic rst_n,
    input logic fw_enable, auto_nop, up_ok, le_flit, le_good, le_idle, le_rf, le_lf, le_ctrl, le_pwrdn,
    input logic nop_sent, timed_out, contain, uerr, pwr_go, pwr_rx_ok, unfold, recover
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);

  localparam logic [2:0] FAULT = 3'd0, IDLE = 3'd1, NOP = 3'd2, UP = 3'd3, PWR = 3'd4;
  logic [2:0] state;
  logic       active, flush, up_ready, up_start, rs_fault, pwrdn, pl_off;
  dl_link #(.FAULT_DELAY(FAULT_DELAY), .FLIT_TIME(FLIT_TIME), .LF_HOLD(LF_HOLD)) u_dut (.*);

  // ---------------------------------------------------------------- events (counters saturate)
  int   rf_ago_q, lf_ago_q, quiet_q, frun_q;   // since a Remote / Local Fault; cycles without / with a fault
  int   nops_q, good_q, idles_q, pwr_q;        // in DL NOP; in DL NOP; in DL Up; in DL PwrDn
  logic en_q, prx_q;                           // firmware enable not used yet; a PwrDn flit seen
  logic fault;
  assign fault = le_lf || le_rf || rf_ago_q < 2 * FLIT_TIME;

  function automatic int sat(int v, int m);
    return v >= m ? m : v + 1;
  endfunction

  logic [2:0] st_q, nxt;                       // the spec's state
  always @(*) begin
    nxt = st_q;
    case (st_q)
      FAULT: if (!fault && quiet_q >= 2 * FLIT_TIME) nxt = IDLE;
      IDLE:
        if (fault) nxt = FAULT;
        else if ((en_q || fw_enable || auto_nop) && !uerr) nxt = NOP;
      NOP:
        if (fault) nxt = FAULT;
        else if (contain) nxt = IDLE;
        else if (nops_q >= 10 && good_q >= 2 && up_ok) nxt = UP;
      UP:
        if (fault && frun_q >= FAULT_DELAY) nxt = FAULT;
        else if ((idles_q >= 4 && lf_ago_q >= LF_HOLD) || contain || timed_out) nxt = IDLE;
        else if (pwr_go || (le_pwrdn && pwr_rx_ok)) nxt = PWR;
      default: if (unfold || recover || (fault && !prx_q)) nxt = FAULT;
    endcase
  end

  always @(posedge clk) begin
    if (!rst_n) begin
      st_q     <= FAULT;
      rf_ago_q <= 2 * FLIT_TIME;
      lf_ago_q <= LF_HOLD;
      quiet_q  <= 0;
      frun_q   <= 0;
      nops_q   <= 0;
      good_q   <= 0;
      idles_q  <= 0;
      pwr_q    <= 0;
      en_q     <= 1'b0;
      prx_q    <= 1'b0;
    end else begin
      st_q     <= nxt;
      rf_ago_q <= le_rf ? 0 : sat(rf_ago_q, 2 * FLIT_TIME);
      lf_ago_q <= le_lf ? 0 : sat(lf_ago_q, LF_HOLD);
      quiet_q  <= fault ? 0 : sat(quiet_q, 2 * FLIT_TIME);
      frun_q   <= fault ? sat(frun_q, FAULT_DELAY + 1) : 0;
      if (st_q == FAULT || st_q == IDLE) en_q <= nxt != NOP && (en_q || fw_enable);
      if (st_q != NOP) begin
        nops_q <= 0;
        good_q <= 0;
      end else begin
        if (nop_sent) nops_q <= sat(nops_q, 15);
        if (le_flit) good_q <= le_good ? sat(good_q, 3) : 0;
        else if (le_ctrl) good_q <= 0;
      end
      if (st_q != UP || le_lf || lf_ago_q < LF_HOLD) idles_q <= 0;
      else if (le_idle) idles_q <= sat(idles_q, 7);
      else if (le_flit || le_ctrl) idles_q <= 0;
      if (st_q != PWR) begin
        pwr_q <= 0;
        prx_q <= !pwr_go;                      // entered on a PwrDn flit
      end else begin
        pwr_q <= sat(pwr_q, 10 * FLIT_TIME);
        if (le_pwrdn) prx_q <= 1'b1;
      end
    end
  end

  always @(*) begin
    if (!init_q) begin
      p_next : assert (state == st_q);
      p_fault : assert (!rst_n || rs_fault == fault);
      p_active : assert (active == ((st_q == NOP || st_q == UP) && !rs_fault));          // DL flits only here
      p_flush : assert (flush == (st_q == FAULT || st_q == IDLE));
      p_pwrdn : assert (pwrdn == (st_q == PWR));
      p_pl_off : assert (pl_off == (st_q == PWR && prx_q && pwr_q >= 10 * FLIT_TIME));   // 2.7.1.5
    end
  end

  // helper invariants: the design's counters
  always @(*) begin
    if (!init_q) begin
      h_rng : assert (st_q <= PWR && rf_ago_q >= 0 && rf_ago_q <= 2 * FLIT_TIME && lf_ago_q >= 0
                      && lf_ago_q <= LF_HOLD
                      && nops_q >= 0 && good_q >= 0 && idles_q >= 0 && pwr_q >= 0 && quiet_q >= 0 && frun_q >= 0);
      h_time : assert (int'(u_dut.rf_q) == 2 * FLIT_TIME - rf_ago_q && int'(u_dut.lfa_q) == lf_ago_q
                       && int'(u_dut.qt_q) == quiet_q && int'(u_dut.fd_q) == frun_q && u_dut.en_q == en_q);
      h_nop : assert (st_q != NOP || (int'(u_dut.nops_q) == nops_q && int'(u_dut.good_q) == good_q));
      h_up : assert (st_q != UP || int'(u_dut.idles_q) == idles_q);
      h_pwr : assert (st_q != PWR || (int'(u_dut.pt_q) == pwr_q && u_dut.prx_q == prx_q));
      c_up : cover (st_q == UP && idles_q == 3);
      c_off : cover (pl_off);
    end
  end
endmodule
