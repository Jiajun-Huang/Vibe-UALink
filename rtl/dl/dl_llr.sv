// Link level replay state and rules (DL spec 2.6), one DL port. Mirrors dv/model/ualink/dl/llr.py.
//
// Rx side: one received-flit event at a time (rx_evt / rx_bad / rx_hdr) runs the Rx Ingress,
// Ack / Replay Request and Enqueuing rules (2.6.6.2 - 2.6.6.4); rx_enq says the flit is the next
// in-order payload flit. Tx side: at the start of every Tx flit (tx_dec) the Tx Source and Tx
// Scheduling rules (2.6.6.5 - 2.6.6.7) pick the source (NOP / new built flit / replay entry) and the
// 24-bit flit header. An Rx event is not taken (rx_rdy = 0) in a cycle with a Tx decision, so the
// two rule sets never update shared state together. Sequence numbers run 1..511 (dl_notes D3).
//
// The replay buffer itself (flit beats) lives in dl_tx; this block keeps its pointers: entry i
// (0 = oldest, sequence Rx_last_ack + 1 + i) is at index head + i.
//
// Link Folding (2.6.6.11, dl_notes D28): an entry created while the link was folded is marked. While `paced`
// is set, a NOP follows every replay of a marked entry, so these go out at half the full-width rate. The NOP
// repeats the number of the flit replayed last, so it is in sequence at the receiver.
module dl_llr
  import ualink_pkg::*;
