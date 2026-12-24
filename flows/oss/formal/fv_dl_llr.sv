// Formal harness: link level replay of one DL port (DL spec 2.6.3 - 2.6.6) against a model written from the
// spec rules, with an arbitrary peer: received headers, bad flits, transmit timing and pending payload are free.
//
// The model keeps plain sequence numbers (last accepted, last sent, last acknowledged, next to replay); the
// design keeps buffer pointers and counts. Interpretations: dl_notes D3 (511 wraps to 1), D7, D13, D14.
// Proven by k-induction:
//   Rx  a flit is enqueued exactly when 2.6.6.4 accepts it: a payload flit, good, next in sequence, and with an
//       explicit header while the receiver is ambiguous (7 bad flits) or waits for a replay
//   Tx  a new flit takes the next number and a free entry; a NOP takes none; a replay resends the requested
//       number onwards, each entry under the number it was first sent with; acknowledged flits never go again
//   Tx  header: op, Ack / Replay Request number, 3 copies per request, an explicit header at least every 7th flit
//   Tx  a NOP follows each replay of a flit created at a folded width while the link may be at full width, and
//       only then does a NOP interrupt a replay (2.6.6.11, D28)
//   the Ack timeout fires exactly when due (2.6.6.8)
module fv_dl_llr
  import ualink_pkg::*;
