// Receive side of a port over a link reset (CS 3.1.4.3, ras_notes A11), between tl_rx and what takes its beats.
//
// A link reset (kill) also resets the TL, and what it has received only in part never gets the rest. So that nothing
// behind waits for it, or takes beats of the next session for it:
//   writes          a write (or atomic) is passed on once all its data beats are here. At a link reset the one still
//                   incomplete is dropped with the requests behind it; it had not been seen by anybody
//   Read Responses  are not held. The missing beats of a burst that was partly passed on are made up: zero data,
//                   marked with RdRspDataError
module tl_rx_gate
  import ualink_pkg::*;
(
    input  logic           clk,
    input  logic           rst_n,
    input  logic           kill,
    // from tl_rx
    input  logic           in_req_v,
    output logic           in_req_r,
    input  upli_req_t      in_req,
    input  logic           in_orig_v,
    output logic           in_orig_r,
    input  upli_origdata_t in_orig,
    input  logic           in_rd_v,
    output logic           in_rd_r,
    input  upli_rdrsp_t    in_rd,
    input  logic           in_wr_v,
    output logic           in_wr_r,
    // onwards
    output logic           out_req_v,
    input  logic           out_req_r,
    output upli_req_t      out_req,
    output logic           out_orig_v,
    input  logic           out_orig_r,
    output upli_origdata_t out_orig,
    output logic           out_rd_v,
    input  logic           out_rd_r,
    output upli_rdrsp_t    out_rd,
    output logic           out_wr_v,
    input  logic           out_wr_r
);
  localparam int RQ = 4;                // requests
  localparam int DQ = 8;                // data beats: two whole writes
  localparam int RW = $clog2(RQ);
  localparam int DW = $clog2(DQ);

  // ------------------------------------------------------------------ requests and their data
  // [rd, cm) complete: may go on; at cm the oldest write that still waits for data; [cm, wr) wait behind it
  upli_req_t      rmem [RQ];
  upli_origdata_t dmem [DQ];
  logic [RW:0]    r_wr_q, r_cm_q, r_rd_q;
  logic [DW:0]    d_wr_q, d_cm_q, d_rd_q;
  logic [1:0]     idx_q;                // beats of the write at cm received so far
  logic           wait_v, in_data, in_last, push, dpush;
  logic [5:0]     w_cmd;                // the request at cm
  logic [1:0]     w_nb;
  function automatic logic has_data(logic [5:0] cmd);
    return req_cmd_data_kind(cmd) inside {REQ_DATA_WRITE, REQ_DATA_ATOMIC};
  endfunction
  assign in_data   = has_data(in_req.cmd);
  assign wait_v    = r_cm_q != r_wr_q;
  assign w_cmd     = rmem[r_cm_q[RW-1:0]].cmd;
  assign w_nb      = rmem[r_cm_q[RW-1:0]].num_beats;
  assign in_req_r  = !kill && (r_wr_q - r_rd_q) != (RW + 1)'(RQ);
  assign in_orig_r = !kill && wait_v && has_data(w_cmd) && (d_wr_q - d_rd_q) != (DW + 1)'(DQ);
  assign push      = in_req_v && in_req_r;
  assign dpush     = in_orig_v && in_orig_r;
  assign in_last   = dpush && idx_q == w_nb;

  assign out_req_v  = r_rd_q != r_cm_q;
  assign out_req    = rmem[r_rd_q[RW-1:0]];
  assign out_orig_v = d_rd_q != d_cm_q;
  assign out_orig   = dmem[d_rd_q[DW-1:0]];

  always_ff @(posedge clk) begin
    if (push) rmem[r_wr_q[RW-1:0]] <= in_req;
    if (dpush) dmem[d_wr_q[DW-1:0]] <= in_orig;
    if (!rst_n) begin
      r_wr_q <= '0;
      r_cm_q <= '0;
      r_rd_q <= '0;
      d_wr_q <= '0;
      d_cm_q <= '0;
      d_rd_q <= '0;
      idx_q  <= '0;
    end else begin
      if (out_req_v && out_req_r) r_rd_q <= r_rd_q + 1'b1;
      if (out_orig_v && out_orig_r) d_rd_q <= d_rd_q + 1'b1;
      if (kill) begin
        r_wr_q <= r_cm_q;
        d_wr_q <= d_cm_q;
        idx_q  <= '0;
      end else begin
        if (push) r_wr_q <= r_wr_q + 1'b1;
        if (dpush) begin
          d_wr_q <= d_wr_q + 1'b1;
          idx_q  <= in_last ? 2'd0 : idx_q + 2'd1;
        end
        if (in_last) d_cm_q <= d_wr_q + 1'b1;
        // complete: its last beat, or no data needed
        if (in_last || (wait_v && !has_data(w_cmd)) || (!wait_v && push && !in_data)) r_cm_q <= r_cm_q + 1'b1;
      end
    end
  end

  // ------------------------------------------------------------------ Read Responses
  logic [1:0]  rem_q;
  logic        rfill, rfill_q;
  upli_rdrsp_t rl_q;                    // the last beat, without its data
  assign rfill    = rem_q != 2'd0 && (kill || rfill_q);
  assign out_rd_v = rfill || (in_rd_v && !kill);
  assign in_rd_r  = !rfill && !kill && out_rd_r;
  always_comb begin
    out_rd = in_rd;
    if (rfill) begin
      out_rd            = rl_q;
      out_rd.offset     = rl_q.offset + 2'd1;
      out_rd.last       = rem_q == 2'd1;
      out_rd.data_error = 1'b1;
    end
  end

  assign out_wr_v = in_wr_v && !kill;
  assign in_wr_r  = out_wr_r && !kill;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      rem_q   <= '0;
      rfill_q <= 1'b0;
      rl_q    <= '0;
    end else begin
      if (out_rd_v && out_rd_r) begin
        rem_q     <= (rem_q == 2'd0) ? out_rd.num_beats : rem_q - 2'd1;
        rl_q      <= out_rd;
        rl_q.data <= '0;
      end
      rfill_q <= rfill && !(out_rd_r && rem_q == 2'd1);
    end
  end
endmodule
