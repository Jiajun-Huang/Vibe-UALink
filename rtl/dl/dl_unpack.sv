// DL flit unpacker (DL 2.3.4, 2.3.5), one DL port: accepted in-order payload flits -> TL flits + DL messages.
//
// One segment per cycle (5 cycles per flit), in the order of dv/model/ualink/dl/packer.py DlUnpacker:
// alternative sector (message), carry-over of a split TL flit, TL Flit[0], TL Flit[1] (at the second
// half when there is no Flit[0], dl_notes D2). Unallocated sectors must be zero. A rule violation sets
// err for one cycle and drops the rest of the flit's segment; the TL flit in progress is discarded.
// Up to two TL flits finish per segment; they wait in a small queue (the TL never back-pressures).
module dl_unpack
  import ualink_pkg::*;
#(
    parameter int OQ = 16                 // TL flit output queue (power of 2)
) (
    input  logic                  clk,
    input  logic                  rst_n,
    input  logic                  flush,
    input  logic                  start,  // unpack the flit now in rd_beats
    output logic                  busy,
    input  logic [9:0][511:0]     rd_beats,
    input  logic                  tl_open,          // channel 0 accepted (dl_msg)
    output logic                  tl_valid,
    output logic [511:0]          tl_flit,
    output logic [1:0]            tl_m,
    output logic                  msg_valid,
    output logic [31:0]           msg_dw,
    output logic                  err,
    output logic                  err_ovf           // output queue overflow (sizing bug)
);
  // ------------------------------------------------------------------ flit bytes -> sectors
  logic [DL_SECTORS-1:0][31:0] sec_all;
  logic [4:0][7:0]             sh_all;
  for (genvar x = 0; x < DL_SECTORS; x++) begin : g_sec
    for (genvar y = 0; y < 4; y++) begin : g_b
      localparam int P = DL_SB_POS[4*x+y];
      assign sec_all[x][8*y +: 8] = rd_beats[P/64][511-8*(P%64) -: 8];
    end
  end
  for (genvar sg = 0; sg < 5; sg++) begin : g_sh
    localparam int P = DL_SH_POS[sg];
    assign sh_all[sg] = rd_beats[P/64][511-8*(P%64) -: 8];
  end

  logic [2:0]        s_q;
  logic              busy_q;
  logic [3:0]        pc_q;                 // sectors held of the TL flit in progress (0..15)
  logic [15:0][31:0] part_q;
  logic [1:0]        pm_q;
  assign busy = busy_q;

  logic [31:0][31:0] seg;
  logic [5:0]        nsec, mid;
  dl_sh_t            sh;
  always_comb begin
    seg  = '0;
    nsec = 6'(DL_SEG_SECT[s_q]);
    mid  = 6'(DL_SEG_MID[s_q] - DL_SEG_BASE[s_q]);   // local index of the second half
    for (int j = 0; j < 32; j++) begin
      if (j < int'(nsec)) seg[j] = sec_all[DL_SEG_BASE[s_q] + j];
    end
    sh = dl_sh_t'(sh_all[s_q]);
  end

  // ------------------------------------------------------------------ one segment
  logic              act, bad, fhf;
  logic [5:0]        pos;
  logic [4:0]        pc;
  logic [15:0][31:0] part;
  logic [1:0]        pm;
  logic [31:0]       used;
  logic [1:0]        o_v;
  logic [1:0][513:0] o_d;
  logic              mv;
  logic [31:0]       mdw;
  logic              go;
  logic [5:0]        k;

  assign act = busy_q;

  always_comb begin
    pos  = '0;
    pc   = {1'b0, pc_q};
    part = part_q;
    pm   = pm_q;
    used = '0;
    bad  = 1'b0;
    fhf  = 1'b0;
    o_v  = '0;
    o_d  = '0;
    mv   = 1'b0;
    mdw  = '0;
    go   = 1'b0;
    k    = '0;
    if (act) begin
      if (sh.alt_sector) begin
        mv      = 1'b1;
        mdw     = seg[0];
        used[0] = 1'b1;
        pos     = 6'd1;
      end
      for (int step = 0; step < 3; step++) begin
        // step 0: carry-over; step 1: TL Flit[0]; step 2: TL Flit[1]
        go = 1'b0;
        k  = '0;
        if (step == 0) begin
          go = pc != 5'd0;
        end else if (step == 1) begin
          fhf = pos >= mid;
          if (sh.flit0) begin
            if (pc != 5'd0 || pos >= nsec) bad = 1'b1;
            go = 1'b1;
            pm = sh.msg0;
          end
        end else if (sh.flit1) begin
          if (!sh.flit0) begin
            if (fhf) bad = 1'b1;
            pos = mid;
          end
          if (pc != 5'd0 || pos >= nsec) bad = 1'b1;
          go = 1'b1;
          pm = sh.msg1;
        end
        if (go && !bad) begin
          k = (6'd16 - 6'(pc) < nsec - pos) ? 6'd16 - 6'(pc) : nsec - pos;
          for (int i = 0; i < 16; i++) begin
            if (i >= int'(pc) && i < int'(pc) + int'(k)) begin
              part[i] = seg[int'(pos) + i - int'(pc)];
              used[int'(pos) + i - int'(pc)] = 1'b1;
            end
          end
          pc  = pc + 5'(k);
          pos = pos + k;
          if (pc == 5'd16) begin
            if (o_v[0]) begin
              o_v[1] = 1'b1;
              o_d[1] = {pm, part};
            end else begin
              o_v[0] = 1'b1;
              o_d[0] = {pm, part};
            end
            pc = '0;
          end
        end
      end
      for (int j = 0; j < 32; j++) begin
        if (j < int'(nsec) && !used[j] && seg[j] != 32'h0) bad = 1'b1;
      end
      if (bad) begin
        o_v = '0;
        mv  = 1'b0;
        pc  = '0;
      end
    end
  end
  assign err = act && bad;

  // ------------------------------------------------------------------ output queue
  logic [$clog2(OQ+1)-1:0] cnt, space;
  logic [0:0][513:0]       q_out;
  logic                    ovf;
  ualink_mfifo #(.W(514), .DEPTH(OQ), .NIN(2), .NOUT(1)) u_oq (
      .clk, .rst_n(rst_n && !flush),
      .in_valid(o_v & {2{tl_open}}), .in_data(o_d),
      .space, .overflow(ovf),
      .out_data(q_out), .count(cnt), .pop(cnt != '0)
  );
  assign tl_valid  = cnt != '0;
  assign tl_flit   = q_out[0][511:0];
  assign tl_m      = q_out[0][513:512];
  assign msg_valid = mv;
  assign msg_dw    = mdw;
  assign err_ovf   = ovf;
  logic unused;
  assign unused = ^{space, sh.rsvd};

  always_ff @(posedge clk) begin
    if (!rst_n || flush) begin
      s_q    <= '0;
      busy_q <= 1'b0;
      pc_q   <= '0;
      part_q <= '0;
      pm_q   <= '0;
    end else begin
      if (start) begin
        busy_q <= 1'b1;
        s_q    <= '0;
      end else if (act) begin
        pc_q   <= pc[3:0];
        part_q <= part;
        pm_q   <= pm;
        s_q    <= s_q + 3'd1;
        if (s_q == 3'd4) busy_q <= 1'b0;
      end
    end
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n && !flush) begin
      a_start_idle : assert (!(start && busy_q));
      a_no_overflow : assert (!ovf);
    end
  end
`endif
endmodule
