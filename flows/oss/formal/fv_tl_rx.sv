// Formal harness: TL receive, flits to UPLI beats (CS 5.1, 5.5, 5.8, 5.9), tl_rx.
//
// Free inputs: flits and the ready signals. The harness decodes every flit itself, from the spec's tables, and
// follows one freely chosen request or response (the watched item) and one of its data beats to the outputs.
// Assumed of the link partner (a legal TL transmitter):
//   Control Half-Flits hold well-formed fields (Table 5-2) with legal ReqCmd / RspTypeInfo values; no Data-Poisoned
//   message in a control slot, a poisoned beat has both halves poisoned, byte enables are never poisoned (5.1.2)
//   never more items or data beats outstanding than the queues hold: the credits granted at reset (5.8)
//   a compressed request uses a loaded address cache entry (5.5); one FC field per class and VC or pool (5.8)
//   the source rate limit: 4 requests and 8 responses outstanding, one of each retired per flit (5.7)
//   AUTH: at most four items, none next to a swapped data Half-Flit; unused AuthTags are zero (5.1.1)
//
// Proven by k-induction. Requests, responses and data beats are numbered in the order of 5.1.1 (sector order, flit
// after flit); the watched item is any of them, so these hold for all:
//   p_req, p_wrrsp, p_rdrsp   item n leaves as the n-th one, with the fields of Tables 5-29 to 5-39 (address of a
//                             compressed request from the Rx address cache, 5.5); AUTH: with its own AuthTag
//   p_orig       a write's beats leave as beats m .. m+NumBeats of OrigData, m = the beats of all earlier writes:
//                offsets 0, 1, .., Last on the final one, its VC: the streams upli_out_req.sby assumes
//   p_rdrsp      a read response's beats likewise: the streams upli_out_rsp.sby assumes
//   p_data       every beat carries its own two Half-Flits, and byte enables from the request's last Half-Flit
//                aligned to the 256-byte block (5.1.1); poisoned beats are marked (5.3)
//   p_none       nothing leaves that was not received
//   p_cr_*       5.8: each header and beat taken returns one credit, of its class, with the item's Pool / VC
//   p_fc, p_msg  credits granted and messages are passed on
//   p_err, p_poison   legal traffic raises no error (which would stop the receiver), in particular no overflow
module fv_tl_rx
  import ualink_pkg::*;
