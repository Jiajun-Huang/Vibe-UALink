// Reconciliation Sublayer definitions (DL/PL spec 3.2; docs/spec_notes/rs_notes.md R1-R4).

// definitions-only package: not every constant is referenced
/* verilator lint_off UNUSEDPARAM */
/* verilator lint_off UNUSEDSIGNAL */
package rs_pkg;

  // 64B/66B block (R1): sh as drawn in Figure 3-2, payload byte k = bits [8k+7:8k]
  typedef struct packed {
    logic [1:0]  sh;
    logic [63:0] p;
  } blk_t;

  localparam logic [1:0] SH_DATA = 2'b01, SH_CTRL = 2'b10;
  localparam logic [7:0] BT_IDLE = 8'h1E, BT_START = 8'h78, BT_OS = 8'h4B, BT_PWRDN = 8'hFF;
  localparam logic [7:0] SEQ_LF = 8'h01, SEQ_RF = 8'h02;
  localparam int FLIT_BLOCKS = 80;

  // link_fault
  localparam logic [1:0] LF_OK = 2'd0, LF_LOCAL = 2'd1, LF_REMOTE = 2'd2;
  // transmitted Flit Code Sequence kinds
  localparam logic [1:0] K_DATA = 2'd0, K_IDLE = 2'd1, K_FAULT = 2'd2, K_PWRDN = 2'd3;
  // rx_pd_link_event (App. B Table B-2)
  localparam logic [3:0] EV_NOP = 4'h0, EV_IDLE = 4'h1, EV_RF = 4'h2, EV_PWRDN = 4'h3, EV_AM0 = 4'h4,
                         EV_AM1 = 4'h5, EV_AM = 4'h6, EV_BAD = 4'hE, EV_LF = 4'hF;
  // received control block classes (R9)
  localparam logic [2:0] C_IDLE = 3'd0, C_LF = 3'd1, C_RF = 3'd2, C_PWRDN = 3'd3, C_AM = 3'd4, C_START = 3'd5,
                         C_OTHER = 3'd6, C_DATA = 3'd7;

  localparam logic [63:0] P_IDLE  = 64'h1E;
  localparam logic [63:0] P_LF    = {32'h0, SEQ_LF, 16'h0, BT_OS};
  localparam logic [63:0] P_RF    = {32'h0, SEQ_RF, 16'h0, BT_OS};
  localparam logic [63:0] P_PWRDN = 64'hFF;
  localparam logic [63:0] P_AM    = {{7{8'hFF}}, BT_START};

  // the control block at index i of a control Flit Code Sequence (3.2.4, R4)
  function automatic blk_t ctrl_block(logic [1:0] kind, logic start, logic [7:0] mark, logic plid_en,
                                      logic plid, int i);
    blk_t b;
    b.sh = SH_CTRL;
    case (kind)
      K_FAULT: b.p = P_RF;
      K_PWRDN: b.p = P_PWRDN;
      default: b.p = P_IDLE;
    endcase
    if (start && i == 0) b.p = {{7{mark}}, BT_START};
    else if (start && i < 8) b.p = {56'h0, BT_START};
    else if (start && plid_en && i == FLIT_BLOCKS - 1) b.p = {7'h0, plid, 48'h0, BT_START};
    return b;
  endfunction

  // App. B beat (first byte in [511:504]) <-> 8 data blocks (R2)
  function automatic logic [63:0] beat_block(logic [511:0] beat, int m);
    logic [63:0] p;
    for (int j = 0; j < 8; j++) p[8*j +: 8] = beat[511 - 8 * (8 * m + j) -: 8];
    return p;
  endfunction

  function automatic logic [2:0] classify(blk_t b);
    if (b.sh == SH_DATA) return C_DATA;
    if (b.sh != SH_CTRL) return C_OTHER;
    case (b.p)
      P_IDLE:  return C_IDLE;
      P_LF:    return C_LF;
      P_RF:    return C_RF;
      P_PWRDN: return C_PWRDN;
      P_AM:    return C_AM;
      default: return (b.p[7:0] == BT_START) ? C_START : C_OTHER;
    endcase
  endfunction

endpackage : rs_pkg
/* verilator lint_on UNUSEDSIGNAL */
/* verilator lint_on UNUSEDPARAM */
