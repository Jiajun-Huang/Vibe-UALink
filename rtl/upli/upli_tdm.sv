// UPLI channel TDM phase tracker and checker (spec 2.5).
//
// The first valid beat on the "lock" channel fixes the phase: phase = its PortID.
// After that the phase advances every cycle through 0..N-1, where port_mask = N-1
// (0 for x4 bifurcation, 1 for x2, 3 for x1). Every valid beat must carry the
// current phase as its PortID.
//
// Req + OrigData: lock = Req, chk = OrigData (they share one TDM phase, locked by Req).
// RdRsp / WrRsp: one instance each, chk_vld tied low.
module upli_tdm (
    input  logic       clk,
    input  logic       rst_n,
    input  logic [1:0] port_mask,
    input  logic       lock_vld,
    input  logic [1:0] lock_port,
    input  logic       chk_vld,
    input  logic [1:0] chk_port,
    output logic       locked,   // phase is established (this cycle)
    output logic [1:0] phase,    // current TDM phase, valid when locked
    output logic       err,      // sticky: PortID mismatch or out of range
    output logic       err_ev    // the same, in the cycle of every bad beat
);
  logic       locked_q;
  logic [1:0] phase_q;
  logic       bad;

  assign locked = locked_q || lock_vld;
  assign err_ev = bad;
  assign phase  = locked_q ? phase_q : lock_port;

  always_comb begin
    bad = 1'b0;
    if (lock_vld && (lock_port != phase || (lock_port & ~port_mask) != 2'd0)) bad = 1'b1;
    if (chk_vld && (!locked || chk_port != phase)) bad = 1'b1;
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      locked_q <= 1'b0;
      phase_q  <= '0;
      err      <= 1'b0;
    end else begin
      if (locked) begin
        locked_q <= 1'b1;
        phase_q  <= (phase + 2'd1) & port_mask;
      end
      if (bad) err <= 1'b1;
    end
  end
endmodule
