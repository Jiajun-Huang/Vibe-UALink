// Formal harness: transmit Reconciliation Sublayer, one port (DL/PL spec 3.2.3 - 3.2.10, 3.3.5, 3.3.7;
// rs_notes R4 - R8).
//
// Free: DL status (active, PwrDn command, uerr), received faults and Idle Flits, DL data; cfg_* are static.
// Assumed: the DL answers every tx_pd_ready R2V cycles later (App. B), and reset is only at the start.
// Proven by k-induction, on the blocks sent to the PCS:
//   p_frame     a codeword is 10 words, back to back, on a grid that never moves
//   p_kind      R5: PwrDn, else Idle for uerr or a Remote Fault, else Remote Fault for a Local Fault, else Idle
//               in marker and rate-matching codewords, else the DL's flit if it is active, else Idle
//   p_block     every control block is as 3.2.4 lists it, Start Flits included; p_data: the DL's beats, in order
//   p_am        3.3.7: with no power up under way there is an AM at every AM period and no other marker
//   p_hold      3.3.7: no DL flit from the end of PwrDn until the last RAM; p_count: that run is 7 RAMs, counting
//               down by one, the first with 3 lsbs = 6; p_target: the AM comes when am_next_count said
//   p_group     App. B: tx_pd_group_start on the first DL flit of each group (own task, by PDR)
module fv_rs_tx
  import rs_pkg::*;
