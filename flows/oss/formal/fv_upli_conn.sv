// Formal harness: UPLI connection handshake (spec 4.1, 4.3), an Originator side (WAIT_FOR_PEER = 0) and a
// Completer side (WAIT_FOR_PEER = 1) wired back to back, with the upli_conn_chk protocol checker on the wires.
//
// Free inputs: reset, and per side start / ready (local logic wants the interface up / can latch).
// Proven by k-induction:
//   the checker's rules hold (sticky Req / Ack, no Req in the first cycle after reset, Ack only answers a Req)
//   credit_en / beat_en of each side follow the wires: credits may go once our half is acknowledged,
//   beats once both halves are up, and both sides agree when beats may flow
//   4.3: a side raises Ack only after its ready (it can latch what the peer sends), Req only after its start
//   4.3: the Originator never waits for the Completer: start held for 2 cycles gives OrigClkReq
//   liveness, bounded: with start and ready held from reset, both halves are up within 5 cycles
module fv_upli_conn (
    input logic clk,
    input logic rst_n,
    input logic o_start,
    input logic o_ready,
    input logic c_start,
    input logic c_ready
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);

  logic orig_req, orig_ack, comp_req, comp_ack;
  logic o_credit_en, o_beat_en, c_credit_en, c_beat_en;

  upli_conn #(.WAIT_FOR_PEER(1'b0)) u_orig (
      .clk, .rst_n, .start_i(o_start), .ready_i(o_ready), .req_o(orig_req), .ack_o(orig_ack),
      .peer_req_i(comp_req), .peer_ack_i(comp_ack), .credit_en_o(o_credit_en), .beat_en_o(o_beat_en));
  upli_conn #(.WAIT_FOR_PEER(1'b1)) u_comp (
      .clk, .rst_n, .start_i(c_start), .ready_i(c_ready), .req_o(comp_req), .ack_o(comp_ack),
      .peer_req_i(orig_req), .peer_ack_i(orig_ack), .credit_en_o(c_credit_en), .beat_en_o(c_beat_en));
  upli_conn_chk u_chk (
      .clk, .rst_n, .orig_clk_req(orig_req), .comp_clk_ack(comp_ack), .comp_clk_req(comp_req),
      .orig_clk_ack(orig_ack));

  // cycles since reset with start and ready held on both sides (saturating)
  logic [2:0] held_q;
  always @(posedge clk) begin
    if (!rst_n || !(o_start && o_ready && c_start && c_ready)) held_q <= '0;
    else if (held_q != 3'd7) held_q <= held_q + 3'd1;
  end
  logic all_held_q;                    // held ever since reset
  always @(posedge clk) begin
    if (!rst_n) all_held_q <= 1'b1;
    else if (!(o_start && o_ready && c_start && c_ready)) all_held_q <= 1'b0;
  end

  always @(*) begin
    if (!init_q && rst_n) begin
      p_o_credit : assert (o_credit_en == (orig_req && comp_ack));
      p_c_credit : assert (c_credit_en == (comp_req && orig_ack));
      p_beat_agree : assert (o_beat_en == c_beat_en);
      p_beat : assert (o_beat_en == (o_credit_en && c_credit_en));
      // the Completer waits for the Originator->Completer half before it asks
      p_comp_waits : assert (!comp_req || (orig_req && comp_ack));
      // Req (cycle 2: not in the first cycle after reset), Ack (3), Completer Req (4), Ack (5)
      p_live : assert (!(all_held_q && held_q >= 3'd5) || o_beat_en);
    end
  end

  // last cycle's local inputs and outputs, and cycles with o_start held (saturating)
  logic       o_start_q, o_ready_q, c_start_q, c_ready_q;
  logic       orig_req_q, orig_ack_q, comp_req_q, comp_ack_q;
  logic [1:0] o_held_q;
  always @(posedge clk) begin
    {o_start_q, o_ready_q, c_start_q, c_ready_q} <= {o_start, o_ready, c_start, c_ready};
    {orig_req_q, orig_ack_q, comp_req_q, comp_ack_q} <= rst_n ? {orig_req, orig_ack, comp_req, comp_ack} : 4'b0;
    if (!rst_n || !o_start) o_held_q <= '0;
    else if (o_held_q != 2'd3) o_held_q <= o_held_q + 2'd1;
  end
  always @(*) begin
    if (!init_q && rst_n) begin
      p_orig_ack_ready : assert (!orig_ack || orig_ack_q || o_ready_q);
      p_comp_ack_ready : assert (!comp_ack || comp_ack_q || c_ready_q);
      p_orig_req_start : assert (!orig_req || orig_req_q || o_start_q);
      p_comp_req_start : assert (!comp_req || comp_req_q || c_start_q);
      p_orig_no_wait : assert (o_held_q < 2'd2 || orig_req);
    end
  end

  always @(*) begin
    if (!init_q && rst_n) begin
      c_up : cover (o_beat_en);
      c_half : cover (o_credit_en && !c_credit_en);
    end
  end
endmodule
