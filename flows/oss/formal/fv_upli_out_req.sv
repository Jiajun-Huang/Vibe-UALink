// Formal harness: station send side of Req + OrigData (spec 2.5, 2.6, 2.7.8), upli_out_req.
//
// upli_credit.sby assumes a sender that only issues with a credit; this proves that upli_out_req is one.
// upli_credit_chk and upli_tdm (both proven on their own) watch the wires, as in simulation.
//
// Free inputs: reset, connection, requests, OrigData beats and credit returns. Assumed of the environment:
//   the peer's credit returns follow 2.6 / 4.3 and never exceed CNT_W bits
//   each port's OrigData input is a stream of whole transfers: offsets 0, 1, .., Last on the final beat
//   a request at the output belongs to the transfer at the output (the TL delivers both in the same order)
//   no reserved ReqCmd (Table 2-3); then a Write or Atomic is exactly ReqCmd[5] = 1
// data[1:0] carries the transfer's beat count - 1 and data[5:2] a beat number; the DUT never looks at data.
//
// Proven by k-induction, per port:
//   2.6    beats only when connected, after the initial credit release, each with a credit (upli_credit_chk)
//   2.5    every beat's PortID is the TDM phase, Req and OrigData on the same one (upli_tdm)
//   2.7.8  a Write / Atomic leaves in the same cycle as its first OrigData beat, holding all its credits
//          its beats fill the port's next slots without a gap, offsets ascending, Last only on the final one
//          no other Write / Atomic starts before that; Reads may
//   no beat or request is lost, duplicated, reordered or changed (except PortID, VC of data, Pool)
//   progress: a slot with an issuable request is used for it
//   2.6    a pool credit is only spent on a VC that has no credit of its own, so a VC with its own credits
//          depends on no other VC once its beat is at the head (each port is one in-order stream)
// VCs and credit returns are free: this holds for every VC, and for every mix of pool and VC credits up to
// 2**CNT_W - 1 per port and class, also VCs that never get a credit.
module fv_upli_out_req
  import ualink_pkg::*;
