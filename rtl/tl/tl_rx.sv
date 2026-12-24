// TL receive (M5): 64-byte TL flits -> UPLI beats at line rate (spec 5.1-5.9).
// AUTH: the upper HF next to a control HF with requests / responses (not swapped) is the
// AuthTags HF; tag k goes to the k-th item from the lowest sector (UPLI auth_tag).
//
// No back-pressure on flits (5.7: the receiver keeps up); flit_ready is always 1.
//   Stage 0  registers the flit.
//   Stage 1  handles the whole flit in one cycle: lower/upper HF roles (as the Python
//            RxDecoder), every field of a control HF (uncompressed and compressed
//            requests and responses, FC fields), the Rx address cache (CLOAD loads and
//            compressed lookups, in sector order, Table 5-23), the 5.7 rate limits.
//            Headers go to multi-write queues (these replace the 5.7 catch buffers),
//            data HFs to an HF queue, one data segment per item to a segment queue.
//   Stage 2  walks the data HFs, one 64-byte beat per cycle (plus the byte-enable HF in
//            the same cycle as the last beat of its request), into the OrigData queue
//            and the read-data queue.
// Queue sizes are the credits this TL advertises at reset (docs/design/tl_m5.md); a
// credit is returned on cr_ret, with the item's Pool/VC, as UPLI takes the item / beat.
// Credits granted by the peer (FC fields) leave on fc_add for the local tl_tx.
//
// Any error is fatal (5.3): from the cycle after its detection (err != 0) until reset (also a link reset, ras_notes A11) nothing leaves any
// more, no item, beat, message or credit, and received flits are ignored (tl_notes 17).
module tl_rx
  import ualink_pkg::*;
