// Drop gate for one port and one direction of UPLI streams (valid/ready), used for TL Drop Mode (CS 3.1.3) and
// for a link reset (CS 3.1.4.3, ras_notes A11). It drops whole transactions only: whatever is behind it never
// sees a write without all its data, data without its request, or part of a multi-beat Read Response.
//
//   close  drop from the next transaction boundary on. A transaction that is partly through is finished first
//   kill   drop at once: what is behind the gate forgets everything (it is being reset)
//   When both are low again, the rest of a transaction whose first part was dropped is dropped too.
//
// Requests and data beats are separate streams in the same order, and either may be ahead. bal_q = data beats
// of the requests taken so far - data beats taken so far. A transaction being finished may never get the rest (a
// beat with a parity error was dropped in front of the gate): after 256 cycles without it the gate gives up and drops.
module upli_drop_gate (
    input  logic       clk,
    input  logic       rst_n,
    input  logic       close,
    input  logic       kill,
    // from the source
    input  logic       in_req_v,
    output logic       in_req_r,
    input  logic [2:0] in_req_nb,       // data beats of the request at the head, 0 for none
    input  logic       in_orig_v,
    output logic       in_orig_r,
    input  logic       in_rd_v,
    output logic       in_rd_r,
    input  logic [1:0] in_rd_nb,        // NumBeats of the Read Response
    input  logic       in_wr_v,
    output logic       in_wr_r,
    // to the sink
    output logic       out_req_v,
    input  logic       out_req_r,
    output logic       out_orig_v,
    input  logic       out_orig_r,
    output logic       out_rd_v,
    input  logic       out_rd_r,
    output logic       out_wr_v,
    input  logic       out_wr_r,
    output logic [2:0] dropped          // beats dropped this cycle
);
  logic signed [9:0] bal_q, bal_n, need;
  logic              q_st, q_drop, q_sync, q_fin;    // requests and data
  logic [7:0]        wait_q;                         // cycles without the beat that is needed
  logic              q_lost;
  logic              req_go, orig_go, req_ko, orig_ko;
  assign q_drop = kill || (close && (q_st || bal_q == 10'sd0));
  assign q_sync = q_st && !close && !kill && bal_q != 10'sd0;
  assign q_fin  = close && !q_drop;
  assign need   = 10'(in_req_nb);
  assign q_lost = q_fin && wait_q == 8'hFF;
  always_comb begin
    req_go  = 1'b0;
    orig_go = 1'b0;
    req_ko  = q_drop;
    orig_ko = q_drop;
    if (q_sync) begin
      req_ko  = bal_q < 10'sd0;
      orig_ko = bal_q > 10'sd0;
    end else if (q_fin) begin
      // owed data goes on; data that is ahead gets its request, and the rest of that request's data with it
      req_go  = bal_q < 10'sd0;
      orig_go = bal_q > 10'sd0 || (in_req_v && bal_q + need > 10'sd0);
    end else if (!q_drop) begin
      req_go  = 1'b1;
      orig_go = 1'b1;
    end
  end
  assign out_req_v  = in_req_v && req_go;
  assign out_orig_v = in_orig_v && orig_go;
  assign in_req_r   = req_ko || (req_go && out_req_r);
  assign in_orig_r  = orig_ko || (orig_go && out_orig_r);
  assign bal_n      = bal_q + ((in_req_v && in_req_r) ? need : 10'sd0) - ((in_orig_v && in_orig_r) ? 10'sd1 : 10'sd0);

  // Read Responses: beats left of the burst
  logic [1:0] rem_q;
  logic       r_st, r_drop, r_sync;
  assign r_drop   = kill || (close && (r_st || rem_q == 2'd0));
  assign r_sync   = r_st && !close && !kill && rem_q != 2'd0;
  assign out_rd_v = in_rd_v && !r_drop && !r_sync;
  assign in_rd_r  = r_drop || r_sync || out_rd_r;
  assign out_wr_v = in_wr_v && !close && !kill;
  assign in_wr_r  = close || kill || out_wr_r;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      bal_q <= '0;
      wait_q <= '0;
      q_st  <= 1'b0;
      rem_q <= '0;
      r_st  <= 1'b0;
    end else begin
      bal_q  <= q_lost ? 10'sd0 : bal_n;
      wait_q <= (q_fin && !out_req_v && !out_orig_v) ? wait_q + 8'd1 : 8'd0;
      q_st   <= q_drop || q_lost || (q_sync && bal_n != 10'sd0);
      if (in_rd_v && in_rd_r) rem_q <= (rem_q == 2'd0) ? in_rd_nb : rem_q - 2'd1;
      r_st  <= r_drop || (r_sync && !(in_rd_v && rem_q == 2'd1));
    end
  end

  assign dropped = 3'(in_req_v && req_ko) + 3'(in_orig_v && orig_ko) + 3'(in_rd_v && (r_drop || r_sync))
                 + 3'(in_wr_v && (close || kill));
endmodule
