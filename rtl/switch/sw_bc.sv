// Block Collectives engine of the switch (CS 6.3, 6.7; docs/spec_notes/inc_notes.md B1..B10,
// docs/design/inc.md): BlockCollAllocate, BlockCollDeallocate, BlockCollInvoke; BROADCAST, REDUCE,
// ALL-REDUCE, and vendor-defined SCATTER, GATHER, ALLGATHER, REDUCE-SCATTER, non-strided and strided,
// with the Address Mask Register.
//
// Ingress, one Request at a time (header, then its OrigData beats, from the request crossbar):
//   Allocate     Submission Queue ReqAddr[21:16] takes ReqAddr[28:22]+1 Control Block Queue entries of
//                the port; status byte to the buffer named by the data (B3, B6).
//   Deallocate   marks the SQ; its status is written once the SQ holds no Collective (B5).
//   Invoke       checks (B3, B4, member routes through the port's Route Table as I8) and queues the
//                Control Block in the port's Control Block Queue, or writes IStatus at once.
//   Each is answered at once with an OKAY Write Response (B2).
// Executor, one job at a time: a Deallocate's status, a queued status write, else the next Control Block
// (ports round robin, each port's queue in order). A Collective runs one 256-byte input block at a time:
// BlockReads (BROADCAST: the Requester; else all members, ascending ID), wait, reduce LANES elements per
// cycle (members ascending, inc_pkg::inc_alu, B9), BlockWriteFulls (REDUCE: the Requester; else all
// members; ratio r output blocks each), wait; then the next block, or the status write (B6).
// Block* Requests: SrcPhysAccID = Requester, DstPhysAccID = target, the Invoke's ASI, AuthTag, MetaData,
// VC. Tags: [10:9] = 1 read, 2 write, 3 status; read [GW-1:0] = member; write [GW+1:0] = {member, k}.
// Responses (RspTypeInfo = BLOCK) are matched by tag and ingress port; others are dropped and counted.
module sw_bc
  import ualink_pkg::*;
  import inc_pkg::*;
