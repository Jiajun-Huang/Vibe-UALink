// Station send side of the Req + OrigData channels towards the accelerator's Completer (CS 2.5 - 2.7).
//
// TDM: every cycle belongs to port `phase`; only that port may issue. Per port:
// - A read-type request leaves when there is a Req credit (VC credit of its VC, else pool).
// - A write / atomic request leaves together with its first OrigData beat (2.7.8) only when its
//   data beats are all buffered here and both channels have credits for the whole transfer; the
//   remaining beats follow in the port's next slots, contiguously, on the credits checked at the
//   start (only this port spends them). Reads may be issued while those beats are going out.
// Requests come straight from the TL; OrigData beats wait in a small buffer so whole writes can be seen.
module upli_out_req
  import ualink_pkg::*;
#(
    parameter int NUM_PORTS = 4,
    parameter int CNT_W     = 8,
    parameter int INIT_HOLD = 4
) (
    input  logic                       clk,
    input  logic                       rst_n,
    input  logic                       beat_en,       // connection up (upli_conn)
    input  logic [1:0]                 phase,
    // from the TLs
    input  logic [NUM_PORTS-1:0]       in_req_valid,
    output logic [NUM_PORTS-1:0]       in_req_ready,
    input  upli_req_t [NUM_PORTS-1:0]  in_req,
    input  logic [NUM_PORTS-1:0]       in_orig_valid,
    output logic [NUM_PORTS-1:0]       in_orig_ready,
    input  upli_origdata_t [NUM_PORTS-1:0] in_orig,
    // to the accelerator
    output logic                       req_vld,
    output upli_req_t                  req,
    output logic                       orig_vld,
    output upli_origdata_t             orig,
    // credit returns from the accelerator
    input  upli_credit_t               cr_req,
    input  upli_credit_t               cr_orig,
    output logic                       err,           // sticky: credit errors
    output logic                       err_ev         // the same, in the cycle of every one
);
  localparam int PW = (NUM_PORTS > 1) ? $clog2(NUM_PORTS) : 1;
  // ------------------------------------------------------------------ credits
  logic [3:0]                 rq_init, od_init, rq_err, od_err, rq_ev, od_ev;
  logic [3:0][CNT_W-1:0]      rq_pool, od_pool;
  logic [3:0][3:0][CNT_W-1:0] rq_vc, od_vc;

  upli_credit_sender #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_cs_req (
      .clk, .rst_n, .cr_vld(cr_req.vld), .cr_pool(cr_req.pool), .cr_vc(cr_req.vc), .cr_num(cr_req.num),
      .cr_init_done(cr_req.init_done),
      .beat_vld(req_vld), .beat_port(req.port_id), .beat_vc(req.vc), .beat_pool(req.pool),
      .init_complete(rq_init), .pool_cnt(rq_pool), .vc_cnt(rq_vc), .err(rq_err), .err_ev(rq_ev)
  );
  upli_credit_sender #(.CNT_W(CNT_W), .INIT_HOLD(INIT_HOLD)) u_cs_orig (
      .clk, .rst_n, .cr_vld(cr_orig.vld), .cr_pool(cr_orig.pool), .cr_vc(cr_orig.vc), .cr_num(cr_orig.num),
      .cr_init_done(cr_orig.init_done),
      .beat_vld(orig_vld), .beat_port(orig.port_id), .beat_vc(orig.vc), .beat_pool(orig.pool),
      .init_complete(od_init), .pool_cnt(od_pool), .vc_cnt(od_vc), .err(od_err), .err_ev(od_ev)
  );

  // ------------------------------------------------------------------ per-port OrigData buffers
  logic [NUM_PORTS-1:0]                  ob_valid, ob_pop;
  upli_origdata_t [NUM_PORTS-1:0]        ob_head;
  logic [NUM_PORTS-1:0][3:0]             ob_cnt;
  for (genvar p = 0; p < NUM_PORTS; p++) begin : g_ob
    /* verilator lint_off PINCONNECTEMPTY */
    ualink_fifo #(.W($bits(upli_origdata_t)), .DEPTH(8)) u_ob (
        .clk, .rst_n,
        .in_valid(in_orig_valid[p]), .in_ready(in_orig_ready[p]), .in_data(in_orig[p]),
        .out_valid(ob_valid[p]), .out_data(ob_head[p]), .out_valid1(), .out_data1(),
        .pop({1'b0, ob_pop[p]}), .count(ob_cnt[p])
    );
    /* verilator lint_on PINCONNECTEMPTY */
  end

  // ------------------------------------------------------------------ issue for port `phase`
  logic [NUM_PORTS-1:0][1:0] rem_q;      // OrigData beats still to send for the write in progress
  logic [NUM_PORTS-1:0][1:0] vc_q;       // ... and VC (the request's)
  logic [1:0]                p;
  logic [PW-1:0]             pi;     // index of the per-port arrays
  logic                      act, is_wr, rq_ok, od_ok, rq_pool_sel, od_pool_sel;
  logic [2:0]                nb;
  upli_req_t                 h;

  assign p   = phase;
  assign pi  = PW'(phase);
  assign act = beat_en && int'(p) < NUM_PORTS && rq_init[p] && od_init[p];

  always_comb begin
    h           = in_req[pi];
    req         = h;
    req.port_id = p;
    orig        = ob_head[pi];
    orig.port_id = p;
    req_vld     = 1'b0;
    orig_vld    = 1'b0;
    in_req_ready = '0;
    ob_pop      = '0;
    is_wr       = req_cmd_data_kind(h.cmd) inside {REQ_DATA_WRITE, REQ_DATA_ATOMIC};
    nb          = is_wr ? {1'b0, h.num_beats} + 3'd1 : 3'd0;
    rq_pool_sel = rq_vc[p][h.vc] == '0;
    rq_ok       = rq_vc[p][h.vc] != '0 || rq_pool[p] != '0;
    od_pool_sel = od_vc[p][h.vc] == '0;
    od_ok       = ({1'b0, od_vc[p][h.vc]} + {1'b0, od_pool[p]}) >= (CNT_W + 1)'(nb);
    req.pool    = rq_pool_sel;
    if (act) begin
      if (rem_q[pi] != 2'd0) begin                   // write in progress: next OrigData beat (VC first, else pool)
        orig_vld  = 1'b1;
        orig.pool = (od_vc[p][vc_q[pi]] == '0);
        orig.vc   = vc_q[pi];
        ob_pop[pi] = 1'b1;
      end
      if (in_req_valid[pi] && rq_ok) begin
        if (!is_wr) begin
          req_vld = 1'b1;
        end else if (rem_q[pi] == 2'd0 && od_ok && ob_cnt[pi] >= {1'b0, nb}) begin
          req_vld   = 1'b1;
          orig_vld  = 1'b1;
          orig.pool = od_pool_sel;
          orig.vc   = h.vc;
          ob_pop[pi] = 1'b1;
        end
        in_req_ready[pi] = req_vld;
      end
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      rem_q <= '0;
      vc_q  <= '0;
    end else if (act) begin
      if (rem_q[pi] != 2'd0) rem_q[pi] <= rem_q[pi] - 2'd1;
      if (req_vld && is_wr) begin
        rem_q[pi] <= 2'(nb - 3'd1);
        vc_q[pi]  <= h.vc;
      end
    end
  end

  assign err_ev = (|rq_ev) || (|od_ev);
  always_ff @(posedge clk) begin
    if (!rst_n) err <= 1'b0;
    else if (|rq_err || |od_err) err <= 1'b1;
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      a_beat_buffered : assert (!orig_vld || ob_valid[pi]);
    end
  end
`endif
endmodule
