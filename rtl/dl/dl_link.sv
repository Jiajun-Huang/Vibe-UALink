// DL link state machine (DL 2.7.1, Figure 2-24): one per DL without Link Resiliency, one per PL (a sub
// state machine, 2.8.5) with it (dl_resil).
//
//   DL Fault --(RS no fault for two flit times)--> DL Idle --(fw_enable, one per transition | auto_nop, dl_notes D21)--> DL NOP
//   DL NOP   --(10 NOP flits sent, 2 consecutive good DL flits received (dl_notes D12), up_ok)--> DL Up
//   DL Up    --(RS fault for FAULT_DELAY cycles)--> DL Fault
//   DL Up    --(4 consecutive Idle control flits and LF_HOLD cycles since the last local fault
//               (dl_notes D11) | replay timeout | contain)--> DL Idle
//   DL Up    --(pwr_go: Link Width Negotiation complete for this PL | a PwrDn control flit with pwr_rx_ok
//               (dl_notes D26))--> DL PwrDn
//   DL PwrDn --(unfold | recover | RS fault before a PwrDn flit was received, unless entered on one
//               (dl_notes D22))--> DL Fault
//   DL NOP   --(contain | peer_drop: with Link Resiliency the other sub machine left DL Up)--> DL Idle
//   any other --(RS fault)--> DL Fault
// RS fault = local fault, or a Remote Fault control flit in the last two flit times (dl_notes D9).
// In DL PwrDn: tx_dp_command = PwrDn (pwrdn); after 10 flit times there and a received PwrDn control flit
// the PMD goes to low power (pl_off, dl_notes D22). DL Idle does not advance while uerr is set (D25).
module dl_link #(
    parameter int FAULT_DELAY = 64,   // DL Up fault delay in cycles (spec: 0..10 ms, default 5 ms)
    parameter int FLIT_TIME   = 10,   // cycles per flit time on this PL (10 x the TDM ports)
    parameter int LF_HOLD     = 300   // "10 us since the RS indicated local fault", in cycles
) (
    input  logic       clk,
    input  logic       rst_n,
    input  logic       fw_enable,     // pulse: firmware enables DL Idle -> DL NOP
    input  logic       auto_nop,      // level: DL Idle -> DL NOP after a PwrDn exit allowed (D21)
    input  logic       up_ok,         // level: DL NOP -> DL Up allowed (initial link up of both PLs)
    input  logic       le_flit,
    input  logic       le_good,
    input  logic       le_idle,
    input  logic       le_rf,
    input  logic       le_lf,
    input  logic       le_ctrl,
    input  logic       le_pwrdn,      // PwrDn control flit received
    input  logic       nop_sent,      // a NOP flit was started in DL NOP
    input  logic       timed_out,
    input  logic       contain,       // pulse: error containment (2.7.4.2) -> DL Idle
    input  logic       peer_drop,     // pulse: Link Resiliency, the other sub machine left DL Up (2.7.1.3)
    input  logic       uerr,          // level: hold DL Idle
    input  logic       pwr_go,        // pulse: DL Up -> DL PwrDn
    input  logic       pwr_rx_ok,     // level: a received PwrDn flit takes DL Up to DL PwrDn
    input  logic       unfold,        // pulse: DL PwrDn -> DL Fault
    input  logic       recover,       // level: DL PwrDn -> DL Fault (Link Folding Recovery)
    output logic [2:0] state,         // 0 Fault, 1 Idle, 2 NOP, 3 Up, 4 PwrDn
    output logic       active,        // tx_dp_active
    output logic       flush,         // DL Fault / Idle
    output logic       up_ready,      // DL NOP and the DL Up conditions hold (before up_ok)
    output logic       up_start,
    output logic       rs_fault,
    output logic       pwrdn,         // DL PwrDn: tx_dp_command = PwrDn
    output logic       pl_off         // PMD low power
);
  localparam logic [2:0] S_FAULT = 3'd0, S_IDLE = 3'd1, S_NOP = 3'd2, S_UP = 3'd3, S_PWR = 3'd4;
  localparam int RFW = $clog2(2 * FLIT_TIME + 1);
  localparam int FDW = $clog2(FAULT_DELAY + 2);
  localparam int LHW = $clog2(LF_HOLD + 2);
  localparam int PTW = $clog2(10 * FLIT_TIME + 2);

  logic [2:0]     st_q;
  logic           en_q;
  logic [RFW-1:0] rf_q;
  logic [RFW-1:0] qt_q;            // cycles without an RS fault (saturating at two flit times)
  logic [FDW-1:0] fd_q;
  logic [3:0]     nops_q;
  logic [1:0]     good_q;
  logic [2:0]     idles_q;
  logic [LHW-1:0] lfa_q;           // cycles since the last local fault (saturating)
  logic [PTW-1:0] pt_q;            // cycles in DL PwrDn (saturating at 10 flit times)
  logic           prx_q;           // a PwrDn control flit was received in (or took us to) DL PwrDn

  assign rs_fault = le_lf || rf_q != '0 || le_rf;
  assign state    = st_q;
  assign active   = (st_q == S_NOP || st_q == S_UP) && !rs_fault;
  assign flush    = st_q == S_FAULT || st_q == S_IDLE;
  assign up_ready = st_q == S_NOP && nops_q >= 4'd10 && good_q >= 2'd2 && !rs_fault;
  assign up_start = up_ready && up_ok;
  assign pwrdn    = st_q == S_PWR;
  assign pl_off   = st_q == S_PWR && prx_q && int'(pt_q) >= 10 * FLIT_TIME;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      st_q    <= S_FAULT;
      en_q    <= 1'b0;
      rf_q    <= '0;
      qt_q    <= '0;
      fd_q    <= '0;
      nops_q  <= '0;
      good_q  <= '0;
      idles_q <= '0;
      lfa_q   <= LHW'(LF_HOLD);
      pt_q    <= '0;
      prx_q   <= 1'b0;
    end else begin
      if (le_lf) lfa_q <= '0;
      else if (int'(lfa_q) < LF_HOLD) lfa_q <= lfa_q + 1'b1;
      if (fw_enable && (st_q == S_FAULT || st_q == S_IDLE)) en_q <= 1'b1;   // a stale enable would linger
      if (le_rf) rf_q <= RFW'(2 * FLIT_TIME);
      else if (rf_q != '0) rf_q <= rf_q - 1'b1;
      if (rs_fault) qt_q <= '0;
      else if (int'(qt_q) < 2 * FLIT_TIME) qt_q <= qt_q + 1'b1;
      // consecutive good DL flits / Idle control flits
      if (le_flit) good_q <= le_good ? ((good_q == 2'd3) ? 2'd3 : good_q + 2'd1) : 2'd0;
      else if (le_ctrl) good_q <= 2'd0;
      if (le_lf || int'(lfa_q) < LF_HOLD) idles_q <= '0;
      else if (le_idle) idles_q <= (idles_q == 3'd7) ? 3'd7 : idles_q + 3'd1;
      else if (le_flit || (le_ctrl && !le_idle)) idles_q <= '0;
      if (nop_sent && nops_q != 4'd15) nops_q <= nops_q + 4'd1;
      fd_q <= rs_fault ? ((int'(fd_q) > FAULT_DELAY) ? fd_q : fd_q + 1'b1) : '0;
      if (st_q == S_PWR) begin
        if (int'(pt_q) < 10 * FLIT_TIME) pt_q <= pt_q + 1'b1;
        if (le_pwrdn) prx_q <= 1'b1;
      end
      case (st_q)
        S_FAULT: if (!rs_fault && int'(qt_q) >= 2 * FLIT_TIME) st_q <= S_IDLE;
        S_IDLE: begin
          if (rs_fault) st_q <= S_FAULT;
          else if ((en_q || fw_enable || auto_nop) && !uerr) begin
            st_q   <= S_NOP;
            en_q   <= 1'b0;
            nops_q <= '0;
            good_q <= '0;
          end
        end
        S_NOP: begin
          if (rs_fault) st_q <= S_FAULT;
          else if (contain || peer_drop) st_q <= S_IDLE;
          else if (up_start) begin
            st_q    <= S_UP;
            idles_q <= '0;
          end
        end
        S_UP: begin
          if (rs_fault && int'(fd_q) >= FAULT_DELAY) st_q <= S_FAULT;
          else if ((idles_q >= 3'd4 && int'(lfa_q) >= LF_HOLD) || timed_out || contain) st_q <= S_IDLE;
          else if (pwr_go || (le_pwrdn && pwr_rx_ok)) begin
            st_q  <= S_PWR;
            pt_q  <= '0;
            prx_q <= !pwr_go;
          end
        end
        default: begin
          if (unfold || recover || (rs_fault && !prx_q)) st_q <= S_FAULT;
        end
      endcase
    end
  end
endmodule
