// Formal harness: station send side of RdRsp + WrRsp (spec 2.5, 2.6, 2.7.8), upli_out_rsp.
//
// Free inputs: reset, connection, read-response beats, write responses, credit returns. Assumed:
//   the peer's credit returns follow 2.6 / 4.3 and never exceed CNT_W bits
//   each port's RdRsp input is a stream of whole responses: a multi-beat group (NumBeats > 0) has offsets
//   0, 1, .., the same NumBeats and VC on every beat, Last on the final one; single beats (NumBeats = 0) are free
// data[3:0] carries a beat number; the DUT never looks at data.
//
// Proven by k-induction, per port:
//   2.6    beats only when connected, after the initial credit release, each with a credit (upli_credit_chk)
//   2.5    every beat's PortID is the station's TDM phase (each channel locks its own phase)
//   2.7.8  a multi-beat response starts only with credits for all its beats, then fills the port's next slots
//          without a gap, offsets ascending, Last only on the final beat
//   2.7.8  write responses are never blocked by read responses, nor the reverse: each channel uses the slot
//          whenever it has a beat and credits
//   no beat is lost, duplicated, reordered or changed (except PortID and Pool)
//   2.6    a pool credit is only spent on a VC that has no credit of its own (except by such ISOLATE responses)
//   VCs and credit returns are free: this holds for every VC and every mix of pool and VC credits up to
//   2**CNT_W - 1 per port and class, also VCs that never get a credit
//   an ISOLATE response that carries Pool = 1 (ras_notes A3) only ever uses a pool credit
module fv_upli_out_rsp
  import ualink_pkg::*;
