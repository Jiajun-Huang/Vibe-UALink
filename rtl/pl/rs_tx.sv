// Transmit Reconciliation Sublayer, one port (DL/PL 3.2.2-3.2.4, 3.2.6, 3.2.7, 3.2.9, 3.2.10, 3.3.5,
// 3.3.7, 3.8; rs_notes R4-R8, R13).
//
// Schedule (in this port's TDM slots, 10 slots per codeword): at each codeword boundary decide what the
// codeword carries (R5): a DL flit (tx_pd_ready / tx_pd_flit_start / tx_pd_group_start for its 10 slots)
// or an Idle / Remote Fault / PwrDn control flit, as a Start Flit at AM / RAM slots. The decision goes
// into a queue.
// Emit: E slots later (E covers the DL's ready-to-valid delay) each slot sends one word of 8 blocks to the
// PCS: the DL's beat for a DL flit, generated control blocks otherwise.
// Link Resiliency (3.8.1): PL B (cfg_resil, cfg_pl_id = 1) starts every codeword 5 slots (half a codeword)
// after PL A; both count codewords from reset, so the AMs are at the same codeword index.
module rs_tx
  import rs_pkg::*;
#(
    parameter int NP         = 1,       // TDM ports
    parameter int R2V        = 3,       // tx_pd_ready -> tx_dp_valid, cycles
    parameter int AM_PERIOD  = 4096,    // codewords (3.2.7)
    parameter int RAM_PERIOD = 32,      // codewords (Table 3-5)
    parameter int RM_PERIOD  = 1024,    // rate-matching Idle Flit period, codewords (3.3.5)
    parameter int GROUP      = 4,       // FEC codeword interleave
    localparam int CWW       = $clog2(AM_PERIOD)
) (
    input  logic        clk,
    input  logic        rst_n,
    input  logic        slot,           // this port's TDM slot
    // DL side, in the DL's slot for this port (tx_dp_port_id)
    input  logic        dp_slot,
    input  logic        dp_active,
    input  logic        dp_valid,
    input  logic        dp_flit_start,
    input  logic [511:0] dp_data,
    input  logic [2:0]  dp_command,
    input  logic        dp_uerr,
    output logic        pd_ready,       // in slot
    output logic        pd_flit_start,
    output logic        pd_group_start,
    // from the receive RS of this port
    input  logic [1:0]  link_fault,
    input  logic        idle_rx,        // an Idle Flit was received (pulse)
    // configuration
    input  logic        cfg_resil,      // Link Resiliency: PL ID in Start Flits
    input  logic        cfg_pl_id,
    input  logic        cfg_ram_en,     // RAMs at power up (debug register, 3.2.10)
    // PCS side, in slot
    output logic        pcs_valid,
    output blk_t [7:0]  pcs_blk,
    output logic        pcs_flit_start,
    output logic        pcs_am,
    output logic        err             // sticky: DL beat missing or misaligned
);
  localparam int E   = (R2V + NP - 1) / NP + 1;      // emit lag, slots
  localparam int BD  = 1 << $clog2(E + 2);           // DL beats in flight
  localparam int DD  = 1 << $clog2(E / 10 + 3);      // decisions in flight
  localparam int GN  = (AM_PERIOD + GROUP - 1) / GROUP;
  localparam int GWD = (GN > 1) ? $clog2(GN) : 1;
  if (AM_PERIOD % RAM_PERIOD != 0 || AM_PERIOD % RM_PERIOD != 0 || (1 << CWW) != AM_PERIOD ||
      AM_PERIOD / RAM_PERIOD > 128) begin : g_bad_period
    $error("rs_tx: AM_PERIOD must be a power of 2, a multiple of RAM_PERIOD and RM_PERIOD, <= 128 RAM periods");
  end

  typedef enum logic [1:0] {M_AM, M_RAM_WAIT, M_RAM_COUNT, M_RAM_GAP} mode_e;

  typedef struct packed {
    logic [1:0] kind;
    logic       start;
    logic [7:0] mark;
    logic       plid_en;
    logic       plid;
  } desc_t;

  // ------------------------------------------------------------------ DL status, sampled in its slot
  logic act_q, pwr_cmd_q, uerr_q, idle_pend_q;
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      act_q     <= 1'b0;
      pwr_cmd_q <= 1'b0;
      uerr_q    <= 1'b0;
    end else if (dp_slot) begin
      act_q     <= dp_active;
      pwr_cmd_q <= dp_command == 3'd1;
      uerr_q    <= dp_uerr;
    end
  end

  // ------------------------------------------------------------------ schedule
  logic [3:0]     ws_q;              // word of the codeword being scheduled
  logic [CWW-1:0] cw_q;
  mode_e          mode_q;
  logic           pwr_q, idle_seen_q, data_q, lgv_q;
  logic [7:0]     cnt_q;
  logic [GWD-1:0] lgrp_q;

  logic           boundary, stag;
  assign boundary = slot && ws_q == 4'd0;
  assign stag     = cfg_resil && cfg_pl_id;

  // decision for codeword cw_q
  desc_t          d;
  logic           d_grp;
  mode_e          mode_n;
  logic           pwr_n, idle_seen_n;
  logic [7:0]     cnt_n;
  always_comb begin
    int r;
    logic       mk;
    logic [7:0] mark;
    pwr_n       = pwr_q;
    mode_n      = mode_q;
    idle_seen_n = idle_seen_q;
    cnt_n       = cnt_q;
    if (pwr_cmd_q) begin
      pwr_n  = 1'b1;
      mode_n = M_AM;
    end else if (pwr_q) begin
      pwr_n = 1'b0;
      if (cfg_ram_en) begin
        mode_n      = M_RAM_WAIT;
        idle_seen_n = 1'b0;
      end
    end else if (idle_pend_q || idle_rx) begin
      idle_seen_n = 1'b1;
    end
    mk   = 1'b0;
    mark = 8'h00;
    r    = (AM_PERIOD - int'(cw_q)) / RAM_PERIOD;
    case (mode_n)
      M_AM: mk = cw_q == '0;
      M_RAM_WAIT: begin
        if (int'(cw_q) % RAM_PERIOD == 0) begin
          mk = 1'b1;
          if (idle_seen_n && r % 8 == 6) begin
            cnt_n  = 8'((r > 7) ? r : r + AM_PERIOD / RAM_PERIOD);
            mode_n = M_RAM_COUNT;
            mark   = cnt_n;
          end else begin
            mark = 8'hFF;
          end
        end
      end
      M_RAM_COUNT: begin
        if (int'(cw_q) % RAM_PERIOD == 0) begin
          mk    = 1'b1;
          cnt_n = cnt_q - 8'd1;
          mark  = cnt_n;
          if (cnt_n[2:0] == 3'd0) mode_n = M_RAM_GAP;
        end
      end
      default: begin
        if (cw_q == '0) begin
          mode_n = M_AM;
          mk     = 1'b1;
        end
      end
    endcase
    d.start = mk;
    d.mark  = mark;
    if (pwr_n) d.kind = K_PWRDN;
    else if (uerr_q || link_fault == LF_REMOTE) d.kind = K_IDLE;
    else if (link_fault == LF_LOCAL) d.kind = K_FAULT;
    else if (mk || int'(cw_q) % RM_PERIOD == 0) d.kind = K_IDLE;
    else if (act_q && (mode_n == M_AM || mode_n == M_RAM_GAP)) d.kind = K_DATA;
    else d.kind = K_IDLE;
    d.plid_en = mk && (cfg_resil || d.kind == K_PWRDN);
    d.plid    = cfg_pl_id;
    d_grp     = d.kind == K_DATA && (!lgv_q || lgrp_q != GWD'(int'(cw_q) / GROUP));
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      ws_q        <= stag ? 4'd5 : 4'd0;
      cw_q        <= '0;
      mode_q      <= M_AM;
      pwr_q       <= 1'b0;
      idle_seen_q <= 1'b0;
      idle_pend_q <= 1'b0;
      cnt_q       <= '0;
      data_q      <= 1'b0;
      lgv_q       <= 1'b0;
      lgrp_q      <= '0;
    end else begin
      if (idle_rx) idle_pend_q <= 1'b1;
      if (slot) ws_q <= (ws_q == 4'd9) ? 4'd0 : ws_q + 4'd1;
      if (boundary) begin
        cw_q        <= cw_q + CWW'(1);
        mode_q      <= mode_n;
        pwr_q       <= pwr_n;
        idle_seen_q <= idle_seen_n;
        idle_pend_q <= 1'b0;
        cnt_q       <= cnt_n;
        data_q      <= d.kind == K_DATA;
        if (d.kind == K_DATA) begin
          lgv_q  <= 1'b1;
          lgrp_q <= GWD'(int'(cw_q) / GROUP);
        end
      end
    end
  end

  assign pd_ready       = slot && (ws_q == 4'd0 ? d.kind == K_DATA : data_q);
  assign pd_flit_start  = boundary && d.kind == K_DATA;
  assign pd_group_start = boundary && d_grp;

  // ------------------------------------------------------------------ decisions and DL beats in flight
  // unused FIFO ports
  /* verilator lint_off UNUSEDSIGNAL */
  logic                          dq_rdy, dq_v1, bq_v1;
  desc_t                         dq_o1;
  logic [512:0]                  bq_o1;
  logic [$clog2(DD+1)-1:0]       dq_cnt;
  logic [$clog2(BD+1)-1:0]       bq_cnt;
  /* verilator lint_on UNUSEDSIGNAL */
  desc_t                         dq_out;
  logic                          dq_v;
  logic                          dq_pop;
  ualink_fifo #(.W($bits(desc_t)), .DEPTH(DD)) u_dq (
      .clk, .rst_n, .in_valid(boundary), .in_ready(dq_rdy), .in_data(d), .out_valid(dq_v), .out_data(dq_out),
      .out_valid1(dq_v1), .out_data1(dq_o1), .pop({1'b0, dq_pop}), .count(dq_cnt)
  );

  logic [512:0]                  bq_out;
  logic                          bq_v, bq_pop, bq_rdy;
  ualink_fifo #(.W(513), .DEPTH(BD)) u_bq (
      .clk, .rst_n, .in_valid(dp_slot && dp_valid), .in_ready(bq_rdy), .in_data({dp_flit_start, dp_data}),
      .out_valid(bq_v), .out_data(bq_out), .out_valid1(bq_v1), .out_data1(bq_o1), .pop({1'b0, bq_pop}), .count(bq_cnt)
  );

  // ------------------------------------------------------------------ emit
  logic [7:0] lag_q;
  logic       on;
  logic [3:0] we_q;
  desc_t      cur_q;
  desc_t      cur;
  assign on     = lag_q == 8'(E);
  assign dq_pop = on && slot && we_q == 4'd0;
  assign cur    = (we_q == 4'd0) ? dq_out : cur_q;
  assign bq_pop = on && slot && cur.kind == K_DATA && bq_v;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      lag_q <= stag ? 8'd251 : 8'd0;          // PL B: its first codeword starts 5 slots later
      we_q  <= '0;
      cur_q <= '0;
    end else begin
      if (slot && !on) lag_q <= lag_q + 8'd1;
      if (on && slot) begin
        we_q <= (we_q == 4'd9) ? 4'd0 : we_q + 4'd1;
        if (we_q == 4'd0) cur_q <= dq_out;
      end
    end
  end

  always_comb begin
    pcs_valid      = on && slot;
    pcs_flit_start = we_q == 4'd0;
    pcs_am         = we_q == 4'd0 && cur.start;
    for (int m = 0; m < 8; m++) begin
      if (cur.kind == K_DATA) begin
        pcs_blk[m].sh = SH_DATA;
        pcs_blk[m].p  = beat_block(bq_out[511:0], m);
      end else begin
        pcs_blk[m] = ctrl_block(cur.kind, cur.start, cur.mark, cur.plid_en, cur.plid, 8 * int'(we_q) + m);
      end
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n) err <= 1'b0;
    else if ((dq_pop && !dq_v) || (on && slot && cur.kind == K_DATA && (!bq_v || bq_out[512] != (we_q == 4'd0))) ||
             (dp_slot && dp_valid && !bq_rdy))
      err <= 1'b1;
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      // the decision for a codeword is there when its first word is emitted
      a_desc : assert (!dq_pop || dq_v);
      // a DL flit's beats are there in order
      a_beat : assert (!(on && slot && cur.kind == K_DATA) || (bq_v && bq_out[512] == (we_q == 4'd0)));
      a_beat_room : assert (!(dp_slot && dp_valid) || bq_rdy);
    end
  end
`endif
endmodule