#(
    parameter int DEPTH        = 16,      // Tx replay buffer entries (power of 2, <= 128)
    parameter int REPLAY_LIMIT = 50,      // Rx_replay_limit (2.6.4.6)
    parameter int ACK_TIMEOUT  = 200000,  // Tx_ack_time_out in flit times (2.6.5.8)
    localparam int AW          = $clog2(DEPTH)
) (
    input  logic          clk,
    input  logic          rst_n,
    input  logic          flush,          // DL Fault / Idle: replay logic in its initial state
    // received flits
    input  logic          rx_evt,
    output logic          rx_rdy,         // rx_evt is taken this cycle
    input  logic          rx_bad,         // CRC / FEC / PL bad-flit
    input  logic [23:0]   rx_hdr,
    output logic          rx_enq,         // with rx_evt && rx_rdy: in-order payload flit, unpack it
    // transmitted flits
    input  logic          tx_dec,         // a Tx flit starts now
    input  logic          tx_new_group,   // ... and it starts a code-word group
    input  logic          stage_valid,    // a built payload flit is waiting
    input  logic          folded,         // the link is not at its full width (0 without Link Resiliency)
    input  logic          paced,          // flits decided now may go out at full width
    output logic [1:0]    dec_src,        // 0 NOP, 1 built flit (new entry), 2 replay entry
    output logic [AW-1:0] dec_idx,        // replay-buffer index read (2) or written (1)
    output logic [23:0]   dec_hdr,
    output logic [8:0]    dec_seq,        // the flit's full sequence number (NOP: Tx_last_seq), dl_resil fillers
    // status
    output logic          timed_out,      // Tx_ack_counter reached 0 (2.6.6.8): DL Idle
    output logic          st_rx_replay,
    output logic          st_ambiguous,
    output logic [AW:0]   st_unacked,
    output logic          ev_replay,      // a replay was started (statistics)
    output logic          ev_req,         // a Replay Request flit was sent
    output logic          ev_err          // dropped command/explicit flit with sequence 0, or ignored Ack/Req
);
  localparam int SRC_NOP = 0, SRC_NEW = 1, SRC_RPY = 2;
  if ((1 << AW) != DEPTH || DEPTH > 128 || DEPTH < 2) begin : g_bad_depth
    $error("dl_llr: DEPTH must be a power of 2 in 2..128");
  end

  // ------------------------------------------------------------------ state (2.6.4, 2.6.5)
  logic [8:0]  rx_last_seq_calc_q, rx_last_ack_q, req_seq_q, tx_last_seq_q;
  logic [2:0]  bad_q, ecnt_q;
  logic [7:0]  unexp_q;
  logic [3:0]  ign_q;
  logic [1:0]  req_cnt_q;
  logic        amb_q, rx_replay_q, tx_replay_q, first_q, grp_used_q, to_q;
  logic [23:0] ack_ctr_q;
  logic [AW-1:0] head_q;
  logic [AW:0]   cnt_q, next_q;     // entries; next entry to replay (0..cnt)
  logic [DEPTH-1:0] fold_q;         // entry was created at a folded width
  logic        stg_fold_q;          // the waiting built flit may have been packed at a folded width
  logic        gap_q;               // the next Tx flit is a NOP (2.6.6.11)

  function automatic logic [8:0] seq_add(logic [8:0] a, int n);   // a + n on the 1..511 ring
    int t;
    t = (int'(a) - 1 + n) % 511;
    return 9'(t + 1);
  endfunction
  function automatic int m511(int x);
    int t;
    t = x % 511;
    return t < 0 ? t + 511 : t;
  endfunction

  // ------------------------------------------------------------------ next state
  logic        proc, bad;
  logic [23:0] hdr;
  logic [8:0]  n_last, n_ack, n_reqseq, n_txlast;
  logic [2:0]  n_bad, n_ecnt;
  logic [7:0]  n_unexp;
  logic [3:0]  n_ign;
  logic [1:0]  n_reqcnt;
  logic        n_amb, n_rxrep, n_txrep, n_first, n_grp, n_to;
  logic [23:0] n_ackctr;
  logic [AW-1:0] n_head;
  logic [AW:0]   n_cnt, n_next;
  logic [8:0]  seq;
  logic        pl, expl, rsvd, drop, rpy_src, pend, n_gap;
  logic [2:0]  op;
  logic [8:0]  a, calc;
  logic [3:0]  d;
  int          n;

  assign rx_rdy = !tx_dec;
  assign proc   = rx_evt && !tx_dec;
  assign bad    = rx_bad;
  assign hdr    = rx_hdr;
  assign pend   = tx_replay_q && next_q < cnt_q;

  always_comb begin
    n_last = rx_last_seq_calc_q;  n_ack = rx_last_ack_q;   n_reqseq = req_seq_q;  n_txlast = tx_last_seq_q;
    n_bad  = bad_q;               n_ecnt = ecnt_q;         n_unexp = unexp_q;     n_ign = ign_q;
    n_reqcnt = req_cnt_q;         n_amb = amb_q;           n_rxrep = rx_replay_q; n_txrep = tx_replay_q;
    n_first = first_q;            n_grp = grp_used_q;      n_to = to_q;           n_ackctr = ack_ctr_q;
    n_head = head_q;              n_cnt = cnt_q;           n_next = next_q;      n_gap = gap_q;
    rx_enq = 1'b0;  dec_src = 2'(SRC_NOP);  dec_idx = '0;  dec_hdr = '0;
    ev_replay = 1'b0;  ev_req = 1'b0;  ev_err = 1'b0;
    seq = '0;  pl = 1'b0;  expl = 1'b0;  rsvd = 1'b0;  drop = 1'b0;  rpy_src = 1'b0;
    op = '0;  a = '0;  calc = '0;  d = '0;  n = 0;

    if (proc) begin
      // ---------------- 2.6.6.2 Rx Ingress Rules
      n_ign = (ign_q == 4'd0) ? 4'd0 : ign_q - 4'd1;
      op   = hdr[23:21];
      pl   = hdr[20];
      expl = op == DL_OP_ORG || op == DL_OP_RPY;
      rsvd = op > DL_OP_REQ || (!pl && op == DL_OP_RPY);
      if (bad || rsvd) begin
        n_bad = (bad_q == 3'd7) ? 3'd7 : bad_q + 3'd1;
        if (n_bad >= 3'd7) n_amb = 1'b1;
        if (rx_replay_q) begin
          n_unexp = (unexp_q == 8'hFF) ? 8'hFF : unexp_q + 8'd1;
          if (int'(n_unexp) >= REPLAY_LIMIT) begin
            n_reqcnt = 2'd3;
            n_unexp  = '0;
          end
        end
      end else begin
        // ---------------- 2.6.6.3 Ack and Replay Request processing
        if (!expl) begin
          a = hdr[19:11];
          if (a == 9'd0) begin
            drop   = 1'b1;
            ev_err = 1'b1;
          end else if (op == DL_OP_REQ) begin
            if (n_ign == 4'd0) begin
              if (m511(int'(a) - int'(rx_last_ack_q) - 1) <= 254 && m511(int'(tx_last_seq_q) - int'(a)) <= 254) begin
                n_txrep   = 1'b1;
                n_first   = 1'b1;
                n_ign     = 4'd12;
                n_next    = (AW + 1)'(m511(int'(a) - int'(rx_last_ack_q) - 1));
                ev_replay = 1'b1;
              end else begin
                ev_err = 1'b1;
              end
            end
          end else if (op == DL_OP_ACK) begin
            if (m511(int'(a) - int'(rx_last_ack_q)) <= 255 && m511(int'(tx_last_seq_q) - int'(a)) <= 255) begin
              n = m511(int'(a) - int'(rx_last_ack_q));
              n_ack  = a;
              n_head = head_q + AW'(n);
              n_cnt  = cnt_q - (AW + 1)'(n);
              n_next = (int'(next_q) > n) ? next_q - (AW + 1)'(n) : '0;
              if (tx_replay_q && n > int'(next_q)) n_first = 1'b1;   // skipped acked flits (dl_notes D14)
              if (n != 0) n_ackctr = 24'(ACK_TIMEOUT);
            end else begin
              ev_err = 1'b1;
            end
          end
        end else if (hdr[16:8] == 9'd0) begin
          drop   = 1'b1;
          ev_err = 1'b1;
        end
        // ---------------- 2.6.6.4 Rx Enqueuing Rules
        if (!drop) begin
          if (expl) begin
            calc = hdr[16:8];
          end else begin
            d = {1'b0, hdr[10:8] - rx_last_seq_calc_q[2:0]};
            if (d == 4'd0 && pl) d = 4'd8;
            calc = rx_last_seq_calc_q + 9'(d);       // % 512
          end
          if (expl || (!amb_q && !rx_replay_q)) begin
            if ((!pl && calc == rx_last_seq_calc_q) || (pl && calc == seq_add(rx_last_seq_calc_q, 1))) begin
              rx_enq  = pl;
              n_unexp = '0;
              n_last  = calc;
              n_rxrep = 1'b0;
              n_amb   = 1'b0;
              n_bad   = '0;
            end else if (!rx_replay_q) begin
              n_reqcnt = 2'd3;
              n_rxrep  = 1'b1;
              n_unexp  = '0;
            end else begin
              n_unexp = (unexp_q == 8'hFF) ? 8'hFF : unexp_q + 8'd1;
              if (int'(n_unexp) >= REPLAY_LIMIT) begin
                n_reqcnt = 2'd3;
                n_unexp  = '0;
              end
            end
          end else if (rx_replay_q) begin
            n_unexp = (unexp_q == 8'hFF) ? 8'hFF : unexp_q + 8'd1;
            if (int'(n_unexp) >= REPLAY_LIMIT) begin
              n_reqcnt = 2'd3;
              n_unexp  = '0;
            end
          end
        end
      end
    end else if (tx_dec) begin
      if (tx_new_group) n_grp = 1'b0;
      // ---------------- 2.6.6.6 Tx Source Flit Rules
      n_gap = 1'b0;
      if (gap_q) begin
        // 2.6.6.11: a NOP after a replayed flit of a folded width; what is left of the replay goes on after it
        n_txrep = pend;
        seq     = pend ? seq_add(rx_last_ack_q, int'(next_q)) : tx_last_seq_q;
      end else if (pend) begin
        dec_src = 2'(SRC_RPY);
        dec_idx = head_q + AW'(next_q);
        seq     = seq_add(rx_last_ack_q, int'(next_q) + 1);
        rpy_src = 1'b1;
        n_gap   = paced && fold_q[dec_idx];
        n_next  = next_q + 1'b1;
        if (n_next >= cnt_q) n_txrep = 1'b0;
      end else begin
        n_txrep = 1'b0;
        // 2.6.6.5 Tx Enqueue Rules (Tx_replay is now 0)
        if (stage_valid && int'(cnt_q) < DEPTH && int'(cnt_q) < 255) begin
          dec_src  = 2'(SRC_NEW);
          dec_idx  = head_q + AW'(cnt_q);
          seq      = seq_add(tx_last_seq_q, 1);
          n_txlast = seq;
          n_cnt    = cnt_q + 1'b1;
          if (cnt_q == '0) n_ackctr = 24'(ACK_TIMEOUT);   // dl_notes D7
        end else begin
          seq = tx_last_seq_q;
        end
      end
      pl = dec_src != 2'(SRC_NOP);
      // ---------------- 2.6.6.7 Tx Scheduling
      n_ecnt = (ecnt_q == 3'd0) ? 3'd0 : ecnt_q - 3'd1;
      if (first_q) begin
        n_first = 1'b0;
        n_ecnt  = 3'd7;
        dec_hdr = {rpy_src ? DL_OP_RPY : DL_OP_ORG, pl, 3'b000, seq, 8'h00};   // dl_notes D13
      end else if (n_ecnt == 3'd0) begin
        n_ecnt  = 3'd7;
        dec_hdr = {rpy_src ? DL_OP_RPY : DL_OP_ORG, pl, 3'b000, seq, 8'h00};   // dl_notes D13
      end else if (req_cnt_q != 2'd0 && !n_grp) begin
        if (req_cnt_q == 2'd3) n_reqseq = seq_add(rx_last_seq_calc_q, 1);
        n_reqcnt = req_cnt_q - 2'd1;
        n_grp    = 1'b1;
        ev_req   = 1'b1;
        dec_hdr  = {DL_OP_REQ, pl, n_reqseq, seq[2:0], 8'h00};
      end else begin
        dec_hdr  = {DL_OP_ACK, pl, rx_last_seq_calc_q, seq[2:0], 8'h00};
      end
      // ---------------- 2.6.6.8 Tx forward progress
      if (n_cnt != '0) begin
        n_ackctr = (n_ackctr == 24'd0) ? 24'd0 : n_ackctr - 24'd1;
        if (n_ackctr == 24'd0) n_to = 1'b1;
      end
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n || flush) begin
      rx_last_seq_calc_q <= 9'h1FF;  rx_last_ack_q <= 9'h1FF;  req_seq_q <= '0;  tx_last_seq_q <= 9'h1FF;
      bad_q <= '0;  ecnt_q <= 3'd7;  unexp_q <= '0;  ign_q <= '0;  req_cnt_q <= '0;
      amb_q <= 1'b0;  rx_replay_q <= 1'b0;  tx_replay_q <= 1'b0;  first_q <= 1'b0;  grp_used_q <= 1'b0;
      to_q <= 1'b0;  ack_ctr_q <= '0;  head_q <= '0;  cnt_q <= '0;  next_q <= '0;
      fold_q <= '0;  stg_fold_q <= 1'b0;  gap_q <= 1'b0;
    end else begin
      rx_last_seq_calc_q <= n_last;  rx_last_ack_q <= n_ack;  req_seq_q <= n_reqseq;  tx_last_seq_q <= n_txlast;
      bad_q <= n_bad;  ecnt_q <= n_ecnt;  unexp_q <= n_unexp;  ign_q <= n_ign;  req_cnt_q <= n_reqcnt;
      amb_q <= n_amb;  rx_replay_q <= n_rxrep;  tx_replay_q <= n_txrep;  first_q <= n_first;  grp_used_q <= n_grp;
      to_q <= n_to;  ack_ctr_q <= n_ackctr;  head_q <= n_head;  cnt_q <= n_cnt;  next_q <= n_next;
      gap_q <= n_gap;
      if (tx_dec && dec_src == 2'(SRC_NEW)) fold_q[dec_idx] <= folded || stg_fold_q;
      if (folded) stg_fold_q <= 1'b1;
      else if (tx_dec && dec_src == 2'(SRC_NEW)) stg_fold_q <= 1'b0;
    end
  end

  assign timed_out    = to_q;
  assign dec_seq      = seq;
  assign st_rx_replay = rx_replay_q;
  assign st_ambiguous = amb_q;
  assign st_unacked   = cnt_q;
  logic unused;
  assign unused = ^hdr[7:0];

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n && !flush) begin
      a_cnt_range : assert (int'(cnt_q) <= DEPTH && next_q <= cnt_q);
    end
  end
`endif
endmodule
