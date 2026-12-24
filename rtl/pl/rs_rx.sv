// Receive Reconciliation Sublayer, one port (DL/PL 3.2.4, 3.2.6, 3.2.8, 3.8.2, App. B.4, B.7;
// rs_notes R9-R12).
//
// Each PCS word (up to 8 blocks) is processed block by block:
//   framing   a data block after control blocks, or right after a complete data flit, starts a data flit
//             of 80 blocks (data error if any is not a data block); its blocks go to a FIFO.
//   chunks    control blocks between data flits form chunks of one kind (with Start / AM markers); a
//             closed chunk becomes a link event (Idle, Remote Fault, PwrDn, AM/RAM with or without PL ID,
//             Bad Flit) or is consumed (short Idle runs = rate matching, Local Fault sets).
//   fault     the link fault state machine (802.3 81.3.4 with 3.2.6) on every block -> link_fault.
// In this port's DL slot: a beat once 8 blocks are queued; rx_pd_data_err in the slot after a flit's last
// beat; one queued event per slot, or Local Fault (level, takes precedence).
module rs_rx
  import rs_pkg::*;
(
    input  logic        clk,
    input  logic        rst_n,
    input  logic        in_valid,
    input  logic [3:0]  in_n,           // blocks in this word, 0..8
    input  blk_t [7:0]  in_blk,
    input  logic        cfg_resil,
    input  logic        slot,           // this port's DL slot
    output logic        pd_valid,
    output logic        pd_flit_start,
    output logic [511:0] pd_data,
    output logic        pd_data_err,
    output logic [3:0]  pd_link_event,
    output logic [1:0]  link_fault,
    output logic        idle_rx,        // an Idle Flit was received (to rs_tx)
    output logic        err             // sticky: block FIFO or event queue overflow
);
  localparam int FD  = 32;              // data blocks
  localparam int EQ  = 8;               // events
  localparam int MIN_CTRL = 40;
  localparam int COL_MAX  = 127;

  typedef enum logic [1:0] {R_NONE, R_DATA, R_CTRL} rmode_e;
  typedef enum logic [1:0] {F_INIT, F_COUNT, F_FAULT} fs_e;

  typedef struct packed {
    logic [63:0] p;
    logic        start;
    logic        last;
    logic        err;
  } ent_t;

  // ------------------------------------------------------------------ state
  rmode_e      mode_q;
  logic [6:0]  cnt_q;                   // blocks of the data flit / chunk so far
  logic        ferr_q;                  // data flit has a non-data block
  logic [2:0]  base_q;                  // chunk kind, C_START = none yet
  logic        cam_q;                   // chunk is an AM Flit
  logic        clast_am_q;              // last block of the chunk was an AM block
  logic        cplid_v_q, cplid_q;      // last block of the chunk is a PL-ID block
  fs_e         fs_q;
  logic [1:0]  lf_q, lseq_q;
  logic [1:0]  seq_cnt_q;
  logic [7:0]  col_q;
  logic        plid_seen_q;

  ent_t        fifo_q [FD];
  logic [4:0]  wr_q, rd_q;
  logic [5:0]  fcnt_q;
  logic [3:0]  evq_q [EQ];
  logic [2:0]  ewr_q, erd_q;
  logic [3:0]  ecnt_q;

  // ------------------------------------------------------------------ block-by-block processing
  rmode_e      mode_n;
  logic [6:0]  cnt_n;
  logic        ferr_n, cam_n, clast_am_n, cplid_v_n, cplid_n;
  logic [2:0]  base_n;
  fs_e         fs_n;
  logic [1:0]  lf_n, lseq_n, seq_cnt_n;
  logic [7:0]  col_n;
  logic        plid_seen_n;
  ent_t        push [8];
  logic [3:0]  npush;
  logic [3:0]  evs [8];
  logic [3:0]  nev;
  logic        idle_n;

  // link event of a closed chunk (R9); short Idle / RF / PwrDn runs are rate matching when not at 80
  function automatic logic [3:0] chunk_event(logic am, logic [2:0] base, logic [6:0] n, logic plid_v,
                                             logic plid, logic early);
    if (am) begin
      if (base == C_OTHER) return EV_BAD;
      if (cfg_resil && plid_v) return plid ? EV_AM1 : EV_AM0;
      return EV_AM;
    end
    if (base == C_OTHER) return EV_BAD;
    if (early && int'(n) < MIN_CTRL) return EV_NOP;
    case (base)
      C_IDLE:  return EV_IDLE;
      C_RF:    return EV_RF;
      C_PWRDN: return EV_PWRDN;
      default: return EV_NOP;
    endcase
  endfunction

  always_comb begin
    logic [2:0] k;
    logic       in_am;
    logic [3:0] ev;
    logic [1:0] seq;
    mode_n      = mode_q;
    cnt_n       = cnt_q;
    ferr_n      = ferr_q;
    base_n      = base_q;
    cam_n       = cam_q;
    clast_am_n  = clast_am_q;
    cplid_v_n   = cplid_v_q;
    cplid_n     = cplid_q;
    fs_n        = fs_q;
    lf_n        = lf_q;
    lseq_n      = lseq_q;
    seq_cnt_n   = seq_cnt_q;
    col_n       = col_q;
    plid_seen_n = plid_seen_q;
    npush       = '0;
    nev         = '0;
    idle_n      = 1'b0;
    for (int i = 0; i < 8; i++) begin
      push[i] = '0;
      evs[i]  = EV_NOP;
    end
    for (int i = 0; i < 8; i++) begin
      k     = C_OTHER;
      in_am = 1'b0;
      ev    = EV_NOP;
      seq   = LF_OK;
      if (in_valid && i < int'(in_n)) begin
        k     = classify(in_blk[i]);
        in_am = 1'b0;
        // close the control chunk so far (R9): a data block, the first AM block of an AM Flit, or a
        // block of another kind ends it
        if (mode_n == R_CTRL && (k == C_DATA || (k == C_AM && !clast_am_n) ||
                                 (k != C_AM && k != C_START && base_n != C_START && base_n != k))) begin
          ev = chunk_event(cam_n, base_n, cnt_n, cplid_v_n, cplid_n, 1'b1);
          if (ev == EV_AM0 || ev == EV_AM1) plid_seen_n = plid_seen_n || lf_n == LF_LOCAL;
          if (ev != EV_NOP) begin
            evs[3'(nev)] = ev;
            nev      = nev + 4'd1;
          end
          if (ev == EV_IDLE) idle_n = 1'b1;
          mode_n = R_NONE;
        end
        if (mode_n == R_DATA) begin
          // ---------------- data flit: the next blocks whatever they are (R12)
          push[3'(npush)].p     = (k == C_DATA) ? in_blk[i].p : '0;
          push[3'(npush)].start = 1'b0;
          push[3'(npush)].last  = cnt_n == 7'(FLIT_BLOCKS - 1);
          push[3'(npush)].err   = ferr_n || k != C_DATA;
          npush             = npush + 4'd1;
          ferr_n            = ferr_n || k != C_DATA;
          cnt_n             = cnt_n + 7'd1;
          if (cnt_n == 7'(FLIT_BLOCKS)) mode_n = R_NONE;
        end else if (k == C_DATA) begin
          mode_n            = R_DATA;
          push[3'(npush)].p     = in_blk[i].p;
          push[3'(npush)].start = 1'b1;
          push[3'(npush)].last  = 1'b0;
          push[3'(npush)].err   = 1'b0;
          npush             = npush + 4'd1;
          ferr_n            = 1'b0;
          cnt_n             = 7'd1;
        end else begin
          // ---------------- control chunk
          if (mode_n != R_CTRL) begin
            mode_n = R_CTRL;
            cnt_n  = '0;
            base_n = C_START;
            cam_n  = k == C_AM;
          end
          cnt_n      = cnt_n + 7'd1;
          if (k != C_AM && k != C_START && base_n == C_START) base_n = k;
          clast_am_n = k == C_AM;
          cplid_v_n  = k == C_START && in_blk[i].p[55:8] == '0 && in_blk[i].p[63:57] == '0;
          cplid_n    = in_blk[i].p[56];
          in_am      = cam_n;
          if (cnt_n == 7'(FLIT_BLOCKS)) begin
            ev = chunk_event(cam_n, base_n, cnt_n, cplid_v_n, cplid_n, 1'b0);
            if (ev == EV_AM0 || ev == EV_AM1) plid_seen_n = plid_seen_n || lf_n == LF_LOCAL;
            if (ev != EV_NOP) begin
              evs[3'(nev)] = ev;
              nev      = nev + 4'd1;
            end
            if (ev == EV_IDLE) idle_n = 1'b1;
            mode_n = R_NONE;
          end
        end
        // link fault state machine (R10)
        seq = (k == C_LF) ? LF_LOCAL : (k == C_RF) ? LF_REMOTE : LF_OK;
        if (seq != LF_OK) begin
          if (fs_n != F_INIT && seq == lseq_n) begin
            col_n = '0;                          // every sequence restarts the column count
            if (fs_n == F_COUNT) begin
              seq_cnt_n = seq_cnt_n + 2'd1;
              if (seq_cnt_n == 2'd3) begin
                fs_n        = F_FAULT;
                lf_n        = seq;
                plid_seen_n = 1'b0;
              end
            end
          end else begin
            fs_n      = F_COUNT;
            lseq_n    = seq;
            seq_cnt_n = '0;
            col_n     = '0;
          end
        end else if (!in_am) begin
          if (col_n <= 8'(COL_MAX)) col_n = col_n + 8'd1;
          if (int'(col_n) > COL_MAX && fs_n != F_INIT) begin
            if (lf_n == LF_LOCAL && cfg_resil && !plid_seen_n) begin
              fs_n      = F_FAULT;
              lseq_n    = LF_LOCAL;
              seq_cnt_n = '0;
            end else begin
              fs_n      = F_INIT;
              lf_n      = LF_OK;
              lseq_n    = LF_OK;
              seq_cnt_n = '0;
              col_n     = '0;
            end
          end
        end
      end
    end
  end

  // ------------------------------------------------------------------ DL side
  // events: drop all during a Local Fault, else one out per slot
  logic [3:0] ecnt;
  logic [2:0] erd;
  always_comb begin
    ecnt = ecnt_q;
    erd  = erd_q;
    if (lf_q == LF_LOCAL) begin
      ecnt = '0;
      erd  = ewr_q;
    end else if (slot && ecnt_q != '0) begin
      ecnt = ecnt_q - 4'd1;
      erd  = erd_q + 3'd1;
    end
  end

  logic       pop;
  logic       errp_q, errp_v_q;
  // a DL flit with any beat during a Local Fault indication is not delivered at all (R12): the DL
  // ignores beats then, and the rest of the flit would arrive without its start
  logic       drop_q, cur_drop;
  assign cur_drop = (lf_q == LF_LOCAL) || (!fifo_q[rd_q].start && drop_q);
  logic [3:0] ev_out;
  assign pop = slot && fcnt_q >= 6'd8;

  always_comb begin
    pd_valid      = pop && !cur_drop;
    pd_flit_start = fifo_q[rd_q].start;
    for (int m = 0; m < 8; m++) begin
      for (int j = 0; j < 8; j++) pd_data[511 - 8 * (8 * m + j) -: 8] = fifo_q[rd_q + 5'(m)].p[8*j +: 8];
    end
    pd_data_err   = slot && errp_v_q && errp_q;
    ev_out        = (ecnt_q != '0) ? evq_q[erd_q] : EV_NOP;
    pd_link_event = !slot ? EV_NOP : (lf_q == LF_LOCAL) ? EV_LF : ev_out;
  end

  assign link_fault = lf_q;
  assign idle_rx    = idle_n;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      mode_q      <= R_NONE;
      cnt_q       <= '0;
      ferr_q      <= 1'b0;
      base_q      <= C_START;
      cam_q       <= 1'b0;
      clast_am_q  <= 1'b0;
      cplid_v_q   <= 1'b0;
      cplid_q     <= 1'b0;
      fs_q        <= F_INIT;
      lf_q        <= LF_OK;
      lseq_q      <= LF_OK;
      seq_cnt_q   <= '0;
      col_q       <= '0;
      plid_seen_q <= 1'b0;
      wr_q        <= '0;
      rd_q        <= '0;
      fcnt_q      <= '0;
      ewr_q       <= '0;
      erd_q       <= '0;
      ecnt_q      <= '0;
      errp_q      <= 1'b0;
      errp_v_q    <= 1'b0;
      drop_q      <= 1'b0;
      err         <= 1'b0;
    end else begin
      mode_q      <= mode_n;
      cnt_q       <= cnt_n;
      ferr_q      <= ferr_n;
      base_q      <= base_n;
      cam_q       <= cam_n;
      clast_am_q  <= clast_am_n;
      cplid_v_q   <= cplid_v_n;
      cplid_q     <= cplid_n;
      fs_q        <= fs_n;
      lf_q        <= lf_n;
      lseq_q      <= lseq_n;
      seq_cnt_q   <= seq_cnt_n;
      col_q       <= col_n;
      plid_seen_q <= plid_seen_n;
      // data blocks
      for (int i = 0; i < 8; i++) begin
        if (i < int'(npush)) fifo_q[wr_q + 5'(i)] <= push[i];
      end
      wr_q   <= wr_q + 5'(npush);
      rd_q   <= pop ? rd_q + 5'd8 : rd_q;
      fcnt_q <= fcnt_q + 6'(npush) - (pop ? 6'd8 : 6'd0);
      if (int'(fcnt_q) + int'(npush) - (pop ? 8 : 0) > FD) err <= 1'b1;
      if (slot) begin
        errp_v_q <= pop && fifo_q[rd_q + 5'd7].last && !cur_drop;
        if (pop) drop_q <= cur_drop && !fifo_q[rd_q + 5'd7].last;
        errp_q   <= fifo_q[rd_q + 5'd7].err;
      end
      for (int i = 0; i < 8; i++) begin
        if (i < int'(nev)) evq_q[ewr_q + 3'(i)] <= evs[i];
      end
      ewr_q  <= ewr_q + 3'(nev);
      erd_q  <= erd;
      ecnt_q <= ecnt + nev;
      if (int'(ecnt) + int'(nev) > EQ) err <= 1'b1;
    end
  end
endmodule
