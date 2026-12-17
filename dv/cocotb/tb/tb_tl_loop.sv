// M4 loopback: accelerators A and B, each a tl_tx + tl_rx pair, flits crossed over.
// A's Originator talks to B's Completer and vice versa; all UPLI sides are cocotb.
// <x>_tx_stall models DL back-pressure on the flits that leave side <x>.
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
    output logic                       x``_msg_valid,      \
    output logic [7:0]                 x``_err

`define TL_SIDE_DECL(x) \
  logic         x``_tx_valid; \
  logic         x``_tx_ready; \
  logic         x``_rx_ready; \
  logic [511:0] x``_tx_flit;  \
  logic         x``_tx_m0;    \
  logic         x``_tx_m1;    \
  logic [255:0] x``_msg_hf

`define TL_SIDE_INST(x, y) \
  assign x``_tx_ready = y``_rx_ready && !x``_tx_stall; \
  assign x``_tx_fire  = x``_tx_valid && x``_tx_ready;  \
  tl_tx u_``x``_tx ( \
      .clk, .rst_n, \
      .req_valid(x``_req_valid), .req_ready(x``_req_ready), .req(x``_req), \
      .orig_valid(x``_orig_valid), .orig_ready(x``_orig_ready), .orig(x``_orig), \
      .rdrsp_valid(x``_rdrsp_valid), .rdrsp_ready(x``_rdrsp_ready), .rdrsp(x``_rdrsp), \
      .wrrsp_valid(x``_wrrsp_valid), .wrrsp_ready(x``_wrrsp_ready), .wrrsp(x``_wrrsp), \
      .flit_valid(x``_tx_valid), .flit_ready(x``_tx_ready), .flit(x``_tx_flit), \
      .flit_m0(x``_tx_m0), .flit_m1(x``_tx_m1)); \
  tl_rx u_``x``_rx ( \
      .clk, .rst_n, \
      .flit_valid(y``_tx_valid && !y``_tx_stall), .flit_ready(x``_rx_ready), \
      .flit(y``_tx_flit), .flit_m0(y``_tx_m0), .flit_m1(y``_tx_m1), \
      .req_valid(x``_in_req_valid), .req_ready(x``_in_req_ready), .req(x``_in_req), \
      .orig_valid(x``_in_orig_valid), .orig_ready(x``_in_orig_ready), .orig(x``_in_orig), \
      .rdrsp_valid(x``_in_rdrsp_valid), .rdrsp_ready(x``_in_rdrsp_ready), .rdrsp(x``_in_rdrsp), \
      .wrrsp_valid(x``_in_wrrsp_valid), .wrrsp_ready(x``_in_wrrsp_ready), .wrrsp(x``_in_wrrsp), \
      .msg_valid(x``_msg_valid), .msg_hf(x``_msg_hf), .err(x``_err))

module tb_tl_loop (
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
