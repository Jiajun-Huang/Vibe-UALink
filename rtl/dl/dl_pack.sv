// DL flit packer (DL spec 2.3.3 - 2.3.5): TL flits + DL message DWords -> payload of DL flits.
//
// Follows the Figure 2-5 flow chart one half segment per tick (tick = this port's TDM slot, so a
// flit is built in one PL flit time). Tick A of segment s: alternative sector, carry-over, then TL
// Flit[0] if one is queued, else zero fill to the end of the first half. Tick B: TL Flit[1] if
// sectors remain. A flit placed on tick B after a full first half is designated TL Flit[0]
// (special case of 2.3.4, dl_notes D2). TL sector k = tl_flit[32k +: 32] (dl_notes D4).
//
// Built flits go to a 2-entry ring (segment-local sector arrays + segment headers) read by dl_tx.
// A new flit is started only when there is something to send and a ring entry is free. A flush drops
// everything but the flit dl_tx is in the middle of (out_busy): it goes out whole.
module dl_pack
  import ualink_pkg::*;
#(
    parameter int TLQ = 4                       // TL flit input queue depth (power of 2)
) (
    input  logic                    clk,
    input  logic                    rst_n,
    input  logic                    flush,      // link reset: drop queued, carried and built flits
    input  logic                    tick,
    input  logic                    en,         // DL Up: payload flits may be built
    input  logic                    tl_open,    // channel 0 online: TL flits may be packed
    input  logic [15:0]             peer_rate,  // peer TL rate in 50 kHz units (DL 2.5, full = 31250)
    input  logic                    peer_rate_v,
    input  logic                    tl_valid,
    output logic                    tl_ready,
    input  logic [511:0]            tl_flit,
    input  logic [1:0]              tl_m,       // message bits {M1, M0}
    input  logic                    msg_valid,
    input  logic [31:0]             msg_dw,
    output logic                    msg_pop,
    output logic                    out_valid,
    output logic [4:0][31:0][31:0]  out_sec,    // [segment][local sector]
    output logic [4:0][7:0]         out_sh,
    input  logic                    out_take,
    input  logic                    out_busy,   // dl_tx is sending the flit at the output
    output logic                    carry_pend  // a TL flit is split across DL flits
);
  // ------------------------------------------------------------------ TL flit queue + DL 2.5 pacing
  // Credit in units of 1/FULL_RATE TL flit: peer_rate is added per TDM slot of this port, as the rate is
  // normalised to the port's width (DL 2.4.2.2), and a flit costs FULL_RATE. The remainder is kept, so any
  // ratio is met on average. No credit is added while a flit is already saved up and not sent, so after an idle
  // time the port sends at most one flit ahead of the rate: n slots admit at most 1 + (n + 1) peer_rate / FULL_RATE.
  localparam logic [15:0] FULL_RATE = 16'd31250;
  logic [16:0]  pace_q, pace_add, pace_next;    // < FULL_RATE + peer_rate
  logic         pace_en, pace_ok, pace_tx;
  logic         q_valid;
  logic [513:0] q_data;
  logic         q_pop, q_ready;
  assign pace_en  = peer_rate_v && peer_rate != 16'd0 && peer_rate < FULL_RATE;
  assign pace_ok  = !pace_en || pace_q >= {1'b0, FULL_RATE};
  // TL flits are taken only while channel 0 is online and within peer_rate pacing
  assign tl_ready = q_ready && tl_open && en && pace_ok;
  assign pace_tx  = tl_valid && tl_ready;
  always_comb begin
    pace_add  = pace_q + ((tick && (pace_tx || pace_q < {1'b0, FULL_RATE})) ? {1'b0, peer_rate} : 17'd0);
    pace_next = pace_tx ? pace_add - {1'b0, FULL_RATE} : pace_add;
  end
  always_ff @(posedge clk) begin
    if (!rst_n || flush || !pace_en) pace_q <= {1'b0, FULL_RATE};
    else if (en && tl_open) pace_q <= pace_next;
  end
  /* verilator lint_off PINCONNECTEMPTY */
  ualink_fifo #(.W(514), .DEPTH(TLQ)) u_q (
      .clk, .rst_n(rst_n && !flush),
      .in_valid(tl_valid && tl_open && en && pace_ok), .in_ready(q_ready), .in_data({tl_m, tl_flit}),
      .out_valid(q_valid), .out_data(q_data), .out_valid1(), .out_data1(),
      .pop({1'b0, q_pop}), .count()
  );
  /* verilator lint_on PINCONNECTEMPTY */

  // ------------------------------------------------------------------ state
  logic [1:0][4:0][31:0][31:0] sec_q;
  logic [1:0][4:0][7:0]        sh_q;
  logic [1:0]                  vld_q;
  logic                        wr_q, rd_q;
  logic                        bld_q;           // building a flit
  logic [3:0]                  h_q;             // next half-segment tick 0..9
  logic [5:0]                  lp_q;            // next free local sector in the segment
  logic                        fhf_q;           // first half was full after alt + carry
  logic                        f0_q;
  logic [1:0]                  m0_q;
  logic                        alt_q;
  logic [3:0]                  cn_q;            // carried sectors 0..15
  logic [14:0][31:0]           cs_q;

  assign out_valid  = vld_q[rd_q];
  assign out_sec    = sec_q[rd_q];
  assign out_sh     = sh_q[rd_q];
  assign carry_pend = cn_q != 4'd0;

  // ------------------------------------------------------------------ one tick
  logic                 start, act, tick_a, avail, place, fhf, f0, f1, alt, last;
  logic [3:0]           h;
  logic [2:0]           s;
  logic [5:0]           nsec, lp, k;
  logic [1:0]           m0, m1;
  logic [31:0]          wen;
  logic [31:0][31:0]    wdat;
  logic [3:0]           cn;
  logic [14:0][31:0]    cs;
  logic [15:0][31:0]    fs;

  assign avail = tl_open && q_valid;
  assign start = tick && !bld_q && !vld_q[wr_q] && en && (cn_q != 4'd0 || avail || msg_valid);
  assign act   = tick && (bld_q || start);
  assign h     = bld_q ? h_q : 4'd0;
  assign s     = h[3:1];
  assign tick_a = !h[0];
  assign last  = h == 4'd9;
  assign fs    = q_data[511:0];

  always_comb begin
    nsec = 6'(DL_SEG_SECT[s]);
    lp      = tick_a ? 6'd0 : lp_q;
    wen     = '0;
    wdat    = '0;
    msg_pop = 1'b0;
    q_pop   = 1'b0;
    place   = 1'b0;
    alt     = tick_a ? 1'b0 : alt_q;
    fhf     = fhf_q;
    f0      = tick_a ? 1'b0 : f0_q;
    m0      = tick_a ? 2'd0 : m0_q;
    f1      = 1'b0;
    m1      = 2'd0;
    cn      = cn_q;
    cs      = cs_q;
    k       = 6'd0;
    if (act) begin
      if (tick_a) begin
        if (msg_valid) begin                       // step 2: DL alternative sector
          wen[0]  = 1'b1;
          wdat[0] = msg_dw;
          msg_pop = 1'b1;
          alt     = 1'b1;
          lp      = 6'd1;
        end
        for (int i = 0; i < 15; i++) begin         // step 3: carry-over (always fits: <= 15 sectors)
          if (i < int'(cn_q)) begin
            wen[int'(lp)+i]  = 1'b1;
            wdat[int'(lp)+i] = cs_q[i];
          end
        end
        lp  = lp + 6'(cn_q);
        cn  = 4'd0;
        fhf = lp >= 6'd16;
        place = avail && lp < nsec;                // step 4: TL Flit[0] on this tick
        if (!place && lp < 6'd16) lp = 6'd16;      //         else zero fill the first half
      end else begin
        place = cn_q == 4'd0 && lp < nsec && avail;   // steps 6, 7: TL Flit[1]
      end
      if (place) begin
        q_pop = 1'b1;
        k = (nsec - lp < 6'd16) ? nsec - lp : 6'd16;
        for (int i = 0; i < 16; i++) begin
          if (i < int'(k)) begin
            wen[int'(lp)+i]  = 1'b1;
            wdat[int'(lp)+i] = fs[i];
          end else begin
            cs[i-int'(k)] = fs[i];
          end
        end
        cn = 4'(6'd16 - k);
        lp = lp + k;
        if (tick_a || (!f0_q && fhf_q)) begin
          f0 = 1'b1;
          m0 = q_data[513:512];
        end else begin
          f1 = 1'b1;
          m1 = q_data[513:512];
        end
      end
    end
  end

  dl_sh_t sh;
  always_comb begin
    sh            = '0;
    sh.alt_sector = alt;
    sh.flit0      = f0;
    sh.msg0       = m0;
    sh.flit1      = f1;
    sh.msg1       = m1;
  end

  always_ff @(posedge clk) begin
    if (!rst_n || flush) begin
      if (rst_n && out_busy && !out_take) begin   // the flit on the wire stays until its last beat
        vld_q[!rd_q] <= 1'b0;
        wr_q         <= !rd_q;
      end else begin
        vld_q <= '0;
        wr_q  <= 1'b0;
        rd_q  <= 1'b0;
      end
      bld_q <= 1'b0;
      h_q   <= '0;
      lp_q  <= '0;
      fhf_q <= 1'b0;
      f0_q  <= 1'b0;
      m0_q  <= '0;
      alt_q <= 1'b0;
      cn_q  <= '0;
      cs_q  <= '0;
    end else begin
      if (out_take) begin
        vld_q[rd_q] <= 1'b0;
        rd_q        <= !rd_q;
      end
      if (act) begin
        if (start) begin
          sec_q[wr_q] <= '0;
          sh_q[wr_q]  <= '0;
        end
        for (int j = 0; j < 32; j++) begin
          if (wen[j]) sec_q[wr_q][s][j] <= wdat[j];
        end
        lp_q  <= lp;
        cn_q  <= cn;
        cs_q  <= cs;
        alt_q <= alt;
        f0_q  <= f0;
        m0_q  <= m0;
        if (tick_a) fhf_q <= fhf;
        else sh_q[wr_q][s] <= sh;
        if (last) begin
          vld_q[wr_q] <= 1'b1;
          wr_q        <= !wr_q;
          bld_q       <= 1'b0;
          h_q         <= '0;
        end else begin
          bld_q <= 1'b1;
          h_q   <= h + 4'd1;
        end
      end
    end
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n && !flush) begin
      a_take_valid : assert (!out_take || out_valid);
      a_lp_range : assert (!act || lp <= nsec);
    end
  end
`endif
endmodule