#(
    parameter int DEPTH        = 4,
    parameter int REPLAY_LIMIT = 5,
    parameter int ACK_TIMEOUT  = 6,
    localparam int AW          = $clog2(DEPTH)
) (
    input logic        clk,
    input logic        rst_n,
    input logic        flush,
    input logic        rx_evt,
    input logic        rx_bad,
    input logic [23:0] rx_hdr,
    input logic        tx_dec,
    input logic        tx_new_group,
    input logic        stage_valid,
    input logic        folded,
    input logic        paced
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);

  logic          rx_rdy, rx_enq, timed_out, st_rx_replay, st_ambiguous, ev_replay, ev_req, ev_err;
  logic [1:0]    dec_src;
  logic [AW-1:0] dec_idx;
  logic [23:0]   dec_hdr;
  logic [8:0]    dec_seq;
  logic [AW:0]   st_unacked;
  dl_llr #(.DEPTH(DEPTH), .REPLAY_LIMIT(REPLAY_LIMIT), .ACK_TIMEOUT(ACK_TIMEOUT)) u_dut (
      .clk, .rst_n, .flush, .rx_evt, .rx_rdy, .rx_bad, .rx_hdr, .rx_enq, .tx_dec, .tx_new_group, .stage_valid,
      .folded, .paced, .dec_src, .dec_idx, .dec_hdr, .dec_seq, .timed_out, .st_rx_replay, .st_ambiguous, .st_unacked,
      .ev_replay, .ev_req, .ev_err);

  // sequence numbers 1..511; 511 is followed by 1
  function automatic logic [8:0] nxt(logic [8:0] s);
    return s == 9'd511 ? 9'd1 : s + 9'd1;
  endfunction
  function automatic logic [9:0] dst(logic [8:0] from, logic [8:0] to);   // steps from -> to
    return to >= from ? {1'b0, to} - {1'b0, from} : {1'b0, to} + 10'd511 - {1'b0, from};
  endfunction

  // ---------------------------------------------------------------- received flit (Tables 2-16, 2-17)
  logic [2:0] op;
  logic       pl, expl, good, zero;
  logic [8:0] num;                     // ackReqSeq or flitSeqNo
  assign op   = rx_hdr[23:21];
  assign pl   = rx_hdr[20];
  assign expl = op == 3'b000 || op == 3'b001;
  assign num  = expl ? rx_hdr[16:8] : rx_hdr[19:11];
  assign good = !rx_bad && !op[2] && !(op == 3'b001 && !pl);
  assign zero = num == 9'd0;

  // ---------------------------------------------------------------- Rx model
  logic [8:0] r_last_q;                // last accepted number (Rx_last_seq_calc)
  logic [2:0] r_bad_q;
  logic       r_amb_q, r_rep_q;
  int         r_unexp_q;
  logic [1:0] r_req_q;                 // Replay Request copies left (Tx_replay_req_count)
  logic [2:0] step;
  logic [9:0] cmd_seq;
  logic       in_seq, trusted, accept, unexp, resend;
  assign step    = rx_hdr[10:8] - r_last_q[2:0];
  assign cmd_seq = {1'b0, r_last_q} + ((step == 3'd0 && pl) ? 10'd8 : {7'd0, step});   // % 512 below
  assign in_seq  = (expl ? num : cmd_seq[8:0]) == (pl ? nxt(r_last_q) : r_last_q);
  assign trusted = expl || (!r_amb_q && !r_rep_q);
  assign accept  = good && !zero && trusted && in_seq;
  assign unexp   = r_rep_q && !accept && !(good && zero);                 // counts towards Rx_replay_limit
  assign resend  = unexp && r_unexp_q + 1 >= REPLAY_LIMIT;

  // ---------------------------------------------------------------- Tx model
  logic [8:0] t_last_q, t_ack_q, t_next_q, t_reqseq_q;   // last sent, last acknowledged, next to replay
  logic       t_rep_q, t_first_q, t_grp_q, t_to_q;
  int         t_ign_q, t_since_q, t_wait_q;              // ignore window, flits since an explicit one, Ack wait
  logic       t_gap_q, t_stg_q;        // a NOP is due; the waiting flit may have been packed at a folded width
  logic [DEPTH-1:0] ent_f_q;           // entry created at a folded width
  logic [9:0] unacked;
  logic       ack_ok, req_ok, left_rp, pend, is_new, is_exp, is_req;
  assign unacked = dst(t_ack_q, t_last_q);
  assign ack_ok  = good && !expl && !zero && op == 3'b010 && dst(t_ack_q, num) <= unacked;
  assign req_ok  = good && !expl && !zero && op == 3'b011 && t_ign_q <= 1
                   && dst(t_ack_q, num) != 10'd0 && dst(t_ack_q, num) <= unacked;
  assign left_rp = t_rep_q && t_next_q != nxt(t_last_q);
  assign pend    = left_rp && !t_gap_q;
  assign is_new  = !left_rp && !t_gap_q && stage_valid && unacked < 10'(DEPTH);
  assign is_exp  = t_first_q || t_since_q == 6;
  assign is_req  = !is_exp && r_req_q != 2'd0 && (tx_new_group || !t_grp_q);

  always @(posedge clk) begin
    if (!rst_n || flush) begin
      r_last_q   <= 9'h1FF;
      r_bad_q    <= '0;
      r_amb_q    <= 1'b0;
      r_rep_q    <= 1'b0;
      r_unexp_q  <= 0;
      r_req_q    <= '0;
      t_last_q   <= 9'h1FF;
      t_ack_q    <= 9'h1FF;
      t_next_q   <= 9'd1;
      t_reqseq_q <= '0;
      t_rep_q    <= 1'b0;
      t_first_q  <= 1'b0;
      t_grp_q    <= 1'b0;
      t_to_q     <= 1'b0;
      t_ign_q    <= 0;
      t_since_q  <= 0;
      t_wait_q   <= 0;
      t_gap_q    <= 1'b0;
    end else if (rx_evt && !tx_dec) begin
      if (t_ign_q != 0) t_ign_q <= t_ign_q - 1;
      if (!good) begin
        if (r_bad_q != 3'd7) r_bad_q <= r_bad_q + 3'd1;
        if (r_bad_q >= 3'd6) r_amb_q <= 1'b1;
      end
      if (accept) begin
        if (pl) r_last_q <= nxt(r_last_q);
        r_bad_q   <= '0;
        r_amb_q   <= 1'b0;
        r_rep_q   <= 1'b0;
        r_unexp_q <= 0;
      end else if (unexp) begin
        r_unexp_q <= resend ? 0 : r_unexp_q + 1;
        if (resend) r_req_q <= 2'd3;
      end else if (good && !zero && trusted) begin
        r_rep_q   <= 1'b1;
        r_unexp_q <= 0;
        r_req_q   <= 2'd3;
      end
      if (ack_ok) begin
        t_ack_q <= num;
        if (dst(t_ack_q, num) >= dst(t_ack_q, t_next_q) && t_rep_q) begin
          t_next_q  <= nxt(num);       // flits acknowledged before they were sent again (D14)
          t_first_q <= 1'b1;
        end
        if (num != t_ack_q) t_wait_q <= 0;
      end
      if (req_ok) begin
        t_rep_q   <= 1'b1;
        t_next_q  <= num;
        t_first_q <= 1'b1;
        t_ign_q   <= 12;
      end
    end else if (tx_dec) begin
      if (pend) t_next_q <= nxt(t_next_q);
      if (!left_rp || (pend && t_next_q == t_last_q)) t_rep_q <= 1'b0;
      t_gap_q <= pend && paced && ent_f_q[dec_idx];
      if (is_new) t_last_q <= nxt(t_last_q);
      t_first_q <= 1'b0;
      t_since_q <= is_exp ? 0 : t_since_q + 1;
      t_grp_q   <= is_req || (t_grp_q && !tx_new_group);
      if (is_req) begin
        r_req_q <= r_req_q - 2'd1;
        if (r_req_q == 2'd3) t_reqseq_q <= nxt(r_last_q);
      end
      if (unacked != 10'd0 || is_new) begin
        t_wait_q <= (unacked == 10'd0) ? 1 : t_wait_q + 1;
        if (unacked != 10'd0 && t_wait_q + 1 >= ACK_TIMEOUT) t_to_q <= 1'b1;
      end
    end
  end

  // the number each replay-buffer entry was first sent with
  logic [DEPTH-1:0][8:0] ent_q;
  always @(posedge clk) if (tx_dec && dec_src == 2'd1) ent_q[dec_idx] <= dec_seq;
  always @(posedge clk) begin
    if (!rst_n || flush) t_stg_q <= 1'b0;
    else if (folded || (tx_dec && dec_src == 2'd1)) t_stg_q <= folded;
    if (!rst_n || flush) ent_f_q <= '0;
    else if (tx_dec && dec_src == 2'd1) ent_f_q[dec_idx] <= folded || t_stg_q;
  end

  // the number sent before this one within the replay: what a NOP between two replayed flits repeats
  function automatic logic [8:0] prv(logic [8:0] s);
    return s == 9'd1 ? 9'd511 : s - 9'd1;
  endfunction

  // ---------------------------------------------------------------- properties
  logic [8:0] exp_seq;
  assign exp_seq = pend ? t_next_q : (left_rp ? prv(t_next_q) : (is_new ? nxt(t_last_q) : t_last_q));
  logic on;
  assign on = !init_q && rst_n && !flush;
  always @(*) begin
    if (on) begin
      p_enq : assert (rx_enq == (rx_evt && !tx_dec && accept && pl));
      p_rx_state : assert (st_rx_replay == r_rep_q && st_ambiguous == r_amb_q);
      p_unacked : assert (10'(st_unacked) == unacked && unacked <= 10'(DEPTH));
      p_timeout : assert (timed_out == t_to_q);
      p_take : assert (rx_rdy == !tx_dec);
      if (tx_dec) begin
        p_src : assert (dec_src == (pend ? 2'd2 : (is_new ? 2'd1 : 2'd0)));
        p_seq : assert (dec_seq == exp_seq);
        p_pace : assert (!t_gap_q || (dec_src == 2'd0 && !dec_hdr[20]));
        p_entry : assert (dec_src != 2'd2 || ent_q[dec_idx] == dec_seq);
        p_payload : assert (dec_hdr[20] == (dec_src != 2'd0));
        p_explicit : assert (!is_exp || (dec_hdr[23:21] == (pend ? 3'b001 : 3'b000) && dec_hdr[16:8] == exp_seq));
        p_request : assert (!is_req || (dec_hdr[23:21] == 3'b011 && dec_hdr[10:8] == exp_seq[2:0]
            && dec_hdr[19:11] == (r_req_q == 2'd3 ? nxt(r_last_q) : t_reqseq_q)));
        p_ack : assert (is_exp || is_req || (dec_hdr[23:21] == 3'b010 && dec_hdr[10:8] == exp_seq[2:0]
            && dec_hdr[19:11] == r_last_q));
      end
    end
  end

  // ---------------------------------------------------------------- helper invariants
  logic [9:0] left;                    // entries before the next one to replay
  assign left = dst(t_ack_q, t_next_q) - 10'd1;
  always @(*) begin
    if (on) begin
      h_rx : assert (u_dut.rx_last_seq_calc_q == r_last_q && u_dut.bad_q == r_bad_q && int'(u_dut.unexp_q) == r_unexp_q
                     && u_dut.req_cnt_q == r_req_q && r_unexp_q >= 0 && r_unexp_q < REPLAY_LIMIT);
      h_tx : assert (u_dut.tx_last_seq_q == t_last_q && u_dut.rx_last_ack_q == t_ack_q && u_dut.tx_replay_q == t_rep_q
                     && u_dut.first_q == t_first_q && int'(u_dut.ign_q) == t_ign_q);
      h_sched : assert (int'(u_dut.ecnt_q) == 7 - t_since_q && t_since_q >= 0 && t_since_q <= 6
                        && u_dut.grp_used_q == t_grp_q && (r_req_q == 2'd0 || r_req_q == 2'd3 || u_dut.req_seq_q == t_reqseq_q));
      h_fold : assert (u_dut.gap_q == t_gap_q && u_dut.stg_fold_q == t_stg_q && u_dut.fold_q == ent_f_q);
      h_num : assert (r_last_q != 0 && t_last_q != 0 && t_ack_q != 0 && t_next_q != 0);
      h_next : assert (!t_rep_q || (left <= unacked && 10'(u_dut.next_q) == left));
      h_wait : assert (unacked == 10'd0 || t_to_q || (t_wait_q >= 0 && t_wait_q < ACK_TIMEOUT
                       && int'(u_dut.ack_ctr_q) == ACK_TIMEOUT - t_wait_q));
    end
  end
  for (genvar i = 0; i < DEPTH; i++) begin : g_ent
    always @(*) begin
      if (on && 10'(i) < unacked)
        h_ent : assert (dst(t_ack_q, ent_q[u_dut.head_q + AW'(unsigned'(i))]) == 10'(i) + 10'd1
                        && ent_q[u_dut.head_q + AW'(unsigned'(i))] != 0);
    end
  end

  always @(*) begin
    if (on) begin
      c_replay3 : cover (tx_dec && dec_src == 2'd2 && dec_seq == 9'd3 && t_ack_q == 9'd1);
      c_paced : cover (tx_dec && t_gap_q && left_rp && dec_seq == 9'd2);
      c_resync : cover (rx_enq && r_amb_q && r_last_q != 9'h1FF);
      c_req_again : cover (resend && rx_evt && !tx_dec && r_req_q == 2'd0);
    end
  end
endmodule
