// Formal harness: TL transmit credits (CS 5.8), tl_tx, for every VC.
//
// The control Half-Flit that tl_tx builds is decoded here from the spec's tables, and the credits are counted from
// that decode and the ports, per class (request, response, request data, response data) and key (pool, VC 0..3).
// Free inputs: requests, responses, data, flit_ready, credits granted by the peer and credits freed by the local Rx,
// on any key. Assumed:
//   legal ReqCmd values; no more credits outstanding than the CNT_W-bit counters hold (granted, or freed and owed)
//   the peer does not use Shared Data Buffer mode (SHARED = 0) or uses it (SHARED = 1), constant
//   what leaves a request / response queue is one of the entries that p_ent_* checks at its input (the queues are
//   cut: ualink_mfifo.sby proves that they keep order and contents)
//
// Proven by k-induction:
//   p_spend     every item placed takes its credits from its own VC, or all of them from the pool, as its POOL bit
//               says, and never more than the peer granted: no VC can overspend or use another VC's credits
//   p_vc_first  the pool is only used when the VC's own credits do not cover the item
//   p_return    each class / key is returned at most what the local Rx freed, by at most one FC field per Half-Flit
//               (5.8: only one FC field with a non-zero count per VC or pool)
//   p_no_lost   no credit is lost or made up, on any key
//   p_fair      a freed credit is returned at the latest with the 5th control Half-Flit from then on, on any key and
//               whatever else is sent (2.7.8, 9.5: arbitration for TL sectors is starvation-free; the spec gives no
//               number, FC_WAIT = 4 is the DUT's)
module fv_tl_tx_credit
  import ualink_pkg::*;
