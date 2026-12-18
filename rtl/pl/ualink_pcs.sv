// PCS + RS-FEC below the RS for NPL PLs on the RS's TDM interface (DL/PL 3.3, 3.4; pcs_notes P1-P10).
//
// RS side: the RS-PCS interface of ualink_rs (one word of 8 64B/66B blocks per cycle, tagged with its PL).
// PMA side: one 544-bit word per cycle, tagged with its PL (10 words per RS(544, 514) codeword, bit 0 first
// on the wire). A PL is one serial lane (100G/200G per lane, single FEC lane): no lane distribution, no
// codeword interleave (Table 3-4 1-way), no symbol multiplexing (P10). pma_rx_sd is the PMA's signal detect.
// Each PMA word of a PL leaves (or each RS word arrives) the cycle after its input.
module ualink_pcs
  import rs_pkg::*;
  import pcs_pkg::*;
#(
    parameter int NPL        = 1,
    parameter int AM_PERIOD  = 4096,
    parameter int RAM_PERIOD = 32
) (
    input  logic                  clk,
    input  logic                  rst_n,
    // RS -> PCS
    input  logic                  pcs_tx_valid,
    input  logic [1:0]            pcs_tx_port_id,
    input  blk_t [7:0]            pcs_tx_blk,
    input  logic                  pcs_tx_flit_start,
    input  logic                  pcs_tx_am,
    // PCS -> RS
    output logic                  pcs_rx_valid,
    output logic [1:0]            pcs_rx_port_id,
    output logic [3:0]            pcs_rx_n,
    output blk_t [7:0]            pcs_rx_blk,
    // PCS -> PMA
    output logic                  pma_tx_valid,
    output logic [1:0]            pma_tx_port_id,
    output logic [WB-1:0]         pma_tx_data,
    // PMA -> PCS
    input  logic                  pma_rx_valid,
    input  logic [1:0]            pma_rx_port_id,
    input  logic [WB-1:0]         pma_rx_data,
    input  logic [NPL-1:0]        pma_rx_sd,
    // status (saturating counters, cleared by fec_cnt_clr)
    input  logic                  fec_cnt_clr,
    output logic [NPL-1:0]        pcs_lock,
    output logic [NPL-1:0][31:0]  fec_corr_cw,
    output logic [NPL-1:0][31:0]  fec_uncorr_cw,
    output logic [NPL-1:0][31:0]  fec_corr_sym
);
  logic [NPL-1:0]          t_v, r_v, c_done, c_corr, c_unc;
  logic [NPL-1:0][WB-1:0]  t_d;
  blk_t [NPL-1:0][7:0]     r_b;
  logic [NPL-1:0][4:0]     c_ns;
  logic [1:0]              tq_q, rq_q;

  for (genvar q = 0; q < NPL; q++) begin : g_pl
    pcs_tx_lane u_tx (
        .clk, .rst_n, .en(pcs_tx_valid && pcs_tx_port_id == 2'(q)), .blk(pcs_tx_blk),
        .flit_start(pcs_tx_flit_start), .am(pcs_tx_am), .pma_valid(t_v[q]), .pma_data(t_d[q])
    );
    pcs_rx_lane #(.AM_PERIOD(AM_PERIOD), .RAM_PERIOD(RAM_PERIOD)) u_rx (
        .clk, .rst_n, .en(pma_rx_valid && pma_rx_port_id == 2'(q)), .din(pma_rx_data), .sd(pma_rx_sd[q]),
        .out_valid(r_v[q]), .out_blk(r_b[q]), .lock(pcs_lock[q]), .cw_done(c_done[q]), .cw_corr(c_corr[q]),
        .cw_uncorr(c_unc[q]), .cw_nsym(c_ns[q])
    );
    always_ff @(posedge clk) begin
      if (!rst_n || fec_cnt_clr) begin
        fec_corr_cw[q]   <= '0;
        fec_uncorr_cw[q] <= '0;
        fec_corr_sym[q]  <= '0;
      end else if (c_done[q]) begin
        if (c_corr[q] && fec_corr_cw[q] != '1) fec_corr_cw[q] <= fec_corr_cw[q] + 1'b1;
        if (c_unc[q] && fec_uncorr_cw[q] != '1) fec_uncorr_cw[q] <= fec_uncorr_cw[q] + 1'b1;
        if (fec_corr_sym[q] < 32'hFFFF_FFE0) fec_corr_sym[q] <= fec_corr_sym[q] + 32'(c_ns[q]);
      end
    end
  end

  always_ff @(posedge clk) begin
    tq_q <= pcs_tx_port_id;
    rq_q <= pma_rx_port_id;
  end

  // one word per cycle on each side: the lane whose word was in last cycle answers
  always_comb begin
    pma_tx_valid   = |t_v;
    pma_tx_port_id = tq_q;
    pma_tx_data    = '0;
    pcs_rx_valid   = |r_v;
    pcs_rx_port_id = rq_q;
    pcs_rx_n       = (|r_v) ? 4'd8 : 4'd0;
    pcs_rx_blk     = '0;
    for (int q = 0; q < NPL; q++) begin
      if (t_v[q]) pma_tx_data = t_d[q];
      if (r_v[q]) pcs_rx_blk = r_b[q];
    end
  end
endmodule