#(
    parameter int NUM_PORTS = 4,
    parameter int CNT_W     = 4,
    parameter int INIT_HOLD = 2
) (
    input logic                           clk,
    input logic                           rst_n,
    input logic                           cr_conn_in,
    input logic                           beat_conn_in,
    input logic [NUM_PORTS-1:0]           in_req_valid,
    input upli_req_t [NUM_PORTS-1:0]      in_req,
    input logic [NUM_PORTS-1:0]           in_orig_valid,
    input upli_origdata_t [NUM_PORTS-1:0] in_orig,
    input upli_credit_t                   cr_req,
    input upli_credit_t                   cr_orig
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);

  // connection (sticky; beats need both halves) and the station's TDM phase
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
  logic [NUM_PORTS-1:0] in_req_ready, in_orig_ready;
  logic                 req_vld, orig_vld, err;
  upli_req_t            req;
  upli_origdata_t       orig;
  upli_out_req #(.NUM_PORTS(NUM_PORTS), .CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_dut (
      .clk, .rst_n, .beat_en(beat_en_q), .phase(phase_q),
      .in_req_valid, .in_req_ready, .in_req, .in_orig_valid, .in_orig_ready, .in_orig,
      .req_vld, .req, .orig_vld, .orig, .cr_req, .cr_orig, .err);

  logic [3:0][4:0][CNT_W-1:0] rq_cnt, od_cnt;     // credits held, counted from the wires
  logic [3:0][7:0]            rq_hold, od_hold;   // CreditInitDone cycles seen
  upli_credit_chk #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_chk_req (
      .clk, .rst_n, .credit_en(cr_en_q), .beat_en(beat_en_q),
      .cr_vld(cr_req.vld), .cr_pool(cr_req.pool), .cr_vc(cr_req.vc), .cr_num(cr_req.num),
      .cr_init_done(cr_req.init_done),
      .beat_vld(req_vld), .beat_port(req.port_id), .beat_vc(req.vc), .beat_pool(req.pool),
      .shadow_cnt(rq_cnt), .shadow_hold(rq_hold));
  upli_credit_chk #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_chk_orig (
      .clk, .rst_n, .credit_en(cr_en_q), .beat_en(beat_en_q),
      .cr_vld(cr_orig.vld), .cr_pool(cr_orig.pool), .cr_vc(cr_orig.vc), .cr_num(cr_orig.num),
      .cr_init_done(cr_orig.init_done),
      .beat_vld(orig_vld), .beat_port(orig.port_id), .beat_vc(orig.vc), .beat_pool(orig.pool),
      .shadow_cnt(od_cnt), .shadow_hold(od_hold));
  logic       tdm_locked, tdm_err;
  logic [1:0] tdm_phase;
  upli_tdm u_tdm (.clk, .rst_n, .port_mask(PMASK), .lock_vld(req_vld), .lock_port(req.port_id),
                  .chk_vld(orig_vld), .chk_port(orig.port_id), .locked(tdm_locked), .phase(tdm_phase), .err(tdm_err));

  // ---------------------------------------------------------------- the peer returns credits legally
  logic [3:0] rq_done_q, od_done_q;
  always @(posedge clk) begin
    rq_done_q <= rst_n ? cr_req.init_done : 4'b0;
    od_done_q <= rst_n ? cr_orig.init_done : 4'b0;
  end
  always @(*) begin
    if (!cr_en_q) assume (cr_req.vld == '0 && cr_req.init_done == '0 && cr_orig.vld == '0 && cr_orig.init_done == '0);
    if (!init_q) begin
      assume ((rq_done_q & ~cr_req.init_done) == '0 && (od_done_q & ~cr_orig.init_done) == '0);
      assume ((~rq_done_q & cr_req.init_done & cr_req.vld) == '0);
      assume ((~od_done_q & cr_orig.init_done & cr_orig.vld) == '0);
    end
  end

  logic req_wr;                        // Write or Atomic, from the ReqCmd encoding
  logic wr_go;
  logic [2:0] nb;
  assign req_wr = req.cmd[5];
  assign wr_go  = req_vld && req_wr;
  assign nb     = {1'b0, req.num_beats} + 3'd1;
  always @(*) if (wr_go) assume (orig.data[1:0] == req.num_beats);

  // ---------------------------------------------------------------- per port
  for (genvar p = 0; p < 4; p++) begin : g_cr
    for (genvar c = 0; c < 5; c++) begin : g_c
      always @(*) begin
        if (cr_req.vld[p] && (c == 4 ? cr_req.pool[p] : (!cr_req.pool[p] && cr_req.vc[p] == 2'(c))))
          assume (8'(rq_cnt[p][c]) + 8'(cr_req.num[p]) + 8'd1 < 8'(1 << CNT_W));
        if (cr_orig.vld[p] && (c == 4 ? cr_orig.pool[p] : (!cr_orig.pool[p] && cr_orig.vc[p] == 2'(c))))
          assume (8'(od_cnt[p][c]) + 8'(cr_orig.num[p]) + 8'd1 < 8'(1 << CNT_W));
        if (!init_q && rst_n) begin
          h_rq_cnt : assert (rq_cnt[p][c] == (c == 4 ? u_dut.rq_pool[p] : u_dut.rq_vc[p][c % 4]));
          h_od_cnt : assert (od_cnt[p][c] == (c == 4 ? u_dut.od_pool[p] : u_dut.od_vc[p][c % 4]));
        end
      end
    end
    always @(*) begin
      if (!init_q && rst_n) begin
        h_rq_init : assert (u_dut.rq_init[p] == (rq_hold[p] >= 8'(INIT_HOLD)));
        h_od_init : assert (u_dut.od_init[p] == (od_hold[p] >= 8'(INIT_HOLD)));
        h_en : assert (cr_en_q || !(beat_en_q || rq_done_q[p] || od_done_q[p] || rq_hold[p] != 0 || od_hold[p] != 0));
        h_done : assert ((rq_hold[p] == 0 || rq_done_q[p]) && (od_hold[p] == 0 || od_done_q[p]));
      end
    end
  end

  for (genvar p = 0; p < NUM_PORTS; p++) begin : g_p
    logic slot;
    assign slot = phase_q == 2'(p);

    always @(*) if (in_req_valid[p]) assume (req_cmd_data_kind(in_req[p].cmd) != REQ_DATA_RSVD);

    // input stream: whole transfers with numbered beats
    logic [1:0] i_pos_q, i_nb_q;
    logic [3:0] i_seq_q;
    logic       push;
    assign push = in_orig_valid[p] && in_orig_ready[p];
    always @(*) begin
      if (in_orig_valid[p]) begin
        assume (in_orig[p].offset == i_pos_q);
        assume (i_pos_q == 2'd0 || in_orig[p].data[1:0] == i_nb_q);
        assume (in_orig[p].last == (i_pos_q == in_orig[p].data[1:0]));
        assume (in_orig[p].data[5:2] == i_seq_q);
      end
    end
    // output: beats left of the write in progress, its next offset and VC, next beat number, beats buffered
    logic [2:0] left_q;
    logic [1:0] off_q, vc_q;
    logic [3:0] o_seq_q, occ_q;
    logic       o_go, o_start;
    assign o_go    = orig_vld && slot;
    assign o_start = wr_go && slot;
    always @(posedge clk) begin
      if (!rst_n) begin
        i_pos_q <= '0;
        i_nb_q  <= '0;
        i_seq_q <= '0;
        left_q  <= '0;
        off_q   <= '0;
        vc_q    <= '0;
        o_seq_q <= '0;
        occ_q   <= '0;
      end else begin
        if (push) begin
          i_pos_q <= in_orig[p].last ? 2'd0 : i_pos_q + 2'd1;
          i_nb_q  <= in_orig[p].data[1:0];
          i_seq_q <= i_seq_q + 4'd1;
        end
        if (o_start) begin
          left_q <= nb - 3'd1;
          off_q  <= 2'd1;
          vc_q   <= req.vc;
        end else if (o_go && left_q != 3'd0) begin
          left_q <= left_q - 3'd1;
          off_q  <= off_q + 2'd1;
        end
        if (o_go) o_seq_q <= o_seq_q + 4'd1;
        occ_q <= occ_q + 4'(push) - 4'(o_go);
      end
    end

    logic rq_cr, od_cr;                // credits for the request at the input
    assign rq_cr = rq_cnt[p][{1'b0, in_req[p].vc}] != '0 || rq_cnt[p][4] != '0;
    assign od_cr = 8'(od_cnt[p][{1'b0, in_req[p].vc}]) + 8'(od_cnt[p][4]) >= 8'(in_req[p].num_beats) + 8'd1;

    always @(*) begin
      if (!init_q && rst_n) begin
        if (slot) begin
          // 2.7.8: same cycle, all credits in hand, not during another Write / Atomic
          p_wr_first : assert (!wr_go || (orig_vld && left_q == 3'd0 && orig.offset == 2'd0));
          p_wr_credits : assert (!wr_go || (8'(od_cnt[p][{1'b0, req.vc}]) + 8'(od_cnt[p][4]) >= 8'(nb)));
          // 2.7.8: contiguous, ascending, Last on the final beat; no data without its request
          p_contig : assert (left_q == 3'd0 || (orig_vld && orig.offset == off_q));
          p_orig_owned : assert (!orig_vld || left_q != 3'd0 || wr_go);
          p_last : assert (!orig_vld || orig.last == (left_q != 3'd0 ? left_q == 3'd1 : nb == 3'd1));
          p_orig_vc : assert (!orig_vld || orig.vc == (left_q != 3'd0 ? vc_q : req.vc));
          // nothing lost, duplicated, reordered or changed
          p_seq : assert (!orig_vld || (occ_q != 4'd0 && orig.data[5:2] == o_seq_q));
          p_port : assert ((!req_vld || req.port_id == 2'(p)) && (!orig_vld || orig.port_id == 2'(p)));
          p_req_same : assert (!req_vld || (in_req_valid[p] && {req.asi, req.auth_tag, req.src_phys_acc_id,
              req.dst_phys_acc_id, req.tag, req.num_beats, req.addr, req.cmd, req.len, req.attr, req.meta_data, req.vc}
              == {in_req[p].asi, in_req[p].auth_tag, in_req[p].src_phys_acc_id, in_req[p].dst_phys_acc_id,
                  in_req[p].tag, in_req[p].num_beats, in_req[p].addr, in_req[p].cmd, in_req[p].len, in_req[p].attr,
                  in_req[p].meta_data, in_req[p].vc}));
          // progress: a Read is not held up by a write in progress, a write not longer than needed
          p_progress : assert (!(beat_en_q && rq_hold[p] >= 8'(INIT_HOLD) && od_hold[p] >= 8'(INIT_HOLD)
              && in_req_valid[p] && rq_cr && (!in_req[p].cmd[5]
              || (left_q == 3'd0 && od_cr && occ_q > {2'b0, in_req[p].num_beats}))) || req_vld);
        end
        p_pool_last : assert ((!req_vld || !slot || !req.pool || rq_cnt[p][{1'b0, req.vc}] == '0)
                              && (!orig_vld || !slot || !orig.pool || od_cnt[p][{1'b0, orig.vc}] == '0));
        p_req_pop : assert (in_req_ready[p] == (slot && req_vld));

        // helper invariants: the DUT's bookkeeping and buffer contents
        h_rem : assert ({1'b0, u_dut.rem_q[p]} == left_q && (left_q == 3'd0 || u_dut.vc_q[p] == vc_q));
        h_left : assert (4'(left_q) <= occ_q && left_q <= 3'd3 && (left_q == 3'd0 || (beat_en_q
            && rq_hold[p] >= 8'(INIT_HOLD) && od_hold[p] >= 8'(INIT_HOLD))));
        h_left_cr : assert (8'(od_cnt[p][{1'b0, vc_q}]) + 8'(od_cnt[p][4]) >= 8'(left_q));
        h_occ : assert (u_dut.ob_cnt[p] == occ_q && occ_q <= 4'd8 && 4'(i_seq_q - o_seq_q) == occ_q);
        h_ptr : assert (u_dut.g_ob[p].u_ob.wr_q == u_dut.g_ob[p].u_ob.rd_q + occ_q[2:0]);
        h_ipos : assert (i_pos_q == 2'd0 || i_pos_q <= i_nb_q);
        h_empty : assert (occ_q != 4'd0 || i_pos_q == 2'd0);
      end
    end
    upli_origdata_t [7:0] ent;         // buffered beats, oldest first
    for (genvar i = 0; i < 8; i++) begin : g_e
      assign ent[i] = u_dut.g_ob[p].u_ob.mem_q[u_dut.g_ob[p].u_ob.rd_q + 3'(unsigned'(i))];
      always @(*) begin
        if (!init_q && rst_n && 4'(i) < occ_q) begin
          h_ent : assert (ent[i].data[5:2] == o_seq_q + 4'(i) && ent[i].last == (ent[i].offset == ent[i].data[1:0])
                          && ent[i].offset <= ent[i].data[1:0]);
          if (i == 0)
            h_first : assert (left_q == 3'd0 ? ent[i].offset == 2'd0
                              : (ent[i].offset == off_q && {1'b0, ent[i].data[1:0]} - {1'b0, off_q} + 3'd1 == left_q));
          if (4'(i) + 4'd1 == occ_q)
            h_tail : assert (ent[i].last ? i_pos_q == 2'd0
                             : (i_pos_q == ent[i].offset + 2'd1 && i_nb_q == ent[i].data[1:0]));
          else
            h_link : assert (ent[i].last ? ent[(i+1)%8].offset == 2'd0
                             : (ent[(i+1)%8].offset == ent[i].offset + 2'd1
                                && ent[(i+1)%8].data[1:0] == ent[i].data[1:0]));
        end
      end
    end
  end

  always @(*) begin
    if (!init_q && rst_n) begin
      p_err : assert (!err && u_dut.rq_err == '0 && u_dut.od_err == '0);
      p_tdm : assert (!tdm_err);
      h_tdm : assert (!u_tdm.locked_q || u_tdm.phase_q == phase_q);
      // a 4-beat write completes on mixed VC and pool credits; a read overtakes data beats
      c_wr4 : cover (orig_vld && orig.last && orig.offset == 2'd3 && orig.pool);
      c_rd_on_wr : cover (req_vld && !req_wr && orig_vld);
      c_back2back : cover (wr_go && g_p[NUM_PORTS-1].o_seq_q == 4'd2 && phase_q == PMASK);
    end
  end
  // a whole 4-beat write on every VC, on VC credits only and on pool credits only
  for (genvar v = 0; v < 4; v++) begin : g_cv
    logic vconly_q, poolonly_q;            // the port never got a credit of the other kind (or of another VC)
    always @(posedge clk) begin
      if (!rst_n) begin
        vconly_q   <= 1'b1;
        poolonly_q <= 1'b1;
      end else begin
        if (cr_req.vld[0] && (cr_req.pool[0] || cr_req.vc[0] != 2'(v))) vconly_q <= 1'b0;
        if (cr_orig.vld[0] && (cr_orig.pool[0] || cr_orig.vc[0] != 2'(v))) vconly_q <= 1'b0;
        if ((cr_req.vld[0] && !cr_req.pool[0]) || (cr_orig.vld[0] && !cr_orig.pool[0])) poolonly_q <= 1'b0;
      end
    end
    always @(*) begin
      if (!init_q && rst_n && orig_vld && orig.last && orig.offset == 2'd3 && orig.vc == 2'(v) && orig.port_id == '0) begin
        c_wr4_vc : cover (vconly_q);
        c_wr4_pool : cover (poolonly_q);
      end
    end
  end
  for (genvar p = 0; p < NUM_PORTS; p++) begin : g_lk
    always @(*) if (!init_q && rst_n) h_tdm_lock : assert (u_tdm.locked_q || g_p[p].left_q == '0);
  end
endmodule