#(
    parameter int N           = 4,     // switch radix; member Accelerator IDs are 0..N-1
    parameter int GT_ENTRIES  = 16,    // Group Table entries per port
    parameter int CBQ         = 8,     // Control Block Queue entries per port (<= 128)
    parameter int LANES       = 4,     // reduction lanes
    parameter int SJ          = 4,     // status writes waiting (Allocate, Deallocate, refused Invoke)
    parameter int DQ          = 2,     // Deallocations in progress
    localparam int GW         = (N > 1) ? $clog2(N) : 1,
    localparam int RQW        = $bits(upli_req_t),
    localparam int ODW        = $bits(upli_origdata_t),
    localparam int PW         = (RQW > ODW) ? RQW : ODW,
    localparam int IW         = PW + 1
) (
    input  logic                  clk,
    input  logic                  rst_n,
    // ---------------- configuration (6.2.1, 6.3.6)
    input  logic                  cfg_gt_we,
    input  logic [GW-1:0]         cfg_gt_port,
    input  logic [9:0]            cfg_gt_idx,
    input  logic                  cfg_gt_valid,
    input  logic [N-1:0]          cfg_gt_mask,
    input  logic                  cfg_acc_we,
    input  logic [GW-1:0]         cfg_acc_port,
    input  logic [9:0]            cfg_acc_id,
    input  logic [32:0]           cfg_amask,      // Address Mask Register, ReqAddr[56:24]
    // ---------------- member route lookups (Route Tables of all ports, one index)
    output logic [9:0]            rt_idx,
    input  logic [N-1:0]          rt_allow,
    input  logic [N-1:0][GW-1:0]  rt_egress,
    // ---------------- Block Collective Requests in, Block* Requests out (request crossbar)
    input  logic                  rq_in_valid,
    output logic                  rq_in_ready,
    input  logic [IW-1:0]         rq_in_data,
    input  logic [GW-1:0]         rq_in_src,
    output logic                  rq_out_valid,
    input  logic                  rq_out_ready,
    output logic [IW-1:0]         rq_out_data,
    output logic [GW-1:0]         rq_out_dst,
    output logic                  rq_out_last,
    // ---------------- Block Responses in, Write Responses to Block Collective Requests out
    input  logic                  rd_in_valid,
    output logic                  rd_in_ready,
    /* verilator lint_off UNUSEDSIGNAL */
    input  upli_rdrsp_t           rd_in,
    input  logic [GW-1:0]         rd_in_src,
    input  logic                  wr_in_valid,
    output logic                  wr_in_ready,
    input  upli_wrrsp_t           wr_in,
    /* verilator lint_on UNUSEDSIGNAL */
    input  logic [GW-1:0]         wr_in_src,
    output logic                  wr_out_valid,
    input  logic                  wr_out_ready,
    output upli_wrrsp_t           wr_out,
    output logic [GW-1:0]         wr_out_dst,
    // ---------------- status (saturating)
    output logic [15:0]           coll_cnt,       // Collectives completed with success
    output logic [15:0]           fail_cnt,       // Invokes refused, Collectives failed or terminated
    output logic [15:0]           stray_cnt       // Block Responses matching nothing
);
  localparam int TW  = (GT_ENTRIES > 1) ? $clog2(GT_ENTRIES) : 1;
  localparam int CW  = (CBQ > 1) ? $clog2(CBQ) : 1;
  localparam int SJW = (SJ > 1) ? $clog2(SJ) : 1;
  localparam int DW  = (DQ > 1) ? $clog2(DQ) : 1;

  // Unified Block Collective descriptor decoded from CTYPE[7:0] (CS 6.3, Table 6-8)
  typedef enum logic [2:0] {
    CK_BCAST    = 3'd0,
    CK_RED      = 3'd1,
    CK_ALLRED   = 3'd2,
    CK_VSCAT    = 3'd3,
    CK_VGATH    = 3'd4,
    CK_VALLGATH = 3'd5,
    CK_VREDSCAT = 3'd6,
    CK_INVALID  = 3'd7
  } ckind_e;

  typedef enum logic [1:0] {
    WR_ALL      = 2'd0,
    WR_REQ      = 2'd1,
    WR_RANK_MOD = 2'd2
  } wrmode_e;

  typedef struct packed {
    logic    valid;
    ckind_e  kind;
    logic    strided;
    logic    needs_rop;
    logic    max_m4;
    logic    rd_from_req;
    logic    rd_scatter;
    logic    pack_gather;
    logic    wr_per_member;
    wrmode_e wr_mode;
  } cdesc_t;

  function automatic cdesc_t decode_ctype(logic [7:0] ctype);
    cdesc_t d;
    d         = '0;
    d.kind    = CK_INVALID;
    d.strided = ctype[7];
    d.wr_mode = WR_ALL;
    if (ctype[6:2] == 5'd0) begin
      case (ctype[1:0])
        2'd0: begin
          d.valid       = 1'b1;
          d.kind        = CK_BCAST;
          d.rd_from_req = 1'b1;
          d.wr_mode     = WR_ALL;
        end
        2'd1: begin
          d.valid     = 1'b1;
          d.kind      = CK_RED;
          d.needs_rop = 1'b1;
          d.wr_mode   = WR_REQ;
        end
        2'd2: begin
          d.valid     = 1'b1;
          d.kind      = CK_ALLRED;
          d.needs_rop = 1'b1;
          d.wr_mode   = WR_ALL;
        end
        default: ;
      endcase
    end else if (ctype[6:4] == 3'b111) begin
      case (ctype[3:0])
        4'h0: begin
          d.valid         = 1'b1;
          d.kind          = CK_VSCAT;
          d.max_m4        = 1'b1;
          d.rd_from_req   = 1'b1;
          d.rd_scatter    = 1'b1;
          d.wr_per_member = 1'b1;
          d.wr_mode       = WR_ALL;
        end
        4'h1: begin
          d.valid       = 1'b1;
          d.kind        = CK_VGATH;
          d.max_m4      = 1'b1;
          d.pack_gather = 1'b1;
          d.wr_mode     = WR_REQ;
        end
        4'h2: begin
          d.valid       = 1'b1;
          d.kind        = CK_VALLGATH;
          d.max_m4      = 1'b1;
          d.pack_gather = 1'b1;
          d.wr_mode     = WR_ALL;
        end
        4'h3: begin
          d.valid     = 1'b1;
          d.kind      = CK_VREDSCAT;
          d.needs_rop = 1'b1;
          d.wr_mode   = WR_RANK_MOD;
        end
        default: ;
      endcase
    end
    return d;
  endfunction

  function automatic logic [GW-1:0] rank_of(logic [N-1:0] s, logic [GW-1:0] idx);
    logic [GW-1:0] r;
    r = '0;
    for (int j = 0; j < N; j++) begin
      if (s[j] && j < int'(idx)) r = r + GW'(1);
    end
    return r;
  endfunction

  function automatic logic [GW-1:0] member_at_rank(logic [N-1:0] s, logic [GW-1:0] rk);
    logic [GW-1:0] c;
    c = '0;
    for (int j = 0; j < N; j++) begin
      if (s[j]) begin
        if (c == rk) return GW'(j);
        c = c + GW'(1);
      end
    end
    return '0;
  endfunction

  function automatic logic [15:0] sat_inc(logic [15:0] c);
    return (c == 16'hFFFF) ? c : c + 16'd1;
  endfunction

  // stochastic-rounding value of a Block Collective (B9)
  function automatic logic [7:0] brand8(logic [31:0] seed, logic [31:0] b, logic [7:0] e, logic [7:0] s);
    logic [31:0] h;
    /* verilator lint_off UNUSEDSIGNAL */
    logic [31:0] k;
    /* verilator lint_on UNUSEDSIGNAL */
    h = (seed + b) * 32'h9E37_79B1;
    k = (h ^ {16'd0, e, s}) * 32'h9E37_79B1;
    return k[31:24];
  endfunction

  // ------------------------------------------------------------------ configuration registers
  logic [N-1:0][9:0]                   acc_q;
  logic [N-1:0][GT_ENTRIES-1:0]        gtv_q;
  logic [N-1:0][GT_ENTRIES-1:0][N-1:0] gtm_q;
  logic [56:0]                         am;
  assign am = {cfg_amask, 24'd0};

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

  // ------------------------------------------------------------------ state shared by both sides
  typedef struct packed {
    logic [5:0]           sq;
    logic [34:0]          base;     // Base Address [56:22]
    logic [7:0]           ctype;
    logic [23:0]          len;
    logic [6:0]           rop;
    logic [2:0]           rm;
    logic [47:0]          ioff, ooff, soff;
    logic [31:0]          xs, ys, ss, seed, ss2;
    logic [N-1:0]         mask;
    logic [N-1:0][GW-1:0] ports;
    logic [1:0]           asi;
    logic [63:0]          auth;
    logic [7:0]           meta;
    logic [1:0]           vc;
  } cbe_t;

  typedef struct packed {
    logic [48:0]   sa;              // status buffer address [56:8]
    logic [GW-1:0] port;
    logic          inv;             // Invoke (IStatus) or Allocate / Deallocate (status byte)
    logic [3:0]    code;
    logic [1:0]    asi;
    logic [63:0]   auth;
    logic [7:0]    meta;
    logic [1:0]    vc;
  } sj_t;

  typedef struct packed {
    logic          v, issued, dof;
    logic [GW-1:0] port;
    logic [5:0]    sq;
    logic [48:0]   sa;
    logic [1:0]    asi;
    logic [63:0]   auth;
    logic [7:0]    meta;
    logic [1:0]    vc;
  } dq_t;

  // Submission Queues, per port
  logic [N-1:0][63:0]      sq_al_q, sq_de_q;
  logic [N-1:0][63:0][7:0] sq_quota_q, sq_used_q;
  logic [N-1:0][7:0]       free_q;
  // Control Block Queues
  cbe_t                    cbq_q [N][CBQ];
  logic [N-1:0][CW-1:0]    cwp_q, crp_q;
  logic [N-1:0][CW:0]      ccnt_q;
  // status jobs and deallocations
  sj_t                     sj_q [SJ];
  logic [SJW-1:0]          sjw_q, sjr_q;
  logic [SJW:0]            sjn_q;
  dq_t [DQ-1:0]            dq_q;

  // ------------------------------------------------------------------ ingress
  typedef enum logic [2:0] {I_IDLE, I_DATA, I_CHECK, I_ACT, I_RSP} ist_e;
  ist_e                 i_q;
  /* verilator lint_off UNUSEDSIGNAL */   // routing fields; reserved Control Block bytes
  upli_req_t            h_q;
  logic [511:0]         cbd_q;      // first data beat: Control Block or status pointer
  upli_origdata_t       in_b;
  logic [56:0]          a_sa;
  rop_t                 a_rop;
  cdesc_t               a_desc;
  cdesc_t               x_desc;
  logic [GW:0]          rd_nx, wr_nx;
  /* verilator lint_on UNUSEDSIGNAL */
  logic [GW-1:0]        g_q, cj_q;
  logic [2:0]           nb_q, bc_q;
  logic                 gv_q, cerr_q, perr_q;
  logic [N-1:0]         mask_q, used_q;
  logic [N-1:0][GW-1:0] port_q;

  upli_req_t      in_h;
  logic           in_is_data;
  logic [2:0]     in_nb;
  assign in_is_data = rq_in_data[IW-1];
  assign in_h       = upli_req_t'(rq_in_data[RQW-1:0]);
  assign in_b       = upli_origdata_t'(rq_in_data[ODW-1:0]);
  assign in_nb      = {1'b0, in_h.num_beats} + 3'd1;

  // the decision for the Request held (I_ACT)
  logic [5:0]  a_sq;
  logic [7:0]  a_n;
  logic        a_al, a_de, a_ok, a_room;
  logic [3:0]  a_code;
  logic [56:0] a_base;
  logic        is_alloc, is_dealloc, is_invoke;
  logic        a_dq_v;
  logic [DW-1:0] a_dq;
  always_comb begin
    int  nmem;
    logic fields_ok, geom_ok, rsvd_ok, pre_ok;
    is_alloc   = h_q.cmd == REQ_CMD_BLOCK_COLL_ALLOCATE;
    is_dealloc = h_q.cmd == REQ_CMD_BLOCK_COLL_DEALLOCATE;
    is_invoke  = h_q.cmd == REQ_CMD_BLOCK_COLL_INVOKE;
    a_sq   = h_q.addr[21:16];
    a_n    = {1'b0, h_q.addr[28:22]} + 8'd1;
    a_al   = sq_al_q[g_q][a_sq];
    a_de   = sq_de_q[g_q][a_sq];
    a_base = {h_q.addr[56:22], 22'd0};
    a_sa   = (a_base + {1'b0, cbd_q[192+:48], 8'd0}) & ~am | (a_base & am);
    a_rop  = rop_decode(cbd_q[46:40]);
    a_desc = decode_ctype(cbd_q[15:8]);
    a_dq_v = 1'b0;
    a_dq   = '0;
    for (int d = DQ - 1; d >= 0; d--) begin
      if (!dq_q[d].v) begin
        a_dq_v = 1'b1;
        a_dq   = DW'(d);
      end
    end
    nmem = 0;
    for (int j = 0; j < N; j++) nmem += int'(mask_q[j]);
    // Table 6-8: reserved Control Block bytes must be zero
    rsvd_ok   = cbd_q[63:56] == 8'd0 && cbd_q[127:112] == 16'd0 && cbd_q[191:176] == 16'd0 &&
                cbd_q[255:240] == 16'd0 && cbd_q[447:416] == 32'd0 && cbd_q[511:448] == 64'd0;
    fields_ok = cbd_q[7:0] == 8'd0 && a_desc.valid && rsvd_ok;
    if (a_desc.needs_rop) begin       // REDUCE, ALL-REDUCE, VENDOR_REDUCE_SCATTER
      if (cbd_q[47] || cbd_q[55:51] != 5'd0 || !rop_legal(cbd_q[46:40], cbd_q[50:48]) || a_rop.osz < a_rop.isz)
        fields_ok = 1'b0;
    end
    geom_ok = !perr_q && h_q.len == 6'd15 && nb_q == 3'd1 && h_q.addr[5:0] == 6'd0;
    pre_ok  = gv_q && int'(acc_q[g_q]) < N && nmem >= 2 && (!a_desc.max_m4 || nmem <= 4) &&
              !cerr_q && fields_ok && geom_ok;
    if (pre_ok && !mask_q[acc_q[g_q][GW-1:0]]) pre_ok = 1'b0;
    a_ok   = 1'b0;
    a_code = 4'd0;
    a_room = int'(sjn_q) < SJ;
    if (is_alloc) begin
      a_ok   = geom_ok && !a_de && !a_al && a_n <= free_q[g_q];
      a_code = (!geom_ok || a_de) ? 4'd1 : a_al ? 4'd2 : a_ok ? 4'd0 : 4'd1;
    end else if (is_dealloc) begin
      a_ok   = geom_ok && a_al && !a_de;
      a_code = a_ok ? 4'd0 : 4'd1;
      if (a_ok && !a_dq_v) a_room = 1'b0;
    end else begin
      if (!a_al || a_de) a_code = 4'd1;
      else if (sq_used_q[g_q][a_sq] >= sq_quota_q[g_q][a_sq]) a_code = 4'd2;
      else if (!pre_ok) a_code = 4'd1;
      else a_ok = 1'b1;
    end
  end

  logic         i_alloc, i_dealloc, i_queue, i_sj;
  assign i_alloc   = i_q == I_ACT && a_room && is_alloc && a_ok;
  assign i_dealloc = i_q == I_ACT && a_room && is_dealloc && a_ok;
  assign i_queue   = i_q == I_ACT && a_room && is_invoke && a_ok;
  assign i_sj      = i_q == I_ACT && a_room && !(is_dealloc && a_ok) && !(is_invoke && a_ok);

  assign rq_in_ready = i_q == I_IDLE || i_q == I_DATA;
  assign rt_idx      = 10'(cj_q);

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      i_q    <= I_IDLE;
      h_q    <= '0;
      g_q    <= '0;
      cj_q   <= '0;
      nb_q   <= '0;
      bc_q   <= '0;
      cbd_q  <= '0;
      gv_q   <= 1'b0;
      cerr_q <= 1'b0;
      perr_q <= 1'b0;
      mask_q <= '0;
      used_q <= '0;
      port_q <= '0;
    end else begin
      case (i_q)
        I_IDLE: begin
          if (rq_in_valid) begin
            h_q    <= in_h;
            g_q    <= rq_in_src;
            nb_q   <= in_nb;
            bc_q   <= '0;
            cbd_q  <= '0;
            gv_q   <= 1'b0;
            mask_q <= '0;
            if (int'(in_h.dst_phys_acc_id) < GT_ENTRIES) begin
              gv_q   <= gtv_q[rq_in_src][in_h.dst_phys_acc_id[TW-1:0]];
              mask_q <= gtm_q[rq_in_src][in_h.dst_phys_acc_id[TW-1:0]];
            end
            cj_q   <= '0;
            cerr_q <= 1'b0;
            perr_q <= 1'b0;
            used_q <= '0;
            i_q    <= I_DATA;
          end
        end
        I_DATA: begin
          if (rq_in_valid) begin
            if (bc_q == 3'd0) cbd_q <= in_b.data;
            perr_q <= perr_q | in_b.error;
            bc_q <= bc_q + 3'd1;
            if (bc_q + 3'd1 == nb_q) i_q <= (h_q.cmd == REQ_CMD_BLOCK_COLL_INVOKE) ? I_CHECK : I_ACT;
          end
        end
        I_CHECK: begin
          if (mask_q[cj_q]) begin
            port_q[cj_q]           <= rt_egress[g_q];
            used_q[rt_egress[g_q]] <= 1'b1;
            if (!rt_allow[g_q] || used_q[rt_egress[g_q]]) cerr_q <= 1'b1;
          end
          if (int'(cj_q) == N - 1) i_q <= I_ACT;
          else cj_q <= cj_q + GW'(1);
        end
        I_ACT: if (a_room) i_q <= I_RSP;
        default: if (wr_out_ready) i_q <= I_IDLE;   // I_RSP
      endcase
    end
  end

  // immediate OKAY Write Response (B2)
  always_comb begin
    wr_out                 = '0;
    wr_out.src_phys_acc_id = h_q.dst_phys_acc_id;
    wr_out.dst_phys_acc_id = h_q.src_phys_acc_id;
    wr_out.tag             = h_q.tag;
    wr_out.status          = WRRSP_STATUS_OKAY;
    wr_out.rsp_type        = RSP_TYPE_INFO_UNICAST;
    wr_out.vc              = h_q.vc;
    wr_out_valid           = i_q == I_RSP;
    wr_out_dst             = g_q;
  end

  // ------------------------------------------------------------------ executor
  typedef enum logic [3:0] {X_IDLE, X_LOAD, X_RD, X_RW, X_CP, X_RED, X_WR, X_WW, X_NB, X_FIN, X_SH, X_SD, X_SW}
      xst_e;
  typedef enum logic [1:0] {K_SJ, K_COLL, K_DQ} sk_e;
  xst_e          x_q;
  cbe_t          c_q;
  logic [GW-1:0] cp_q, rr_q;        // its port; round-robin pointer
  logic [31:0]   xx_q, yy_q, b_q;
  logic [GW-1:0] rs_rk_q;           // b_q % M for VENDOR_REDUCE_SCATTER
  logic [56:0]   in_cur_q, out_cur_q, in_row_q, out_row_q;
  logic          term_q, ev_q, ew_q;
  logic [3:0]    est_q;
  logic [9:0]    eacc_q;
  logic [56:0]   eaddr_q;
  logic [N-1:0]  pend_q;
  logic [GW-1:0] wj_q;
  logic [1:0]    wk_q;
  logic [2:0]    wb_q;              // 0 header, 1..4 data beats
  logic [8:0]    wn_q;              // write Responses received
  // status write
  sk_e           sk_q;
  logic [56:0]   sa_q;
  logic [127:0]  sd16_q;
  logic [GW-1:0] sp_q;
  logic [1:0]    sasi_q, svc_q;
  logic [63:0]   sauth_q;
  logic [7:0]    smeta_q;
  logic [DW-1:0] sdq_q;
  logic          sok_q;             // a Collective's success (counters)
  // data
  logic [511:0]  sd_q [N][4];
  logic [3:0]    se_q [N];
  logic [8191:0] fout_q;
  logic [15:0]   foe_q;
  // reduction
  logic [8:0]    fe_q;
  logic [GW-1:0] fj_q;
  logic          ffirst_q, ffin_q;
  logic [7:0]    fpos_q;
  logic [63:0]   facc_q [LANES];

  // the Collective running
  rop_t          x_rop;
  logic [1:0]    x_rsh;             // log2 of output blocks per input block (reduction)
  logic [GW:0]   x_nmem;            // member count M in c_q.mask
  logic [2:0]    x_in_blks;         // input blocks per step (1, or M for VENDOR_SCATTER)
  logic [2:0]    x_out_blks;        // output blocks per step (1..4)
  logic [31:0]   x_n, y_n, s_n, s2_n;
  logic [56:0]   x_base;
  logic [9:0]    x_req;
  logic [GW-1:0] x_rj;
  logic [N-1:0]  rd_set, wr_set;
  logic [8:0]    n_el;
  always_comb begin
    x_rop  = rop_decode(c_q.rop);
    x_desc = decode_ctype(c_q.ctype);
    x_rsh  = (!x_desc.needs_rop || x_rop.osz == x_rop.isz) ? 2'd0
             : (x_rop.osz == {x_rop.isz[2:0], 1'b0}) ? 2'd1 : 2'd2;
    x_nmem = '0;
    for (int j = 0; j < N; j++) x_nmem = x_nmem + (GW+1)'(c_q.mask[j]);
    x_in_blks  = x_desc.rd_scatter  ? 3'(x_nmem) : 3'd1;
    x_out_blks = x_desc.pack_gather ? 3'(x_nmem) : (3'd1 << x_rsh);
    x_n    = x_desc.strided ? c_q.xs  : {8'd0, c_q.len};
    y_n    = x_desc.strided ? c_q.ys  : 32'd0;
    s_n    = x_desc.strided ? c_q.ss  : 32'd0;
    s2_n   = x_desc.strided ? c_q.ss2 : 32'd0;
    x_base = {c_q.base, 22'd0};
    x_req  = acc_q[cp_q];
    x_rj   = x_req[GW-1:0];
    rd_set = (x_desc.rd_from_req && !x_desc.rd_scatter) ? (N'(1) << x_rj) : c_q.mask;
    case (x_desc.wr_mode)
      WR_REQ:      wr_set = N'(1) << x_rj;
      WR_RANK_MOD: wr_set = N'(1) << member_at_rank(c_q.mask, rs_rk_q);
      default:     wr_set = c_q.mask;
    endcase
    n_el   = (!x_desc.needs_rop || x_rop.isz == 4'd0) ? 9'd256 : 9'(256 / int'(x_rop.isz));
  end

  function automatic logic [56:0] amask(logic [56:0] a, logic [56:0] base, logic [56:0] m);
    return (a & ~m) | (base & m);
  endfunction

  // next set bit at or after a position
  function automatic logic [GW:0] next_bit(logic [N-1:0] s, int from);
    for (int j = 0; j < N; j++) if (s[j] && j >= from) return {1'b1, GW'(j)};
    return '0;
  endfunction

  logic [GW:0]   fm_nx;
  logic          fm_last, rd_last, wr_last;
  logic [GW-1:0] fm;
  logic [8:0]    wexp;              // write Responses of a block
  logic [1:0]    bo;                // data beat of a write
  always_comb begin
    rd_nx   = next_bit(rd_set, int'(wj_q));
    wr_nx   = next_bit(wr_set, int'(wj_q));
    fm_nx   = next_bit(rd_set, int'(fj_q));
    fm      = fm_nx[GW-1:0];
    fm_last = 1'b1;
    rd_last = 1'b1;
    wr_last = 1'b1;
    wexp    = '0;
    for (int j = 0; j < N; j++) begin
      if (rd_set[j] && j > int'(fm)) fm_last = 1'b0;
      if (rd_set[j] && j > int'(rd_nx[GW-1:0])) rd_last = 1'b0;
      if (wr_set[j] && j > int'(wr_nx[GW-1:0])) wr_last = 1'b0;
      if (wr_set[j]) wexp = wexp + {6'd0, x_out_blks};
    end
    bo = wb_q[1:0] - 2'd1;
  end

  // job choice
  logic          dq_rdy;
  logic [DW-1:0] dq_k;
  logic          cb_v;
  logic [GW-1:0] cb_p;
  always_comb begin
    dq_rdy = 1'b0;
    dq_k   = '0;
    for (int d = DQ - 1; d >= 0; d--) begin
      if (dq_q[d].v && !dq_q[d].issued && sq_used_q[dq_q[d].port][dq_q[d].sq] == 8'd0) begin
        dq_rdy = 1'b1;
        dq_k   = DW'(d);
      end
    end
    cb_v = 1'b0;
    cb_p = '0;
    for (int i = N - 1; i >= 0; i--) begin
      int p;
      p = (int'(rr_q) + i) % N;
      if (ccnt_q[p] != '0) begin
        cb_v = 1'b1;
        cb_p = GW'(p);
      end
    end
  end

  logic x_pop;                      // Control Block taken
  assign x_pop = x_q == X_IDLE && !dq_rdy && sjn_q == '0 && cb_v;

  // response matching
  logic          rd_hit, wr_hit, st_hit;
  logic [GW-1:0] rj, wj, rd_src_exp;
  logic [1:0]    wk;
  assign rj         = rd_in.tag[GW-1:0];
  assign wj         = wr_in.tag[GW+1:2];
  assign wk         = wr_in.tag[1:0];
  assign rd_src_exp = x_desc.rd_from_req ? c_q.ports[x_rj] : c_q.ports[rj];
  assign rd_hit     = rd_in_valid && x_q == X_RW && rd_in.tag[10:9] == 2'd1 && int'(rd_in.tag[8:0]) < N &&
                      pend_q[rj] && rd_in_src == rd_src_exp;
  assign wr_hit     = wr_in_valid && x_q == X_WW && wr_in.tag[10:9] == 2'd2 && int'(wr_in.tag[8:2]) < N &&
                      wr_set[wj] && wr_in_src == c_q.ports[wj] && {1'b0, wk} < x_out_blks;
  assign st_hit     = wr_in_valid && x_q == X_SW && wr_in.tag[10:9] == 2'd3 && wr_in_src == sp_q;
  assign rd_in_ready = 1'b1;
  assign wr_in_ready = 1'b1;

  // LANES reduction lanes
  logic [63:0]   f_y [LANES];
  logic [2047:0] f_img;
  logic [3:0]    f_em;
  always_comb begin
    f_img = {sd_q[fm][3], sd_q[fm][2], sd_q[fm][1], sd_q[fm][0]};
    f_em  = '0;
    for (int j = 0; j < N; j++) if (rd_set[j]) f_em = f_em | se_q[j];
    for (int l = 0; l < LANES; l++) begin
      int i, ib;
      logic [63:0] x;
      logic [1:0]  fn;
      logic [7:0]  r8;
      i  = int'(fe_q) + l;
      ib = i * int'(x_rop.isz);
      x  = '0;
      for (int t = 0; t < 8; t++) if (ib + t < 256) x[8*t+:8] = f_img[8*(ib+t)+:8];
      fn = ffin_q ? FN_FINAL : (ffirst_q ? FN_INIT : FN_STEP);
      r8 = brand8(c_q.seed, b_q, 8'(i), ffin_q ? 8'hFF : fpos_q);
      f_y[l] = inc_alu(x_rop, c_q.rm, r8, fn, facc_q[l], x);
    end
  end

  logic [8191:0] f_out_nx;
  logic [15:0]   f_oe_nx;
  always_comb begin
    f_out_nx = fout_q;
    f_oe_nx  = foe_q;
    for (int l = 0; l < LANES; l++) begin
      int i, ob;
      i  = int'(fe_q) + l;
      ob = i * int'(x_rop.osz);
      if (i < int'(n_el)) begin
        for (int t = 0; t < 8; t++) if (t < int'(x_rop.osz)) f_out_nx[8*(ob+t)+:8] = f_y[l][8*t+:8];
        if (f_em[(i*int'(x_rop.isz))/64]) f_oe_nx[ob/64] = 1'b1;
      end
    end
  end

  // X_CP output staging (BROADCAST, VENDOR_GATHER, VENDOR_ALLGATHER)
  logic [8191:0] cp_out;
  logic [15:0]   cp_oe;
  always_comb begin
    logic [GW-1:0] mj;
    cp_out = '0;
    cp_oe  = '0;
    mj     = '0;
    if (x_desc.kind == CK_BCAST) begin
      cp_out[2047:0] = {sd_q[x_rj][3], sd_q[x_rj][2], sd_q[x_rj][1], sd_q[x_rj][0]};
      cp_oe[3:0]     = se_q[x_rj];
    end else if (x_desc.pack_gather) begin
      for (int k = 0; k < 4; k++) begin
        if (k < int'(x_nmem)) begin
          mj = member_at_rank(c_q.mask, GW'(k));
          cp_out[2048*k+:2048] = {sd_q[mj][3], sd_q[mj][2], sd_q[mj][1], sd_q[mj][0]};
          cp_oe[4*k+:4]        = se_q[mj];
        end
      end
    end
  end

  // addresses of the current block; row steps (B8)
  logic [48:0]   in_row_blks, out_row_blks;
  logic [GW-1:0] rd_rk, rj_rk;
  logic [56:0]   in_a, rd_a, rj_a, out_a, st_a, in_step, out_step;
  always_comb begin
    in_row_blks  = (49'(x_in_blks)  * (49'(x_n) + 49'd1)) + 49'(s_n)  + 49'd1;
    out_row_blks = (49'(x_out_blks) * (49'(x_n) + 49'd1)) + 49'(s2_n) + 49'd1;
    in_step      = {in_row_blks,  8'd0};
    out_step     = {out_row_blks, 8'd0};
    rd_rk        = rank_of(c_q.mask, rd_nx[GW-1:0]);
    rj_rk        = rank_of(c_q.mask, rj);
    in_a         = amask(in_cur_q, x_base, am);
    rd_a         = x_desc.rd_scatter ? amask(in_cur_q + (57'(rd_rk) << 8), x_base, am) : in_a;
    rj_a         = x_desc.rd_scatter ? amask(in_cur_q + (57'(rj_rk) << 8), x_base, am) : in_a;
    out_a        = amask(out_cur_q + {47'd0, wk_q, 8'd0}, x_base, am);
    st_a         = amask(x_base + {1'b0, c_q.soff, 8'd0}, x_base, am);
  end

  // request output
  always_comb begin
    upli_req_t      r;
    upli_origdata_t d;
    r                 = '0;
    d                 = '0;
    r.src_phys_acc_id = x_req;
    r.asi             = c_q.asi;
    r.auth_tag        = c_q.auth;
    r.meta_data       = c_q.meta;
    r.vc              = c_q.vc;
    r.len             = 6'd63;
    d.byte_en         = '1;
    d.vc              = c_q.vc;
    rq_out_valid      = 1'b0;
    rq_out_dst        = '0;
    rq_out_last       = 1'b0;
    rq_out_data       = '0;
    case (x_q)
      X_RD: begin
        r.cmd             = REQ_CMD_BLOCK_READ;
        r.dst_phys_acc_id = x_desc.rd_from_req ? x_req : 10'(rd_nx[GW-1:0]);
        r.tag             = {2'd1, 9'(rd_nx[GW-1:0])};
        r.addr            = rd_a;
        r.attr            = 8'hFF;
        rq_out_valid      = 1'b1;
        rq_out_dst        = x_desc.rd_from_req ? c_q.ports[x_rj] : c_q.ports[rd_nx[GW-1:0]];
        rq_out_last       = 1'b1;
        rq_out_data       = {1'b0, PW'(r)};
      end
      X_WR: begin
        r.cmd             = REQ_CMD_BLOCK_WRITE_FULL;
        r.dst_phys_acc_id = 10'(wr_nx[GW-1:0]);
        r.tag             = {2'd2, 7'(wr_nx[GW-1:0]), wk_q};
        r.addr            = out_a;
        r.num_beats       = 2'd3;
        d.data            = x_desc.wr_per_member ? sd_q[wr_nx[GW-1:0]][bo] : fout_q[512*{wk_q, bo}+:512];
        d.offset          = bo;
        d.last            = wb_q == 3'd4;
        d.error           = x_desc.wr_per_member ? se_q[wr_nx[GW-1:0]][bo] : foe_q[{wk_q, bo}];
        rq_out_valid      = 1'b1;
        rq_out_dst        = c_q.ports[wr_nx[GW-1:0]];
        rq_out_last       = wb_q == 3'd4;
        rq_out_data       = (wb_q == 3'd0) ? {1'b0, PW'(r)} : {1'b1, PW'(d)};
      end
      X_SH, X_SD: begin
        r.cmd             = REQ_CMD_BLOCK_WRITE_FULL;
        r.src_phys_acc_id = acc_q[sp_q];
        r.dst_phys_acc_id = acc_q[sp_q];
        r.asi             = sasi_q;
        r.auth_tag        = sauth_q;
        r.meta_data       = smeta_q;
        r.vc              = svc_q;
        r.tag             = {2'd3, 9'd0};
        r.addr            = sa_q;
        r.num_beats       = 2'd3;
        d.vc              = svc_q;
        d.data            = (wb_q == 3'd1) ? {384'd0, sd16_q} : '0;
        d.offset          = bo;
        d.last            = wb_q == 3'd4;
        rq_out_valid      = 1'b1;
        rq_out_dst        = sp_q;
        rq_out_last       = wb_q == 3'd4;
        rq_out_data       = (x_q == X_SH) ? {1'b0, PW'(r)} : {1'b1, PW'(d)};
      end
      default: ;
    endcase
  end

  logic x_fin_dq;                   // a Deallocate's status written
  logic x_fin_coll;                 // a Collective's status written
  logic x_st_err;                   // status buffer write got non-OKAY response
  logic x_fail_ev;
  assign x_fin_dq   = x_q == X_SW && st_hit && sk_q == K_DQ;
  assign x_fin_coll = x_q == X_SW && st_hit && sk_q == K_COLL;
  assign x_st_err   = x_q == X_SW && st_hit && wr_in.status != WRRSP_STATUS_OKAY;
  assign x_fail_ev  = (x_fin_coll && !sok_q) || x_st_err;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      x_q       <= X_IDLE;
      c_q       <= '0;
      cp_q      <= '0;
      rr_q      <= '0;
      xx_q      <= '0;
      yy_q      <= '0;
      b_q       <= '0;
      rs_rk_q   <= '0;
      in_cur_q  <= '0;
      out_cur_q <= '0;
      in_row_q  <= '0;
      out_row_q <= '0;
      term_q    <= 1'b0;
      ev_q      <= 1'b0;
      ew_q      <= 1'b0;
      est_q     <= '0;
      eacc_q    <= '0;
      eaddr_q   <= '0;
      pend_q    <= '0;
      wj_q      <= '0;
      wk_q      <= '0;
      wb_q      <= '0;
      wn_q      <= '0;
      sk_q      <= K_SJ;
      sa_q      <= '0;
      sd16_q    <= '0;
      sp_q      <= '0;
      sasi_q    <= '0;
      svc_q     <= '0;
      sauth_q   <= '0;
      smeta_q   <= '0;
      sdq_q     <= '0;
      sok_q     <= 1'b0;
      fout_q    <= '0;
      foe_q     <= '0;
      fe_q      <= '0;
      fj_q      <= '0;
      ffirst_q  <= 1'b1;
      ffin_q    <= 1'b0;
      fpos_q    <= '0;
      coll_cnt  <= '0;
      fail_cnt  <= '0;
      stray_cnt <= '0;
      for (int l = 0; l < LANES; l++) facc_q[l] <= '0;
    end else begin
      if (i_sj && a_code != 4'd0 && x_fail_ev) fail_cnt <= sat_inc(sat_inc(fail_cnt));
      else if ((i_sj && a_code != 4'd0) || x_fail_ev) fail_cnt <= sat_inc(fail_cnt);
      if ((rd_in_valid && !rd_hit && rd_in.last) || (wr_in_valid && !wr_hit && !st_hit))
        stray_cnt <= sat_inc(stray_cnt);
      case (x_q)
        X_IDLE: begin
          wb_q <= '0;
          if (dq_rdy) begin
            sk_q    <= K_DQ;
            sdq_q   <= dq_k;
            sa_q    <= {dq_q[dq_k].sa, 8'd0};
            sd16_q  <= 128'h80;
            sp_q    <= dq_q[dq_k].port;
            sasi_q  <= dq_q[dq_k].asi;
            sauth_q <= dq_q[dq_k].auth;
            smeta_q <= dq_q[dq_k].meta;
            svc_q   <= dq_q[dq_k].vc;
            x_q     <= X_SH;
          end else if (sjn_q != '0) begin
            sk_q    <= K_SJ;
            sa_q    <= {sj_q[sjr_q].sa, 8'd0};
            sd16_q  <= sj_q[sjr_q].inv ? {1'b1, 35'd0, sj_q[sjr_q].code, 88'd0} : {120'd0, 4'h8, sj_q[sjr_q].code};
            sp_q    <= sj_q[sjr_q].port;
            sasi_q  <= sj_q[sjr_q].asi;
            sauth_q <= sj_q[sjr_q].auth;
            smeta_q <= sj_q[sjr_q].meta;
            svc_q   <= sj_q[sjr_q].vc;
            x_q     <= X_SH;
          end else if (cb_v) begin
            c_q  <= cbq_q[cb_p][crp_q[cb_p]];
            cp_q <= cb_p;
            rr_q <= GW'((int'(cb_p) + 1) % N);
            x_q  <= X_LOAD;
          end
        end
        X_LOAD: begin
          term_q    <= sq_de_q[cp_q][c_q.sq];
          ev_q      <= 1'b0;
          ew_q      <= 1'b0;
          est_q     <= '0;
          eacc_q    <= '0;
          eaddr_q   <= '0;
          xx_q      <= '0;
          yy_q      <= '0;
          b_q       <= '0;
          rs_rk_q   <= '0;
          in_cur_q  <= x_base + {1'b0, c_q.ioff, 8'd0};
          in_row_q  <= x_base + {1'b0, c_q.ioff, 8'd0};
          out_cur_q <= x_base + {1'b0, c_q.ooff, 8'd0};
          out_row_q <= x_base + {1'b0, c_q.ooff, 8'd0};
          pend_q    <= rd_set;
          wj_q      <= '0;
          x_q       <= sq_de_q[cp_q][c_q.sq] ? X_FIN : X_RD;
        end
        X_RD: begin
          if (rq_out_ready) begin
            wj_q <= rd_nx[GW-1:0] + GW'(1);
            if (rd_last) x_q <= X_RW;
          end
        end
        X_RW: begin
          if (rd_hit) begin
            if (rd_in.status != 4'd0 && !ev_q) begin
              ev_q    <= 1'b1;
              ew_q    <= 1'b0;
              est_q   <= rd_in.status;
              eacc_q  <= x_desc.rd_from_req ? x_req : 10'(rj);
              eaddr_q <= rj_a;
            end
            if (rd_in.last) pend_q[rj] <= 1'b0;
          end
          if (pend_q == '0) begin
            fe_q     <= '0;
            fj_q     <= '0;
            ffirst_q <= 1'b1;
            ffin_q   <= 1'b0;
            fpos_q   <= '0;
            fout_q   <= '0;
            foe_q    <= '0;
            x_q      <= ev_q ? X_FIN : x_desc.needs_rop ? X_RED : X_CP;
          end
        end
        X_CP: begin
          fout_q <= cp_out;
          foe_q  <= cp_oe;
          wj_q   <= '0;
          wk_q   <= '0;
          wb_q   <= '0;
          x_q    <= X_WR;
        end
        X_RED: begin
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
            if (int'(fe_q) + LANES >= int'(n_el)) begin
              wj_q <= '0;
              wk_q <= '0;
              wb_q <= '0;
              x_q  <= X_WR;
            end
          end
        end
        X_WR: begin
          if (rq_out_ready) begin
            if (wb_q != 3'd4) begin
              wb_q <= wb_q + 3'd1;
            end else begin
              wb_q <= '0;
              if ({1'b0, wk_q} != x_out_blks - 3'd1) begin
                wk_q <= wk_q + 2'd1;
              end else begin
                wk_q <= '0;
                wj_q <= wr_nx[GW-1:0] + GW'(1);
                if (wr_last) begin
                  wn_q <= '0;
                  x_q  <= X_WW;
                end
              end
            end
          end
        end
        X_WW: begin
          if (wr_hit) begin
            wn_q <= wn_q + 9'd1;
            if (wr_in.status != 4'd0 && !ev_q) begin
              ev_q    <= 1'b1;
              ew_q    <= 1'b1;
              est_q   <= wr_in.status;
              eacc_q  <= 10'(wj);
              eaddr_q <= amask(out_cur_q + {47'd0, wk, 8'd0}, x_base, am);
            end
          end
          if (wn_q == wexp) x_q <= X_NB;
        end
        X_NB: begin
          if (ev_q || (xx_q == x_n && yy_q == y_n)) begin
            x_q <= X_FIN;
          end else if (sq_de_q[cp_q][c_q.sq]) begin
            term_q <= 1'b1;
            x_q    <= X_FIN;
          end else begin
            b_q     <= b_q + 32'd1;
            rs_rk_q <= ({1'b0, rs_rk_q} + (GW+1)'(1) == x_nmem) ? '0 : rs_rk_q + GW'(1);
            pend_q  <= rd_set;
            wj_q    <= '0;
            x_q     <= X_RD;
            if (xx_q == x_n) begin
              xx_q      <= '0;
              yy_q      <= yy_q + 32'd1;
              in_cur_q  <= in_row_q + in_step;
              in_row_q  <= in_row_q + in_step;
              out_cur_q <= out_row_q + out_step;
              out_row_q <= out_row_q + out_step;
            end else begin
              xx_q      <= xx_q + 32'd1;
              in_cur_q  <= in_cur_q  + {46'd0, x_in_blks,  8'd0};
              out_cur_q <= out_cur_q + {46'd0, x_out_blks, 8'd0};
            end
          end
        end
        X_FIN: begin
          sk_q    <= K_COLL;
          sa_q    <= st_a;
          sp_q    <= cp_q;
          sasi_q  <= c_q.asi;
          sauth_q <= c_q.auth;
          smeta_q <= c_q.meta;
          svc_q   <= c_q.vc;
          sok_q   <= !term_q && !ev_q;
          sd16_q  <= {!ev_q || term_q, ev_q, 34'd0, term_q ? 4'd3 : 4'd0, 7'd0, ew_q, est_q, 2'd0, eacc_q,
                      7'd0, ev_q ? eaddr_q : 57'd0};
          wb_q    <= '0;
          x_q     <= X_SH;
        end
        X_SH: if (rq_out_ready) begin
          wb_q <= 3'd1;
          x_q  <= X_SD;
        end
        X_SD: if (rq_out_ready) begin
          wb_q <= wb_q + 3'd1;
          if (wb_q == 3'd4) x_q <= X_SW;
        end
        default: begin   // X_SW
          if (st_hit) begin
            if (sk_q == K_COLL && sok_q && wr_in.status == WRRSP_STATUS_OKAY) coll_cnt <= sat_inc(coll_cnt);
            x_q <= X_IDLE;
          end
        end
      endcase
    end
  end

  // read data store (no reset: written before it is read)
  always_ff @(posedge clk) begin
    if (rd_hit) begin
      sd_q[rj][rd_in.offset] <= rd_in.data;
      se_q[rj][rd_in.offset] <= rd_in.data_error;
    end
    if (x_q == X_LOAD || x_q == X_NB) begin
      for (int j = 0; j < N; j++) se_q[j] <= '0;
    end
  end

  // ------------------------------------------------------------------ queues and Submission Queue state
  logic [N-1:0][63:0][7:0] used_d;
  logic [N-1:0][7:0]       free_d;
  logic [N-1:0]            c_push, c_pop;
  always_comb begin
    used_d = sq_used_q;
    free_d = free_q;
    if (i_queue) used_d[g_q][a_sq] = used_d[g_q][a_sq] + 8'd1;
    if (x_fin_coll) used_d[sp_q][c_q.sq] = used_d[sp_q][c_q.sq] - 8'd1;
    if (i_alloc) free_d[g_q] = free_d[g_q] - a_n;
    if (x_fin_dq && !dq_q[sdq_q].dof)
      free_d[dq_q[sdq_q].port] = free_d[dq_q[sdq_q].port] + sq_quota_q[dq_q[sdq_q].port][dq_q[sdq_q].sq];
    c_push = '0;
    c_pop  = '0;
    if (i_queue) c_push[g_q] = 1'b1;
    if (x_pop) c_pop[cb_p] = 1'b1;
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      sq_al_q    <= '0;
      sq_de_q    <= '0;
      sq_quota_q <= '0;
      sq_used_q  <= '0;
      for (int p = 0; p < N; p++) free_q[p] <= 8'(CBQ);
      cwp_q      <= '0;
      crp_q      <= '0;
      ccnt_q     <= '0;
      sjw_q      <= '0;
      sjr_q      <= '0;
      sjn_q      <= '0;
      dq_q       <= '0;
    end else begin
      sq_used_q <= used_d;
      free_q    <= free_d;
      if (i_alloc) begin
        sq_al_q[g_q][a_sq]    <= 1'b1;
        sq_quota_q[g_q][a_sq] <= a_n;
      end
      if (i_dealloc) begin
        sq_de_q[g_q][a_sq] <= 1'b1;
        dq_q[a_dq] <= '{v: 1'b1, issued: 1'b0, dof: h_q.addr[22], port: g_q, sq: a_sq, sa: cbd_q[56:8],
                        asi: h_q.asi, auth: h_q.auth_tag, meta: h_q.meta_data, vc: h_q.vc};
      end
      if (x_q == X_IDLE && dq_rdy) dq_q[dq_k].issued <= 1'b1;
      if (x_fin_dq) begin
        dq_q[sdq_q].v                         <= 1'b0;
        sq_de_q[dq_q[sdq_q].port][dq_q[sdq_q].sq] <= 1'b0;
        if (!dq_q[sdq_q].dof) sq_al_q[dq_q[sdq_q].port][dq_q[sdq_q].sq] <= 1'b0;
      end
      // Control Block Queues
      for (int p = 0; p < N; p++) begin
        if (c_push[p]) cwp_q[p] <= (int'(cwp_q[p]) == CBQ - 1) ? '0 : cwp_q[p] + CW'(1);
        if (c_pop[p]) crp_q[p] <= (int'(crp_q[p]) == CBQ - 1) ? '0 : crp_q[p] + CW'(1);
        ccnt_q[p] <= ccnt_q[p] + (CW+1)'(c_push[p]) - (CW+1)'(c_pop[p]);
      end
      // status jobs
      if (i_sj) sjw_q <= (int'(sjw_q) == SJ - 1) ? '0 : sjw_q + SJW'(1);
      if (x_q == X_IDLE && !dq_rdy && sjn_q != '0) sjr_q <= (int'(sjr_q) == SJ - 1) ? '0 : sjr_q + SJW'(1);
      sjn_q <= sjn_q + (SJW+1)'(i_sj) - (SJW+1)'(x_q == X_IDLE && !dq_rdy && sjn_q != '0);
    end
  end

  // queue storage (no reset)
  always_ff @(posedge clk) begin
    if (i_queue) begin
      cbq_q[g_q][cwp_q[g_q]] <= '{sq: a_sq, base: h_q.addr[56:22], ctype: cbd_q[15:8], len: cbd_q[39:16],
                                  rop: cbd_q[46:40], rm: cbd_q[50:48], ioff: cbd_q[64+:48], ooff: cbd_q[128+:48],
                                  soff: cbd_q[192+:48], xs: cbd_q[256+:32], ys: cbd_q[288+:32],
                                  ss: cbd_q[320+:32], seed: cbd_q[352+:32], ss2: cbd_q[384+:32], mask: mask_q,
                                  ports: port_q, asi: h_q.asi, auth: h_q.auth_tag, meta: h_q.meta_data,
                                  vc: h_q.vc};
    end
    if (i_sj) begin
      sj_q[sjw_q] <= '{sa: is_invoke ? a_sa[56:8] : cbd_q[56:8], port: g_q, inv: is_invoke, code: a_code,
                       asi: h_q.asi, auth: h_q.auth_tag, meta: h_q.meta_data, vc: h_q.vc};
    end
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      a_hdr_first  : assert (!(i_q == I_IDLE && rq_in_valid) || !in_is_data);
      a_data_beats : assert (!(i_q == I_DATA && rq_in_valid) || in_is_data);
      a_bc_cmd     : assert (!(i_q == I_ACT) || is_alloc || is_dealloc || is_invoke);
      // a port's queue never holds more Control Blocks than its allocated entries (B3)
      a_cbq_room   : assert (!i_queue || int'(ccnt_q[g_q]) < CBQ);
      a_sq_used    : assert (!x_fin_coll || sq_used_q[sp_q][c_q.sq] != 8'd0);
      a_fold       : assert (!(x_q == X_RED && !ffin_q) || fm_nx[GW]);
    end
  end
`endif
endmodule
