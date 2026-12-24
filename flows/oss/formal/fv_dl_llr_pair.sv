// Formal harness: two dl_llr nodes over a lossy link, a bounded end-to-end check of the replay protocol.
//
// A flit time is two cycles: both nodes send, then both receive the flit sent LAT flit times earlier. Free:
// whether a payload is waiting, the link width at each node (replay rate, 2.6.6.11), and which flits arrive bad (any pattern; a bad flit's header is not used).
// Checked in both directions, for every trace up to the depth: payload flits are delivered exactly once, in
// order, with the payload of their first transmission, and neither side rejects the other's Ack or Request.
// Bounded only: longer traces and sequence number wrap-around late in a run are not covered.
module fv_dl_llr_pair
  import ualink_pkg::*;
#(
    parameter int DEPTH        = 4,
    parameter int LAT          = 1,
    parameter int REPLAY_LIMIT = 8     // the spec asks for twice the round trip
) (
    input logic       clk,
    input logic       rst_n,
    input logic [1:0] stage_valid,
    input logic [1:0] folded,
    input logic [1:0] paced,
    input logic [1:0] bad
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) assume (rst_n == !init_q);
  logic ph_q;                          // 0: send, 1: receive
  always @(posedge clk) ph_q <= rst_n && !ph_q;

  localparam int AW = $clog2(DEPTH);
  typedef struct packed {
    logic        v;
    logic [23:0] hdr;
    logic [4:0]  id;                   // payload identity: number of the payload at its source
  } flit_t;
  flit_t [1:0][LAT:0] pipe_q;          // [node that sent it][age]
  logic [1:0]         enq, ev_err;
  logic [1:0][4:0]    sent_q, got_q;

  for (genvar n = 0; n < 2; n++) begin : g_n
    localparam int M = 1 - n;
    logic [1:0]            src;
    logic [AW-1:0]         idx;
    logic [23:0]           hdr;
    logic [DEPTH-1:0][4:0] buf_q;      // replay buffer: payload identities
    logic                  evt;
    assign evt = ph_q && pipe_q[M][LAT-1].v;
    dl_llr #(.DEPTH(DEPTH), .REPLAY_LIMIT(REPLAY_LIMIT), .ACK_TIMEOUT(1000)) u_llr (
        .clk, .rst_n, .flush(1'b0),
        .rx_evt(evt), .rx_rdy(), .rx_bad(bad[n]), .rx_hdr(pipe_q[M][LAT-1].hdr), .rx_enq(enq[n]),
        .tx_dec(rst_n && !ph_q), .tx_new_group(1'b1), .stage_valid(stage_valid[n]),
        .folded(folded[n]), .paced(paced[n]),
        .dec_src(src), .dec_idx(idx), .dec_hdr(hdr), .dec_seq(), .timed_out(), .st_rx_replay(), .st_ambiguous(),
        .st_unacked(), .ev_replay(), .ev_req(), .ev_err(ev_err[n]));
    always @(posedge clk) begin
      if (!rst_n) begin
        pipe_q[n] <= '0;
        sent_q[n] <= '0;
        got_q[n]  <= '0;
      end else if (!ph_q) begin
        pipe_q[n] <= {pipe_q[n][LAT-1:0], 1'b1, hdr, src == 2'd2 ? buf_q[idx] : sent_q[n]};
        if (src == 2'd1) begin
          buf_q[idx] <= sent_q[n];
          sent_q[n]  <= sent_q[n] + 5'd1;
        end
      end else if (enq[n]) begin
        got_q[n] <= got_q[n] + 5'd1;
      end
    end
    always @(*) begin
      if (!init_q && rst_n) begin
        p_in_order : assert (!(evt && enq[n]) || pipe_q[M][LAT-1].id == got_q[n]);
        p_no_ghost : assert (!(evt && enq[n]) || got_q[n] != sent_q[M]);
        p_no_reject : assert (!(evt && ev_err[n]));
      end
    end
  end
  always @(*) if (!init_q && rst_n) c_recovered : cover (got_q[1] == 5'd3 && g_n[0].u_llr.ign_q != 0);
endmodule
