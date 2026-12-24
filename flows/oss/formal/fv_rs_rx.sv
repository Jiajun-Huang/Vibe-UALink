// Formal harness: receive Reconciliation Sublayer, one port (DL/PL spec 3.2.6, 3.2.8; rs_notes R9 - R12).
//
// Free: every 64B/66B block, how many arrive per word (0..8), Link Resiliency (static). Assumed: at most one
// word per DL slot, as the PCS delivers them.
// Proven by k-induction:
//   3.2.8  a data block outside a data flit starts one; its 80 blocks go to the DL in order, unchanged, ten
//          beats, start on the first; rx_pd_data_err after the last beat exactly if a block was not data (R11).
//          Followed with one watched block, chosen freely.
//   R12    only a Local Fault drops beats, and then the rest of that flit
//   3.2.6  link_fault follows the 802.3 81.3.4 state diagram with the three UALink changes
//   App. B Local Fault is reported in every slot it is present; no other event then
module fv_rs_rx
  import rs_pkg::*;
#(
    parameter int MODE = 0,            // 0: the proof. 1: full words, a DL slot each cycle. 2: also only Idle
                                       // blocks, except a sequence or Idle first in the word; p_link_fault alone
    parameter bit LF_SPEC = 1'b1       // 0: without p_link_fault and the helpers about the link_fault state
) (
    input logic       clk,
    input logic       rst_n,
    input logic       in_valid,
    input logic [3:0] in_n,
    input blk_t [7:0] in_blk,
    input logic       cfg_resil,
    input logic       slot,
    input logic       pick,            // watch block pick_i of this word
    input logic [2:0] pick_i
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);
  logic resil_q, busy_q;
  always @(posedge clk) begin
    resil_q <= cfg_resil;
    busy_q  <= rst_n && ((busy_q && !slot) || in_valid);     // a word since the last slot
  end
  always @(*) begin
    assume (in_n <= 4'd8);
    if (!init_q) assume (cfg_resil == resil_q);
    if (busy_q && !slot) assume (!in_valid);
    if (MODE != 0) assume (in_valid && in_n == 4'd8 && slot);
    if (MODE == 2) begin
      assume (in_blk[0] == {SH_CTRL, P_IDLE} || in_blk[0] == {SH_CTRL, P_LF} || in_blk[0] == {SH_CTRL, P_RF});
      for (int i = 1; i < 8; i++) assume (in_blk[i] == {SH_CTRL, P_IDLE});
    end
  end

  logic         pd_valid, pd_flit_start, pd_data_err, idle_rx, err;
  logic [511:0] pd_data;
  logic [3:0]   pd_link_event;
  logic [1:0]   link_fault;
  rs_rx u_dut (.*);

  // ---------------------------------------------------------------- data flits (3.2.8)
  int          pos_q, pos_n;            // blocks of the current data flit so far, 0: not in one
  logic        bad_q, bad_n;            // ... one of them was not a data block
  int          occ_q, npush;            // blocks received and not yet given to the DL
  logic        w_q, w_n;                // watched block: waiting for its beat
  int          wpos_q, wpos_n, wah_q, wah_n;   // its position in the flit; blocks ahead of it
  logic [63:0] wp_q, wp_n;
  logic        wbad_q, wbad_n;
  logic        pop;
  assign pop = slot && occ_q >= 8;
  always @(*) begin
    pos_n  = pos_q;
    bad_n  = bad_q;
    npush  = 0;
    w_n    = w_q;
    wpos_n = wpos_q;
    wah_n  = wah_q;
    wp_n   = wp_q;
    wbad_n = wbad_q;
    for (int i = 0; i < 8; i++) begin
      if (in_valid && i < int'(in_n) && (pos_n != 0 || in_blk[i].sh == 2'b01)) begin
        bad_n = (pos_n != 0 && bad_n) || in_blk[i].sh != 2'b01;
        if (pick && int'(pick_i) == i && !w_q) begin
          w_n    = 1'b1;
          wpos_n = pos_n;
          wah_n  = occ_q + npush;
          wp_n   = in_blk[i].sh == 2'b01 ? in_blk[i].p : 64'd0;
          wbad_n = bad_n;
        end
        npush = npush + 1;
        pos_n = pos_n == 79 ? 0 : pos_n + 1;
      end
    end
  end

  logic drop_q, drop;                   // this flit lost a beat to a Local Fault
  logic e_exp_q, e_bad_q, e_any_q;      // the watched block was the last of a delivered flit
  assign drop = link_fault == LF_LOCAL || (!pd_flit_start && drop_q);
  always @(posedge clk) begin
    if (!rst_n) begin
      pos_q   <= 0;
      bad_q   <= 1'b0;
      occ_q   <= 0;
      w_q     <= 1'b0;
      wpos_q  <= 0;
      wah_q   <= 0;
      wp_q    <= '0;
      wbad_q  <= 1'b0;
      drop_q  <= 1'b0;
      e_exp_q <= 1'b0;
      e_any_q <= 1'b0;
      e_bad_q <= 1'b0;
    end else begin
      pos_q  <= pos_n;
      bad_q  <= bad_n;
      occ_q  <= occ_q + npush - (pop ? 8 : 0);
      w_q    <= w_n && !(pop && w_q && wah_q < 8);
      wpos_q <= wpos_n;
      wah_q  <= wah_n - (pop ? 8 : 0);
      wp_q   <= wp_n;
      wbad_q <= wbad_n;
      if (slot) begin
        e_any_q <= pop && w_q && wah_q == 7;
        e_exp_q <= pop && w_q && wah_q == 7 && wpos_q == 79 && !drop;
        e_bad_q <= wbad_q;
      end
      if (pop) drop_q <= drop;
    end
  end

  logic [63:0] lane;                    // the watched block's place in the beat (R2: first byte on top)
  always @(*) for (int j = 0; j < 8; j++) lane[8*j +: 8] = pd_data[511 - 8*(8*wah_q + j) -: 8];

  // ---------------------------------------------------------------- link fault (802.3 81.3.4, 3.2.6)
  typedef enum logic [1:0] {INIT, COUNT, FAULT} st_e;
  st_e        s_q, s_n;
  logic [1:0] lf_q, lf_n, last_q, last_n;
  int         seq_q, seq_n, col_q, col_n;      // sequences of one type; columns since the last sequence
  logic       am_q, am_n, prev_q, prev_n;      // in an AM Flit; its last block was an AM block
  int         amc_q, amc_n;
  logic [2:0] ak_q, ak_n;                      // the kind of control block it carries, C_START = none yet
  logic       plb_q, plb_n;                    // its last block is a PL-ID block
  logic       id_q, id_n;                      // the PL ID was indicated in this Local Fault
  logic [2:0] k;
  logic [1:0] typ;
  logic       here, done;
  int         p;
  always @(*) begin
    s_n    = s_q;
    lf_n   = lf_q;
    last_n = last_q;
    seq_n  = seq_q;
    col_n  = col_q;
    am_n   = am_q;
    prev_n = prev_q;
    amc_n  = amc_q;
    ak_n   = ak_q;
    plb_n  = plb_q;
    id_n   = id_q;
    p      = pos_q;
    k      = C_OTHER;
    typ    = LF_OK;
    here   = 1'b0;
    done   = 1'b0;
    for (int i = 0; i < 8; i++) begin
      if (in_valid && i < int'(in_n)) begin
        k    = classify(in_blk[i]);
        here = 1'b0;
        if (p != 0 || k == C_DATA) begin                   // a block of a data flit
          done = p == 0 && am_n;
          am_n = p == 0 ? 1'b0 : am_n;
          p    = p == 79 ? 0 : p + 1;
          if (done && cfg_resil && plb_n && ak_n != C_OTHER && lf_n == LF_LOCAL) id_n = 1'b1;
        end else begin
          // the AM Flit ends early at a block of another kind (Idles were deleted) or at a new AM Flit
          if (am_n && ((k == C_AM && !prev_n) || (k != C_AM && k != C_START && ak_n != C_START && ak_n != k))) begin
            am_n = 1'b0;
            if (cfg_resil && plb_n && ak_n != C_OTHER && lf_n == LF_LOCAL) id_n = 1'b1;
          end
          if (k == C_AM && !am_n) begin
            am_n  = 1'b1;
            amc_n = 0;
            ak_n  = C_START;
          end
          here = am_n;
          if (am_n) begin
            amc_n  = amc_n + 1;
            prev_n = k == C_AM;
            if (k != C_AM && k != C_START && ak_n == C_START) ak_n = k;
            plb_n  = k == C_START && in_blk[i].p[55:8] == '0 && in_blk[i].p[63:57] == '0;
            if (amc_n == 80) begin
              am_n = 1'b0;
              if (cfg_resil && plb_n && ak_n != C_OTHER && lf_n == LF_LOCAL) id_n = 1'b1;
            end
          end
        end
        typ = k == C_LF ? LF_LOCAL : (k == C_RF ? LF_REMOTE : LF_OK);
        if (typ != LF_OK) begin
          if (s_n == INIT || typ != last_n) begin          // NEW_FAULT_TYPE
            s_n    = COUNT;
            last_n = typ;
            seq_n  = 1;
          end else if (s_n == COUNT) begin
            seq_n = seq_n + 1;
            if (seq_n == 4) begin
              s_n  = FAULT;
              lf_n = typ;
              id_n = 1'b0;
            end
          end
          col_n = 0;                                       // every sequence restarts the column count
        end else if (!here && s_n != INIT) begin
          if (col_n < 128) col_n = col_n + 1;
          if (col_n == 128) begin
            if (lf_n == LF_LOCAL && cfg_resil && !id_n) begin
              s_n    = FAULT;
              last_n = LF_LOCAL;
            end else begin
              s_n  = INIT;
              lf_n = LF_OK;
            end
          end
        end
      end
    end
  end
  always @(posedge clk) begin
    if (!rst_n) begin
      s_q    <= INIT;
      lf_q   <= LF_OK;
      last_q <= LF_OK;
      seq_q  <= 0;
      col_q  <= 0;
      am_q   <= 1'b0;
      prev_q <= 1'b0;
      amc_q  <= 0;
      ak_q   <= C_START;
      plb_q  <= 1'b0;
      id_q   <= 1'b0;
    end else begin
      s_q    <= s_n;
      lf_q   <= lf_n;
      last_q <= last_n;
      seq_q  <= seq_n;
      col_q  <= col_n;
      am_q   <= am_n;
      prev_q <= prev_n;
      amc_q  <= amc_n;
      ak_q   <= ak_n;
      plb_q  <= plb_n;
      id_q   <= id_n;
    end
  end

  // ---------------------------------------------------------------- properties
  always @(*) begin
    if (!init_q && rst_n) begin
      if (LF_SPEC) p_link_fault : assert (link_fault == lf_q);
    end
    if (!init_q && rst_n && MODE != 2) begin
      p_beat : assert (pd_valid == (pop && !drop));
      p_room : assert (occ_q <= 32);
      p_lf_event : assert (!slot || (pd_link_event == EV_LF) == (link_fault == LF_LOCAL));
      p_quiet : assert (slot || (!pd_valid && !pd_data_err && pd_link_event == EV_NOP));
      if (pop && w_q && wah_q < 8) begin
        p_lane : assert (wah_q == wpos_q % 8);
        p_start : assert (wah_q != 0 || pd_flit_start == (wpos_q == 0));
        p_data : assert (lane == wp_q);
      end
      if (slot && e_exp_q) p_err : assert (pd_data_err == e_bad_q);
      if (slot && e_any_q && !e_exp_q) p_err_only_last : assert (!pd_data_err);
      c_flit : cover (slot && e_exp_q && e_bad_q);
      c_fault : cover (link_fault == LF_LOCAL && id_q && am_q);
      c_clear : cover (s_q == COUNT && col_q == 120);
    end
  end

  int   hpos_q;                         // position in its flit of the oldest block queued
  always @(posedge clk) hpos_q <= !rst_n ? 0 : (pop ? (hpos_q == 72 ? 0 : hpos_q + 8) : hpos_q);
  logic ok_al;                          // the queued blocks mark the flit boundaries
  always @(*) begin
    ok_al = hpos_q >= 0 && hpos_q < 80 && hpos_q % 8 == 0
            && (hpos_q + occ_q == pos_q || hpos_q + occ_q == pos_q + 80);
    for (int i = 0; i < 32; i++)
      if (i < occ_q && (u_dut.fifo_q[u_dut.rd_q + 5'(i)].start != (i == 0 ? hpos_q == 0 : i == 80 - hpos_q)
                        || u_dut.fifo_q[u_dut.rd_q + 5'(i)].last != (i == 79 - hpos_q))) ok_al = 1'b0;
  end
  logic ok_ev;                          // no queued event is a Local Fault
  always @(*) begin
    ok_ev = u_dut.ewr_q == u_dut.erd_q + u_dut.ecnt_q[2:0];
    for (int i = 0; i < 8; i++)
      if (i < int'(u_dut.ecnt_q) && u_dut.evq_q[u_dut.erd_q + 3'(i)] == EV_LF) ok_ev = 1'b0;
  end

  // helper invariants
  always @(*) begin
    if (MODE == 0 && !init_q && rst_n) begin
      h_pos : assert (pos_q >= 0 && pos_q < 80 && (u_dut.mode_q == 2'd1) == (pos_q != 0) && u_dut.mode_q != 2'd3
                      && (pos_q == 0 || (int'(u_dut.cnt_q) == pos_q && u_dut.ferr_q == bad_q)));
      h_occ : assert (occ_q >= 0 && int'(u_dut.fcnt_q) == occ_q && u_dut.wr_q == u_dut.rd_q + 5'(unsigned'(occ_q))
                      && occ_q % 8 == pos_q % 8 && occ_q <= (busy_q ? 23 : 15));
      h_am : assert (am_q == (u_dut.mode_q == 2'd2 && u_dut.cam_q));
      h_chunk : assert (u_dut.mode_q != 2'd2 || (u_dut.cnt_q >= 1 && u_dut.cnt_q < 80 && (u_dut.cam_q || !u_dut.clast_am_q)));
      h_amc : assert (!am_q || (pos_q == 0 && amc_q >= 1 && amc_q < 80 && int'(u_dut.cnt_q) == amc_q
                                && prev_q == u_dut.clast_am_q && ak_q == u_dut.base_q && plb_q == u_dut.cplid_v_q));
      if (LF_SPEC) begin
        h_fault : assert (s_q == u_dut.fs_q && lf_q == u_dut.lf_q && s_q != 2'd3 && lf_q != 2'd3
                          && (s_q == INIT || last_q == u_dut.lseq_q)
                          && (s_q != INIT || lf_q == LF_OK) && (s_q == INIT || last_q == LF_LOCAL || last_q == LF_REMOTE));
        h_count : assert (s_q != COUNT || (seq_q >= 1 && seq_q <= 3 && int'(u_dut.seq_cnt_q) == seq_q - 1));
        h_col : assert (s_q == INIT || (col_q >= 0 && col_q <= 128 && int'(u_dut.col_q) == col_q));
        h_id : assert (lf_q != LF_LOCAL || id_q == u_dut.plid_seen_q);
      end
      if (w_q) begin
        h_w : assert (wah_q >= 0 && wah_q < occ_q && wpos_q >= 0 && wpos_q < 80 && wah_q % 8 == wpos_q % 8);
        h_we : assert (u_dut.fifo_q[u_dut.rd_q + 5'(unsigned'(wah_q))].p == wp_q
                       && u_dut.fifo_q[u_dut.rd_q + 5'(unsigned'(wah_q))].start == (wpos_q == 0)
                       && u_dut.fifo_q[u_dut.rd_q + 5'(unsigned'(wah_q))].last == (wpos_q == 79)
                       && u_dut.fifo_q[u_dut.rd_q + 5'(unsigned'(wah_q))].err == wbad_q);
      end
      h_ev : assert (ok_ev);
      h_al : assert (ok_al && (drop_q == u_dut.drop_q || hpos_q == 0));
      h_wal : assert (!w_q || wpos_q == hpos_q + wah_q || wpos_q == hpos_q + wah_q - 80);
      h_e : assert (e_any_q ? 1'b1 : !e_exp_q);
      h_e2 : assert (!e_any_q || (u_dut.errp_v_q == e_exp_q && (!e_exp_q || u_dut.errp_q == e_bad_q)));
    end
  end
endmodule
