// TL loopback: accelerators A and B, each a ualink_tl (tl_tx + tl_rx), flits crossed
// over. A's Originator talks to B's Completer and vice versa; all UPLI sides are cocotb.
// <x>_tx_stall models DL back-pressure on the flits that leave side <x>. The Rx buffers
// are small (parameters below), so TL credits throttle the traffic.
`define TL_SIDE_PORTS(x) \
    input  logic                       x``_req_valid,      \
    output logic                       x``_req_ready,      \
    input  ualink_pkg::upli_req_t      x``_req,            \
    input  logic                       x``_orig_valid,     \
    output logic                       x``_orig_ready,     \
    input  ualink_pkg::upli_origdata_t x``_orig,           \
    input  logic                       x``_rdrsp_valid,    \
    output logic                       x``_rdrsp_ready,    \
    input  ualink_pkg::upli_rdrsp_t    x``_rdrsp,          \
    input  logic                       x``_wrrsp_valid,    \
    output logic                       x``_wrrsp_ready,    \
    input  ualink_pkg::upli_wrrsp_t    x``_wrrsp,          \
    output logic                       x``_in_req_valid,   \
    input  logic                       x``_in_req_ready,   \
    output ualink_pkg::upli_req_t      x``_in_req,         \
    output logic                       x``_in_orig_valid,  \
    input  logic                       x``_in_orig_ready,  \
    output ualink_pkg::upli_origdata_t x``_in_orig,        \
    output logic                       x``_in_rdrsp_valid, \
    input  logic                       x``_in_rdrsp_ready, \
    output ualink_pkg::upli_rdrsp_t    x``_in_rdrsp,       \
    output logic                       x``_in_wrrsp_valid, \
    input  logic                       x``_in_wrrsp_ready, \
    output ualink_pkg::upli_wrrsp_t    x``_in_wrrsp,       \
    input  logic                       x``_tx_stall,       \
    output logic                       x``_tx_fire,        \
    output logic [1:0]                 x``_msg_valid,      \
    output logic                       x``_init_done,      \
    output logic [9:0]                 x``_err

`define TL_SIDE_DECL(x) \
  logic             x``_tx_valid; \
  logic [511:0]     x``_tx_flit;  \
  logic             x``_tx_m0;    \
  logic             x``_tx_m1;    \
  logic [1:0][255:0] x``_msg_hf

`define TL_SIDE_INST(x, y) \
  assign x``_tx_fire = x``_tx_valid && !x``_tx_stall; \
  ualink_tl #(.REQ_Q(4), .RSP_Q(4), .REQ_DATA(8), .RSP_DATA(8), .AUTH(AUTH)) u_``x ( \
      .clk, .rst_n, \
      .tx_req_valid(x``_req_valid), .tx_req_ready(x``_req_ready), .tx_req(x``_req), \
      .tx_orig_valid(x``_orig_valid), .tx_orig_ready(x``_orig_ready), .tx_orig(x``_orig), \
      .tx_rdrsp_valid(x``_rdrsp_valid), .tx_rdrsp_ready(x``_rdrsp_ready), .tx_rdrsp(x``_rdrsp), \
      .tx_wrrsp_valid(x``_wrrsp_valid), .tx_wrrsp_ready(x``_wrrsp_ready), .tx_wrrsp(x``_wrrsp), \
      .rx_req_valid(x``_in_req_valid), .rx_req_ready(x``_in_req_ready), .rx_req(x``_in_req), \
      .rx_orig_valid(x``_in_orig_valid), .rx_orig_ready(x``_in_orig_ready), .rx_orig(x``_in_orig), \
      .rx_rdrsp_valid(x``_in_rdrsp_valid), .rx_rdrsp_ready(x``_in_rdrsp_ready), .rx_rdrsp(x``_in_rdrsp), \
      .rx_wrrsp_valid(x``_in_wrrsp_valid), .rx_wrrsp_ready(x``_in_wrrsp_ready), .rx_wrrsp(x``_in_wrrsp), \
      .tx_flit_valid(x``_tx_valid), .tx_flit_ready(!x``_tx_stall), .tx_flit(x``_tx_flit), \
      .tx_flit_m0(x``_tx_m0), .tx_flit_m1(x``_tx_m1), \
      .rx_flit_valid(y``_tx_valid && !y``_tx_stall), .rx_flit(y``_tx_flit), \
      .rx_flit_m0(y``_tx_m0), .rx_flit_m1(y``_tx_m1), \
      .msg_valid(x``_msg_valid), .msg_hf(x``_msg_hf), .peer_init_done(x``_init_done), .err(x``_err))

module tb_tl_loop #(
    parameter bit AUTH = 1'b0
) (
    input logic clk,
    input logic rst_n,
    `TL_SIDE_PORTS(a),
    `TL_SIDE_PORTS(b)
);
  `TL_SIDE_DECL(a);
  `TL_SIDE_DECL(b);
  `TL_SIDE_INST(a, b);
  `TL_SIDE_INST(b, a);
endmodule
