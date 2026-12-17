// DL link state machine (DL 2.7.1, Figure 2-24) without resiliency, folding or PwrDn.
//
//   DL Fault --(RS no fault)--> DL Idle --(fw_enable, one per transition)--> DL NOP
//   DL NOP   --(10 NOP flits sent, 2 consecutive good DL flits received, dl_notes D12)--> DL Up
//   DL Up    --(RS fault for FAULT_DELAY cycles)--> DL Fault
//   DL Up    --(4 consecutive Idle control flits and LF_HOLD cycles since the last local fault
//               (dl_notes D11) | replay timeout)--> DL Idle
//   any      --(RS fault, except DL Up)--> DL Fault
// RS fault = local fault, or a Remote Fault control flit in the last two flit times (dl_notes D9).
module dl_link #(
    parameter int FAULT_DELAY = 64,   // DL Up fault delay in cycles (spec: 0..10 ms, default 5 ms)
    parameter int FLIT_TIME   = 10,   // cycles per flit time on this port (10 x NUM_PORTS)
    parameter int LF_HOLD     = 300   // "10 us since the RS indicated local fault", in cycles
) (
    input  logic       clk,
    input  logic       rst_n,
    input  logic       fw_enable,     // pulse: firmware enables DL Idle -> DL NOP
    input  logic       le_flit,
    input  logic       le_good,
    input  logic       le_idle,
    input  logic       le_rf,
    input  logic       le_lf,
    input  logic       le_ctrl,
    input  logic       nop_sent,      // a flit was started in DL NOP
    input  logic       timed_out,
    output logic [1:0] state,         // 0 Fault, 1 Idle, 2 NOP, 3 Up
    output logic       active,        // tx_dp_active
    output logic       flush,         // replay logic and packer in the initial state
    output logic       up_start,
    output logic       rs_fault
);
  localparam logic [1:0] S_FAULT = 2'd0, S_IDLE = 2'd1, S_NOP = 2'd2, S_UP = 2'd3;
  localparam int RFW = $clog2(2 * FLIT_TIME + 1);
  localparam int FDW = $clog2(FAULT_DELAY + 2);
  localparam int LHW = $clog2(LF_HOLD + 2);

  logic [1:0]     st_q;
  logic           en_q;
  logic [RFW-1:0] rf_q;
  logic [FDW-1:0] fd_q;
  logic [3:0]     nops_q;
  logic [1:0]     good_q;
  logic [2:0]     idles_q;
  logic [LHW-1:0] lfa_q;           // cycles since the last local fault (saturating)

  assign rs_fault = le_lf || rf_q != '0 || le_rf;
  assign state    = st_q;
  assign active   = (st_q == S_NOP || st_q == S_UP) && !rs_fault;
  assign flush    = st_q == S_FAULT || st_q == S_IDLE;
  assign up_start = st_q == S_NOP && nops_q >= 4'd10 && good_q >= 2'd2 && !rs_fault;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      st_q    <= S_FAULT;
      en_q    <= 1'b0;
      rf_q    <= '0;
      fd_q    <= '0;
      nops_q  <= '0;
      good_q  <= '0;
      idles_q <= '0;
      lfa_q   <= LHW'(LF_HOLD);
    end else begin
      if (le_lf) lfa_q <= '0;
      else if (int'(lfa_q) < LF_HOLD) lfa_q <= lfa_q + 1'b1;
      if (fw_enable) en_q <= 1'b1;
      if (le_rf) rf_q <= RFW'(2 * FLIT_TIME);
      else if (rf_q != '0) rf_q <= rf_q - 1'b1;
      // consecutive good DL flits / Idle control flits
      if (le_flit) good_q <= le_good ? ((good_q == 2'd3) ? 2'd3 : good_q + 2'd1) : 2'd0;
      else if (le_ctrl) good_q <= 2'd0;
      if (le_idle) idles_q <= (idles_q == 3'd7) ? 3'd7 : idles_q + 3'd1;
      else if (le_flit || (le_ctrl && !le_idle)) idles_q <= '0;
      if (nop_sent && nops_q != 4'd15) nops_q <= nops_q + 4'd1;
      fd_q <= rs_fault ? ((int'(fd_q) > FAULT_DELAY) ? fd_q : fd_q + 1'b1) : '0;
      case (st_q)
        S_FAULT: if (!rs_fault) st_q <= S_IDLE;
        S_IDLE: begin
          if (rs_fault) st_q <= S_FAULT;
          else if (en_q || fw_enable) begin
            st_q   <= S_NOP;
            en_q   <= 1'b0;
            nops_q <= '0;
            good_q <= '0;
          end
        end
        S_NOP: begin
          if (rs_fault) st_q <= S_FAULT;
          else if (up_start) begin
            st_q    <= S_UP;
            idles_q <= '0;
          end
        end
        default: begin
          if (rs_fault && int'(fd_q) >= FAULT_DELAY) st_q <= S_FAULT;
          else if ((idles_q >= 3'd4 && int'(lfa_q) >= LF_HOLD) || timed_out) st_q <= S_IDLE;
        end
      endcase
    end
  end
endmodule
