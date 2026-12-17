// Primitives INC engine of the switch (CS 6.2, 6.4-6.7; docs/spec_notes/inc_notes.md,
// docs/design/inc.md): ReadReduce, WriteMulticast, WriteFullMulticast, AtomicNRMulticast.
//
// Request side, one Collective Primitive at a time:
//   accept   the Request (and its OrigData beats) from the request crossbar, with its ingress port g.
//            Group Table of port g, entry GroupID = ReqDstPhysAccID: valid bit and member mask; bit j is
//            the Accelerator with Physical ID j (6.2.1).
//   check    valid entry, Requester (Accelerator ID register of port g) in the group, >= 2 members,
//            ReadReduce: legal ReduceOp/DataType and RoundMode, aligned region (I3). Every member's ID
//            through port g's Route Table (isolation, 6.2.1): allowed, and members on distinct egress
//            ports (I8). Any failure: drop and answer TARGET ABORT at once (ReadReduce: zero data, I3).
//   replicate  in ascending member ID: ASI, Tag, NumBeats, Addr, Cmd, MetaData, VC unchanged;
//            DstPhysAccID = GroupID; ReadReduce: SrcPhysAccID = Requester ID, Attr = 0xFF,
//            Len = the member's read length (I3). OrigData beats (with OrigDataError) replayed per member.
// Response side, SLOTS Collectives in flight:
//   collect  Responses with RspTypeInfo = COLLECTIVE come here instead of being routed. Slot by
//            (Requester ID, Tag, read/write), member by the port the Response came in on. Status reduced
//            by Table 6-1 (in any order: the reduction is commutative), ReadReduce data stored per member.
//            Responses that match nothing are dropped and counted.
//   reduce   ReadReduce: LANES output elements at a time, members in ascending ID (fixed order, I1),
//            inc_pkg::inc_alu; data error per output beat (I3). Then one response to the Requester:
//            SrcPhysAccID = GroupID, RspTypeInfo = COLLECTIVE, to the Requester's ingress port.
// Requests and Responses use separate paths: a stalled replication never blocks a Response (9.4).
module sw_inc
  import ualink_pkg::*;
  import inc_pkg::*;
