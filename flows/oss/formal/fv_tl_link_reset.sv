// Formal harness: the gates around the TL at a link reset and in Drop Mode (CS 3.1.3, 3.1.4.3; ras_notes A11).
//
// upli_drop_gate, with free traffic, close and kill (kill also clears what is behind the gate):
//   p_pair     while the gate passes beats, requests and data behind it match those in front of it
//   p_whole    while it drops, nothing behind it waits for a part of a write
//   p_rd_*     the same for the beats of a Read Response
// Not covered: a data beat the source never delivers (the gate gives up after 256 cycles); assumed away here.
// tl_rx_gate, with a receiver that is cut off at any time (kill):
//   p_whole_wr  the data of every write passed on is all here or passed on too: no write is cut off, whatever kill does
//   p_beats     its beats are the ones received for it: never more, and none left over
//   p_burst    a Read Response burst keeps its tag and length to the end, and has Last on its last beat only
module fv_tl_link_reset
  import ualink_pkg::*;
(
    input logic           clk,
    input logic           rst_n,
    input logic           close,
    input logic           kill,
    input logic           req_v,
    input logic           orig_v,
    input logic           rd_v,
    input logic           wr_v,
    input logic     [2:0] nb,
    input logic     [1:0] rd_nb,
    input logic           req_r,
    input logic           orig_r,
    input logic           rd_r,
    input logic           wr_r,
    input logic           is_wr,
    input logic    [10:0] tag
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);
  always @(*) if (!init_q) assume (rst_n);
  always @(*) assume (nb <= 3'd4);
  logic on;
  assign on = !init_q;

  // ------------------------------------------------------------------ upli_drop_gate
  logic d_req_r, d_orig_r, d_rd_r, d_wr_r, o_req_v, o_orig_v, o_rd_v, o_wr_v;
  logic [2:0] dropped;
  upli_drop_gate u_drop (
      .clk, .rst_n, .close, .kill, .in_req_v(req_v), .in_req_r(d_req_r), .in_req_nb(nb), .in_orig_v(orig_v),
      .in_orig_r(d_orig_r), .in_rd_v(rd_v), .in_rd_r(d_rd_r), .in_rd_nb(rd_nb), .in_wr_v(wr_v), .in_wr_r(d_wr_r),
      .out_req_v(o_req_v), .out_req_r(req_r), .out_orig_v(o_orig_v), .out_orig_r(orig_r), .out_rd_v(o_rd_v),
      .out_rd_r(rd_r), .out_wr_v(o_wr_v), .out_wr_r(wr_r), .dropped);
  always @(*) assume (!u_drop.q_lost);
  // data beats may run ahead of or behind the requests by a bounded amount
  always @(*) assume (u_drop.bal_q < 100 && u_drop.bal_q > -100);
  logic signed [9:0] s_bal_q;            // what is behind the gate: beats of its requests - its data beats
  logic [1:0]        s_rem_q;
  always @(posedge clk) begin
    if (!rst_n || kill) begin
      s_bal_q <= '0;
      s_rem_q <= '0;
    end else begin
      s_bal_q <= s_bal_q + ((o_req_v && req_r) ? 10'(nb) : 10'sd0) - ((o_orig_v && orig_r) ? 10'sd1 : 10'sd0);
      if (o_rd_v && rd_r) s_rem_q <= (s_rem_q == 2'd0) ? rd_nb : s_rem_q - 2'd1;
    end
  end
  always @(*) begin
    if (on) begin
      p_pair     : assert (u_drop.q_st || s_bal_q == u_drop.bal_q);
      p_whole    : assert (!u_drop.q_st || s_bal_q == 0);
      p_rd_pair  : assert (u_drop.r_st || s_rem_q == u_drop.rem_q);
      p_rd_whole : assert (!u_drop.r_st || s_rem_q == 0);
      p_kill     : assert (!kill || !(o_req_v || o_orig_v || o_rd_v || o_wr_v));
      p_wr       : assert (!close || !o_wr_v);
    end
  end

  // ------------------------------------------------------------------ tl_rx_gate
  upli_req_t      i_req, r_req;
  upli_origdata_t i_orig, r_orig;
  upli_rdrsp_t    i_rd, r_rd;
  logic           i_req_r, i_orig_r, i_rd_r, i_wr_r, r_req_v, r_orig_v, r_rd_v, r_wr_v;
  logic [1:0]     t_rem_q, i_rem_q, t_nb_q, i_off_q;   // Read Response bursts: behind and in front of the gate
  logic [10:0]    t_tag_q;
  always_comb begin
    i_req            = '0;
    i_req.cmd        = is_wr ? REQ_CMD_WRITE_FULL : REQ_CMD_READ;
    i_req.num_beats  = nb[1:0];
    i_req.tag        = tag;
    i_orig           = '0;
    i_rd             = '0;
    i_rd.tag         = (i_rem_q != 0) ? t_tag_q : tag;
    i_rd.num_beats   = (i_rem_q != 0) ? t_nb_q : rd_nb;
    i_rd.offset      = (i_rem_q != 0) ? i_off_q : 2'd0;
    i_rd.last        = (i_rem_q != 0) ? i_rem_q == 1 : rd_nb == 0;
  end
  tl_rx_gate u_rx (
      .clk, .rst_n, .kill, .in_req_v(req_v), .in_req_r(i_req_r), .in_req(i_req), .in_orig_v(orig_v), .in_orig_r(i_orig_r),
      .in_orig(i_orig), .in_rd_v(rd_v), .in_rd_r(i_rd_r), .in_rd(i_rd), .in_wr_v(wr_v), .in_wr_r(i_wr_r),
      .out_req_v(r_req_v), .out_req_r(req_r), .out_req(r_req), .out_orig_v(r_orig_v), .out_orig_r(orig_r),
      .out_orig(r_orig), .out_rd_v(r_rd_v), .out_rd_r(rd_r), .out_rd(r_rd), .out_wr_v(r_wr_v), .out_wr_r(wr_r));

  // beats of the requests passed on - beats passed on
  int   owed_q;
  logic r_wr;
  assign r_wr = r_req.cmd == REQ_CMD_WRITE_FULL;
  always @(posedge clk) begin
    if (!rst_n) begin
      owed_q  <= 0;
      t_rem_q <= '0;
      i_rem_q <= '0;
      t_nb_q  <= '0;
      t_tag_q <= '0;
      i_off_q <= '0;
    end else begin
      owed_q <= owed_q + ((r_req_v && req_r && r_wr) ? int'(r_req.num_beats) + 1 : 0) - ((r_orig_v && orig_r) ? 1 : 0);
      if (kill) i_rem_q <= '0;
      else if (rd_v && i_rd_r) begin
        i_rem_q <= (i_rem_q == 0) ? rd_nb : i_rem_q - 2'd1;
        i_off_q <= i_rd.offset + 2'd1;
      end
      if (r_rd_v && rd_r) begin
        t_rem_q <= (t_rem_q == 0) ? r_rd.num_beats : t_rem_q - 2'd1;
        if (t_rem_q == 0) begin
          t_nb_q  <= r_rd.num_beats;
          t_tag_q <= r_rd.tag;
        end
      end
    end
  end
  int         sum;                       // beats of the complete writes still held
  logic [2:0] n_cm, n_rq;
  logic [3:0] n_dcm, n_d;
  assign n_cm  = u_rx.r_cm_q - u_rx.r_rd_q;
  assign n_rq  = u_rx.r_wr_q - u_rx.r_rd_q;
  assign n_dcm = u_rx.d_cm_q - u_rx.d_rd_q;
  assign n_d   = u_rx.d_wr_q - u_rx.d_rd_q;
  always_comb begin
    sum = 0;
    for (int i = 0; i < 4; i++) begin
      if (i < int'(n_cm) && u_rx.rmem[2'(u_rx.r_rd_q[1:0] + 2'(i))].cmd == REQ_CMD_WRITE_FULL)
        sum = sum + int'(u_rx.rmem[2'(u_rx.r_rd_q[1:0] + 2'(i))].num_beats) + 1;
    end
  end
  always @(*) begin
    if (on) begin
      p_whole_wr  : assert (owed_q <= int'(n_dcm));
      p_beats     : assert (int'(n_dcm) == owed_q + sum);
      h_ptr       : assert (n_cm <= n_rq && n_rq <= 4 && n_dcm <= n_d && n_d <= 8 && int'(n_d) == int'(n_dcm) + int'(u_rx.idx_q));
      p_burst     : assert (!r_rd_v || t_rem_q == 0 || (r_rd.tag == t_tag_q && r_rd.num_beats == t_nb_q));
      p_rd_last   : assert (!r_rd_v || r_rd.last == (t_rem_q == 0 ? r_rd.num_beats == 0 : t_rem_q == 1));
      p_rd_err    : assert (!(r_rd_v && u_rx.rfill) || r_rd.data_error);
      p_killed    : assert (!kill || !(r_wr_v || i_req_r || i_orig_r || i_rd_r || i_wr_r));
      h_rem       : assert (u_rx.rem_q == t_rem_q && (u_rx.rfill_q || i_rem_q == t_rem_q) && (!u_rx.rfill_q || i_rem_q == 0));
      h_idx       : assert (u_rx.idx_q == 0 || (u_rx.wait_v && u_rx.w_cmd == REQ_CMD_WRITE_FULL && u_rx.idx_q <= u_rx.w_nb));
      h_rfill     : assert (!u_rx.rfill_q || t_rem_q != 0);
      h_last      : assert (t_rem_q == 0 || (u_rx.rl_q.tag == t_tag_q && u_rx.rl_q.num_beats == t_nb_q));
      c_cut       : cover (kill && u_rx.idx_q == 2 && n_cm == 1);
      c_two       : cover (n_d == 8 && r_req_v && r_wr);
      c_rfill     : cover (r_rd_v && rd_r && u_rx.rfill_q && r_rd.last);
      c_resync    : cover (u_drop.q_sync && u_drop.bal_q == 1 && orig_v);
      c_finish    : cover (u_drop.q_fin && u_drop.bal_q == -1 && o_req_v && req_r);
    end
  end
  for (genvar i = 0; i < 4; i++) begin : g_cmd      // a held request is one of the two kinds driven here
    logic [5:0] c;
    assign c = u_rx.rmem[2'(u_rx.r_rd_q[1:0] + 2'(i))].cmd;
    always @(*) if (on && i < int'(n_rq)) h_cmd : assert (c == REQ_CMD_WRITE_FULL || c == REQ_CMD_READ);
  end
endmodule
