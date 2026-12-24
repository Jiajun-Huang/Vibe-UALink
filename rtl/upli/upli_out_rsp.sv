// Station send side of the RdRsp + WrRsp channels towards the accelerator's Originator (CS 2.5 - 2.7).
//
// TDM: only port `phase` may issue in a cycle. Write responses leave one per slot when a credit (VC of
// the response, else pool) is there. Read responses: a multi-beat response (RdRspNumBeats > 0) is a
// contiguous group (2.7.8), so it starts only when all its beats are buffered here and credits for the
// whole group are available; the rest follow in the port's next slots. Single-beat-mode beats
// (NumBeats = 0) go one by one.
module upli_out_rsp
  import ualink_pkg::*;
#(
    parameter int NUM_PORTS = 4,
    parameter int CNT_W     = 8,
    parameter int INIT_HOLD = 4
) (
    input  logic                       clk,
    input  logic                       rst_n,
    input  logic                       beat_en,
    input  logic [1:0]                 phase,
    input  logic [NUM_PORTS-1:0]       in_rd_valid,
    output logic [NUM_PORTS-1:0]       in_rd_ready,
    input  upli_rdrsp_t [NUM_PORTS-1:0] in_rd,
    input  logic [NUM_PORTS-1:0]       in_wr_valid,
    output logic [NUM_PORTS-1:0]       in_wr_ready,
    input  upli_wrrsp_t [NUM_PORTS-1:0] in_wr,
    output logic                       rd_vld,
    output upli_rdrsp_t                rd,
    output logic                       wr_vld,
    output upli_wrrsp_t                wr,
    input  upli_credit_t               cr_rd,
    input  upli_credit_t               cr_wr,
    output logic                       err,           // sticky: credit errors
    output logic                       err_ev         // the same, in the cycle of every one
);
  localparam int PW = (NUM_PORTS > 1) ? $clog2(NUM_PORTS) : 1;
  logic [3:0]                 rd_init, wr_init, rd_err, wr_err, rd_ev, wr_ev;
  logic [3:0][CNT_W-1:0]      rd_pool, wr_pool;
  logic [3:0][3:0][CNT_W-1:0] rd_vcc, wr_vcc;

  upli_credit_sender #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_cs_rd (
      .clk, .rst_n, .cr_vld(cr_rd.vld), .cr_pool(cr_rd.pool), .cr_vc(cr_rd.vc), .cr_num(cr_rd.num),
      .cr_init_done(cr_rd.init_done),
      .beat_vld(rd_vld), .beat_port(rd.port_id), .beat_vc(rd.vc), .beat_pool(rd.pool),
      .init_complete(rd_init), .pool_cnt(rd_pool), .vc_cnt(rd_vcc), .err(rd_err), .err_ev(rd_ev)
  );
  upli_credit_sender #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_cs_wr (
      .clk, .rst_n, .cr_vld(cr_wr.vld), .cr_pool(cr_wr.pool), .cr_vc(cr_wr.vc), .cr_num(cr_wr.num),
      .cr_init_done(cr_wr.init_done),
      .beat_vld(wr_vld), .beat_port(wr.port_id), .beat_vc(wr.vc), .beat_pool(wr.pool),
      .init_complete(wr_init), .pool_cnt(wr_pool), .vc_cnt(wr_vcc), .err(wr_err), .err_ev(wr_ev)
  );

  // read-response beats wait here so whole multi-beat groups can be seen
  logic [NUM_PORTS-1:0]           rb_valid, rb_pop;
  upli_rdrsp_t [NUM_PORTS-1:0]    rb_head;
  logic [NUM_PORTS-1:0][3:0]      rb_cnt;
  for (genvar p = 0; p < NUM_PORTS; p++) begin : g_rb
    /* verilator lint_off PINCONNECTEMPTY */
    ualink_fifo #(.W($bits(upli_rdrsp_t)), .DEPTH(8)) u_rb (
        .clk, .rst_n,
        .in_valid(in_rd_valid[p]), .in_ready(in_rd_ready[p]), .in_data(in_rd[p]),
        .out_valid(rb_valid[p]), .out_data(rb_head[p]), .out_valid1(), .out_data1(),
        .pop({1'b0, rb_pop[p]}), .count(rb_cnt[p])
    );
    /* verilator lint_on PINCONNECTEMPTY */
  end

  logic [NUM_PORTS-1:0][1:0] rem_q;
  logic [1:0]                p;
  logic [PW-1:0]             pi;     // index of the per-port arrays
  logic                      act_rd, act_wr, rd_pool_sel, rd_ok;
  logic [2:0]                g;

  assign p      = phase;
  assign pi     = PW'(phase);
  assign act_rd = beat_en && int'(p) < NUM_PORTS && rd_init[p];
  assign act_wr = beat_en && int'(p) < NUM_PORTS && wr_init[p];

  always_comb begin
    rd          = rb_head[pi];
    rd.port_id  = p;
    wr          = in_wr[pi];
    wr.port_id  = p;
    rd_vld      = 1'b0;
    wr_vld      = 1'b0;
    rb_pop      = '0;
    in_wr_ready = '0;
    g           = {1'b0, rb_head[pi].num_beats} + 3'd1;
    rd_pool_sel = rd_vcc[p][rb_head[pi].vc] == '0;
    rd_ok       = ({1'b0, rd_vcc[p][rb_head[pi].vc]} + {1'b0, rd_pool[p]}) >= (CNT_W + 1)'(g);
    if (act_rd) begin
      if (rem_q[pi] != 2'd0) begin
        rd_vld  = 1'b1;
        rd.pool = rd_pool_sel;
      end else if (rb_valid[pi] && rd_ok && rb_cnt[pi] >= {1'b0, g}) begin
        rd_vld  = 1'b1;
        rd.pool = rd_pool_sel;
      end
      rb_pop[pi] = rd_vld;
    end
    if (act_wr && in_wr_valid[pi]) begin
      if (in_wr[pi].status == WRRSP_STATUS_ISOLATE && in_wr[pi].pool) begin
        wr.pool = 1'b1;
        if (wr_pool[p] != '0) begin
          wr_vld          = 1'b1;
          in_wr_ready[pi] = 1'b1;
        end
      end else begin
        wr.pool = wr_vcc[p][in_wr[pi].vc] == '0;
        if (wr_vcc[p][in_wr[pi].vc] != '0 || wr_pool[p] != '0) begin
          wr_vld          = 1'b1;
          in_wr_ready[pi] = 1'b1;
        end
      end
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      rem_q <= '0;
    end else if (rd_vld) begin
      if (rem_q[pi] != 2'd0) begin
        rem_q[pi] <= rem_q[pi] - 2'd1;
      end else begin
        rem_q[pi] <= 2'(g - 3'd1);
      end
    end
  end

  assign err_ev = (|rd_ev) || (|wr_ev);
  always_ff @(posedge clk) begin
    if (!rst_n) err <= 1'b0;
    else if (|rd_err || |wr_err) err <= 1'b1;
  end
endmodule