#(
    parameter int NUM_PORTS = 4,
    parameter int CNT_W     = 4,
    parameter int INIT_HOLD = 2
) (
    input logic                        clk,
    input logic                        rst_n,
    input logic                        cr_conn_in,
    input logic                        beat_conn_in,
    input logic [NUM_PORTS-1:0]        in_rd_valid,
    input upli_rdrsp_t [NUM_PORTS-1:0] in_rd,
    input logic [NUM_PORTS-1:0]        in_wr_valid,
    input upli_wrrsp_t [NUM_PORTS-1:0] in_wr,
    input upli_credit_t                cr_rd,
    input upli_credit_t                cr_wr
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);

  logic       cr_en_q, beat_en_q;
  logic [1:0] phase_q;
  localparam logic [1:0] PMASK = 2'(NUM_PORTS - 1);
  always @(posedge clk) begin
    if (!rst_n) begin
      cr_en_q   <= 1'b0;
      beat_en_q <= 1'b0;
      phase_q   <= '0;
    end else begin
      if (cr_conn_in) cr_en_q <= 1'b1;
      if (cr_conn_in && beat_conn_in) beat_en_q <= 1'b1;
      phase_q <= (phase_q + 2'd1) & PMASK;
    end
  end

  // ---------------------------------------------------------------- DUT and checkers
  logic [NUM_PORTS-1:0] in_rd_ready, in_wr_ready;
  logic                 rd_vld, wr_vld, err;
  upli_rdrsp_t          rd;
  upli_wrrsp_t          wr;
  upli_out_rsp #(.NUM_PORTS(NUM_PORTS), .CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_dut (
      .clk, .rst_n, .beat_en(beat_en_q), .phase(phase_q),
      .in_rd_valid, .in_rd_ready, .in_rd, .in_wr_valid, .in_wr_ready, .in_wr,
      .rd_vld, .rd, .wr_vld, .wr, .cr_rd, .cr_wr, .err);

  logic [3:0][4:0][CNT_W-1:0] rd_cnt, wr_cnt;
  logic [3:0][7:0]            rd_hold, wr_hold;
  upli_credit_chk #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_chk_rd (
      .clk, .rst_n, .credit_en(cr_en_q), .beat_en(beat_en_q),
      .cr_vld(cr_rd.vld), .cr_pool(cr_rd.pool), .cr_vc(cr_rd.vc), .cr_num(cr_rd.num), .cr_init_done(cr_rd.init_done),
      .beat_vld(rd_vld), .beat_port(rd.port_id), .beat_vc(rd.vc), .beat_pool(rd.pool),
      .shadow_cnt(rd_cnt), .shadow_hold(rd_hold));
  upli_credit_chk #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_chk_wr (
      .clk, .rst_n, .credit_en(cr_en_q), .beat_en(beat_en_q),
      .cr_vld(cr_wr.vld), .cr_pool(cr_wr.pool), .cr_vc(cr_wr.vc), .cr_num(cr_wr.num), .cr_init_done(cr_wr.init_done),
      .beat_vld(wr_vld), .beat_port(wr.port_id), .beat_vc(wr.vc), .beat_pool(wr.pool),
      .shadow_cnt(wr_cnt), .shadow_hold(wr_hold));

  // ---------------------------------------------------------------- the peer returns credits legally
  logic [3:0] rd_done_q, wr_done_q;
  always @(posedge clk) begin
    rd_done_q <= rst_n ? cr_rd.init_done : 4'b0;
    wr_done_q <= rst_n ? cr_wr.init_done : 4'b0;
  end
  always @(*) begin
    if (!cr_en_q) assume (cr_rd.vld == '0 && cr_rd.init_done == '0 && cr_wr.vld == '0 && cr_wr.init_done == '0);
    if (!init_q) begin
      assume ((rd_done_q & ~cr_rd.init_done) == '0 && (wr_done_q & ~cr_wr.init_done) == '0);
      assume ((~rd_done_q & cr_rd.init_done & cr_rd.vld) == '0);
      assume ((~wr_done_q & cr_wr.init_done & cr_wr.vld) == '0);
    end
  end
  for (genvar p = 0; p < 4; p++) begin : g_cr
    for (genvar c = 0; c < 5; c++) begin : g_c
      always @(*) begin
        if (cr_rd.vld[p] && (c == 4 ? cr_rd.pool[p] : (!cr_rd.pool[p] && cr_rd.vc[p] == 2'(c))))
          assume (8'(rd_cnt[p][c]) + 8'(cr_rd.num[p]) + 8'd1 < 8'(1 << CNT_W));
        if (cr_wr.vld[p] && (c == 4 ? cr_wr.pool[p] : (!cr_wr.pool[p] && cr_wr.vc[p] == 2'(c))))
          assume (8'(wr_cnt[p][c]) + 8'(cr_wr.num[p]) + 8'd1 < 8'(1 << CNT_W));
        if (!init_q && rst_n) begin
          h_rd_cnt : assert (rd_cnt[p][c] == (c == 4 ? u_dut.rd_pool[p] : u_dut.rd_vcc[p][c % 4]));
          h_wr_cnt : assert (wr_cnt[p][c] == (c == 4 ? u_dut.wr_pool[p] : u_dut.wr_vcc[p][c % 4]));
        end
      end
    end
    always @(*) begin
      if (!init_q && rst_n) begin
        h_rd_init : assert (u_dut.rd_init[p] == (rd_hold[p] >= 8'(INIT_HOLD)));
        h_wr_init : assert (u_dut.wr_init[p] == (wr_hold[p] >= 8'(INIT_HOLD)));
        h_en : assert (cr_en_q || !(beat_en_q || rd_done_q[p] || wr_done_q[p] || rd_hold[p] != 0 || wr_hold[p] != 0));
        h_done : assert ((rd_hold[p] == 0 || rd_done_q[p]) && (wr_hold[p] == 0 || wr_done_q[p]));
      end
    end
  end

  // ---------------------------------------------------------------- per port
  for (genvar p = 0; p < NUM_PORTS; p++) begin : g_p
    logic slot, rd_up, wr_up;
    assign slot  = phase_q == 2'(p);
    assign rd_up = slot && beat_en_q && rd_hold[p] >= 8'(INIT_HOLD);
    assign wr_up = slot && beat_en_q && wr_hold[p] >= 8'(INIT_HOLD);

    // input stream of whole responses with numbered beats
    logic [1:0] i_pos_q, i_nb_q, i_vc_q;
    logic [3:0] i_seq_q;
    logic       push;
    assign push = in_rd_valid[p] && in_rd_ready[p];
    always @(*) begin
      if (in_rd_valid[p]) begin
        assume (in_rd[p].data[3:0] == i_seq_q);
        if (i_pos_q != 2'd0) assume (in_rd[p].num_beats == i_nb_q && in_rd[p].vc == i_vc_q);
        if (in_rd[p].num_beats != 2'd0)
          assume (in_rd[p].offset == i_pos_q && in_rd[p].last == (i_pos_q == in_rd[p].num_beats));
      end
    end

    // output: beats left of the group in progress, its next offset, next beat number, beats buffered
    logic [2:0] left_q;
    logic [1:0] off_q, vc_q, nb_q;
    logic [3:0] o_seq_q, occ_q;
    logic       o_go;
    assign o_go = rd_vld && slot;
    always @(posedge clk) begin
      if (!rst_n) begin
        i_pos_q <= '0;
        i_nb_q  <= '0;
        i_vc_q  <= '0;
        i_seq_q <= '0;
        left_q  <= '0;
        off_q   <= '0;
        vc_q    <= '0;
        nb_q    <= '0;
        o_seq_q <= '0;
        occ_q   <= '0;
      end else begin
        if (push) begin
          i_pos_q <= (i_pos_q == in_rd[p].num_beats) ? 2'd0 : i_pos_q + 2'd1;
          i_nb_q  <= in_rd[p].num_beats;
          i_vc_q  <= in_rd[p].vc;
          i_seq_q <= i_seq_q + 4'd1;
        end
        if (o_go && left_q == 3'd0) begin
          left_q <= {1'b0, rd.num_beats};
          off_q  <= 2'd1;
          vc_q   <= rd.vc;
          nb_q   <= rd.num_beats;
        end else if (o_go) begin
          left_q <= left_q - 3'd1;
          off_q  <= off_q + 2'd1;
        end
        if (o_go) o_seq_q <= o_seq_q + 4'd1;
        occ_q <= occ_q + 4'(push) - 4'(o_go);
      end
    end

    upli_rdrsp_t [7:0] ent;            // buffered beats, oldest first
    logic rd_cr, wr_iso, wr_cr;
    assign rd_cr  = 8'(rd_cnt[p][{1'b0, ent[0].vc}]) + 8'(rd_cnt[p][4]) >= 8'(ent[0].num_beats) + 8'd1;
    assign wr_iso = in_wr[p].status == WRRSP_STATUS_ISOLATE && in_wr[p].pool;
    assign wr_cr  = wr_cnt[p][4] != '0 || (!wr_iso && wr_cnt[p][{1'b0, in_wr[p].vc}] != '0);

    always @(*) begin
      if (!init_q && rst_n) begin
        if (slot) begin
          // 2.7.8: multi-beat groups
          p_start : assert (!rd_vld || left_q != 3'd0 || rd.num_beats == 2'd0 || (rd.offset == 2'd0
              && 8'(rd_cnt[p][{1'b0, rd.vc}]) + 8'(rd_cnt[p][4]) >= 8'(rd.num_beats) + 8'd1));
          p_contig : assert (left_q == 3'd0 || (rd_vld && rd.offset == off_q && rd.num_beats == nb_q && rd.vc == vc_q));
          p_last : assert (!rd_vld || rd.num_beats == 2'd0 || rd.last == (left_q == 3'd1));
          p_seq : assert (!rd_vld || (occ_q != 4'd0 && rd.data[3:0] == o_seq_q));
          p_port : assert ((!rd_vld || rd.port_id == 2'(p)) && (!wr_vld || wr.port_id == 2'(p)));
          // each channel uses the slot whenever it can, whatever the other one does
          p_rd_progress : assert (!(rd_up && occ_q > {2'b0, ent[0].num_beats} && rd_cr) || rd_vld);
          p_wr_exact : assert (wr_vld == (wr_up && in_wr_valid[p] && wr_cr));
          p_wr_iso : assert (!wr_vld || !wr_iso || wr.pool);
          p_wr_same : assert (!wr_vld || {wr.auth_tag, wr.src_phys_acc_id, wr.dst_phys_acc_id, wr.tag, wr.status,
              wr.rsp_type, wr.vc} == {in_wr[p].auth_tag, in_wr[p].src_phys_acc_id, in_wr[p].dst_phys_acc_id,
              in_wr[p].tag, in_wr[p].status, in_wr[p].rsp_type, in_wr[p].vc});
        end
        p_pool_last : assert ((!rd_vld || !slot || !rd.pool || rd_cnt[p][{1'b0, rd.vc}] == '0)
                              && (!wr_vld || !slot || !wr.pool || wr_iso || wr_cnt[p][{1'b0, wr.vc}] == '0));
        p_wr_pop : assert (in_wr_ready[p] == (slot && wr_vld));

        // helper invariants: the DUT's bookkeeping and buffer contents
        h_rem : assert ({1'b0, u_dut.rem_q[p]} == left_q);
        h_left : assert (4'(left_q) <= occ_q && left_q <= 3'd3
            && (left_q == 3'd0 || (beat_en_q && rd_hold[p] >= 8'(INIT_HOLD))));
        h_left_cr : assert (left_q == 3'd0 || 8'(rd_cnt[p][{1'b0, vc_q}]) + 8'(rd_cnt[p][4]) >= 8'(left_q));
        h_off : assert (left_q == 3'd0 || {1'b0, nb_q} - {1'b0, off_q} + 3'd1 == left_q);
        h_occ : assert (u_dut.rb_cnt[p] == occ_q && occ_q <= 4'd8 && 4'(i_seq_q - o_seq_q) == occ_q);
        h_ptr : assert (u_dut.g_rb[p].u_rb.wr_q == u_dut.g_rb[p].u_rb.rd_q + occ_q[2:0]);
        h_ipos : assert (i_pos_q == 2'd0 || i_pos_q <= i_nb_q);
        h_empty : assert (occ_q != 4'd0 || i_pos_q == 2'd0);
      end
    end
    for (genvar i = 0; i < 8; i++) begin : g_e
      assign ent[i] = u_dut.g_rb[p].u_rb.mem_q[u_dut.g_rb[p].u_rb.rd_q + 3'(unsigned'(i))];
      logic fin;                       // the beat ends a response
      assign fin = ent[i].num_beats == 2'd0 || ent[i].offset == ent[i].num_beats;
      always @(*) begin
        if (!init_q && rst_n && 4'(i) < occ_q) begin
          h_ent : assert (ent[i].data[3:0] == o_seq_q + 4'(i) && (ent[i].num_beats == 2'd0
                          || (ent[i].last == fin && ent[i].offset <= ent[i].num_beats)));
          if (i == 0)
            h_first : assert (left_q == 3'd0 ? (ent[i].num_beats == 2'd0 || ent[i].offset == 2'd0)
                : (ent[i].num_beats == nb_q && ent[i].offset == off_q && ent[i].vc == vc_q));
          if (4'(i) + 4'd1 == occ_q)
            h_tail : assert (fin ? i_pos_q == 2'd0 : (i_pos_q == ent[i].offset + 2'd1
                             && i_nb_q == ent[i].num_beats && i_vc_q == ent[i].vc));
          else
            h_link : assert (fin ? (ent[(i+1)%8].num_beats == 2'd0 || ent[(i+1)%8].offset == 2'd0)
                : (ent[(i+1)%8].offset == ent[i].offset + 2'd1 && ent[(i+1)%8].num_beats == ent[i].num_beats
                   && ent[(i+1)%8].vc == ent[i].vc));
        end
      end
    end
  end

  always @(*) begin
    if (!init_q && rst_n) begin
      p_err : assert (!err && u_dut.rd_err == '0 && u_dut.wr_err == '0);
      c_rd4 : cover (rd_vld && rd.last && rd.num_beats == 2'd3 && rd.pool && wr_vld);
      c_single_gap : cover (rd_vld && rd.num_beats == 2'd0 && rd.offset == 2'd2 && !rd.last);
      c_iso : cover (wr_vld && wr.status == WRRSP_STATUS_ISOLATE && wr.pool && wr_cnt[0][0] != '0 && phase_q == 2'd0);
    end
  end
  // a 4-beat read response and a write response on every VC, on VC credits only and on pool credits only
  for (genvar v = 0; v < 4; v++) begin : g_cv
    logic vconly_q, poolonly_q;            // the port never got a credit of the other kind (or of another VC)
    always @(posedge clk) begin
      if (!rst_n) begin
        vconly_q   <= 1'b1;
        poolonly_q <= 1'b1;
      end else begin
        if (cr_rd.vld[0] && (cr_rd.pool[0] || cr_rd.vc[0] != 2'(v))) vconly_q <= 1'b0;
        if (cr_wr.vld[0] && (cr_wr.pool[0] || cr_wr.vc[0] != 2'(v))) vconly_q <= 1'b0;
        if ((cr_rd.vld[0] && !cr_rd.pool[0]) || (cr_wr.vld[0] && !cr_wr.pool[0])) poolonly_q <= 1'b0;
      end
    end
    always @(*) begin
      if (!init_q && rst_n && rd_vld && rd.last && rd.num_beats == 2'd3 && rd.vc == 2'(v) && rd.port_id == '0
          && wr_vld && wr.vc == 2'(v)) begin
        c_rd4_vc : cover (vconly_q);
        c_rd4_pool : cover (poolonly_q);
      end
    end
  end
endmodule