#(
    parameter int ROW_BITS = 4,    // Rx address cache rows = 2**ROW_BITS (DSTACCID mod rows)
    parameter int REQ_Q    = 8,    // request headers  = Request CMD credits    (power of 2)
    parameter int RSP_Q    = 8,    // responses        = Response CMD credits   (power of 2)
    parameter int REQ_DATA = 16,   // OrigData beats   = Request Data credits   (power of 2)
    parameter int RSP_DATA     = 16,   // read-data beats  = Response Data credits  (power of 2)
    parameter bit AUTH         = 1'b0, // authentication mode: AuthTags HFs
    parameter bit CACHE_BY_SRC = 1'b0,   // CS 5.5: 0 = DSTACCID (Switch Rx), 1 = SRCACCID (Acc Rx)
    parameter bit SHARED_DATA_BUF = 1'b0  // CS 5.8: Shared Data Buffer mode is advertised
) (
    input  logic                 clk,
    input  logic                 rst_n,
    // TL flits from the DL
    input  logic                 flit_valid,
    output logic                 flit_ready,
    input  logic [511:0]         flit,
    input  logic                 flit_m0,
    input  logic                 flit_m1,
    // to the local Completer
    output logic                 req_valid,
    input  logic                 req_ready,
    output upli_req_t            req,
    output logic                 orig_valid,
    input  logic                 orig_ready,
    output upli_origdata_t       orig,
    // to the local Originator
    output logic                 rdrsp_valid,
    input  logic                 rdrsp_ready,
    output upli_rdrsp_t          rdrsp,
    output logic                 wrrsp_valid,
    input  logic                 wrrsp_ready,
    output upli_wrrsp_t          wrrsp,
    // TL messages other than Data-Poisoned (one-cycle pulses; lane 0 = lower HF)
    output logic [1:0]           msg_valid,
    output logic [1:0][255:0]    msg_hf,
    // credits granted by the peer / credits freed here (to the local tl_tx)
    output tl_fc_add_t           fc_add,
    output tl_cr_ret_t           cr_ret,
    output logic                 peer_init_done,   // Initial Credit Release Complete received
    output logic                 peer_shared_data, // CS 5.8: Shared Data Buffer bit from INIT_CREDIT_DONE
    // sticky protocol errors, see ERR_* below; any of them stops the receiver until reset
    output logic [9:0]           err
);
  localparam int ERR_NOP         = 0;  // non-zero upper HF where a MANDATORY NOP is required
  localparam int ERR_FTYPE       = 1;  // illegal FTYPE or misaligned field (Table 5-2)
  localparam int ERR_CACHE       = 2;  // compressed request hit an empty Rx address-cache entry
  localparam int ERR_POISON_CTRL = 3;  // Data-Poisoned message in a control slot
  localparam int ERR_SWAP_MSG    = 4;  // message where the swapped final data HF belongs
  localparam int ERR_RATE        = 5;  // source rate limit exceeded (5.7)
  localparam int ERR_POISON      = 6;  // half-poisoned beat or poisoned byte-enable HF (5.3)
  localparam int ERR_CMD         = 7;  // reserved ReqCmd
  localparam int ERR_OVERFLOW    = 8;  // more items or beats than credits granted (5.8)
  localparam int ERR_FC_OR       = 9;  // a credit class non-zero in two FC fields of one HF (5.8)

  localparam int ROWS = 1 << ROW_BITS;
  localparam logic [63:0] ALL_BE = '1;

  typedef struct packed {
    upli_req_t r;
    logic      pool;
  } rxq_req_t;

  typedef struct packed {
    tl_unc_rsp_t r;       // compressed responses are converted to this form
    logic [63:0] atag;    // AuthTag (AUTH)
  } rxq_rsp_t;

  typedef struct packed {
    logic       is_req;
    logic [2:0] nbeats;
    logic       be;
    logic [1:0] chunk0;
    logic [1:0] vc;
    logic       pool;
  } rx_seg_t;

  typedef struct packed {
    logic [255:0] hf;
    logic         m;      // Data-Poisoned message in a data position
  } rx_dhf_t;

  typedef struct packed {
    upli_origdata_t b;
    logic           pool;
  } rxq_orig_t;

  typedef struct packed {
    logic [511:0] data;
    logic         err;
  } rx_beat_t;

  // ------------------------------------------------------------------ stage 0: flit register
  logic         fv_q;
  logic [255:0] lo_q;
  logic [255:0] up_q;
  logic         m0_q;
  logic         m1_q;
  assign flit_ready = 1'b1;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      fv_q <= 1'b0;
      lo_q <= '0;
      up_q <= '0;
      m0_q <= 1'b0;
      m1_q <= 1'b0;
    end else begin
      fv_q <= flit_valid;
      if (flit_valid) begin
        lo_q <= flit[255:0];
        up_q <= flit[511:256];
        m0_q <= flit_m0;
        m1_q <= flit_m1;
      end
    end
  end

  // ------------------------------------------------------------------ stage 1 state
  logic                       stop;       // an error was detected: nothing is forwarded until reset (5.3)
  logic                       fv;         // the registered flit is handled in this cycle
  logic [7:0]                 pend_q;     // data HFs still expected
  logic [3:0]                 req_out_q;  // 5.7 rate limits, outstanding items
  logic [3:0]                 rsp_out_q;
  logic [ROWS-1:0][3:0][36:0] tag_q;      // Rx address cache
  logic [ROWS-1:0][3:0]       val_q;
  logic [9:0]                 err_q;
  logic                       init_q;
  assign stop = err_q != '0;
  assign fv   = fv_q && !stop;

  // ------------------------------------------------------------------ control HF decode
  // Field boundaries: scan from sector 7 down; the FTYPE of a field's top sector gives its size.
  logic [7:0]      f_v;        // well-formed, non-NOP field starting at this sector
  logic [7:0][3:0] f_ft;
  logic            d_err_ftype;
  always_comb begin
    int nxt;
    int n;
    int start;
    logic [3:0] ft;
    logic [127:0] val;
    logic bad;
    f_v         = '0;
    f_ft        = '0;
    d_err_ftype = 1'b0;
    nxt         = 7;
    ft          = '0;
    n           = 1;
    start       = 0;
    val         = '0;
    bad         = 1'b0;
    for (int s = 7; s >= 0; s--) begin
      if (s == nxt) begin
        ft  = lo_q[32*s+28 +: 4];
        n   = int'(ftype_sectors(ft));
        bad = (n == 0);
        if (bad) n = 1;
        start = s - n + 1;
        if (start < 0 || (start % n) != 0) begin
          bad   = 1'b1;
          start = s;
          n     = 1;
        end
        if (bad) d_err_ftype = 1'b1;          // a malformed field is dropped
        val = '0;
        for (int k = 0; k < 4; k++) begin
          if (k < n) val[32*k +: 32] = lo_q[32*(start+k) +: 32];
        end
        if (!bad && val != '0) begin
          f_v[start]  = 1'b1;
          f_ft[start] = ft;
        end
        nxt = start - 1;
      end
    end
  end

  // compressed response -> uncompressed form (no SrcAccID, OKAY status: Tables 5-34..5-39)
  /* verilator lint_off UNUSEDSIGNAL */
  function automatic tl_unc_rsp_t norm_rsp(logic [3:0] ft, logic [63:0] v);
    tl_unc_rsp_t        u;
    tl_cmp_rsp_sb_t     sb;
    tl_cmp_rsp_mb_t     mb;
    sb = v[31:0];
    mb = v[31:0];
    u  = '0;
    if (ft == FTYPE_UNC_RSP) begin
      u = v;
    end else begin
      u.ftype    = FTYPE_UNC_RSP;
      u.vchan    = sb.vchan;
      u.tag      = sb.tag;
      u.pool     = sb.pool;
      u.dstaccid = sb.dstaccid;
      if (ft == FTYPE_CMP_RSP_SB || ft == FTYPE_CMP_RSP_SB_BLK) begin
        u.offset = sb.offset;
        u.last   = sb.last;
        u.rd_wr  = 1'b1;
      end else begin
        u.len    = mb.rd_wr ? mb.len : 2'd0;
        u.rd_wr  = mb.rd_wr;
        u.last   = mb.rd_wr;
      end
      if (ft == FTYPE_CMP_RSP_SB_BLK || ft == FTYPE_CMP_RSP_MB_BLK) u.rsptype = RSP_TYPE_INFO_BLOCK;
      else u.rsptype = sb.inc ? RSP_TYPE_INFO_COLLECTIVE : RSP_TYPE_INFO_UNICAST;
    end
    return u;
  endfunction
  /* verilator lint_on UNUSEDSIGNAL */

  // per-field results, indexed by start sector
  logic [7:0]             q_req_v;
  rxq_req_t [7:0]         q_req;
  logic [7:0]             q_rsp_v;
  rxq_rsp_t [7:0]         q_rsp;
  logic [7:0]             q_seg_v;
  rx_seg_t [7:0]          q_seg;
  logic [7:0]             d_hfs;      // data HFs the fields imply
  logic [2:0]             d_nreq;
  logic [3:0]             d_nrsp;
  logic                   d_err_cache;
  logic                   d_err_cmd;
  logic                   d_err_fc;
  tl_fc_add_t             d_fc;
  logic [1:0]             ld_v;       // CLOAD loads (uncompressed requests sit at sector 0 or 4)
  logic [1:0][ROW_BITS-1:0] ld_row;
  logic [1:0][1:0]        ld_way;
  logic [1:0][36:0]       ld_hi;

  /* verilator lint_off UNUSEDSIGNAL */  // FTYPE bits of the field views
  always_comb begin
    logic [383:0]  ext;
    logic [127:0]  v;
    tl_unc_req_t   ur;
    tl_cmp_req_t   cr;
    tl_unc_rsp_t   rs;
    tl_fc_nop_t    fc;
    upli_req_t     u;
    req_data_e     kind;
    logic [36:0]   hi;
    logic          hit;
    logic [ROW_BITS-1:0] row;
    logic [2:0]    nb;
    logic [5:0]    cmd;
    logic [CR_CLASSES-1:0][CR_KEYS-1:0] seen;
    logic [7:0]    raw;
    logic [4:0]    cnt;
    int            key;
    int            li;
    int            ai;

    ext         = {128'b0, lo_q};
    q_req_v     = '0;
    q_req       = '0;
    q_rsp_v     = '0;
    q_rsp       = '0;
    q_seg_v     = '0;
    q_seg       = '0;
    d_hfs       = '0;
    d_nreq      = '0;
    d_nrsp      = '0;
    d_err_cache = 1'b0;
    d_err_cmd   = 1'b0;
    d_err_fc    = 1'b0;
    d_fc        = '0;
    seen        = '0;
    ld_v        = '0;
    ld_row      = '0;
    ld_way      = '0;
    ld_hi       = '0;
    ai          = 0;

    for (int q = 0; q < 8; q++) begin
      v = ext[32*q +: 128];
      if (f_v[q]) begin
        case (f_ft[q])
          FTYPE_FC_NOP: begin
            fc = v[31:0];
            for (int c = 0; c < CR_CLASSES; c++) begin
              case (c)
                0:       raw = {2'b0, fc.req_cmd};
                1:       raw = {2'b0, fc.rsp_cmd};
                2:       raw = fc.req_data;
                default: raw = fc.rsp_data;
              endcase
              // Table 5-40: {t, vc, count}; t = 0 pool
              if (c < 2) begin
                cnt = {2'b0, raw[2:0]};
                key = raw[5] ? 1 + int'(raw[4:3]) : 0;
              end else begin
                cnt = raw[4:0];
                key = raw[7] ? 1 + int'(raw[6:5]) : 0;
              end
              if (cnt != '0) begin
                if (seen[c][key]) d_err_fc = 1'b1;
                seen[c][key] = 1'b1;
                d_fc[c][key] = d_fc[c][key] + cnt;
              end
            end
          end

          FTYPE_UNC_REQ, FTYPE_CMP_REQ: begin
            u = '0;
            if (f_ft[q] == FTYPE_UNC_REQ) begin
              ur        = v;
              cmd       = ur.cmd;
              kind      = req_cmd_data_kind(cmd);
              u.asi     = ur.asi;
              u.src_phys_acc_id = ur.srcaccid;
              u.dst_phys_acc_id = ur.dstaccid;
              u.tag     = ur.tag;
              u.num_beats = ur.numbeats;
              u.addr    = {ur.addr, 2'b00};
              u.len     = ur.len;
              u.attr    = ur.attr;
              u.meta_data = ur.metadata;
              u.vc      = ur.vchan;
              nb        = (kind == REQ_DATA_WRITE || kind == REQ_DATA_ATOMIC) ? {1'b0, ur.numbeats} + 3'd1 : 3'd0;
              q_req[q].pool = ur.pool;
              if (ur.cload) begin
                li         = (q >= 4) ? 1 : 0;
                ld_v[li]   = 1'b1;
                ld_row[li] = CACHE_BY_SRC ? ur.srcaccid[ROW_BITS-1:0] : ur.dstaccid[ROW_BITS-1:0];
                ld_way[li] = ur.cway;
                ld_hi[li]  = ur.addr[54:18];
              end
            end else begin
              cr   = v[63:0];
              cmd  = cmp_to_req_cmd(cr.cmd);
              kind = req_cmd_data_kind(cmd);
              row  = CACHE_BY_SRC ? cr.srcaccid[ROW_BITS-1:0] : cr.dstaccid[ROW_BITS-1:0];
              // Rx cache, seeing CLOAD loads of earlier requests in this control HF
              hi   = tag_q[row][cr.cway];
              hit  = val_q[row][cr.cway];
              for (int j = 0; j < 2; j++) begin
                if (ld_v[j] && ld_row[j] == row && ld_way[j] == cr.cway) begin
                  hi  = ld_hi[j];
                  hit = 1'b1;
                end
              end
              if (!hit) d_err_cache = 1'b1;
              u.asi     = cr.asi;
              u.src_phys_acc_id = cr.srcaccid;
              u.dst_phys_acc_id = cr.dstaccid;
              u.tag     = cr.tag;
              u.num_beats = (kind == REQ_DATA_NONE) ? 2'd0 : cr.len;
              u.addr    = {hi, cr.addr, 6'b0};
              u.len     = {cr.len, 4'hF};
              u.attr    = (kind == REQ_DATA_NONE) ? 8'hFF : 8'h00;
              u.meta_data = {5'b0, cr.metadata};
              u.vc      = cr.vchan;
              nb        = (kind == REQ_DATA_NONE) ? 3'd0 : {1'b0, cr.len} + 3'd1;
              q_req[q].pool = cr.pool;
            end
            u.cmd       = cmd;
            if (kind == REQ_DATA_RSVD) d_err_cmd = 1'b1;
            if (AUTH && ai < 4) u.auth_tag = up_q[64*ai +: 64];
            ai++;
            q_req_v[q]  = 1'b1;
            q_req[q].r  = u;
            if (nb != '0) begin
              q_seg_v[q] = 1'b1;
              q_seg[q]   = '{is_req: 1'b1, nbeats: nb, be: req_cmd_has_be(cmd), chunk0: u.addr[7:6],
                             vc: u.vc, pool: q_req[q].pool};
              d_hfs      = d_hfs + {4'b0, nb, 1'b0} + {7'b0, req_cmd_has_be(cmd)};
            end
            d_nreq = d_nreq + 3'd1;
          end

          default: begin  // responses (FTYPE 2, 4..7)
            rs = norm_rsp(f_ft[q], v[63:0]);
            if (rs.rsptype == 2'b01) d_err_cmd = 1'b1;  // Tables 2-15/2-18 reserved RspTypeInfo
            nb = !rs.rd_wr ? 3'd0 : ((rs.offset != '0 || !rs.last) ? 3'd1 : {1'b0, rs.len} + 3'd1);
            q_rsp_v[q] = 1'b1;
            q_rsp[q].r = rs;
            if (AUTH && ai < 4) q_rsp[q].atag = up_q[64*ai +: 64];
            ai++;
            if (nb != '0) begin
              q_seg_v[q] = 1'b1;
              q_seg[q]   = '{is_req: 1'b0, nbeats: nb, be: 1'b0, chunk0: 2'd0, vc: rs.vchan, pool: rs.pool};
              d_hfs      = d_hfs + {4'b0, nb, 1'b0};
            end
            d_nrsp = d_nrsp + 4'd1;
          end
        endcase
      end
    end
  end
  /* verilator lint_on UNUSEDSIGNAL */

  // ------------------------------------------------------------------ stage 1: HF roles
  logic       s_ctrl;       // the lower HF is a control slot
  logic       s_fields;     // ... and holds a control HF (not a message)
  logic       lo_msg;
  logic       up_msg;
  logic [1:0] dhf_push;
  rx_dhf_t [1:0] dhf_in;
  logic [7:0] pend_n;
  logic [3:0] cur_req;
  logic [3:0] cur_rsp;
  logic       s_auth;       // the upper HF is an AuthTags HF

  assign s_auth   = AUTH && s_fields && pend_q != 8'd1 && (d_nreq != '0 || d_nrsp != '0);
  assign lo_msg   = m0_q && lo_q[7:0] != MSG_DATA_POISONED;
  assign up_msg   = m1_q && up_q[7:0] != MSG_DATA_POISONED;
  assign s_ctrl   = fv && pend_q <= 8'd1;
  assign s_fields = s_ctrl && !m0_q;
  assign cur_req  = (req_out_q == '0) ? '0 : req_out_q - 4'd1;
  assign cur_rsp  = (rsp_out_q == '0) ? '0 : rsp_out_q - 4'd1;
  // only a Data-Poisoned message marks a data HF poisoned (another message in the swap
  // position is an error and is taken as plain data)
  assign dhf_in[0] = '{hf: lo_q, m: m0_q && !lo_msg};
  assign dhf_in[1] = '{hf: up_q, m: m1_q && !up_msg};

  always_comb begin
    logic [7:0] newh;
    dhf_push  = '0;
    msg_valid = '0;
    msg_hf[0] = lo_q;
    msg_hf[1] = up_q;
    pend_n    = pend_q;
    newh      = s_fields ? d_hfs : 8'd0;
    if (fv) begin
      if (s_ctrl) begin
        if (m0_q && lo_msg) msg_valid[0] = 1'b1;
        if (pend_q == 8'd1) begin               // swap: the upper HF is the last data HF
          dhf_push[1] = 1'b1;
          pend_n      = newh;
        end else if (s_auth) begin
          pend_n      = newh;
        end else if (newh != '0) begin
          if (up_msg) begin
            msg_valid[1] = 1'b1;
            pend_n       = newh;
          end else begin
            dhf_push[1] = 1'b1;
            pend_n      = newh - 8'd1;
          end
        end else begin
          if (m1_q) msg_valid[1] = 1'b1;
          pend_n = '0;
        end
      end else begin
        if (lo_msg) msg_valid[0] = 1'b1;
        else dhf_push[0] = 1'b1;
        if (up_msg) msg_valid[1] = 1'b1;
        else dhf_push[1] = 1'b1;
        pend_n = pend_q - 8'(dhf_push[0]) - 8'(dhf_push[1]);
      end
    end
  end

  // ------------------------------------------------------------------ queues
  localparam int RQ_CW = $clog2(REQ_Q + 1);
  localparam int SQ_CW = $clog2(RSP_Q + 1);
  // Shared Data Buffer mode (5.8): the peer may spend the pool data credits of both classes on either kind of
  // data, so each buffer holds all of them (tl_notes 18)
  localparam int DATA_SUM = REQ_DATA + RSP_DATA;
  localparam int RQD      = SHARED_DATA_BUF ? (1 << $clog2(DATA_SUM)) : REQ_DATA;
  localparam int RSD      = SHARED_DATA_BUF ? (1 << $clog2(DATA_SUM)) : RSP_DATA;
  localparam int OQ_CW    = $clog2(RQD + 1);
  localparam int RD_CW    = $clog2(RSD + 1);

  rxq_req_t         reqq_out;
  logic [RQ_CW-1:0] reqq_cnt;
  logic             reqq_ovf;
  rxq_rsp_t         rspq_out;
  logic [SQ_CW-1:0] rspq_cnt;
  logic             rspq_ovf;
  logic             rspq_pop;
  localparam int SEG_DEPTH = (REQ_Q + RSP_Q > 16) ? (1 << $clog2(REQ_Q + RSP_Q)) : 16;
  localparam int SEG_CW    = $clog2(SEG_DEPTH + 1);
  rx_seg_t           seg;
  logic [SEG_CW-1:0] seg_cnt;
  logic             segq_ovf;
  logic             seg_pop;
  rx_dhf_t [2:0]    dq;
  logic [3:0]       dq_cnt;
  logic             dq_ovf;
  logic [1:0]       dq_pop;
  logic [3:0]       origq_push;
  rxq_orig_t [3:0]  origq_in;
  rxq_orig_t        origq_out;
  logic [OQ_CW-1:0] origq_cnt;
  logic             origq_ovf;
  logic             rsd_push;
  logic             rsd_room;
  rx_beat_t         rsd_in;
  rx_beat_t         rsd_out;
  logic             rsd_v;
  logic             rsd_pop;
  logic [RD_CW-1:0] rsd_cnt;
  logic             shared_ovf;  // more data than the credits of both classes together

  /* verilator lint_off PINCONNECTEMPTY */
  ualink_mfifo #(.W($bits(rxq_req_t)), .DEPTH(REQ_Q), .NIN(8), .NOUT(1)) u_reqq (
      .clk, .rst_n, .in_valid(q_req_v & {8{s_fields}}), .in_data(q_req), .space(), .overflow(reqq_ovf),
      .out_data(reqq_out), .count(reqq_cnt), .pop(req_valid && req_ready)
  );
  ualink_mfifo #(.W($bits(rxq_rsp_t)), .DEPTH(RSP_Q), .NIN(8), .NOUT(1)) u_rspq (
      .clk, .rst_n, .in_valid(q_rsp_v & {8{s_fields}}), .in_data(q_rsp), .space(), .overflow(rspq_ovf),
      .out_data(rspq_out), .count(rspq_cnt), .pop(rspq_pop)
  );
  ualink_mfifo #(.W($bits(rx_seg_t)), .DEPTH(SEG_DEPTH), .NIN(8), .NOUT(1)) u_segq (
      .clk, .rst_n, .in_valid(q_seg_v & {8{s_fields}}), .in_data(q_seg), .space(), .overflow(segq_ovf),
      .out_data(seg), .count(seg_cnt), .pop(seg_pop)
  );
  ualink_mfifo #(.W($bits(rx_dhf_t)), .DEPTH(8), .NIN(2), .NOUT(3)) u_dq (
      .clk, .rst_n, .in_valid(dhf_push), .in_data(dhf_in), .space(), .overflow(dq_ovf),
      .out_data(dq), .count(dq_cnt), .pop(dq_pop)
  );
  ualink_mfifo #(.W($bits(rxq_orig_t)), .DEPTH(RQD), .NIN(4), .NOUT(1)) u_origq (
      .clk, .rst_n, .in_valid(origq_push), .in_data(origq_in), .space(), .overflow(origq_ovf),
      .out_data(origq_out), .count(origq_cnt), .pop(orig_valid && orig_ready)
  );
  ualink_fifo #(.W($bits(rx_beat_t)), .DEPTH(RSD)) u_rsd (
      .clk, .rst_n, .in_valid(rsd_push), .in_ready(rsd_room), .in_data(rsd_in),
      .out_valid(rsd_v), .out_data(rsd_out), .out_valid1(), .out_data1(),
      .pop({1'b0, rsd_pop}), .count(rsd_cnt)
  );
  /* verilator lint_on PINCONNECTEMPTY */
  assign shared_ovf = SHARED_DATA_BUF &&
                      32'(origq_cnt) + 32'(rsd_cnt) + $countones(origq_push) + 32'(rsd_push) > DATA_SUM;

  // ------------------------------------------------------------------ stage 2: data walker
  logic [2:0]          wb_q;        // beat index within the head segment
  logic [3:0][511:0]   stage_q;     // beats of a request with byte enables
  logic [3:0]          stage_bad_q;
  logic                w_last;
  logic                w_go;
  logic [511:0]        w_beat;
  logic                w_bad;
  logic [255:0]        w_be;

  assign w_last  = (wb_q + 3'd1 == seg.nbeats);
  assign w_go    = !stop && (seg_cnt != '0) && dq_cnt >= ((w_last && seg.be) ? 4'd3 : 4'd2);
  assign w_bad   = dq[0].m;
  assign w_beat  = w_bad ? '0 : {dq[1].hf, dq[0].hf};
  assign w_be    = dq[2].hf;
  assign dq_pop  = !w_go ? 2'd0 : (w_last && seg.be) ? 2'd3 : 2'd2;
  assign seg_pop = w_go && w_last;
  assign rsd_push = w_go && !seg.is_req;
  assign rsd_in   = '{data: w_beat, err: w_bad};

  always_comb begin
    logic [1:0] ch;
    ch         = '0;
    origq_push = '0;
    origq_in   = '0;
    if (w_go && seg.is_req) begin
      if (!seg.be) begin
        origq_push[0]          = 1'b1;
        origq_in[0].b.data     = w_beat;
        origq_in[0].b.byte_en  = ALL_BE;
        origq_in[0].b.offset   = wb_q[1:0];
        origq_in[0].b.last     = w_last;
        origq_in[0].b.error    = w_bad;
        origq_in[0].b.vc       = seg.vc;
        origq_in[0].pool       = seg.pool;
      end else if (w_last) begin
        // the byte-enable HF has arrived: release every beat of the request
        for (int i = 0; i < 4; i++) begin
          ch = seg.chunk0 + 2'(i);
          if (3'(i) < seg.nbeats) begin
            origq_push[i]         = 1'b1;
            origq_in[i].b.data    = (3'(i) == wb_q) ? w_beat : stage_q[i];
            origq_in[i].b.error   = (3'(i) == wb_q) ? w_bad : stage_bad_q[i];
            origq_in[i].b.byte_en = w_be[64*ch +: 64];
            origq_in[i].b.offset  = 2'(i);
            origq_in[i].b.last    = (3'(i) == wb_q);
            origq_in[i].b.vc      = seg.vc;
            origq_in[i].pool      = seg.pool;
          end
        end
      end
    end
  end

  // ------------------------------------------------------------------ UPLI outputs
  logic [2:0] ob_q;        // beat index of the head read response
  logic [2:0] o_nbeats;
  logic       o_single;
  tl_unc_rsp_t hr;
  assign hr       = rspq_out.r;
  assign o_single = (hr.offset != '0) || !hr.last;
  assign o_nbeats = o_single ? 3'd1 : {1'b0, hr.len} + 3'd1;

  assign req_valid  = (reqq_cnt != '0) && !stop;
  assign req        = reqq_out.r;
  assign orig_valid = (origq_cnt != '0) && !stop;
  assign orig       = origq_out.b;

  assign wrrsp_valid = (rspq_cnt != '0) && !hr.rd_wr && !stop;
  assign rdrsp_valid = (rspq_cnt != '0) && hr.rd_wr && rsd_v && !stop;
  assign rsd_pop     = rdrsp_valid && rdrsp_ready;
  assign rspq_pop    = (wrrsp_valid && wrrsp_ready) || (rsd_pop && ob_q + 3'd1 == o_nbeats);

  always_comb begin
    wrrsp                 = '0;
    wrrsp.src_phys_acc_id = hr.srcaccid;
    wrrsp.dst_phys_acc_id = hr.dstaccid;
    wrrsp.tag             = hr.tag;
    wrrsp.status          = hr.status;
    wrrsp.rsp_type        = hr.rsptype;
    wrrsp.vc              = hr.vchan;
    wrrsp.auth_tag        = rspq_out.atag;

    rdrsp                 = '0;
    rdrsp.src_phys_acc_id = hr.srcaccid;
    rdrsp.dst_phys_acc_id = hr.dstaccid;
    rdrsp.tag             = hr.tag;
    rdrsp.status          = hr.status;
    rdrsp.rsp_type        = hr.rsptype;
    rdrsp.vc              = hr.vchan;
    rdrsp.auth_tag        = rspq_out.atag;
    rdrsp.data            = rsd_out.data;
    rdrsp.data_error      = rsd_out.err;
    if (o_single) begin
      rdrsp.num_beats = '0;
      rdrsp.offset    = hr.offset;
      rdrsp.last      = hr.last;
    end else begin
      rdrsp.num_beats = hr.len;
      rdrsp.offset    = ob_q[1:0];
      rdrsp.last      = (ob_q + 3'd1 == o_nbeats);
    end
  end

  // credits freed as UPLI takes items / beats, with the item's Pool/VC
  tl_cr_ret_t cr_ret_q;
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      cr_ret_q <= '0;
    end else begin
      cr_ret_q <= '0;
      if (req_valid && req_ready)
        cr_ret_q[CR_REQ_CMD][reqq_out.pool ? 0 : 1 + int'(reqq_out.r.vc)] <= 2'd1;
      if (orig_valid && orig_ready)
        cr_ret_q[CR_REQ_DATA][origq_out.pool ? 0 : 1 + int'(origq_out.b.vc)] <= 2'd1;
      if (rspq_pop)
        cr_ret_q[CR_RSP_CMD][hr.pool ? 0 : 1 + int'(hr.vchan)] <= 2'd1;
      if (rsd_pop)
        cr_ret_q[CR_RSP_DATA][hr.pool ? 0 : 1 + int'(hr.vchan)] <= 2'd1;
    end
  end
  assign cr_ret = cr_ret_q;

  // ------------------------------------------------------------------ state update
  tl_fc_add_t fc_q;
  logic       shared_q;
  logic [3:0] auth_tot;
  logic       auth_pad_nz;
  assign auth_tot = {1'b0, d_nreq} + d_nrsp;
  always_comb begin
    auth_pad_nz = 1'b0;
    for (int s = 0; s < 4; s++) begin
      if (4'(s) >= auth_tot && up_q[64*s +: 64] != 64'd0) auth_pad_nz = 1'b1;
    end
  end
  assign peer_shared_data = shared_q;
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      pend_q      <= '0;
      req_out_q   <= '0;
      rsp_out_q   <= '0;
      val_q       <= '0;
      err_q       <= '0;
      init_q      <= 1'b0;
      shared_q    <= 1'b0;
      fc_q        <= '0;
      wb_q        <= '0;
      ob_q        <= '0;
      stage_bad_q <= '0;
    end else begin
      fc_q <= s_fields ? d_fc : '0;
      if (fv) begin
        pend_q    <= pend_n;
        req_out_q <= cur_req;   // one item of each kind retires per flit
        rsp_out_q <= cur_rsp;
      end
      if (s_ctrl && m0_q && !lo_msg) err_q[ERR_POISON_CTRL] <= 1'b1;
      if (s_ctrl && pend_q == 8'd1 && up_msg) err_q[ERR_SWAP_MSG] <= 1'b1;
      if (s_ctrl && pend_q == 8'd0 && (!s_fields || d_hfs == '0) && !m1_q && up_q != '0 && !s_auth)
        err_q[ERR_NOP] <= 1'b1;
      if (s_auth && auth_pad_nz) err_q[ERR_NOP] <= 1'b1;
      for (int l = 0; l < 2; l++) begin
        if (msg_valid[l] && msg_hf[l][7:0] == MSG_INIT_CREDIT_DONE) begin
          init_q   <= 1'b1;
          shared_q <= msg_hf[l][8];
        end
      end
      if (s_fields) begin
        if (d_err_ftype) err_q[ERR_FTYPE] <= 1'b1;
        if (d_err_cache) err_q[ERR_CACHE] <= 1'b1;
        if (d_err_cmd) err_q[ERR_CMD] <= 1'b1;
        if (d_err_fc) err_q[ERR_FC_OR] <= 1'b1;
        if ({1'b0, d_nreq} > 4'd4 - cur_req || d_nrsp > 4'd8 - cur_rsp) err_q[ERR_RATE] <= 1'b1;
        if (AUTH && auth_tot > 4'd4) err_q[ERR_RATE] <= 1'b1;
        if (AUTH && pend_q == 8'd1 && auth_tot != '0) err_q[ERR_FTYPE] <= 1'b1;
        req_out_q <= cur_req + {1'b0, d_nreq};
        rsp_out_q <= cur_rsp + d_nrsp;
        for (int j = 0; j < 2; j++) begin
          if (ld_v[j]) begin
            tag_q[ld_row[j]][ld_way[j]] <= ld_hi[j];
            val_q[ld_row[j]][ld_way[j]] <= 1'b1;
          end
        end
      end
      if (reqq_ovf || rspq_ovf || segq_ovf || dq_ovf || origq_ovf || (rsd_push && !rsd_room) ||
          shared_ovf)
        err_q[ERR_OVERFLOW] <= 1'b1;

      // data walker
      if (w_go) begin
        if (dq[0].m != dq[1].m) err_q[ERR_POISON] <= 1'b1;
        if (w_last && seg.be && dq[2].m) err_q[ERR_POISON] <= 1'b1;
        wb_q <= w_last ? 3'd0 : wb_q + 3'd1;
        if (seg.is_req && seg.be && !w_last) begin
          stage_q[wb_q[1:0]]     <= w_beat;
          stage_bad_q[wb_q[1:0]] <= w_bad;
        end
      end

      // read-response beats out
      if (rsd_pop) ob_q <= (ob_q + 3'd1 == o_nbeats) ? 3'd0 : ob_q + 3'd1;
    end
  end

  assign fc_add         = stop ? '0 : fc_q;
  assign err            = err_q;
  assign peer_init_done = init_q;

  // UPLI / TL fields this TL does not use (one port, no auth)
  logic unused;
  assign unused = ^{hr.ftype, hr.spare, origq_out.pool, rspq_out, f_ft};

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      a_walker_has_segment : assert (dq_cnt == '0 || seg_cnt != '0);
    end
  end
`endif
endmodule
