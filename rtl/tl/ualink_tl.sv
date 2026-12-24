// One UALink Transaction Layer (spec chapter 5): tl_tx + tl_rx; AUTH = UALinkSec authentication mode.
//
// The Rx queue sizes are the credits this TL advertises: tl_tx sends them as FC fields
// after reset, then Initial Credit Release Complete (5.8). tl_rx passes the credits the
// peer grants (fc_add) and the credits it frees as UPLI drains it (cr_ret) to tl_tx.
// The receive side never back-pressures the link (5.7).
module ualink_tl
  import ualink_pkg::*;
#(
    parameter int ROW_BITS   = 4,    // address cache rows = 2**ROW_BITS; equal at both ends
    parameter int REQ_Q      = 8,    // Rx request headers  (Request CMD credits)
    parameter int RSP_Q      = 8,    // Rx responses        (Response CMD credits)
    parameter int REQ_DATA   = 16,   // Rx OrigData beats   (Request Data credits)
    parameter int RSP_DATA   = 16,   // Rx read-data beats  (Response Data credits)
    parameter int TX_REQ     = 8,    // Tx queue depths
    parameter int TX_ORIG    = 16,
    parameter int TX_RSP     = 16,
    parameter int TX_RD           = 16,
    parameter bit AUTH            = 1'b0, // UALinkSec authentication mode (AuthTags HFs)
    parameter bit TX_CACHE_BY_SRC = 1'b0, // CS 5.5: 0 = DSTACCID, 1 = SRCACCID
    parameter bit RX_CACHE_BY_SRC = 1'b0,
    parameter bit SHARED_DATA_BUF = 1'b0
) (
    input  logic             clk,
    input  logic             rst_n,
    // local Originator / Completer -> link
    input  logic             tx_req_valid,
    output logic             tx_req_ready,
    input  upli_req_t        tx_req,
    input  logic             tx_orig_valid,
    output logic             tx_orig_ready,
    input  upli_origdata_t   tx_orig,
    input  logic             tx_rdrsp_valid,
    output logic             tx_rdrsp_ready,
    input  upli_rdrsp_t      tx_rdrsp,
    input  logic             tx_wrrsp_valid,
    output logic             tx_wrrsp_ready,
    input  upli_wrrsp_t      tx_wrrsp,
    // link -> local Completer / Originator
    output logic             rx_req_valid,
    input  logic             rx_req_ready,
    output upli_req_t        rx_req,
    output logic             rx_orig_valid,
    input  logic             rx_orig_ready,
    output upli_origdata_t   rx_orig,
    output logic             rx_rdrsp_valid,
    input  logic             rx_rdrsp_ready,
    output upli_rdrsp_t      rx_rdrsp,
    output logic             rx_wrrsp_valid,
    input  logic             rx_wrrsp_ready,
    output upli_wrrsp_t      rx_wrrsp,
    // flits to / from the DL
    output logic             tx_flit_valid,
    input  logic             tx_flit_ready,
    output logic [511:0]     tx_flit,
    output logic             tx_flit_m0,
    output logic             tx_flit_m1,
    input  logic             rx_flit_valid,
    input  logic [511:0]     rx_flit,
    input  logic             rx_flit_m0,
    input  logic             rx_flit_m1,
    // status
    output logic [1:0]       msg_valid,
    output logic [1:0][255:0] msg_hf,
    output logic             peer_init_done,
    output logic [9:0]       err
);
  tl_fc_add_t fc_add;
  tl_cr_ret_t cr_ret;
  logic       peer_shared_data;

  tl_tx #(
      .REQ_DEPTH(TX_REQ), .ORIG_DEPTH(TX_ORIG), .RSP_DEPTH(TX_RSP), .RD_DEPTH(TX_RD), .ROW_BITS(ROW_BITS),
      .INIT_REQ_CMD(REQ_Q), .INIT_RSP_CMD(RSP_Q), .INIT_REQ_DATA(REQ_DATA), .INIT_RSP_DATA(RSP_DATA),
      .AUTH(AUTH), .CACHE_BY_SRC(TX_CACHE_BY_SRC), .SHARED_DATA_BUF(SHARED_DATA_BUF)
  ) u_tx (
      .clk, .rst_n,
      .req_valid(tx_req_valid), .req_ready(tx_req_ready), .req(tx_req),
      .orig_valid(tx_orig_valid), .orig_ready(tx_orig_ready), .orig(tx_orig),
      .rdrsp_valid(tx_rdrsp_valid), .rdrsp_ready(tx_rdrsp_ready), .rdrsp(tx_rdrsp),
      .wrrsp_valid(tx_wrrsp_valid), .wrrsp_ready(tx_wrrsp_ready), .wrrsp(tx_wrrsp),
      .fc_add, .cr_ret, .peer_shared_data,
      .flit_valid(tx_flit_valid), .flit_ready(tx_flit_ready), .flit(tx_flit),
      .flit_m0(tx_flit_m0), .flit_m1(tx_flit_m1)
  );

  /* verilator lint_off PINCONNECTEMPTY */
  tl_rx #(
      .ROW_BITS(ROW_BITS), .REQ_Q(REQ_Q), .RSP_Q(RSP_Q), .REQ_DATA(REQ_DATA), .RSP_DATA(RSP_DATA),
      .AUTH(AUTH), .CACHE_BY_SRC(RX_CACHE_BY_SRC), .SHARED_DATA_BUF(SHARED_DATA_BUF)
  ) u_rx (
      .clk, .rst_n,
      .flit_valid(rx_flit_valid), .flit_ready(), .flit(rx_flit), .flit_m0(rx_flit_m0), .flit_m1(rx_flit_m1),
      .req_valid(rx_req_valid), .req_ready(rx_req_ready), .req(rx_req),
      .orig_valid(rx_orig_valid), .orig_ready(rx_orig_ready), .orig(rx_orig),
      .rdrsp_valid(rx_rdrsp_valid), .rdrsp_ready(rx_rdrsp_ready), .rdrsp(rx_rdrsp),
      .wrrsp_valid(rx_wrrsp_valid), .wrrsp_ready(rx_wrrsp_ready), .wrrsp(rx_wrrsp),
      .msg_valid, .msg_hf, .fc_add, .cr_ret, .peer_init_done, .peer_shared_data, .err
  );
  /* verilator lint_on PINCONNECTEMPTY */
endmodule