#(
    parameter bit SHARED = 1'b0,
    parameter int CNT_W  = 6
) (
    input logic           clk,
    input logic           rst_n,
    input logic           req_valid,
    input upli_req_t      req,
    input logic           orig_valid,
    input upli_origdata_t orig,
    input logic           rdrsp_valid,
    input upli_rdrsp_t    rdrsp,
    input logic           wrrsp_valid,
    input upli_wrrsp_t    wrrsp,
    input tl_fc_add_t     fc_add,
    input tl_cr_ret_t     cr_ret,
    input logic           flit_ready
);
  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);

  logic         req_ready, orig_ready, rdrsp_ready, wrrsp_ready, flit_valid, flit_m0, flit_m1;
  logic [511:0] flit;
  localparam int INIT_C = 4, INIT_D = 8;
  tl_tx #(.REQ_DEPTH(4), .ORIG_DEPTH(4), .RSP_DEPTH(8), .RD_DEPTH(4), .ROW_BITS(1), .CNT_W(CNT_W),
          .INIT_REQ_CMD(INIT_C), .INIT_RSP_CMD(INIT_C), .INIT_REQ_DATA(INIT_D), .INIT_RSP_DATA(INIT_D)) u_dut (
      .peer_shared_data(SHARED), .*);

  // ---------------------------------------------------------------- reference decode of one field (5.9)
  typedef struct packed {
    logic       isreq;
    logic [2:0] nb;      // data beats
    logic       pool;
    logic [1:0] vc;
  } use_t;
  function automatic use_t dec(logic [3:0] ft, logic [127:0] f);
    use_t u;
    u = '0;
    case (ft)
      4'h1: begin                        // Table 5-29: a Write or Atomic is ReqCmd[5] = 1
        u.isreq = 1'b1;
        u.nb    = f[123] ? 3'd1 + {1'b0, f[1:0]} : 3'd0;
        u.vc    = f[117:116];
        u.pool  = f[102];
      end
      4'h3: begin                        // Table 5-31, 5-33: commands 0..2 are Reads; the length implies the beats
        u.isreq = 1'b1;
        u.nb    = f[59:57] < 3'd3 ? 3'd0 : 3'd1 + {1'b0, f[40:39]};
        u.vc    = f[56:55];
        u.pool  = f[41];
      end
      4'h2: begin                        // Table 5-30
        u.nb   = f[37] ? 3'd1 + {1'b0, f[45:44]} : 3'd0;
        u.vc   = f[59:58];
        u.pool = f[46];
      end
      default: begin                     // Tables 5-34, 5-35: one beat; 5-37, 5-38: write, or all beats of a read
        u.nb   = (ft == 4'h4 || ft == 4'h6) ? 3'd1 : f[1] ? 3'd1 + {1'b0, f[3:2]} : 3'd0;
        u.vc   = f[27:26];
        u.pool = f[14];
      end
    endcase
    return u;
  endfunction

  // the fields of the control Half-Flit, per first sector
  logic [7:0]      iv, nop;
  logic [7:0][3:0] ft;
  use_t [7:0]      it;
  logic            layout_ok;
  always_comb begin
    int nxt, n;
    logic [383:0] x;
    logic [31:0]  w;
    x   = {128'b0, u_dut.ctrl};
    iv  = '0;
    nop = '0;
    ft  = '0;
    it  = '0;
    w   = '0;
    n   = 1;
    layout_ok = 1'b1;
    nxt = 7;
    for (int s = 7; s >= 0; s--) begin
      if (s == nxt) begin
        w = u_dut.ctrl[32*s +: 32];
        n = w[31:28] == 4'h1 ? 4 : (w[31:28] == 4'h2 || w[31:28] == 4'h3) ? 2 : 1;
        if (w[31] || (s + 1) % n != 0) begin
          layout_ok = 1'b0;
          n = 1;
        end else begin
          ft[s+1-n]  = w[31:28];
          iv[s+1-n]  = w[31:28] != 4'h0;
          nop[s+1-n] = w[31:28] == 4'h0;
        end
        nxt = s - n;
      end
    end
    for (int q = 0; q < 8; q++) if (iv[q]) it[q] = dec(ft[q], x[32*q +: 128]);
  end

  // ---------------------------------------------------------------- queue entries: the lemma that replaces the queues
  function automatic logic ok_req(logic [127:0] unc, logic [63:0] cmp, logic cmp_ok, logic [1:0] vc, logic [2:0] nb);
    use_t a, b;
    a = dec(unc[127:124], unc);
    b = dec(cmp[63:60], {64'b0, cmp});
    return unc[127:124] == 4'h1 && a.vc == vc && a.nb == nb && !a.pool
           && (!cmp_ok || (cmp[63:60] == 4'h3 && b.vc == vc && b.nb == nb && !b.pool));
  endfunction
  function automatic logic ok_rsp(logic [63:0] unc, logic [31:0] cmp, logic cmp_ok, logic [1:0] vc, logic [2:0] nb,
                                  logic rd);
    use_t a, b;
    a = dec(unc[63:60], {64'b0, unc});
    b = dec(cmp[31:28], {96'b0, cmp});
    return unc[63:60] == 4'h2 && a.vc == vc && a.nb == nb && !a.pool && rd == (nb != 3'd0)
           && (!cmp_ok || (cmp[31:30] == 2'b01 && b.vc == vc && b.nb == nb && !b.pool));
  endfunction
  function automatic logic legal_cmd(logic [5:0] c);
    return c == 6'h03 || c == 6'h04 || c == 6'h05 || c[5:3] == 3'b001 || c[5:2] == 4'b1000 || c == 6'h26
           || c == 6'h27 || c == 6'h28 || c == 6'h29 || c == 6'h2a || c[5:2] == 4'b1011 || c == 6'h30 || c == 6'h32
           || c == 6'h33 || c[5:2] == 4'b1111;
  endfunction
  // the entries as tl_tx lays them out (txq_req_t with ROW_BITS = 1, txq_rsp_t)
  typedef struct packed {
    logic [127:0] unc;
    logic [63:0]  cmp;
    logic         cmp_cmd, cmp_ok;
    logic [36:0]  hi;
    logic         row;
    logic [2:0]   nbeats;
    logic         be;
    logic [1:0]   chunk0;
    logic [1:0]   vc;
    logic [63:0]  atag;
  } ent_req_t;
  typedef struct packed {
    logic [63:0]  unc;
    logic [31:0]  cmp;
    logic         cmp_ok, is_rd;
    logic [2:0]   nbeats;
    logic [1:0]   vc;
    logic [63:0]  atag;
  } ent_rsp_t;
  ent_req_t       q_in;
  ent_req_t [3:0] q_w;
  ent_rsp_t [1:0] p_in;
  ent_rsp_t [7:0] p_w;
  assign q_in = u_dut.u_reqq.in_data;
  assign q_w  = u_dut.reqw;
  assign p_in = u_dut.u_rspq.in_data;
  assign p_w  = u_dut.rspw;
  always @(*) if (req_valid) assume (legal_cmd(req.cmd));
  always @(*) begin
    if (!init_q && rst_n) begin
      p_ent_req : assert (!u_dut.u_reqq.in_valid[0] || (ok_req(q_in.unc, q_in.cmp, q_in.cmp_ok, q_in.vc, q_in.nbeats)
                          && q_in.vc == req.vc));
      p_ent_rd : assert (!u_dut.u_rspq.in_valid[0] || (ok_rsp(p_in[0].unc, p_in[0].cmp, p_in[0].cmp_ok, p_in[0].vc,
                         p_in[0].nbeats, p_in[0].is_rd) && p_in[0].vc == rdrsp.vc));
      p_ent_wr : assert (!u_dut.u_rspq.in_valid[1] || (ok_rsp(p_in[1].unc, p_in[1].cmp, p_in[1].cmp_ok, p_in[1].vc,
                         p_in[1].nbeats, p_in[1].is_rd) && p_in[1].vc == wrrsp.vc));
    end
  end
  for (genvar i = 0; i < 4; i++) begin : g_qw
    always @(*) if (3'(i) < u_dut.req_cnt)
      assume (ok_req(q_w[i].unc, q_w[i].cmp, q_w[i].cmp_ok, q_w[i].vc, q_w[i].nbeats));
  end
  for (genvar i = 0; i < 8; i++) begin : g_pw
    always @(*) if (4'(i) < u_dut.rsp_cnt)
      assume (ok_rsp(p_w[i].unc, p_w[i].cmp, p_w[i].cmp_ok, p_w[i].vc, p_w[i].nbeats, p_w[i].is_rd));
  end

  // ---------------------------------------------------------------- credits by class and key, from the decode
  typedef logic [7:0] n_t;
  // granted by the peer and not used; freed by the local Rx and not returned (CR_* order: req, rsp, req data, rsp data)
  n_t [3:0][4:0] held, owed;
  n_t [3:0][4:0]        use_c;           // taken by the items of this Half-Flit
  n_t [3:0][4:0]        ret_c;           // returned by its FC fields
  logic [3:0][4:0][3:0] ret_f;           // FC fields with a count for the key
  logic                 vc_first;
  always_comb begin
    logic [7:0] cr;
    int c, k;
    n_t [3:0][4:0] left;                 // the peer's credits, item by item: requests, then responses
    use_c    = '0;
    ret_c    = '0;
    ret_f    = '0;
    vc_first = 1'b1;
    cr       = '0;
    left     = held;
    for (int o = 0; o < 2; o++) begin
      for (int q = 0; q < 8; q++) begin
        if (iv[q] && it[q].isreq == (o == 0)) begin
          c = o;
          k = it[q].pool ? 0 : 1 + int'(it[q].vc);
          use_c[c][k]   = use_c[c][k] + 8'd1;
          use_c[2+c][k] = use_c[2+c][k] + 8'(it[q].nb);
        end
      end
    end
    for (int q = 0; q < 8; q++) begin
      if (nop[q]) begin                  // Table 5-40: per class {type, VC, count}; type 0: pool
        for (int e = 0; e < 4; e++) begin
          case (e)
            0:       cr = {u_dut.ctrl[32*q+25 +: 3], 2'b0, u_dut.ctrl[32*q+22 +: 3]};
            1:       cr = {u_dut.ctrl[32*q+19 +: 3], 2'b0, u_dut.ctrl[32*q+16 +: 3]};
            2:       cr = u_dut.ctrl[32*q+8 +: 8];
            default: cr = u_dut.ctrl[32*q +: 8];
          endcase
          k = cr[7] ? 1 + int'(cr[6:5]) : 0;
          if (cr[4:0] != '0) begin
            ret_c[e][k] = ret_c[e][k] + 8'(cr[4:0]);
            ret_f[e][k] = ret_f[e][k] + 4'd1;
          end
        end
      end
    end
    // requests are placed in ascending sectors; one on the pool found its VC short
    for (int q = 0; q < 8; q++) begin
      if (iv[q] && it[q].isreq) begin
        k = 1 + int'(it[q].vc);
        if (it[q].pool) begin
          if (left[0][k] != '0 && left[2][k] >= 8'(it[q].nb)) vc_first = 1'b0;
        end else begin
          left[0][k] = left[0][k] - 8'd1;
          left[2][k] = left[2][k] - 8'(it[q].nb);
        end
      end
    end
  end

  logic          sent;                   // the control Half-Flit leaves
  assign sent = u_dut.decide_ctrl;
  for (genvar c = 0; c < 4; c++) begin : g_c
    for (genvar k = 0; k < 5; k++) begin : g_k
      localparam int INIT = k != 0 ? 0 : (c < 2 ? INIT_C : INIT_D);
      n_t sh_use;                        // shared: the two data pools are one (5.8)
      assign sh_use = SHARED && c >= 2 && k == 0
                      ? n_t'(u_dut.cr_use[c][k]) : use_c[c][k];
      always @(posedge clk) begin
        if (!rst_n) begin
          held[c][k] <= '0;
          owed[c][k] <= 8'(INIT);
        end else begin
          held[c][k] <= held[c][k] + 8'(fc_add[c][k]) - (sent ? sh_use : 8'd0);
          owed[c][k] <= owed[c][k] + 8'(cr_ret[c][k]) - (sent ? ret_c[c][k] : 8'd0);
        end
      end
      always @(*) begin
        if (rst_n) begin
          assume (9'(held[c][k]) + 9'(fc_add[c][k]) < 9'(1 << CNT_W));
          assume (9'(owed[c][k]) + 9'(cr_ret[c][k]) < 9'(1 << CNT_W));
        end
        if (!init_q && rst_n) begin
          h_held : assert (n_t'(u_dut.cr_q[c][k]) == held[c][k] && held[c][k] < 8'(1 << CNT_W));
          p_no_lost : assert (n_t'(u_dut.ret_q[c][k]) == owed[c][k] && owed[c][k] < 8'(1 << CNT_W));
          p_return : assert (ret_c[c][k] <= owed[c][k] && ret_f[c][k] <= 4'd1);
          if (!(SHARED && c >= 2 && k == 0)) p_spend : assert (use_c[c][k] <= held[c][k]);
        end
      end
      // control Half-Flits that left while this key had credits owed, and returned none of them
      logic [2:0] wait_q;
      always @(posedge clk) begin
        if (!rst_n || owed[c][k] == '0) wait_q <= '0;
        else if (sent && ret_c[c][k] != '0) wait_q <= '0;
        else if (sent && wait_q != 3'd7) wait_q <= wait_q + 3'd1;
      end
      always @(*) begin
        if (!init_q && rst_n) begin
          p_fair : assert (wait_q <= 3'd4);
          h_age : assert (4'(wait_q) <= u_dut.fc_age_q && u_dut.fc_age_q <= 4'd4);
        end
      end
    end
  end
  always @(*) begin
    if (!init_q && rst_n) begin
      p_layout : assert (layout_ok);
      p_vc_first : assert (vc_first);
      if (SHARED) begin                  // the two data pools are one: what the items take, and its limit
        p_spend_sh : assert (n_t'(u_dut.cr_use[2][0]) + n_t'(u_dut.cr_use[3][0]) == use_c[2][0] + use_c[3][0]);
        p_limit_sh : assert (n_t'(u_dut.cr_use[2][0]) <= held[2][0] && n_t'(u_dut.cr_use[3][0]) <= held[3][0]);
      end
    end
  end

  // every VC sends on its own credits, and on the pool; every VC's credits go back
  for (genvar v = 0; v < 4; v++) begin : g_cov
    always @(*) begin
      if (!init_q && rst_n && sent) begin
        c_vc : cover (use_c[0][v+1] != '0 && use_c[2][v+1] != '0 && use_c[1][v+1] != '0);
        c_pool : cover (iv[0] && it[0].isreq && it[0].pool && it[0].vc == 2'(v));
        c_ret : cover (ret_c[0][v+1] != '0 && ret_c[3][v+1] != '0);
      end
    end
  end
endmodule