#(
    parameter bit AUTH         = 1'b0,
    parameter bit CACHE_BY_SRC = 1'b0
) (
    input logic         clk,
    input logic         rst_n,
    input logic         flit_valid,
    input logic [511:0] flit,
    input logic         flit_m0,
    input logic         flit_m1,
    input logic         req_ready,
    input logic         orig_ready,
    input logic         rdrsp_ready,
    input logic         wrrsp_ready,
    input logic         pick,            // watch the item in sector pick_s, its data beat pick_b
    input logic [2:0]   pick_s,
    input logic [1:0]   pick_b
);
  localparam int REQ_Q = 4, RSP_Q = 4, REQ_DATA = 8, RSP_DATA = 4;
  localparam int N = 7;                  // sequence numbers, modulo 2**N; compare differences only as num_t
  typedef logic [N-1:0] num_t;

  logic init_q = 1'b1;
  always @(posedge clk) init_q <= 1'b0;
  always @(*) if (init_q) assume (!rst_n);

  // free constants: registers that keep their unconstrained initial value
  logic       cc_row;                    // one Rx address cache entry
  logic [1:0] cc_way;
  logic [1:0] fc_c;                      // one credit class and key
  logic [2:0] fc_k;
  always @(posedge clk) {cc_row, cc_way, fc_c, fc_k} <= {cc_row, cc_way, fc_c, fc_k};

  logic           flit_ready, req_valid, orig_valid, rdrsp_valid, wrrsp_valid, peer_init_done, peer_shared_data;
  upli_req_t      req;
  upli_origdata_t orig;
  upli_rdrsp_t    rdrsp;
  upli_wrrsp_t    wrrsp;
  logic [1:0]        msg_valid;
  logic [1:0][255:0] msg_hf;
  tl_fc_add_t     fc_add;
  tl_cr_ret_t     cr_ret;
  logic [9:0]     err;
  tl_rx #(.ROW_BITS(1), .REQ_Q(REQ_Q), .RSP_Q(RSP_Q), .REQ_DATA(REQ_DATA), .RSP_DATA(RSP_DATA), .AUTH(AUTH),
          .CACHE_BY_SRC(CACHE_BY_SRC)) u_dut (.*);

  // ---------------------------------------------------------------- the flit, one cycle later as in the DUT
  logic         v, m0, m1;
  logic [255:0] lo, up;
  always @(posedge clk) begin
    v <= rst_n && flit_valid;
    if (flit_valid) {up, lo, m1, m0} <= {flit, flit_m1, flit_m0};
  end

  // ---------------------------------------------------------------- reference decode (5.9)
  typedef struct packed {
    logic        isreq;
    logic        data;                   // has data beats
    logic        be;                     // ... and byte enables
    logic [2:0]  nb;                     // data beats
    logic        pool;
    logic [1:0]  vc;
    upli_req_t   r;                      // request
    logic        rd;                     // response: read (else write), and its fields
    logic [10:0] tag;
    logic [9:0]  src;
    logic [9:0]  dst;
    logic [3:0]  status;
    logic [1:0]  typ;
    logic [1:0]  len;
    logic [1:0]  offset;
    logic        last;
    logic [63:0] atag;
  } item_t;

  function automatic logic legal_cmd(logic [5:0] c);
    return c == 6'h03 || c == 6'h04 || c == 6'h05 || c[5:3] == 3'b001 || c[5:2] == 4'b1000 || c == 6'h26
           || c == 6'h27 || c == 6'h28 || c == 6'h29 || c == 6'h2a || c[5:2] == 4'b1011 || c == 6'h30 || c == 6'h32
           || c == 6'h33 || c[5:2] == 4'b1111;
  endfunction
  // 5.1.1: Writes, Atomics and the Vendor Defined Commands with data append a byte-enable Half-Flit
  function automatic logic with_be(logic [5:0] c);
    return c == 6'h28 || c == 6'h26 || c[5:4] == 2'b11 || c[5:2] == 4'b1011;
  endfunction
  function automatic logic [5:0] full_cmd(logic [2:0] c);      // Table 5-33
    case (c)
      3'b000:  return 6'h03;
      3'b001:  return 6'h04;
      3'b010:  return 6'h05;
      3'b011:  return 6'h26;
      3'b100:  return 6'h28;
      3'b101:  return 6'h27;
      3'b110:  return 6'h29;
      default: return 6'h23;
    endcase
  endfunction

  item_t [7:0]     it;                   // by first sector
  logic [7:0]      iv;
  logic [7:0][3:0] ft;                   // FTYPE of the field that starts at a sector
  logic            legal;                // field layout and values
  logic [7:0]      ihit;                 // no compressed request, or one that uses the watched loaded entry
  logic            c_v, rc_v_q;          // the watched cache entry
  logic [36:0]     c_hi, rc_hi_q;
  logic [4:0]      fc_sum;               // credits granted to the watched class and key
  logic            fc_ok;                // 5.8: at most one FC field has a count for a class and key
  logic [1:0][3:0] cv, cv_q;             // address cache entries loaded
  logic            cv_ok;                // 5.5: compressed requests use loaded entries
  always_comb begin
    int nxt, n, na;
    logic [383:0] x;
    logic [127:0] f;
    logic [31:0]  w;
    logic [7:0]   cr, nop, ce;
    logic [3:0][4:0] fc_s;
    logic [2:0]   ck;
    x      = {128'b0, lo};
    it     = '0;
    iv     = '0;
    ft     = '0;
    ihit   = '1;
    legal  = 1'b1;
    fc_sum = '0;
    fc_ok  = 1'b1;
    fc_s   = '0;
    ce     = '0;
    ck     = '0;
    cv     = cv_q;
    cv_ok  = 1'b1;
    c_v    = rc_v_q;
    c_hi   = rc_hi_q;
    f      = '0;
    w      = '0;
    cr     = '0;
    nop    = '0;
    n      = 1;
    // Table 5-2: field sizes and alignment; the FTYPE is in a field's highest sector
    nxt = 7;
    for (int s = 7; s >= 0; s--) begin
      if (s == nxt) begin
        w = lo[32*s +: 32];
        n = w[31:28] == 4'h1 ? 4 : (w[31:28] == 4'h2 || w[31:28] == 4'h3) ? 2 : 1;
        if (w[31] || (s + 1) % n != 0) begin
          legal = 1'b0;
          n = 1;
        end else begin
          ft[s+1-n] = w[31:28];
          iv[s+1-n] = w[31:28] != 4'h0;
          nop[s+1-n] = w[31:28] == 4'h0;
        end
        nxt = s - n;
      end
    end
    na = 0;
    for (int q = 0; q < 8; q++) begin
      f = x[32*q +: 128];
      if (nop[q]) begin                  // Table 5-40: per class {type, VC, count}; type 0: pool
        case (fc_c)
          2'd0:    cr = {f[27:25], 2'b0, f[24:22]};
          2'd1:    cr = {f[21:19], 2'b0, f[18:16]};
          2'd2:    cr = f[15:8];
          default: cr = f[7:0];
        endcase
        if (fc_k == (cr[7] ? 3'd1 + {1'b0, cr[6:5]} : 3'd0)) fc_sum = fc_sum + cr[4:0];
        for (int c = 0; c < 4; c++) begin
          case (c)
            0:       ce = {f[27:25], 2'b0, f[24:22]};
            1:       ce = {f[21:19], 2'b0, f[18:16]};
            2:       ce = f[15:8];
            default: ce = f[7:0];
          endcase
          ck = ce[7] ? 3'd1 + {1'b0, ce[6:5]} : 3'd0;
          if (ce[4:0] != '0) begin
            if (fc_s[c][ck]) fc_ok = 1'b0;
            fc_s[c][ck] = 1'b1;
          end
        end
      end
      if (iv[q]) begin
        if (AUTH && na < 4) it[q].atag = up[64*na +: 64];      // 5.1.1: in sector order
        na = na + 1;
        case (ft[q])
          4'h1: begin                    // Table 5-29
            it[q].isreq             = 1'b1;
            it[q].r.cmd             = f[123:118];
            it[q].r.vc              = f[117:116];
            it[q].r.asi             = f[115:114];
            it[q].r.tag             = f[113:103];
            it[q].pool              = f[102];
            it[q].r.attr            = f[101:94];
            it[q].r.len             = f[93:88];
            it[q].r.meta_data       = f[87:80];
            it[q].r.addr            = {f[79:25], 2'b00};
            it[q].r.src_phys_acc_id = f[24:15];
            it[q].r.dst_phys_acc_id = f[14:5];
            it[q].r.num_beats       = f[1:0];
            if (!legal_cmd(f[123:118])) legal = 1'b0;
            if (f[4]) cv[CACHE_BY_SRC ? f[15] : f[5]][f[3:2]] = 1'b1;
            if (f[4] && cc_way == f[3:2] && cc_row == (CACHE_BY_SRC ? f[15] : f[5])) begin
              c_v  = 1'b1;
              c_hi = f[79:43];
            end
          end
          4'h3: begin                    // Table 5-31
            it[q].isreq             = 1'b1;
            it[q].r.cmd             = full_cmd(f[59:57]);
            it[q].r.vc              = f[56:55];
            it[q].r.asi             = f[54:53];
            it[q].r.tag             = f[52:42];
            it[q].pool              = f[41];
            it[q].r.len             = {f[40:39], 4'hF};        // doublewords - 1
            it[q].r.meta_data       = {5'b0, f[38:36]};
            it[q].r.addr            = {c_hi, f[35:22], 6'b0};
            it[q].r.src_phys_acc_id = f[21:12];
            it[q].r.dst_phys_acc_id = f[11:2];
            it[q].r.attr            = f[59:57] < 3'd3 ? 8'hFF : 8'h00;       // Table 5-32
            it[q].r.num_beats       = f[59:57] < 3'd3 ? 2'd0 : f[40:39];
            if (!cv[CACHE_BY_SRC ? f[12] : f[2]][f[1:0]]) cv_ok = 1'b0;
            ihit[q] = c_v && cc_way == f[1:0] && cc_row == (CACHE_BY_SRC ? f[12] : f[2]);
          end
          4'h2: begin                    // Table 5-30
            it[q].vc     = f[59:58];
            it[q].tag    = f[57:47];
            it[q].pool   = f[46];
            it[q].len    = f[45:44];
            it[q].offset = f[43:42];
            it[q].status = f[41:38];
            it[q].rd     = f[37];
            it[q].last   = f[36];
            it[q].src    = f[35:26];
            it[q].dst    = f[25:16];
            it[q].typ    = f[15:14];
            if (f[15:14] == 2'd1 || (f[37] && f[45:44] != 2'd0 && (f[43:42] != 2'd0 || !f[36]))) legal = 1'b0;
          end
          default: begin                 // Tables 5-34, 5-35: one beat; 5-37, 5-38: write, or all beats of a read
            it[q].vc   = f[27:26];
            it[q].tag  = f[25:15];
            it[q].pool = f[14];
            it[q].dst  = f[13:4];
            it[q].typ  = ft[q] == 4'h6 || ft[q] == 4'h7 ? 2'd3 : f[0] ? 2'd2 : 2'd0;
            if (ft[q] == 4'h4 || ft[q] == 4'h6) begin
              it[q].rd     = 1'b1;
              it[q].offset = f[3:2];
              it[q].last   = f[1];
            end else if (f[1]) begin
              it[q].rd   = 1'b1;
              it[q].len  = f[3:2];
              it[q].last = 1'b1;
            end
          end
        endcase
        if (it[q].isreq) begin
          it[q].r.auth_tag = it[q].atag;
          it[q].vc         = it[q].r.vc;
          it[q].data       = it[q].r.cmd[5];                   // Table 5-29, NUMBEATS
          it[q].be         = with_be(it[q].r.cmd);
          it[q].nb         = it[q].data ? 3'd1 + {1'b0, it[q].r.num_beats} : 3'd0;
        end else begin
          it[q].data = it[q].rd;
          it[q].nb   = it[q].rd ? 3'd1 + {1'b0, it[q].len} : 3'd0;
        end
      end
    end
  end

  // ---------------------------------------------------------------- numbers, in the order of 5.1.1
  // allocated by headers (a), received (i, data Half-Flits), taken by the walker or left at the output (o)
  num_t ha_q, hi_q, ho_q;                // data Half-Flits
  num_t oa_q, oo_q, ra_q, ro_q;          // OrigData beats, read data beats
  num_t qa_q, qo_q, pa_q, po_q, sa_q;    // requests, responses, items with data
  num_t [8:0] hn, on, rn, qn, pn, sn;    // before the item at a sector; [8]: after the Half-Flit
  always_comb begin
    hn[0] = ha_q;
    on[0] = oa_q;
    rn[0] = ra_q;
    qn[0] = qa_q;
    pn[0] = pa_q;
    sn[0] = sa_q;
    for (int q = 0; q < 8; q++) begin
      hn[q+1] = hn[q] + num_t'({it[q].nb, 1'b0}) + num_t'(it[q].be);
      on[q+1] = on[q] + (it[q].isreq ? num_t'(it[q].nb) : '0);
      rn[q+1] = rn[q] + (it[q].isreq ? '0 : num_t'(it[q].nb));
      qn[q+1] = qn[q] + num_t'(iv[q] && it[q].isreq);
      pn[q+1] = pn[q] + num_t'(iv[q] && !it[q].isreq);
      sn[q+1] = sn[q] + num_t'(it[q].data);
    end
  end

  // 5.1.1, 5.1.2: what each Half-Flit is
  num_t pend;                            // data Half-Flits still to come
  logic ctrl, fields, items, tags;
  logic poi0, poi1;                      // Data-Poisoned messages
  logic d0, d1;                          // data Half-Flits
  assign pend   = ha_q - hi_q;
  assign ctrl   = v && pend <= 1;        // the lower one is a control slot (the last data Half-Flit is swapped up)
  assign fields = ctrl && !m0;
  assign items  = fields && iv != '0;
  assign tags   = AUTH && items;
  assign poi0   = m0 && lo[7:0] == 8'h20;
  assign poi1   = m1 && up[7:0] == 8'h20;
  assign d0     = v && !ctrl && (!m0 || poi0);
  assign d1     = v && !tags && (!m1 || poi1) && (ctrl ? (pend == 1 || (fields && hn[8] != ha_q)) : 1'b1);

  logic tags_ok;                         // 5.1.1: unused AuthTags are zero
  always_comb begin
    tags_ok = 1'b1;
    for (int t = 0; t < 4; t++)
      if (num_t'(t) >= qn[8] - qa_q + pn[8] - pa_q && up[64*t +: 64] != '0) tags_ok = 1'b0;
  end

  num_t [7:0] n_dat, n_bts;              // items with data, and their beats, up to a sector
  num_t [7:0] m_dat, m_bts;              // ... and from a sector on
  for (genvar q = 0; q < 8; q++) begin : g_sum
    assign n_dat[q] = sn[q+1] - sa_q;
    assign n_bts[q] = (on[q+1] - oa_q) + (rn[q+1] - ra_q);
    always @(*) if (!init_q && rst_n && fields) h_first : assert (n_dat[q] != 0 || (hn[q+1] == ha_q && on[q+1] == oa_q && rn[q+1] == ra_q));
    assign m_dat[q] = sn[8] - sn[q];
    assign m_bts[q] = (on[8] - on[q]) + (rn[8] - rn[q]);
    always @(*) if (!init_q && rst_n && fields) h_sum_m : assert (m_dat[q] <= m_bts[q] && m_bts[q] <= num_t'(4 * (8 - q)));
    always @(*) if (!init_q && rst_n && fields) h_sum : assert (n_dat[q] <= n_bts[q] && n_bts[q] <= num_t'(4 * (q + 1)));
  end

  // 5.7: at most 4 requests and 8 responses outstanding, one of each retired per flit, before the flit's own
  // (tl_notes 14)
  logic [3:0] lq_q, lp_q, lq, lp;
  assign lq = lq_q == '0 ? '0 : lq_q - 4'd1;
  assign lp = lp_q == '0 ? '0 : lp_q - 4'd1;
  always @(posedge clk) begin
    if (!rst_n) begin
      lq_q <= '0;
      lp_q <= '0;
      cv_q <= '0;
    end else if (v) begin
      lq_q <= lq + (fields ? 4'(qn[8] - qa_q) : 4'd0);
      lp_q <= lp + (fields ? 4'(pn[8] - pa_q) : 4'd0);
      if (fields) cv_q <= cv;
    end
  end
  always @(*) begin
    if (!init_q && rst_n) begin
      h_rate : assert (lq_q == u_dut.req_out_q && lp_q == u_dut.rsp_out_q && lq_q <= 4'd4 && lp_q <= 4'd8);
      h_cval : assert (cv_q == u_dut.val_q);
    end
  end

  // err[6], poison: of the first beat that raises it. That beat can be the watched one, so it is enough to show that
  // the watched beat does not raise it, with no such error before
  logic wk_q, wk;                        // the watched beat was walked in the cycle before

  // the link partner
  always @(*) begin
    if (fields) begin
      assume (legal && cv_ok && fc_ok);
      assume (qn[8] - qa_q <= num_t'(4'd4 - lq) && pn[8] - pa_q <= num_t'(4'd8 - lp));
      assume (qn[8] - qo_q <= num_t'(REQ_Q) && pn[8] - po_q <= num_t'(RSP_Q));
      assume (on[8] - oo_q <= num_t'(REQ_DATA) && rn[8] - ro_q <= num_t'(RSP_DATA));
      if (AUTH) assume (!items || (pend == 0 && qn[8] - qa_q + pn[8] - pa_q <= num_t'(4) && !m1 && tags_ok));
    end
    if (rst_n && !init_q) assume (!err[6] || wk_q);
    if (ctrl) assume (!poi0);
    if (ctrl && pend == 1) assume (!m1 || poi1);
    if (ctrl && !tags && !d1) assume (!poi1 && (m1 || up == '0));            // MANDATORY NOP
  end

  // ---------------------------------------------------------------- the watched item and its beat
  logic       w_q;                       // watching
  item_t      w_it;
  num_t       w_h, w_b, w_n, w_s;        // its first Half-Flit, first beat, header and data-item numbers
  logic [1:0] w_k;                       // the beat watched
  logic       hdone_q, bdone_q, sdone_q; // header left, all beats left, data walked
  logic [2:0] got_q;                     // Half-Flits received: the beat's two, the byte enables
  logic [2:0][255:0] hf_q;
  logic       bad_q;
  num_t [2:0] hnum;
  assign hnum = {w_h + num_t'({w_it.nb, 1'b0}), w_h + num_t'({w_k, 1'b1}), w_h + num_t'({w_k, 1'b0})};
  logic [2:0] take0, take1;              // the Half-Flit in the lower / upper slot is one of them
  always_comb begin
    for (int j = 0; j < 3; j++) begin
      take0[j] = w_q && w_it.data && !got_q[j] && (j < 2 || w_it.be) && d0 && hi_q == hnum[j];
      take1[j] = w_q && w_it.data && !got_q[j] && (j < 2 || w_it.be) && d1 && hi_q + num_t'(d0) == hnum[j];
    end
  end
  logic      go;
  logic      n_got0;                     // the first item's data may start in its own flit
  assign go = pick && !w_q && fields && iv[pick_s];
  item_t     g_it;
  num_t      g_h;
  assign g_it = it[pick_s];
  assign g_h  = hn[pick_s];
  assign n_got0 = g_it.data && pick_b == 2'd0 && d1 && hi_q == g_h;
  always @(*) begin
    if (go) assume (ihit[pick_s] && (g_it.data ? {1'b0, pick_b} < g_it.nb : pick_b == 2'd0));
    // a poisoned beat has both halves poisoned; byte enables are not poisoned
    if (take0[1]) assume (poi0 == (take0[0] ? poi0 : bad_q));
    if (take1[1]) assume (poi1 == (take0[0] ? poi0 : bad_q));
    if (take0[2]) assume (!poi0);
    if (take1[2]) assume (!poi1);
  end

  logic req_go, orig_go, rd_go, wr_go, rh_go;
  num_t o_k, r_k;                        // beat of the watched item at the output
  logic w_req, w_orig, w_rh, w_rd;       // the watched item is at the output
  assign req_go  = req_valid && req_ready;
  assign orig_go = orig_valid && orig_ready;
  assign rd_go   = rdrsp_valid && rdrsp_ready;
  assign wr_go   = wrrsp_valid && wrrsp_ready;
  assign o_k     = oo_q - w_b;
  assign r_k     = ro_q - w_b;
  assign w_req   = w_q && w_it.isreq && !hdone_q && qo_q == w_n;
  assign w_orig  = w_q && w_it.isreq && w_it.data && !bdone_q && o_k < num_t'(w_it.nb);
  assign w_rh    = w_q && !w_it.isreq && !hdone_q && po_q == w_n;
  assign w_rd    = w_q && !w_it.isreq && w_it.data && !bdone_q && r_k < num_t'(w_it.nb);
  // a response's header is done with its last beat; from the outputs: by the reference's beat count of the head
  logic [2:0] hb_q;                      // beats taken of the response at the output
  logic [2:0] h_nb;
  assign h_nb     = 3'd1 + {1'b0, rdrsp.num_beats};
  assign rh_go    = wr_go || (rd_go && hb_q + 3'd1 == h_nb);

  always @(posedge clk) begin
    if (!rst_n) begin
      {ha_q, hi_q, ho_q, oa_q, oo_q, ra_q, ro_q, qa_q, qo_q, pa_q, po_q, sa_q} <= '0;
      rc_v_q  <= 1'b0;
      rc_hi_q <= '0;
      w_q     <= 1'b0;
      hb_q    <= '0;
    end else begin
      if (fields) begin
        ha_q    <= hn[8];
        oa_q    <= on[8];
        ra_q    <= rn[8];
        qa_q    <= qn[8];
        pa_q    <= pn[8];
        sa_q    <= sn[8];
        rc_v_q  <= c_v;
        rc_hi_q <= c_hi;
      end
      hi_q <= hi_q + num_t'(d0) + num_t'(d1);
      ho_q <= ho_q + num_t'(u_dut.dq_pop);
      oo_q <= oo_q + num_t'(orig_go);
      ro_q <= ro_q + num_t'(rd_go);
      qo_q <= qo_q + num_t'(req_go);
      po_q <= po_q + num_t'(rh_go);
      if (rd_go) hb_q <= hb_q + 3'd1 == h_nb ? 3'd0 : hb_q + 3'd1;
      if (go) begin
        w_q     <= 1'b1;
        w_it    <= g_it;
        w_h     <= g_h;
        w_b     <= g_it.isreq ? on[pick_s] : rn[pick_s];
        w_n     <= g_it.isreq ? qn[pick_s] : pn[pick_s];
        w_s     <= sn[pick_s];
        w_k     <= pick_b;
        hdone_q <= 1'b0;
        bdone_q <= !g_it.data;
        sdone_q <= !g_it.data;
        got_q   <= {2'b0, n_got0};
        hf_q[0] <= up;
        bad_q   <= poi1;
      end else if (w_q) begin
        for (int j = 0; j < 3; j++) begin
          if (take0[j] || take1[j]) begin
            got_q[j] <= 1'b1;
            hf_q[j]  <= take0[j] ? lo : up;
          end
        end
        if (take0[0]) bad_q <= poi0;
        if (take1[0]) bad_q <= poi1;
        if ((w_req && req_go) || (w_rh && rh_go)) hdone_q <= 1'b1;
        if (w_orig && orig_go && o_k + 1'b1 == num_t'(w_it.nb)) bdone_q <= 1'b1;
        if (w_rd && rd_go && r_k + 1'b1 == num_t'(w_it.nb)) bdone_q <= 1'b1;
        if (u_dut.seg_pop && sa_q - num_t'(u_dut.seg_cnt) == w_s) sdone_q <= 1'b1;
        if (hdone_q && bdone_q) w_q <= 1'b0;
      end
    end
  end

  // ---------------------------------------------------------------- properties
  logic [511:0] w_data;
  assign w_data = {hf_q[1], hf_q[0]};
  logic [1:0] w_ch;                      // the watched beat's 64-byte block within the 256 bytes
  assign w_ch = w_it.r.addr[7:6] + w_k;

  // 5.8: a credit per header and beat taken, in the next cycle
  logic [3:0] pop_q;                     // by class: request, response, request data, response data
  logic [3:0] wpop_q;                    // ... of the watched item
  logic [2:0] key;
  assign key = w_it.pool ? 3'd0 : 3'd1 + {1'b0, w_it.vc};
  logic [2:0] key_q;
  always @(posedge clk) begin
    pop_q  <= rst_n ? {rd_go, orig_go, rh_go, req_go} : '0;
    wpop_q <= rst_n ? {w_rd && rd_go, w_orig && orig_go, w_rh && rh_go, w_req && req_go} : '0;
    key_q  <= key;
  end
  for (genvar c = 0; c < 4; c++) begin : g_cr
    logic [2:0] one;                     // keys credited
    logic       two;                     // ... with more than one credit
    always_comb begin
      one = '0;
      two = 1'b0;
      for (int k = 0; k < 5; k++) begin
        if (cr_ret[c][k] != 2'd0) one = one + 3'd1;
        if (cr_ret[c][k] > 2'd1) two = 1'b1;
      end
    end
    always @(*) begin
      if (!init_q) begin
        p_cr_num : assert (one == {2'b0, pop_q[c]} && !two);
        p_cr_key : assert (!wpop_q[c] || cr_ret[c][key_q] == 2'd1);
      end
    end
  end

  logic [4:0] fc_exp_q;
  always @(posedge clk) fc_exp_q <= rst_n && fields ? fc_sum : '0;

  always @(*) begin
    if (!init_q && rst_n) begin
      p_req : assert (!(w_req && req_valid) || req == w_it.r);
      p_wrrsp : assert (!(w_rh && (wrrsp_valid || rdrsp_valid)) || wrrsp_valid == !w_it.rd);
      p_wrrsp_f : assert (!(w_rh && wrrsp_valid)
          || (wrrsp.src_phys_acc_id == w_it.src && wrrsp.dst_phys_acc_id == w_it.dst && wrrsp.tag == w_it.tag
              && wrrsp.status == w_it.status && wrrsp.rsp_type == w_it.typ && wrrsp.vc == w_it.vc
              && wrrsp.auth_tag == w_it.atag));
      p_rdrsp : assert (!rdrsp_valid || w_rd == (w_rh && w_it.rd));          // header and beat numbers agree
      p_rdrsp_f : assert (!(w_rd && rdrsp_valid)
          || (rdrsp.src_phys_acc_id == w_it.src && rdrsp.dst_phys_acc_id == w_it.dst && rdrsp.tag == w_it.tag
              && rdrsp.status == w_it.status && rdrsp.rsp_type == w_it.typ && rdrsp.vc == w_it.vc
              && rdrsp.auth_tag == w_it.atag && rdrsp.num_beats == w_it.len));
      p_rdrsp_pos : assert (!(w_rd && rdrsp_valid)
          || (w_it.nb == 3'd1 ? rdrsp.offset == w_it.offset && rdrsp.last == w_it.last
              : rdrsp.offset == r_k[1:0] && rdrsp.last == (r_k + 1'b1 == num_t'(w_it.nb))));
      p_orig : assert (!(w_orig && orig_valid) || (orig.offset == o_k[1:0] && orig.vc == w_it.vc
          && orig.last == (o_k + 1'b1 == num_t'(w_it.nb))));
      p_data_wr : assert (!(w_orig && orig_valid && o_k == num_t'(w_k)) || (orig.error == bad_q
          && (bad_q || orig.data == w_data) && orig.byte_en == (w_it.be ? hf_q[2][64*w_ch +: 64] : '1)));
      p_data_rd : assert (!(w_rd && rdrsp_valid && r_k == num_t'(w_k)) || (rdrsp.data_error == bad_q
          && (bad_q || rdrsp.data == w_data)));
      p_none : assert ((!req_valid || qo_q != qa_q) && (!orig_valid || oo_q != oa_q)
          && (!rdrsp_valid || ro_q != ra_q) && (!(rdrsp_valid || wrrsp_valid) || po_q != pa_q));
      p_msg : assert (msg_valid == {v && m1 && !poi1, v && m0 && !poi0} && (!msg_valid[0] || msg_hf[0] == lo)
                      && (!msg_valid[1] || msg_hf[1] == up));
      p_err : assert ((err & ~10'h040) == '0);
      p_poison : assert (!wk_q || !err[6]);
    end
    if (!init_q && rst_n) p_fc : assert (fc_k > 3'd4 || fc_add[fc_c][fc_k] == fc_exp_q);
  end

  // ---------------------------------------------------------------- helper invariants: queue contents by number
  localparam int SD = 16;
  num_t [SD-1:0] sh_q, so_q, sr_q;       // first Half-Flit / OrigData beat / read beat of each segment queue slot
  num_t [RSP_Q-1:0] rb_q;                // first read beat of each response queue slot
  always @(posedge clk) begin
    if (fields) begin
      for (int q = 0; q < 8; q++) begin
        if (it[q].data) begin
          sh_q[u_dut.u_segq.wr_q + 4'(sn[q] - sa_q)] <= hn[q];
          so_q[u_dut.u_segq.wr_q + 4'(sn[q] - sa_q)] <= on[q];
          sr_q[u_dut.u_segq.wr_q + 4'(sn[q] - sa_q)] <= rn[q];
        end
        if (iv[q] && !it[q].isreq) rb_q[u_dut.u_rspq.wr_q + 2'(pn[q] - pa_q)] <= rn[q];
      end
    end
  end

  // the DUT's decode of each field is the reference's
  localparam logic [127:0] PMASK = {4'h0, {46{1'b1}}, 14'h0, {64{1'b1}}};    // FTYPE and spare bits are not used
  function automatic logic [127:0] rsp_ent(item_t i);  // a response queue entry: {uncompressed form, AuthTag}
    return {4'h2, i.vc, i.tag, i.pool, i.len, i.offset, i.status, i.rd, i.last, i.src, i.dst, i.typ, 14'b0, i.atag};
  endfunction
  function automatic logic [9:0] seg_ent(item_t i);    // {request, beats, byte enables, first block, VC, pool}
    return {i.isreq, i.nb, i.be, i.isreq ? i.r.addr[7:6] : 2'd0, i.vc, i.pool};
  endfunction
  function automatic num_t rbeats(logic [127:0] e);
    return !e[101] ? '0 : (e[107:106] != 2'd0 || !e[100]) ? num_t'(1) : num_t'(1) + num_t'(e[109:108]);
  endfunction
  for (genvar q = 0; q < 8; q++) begin : g_dec
    always @(*) begin
      if (!init_q && rst_n && fields) begin
        // what the other groups need to know about an item
        h_it : assert (it[q].data == (it[q].nb != 3'd0) && it[q].nb <= 3'd4 && (!it[q].data || iv[q])
                       && (!it[q].be || (it[q].data && it[q].isreq)));
        h_it_req : assert (!(iv[q] && it[q].isreq) || it[q].vc == it[q].r.vc);
        h_it_rsp : assert (!(iv[q] && !it[q].isreq) || (it[q].data == it[q].rd
                           && num_t'(it[q].nb) == rbeats(rsp_ent(it[q]))
                           && (!it[q].rd || it[q].len == 2'd0 || (it[q].offset == 2'd0 && it[q].last))));
        h_dec_v : assert (u_dut.q_req_v[q] == (iv[q] && it[q].isreq) && u_dut.q_rsp_v[q] == (iv[q] && !it[q].isreq)
                          && u_dut.q_seg_v[q] == it[q].data);
        h_dec_seg : assert (!it[q].data || u_dut.q_seg[q] == seg_ent(it[q]));
        h_dec_req : assert (!(iv[q] && it[q].isreq && ihit[q]) || u_dut.q_req[q] == {it[q].r, it[q].pool});
        h_dec_rsp : assert (!(iv[q] && !it[q].isreq) || (u_dut.q_rsp[q] & PMASK) == (rsp_ent(it[q]) & PMASK));
      end
    end
  end
  always @(*) if (!init_q && rst_n && fields) h_dec_n : assert (num_t'(u_dut.d_hfs) == hn[8] - hn[0] && u_dut.d_hfs < 8'd64
                    && (u_dut.d_nreq != '0 || u_dut.d_nrsp != '0) == (iv != '0));

  num_t s_cnt, q_cnt, p_cnt, d_cnt, o_cnt, r_cnt;
  assign s_cnt = num_t'(u_dut.seg_cnt);
  assign q_cnt = num_t'(u_dut.reqq_cnt);
  assign p_cnt = num_t'(u_dut.rspq_cnt);
  assign d_cnt = num_t'(u_dut.dq_cnt);
  assign o_cnt = num_t'(u_dut.origq_cnt);
  assign r_cnt = num_t'(u_dut.u_rsd.cnt_q);
  num_t oi, ri;                          // beats pushed to the output queues
  assign oi = oo_q + o_cnt;
  assign ri = ro_q + r_cnt;

  // The facts about queue contents are stated per slot of the queue's memory, not per place from the head: then a
  // pop changes none of them.
  // segment queue: numbers after a segment are those before the next one
  logic [SD-1:0][9:0] se;                // as seg_ent
  num_t [SD-1:0] nh, no, nr;             // numbers after the segment
  for (genvar a = 0; a < SD; a++) begin : g_se
    logic       live, tail;
    logic [3:0] i, nx;                   // place from the head, next slot
    assign i     = 4'(a) - u_dut.u_segq.rd_q;
    assign nx    = 4'((a + 1) % SD);
    assign live  = num_t'(i) < s_cnt;
    assign tail  = nx == u_dut.u_segq.wr_q;
    num_t n_o, n_r;                      // beats from this segment on
    assign n_o = oa_q - so_q[a];
    assign n_r = ra_q - sr_q[a];
    assign se[a] = u_dut.u_segq.mem_q[a];
    assign nh[a] = sh_q[a] + num_t'({se[a][8:6], 1'b0}) + num_t'(se[a][5]);
    assign no[a] = so_q[a] + (se[a][9] ? num_t'(se[a][8:6]) : '0);
    assign nr[a] = sr_q[a] + (se[a][9] ? '0 : num_t'(se[a][8:6]));
    always @(*) begin
      if (!init_q && rst_n && live) begin
        h_seg : assert (se[a][8:6] >= 3'd1 && se[a][8:6] <= 3'd4 && (se[a][9] || !se[a][5]));
        h_seg_n : assert (s_cnt - num_t'(i) <= n_o + n_r);       // no more segments from here on than beats
        h_seg_b : assert (n_o <= num_t'(REQ_DATA + 3) && n_r <= num_t'(RSP_DATA + 3));
        h_seg_h : assert (nh[a] == (tail ? ha_q : sh_q[(a+1)%SD]));
        h_seg_o : assert (no[a] == (tail ? oa_q : so_q[(a+1)%SD]));
        h_seg_r : assert (nr[a] == (tail ? ra_q : sr_q[(a+1)%SD]));
      end
    end
  end
  logic [3:0] sh;                        // head slot
  assign sh = u_dut.u_segq.rd_q;
  // the walker, per slot at the head
  for (genvar a = 0; a < SD; a++) begin : g_wk
    always @(*) begin
      if (!init_q && rst_n && s_cnt != 0 && u_dut.u_segq.rd_q == 4'(a)) begin
        h_wk_h : assert (ho_q == sh_q[a] + num_t'({u_dut.wb_q, 1'b0}));
        h_wk_o : assert (oi == so_q[a] + (se[a][9] && !se[a][5] ? num_t'(u_dut.wb_q) : '0));
        h_wk_r : assert (ri == sr_q[a] + (se[a][9] ? '0 : num_t'(u_dut.wb_q)));
      end
    end
  end
  // response queue
  logic [RSP_Q-1:0][127:0] pe;           // {uncompressed response, AuthTag}
  num_t [RSP_Q-1:0] eb, nbn;
  for (genvar i = 0; i < RSP_Q; i++) begin : g_pe
    logic [1:0] a;
    assign a      = u_dut.u_rspq.rd_q + 2'(unsigned'(i));
    assign pe[i]  = u_dut.u_rspq.mem_q[a];
    assign eb[i]  = rb_q[a];
    assign nbn[i] = eb[i] + rbeats(pe[i]);
    always @(*) begin
      if (!init_q && rst_n && num_t'(i) < p_cnt)
        h_rsp_link : assert (nbn[i] == (num_t'(i) + 1'b1 == p_cnt ? ra_q : eb[(i+1)%RSP_Q]));
    end
  end

  logic [3:0] w_sa;                      // the watched item's slot in each queue, and its place from the head
  logic [1:0] w_qa, w_pa;
  always @(posedge clk) begin
    if (go) begin
      w_sa <= u_dut.u_segq.wr_q + 4'(sn[pick_s] - sa_q);
      w_qa <= u_dut.u_reqq.wr_q + 2'(qn[pick_s] - qa_q);
      w_pa <= u_dut.u_rspq.wr_q + 2'(pn[pick_s] - pa_q);
    end
  end
  num_t w_si, w_qi, w_pi;
  assign w_si = w_s - (sa_q - s_cnt);
  assign w_qi = w_n - qo_q;
  assign w_pi = w_n - po_q;
  logic [127:0] w_pe;
  assign w_pe = rsp_ent(w_it);
  num_t w_gap, h_left;                   // beats to push before the watched item's; those of the head segment
  assign w_gap  = w_b - (w_it.isreq ? oi : ri);
  assign h_left = num_t'(se[sh][8:6]) - (se[sh][5] ? '0 : num_t'(u_dut.wb_q));
  num_t w_left;                          // from the output's position to the end of its beats
  assign w_left = w_b + num_t'(w_it.nb) - (w_it.isreq ? oo_q : ro_q);
  logic w_head;                          // its data is being walked
  assign w_head = !sdone_q && w_si == 0;
  assign wk = w_q && w_it.data && w_head && u_dut.w_go && u_dut.wb_q == {1'b0, w_k};
  always @(posedge clk) wk_q <= rst_n && wk;
  num_t wb;
  assign wb = num_t'(u_dut.wb_q);
  // each Half-Flit of the watched beat: still to come, or in the data queue until the walker takes it
  logic ok_wait, ok_dq;
  always_comb begin
    ok_wait = 1'b1;
    ok_dq   = 1'b1;
    for (int j = 0; j < 3; j++) begin
      if (w_it.data && (j < 2 || w_it.be)) begin
        if (!got_q[j]) begin
          if (sdone_q || hnum[j] - hi_q >= pend) ok_wait = 1'b0;
        end else if (!sdone_q && !(w_head && j < 2 && wb > num_t'(w_k))) begin
          if (hnum[j] - ho_q >= d_cnt
              || u_dut.u_dq.mem_q[u_dut.u_dq.rd_q + 3'(hnum[j] - ho_q)] != {hf_q[j], j < 2 && bad_q}) ok_dq = 1'b0;
        end
      end
    end
  end

  always @(*) begin
    if (!init_q) h_flit : assert (u_dut.fv_q == v);
    if (!init_q && rst_n) begin
      h_flit_d : assert (!v || {u_dut.lo_q, u_dut.up_q, u_dut.m0_q, u_dut.m1_q} == {lo, up, m0, m1});
      h_pend : assert (num_t'(u_dut.pend_q) == pend && u_dut.pend_q < 8'd64);
      h_cnt : assert (q_cnt == qa_q - qo_q && p_cnt == pa_q - po_q && d_cnt == hi_q - ho_q);
      h_max : assert (q_cnt <= num_t'(REQ_Q) && p_cnt <= num_t'(RSP_Q) && d_cnt <= num_t'(4) && oa_q - oo_q <= num_t'(REQ_DATA)
                      && ra_q - ro_q <= num_t'(RSP_DATA) && o_cnt <= oa_q - oo_q && r_cnt <= ra_q - ro_q);
      h_max_s : assert (s_cnt <= num_t'(REQ_DATA + RSP_DATA + 3));
      h_ptr : assert (u_dut.u_segq.wr_q == u_dut.u_segq.rd_q + 4'(s_cnt) && u_dut.u_reqq.wr_q == u_dut.u_reqq.rd_q + 2'(q_cnt)
                      && u_dut.u_rspq.wr_q == u_dut.u_rspq.rd_q + 2'(p_cnt) && u_dut.u_dq.wr_q == u_dut.u_dq.rd_q + 3'(d_cnt)
                      && u_dut.u_origq.wr_q == u_dut.u_origq.rd_q + 3'(o_cnt)
                      && u_dut.u_rsd.wr_q == u_dut.u_rsd.rd_q + 2'(r_cnt));
      h_walk : assert (s_cnt == 0 ? wb == 0 : wb < num_t'(se[sh][8:6]));
      h_walk_none : assert (s_cnt != 0 || (ho_q == ha_q && oi == oa_q && ri == ra_q));
      h_head : assert (s_cnt == 0 || (se[sh][9] ? oa_q - oi >= h_left : ra_q - ri >= h_left));
      h_rsp : assert (hb_q == u_dut.ob_q && (p_cnt == 0 ? (hb_q == 0 && ro_q == ra_q)
                      : (ro_q == eb[0] + num_t'(hb_q) && (hb_q == 0 || num_t'(hb_q) < rbeats(pe[0])))));
      h_cache : assert (u_dut.val_q[cc_row][cc_way] == rc_v_q && (!rc_v_q || u_dut.tag_q[cc_row][cc_way] == rc_hi_q));
      if (w_q) begin
        h_w : assert ((w_it.data ? w_it.nb >= 1 && w_it.nb <= 4 && {1'b0, w_k} < w_it.nb : bdone_q && sdone_q)
                      && (!w_it.be || (w_it.isreq && w_it.data)) && (!w_it.isreq || w_it.vc == w_it.r.vc));
        h_w_rsp : assert (w_it.isreq || (w_it.data == w_it.rd && num_t'(w_it.nb) == rbeats(w_pe)
                          && (!w_it.rd || w_it.len == 0 || (w_it.offset == 0 && w_it.last))
                          && hdone_q == (w_it.rd ? bdone_q : hdone_q)));
        h_w_req : assert (!w_it.isreq || hdone_q || (w_qi < q_cnt && w_qa == u_dut.u_reqq.rd_q + 2'(w_qi)
                          && u_dut.u_reqq.mem_q[w_qa] == {w_it.r, w_it.pool}));
        h_w_hdr : assert (w_it.isreq || hdone_q || (w_pi < p_cnt && w_pa == u_dut.u_rspq.rd_q + 2'(w_pi)
                          && (u_dut.u_rspq.mem_q[w_pa] & PMASK) == (w_pe & PMASK) && (!w_it.rd || rb_q[w_pa] == w_b)));
        h_w_seg : assert (sdone_q || (w_si < s_cnt && w_sa == sh + 4'(w_si)));
        h_w_seg_d : assert (sdone_q || (se[w_sa] == seg_ent(w_it) && sh_q[w_sa] == w_h
                            && (w_it.isreq ? so_q[w_sa] : sr_q[w_sa]) == w_b));
        h_w_ahead_l : assert (sdone_q || w_si == 0 || se[sh][9] != w_it.isreq || w_gap >= h_left);
        h_w_ahead_u : assert (sdone_q || w_si == 0 || w_gap <= (w_it.isreq ? oa_q - oi : ra_q - ri));
        h_w_out : assert (bdone_q || (w_left != 0 && w_left <= (w_it.isreq ? oa_q - oo_q : ra_q - ro_q)));
        h_w_pushed : assert (!sdone_q || bdone_q || w_left <= (w_it.isreq ? o_cnt : r_cnt));
        h_w_bdone : assert (!w_it.data || !bdone_q || sdone_q);
        h_w_wait : assert (ok_wait);
        h_w_dq : assert (ok_dq);
        h_w_walked : assert (!(w_head && wb > num_t'(w_k)) || got_q[1:0] == 2'b11);
        h_w_order : assert (!got_q[1] || got_q[0]);
        h_w_stage : assert (!(w_head && w_it.be && wb > num_t'(w_k))
                            || (u_dut.stage_bad_q[w_k] == bad_q && (bad_q || u_dut.stage_q[w_k] == w_data)));
      end
    end
  end
  // output queues
  for (genvar a = 0; a < REQ_DATA; a++) begin : g_oe
    logic [583:0] e;                     // {port, data, byte enables, offset, last, error, VC, pool, queue's pool}
    logic [2:0]   i;                     // place from the head
    num_t         k;                     // beat of the watched item
    assign e = 584'(u_dut.u_origq.mem_q[a]);
    assign i = 3'(a) - u_dut.u_origq.rd_q;
    assign k = oo_q + num_t'(i) - w_b;
    always @(*) begin
      if (!init_q && rst_n && w_q && w_it.isreq && w_it.data && !bdone_q && num_t'(i) < o_cnt && k < num_t'(w_it.nb)) begin
        h_oe : assert (e[7:0] == {k[1:0], k + 1'b1 == num_t'(w_it.nb), e[4], w_it.vc, 1'b0, w_it.pool});
        h_oe_d : assert (k != num_t'(w_k) || (got_q[1:0] == 2'b11 && e[4] == bad_q && (bad_q || e[583:72] == w_data)
                         && (!w_it.be || got_q[2]) && e[71:8] == (w_it.be ? hf_q[2][64*w_ch +: 64] : '1)));
      end
    end
  end
  for (genvar a = 0; a < RSP_DATA; a++) begin : g_re
    logic [512:0] e;
    logic [1:0]   i;
    num_t         k;
    assign e = u_dut.u_rsd.mem_q[a];
    assign i = 2'(a) - u_dut.u_rsd.rd_q;
    assign k = ro_q + num_t'(i) - w_b;
    always @(*) begin
      if (!init_q && rst_n && w_q && !w_it.isreq && w_it.data && !bdone_q && num_t'(i) < r_cnt && k == num_t'(w_k))
        h_re : assert (got_q[1:0] == 2'b11 && e[0] == bad_q && (bad_q || e[512:1] == w_data));
    end
  end

  // ---------------------------------------------------------------- reachability
  always @(*) begin
    if (!init_q && rst_n) begin
      c_wr : cover (w_orig && orig_go && w_it.be && w_it.nb == 3 && orig.last && w_n == 1);
      c_rd : cover (w_rd && rd_go && w_it.nb == 4 && rdrsp.last);
      c_poison : cover (w_orig && orig_go && orig.error && o_k == num_t'(w_k));
    end
  end
  logic w_cmp_q;
  always @(posedge clk) if (go) w_cmp_q <= ft[pick_s] == 4'h3;
  always @(*) if (!init_q && rst_n) c_cmp : cover (w_req && req_go && w_cmp_q && req.addr[56:50] == 7'h5a);
endmodule
