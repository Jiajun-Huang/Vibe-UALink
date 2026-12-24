// Formal harness: UPLI channel TDM phase tracker (spec 2.5) against a reference written from the rules.
//
// Free inputs: reset, the bifurcation (port_mask, constant out of reset: 0 = x4, 1 = x2, 3 = x1) and the
// valid / PortID of the lock channel (Req) and the checked channel (OrigData).
// Reference: the first valid lock beat fixes the phase to its PortID; the phase then advances by one per
// cycle modulo the number of ports; a valid beat whose PortID is not the current phase (or a lock PortID
// outside the bifurcation, or a checked beat before the phase is known) is an error, and errors are sticky.
// Proven by k-induction: locked, err, and (while locked, until the first error) phase equal the reference.
module fv_upli_tdm (
    input logic       clk,
    input logic       rst_n,
    input logic [1:0] port_mask,
    input logic       lock_vld,
    input logic [1:0] lock_port,
    input logic       chk_vld,
    input logic [1:0] chk_port
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);

  logic [1:0] mask_q;
  always @(posedge clk) mask_q <= port_mask;
  always @(*) begin
    assume (port_mask != 2'd2);
    if (!init_q && rst_n) assume (port_mask == mask_q);
  end

  logic       locked, err;
  logic [1:0] phase;
  upli_tdm u_dut (.clk, .rst_n, .port_mask, .lock_vld, .lock_port, .chk_vld, .chk_port, .locked, .phase, .err, .err_ev());

  // reference
  logic       r_known_q, r_err_q;
  logic [1:0] r_next_q;                // phase of this cycle once known
  logic       r_known;
  logic [1:0] r_phase;
  logic       r_bad;
  always @(*) begin
    r_known = r_known_q || lock_vld;
    r_phase = r_known_q ? r_next_q : lock_port;
    r_bad = (lock_vld && r_known_q && lock_port != r_next_q) ||
            (lock_vld && lock_port > port_mask) ||
            (chk_vld && !r_known) ||
            (chk_vld && r_known && chk_port != r_phase);
  end
  always @(posedge clk) begin
    if (!rst_n) begin
      r_known_q <= 1'b0;
      r_next_q  <= 2'd0;
      r_err_q   <= 1'b0;
    end else begin
      if (r_known) begin
        r_known_q <= 1'b1;
        r_next_q  <= (r_phase == port_mask) ? 2'd0 : r_phase + 2'd1;
      end
      if (r_bad) r_err_q <= 1'b1;
    end
  end

  always @(*) begin
    if (!init_q && rst_n) begin
      p_locked : assert (locked == r_known);
      // after an error (err is sticky) the phase is undefined: a PortID outside the bifurcation
      p_phase : assert (!r_known || r_err_q || phase == r_phase);
      p_err : assert (err == r_err_q);
    end
  end

  always @(*) begin
    if (!init_q && rst_n) begin
      c_x1_wrap : cover (port_mask == 2'd3 && r_known_q && phase == 2'd3 && chk_vld && !err);
      c_x2 : cover (port_mask == 2'd1 && r_known_q && phase == 2'd1 && lock_vld && !err);
      c_err : cover (err && r_known_q);
    end
  end
endmodule
