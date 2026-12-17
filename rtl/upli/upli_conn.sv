// UPLI connection handshake, one side (spec 4.3).
//
// Originator: req_o = OrigClkReq, ack_o = OrigClkAck, peer_req_i = CompClkReq, peer_ack_i = CompClkAck.
// Completer:  req_o = CompClkReq, ack_o = CompClkAck, peer_req_i = OrigClkReq, peer_ack_i = OrigClkAck.
//
// req_o asks to connect our outbound channels and credit-return interfaces; the peer
// answers with peer_ack_i. ack_o answers the peer's request once `ready_i` says we
// can latch whatever it sends. Neither signal deasserts before reset, and req_o is
// never asserted in the first cycle after reset (spec 4.1).
//
// WAIT_FOR_PEER = 1 lets the Completer wait until the Originator->Completer half is
// connected before requesting. The Originator must not wait (spec 4.3), so leave it 0 there.
module upli_conn #(
    parameter bit WAIT_FOR_PEER = 1'b0
) (
    input  logic clk,
    input  logic rst_n,
    input  logic start_i,     // local logic wants the interface up
    input  logic ready_i,     // local side can accept beats/credits from the peer
    output logic req_o,
    output logic ack_o,
    input  logic peer_req_i,
    input  logic peer_ack_i,
    output logic credit_en_o, // our outbound half is connected: we may send credits
    output logic beat_en_o    // both halves connected: beats may flow (credits permitting)
);
  logic out_up;
  logic in_up;
  logic live_q;  // low in the first cycle after reset

  assign out_up      = req_o && peer_ack_i;
  assign in_up       = peer_req_i && ack_o;
  assign credit_en_o = out_up;
  assign beat_en_o   = out_up && in_up;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      live_q <= 1'b0;
      req_o  <= 1'b0;
      ack_o  <= 1'b0;
    end else begin
      live_q <= 1'b1;
      if (live_q && start_i && (!WAIT_FOR_PEER || in_up)) req_o <= 1'b1;
      if (live_q && peer_req_i && ready_i) ack_o <= 1'b1;
    end
  end
endmodule