#(
    parameter int NP         = 1,
    parameter int R2V        = 3,
    parameter int AM_PERIOD  = 256,
    parameter int RAM_PERIOD = 2,
    parameter int RM_PERIOD  = 32,
    parameter int GROUP      = 2,
    parameter bit GRP_ONLY   = 1'b0,       // p_group alone, over whole (short) AM periods, without power down
    parameter bit P_GROUP    = 1'b1        // 0: with GRP_ONLY, only the helper of p_group
) (
    input logic         clk,
    input logic         dp_active,
    input logic [511:0] dp_data,
    input logic [2:0]   dp_command,
    input logic         dp_uerr,
    input logic [1:0]   link_fault,
    input logic         idle_rx,
    input logic         cfg_resil,
    input logic         cfg_pl_id,
    input logic         cfg_ram_en
);
  localparam int E = (R2V + NP - 1) / NP + 1;    // slots from a decision to its first word
  localparam int L = E * NP - R2V;               // cycles a DL beat waits
  logic init_q = 1'b1;
  logic rst_n;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) rst_n = !init_q;
  logic [2:0] cfg_q;
  always @(posedge clk) cfg_q <= {cfg_resil, cfg_pl_id, cfg_ram_en};
  always @(*) if (!init_q) assume (cfg_q == {cfg_resil, cfg_pl_id, cfg_ram_en});
  always @(*) assume (link_fault != 2'd3);
  if (GRP_ONLY) begin : g_grp
    always @(*) assume (dp_command == 3'd0 && !cfg_ram_en && !cfg_resil && link_fault == LF_OK && !dp_uerr);
  end

  // TDM: this port's slot, and the DL's slot for it R2V cycles later
  int c_q;
  always @(posedge clk) c_q <= (init_q || c_q == NP - 1) ? 0 : c_q + 1;
  logic slot, dp_slot;
  assign slot    = c_q == 0;
  assign dp_slot = c_q == R2V % NP;
  logic [R2V-1:0] rdy_q, fs_q;
  logic           pd_ready, pd_flit_start, pd_group_start, pcs_valid, pcs_flit_start, pcs_am, err;
  blk_t [7:0]     pcs_blk;
  always @(posedge clk) begin
    rdy_q <= init_q ? '0 : {rdy_q[R2V-2:0], pd_ready};
    fs_q  <= init_q ? '0 : {fs_q[R2V-2:0], pd_flit_start};
  end
  logic dp_valid, dp_flit_start;
  assign dp_valid      = rdy_q[R2V-1];
  assign dp_flit_start = fs_q[R2V-1];
  rs_tx #(.NP(NP), .R2V(R2V), .AM_PERIOD(AM_PERIOD), .RAM_PERIOD(RAM_PERIOD), .RM_PERIOD(RM_PERIOD),
          .GROUP(GROUP)) u_dut (.*);

  // ---------------------------------------------------------------- what each codeword must be
  int   ws_q, cw_q;                              // word being scheduled; codeword index in the AM period
  logic act_q, cmd_q, ue_q, seen_q;              // DL status in its last slot; an Idle Flit since the power up
  typedef enum logic [1:0] {NORMAL, WAIT, RUN, GAP} st_e;   // RAMs without a count, the 7 counted ones, up to the AM
  st_e  s_q, s_n;
  logic pwr_q;
  int   left_q, left_n;                          // RAM periods from this RAM slot to the AM
  logic ram, start;
  logic [7:0] mark;
  logic [1:0] kind;
  logic boundary;
  assign boundary = slot && ws_q == 0;
  assign ram      = cw_q % RAM_PERIOD == 0;
  always @(*) begin
    s_n    = s_q;
    left_n = left_q;
    start  = 1'b0;
    mark   = 8'h00;
    if (cmd_q) s_n = NORMAL;
    else if (pwr_q && cfg_ram_en) s_n = WAIT;
    if (s_n == WAIT && ram) begin
      left_n = (AM_PERIOD - cw_q) / RAM_PERIOD;
      start  = 1'b1;
      mark   = 8'hFF;
      if ((seen_q || idle_rx) && !pwr_q && left_n % 8 == 6) begin
        if (left_n == 6) left_n = 6 + AM_PERIOD / RAM_PERIOD;
        s_n  = RUN;
        mark = 8'(left_n);
      end
    end else if (s_n == RUN && ram) begin
      left_n = left_q - 1;
      start  = 1'b1;
      mark   = 8'(left_n);
      if (left_n % 8 == 0) s_n = GAP;
    end else if (s_n == GAP && cw_q == 0) begin
      s_n   = NORMAL;
      start = 1'b1;
    end else if (s_n == NORMAL) begin
      start = cw_q == 0;
    end
    if (cmd_q) kind = K_PWRDN;
    else if (ue_q || link_fault == LF_REMOTE) kind = K_IDLE;
    else if (link_fault == LF_LOCAL) kind = K_FAULT;
    else if (start || cw_q % RM_PERIOD == 0 || !act_q || s_n == WAIT || s_n == RUN) kind = K_IDLE;
    else if (s_q == RUN) kind = K_IDLE;
    else kind = K_DATA;
  end

  int         dcw_q;                             // the last codeword decided
  logic [1:0] dkind_q;
  logic       dstart_q;
  logic [7:0] dmark_q;
  always @(posedge clk) begin
    if (init_q) begin
      ws_q   <= (cfg_resil && cfg_pl_id) ? 5 : 0;           // 3.8.1: PL B half a codeword later
      cw_q   <= 0;
      act_q  <= 1'b0;
      cmd_q  <= 1'b0;
      ue_q   <= 1'b0;
      seen_q <= 1'b0;
      s_q    <= NORMAL;
      pwr_q  <= 1'b0;
      left_q <= 0;
      dkind_q <= K_IDLE;
      dcw_q   <= AM_PERIOD - 1;
    end else begin
      if (dp_slot) begin
        act_q <= dp_active;
        cmd_q <= dp_command == 3'd1;
        ue_q  <= dp_uerr;
      end
      if (slot) ws_q <= ws_q == 9 ? 0 : ws_q + 1;
      if (idle_rx) seen_q <= 1'b1;
      if (boundary) begin
        cw_q     <= cw_q == AM_PERIOD - 1 ? 0 : cw_q + 1;
        s_q      <= s_n;
        pwr_q    <= cmd_q;
        left_q   <= left_n;
        dcw_q    <= cw_q;
        dkind_q  <= kind;
        dstart_q <= start;
        dmark_q  <= mark;
        if (cmd_q || pwr_q) seen_q <= 1'b0;                 // the power up starts here
      end
    end
  end

  // ---------------------------------------------------------------- the words sent
  int   we_q, lag_q;
  logic on;
  assign on = lag_q == 0;
  logic [L:0]        hv_q;                       // the DL's beats, delayed by L cycles
  logic [L:0]        hs_q;
  logic [L:0][511:0] hd_q;
  always @(*) begin
    hv_q[0] = dp_valid;
    hs_q[0] = dp_flit_start;
    hd_q[0] = dp_data;
  end
  for (genvar i = 1; i <= L; i++) begin : g_h
    always @(posedge clk) begin
      hv_q[i] <= !init_q && hv_q[i-1];
      hs_q[i] <= hs_q[i-1];
      hd_q[i] <= hd_q[i-1];
    end
  end
  always @(posedge clk) begin
    if (init_q) begin
      we_q  <= 0;
      lag_q <= (cfg_resil && cfg_pl_id) ? E + 5 : E;
    end else if (slot) begin
      if (!on) lag_q <= lag_q - 1;
      else we_q <= we_q == 9 ? 0 : we_q + 1;
    end
  end

  // the codeword being sent: the last one decided at its first word, held until its last
  int         xcw, hcw_q;
  logic [1:0] xkind, hkind_q;
  logic       xstart, hstart_q;
  logic [7:0] xmark, hmark_q;
  assign xcw    = we_q == 0 ? dcw_q : hcw_q;
  assign xkind  = we_q == 0 ? dkind_q : hkind_q;
  assign xstart = we_q == 0 ? dstart_q : hstart_q;
  assign xmark  = we_q == 0 ? dmark_q : hmark_q;
  always @(posedge clk) begin
    if (on && slot) begin
      hcw_q    <= xcw;
      hkind_q  <= xkind;
      hstart_q <= xstart;
      hmark_q  <= xmark;
    end
  end

  // 3.2.4: control block n of a codeword
  function automatic logic [63:0] ctl(logic [1:0] kd, logic st, logic [7:0] mk, logic id_on, logic id, int n);
    if (st && n < 8) return n == 0 ? {{7{mk}}, 8'h78} : 64'h78;
    if (st && n == 79 && (id_on || kd == K_PWRDN)) return {7'd0, id, 48'd0, 8'h78};
    if (kd == K_IDLE) return 64'h1E;
    if (kd == K_FAULT) return 64'h0000_0000_0200_004B;       // Remote Fault, Table 3-3
    return 64'hFF;
  endfunction

  // ---------------------------------------------------------------- properties
  int   aim_q;                                   // 1 when the next codeword is the AM that the counted RAMs announced, 0: none
  int   nram_q;                                  // counted RAMs sent in this run
  logic hold_q, wpwr_q;                          // power up, last RAM not sent yet; the last codeword was PwrDn
  logic first;
  assign first = on && slot && we_q == 0;
  logic [7:0] smark;                             // marker on the wire
  logic       spwr, sdata;
  assign smark = pcs_blk[0].p[15:8];
  assign sdata = pcs_blk[1].sh == 2'b01;
  assign spwr  = !sdata && pcs_blk[0].sh == 2'b10 && xkind == K_PWRDN;
  always @(posedge clk) begin
    if (init_q) begin
      aim_q  <= 0;
      nram_q <= 0;
      hold_q <= 1'b0;
      wpwr_q <= 1'b0;
    end else if (first) begin
      wpwr_q <= spwr;
      if (spwr) begin
        aim_q  <= 0;
        nram_q <= 0;
        hold_q <= cfg_ram_en;
      end else begin
        if (pcs_am && smark != 8'h00 && smark != 8'hFF) begin
          aim_q  <= int'(smark) * RAM_PERIOD;
          nram_q <= nram_q + 1;
          if (nram_q == 6) hold_q <= 1'b0;
        end else if (aim_q != 0) begin
          aim_q <= aim_q - 1;
          if (aim_q == 1) nram_q <= 0;
        end
      end
    end
  end

  logic grp_q;                                   // a DL flit went in this group already
  always @(posedge clk) begin
    if (init_q) grp_q <= 1'b0;
    else if (boundary) grp_q <= (cw_q % GROUP == GROUP - 1) ? 1'b0 : grp_q || kind == K_DATA;
  end

  logic ok_kind, ok_block, ok_data;
  always @(*) begin
    ok_kind  = 1'b1;
    ok_block = 1'b1;
    ok_data  = xkind != K_DATA || hv_q[L];
    for (int m = 0; m < 8; m++) begin
      if (pcs_blk[m].sh != (xkind == K_DATA ? 2'b01 : 2'b10)) ok_kind = 1'b0;
      if (xkind != K_DATA && pcs_blk[m].p != ctl(xkind, xstart, xmark, cfg_resil, cfg_pl_id, 8 * we_q + m))
        ok_block = 1'b0;
      for (int j = 0; j < 8; j++)
        if (xkind == K_DATA && pcs_blk[m].p[8*j +: 8] != hd_q[L][511 - 8*(8*m + j) -: 8]) ok_data = 1'b0;
    end
  end

  always @(*) begin
    if (!init_q && !GRP_ONLY) begin
      p_err : assert (!err);
      p_frame : assert (pcs_valid == (on && slot) && (!pcs_valid || pcs_flit_start == (we_q == 0)));
      p_ready : assert (!boundary || (pd_ready == (kind == K_DATA) && pd_flit_start == (kind == K_DATA)));
      if (pcs_valid) begin
        p_kind : assert (ok_kind);
        p_block : assert (ok_block);
        p_data : assert (ok_data);
        p_am_flag : assert (pcs_am == (we_q == 0 && xstart));
      end
      if (first) begin
        p_am : assert (hold_q || aim_q != 0 || spwr || wpwr_q || (pcs_am == (xcw == 0) && (!pcs_am || smark == 8'h00)));
        p_hold : assert (!sdata || !hold_q);
        p_target : assert (aim_q != 1 || spwr || (nram_q == 7 && pcs_am && smark == 8'h00));
        p_count : assert (!(pcs_am && !spwr && smark != 8'h00 && smark != 8'hFF)
            || (nram_q == 0 ? smark[2:0] == 3'd6 : (nram_q <= 6 && int'(smark) * RAM_PERIOD == aim_q - 1)));
        p_ram : assert (!hold_q || spwr || pcs_am == (xcw % RAM_PERIOD == 0));
      end
    end
  end

  if (GRP_ONLY) begin : g_pgrp
    always @(*) begin
      if (!init_q) begin
        if (P_GROUP) p_group : assert (pd_group_start == (boundary && kind == K_DATA && !grp_q));
        h_gbound : assert (c_q == 0 && ws_q >= 0 && ws_q < 10 && cw_q >= 0 && cw_q < AM_PERIOD
                           && int'(u_dut.ws_q) == ws_q && int'(u_dut.cw_q) == cw_q && u_dut.act_q == act_q
                           && !u_dut.pwr_cmd_q && !cmd_q && !u_dut.uerr_q && !ue_q && !pwr_q && !u_dut.pwr_q
                           && s_q == NORMAL && u_dut.mode_q == 2'd0);
      end
    end
  end

  // ---------------------------------------------------------------- helper invariants
  int           pend;                            // DL beats waiting, the two oldest
  logic [512:0] old0, old1;
  always @(*) begin
    pend = 0;
    old0 = '0;
    old1 = '0;
    for (int i = L; i >= 1; i--) begin
      if (hv_q[i]) begin
        if (pend == 0) old0 = {hs_q[i], hd_q[i]};
        else if (pend == 1) old1 = {hs_q[i], hd_q[i]};
        pend = pend + 1;
      end
    end
  end
  // the schedule as of the last codeword sent
  st_e  es_q;
  int   eleft_q, ecw_q;
  logic ok_mon, ok_run;
  always @(posedge clk) begin
    if (init_q) begin
      es_q    <= NORMAL;
      eleft_q <= 0;
      ecw_q   <= AM_PERIOD - 1;
    end else if (first) begin
      es_q    <= s_q;
      eleft_q <= left_q;
      ecw_q   <= dcw_q;
    end
  end
  always @(*) begin
    ok_mon = ecw_q >= 0 && ecw_q < AM_PERIOD;
    if (wpwr_q) ok_mon = ok_mon && es_q == NORMAL && hold_q == cfg_ram_en && aim_q == 0 && nram_q == 0;
    else case (es_q)
      NORMAL:  ok_mon = ok_mon && !hold_q && aim_q == 0 && nram_q == 0;
      WAIT:    ok_mon = ok_mon && hold_q && aim_q == 0 && nram_q == 0 && cfg_ram_en;
      RUN:     ok_mon = ok_mon && hold_q && nram_q == 7 - eleft_q % 8 && aim_q == eleft_q * RAM_PERIOD - ecw_q % RAM_PERIOD;
      default: ok_mon = ok_mon && !hold_q && nram_q == 7 && aim_q == AM_PERIOD - ecw_q;
    endcase
    ok_run = dcw_q == (cw_q == 0 ? AM_PERIOD - 1 : cw_q - 1) && pwr_q == (dkind_q == K_PWRDN)
             && (s_q != RUN || (left_q % 8 != 0 && left_q % 8 != 7 && left_q > 8 && left_q <= 6 + AM_PERIOD / RAM_PERIOD
                 && (dcw_q - dcw_q % RAM_PERIOD + left_q * RAM_PERIOD) % AM_PERIOD == 0))
             && (s_q != WAIT || cfg_ram_en);
  end

  logic ok_fs;                                   // a beat asked for d cycles ago starts a flit if that slot did
  always @(*) begin
    ok_fs = (int'(u_dut.u_bq.rd_q) + int'(u_dut.bq_cnt)) % (1 << $clog2(E + 2)) == int'(u_dut.u_bq.wr_q)
            && (int'(u_dut.u_dq.rd_q) + int'(u_dut.dq_cnt)) % (1 << $clog2(E / 10 + 3)) == int'(u_dut.u_dq.wr_q);
    for (int d = 1; d <= R2V; d++)
      if (rdy_q[d-1] && ((c_q + 4 * NP - d) % NP != 0 || fs_q[d-1] != ((ws_q + 20 - (d + NP - 1) / NP) % 10 == 0)))
        ok_fs = 1'b0;
    for (int i = 1; i <= L; i++)
      if (hv_q[i] && ((c_q + 8 * NP - R2V - i) % NP != 0
                      || hs_q[i] != ((ws_q + 20 - (R2V + i + NP - 1) / NP) % 10 == 0))) ok_fs = 1'b0;
  end
  function automatic logic same(logic [12:0] d, logic [1:0] kd, logic st, logic [7:0] mk);    // a decision
    return d == {kd, st, mk, st && (cfg_resil || kd == K_PWRDN), cfg_pl_id};
  endfunction
  always @(*) begin
    if (!init_q && !GRP_ONLY) begin
      h_tdm : assert (c_q >= 0 && c_q < NP);
      h_grid : assert (ws_q >= 0 && ws_q < 10 && cw_q >= 0 && cw_q < AM_PERIOD && int'(u_dut.ws_q) == ws_q
                       && int'(u_dut.cw_q) == cw_q && int'(u_dut.we_q) == we_q && u_dut.on == on);
      h_lag : assert (on ? we_q == (ws_q + 10 - E) % 10
                         : (we_q == 0 && lag_q > 0 && lag_q <= E + 5 && (ws_q + lag_q) % 10 == E
                            && 8'(unsigned'(E - lag_q)) == u_dut.lag_q));
      h_stat : assert (u_dut.act_q == act_q && u_dut.pwr_cmd_q == cmd_q && u_dut.uerr_q == ue_q);
      h_mode : assert (u_dut.mode_q == s_q && u_dut.pwr_q == pwr_q && (!pwr_q || s_q == NORMAL)
                       && (s_q != WAIT || (u_dut.idle_seen_q || u_dut.idle_pend_q) == seen_q));
      h_left : assert (s_q != RUN || (left_q > 0 && left_q < 256 && int'(u_dut.cnt_q) == left_q));
      h_dq : assert (int'(u_dut.dq_cnt) == ((ws_q >= 1 && ws_q <= E && (on || lag_q <= E)) ? 1 : 0));
      h_bq : assert (int'(u_dut.bq_cnt) == pend && pend <= 2 && (pend == 0 || u_dut.bq_out == old0)
                     && (pend < 2 || u_dut.bq_o1 == old1));
      h_fs : assert (ok_fs);
      h_run : assert (ok_run);
      h_mon : assert (ok_mon);
      h_sent : assert ((ws_q >= 1 && ws_q <= E)
                       || (es_q == s_q && eleft_q == left_q && ecw_q == dcw_q && wpwr_q == (dkind_q == K_PWRDN)));
      h_feed : assert (ws_q == 0 || u_dut.data_q == (dkind_q == K_DATA));
      h_hold : assert (we_q == 0 || (ws_q >= 1 && ws_q <= E)
                       || {hcw_q, hkind_q, hstart_q, hmark_q} == {dcw_q, dkind_q, dstart_q, dmark_q});
      h_desc : assert ((u_dut.dq_cnt == 0 || same(u_dut.dq_out, dkind_q, dstart_q, dmark_q))
                       && (we_q == 0 || same(u_dut.cur_q, hkind_q, hstart_q, hmark_q)));
    end
  end
endmodule