#(
    parameter int N           = 4,     // switch radix; member Accelerator IDs are 0..N-1
    parameter int GT_ENTRIES  = 16,    // Group Table entries per port (<= 1024)
    parameter int SLOTS       = 2,
    parameter int LANES       = 4,
    localparam int GW         = (N > 1) ? $clog2(N) : 1,
    localparam int RQW        = $bits(upli_req_t),
    localparam int ODW        = $bits(upli_origdata_t),
    localparam int PW         = (RQW > ODW) ? RQW : ODW,
    localparam int IW         = PW + 1
) (
    input  logic                  clk,
    input  logic                  rst_n,
    // ---------------- configuration (6.2.1)
    input  logic                  cfg_gt_we,      // Group Table write
    input  logic [GW-1:0]         cfg_gt_port,
    input  logic [9:0]            cfg_gt_idx,
    input  logic                  cfg_gt_valid,
    input  logic [N-1:0]          cfg_gt_mask,
    input  logic                  cfg_acc_we,     // Accelerator ID register of a port
    input  logic [GW-1:0]         cfg_acc_port,
    input  logic [9:0]            cfg_acc_id,
    // ---------------- member route lookups (Route Tables of all ports, one index)
    output logic [9:0]            rt_idx,
    input  logic [N-1:0]          rt_allow,
    input  logic [N-1:0][GW-1:0]  rt_egress,
    // ---------------- Collective Requests in, replicas out (request crossbar)
    input  logic                  rq_in_valid,
    output logic                  rq_in_ready,
    input  logic [IW-1:0]         rq_in_data,     // {is_data, header or beat}
    input  logic [GW-1:0]         rq_in_src,      // ingress port
    output logic                  rq_out_valid,
    input  logic                  rq_out_ready,
    output logic [IW-1:0]         rq_out_data,
    output logic [GW-1:0]         rq_out_dst,
    output logic                  rq_out_last,
    // ---------------- Collective Responses in, final Responses out
    input  logic                  rd_in_valid,
    output logic                  rd_in_ready,
    /* verilator lint_off UNUSEDSIGNAL */   // a Response's routing fields are not needed here
    input  upli_rdrsp_t           rd_in,
    input  logic [GW-1:0]         rd_in_src,
    input  logic                  wr_in_valid,
    output logic                  wr_in_ready,
    input  upli_wrrsp_t           wr_in,
    /* verilator lint_on UNUSEDSIGNAL */
    input  logic [GW-1:0]         wr_in_src,
    output logic                  rd_out_valid,
    input  logic                  rd_out_ready,
    output upli_rdrsp_t           rd_out,
    output logic [GW-1:0]         rd_out_dst,
    output logic                  wr_out_valid,
    input  logic                  wr_out_ready,
    output upli_wrrsp_t           wr_out,
    output logic [GW-1:0]         wr_out_dst,
    // ---------------- status (saturating)
    output logic [15:0]           coll_cnt,       // Collectives completed
    output logic [15:0]           abort_cnt,      // Collectives answered TARGET ABORT by the switch
    output logic [15:0]           stray_cnt       // Collective Responses matching nothing
);
  localparam int SW = (SLOTS > 1) ? $clog2(SLOTS) : 1;
  localparam int TW = (GT_ENTRIES > 1) ? $clog2(GT_ENTRIES) : 1;

  function automatic logic [3:0] st_reduce(logic [3:0] a, logic [3:0] b);  // Table 6-1
    if (a == 4'h0) return b;
    if (b == 4'h0 || a == b) return a;
    return RDRSP_STATUS_INC_MIXED;
  endfunction

  function automatic logic [15:0] sat_inc(logic [15:0] c);
    return (c == 16'hFFFF) ? c : c + 16'd1;
  endfunction

  // ------------------------------------------------------------------ configuration registers
  logic [N-1:0][9:0]                acc_q;
  logic [N-1:0][GT_ENTRIES-1:0]     gtv_q;
  logic [N-1:0][GT_ENTRIES-1:0][N-1:0] gtm_q;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      acc_q <= '0;
      gtv_q <= '0;
      gtm_q <= '0;
    end else begin
      if (cfg_acc_we && int'(cfg_acc_port) < N) acc_q[cfg_acc_port] <= cfg_acc_id;
      if (cfg_gt_we && int'(cfg_gt_port) < N && int'(cfg_gt_idx) < GT_ENTRIES) begin
        gtv_q[cfg_gt_port][cfg_gt_idx[TW-1:0]] <= cfg_gt_valid;
        gtm_q[cfg_gt_port][cfg_gt_idx[TW-1:0]] <= cfg_gt_mask;
      end
    end
  end

  // ------------------------------------------------------------------ slots
  logic [SLOTS-1:0]                 sv_q, s_rd_q;
  logic [SLOTS-1:0][GW-1:0]         s_g_q;
  logic [SLOTS-1:0][9:0]            s_id_q, s_grp_q;
  logic [SLOTS-1:0][10:0]           s_tag_q;
  logic [SLOTS-1:0][1:0]            s_vc_q;
  logic [SLOTS-1:0][7:0]            s_addr_q;      // ReqAddr[7:0]
  logic [SLOTS-1:0][5:0]            s_len_q;
  logic [SLOTS-1:0][6:0]            s_rop_q;
  logic [SLOTS-1:0][2:0]            s_rm_q;
  logic [SLOTS-1:0][7:0]            s_seed_q;
  logic [SLOTS-1:0][N-1:0]          s_mask_q, s_pend_q;
  logic [SLOTS-1:0][N-1:0][GW-1:0]  s_port_q;
  logic [SLOTS-1:0][3:0]            s_st_q;
  logic [511:0]                     sd_q [SLOTS][N][4];   // ReadReduce data per member, beat
  logic [3:0]                       se_q [SLOTS][N];      // ... data error per beat

  // ------------------------------------------------------------------ request side
  typedef enum logic [2:0] {S_IDLE, S_DATA, S_CHECK, S_ERR, S_REPL} st_e;
  st_e            st_q;
  upli_req_t      h_q;
  upli_origdata_t b_q [4];
  logic [2:0]     nb_q, bc_q, rb_q, eb_q;
  logic [GW-1:0]  g_q;
  logic           gv_q, cerr_q;
  logic [N-1:0]   mask_q, used_q;
  logic [N-1:0][GW-1:0] port_q;
  logic [GW-1:0]  cj_q, rj_q;
  logic [SW-1:0]  ak;                // slot to allocate
  logic           free_any;

  upli_req_t      in_h;
  upli_origdata_t in_b;
  logic           in_is_data;
  assign in_is_data = rq_in_data[IW-1];
  assign in_h       = upli_req_t'(rq_in_data[RQW-1:0]);
  assign in_b       = upli_origdata_t'(rq_in_data[ODW-1:0]);

  logic           is_rr;
  /* verilator lint_off UNUSEDSIGNAL */
  rop_t           h_rop;
  /* verilator lint_on UNUSEDSIGNAL */
  logic [9:0]     req_id;
  logic [2:0]     in_nb;
  logic           pre_err;
  logic [8:0]     rr_bytes;
  logic [2:0]     rr_beats;          // response beats of a read of (ReqAddr, ReqLen), at most 4
  logic [5:0]     mlen;              // replicated ReadReduce ReqLen
  req_data_e      in_kind;

  assign in_kind = req_cmd_data_kind(in_h.cmd);
  assign in_nb   = (in_kind == REQ_DATA_WRITE || in_kind == REQ_DATA_ATOMIC) ? {1'b0, in_h.num_beats} + 3'd1
                                                                           : 3'd0;

  always_comb begin
    int nmem, n_el, ib;
    is_rr    = h_q.cmd == REQ_CMD_READ_REDUCE;
    h_rop    = rop_decode(h_q.src_phys_acc_id[6:0]);
    req_id   = is_rr ? acc_q[g_q] : h_q.src_phys_acc_id;
    rr_bytes = 9'd4 * ({3'd0, h_q.len} + 9'd1);
    nmem     = 0;
    for (int j = 0; j < N; j++) nmem += int'(mask_q[j]);
    pre_err  = !gv_q || int'(acc_q[g_q]) >= N || nmem < 2;
    if (!pre_err && !mask_q[acc_q[g_q][GW-1:0]]) pre_err = 1'b1;
    if (is_rr) begin
      if (!rop_legal(h_q.src_phys_acc_id[6:0], h_q.src_phys_acc_id[9:7])) pre_err = 1'b1;
      else if (h_q.addr[1:0] != 2'd0 || (int'(h_q.addr[7:0]) % int'(h_rop.osz)) != 0 ||
               (int'(rr_bytes) % int'(h_rop.osz)) != 0 ||
               int'(h_q.addr[7:0]) + int'(rr_bytes) > 256) pre_err = 1'b1;
    end
    ib       = (int'(h_q.addr[5:0]) + int'(rr_bytes) + 63) / 64;
    rr_beats = (ib > 4) ? 3'd4 : 3'(ib);
    n_el     = (h_rop.osz == 4'd0) ? 0 : int'(rr_bytes) / int'(h_rop.osz);
    mlen     = 6'((n_el * int'(h_rop.isz) + 3) / 4 - 1);
  end

  always_comb begin
    free_any = 1'b0;
    ak       = '0;
    for (int k = SLOTS - 1; k >= 0; k--) begin
      if (!sv_q[k]) begin
        free_any = 1'b1;
        ak       = SW'(k);
      end
    end
  end

  // next member after rj_q
  logic          rn_v;
  logic [GW-1:0] rn;
  logic          r0_v;
  logic [GW-1:0] r0;
  always_comb begin
    rn_v = 1'b0;
    rn   = '0;
    r0_v = 1'b0;
    r0   = '0;
    for (int j = N - 1; j >= 0; j--) begin
      if (mask_q[j] && j > int'(rj_q)) begin
        rn_v = 1'b1;
        rn   = GW'(j);
      end
      if (mask_q[j]) begin
        r0_v = 1'b1;
        r0   = GW'(j);
      end
    end
  end

  assign rt_idx      = 10'(cj_q);
  assign rq_in_ready = (st_q == S_IDLE && free_any) || st_q == S_DATA;

  // replicas
  always_comb begin
    upli_req_t r;
    r = h_q;
    r.port_id = 2'd0;
    if (is_rr) begin
      r.src_phys_acc_id = acc_q[g_q];
      r.attr            = 8'hFF;
      r.len             = mlen;
    end
    rq_out_valid = st_q == S_REPL;
    rq_out_dst   = port_q[rj_q];
    rq_out_last  = rb_q == nb_q;
    rq_out_data  = (rb_q == 3'd0) ? {1'b0, PW'(r)} : {1'b1, PW'(b_q[rb_q[1:0]-2'd1])};
  end

  // the slot that the Collective takes (allocated when replication starts)
  logic alloc;
  assign alloc = st_q == S_CHECK && int'(cj_q) == N - 1 && !cerr_q && !pre_err &&
                 !(mask_q[cj_q] && (!rt_allow[g_q] || used_q[rt_egress[g_q]]));

  // TARGET ABORT for a failed check
  logic err_rd_v, err_wr_v, err_rd_go, err_wr_go;
  assign err_rd_v = st_q == S_ERR && is_rr;
  assign err_wr_v = st_q == S_ERR && !is_rr;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      st_q      <= S_IDLE;
      h_q       <= '0;
      nb_q      <= '0;
      bc_q      <= '0;
      rb_q      <= '0;
      eb_q      <= '0;
      g_q       <= '0;
      gv_q      <= 1'b0;
      cerr_q    <= 1'b0;
      mask_q    <= '0;
      used_q    <= '0;
      port_q    <= '0;
      cj_q      <= '0;
      rj_q      <= '0;
      abort_cnt <= '0;
    end else begin
      case (st_q)
        S_IDLE: begin
          if (rq_in_valid && rq_in_ready) begin
            h_q    <= in_h;
            g_q    <= rq_in_src;
            nb_q   <= in_nb;
            bc_q   <= '0;
            gv_q   <= 1'b0;
            mask_q <= '0;
            if (int'(in_h.dst_phys_acc_id) < GT_ENTRIES) begin
              gv_q   <= gtv_q[rq_in_src][in_h.dst_phys_acc_id[TW-1:0]];
              mask_q <= gtm_q[rq_in_src][in_h.dst_phys_acc_id[TW-1:0]];
            end
            cj_q   <= '0;
            cerr_q <= 1'b0;
            used_q <= '0;
            st_q   <= (in_nb != 3'd0) ? S_DATA : S_CHECK;
          end
        end
        S_DATA: begin
          if (rq_in_valid) begin
            b_q[bc_q[1:0]] <= in_b;
            bc_q           <= bc_q + 3'd1;
            if (bc_q + 3'd1 == nb_q) st_q <= S_CHECK;
          end
        end
        S_CHECK: begin
          if (mask_q[cj_q]) begin
            port_q[cj_q] <= rt_egress[g_q];
            used_q[rt_egress[g_q]] <= 1'b1;
            if (!rt_allow[g_q] || used_q[rt_egress[g_q]]) cerr_q <= 1'b1;
          end
          if (int'(cj_q) == N - 1) begin
            if (alloc) begin
              st_q <= S_REPL;
              rj_q <= r0;
              rb_q <= '0;
            end else begin
              st_q      <= S_ERR;
              eb_q      <= '0;
              abort_cnt <= sat_inc(abort_cnt);
            end
          end else begin
            cj_q <= cj_q + GW'(1);
          end
        end
        S_ERR: begin
          if (err_rd_go) begin
            eb_q <= eb_q + 3'd1;
            if (eb_q + 3'd1 == rr_beats) st_q <= S_IDLE;
          end
          if (err_wr_go) st_q <= S_IDLE;
        end
        default: begin  // S_REPL
          if (rq_out_ready) begin
            if (rb_q == nb_q) begin
              rb_q <= '0;
              rj_q <= rn;
              if (!rn_v) st_q <= S_IDLE;
            end else begin
              rb_q <= rb_q + 3'd1;
            end
          end
        end
      endcase
    end
  end

  // ------------------------------------------------------------------ response side: match and store
  logic          rd_hit, wr_hit;
  logic [SW-1:0] rd_k, wr_k;
  logic [GW-1:0] rd_j, wr_j;
  always_comb begin
    rd_hit = 1'b0;
    wr_hit = 1'b0;
    rd_k   = '0;
    wr_k   = '0;
    rd_j   = '0;
    wr_j   = '0;
    for (int k = 0; k < SLOTS; k++) begin
      for (int j = 0; j < N; j++) begin
        if (sv_q[k] && s_mask_q[k][j] && s_pend_q[k][j] && s_port_q[k][j] == rd_in_src && s_rd_q[k] &&
            s_id_q[k] == rd_in.dst_phys_acc_id && s_tag_q[k] == rd_in.tag && !rd_hit) begin
          rd_hit = 1'b1;
          rd_k   = SW'(k);
          rd_j   = GW'(j);
        end
        if (sv_q[k] && s_mask_q[k][j] && s_pend_q[k][j] && s_port_q[k][j] == wr_in_src && !s_rd_q[k] &&
            s_id_q[k] == wr_in.dst_phys_acc_id && s_tag_q[k] == wr_in.tag && !wr_hit) begin
          wr_hit = 1'b1;
          wr_k   = SW'(k);
          wr_j   = GW'(j);
        end
      end
    end
  end
  assign rd_in_ready = 1'b1;
  assign wr_in_ready = 1'b1;

  // ------------------------------------------------------------------ final side: reduce and answer
  typedef enum logic [1:0] {F_IDLE, F_RED, F_OUT, F_WR} fst_e;
  fst_e          f_q;
  logic [SW-1:0] fk_q;
  logic [8:0]    fe_q;               // first element of the lane group
  logic [GW-1:0] fj_q;               // member being folded
  logic          ffirst_q, ffin_q;
  logic [7:0]    fpos_q;
  logic [2:0]    fb_q;               // output beat
  logic [63:0]   facc_q [LANES];
  logic [2047:0] fout_q;
  logic [3:0]    foe_q;

  logic          done_v;
  logic [SW-1:0] done_k;
  always_comb begin
    done_v = 1'b0;
    done_k = '0;
    for (int k = SLOTS - 1; k >= 0; k--) begin
      if (sv_q[k] && s_pend_q[k] == '0) begin
        done_v = 1'b1;
        done_k = SW'(k);
      end
    end
  end

  // slot fk_q seen by the reduction
  rop_t          f_rop;
  logic [8:0]    f_n;                // output elements
  logic [2:0]    f_beats;
  logic          fm_v, fm_last;
  logic [GW-1:0] fm;                 // next member >= fj_q
  logic [3:0]    f_em;               // any member's data error, per input beat
  always_comb begin
    int nbytes, ib;
    f_rop   = rop_decode(s_rop_q[fk_q]);
    nbytes  = 4 * (int'(s_len_q[fk_q]) + 1);
    f_n     = (f_rop.osz == 4'd0) ? 9'd0 : 9'(nbytes / int'(f_rop.osz));
    ib      = (int'(s_addr_q[fk_q][5:0]) + nbytes + 63) / 64;
    f_beats = (ib > 4) ? 3'd4 : 3'(ib);
    fm_v    = 1'b0;
    fm      = '0;
    for (int j = N - 1; j >= 0; j--) begin
      if (s_mask_q[fk_q][j] && j >= int'(fj_q)) begin
        fm_v = 1'b1;
        fm   = GW'(j);
      end
    end
    fm_last = 1'b1;
    for (int j = 0; j < N; j++) if (s_mask_q[fk_q][j] && j > int'(fm)) fm_last = 1'b0;
    f_em = '0;
    for (int j = 0; j < N; j++) if (s_mask_q[fk_q][j]) f_em = f_em | se_q[fk_q][j];
  end

  // LANES reduction lanes
  logic [63:0]   f_y [LANES];
  logic [2047:0] f_img;
  always_comb begin
    f_img = {sd_q[fk_q][fm][3], sd_q[fk_q][fm][2], sd_q[fk_q][fm][1], sd_q[fk_q][fm][0]};
    for (int l = 0; l < LANES; l++) begin
      int i, ib;
      logic [63:0] x;
      logic [7:0]  r8;
      logic [1:0]  fn;
      i  = int'(fe_q) + l;
      ib = 8 * (int'(s_addr_q[fk_q][5:0]) + i * int'(f_rop.isz));
      x  = (ib < 2048) ? 64'(f_img >> ib) : '0;
      fn = ffin_q ? FN_FINAL : (ffirst_q ? FN_INIT : FN_STEP);
      r8 = rand8(s_seed_q[fk_q], 8'(i), ffin_q ? 8'hFF : fpos_q);
      f_y[l] = inc_alu(f_rop, s_rm_q[fk_q], r8, fn, facc_q[l], x);
    end
  end

  // output element placement
  logic [2047:0] f_out_nx;
  logic [3:0]    f_oe_nx;
  always_comb begin
    f_out_nx = fout_q;
    f_oe_nx  = foe_q;
    for (int l = 0; l < LANES; l++) begin
      int i, ob, ib;
      logic [2047:0] m;
      i  = int'(fe_q) + l;
      ob = int'(s_addr_q[fk_q][5:0]) + i * int'(f_rop.osz);
      ib = int'(s_addr_q[fk_q][5:0]) + i * int'(f_rop.isz);
      m  = (f_rop.osz == 4'd8) ? 2048'({64{1'b1}}) : ((2048'(1) << (8 * int'(f_rop.osz))) - 2048'(1));
      if (i < int'(f_n) && ob < 256) begin
        f_out_nx = (f_out_nx & ~(m << (8 * ob))) | ((2048'(f_y[l]) & m) << (8 * ob));
        if (f_em[ib/64]) f_oe_nx[ob/64] = 1'b1;
      end
    end
  end

  logic fin_rd_go, fin_wr_go, fin_rd_own;

  // output arbitration: final responses first, an error response keeps a started packet
  always_comb begin
    upli_rdrsp_t r;
    upli_wrrsp_t w;
    logic fin_rd_v, err_mid;
    fin_rd_v = f_q == F_OUT;
    err_mid  = err_rd_v && eb_q != 3'd0;
    r        = '0;
    w        = '0;
    r.rsp_type = RSP_TYPE_INFO_COLLECTIVE;
    w.rsp_type = RSP_TYPE_INFO_COLLECTIVE;
    if (fin_rd_v && !err_mid) begin
      r.src_phys_acc_id = s_grp_q[fk_q];
      r.dst_phys_acc_id = s_id_q[fk_q];
      r.tag             = s_tag_q[fk_q];
      r.num_beats       = 2'(f_beats - 3'd1);
      r.data            = fout_q[512*fb_q[1:0] +: 512];
      r.status          = s_st_q[fk_q];
      r.offset          = fb_q[1:0];
      r.last            = fb_q + 3'd1 == f_beats;
      r.data_error      = foe_q[fb_q[1:0]];
      r.vc              = s_vc_q[fk_q];
      rd_out_dst        = s_g_q[fk_q];
    end else begin
      r.src_phys_acc_id = h_q.dst_phys_acc_id;
      r.dst_phys_acc_id = req_id;
      r.tag             = h_q.tag;
      r.num_beats       = 2'(rr_beats - 3'd1);
      r.status          = RDRSP_STATUS_TARGET_ABORT;
      r.offset          = eb_q[1:0];
      r.last            = eb_q + 3'd1 == rr_beats;
      r.vc              = h_q.vc;
      rd_out_dst        = g_q;
    end
    rd_out       = r;
    rd_out_valid = (fin_rd_v && !err_mid) || err_rd_v;
    fin_rd_own   = fin_rd_v && !err_mid;
    if (f_q == F_WR) begin
      w.src_phys_acc_id = s_grp_q[fk_q];
      w.dst_phys_acc_id = s_id_q[fk_q];
      w.tag             = s_tag_q[fk_q];
      w.status          = s_st_q[fk_q];
      w.vc              = s_vc_q[fk_q];
      wr_out_dst        = s_g_q[fk_q];
    end else begin
      w.src_phys_acc_id = h_q.dst_phys_acc_id;
      w.dst_phys_acc_id = req_id;
      w.tag             = h_q.tag;
      w.status          = WRRSP_STATUS_TARGET_ABORT;
      w.vc              = h_q.vc;
      wr_out_dst        = g_q;
    end
    wr_out       = w;
    wr_out_valid = f_q == F_WR || err_wr_v;
  end

  // separate from the above: ready may depend on valid through the crossbar
  assign fin_rd_go = fin_rd_own && rd_out_ready;
  assign err_rd_go = !fin_rd_own && err_rd_v && rd_out_ready;
  assign fin_wr_go = f_q == F_WR && wr_out_ready;
  assign err_wr_go = f_q != F_WR && err_wr_v && wr_out_ready;

  logic f_free;
  assign f_free = (fin_wr_go) || (fin_rd_go && fb_q + 3'd1 == f_beats);

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      f_q      <= F_IDLE;
      fk_q     <= '0;
      fe_q     <= '0;
      fj_q     <= '0;
      ffirst_q <= 1'b1;
      ffin_q   <= 1'b0;
      fpos_q   <= '0;
      fb_q     <= '0;
      fout_q   <= '0;
      foe_q    <= '0;
      coll_cnt <= '0;
      for (int l = 0; l < LANES; l++) facc_q[l] <= '0;
    end else begin
      case (f_q)
        F_IDLE: begin
          if (done_v) begin
            fk_q     <= done_k;
            fe_q     <= '0;
            fj_q     <= '0;
            ffirst_q <= 1'b1;
            ffin_q   <= 1'b0;
            fpos_q   <= '0;
            fb_q     <= '0;
            fout_q   <= '0;
            foe_q    <= '0;
            f_q      <= s_rd_q[done_k] ? F_RED : F_WR;
          end
        end
        F_RED: begin
          for (int l = 0; l < LANES; l++) facc_q[l] <= f_y[l];
          if (!ffin_q) begin
            ffirst_q <= 1'b0;
            fpos_q   <= ffirst_q ? 8'd1 : fpos_q + 8'd1;
            fj_q     <= fm + GW'(1);
            if (fm_last) ffin_q <= 1'b1;
          end else begin
            fout_q   <= f_out_nx;
            foe_q    <= f_oe_nx;
            ffin_q   <= 1'b0;
            ffirst_q <= 1'b1;
            fpos_q   <= '0;
            fj_q     <= '0;
            fe_q     <= fe_q + 9'(LANES);
            if (int'(fe_q) + LANES >= int'(f_n)) f_q <= F_OUT;
          end
        end
        F_OUT: begin
          if (fin_rd_go) begin
            fb_q <= fb_q + 3'd1;
            if (fb_q + 3'd1 == f_beats) begin
              f_q      <= F_IDLE;
              coll_cnt <= sat_inc(coll_cnt);
            end
          end
        end
        default: begin  // F_WR
          if (fin_wr_go) begin
            f_q      <= F_IDLE;
            coll_cnt <= sat_inc(coll_cnt);
          end
        end
      endcase
    end
  end

  // ------------------------------------------------------------------ slot state
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      sv_q      <= '0;
      s_rd_q    <= '0;
      s_g_q     <= '0;
      s_id_q    <= '0;
      s_grp_q   <= '0;
      s_tag_q   <= '0;
      s_vc_q    <= '0;
      s_addr_q  <= '0;
      s_len_q   <= '0;
      s_rop_q   <= '0;
      s_rm_q    <= '0;
      s_seed_q  <= '0;
      s_mask_q  <= '0;
      s_pend_q  <= '0;
      s_port_q  <= '0;
      s_st_q    <= '0;
      stray_cnt <= '0;
    end else begin
      if (alloc) begin
        sv_q[ak]     <= 1'b1;
        s_rd_q[ak]   <= is_rr;
        s_g_q[ak]    <= g_q;
        s_id_q[ak]   <= req_id;
        s_grp_q[ak]  <= h_q.dst_phys_acc_id;
        s_tag_q[ak]  <= h_q.tag;
        s_vc_q[ak]   <= h_q.vc;
        s_addr_q[ak] <= h_q.addr[7:0];
        s_len_q[ak]  <= h_q.len;
        s_rop_q[ak]  <= h_q.src_phys_acc_id[6:0];
        s_rm_q[ak]   <= h_q.src_phys_acc_id[9:7];
        s_seed_q[ak] <= h_q.attr;
        s_mask_q[ak] <= mask_q;
        s_pend_q[ak] <= mask_q;
        for (int j = 0; j < N; j++) s_port_q[ak][j] <= (int'(cj_q) == j) ? rt_egress[g_q] : port_q[j];
        s_st_q[ak]   <= RDRSP_STATUS_OKAY;
      end
      if (rd_in_valid && rd_hit) begin
        s_st_q[rd_k] <= st_reduce(s_st_q[rd_k], rd_in.status);
        if (rd_in.last) s_pend_q[rd_k][rd_j] <= 1'b0;
      end
      if (wr_in_valid && wr_hit) begin
        s_st_q[wr_k] <= st_reduce(s_st_q[wr_k], wr_in.status);
        s_pend_q[wr_k][wr_j] <= 1'b0;
      end
      if (f_free) sv_q[fk_q] <= 1'b0;
      if ((rd_in_valid && !rd_hit && rd_in.last) || (wr_in_valid && !wr_hit)) stray_cnt <= sat_inc(stray_cnt);
    end
  end

  // ReadReduce data store (no reset: written before it is read; cleared per Collective)
  always_ff @(posedge clk) begin
    if (alloc) begin
      for (int j = 0; j < N; j++) begin
        se_q[ak][j] <= '0;
        for (int b = 0; b < 4; b++) sd_q[ak][j][b] <= '0;
      end
    end
    if (rd_in_valid && rd_hit) begin
      sd_q[rd_k][rd_j][rd_in.offset] <= rd_in.data;
      se_q[rd_k][rd_j][rd_in.offset] <= rd_in.data_error;
    end
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      // a Collective Request starts with its header
      a_hdr_first : assert (!(st_q == S_IDLE && rq_in_valid && rq_in_ready) || !in_is_data);
      // ... and its data beats follow
      a_data_beats : assert (!(st_q == S_DATA && rq_in_valid) || in_is_data);
      // an allocated slot is free, and the group has a first member
      a_alloc_free : assert (!alloc || (!sv_q[ak] && r0_v));
      // the reduction always has a member to fold
      a_fold_member : assert (!(f_q == F_RED && !ffin_q) || fm_v);
    end
  end
`endif
endmodule
