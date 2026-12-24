// TL transmit: UPLI beats -> 64-byte TL flits (spec 5.1-5.9).
//
// Control HFs are packed like the Python TlTxPacker with
// PackerConfig(rsp_in_order=True, send_init=True) and TxCredits gating
// (docs/design/tl_m5.md):
//   1. Initial-Credit-Release-Complete message at the first control slot after the
//      initial credit returns have all been sent;
//   2. requests in order at ascending sectors, compressed on a Tx address-cache hit,
//      otherwise uncompressed (CLOAD=1 into the round-robin way for commands that
//      have a compressed form);
//   3. responses in arrival order at the first free legal position (read responses
//      above the previous read response), compressed when the status is OKAY;
//   4. FC fields in the sectors left over.
// The swap rule and MANDATORY NOP follow 5.1.1. Data HFs are prepared ahead in a
// small HF queue, so a steady stream leaves at one flit per cycle.
// AUTH (UALinkSec authentication, 5.1.1, 8.5.7.6): a control HF carries at most 4 requests /
// responses and none when it shares its flit with a swapped data HF; the upper HF of its flit is
// the AuthTags HF (the UPLI auth_tag of each item, lowest sector first, tag 0 in the low bytes).
module tl_tx
  import ualink_pkg::*;
#(
    parameter int REQ_DEPTH     = 8,    // request headers (>= 4)
    parameter int ORIG_DEPTH    = 16,   // OrigData beats
    parameter int RSP_DEPTH     = 16,   // responses (>= 8)
    parameter int RD_DEPTH      = 16,   // read-response data beats
    parameter int ROW_BITS      = 4,    // address cache rows = 2**ROW_BITS (DSTACCID mod rows)
    parameter int CNT_W         = 10,   // credit counter width
    // credits this TL's Rx advertises at reset (returned as pool credits)
    parameter int INIT_REQ_CMD  = 8,
    parameter int INIT_RSP_CMD  = 8,
    parameter int INIT_REQ_DATA = 16,
    parameter int INIT_RSP_DATA = 16,
    parameter bit SEND_INIT       = 1'b1, // send Initial Credit Release Complete
    parameter int RSP_BACKLOG     = 8,    // this many responses waiting: keep 3 sectors for them, not 2
    parameter bit AUTH            = 1'b0, // authentication mode: AuthTags HFs
    parameter bit CACHE_BY_SRC    = 1'b0, // CS 5.5: 0 = DSTACCID (Acc Tx), 1 = SRCACCID (Switch Tx)
    parameter bit SHARED_DATA_BUF = 1'b0, // CS 5.8: advertise Shared Data Buffer mode in INIT_CREDIT_DONE
    parameter bit USE_ADDR_CACHE  = 1'b1, // CS 5.10 backoff: enable compressed address cache
    parameter int MAX_UNC_REQ     = 2,    // CS 5.10 backoff caps per control HF
    parameter int MAX_CMP_REQ     = 4,
    parameter int MAX_UNC_RSP     = 4,
    parameter int MAX_CMP_RSP     = 8,
    parameter int MAX_FC          = 8,
    parameter int FC_WAIT         = 4     // a credit waits for at most this many control HFs without its field
) (
    input  logic           clk,
    input  logic           rst_n,
    // from the local Originator
    input  logic           req_valid,
    output logic           req_ready,
    input  upli_req_t      req,
    input  logic           orig_valid,
    output logic           orig_ready,
    input  upli_origdata_t orig,
    // from the local Completer
    input  logic           rdrsp_valid,
    output logic           rdrsp_ready,
    input  upli_rdrsp_t    rdrsp,
    input  logic           wrrsp_valid,
    output logic           wrrsp_ready,
    input  upli_wrrsp_t    wrrsp,
    // credits granted by the peer (decoded by the local tl_rx) / freed by the local tl_rx
    input  tl_fc_add_t     fc_add,
    input  tl_cr_ret_t     cr_ret,
    input  logic           peer_shared_data, // CS 5.8: peer advertised Shared Data Buffer mode
    // TL flits to the DL (flit_ready also gates the start of the next control slot)
    output logic           flit_valid,
    input  logic           flit_ready,
    output logic [511:0]   flit,
    output logic           flit_m0,
    output logic           flit_m1
);
  localparam int ROWS = 1 << ROW_BITS;
  localparam logic [255:0] POISON_HF = {248'b0, MSG_DATA_POISONED};
  localparam logic [255:0] INIT_HF   = {247'b0, SHARED_DATA_BUF, MSG_INIT_CREDIT_DONE};

  // ------------------------------------------------------------------ queue entries
  typedef struct packed {
    tl_unc_req_t         unc;      // POOL / CLOAD / CWAY filled in when placed
    tl_cmp_req_t         cmp;      // POOL / CWAY filled in when placed
    logic                cmp_cmd;  // the command has a compressed form (Table 5-33)
    logic                cmp_ok;   // compressible apart from the cache hit (Table 5-32)
    logic [36:0]         hi;       // ReqAddr[56:20]
    logic [ROW_BITS-1:0] row;      // DSTACCID mod rows
    logic [2:0]          nbeats;   // OrigData beats (0 = none)
    logic                be;       // a byte-enable HF follows the data
    logic [1:0]          chunk0;   // ReqAddr[7:6]
    logic [1:0]          vc;
    logic [63:0]         atag;     // AuthTag (AUTH)
  } txq_req_t;

  typedef struct packed {
    tl_unc_rsp_t unc;     // POOL filled in when placed
    logic [31:0] cmp;     // compressed form; POOL ([14] in every layout) filled in when placed
    logic        cmp_ok;  // OKAY status: compressible (Tables 5-36 / 5-39)
    logic        is_rd;
    logic [2:0]  nbeats;  // read data beats (0 for write responses)
    logic [1:0]  vc;
    logic [63:0] atag;    // AuthTag (AUTH)
  } txq_rsp_t;

  typedef struct packed {
    logic [511:0] data;
    logic [63:0]  byte_en;
    logic         err;
  } txq_beat_t;

  typedef struct packed {
    logic       is_req;   // 1: OrigData source, 0: read-response data source
    logic [2:0] nbeats;
    logic       be;
    logic [1:0] chunk0;
  } seg_t;

  typedef struct packed {
    logic [255:0] hf;
    logic         m;
  } dhf_t;

  // ------------------------------------------------------------------ UPLI -> queue entries
  /* verilator lint_off UNUSEDSIGNAL */
  function automatic txq_req_t mk_req(upli_req_t r);
    txq_req_t   q;
    req_data_e  kind;
    logic [3:0] c;
    logic       is_rd;
    kind  = req_cmd_data_kind(r.cmd);
    c     = req_cmd_to_cmp(r.cmd);
    is_rd = (kind == REQ_DATA_NONE);
    q              = '0;
    q.unc.ftype    = FTYPE_UNC_REQ;
    q.unc.cmd      = r.cmd;
    q.unc.vchan    = r.vc;
    q.unc.asi      = r.asi;
    q.unc.tag      = r.tag;
    q.unc.attr     = r.attr;
    q.unc.len      = r.len;
    q.unc.metadata = r.meta_data;
    q.unc.addr     = r.addr[56:2];
    q.unc.srcaccid = r.src_phys_acc_id;
    q.unc.dstaccid = r.dst_phys_acc_id;
    q.unc.numbeats = r.num_beats;
    q.cmp.ftype    = FTYPE_CMP_REQ;
    q.cmp.cmd      = c[2:0];
    q.cmp.vchan    = r.vc;
    q.cmp.asi      = r.asi;
    q.cmp.tag      = r.tag;
    q.cmp.len      = r.len[5:4];
    q.cmp.metadata = r.meta_data[2:0];
    q.cmp.addr     = r.addr[19:6];
    q.cmp.srcaccid = r.src_phys_acc_id;
    q.cmp.dstaccid = r.dst_phys_acc_id;
    q.cmp_cmd      = c[3];
    // Table 5-32: 64..256 bytes, 64-byte aligned within one 256-byte block, default
    // ATTR, 3-bit metadata, writes carrying exactly the beats the length implies
    q.cmp_ok       = c[3] && (r.len[3:0] == 4'hF) && (r.addr[5:0] == 6'd0)
                     && ({1'b0, r.addr[7:6]} + {1'b0, r.len[5:4]} <= 3'd3)
                     && (r.attr == (is_rd ? 8'hFF : 8'h00)) && (r.meta_data[7:3] == 5'd0)
                     && (is_rd || r.num_beats == r.len[5:4]);
    q.hi           = r.addr[56:20];
    q.row          = CACHE_BY_SRC ? r.src_phys_acc_id[ROW_BITS-1:0] : r.dst_phys_acc_id[ROW_BITS-1:0];
    q.nbeats       = (kind == REQ_DATA_WRITE || kind == REQ_DATA_ATOMIC) ? {1'b0, r.num_beats} + 3'd1 : 3'd0;
    q.be           = req_cmd_has_be(r.cmd);
    q.chunk0       = r.addr[7:6];
    q.vc           = r.vc;
    q.atag         = AUTH ? r.auth_tag : 64'b0;
    return q;
  endfunction

  function automatic logic [31:0] cmp_rsp(logic is_rd, logic single, logic [1:0] rsptype, logic [1:0] vc,
                                          logic [10:0] tag, logic [9:0] dst, logic [1:0] len,
                                          logic [1:0] offset, logic last);
    logic blk;
    logic inc;
    blk = (rsptype == RSP_TYPE_INFO_BLOCK);
    inc = (rsptype == RSP_TYPE_INFO_COLLECTIVE);
    if (is_rd && single) begin
      if (blk) return tl_cmp_rsp_sb_blk_t'{ftype: FTYPE_CMP_RSP_SB_BLK, vchan: vc, tag: tag, pool: 1'b0,
                                           dstaccid: dst, offset: offset, last: last, spare: 1'b0};
      return tl_cmp_rsp_sb_t'{ftype: FTYPE_CMP_RSP_SB, vchan: vc, tag: tag, pool: 1'b0, dstaccid: dst,
                              offset: offset, last: last, inc: inc};
    end
    if (blk) return tl_cmp_rsp_mb_blk_t'{ftype: FTYPE_CMP_RSP_MB_BLK, vchan: vc, tag: tag, pool: 1'b0,
                                         dstaccid: dst, len: len, rd_wr: is_rd, spare: 1'b0};
    return tl_cmp_rsp_mb_t'{ftype: FTYPE_CMP_RSP_MB, vchan: vc, tag: tag, pool: 1'b0, dstaccid: dst,
                            len: len, rd_wr: is_rd, inc: inc};
  endfunction

  function automatic txq_rsp_t mk_rdrsp(upli_rdrsp_t b);
    txq_rsp_t q;
    logic     single;
    single = (b.num_beats == 2'd0) && (b.offset != 2'd0 || !b.last);
    q              = '0;
    q.unc.ftype    = FTYPE_UNC_RSP;
    q.unc.vchan    = b.vc;
    q.unc.tag      = b.tag;
    q.unc.len      = b.num_beats;
    q.unc.offset   = single ? b.offset : 2'd0;
    q.unc.status   = b.status;
    q.unc.rd_wr    = 1'b1;
    q.unc.last     = single ? b.last : 1'b1;
    q.unc.srcaccid = b.src_phys_acc_id;
    q.unc.dstaccid = b.dst_phys_acc_id;
    q.unc.rsptype  = b.rsp_type;
    q.cmp    = cmp_rsp(1'b1, single, b.rsp_type, b.vc, b.tag, b.dst_phys_acc_id, b.num_beats, b.offset, b.last);
    q.cmp_ok = (b.status == 4'd0) && (b.rsp_type != 2'b01);
    q.is_rd  = 1'b1;
    q.nbeats = {1'b0, b.num_beats} + 3'd1;
    q.vc     = b.vc;
    q.atag   = AUTH ? b.auth_tag : 64'b0;
    return q;
  endfunction

  function automatic txq_rsp_t mk_wrrsp(upli_wrrsp_t w);
    txq_rsp_t q;
    q              = '0;
    q.unc.ftype    = FTYPE_UNC_RSP;
    q.unc.vchan    = w.vc;
    q.unc.tag      = w.tag;
    q.unc.status   = w.status;
    q.unc.srcaccid = w.src_phys_acc_id;
    q.unc.dstaccid = w.dst_phys_acc_id;
    q.unc.rsptype  = w.rsp_type;
    q.cmp    = cmp_rsp(1'b0, 1'b0, w.rsp_type, w.vc, w.tag, w.dst_phys_acc_id, 2'd0, 2'd0, 1'b0);
    q.cmp_ok = (w.status == 4'd0) && (w.rsp_type != 2'b01);
    q.vc     = w.vc;
    q.atag   = AUTH ? w.auth_tag : 64'b0;
    return q;
  endfunction
  /* verilator lint_on UNUSEDSIGNAL */

  // UPLI fields the TL does not carry (one port, UPLI pool is UPLI-local; auth_tag without AUTH)
  logic unused;
  assign unused = ^{req.port_id, req.auth_tag, req.pool, orig.port_id, orig.offset, orig.last, orig.vc,
                    orig.pool, rdrsp.port_id, rdrsp.auth_tag, rdrsp.pool, wrrsp.port_id, wrrsp.auth_tag,
                    wrrsp.pool};

  // ------------------------------------------------------------------ input queues
  localparam int RQ_CW = $clog2(REQ_DEPTH + 1);
  localparam int SQ_CW = $clog2(RSP_DEPTH + 1);

  txq_req_t [3:0]   reqw;
  logic [RQ_CW-1:0] req_cnt;
  logic [RQ_CW-1:0] req_space;
  logic [2:0]       req_pop;
  txq_rsp_t [7:0]   rspw;
  logic [SQ_CW-1:0] rsp_cnt;
  logic [SQ_CW-1:0] rsp_space;
  logic [3:0]       rsp_pop;

  /* verilator lint_off PINCONNECTEMPTY */
  ualink_mfifo #(.W($bits(txq_req_t)), .DEPTH(REQ_DEPTH), .NIN(1), .NOUT(4)) u_reqq (
      .clk, .rst_n, .in_valid(req_valid && req_ready), .in_data(mk_req(req)), .space(req_space),
      .overflow(), .out_data(reqw), .count(req_cnt), .pop(req_pop)
  );
  assign req_ready = (req_space != '0);

  txq_beat_t origf_out;
  txq_beat_t origf_out1;
  logic      origf_v;
  logic      origf_v1;
  logic [1:0] orig_pop;
  ualink_fifo #(.W($bits(txq_beat_t)), .DEPTH(ORIG_DEPTH)) u_origf (
      .clk, .rst_n, .in_valid(orig_valid), .in_ready(orig_ready), .in_data({orig.data, orig.byte_en, orig.error}),
      .out_valid(origf_v), .out_data(origf_out), .out_valid1(origf_v1), .out_data1(origf_out1),
      .pop(orig_pop), .count()
  );

  // Responses: the first beat of each read response and each write response share one
  // queue in arrival order (a read and a write arriving together: read first).
  logic [1:0] rd_rem_q;
  logic       rd_is_hdr;
  logic       rd_take;
  logic       wr_take;
  logic       rddf_in_ready;
  assign rd_is_hdr   = (rd_rem_q == 2'd0);
  assign rdrsp_ready = rddf_in_ready && (!rd_is_hdr || rsp_space >= SQ_CW'(2));
  assign wrrsp_ready = (rsp_space >= SQ_CW'(2));
  assign rd_take     = rdrsp_valid && rdrsp_ready;
  assign wr_take     = wrrsp_valid && wrrsp_ready;
  always_ff @(posedge clk) begin
    if (!rst_n) rd_rem_q <= '0;
    else if (rd_take) rd_rem_q <= rd_is_hdr ? rdrsp.num_beats : rd_rem_q - 2'd1;
  end

  ualink_mfifo #(.W($bits(txq_rsp_t)), .DEPTH(RSP_DEPTH), .NIN(2), .NOUT(8)) u_rspq (
      .clk, .rst_n, .in_valid({wr_take, rd_take && rd_is_hdr}), .in_data({mk_wrrsp(wrrsp), mk_rdrsp(rdrsp)}),
      .space(rsp_space), .overflow(), .out_data(rspw), .count(rsp_cnt), .pop(rsp_pop)
  );

  txq_beat_t rddf_out;
  txq_beat_t rddf_out1;
  logic      rddf_v;
  logic      rddf_v1;
  logic [1:0] rdd_pop;
  ualink_fifo #(.W($bits(txq_beat_t)), .DEPTH(RD_DEPTH)) u_rddf (
      .clk, .rst_n, .in_valid(rd_take), .in_ready(rddf_in_ready), .in_data({rdrsp.data, 64'b0, rdrsp.data_error}),
      .out_valid(rddf_v), .out_data(rddf_out), .out_valid1(rddf_v1), .out_data1(rddf_out1),
      .pop(rdd_pop), .count()
  );
  /* verilator lint_on PINCONNECTEMPTY */

  // ------------------------------------------------------------------ state
  typedef logic [CR_CLASSES-1:0][CR_KEYS-1:0][CNT_W-1:0] cr_arr_t;
  cr_arr_t                    cr_q;     // credits granted by the peer
  cr_arr_t                    ret_q;    // credits still to return
  logic                       init_q;   // Init-Credit-Done still to send
  logic [3:0]                 fc_age_q; // control HFs sent since credits wait that none of them returned in full
  logic [ROWS-1:0][3:0][36:0] tag_q;    // Tx address cache
  logic [ROWS-1:0][3:0]       val_q;
  logic [ROWS-1:0][1:0]       ptr_q;    // round-robin victim per row
  logic [3:0]                 req_out_q;  // 5.7 rate limits: outstanding items
  logic [3:0]                 rsp_out_q;
  logic [7:0]                 pend_q;   // data HFs decided but not yet sent
  logic                       hold_q;   // control HF latched, waiting for its first data HF
  logic [255:0]               lo_q;
  logic                       fv_q;

  // pool credits of a class waiting at which a sector is kept for them: half of what this TL advertised, so
  // the peer gets them back before it runs dry
  typedef logic [CR_CLASSES-1:0][CNT_W-1:0] cr_low_t;
  function automatic cr_low_t fc_low();
    cr_low_t t;
    for (int c = 0; c < CR_CLASSES; c++) t[c] = CNT_W'(1);
    if (INIT_REQ_CMD > 3) t[CR_REQ_CMD] = CNT_W'(INIT_REQ_CMD / 2);
    if (INIT_RSP_CMD > 3) t[CR_RSP_CMD] = CNT_W'(INIT_RSP_CMD / 2);
    if (INIT_REQ_DATA > 3) t[CR_REQ_DATA] = CNT_W'(INIT_REQ_DATA / 2);
    if (INIT_RSP_DATA > 3) t[CR_RSP_DATA] = CNT_W'(INIT_RSP_DATA / 2);
    return t;
  endfunction
  localparam cr_low_t FC_LOW = fc_low();
  // control HFs that carry the initial credits: one field each, at most 7 CMD and 31 data credits per class
  function automatic int init_hfs();
    int n;
    n = (INIT_REQ_CMD + 6) / 7;
    if ((INIT_RSP_CMD + 6) / 7 > n) n = (INIT_RSP_CMD + 6) / 7;
    if ((INIT_REQ_DATA + 30) / 31 > n) n = (INIT_REQ_DATA + 30) / 31;
    if ((INIT_RSP_DATA + 30) / 31 > n) n = (INIT_RSP_DATA + 30) / 31;
    return n;
  endfunction
  localparam int INIT_HFS = init_hfs();
  logic [CNT_W-1:0] init_hf_q;   // control HFs of the initial credits still to send
  logic fc_left;             // this control HF has no room for the field of some waiting key

  // flit sequencing decisions (driven below)
  logic out_free;
  logic ctrl_slot;
  logic emit_hold;
  logic emit_data;
  logic can_decide;
  logic decide_msg;
  logic decide_ctrl;
  logic swap;
  logic fast_first;

  logic [3:0] cur_req;
  logic [3:0] cur_rsp;
  logic [3:0] allow_req;
  logic [3:0] allow_rsp;
  assign cur_req   = (req_out_q == '0) ? '0 : req_out_q - 4'd1;
  assign cur_rsp   = (rsp_out_q == '0) ? '0 : rsp_out_q - 4'd1;
  assign allow_req = 4'd4 - cur_req;
  assign allow_rsp = 4'd8 - cur_rsp;

  // ------------------------------------------------------------------ control HF builder
  logic [255:0]              ctrl;
  logic                      ctrl_any;   // any field placed (items or FC)
  logic [2:0]                c_nreq;
  logic [3:0]                c_nrsp;
  logic [7:0]                c_hfs;      // data HFs implied
  logic [7:0]                seg_v;      // data segment, indexed by start sector
  seg_t [7:0]                seg_d;
  cr_arr_t                   cr_use;
  cr_arr_t                   ret_use;
  logic [3:0]                ld_v;
  logic [3:0][ROW_BITS-1:0]  ld_row;
  logic [3:0][1:0]           ld_way;
  logic [3:0][36:0]          ld_hi;
  logic                      msg_due;
  logic [255:0]              auth_hf;    // AuthTags HF of this control HF (AUTH)
  logic [3:0]                c_items;

  always_comb begin
    logic [7:0]   used;
    logic         stop;
    int           n_unc_req;
    int           n_cmp_req;
    int           n_unc_rsp;
    int           n_cmp_rsp;
    int           min_start;
    int           rd_min;
    int           reserve;
    int           start;
    int           n;
    int           k;
    int           nf;
    int           nz;
    int           idx;
    logic [4:0]   take;
    logic         hitv;
    logic [1:0]   hitw;
    logic [1:0]   vict;
    logic [36:0]  tg;
    logic         vv;
    logic         iscmp;
    logic         cload;
    logic         pool;
    cr_arr_t      cr;
    tl_unc_req_t  ur;
    tl_cmp_req_t  cq;
    tl_unc_rsp_t  us;
    logic [31:0]  cs;
    tl_fc_nop_t   fc;
    logic [7:0]   enc;
    logic [7:0]   at_v;
    logic [7:0][63:0] at_s;
    int           ai;
    int           wr_min;
    logic [CNT_W:0] pool_data;
    logic [CNT_W-1:0] take_own;
    logic         has_cr;
    int           fc_full;      // FC fields that return every waiting key once
    int           fc_rsv;       // sectors kept for FC fields

    ctrl      = '0;
    at_v      = '0;
    at_s      = '0;
    auth_hf   = '0;
    used      = '0;
    c_nreq    = '0;
    c_nrsp    = '0;
    c_hfs     = '0;
    seg_v     = '0;
    seg_d     = '0;
    cr        = cr_q;
    ret_use   = '0;
    ld_v      = '0;
    ld_row    = '0;
    ld_way    = '0;
    ld_hi     = '0;
    n_unc_req = 0;
    n_cmp_req = 0;
    n_unc_rsp = 0;
    n_cmp_rsp = 0;
    min_start = 0;
    rd_min    = 0;
    wr_min    = 0;
    pool_data = '0;
    take_own  = '0;
    has_cr    = 1'b0;

    // ---- credit returns must not starve behind a stream of items (CS 2.7.8, 9.5): keep one sector once half
    // of a class's advertised pool credits wait, and a sector for every field after FC_WAIT control HFs
    nf = 0;
    for (int c = 0; c < CR_CLASSES; c++) begin
      nz = 0;
      for (int kk = 0; kk < CR_KEYS; kk++) if (ret_q[c][kk] != '0) nz++;
      if (nz > nf) nf = nz;
    end
    if (nf > MAX_FC) nf = MAX_FC;
    fc_rsv = 0;
    for (int c = 0; c < CR_CLASSES; c++) if (ret_q[c][0] >= FC_LOW[c]) fc_rsv = 1;
    if (int'(fc_age_q) >= FC_WAIT) fc_rsv = nf;
    fc_full = nf;

    // ---- requests: in order, ascending sectors, stop at the first that cannot go; no item before the
    // Initial Credit Release Complete message (CS 5.8)
    reserve = (int'(rsp_cnt) >= RSP_BACKLOG) ? 3 : 2;     // sectors kept for waiting responses
    if (int'(rsp_cnt) < reserve) reserve = int'(rsp_cnt);
    if (int'(allow_rsp) < reserve) reserve = int'(allow_rsp);
    stop = 1'b0;
    for (int i = 0; i < 4; i++) begin
      if (!stop && !init_q && i < int'(req_cnt) && i < int'(allow_req)) begin
        // Tx cache lookup; loads by earlier requests of this control HF are visible
        hitv = 1'b0;
        hitw = '0;
        vict = ptr_q[reqw[i].row];
        for (int w = 0; w < 4; w++) begin
          tg = tag_q[reqw[i].row][w];
          vv = val_q[reqw[i].row][w];
          for (int j = 0; j < i; j++) begin
            if (ld_v[j] && ld_row[j] == reqw[i].row && ld_way[j] == 2'(w)) begin
              tg = ld_hi[j];
              vv = 1'b1;
            end
          end
          if (vv && tg == reqw[i].hi && !hitv) begin
            hitv = 1'b1;
            hitw = 2'(w);
          end
        end
        for (int j = 0; j < i; j++) begin
          if (ld_v[j] && ld_row[j] == reqw[i].row) vict = vict + 2'd1;
        end
        iscmp = USE_ADDR_CACHE && reqw[i].cmp_ok && hitv;
        cload = USE_ADDR_CACHE && !iscmp && reqw[i].cmp_cmd;
        n     = iscmp ? 2 : 4;
        // credits: the request's VC first, then pool (CS 5.8 Shared Data Buffer pools REQ_DATA[0]+RSP_DATA[0])
        k    = 1 + int'(reqw[i].vc);
        pool = !(cr[CR_REQ_CMD][k] >= 1 && cr[CR_REQ_DATA][k] >= CNT_W'(reqw[i].nbeats));
        if (pool) k = 0;
        pool_data = {1'b0, cr[CR_REQ_DATA][0]} + (peer_shared_data ? {1'b0, cr[CR_RSP_DATA][0]} : {(CNT_W+1){1'b0}});
        has_cr    = pool ? (cr[CR_REQ_CMD][0] >= 1 && pool_data >= (CNT_W+1)'(reqw[i].nbeats))
                         : (cr[CR_REQ_CMD][k] >= 1 && cr[CR_REQ_DATA][k] >= CNT_W'(reqw[i].nbeats));
        start = (n == 4) ? ((min_start == 0) ? 0 : (min_start <= 4) ? 4 : -1)
                         : ((min_start <= 6) ? min_start : -1);
        if ((n == 4 && n_unc_req >= MAX_UNC_REQ) || (n == 2 && n_cmp_req >= MAX_CMP_REQ)) stop = 1'b1;
        else if (8 - $countones(used) - n < reserve + fc_rsv) stop = 1'b1;
        else if (!has_cr) stop = 1'b1;
        else if (start < 0) stop = 1'b1;
        else if (AUTH && (swap || n_unc_req + n_cmp_req >= 4)) stop = 1'b1;
        else begin
          at_v[start] = 1'b1;
          at_s[start] = reqw[i].atag;
          if (iscmp) begin
            cq      = reqw[i].cmp;
            cq.pool = pool;
            cq.cway = hitw;
            ctrl[32*start +: 64] = cq;
            n_cmp_req++;
          end else begin
            ur       = reqw[i].unc;
            ur.pool  = pool;
            ur.cload = cload;
            ur.cway  = cload ? vict : 2'd0;
            ctrl[32*start +: 128] = ur;
            n_unc_req++;
          end
          for (int q = 0; q < 8; q++) if (q >= start && q < start + n) used[q] = 1'b1;
          cr[CR_REQ_CMD][k]  = cr[CR_REQ_CMD][k] - CNT_W'(1);
          if (pool && peer_shared_data) begin
            take_own = (cr[CR_REQ_DATA][0] >= CNT_W'(reqw[i].nbeats)) ? CNT_W'(reqw[i].nbeats) : cr[CR_REQ_DATA][0];
            cr[CR_REQ_DATA][0] = cr[CR_REQ_DATA][0] - take_own;
            cr[CR_RSP_DATA][0] = cr[CR_RSP_DATA][0] - (CNT_W'(reqw[i].nbeats) - take_own);
          end else begin
            cr[CR_REQ_DATA][k] = cr[CR_REQ_DATA][k] - CNT_W'(reqw[i].nbeats);
          end
          if (cload) begin
            ld_v[i]   = 1'b1;
            ld_row[i] = reqw[i].row;
            ld_way[i] = vict;
            ld_hi[i]  = reqw[i].hi;
          end
          if (reqw[i].nbeats != '0) begin
            seg_v[start] = 1'b1;
            seg_d[start] = '{is_req: 1'b1, nbeats: reqw[i].nbeats, be: reqw[i].be, chunk0: reqw[i].chunk0};
            c_hfs = c_hfs + {4'b0, reqw[i].nbeats, 1'b0} + {7'b0, reqw[i].be};
          end
          c_nreq    = c_nreq + 3'd1;
          min_start = start + n;
        end
      end
    end

    // ---- responses: arrival order, first free legal position, stop at the first misfit
    stop = 1'b0;
    for (int i = 0; i < 8; i++) begin
      if (!stop && !init_q && i < int'(rsp_cnt) && i < int'(allow_rsp)) begin
        n    = rspw[i].cmp_ok ? 1 : 2;
        k    = 1 + int'(rspw[i].vc);
        pool = !(cr[CR_RSP_CMD][k] >= 1 && cr[CR_RSP_DATA][k] >= CNT_W'(rspw[i].nbeats));
        if (pool) k = 0;
        pool_data = {1'b0, cr[CR_RSP_DATA][0]} + (peer_shared_data ? {1'b0, cr[CR_REQ_DATA][0]} : {(CNT_W+1){1'b0}});
        has_cr    = pool ? (cr[CR_RSP_CMD][0] >= 1 && pool_data >= (CNT_W+1)'(rspw[i].nbeats))
                         : (cr[CR_RSP_CMD][k] >= 1 && cr[CR_RSP_DATA][k] >= CNT_W'(rspw[i].nbeats));
        // read responses stay in ascending sectors (data FIFO order); under AUTH write responses too (CS 8.5.6)
        start = -1;
        for (int q = 7; q >= 0; q--) begin
          if ((!rspw[i].is_rd || q >= rd_min) && (!(AUTH && !rspw[i].is_rd) || q >= wr_min)) begin
            if (n == 1 && !used[q]) start = q;
            if (n == 2 && (q % 2) == 0 && !used[q] && !used[q+1]) start = q;
          end
        end
        if (!has_cr) stop = 1'b1;
        else if ((n == 1 && n_cmp_rsp >= MAX_CMP_RSP) || (n == 2 && n_unc_rsp >= MAX_UNC_RSP)) stop = 1'b1;
        else if (start < 0 || 8 - $countones(used) - n < fc_rsv) stop = 1'b1;
        else if (AUTH && (swap || n_unc_req + n_cmp_req + n_unc_rsp + n_cmp_rsp >= 4)) stop = 1'b1;
        else begin
          at_v[start] = 1'b1;
          at_s[start] = rspw[i].atag;
          if (n == 1) begin
            cs     = rspw[i].cmp;
            cs[14] = pool;
            ctrl[32*start +: 32] = cs;
            used[start] = 1'b1;
            n_cmp_rsp++;
          end else begin
            us      = rspw[i].unc;
            us.pool = pool;
            ctrl[32*start +: 64] = us;
            used[start]   = 1'b1;
            used[start+1] = 1'b1;
            n_unc_rsp++;
          end
          cr[CR_RSP_CMD][k]  = cr[CR_RSP_CMD][k] - CNT_W'(1);
          if (pool && peer_shared_data) begin
            take_own = (cr[CR_RSP_DATA][0] >= CNT_W'(rspw[i].nbeats)) ? CNT_W'(rspw[i].nbeats) : cr[CR_RSP_DATA][0];
            cr[CR_RSP_DATA][0] = cr[CR_RSP_DATA][0] - take_own;
            cr[CR_REQ_DATA][0] = cr[CR_REQ_DATA][0] - (CNT_W'(rspw[i].nbeats) - take_own);
          end else begin
            cr[CR_RSP_DATA][k] = cr[CR_RSP_DATA][k] - CNT_W'(rspw[i].nbeats);
          end
          if (rspw[i].is_rd) begin
            rd_min       = start + 1;
            seg_v[start] = 1'b1;
            seg_d[start] = '{is_req: 1'b0, nbeats: rspw[i].nbeats, be: 1'b0, chunk0: 2'd0};
            c_hfs = c_hfs + {4'b0, rspw[i].nbeats, 1'b0};
          end else if (AUTH) begin
            wr_min = start + n;
          end
          c_nrsp = c_nrsp + 4'd1;
        end
      end
    end

    // ---- FC fields in the free sectors: field f carries each class's f-th non-zero key
    if (nf > 8 - $countones(used)) nf = 8 - $countones(used);
    idx = 0;
    for (int s = 0; s < 8; s++) begin
      if (!used[s] && idx < nf) begin
        fc       = '0;
        fc.ftype = FTYPE_FC_NOP;
        for (int c = 0; c < CR_CLASSES; c++) begin
          nz = 0;
          for (int kk = 0; kk < CR_KEYS; kk++) begin
            if (ret_q[c][kk] != '0) begin
              if (nz == idx) begin
                take = (c < 2) ? ((ret_q[c][kk] > CNT_W'(7)) ? 5'd7 : 5'(ret_q[c][kk]))
                               : ((ret_q[c][kk] > CNT_W'(31)) ? 5'd31 : 5'(ret_q[c][kk]));
                ret_use[c][kk] = CNT_W'(take);
                // Table 5-40: t = 0 pool, 1 VC
                enc = (c < 2) ? {2'b0, kk != 0, 2'(kk == 0 ? 0 : kk - 1), 3'(take)}
                              : {kk != 0, 2'(kk == 0 ? 0 : kk - 1), 5'(take)};
                case (c)
                  0:       fc.req_cmd  = enc[5:0];
                  1:       fc.rsp_cmd  = enc[5:0];
                  2:       fc.req_data = enc;
                  default: fc.rsp_data = enc;
                endcase
              end
              nz++;
            end
          end
        end
        ctrl[32*s +: 32] = fc;
        used[s] = 1'b1;
        idx++;
      end
    end

    fc_left = (nf < fc_full);

    for (int c = 0; c < CR_CLASSES; c++)
      for (int kk = 0; kk < CR_KEYS; kk++) cr_use[c][kk] = cr_q[c][kk] - cr[c][kk];

    ai = 0;
    for (int s = 0; s < 8; s++) begin
      if (at_v[s] && ai < 4) begin
        auth_hf[64*ai +: 64] = at_s[s];
        ai++;
      end
    end
    c_items  = {1'b0, c_nreq} + c_nrsp;
    ctrl_any = (used != '0);
    msg_due  = SEND_INIT && init_q && init_hf_q == '0;
  end

  // ------------------------------------------------------------------ data HFs, prepared ahead
  localparam int DQ_CW = $clog2(8 + 1);
  seg_t           seg;
  logic [4:0]     seg_cnt;
  logic           seg_pop;
  dhf_t [1:0]     dq_out;
  logic [DQ_CW-1:0] dq_cnt;
  logic [DQ_CW-1:0] dq_space;
  logic [3:0]     dq_push;
  dhf_t [3:0]     dq_in;
  logic [1:0]     dq_pop;
  logic [3:0]     cv_v;       // HFs the converter makes this cycle (lane 0 first)
  dhf_t [1:0]     dv;         // next two data HFs: queued ones, then the converter's (bypass)
  logic [DQ_CW:0] avail;      // data HFs available to a flit this cycle
  logic [1:0]     take;       // data HFs the flit built this cycle uses

  /* verilator lint_off PINCONNECTEMPTY */
  ualink_mfifo #(.W($bits(seg_t)), .DEPTH(16), .NIN(8), .NOUT(1)) u_segq (
      .clk, .rst_n, .in_valid(seg_v & {8{decide_ctrl}}), .in_data(seg_d), .space(), .overflow(),
      .out_data(seg), .count(seg_cnt), .pop(seg_pop)
  );
  ualink_mfifo #(.W($bits(dhf_t)), .DEPTH(8), .NIN(4), .NOUT(2)) u_dq (
      .clk, .rst_n, .in_valid(dq_push), .in_data(dq_in), .space(dq_space), .overflow(),
      .out_data(dq_out), .count(dq_cnt), .pop(dq_pop)
  );
  /* verilator lint_on PINCONNECTEMPTY */

  logic [2:0]   bidx_q;      // beat index within the head segment
  logic         half_q;      // the lower half of the head beat already left (fast first HF)
  logic [255:0] be_acc_q;    // byte-enable HF being assembled
  txq_beat_t    src;
  /* verilator lint_off UNUSEDSIGNAL */  // byte_en: two-beat conversion skips byte-enable segments
  txq_beat_t    src1;        // the beat after src (FIFO look-ahead)
  /* verilator lint_on UNUSEDSIGNAL */
  logic         src_v;
  logic         src_v1;
  logic         in_beats;
  logic         conv_beat;   // convert the head beat ...
  logic         conv_two;    // ... and the next beat of the same segment
  logic         conv_be;
  logic [1:0]   chunk;
  logic [2:0]   bnext;

  // One or two beats per cycle (two only within a segment without byte enables), so the
  // HF queue builds slack while a control HF is sent and line rate survives half-beat
  // realignments.
  assign src       = seg.is_req ? origf_out : rddf_out;
  assign src1      = seg.is_req ? origf_out1 : rddf_out1;
  assign src_v     = seg.is_req ? origf_v : rddf_v;
  assign src_v1    = seg.is_req ? origf_v1 : rddf_v1;
  assign in_beats  = (bidx_q < seg.nbeats);
  assign conv_beat = (seg_cnt != '0) && in_beats && src_v && dq_space >= DQ_CW'(2);
  assign conv_two  = conv_beat && !seg.be && (bidx_q + 3'd1 < seg.nbeats) && src_v1 && dq_space >= DQ_CW'(4);
  assign conv_be   = (seg_cnt != '0) && !in_beats && dq_space >= DQ_CW'(1);
  assign chunk     = seg.chunk0 + bidx_q[1:0];
  assign bnext     = bidx_q + (conv_two ? 3'd2 : 3'd1);
  assign seg_pop   = (conv_beat && bnext == seg.nbeats && !seg.be) || conv_be;
  assign orig_pop  = (conv_beat && seg.is_req) ? (conv_two ? 2'd2 : 2'd1) : 2'd0;
  assign rdd_pop   = (conv_beat && !seg.is_req) ? (conv_two ? 2'd2 : 2'd1) : 2'd0;

  always_comb begin
    dhf_t lo0;
    dhf_t hi0;
    dhf_t lo1;
    dhf_t hi1;
    lo0   = '{hf: src.err ? POISON_HF : src.data[255:0], m: src.err};
    hi0   = '{hf: src.err ? POISON_HF : src.data[511:256], m: src.err};
    lo1   = '{hf: src1.err ? POISON_HF : src1.data[255:0], m: src1.err};
    hi1   = '{hf: src1.err ? POISON_HF : src1.data[511:256], m: src1.err};
    dq_in = '0;
    cv_v  = '0;
    if (conv_be) begin
      dq_in[0] = '{hf: be_acc_q, m: 1'b0};
      cv_v     = 4'b0001;
    end else if (conv_beat) begin
      if (half_q) begin
        dq_in = {dhf_t'('0), hi1, lo1, hi0};
        cv_v  = conv_two ? 4'b0111 : 4'b0001;
      end else begin
        dq_in = {hi1, lo1, hi0, lo0};
        cv_v  = conv_two ? 4'b1111 : 4'b0011;
      end
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      bidx_q   <= '0;
      be_acc_q <= '0;
      half_q   <= 1'b0;
    end else begin
      if (conv_beat) half_q <= 1'b0;
      if (fast_first) half_q <= 1'b1;
      if (seg_pop) bidx_q <= '0;
      else if (conv_beat) bidx_q <= bnext;
      if (conv_beat && seg.is_req && seg.be) begin
        for (int c = 0; c < 4; c++) begin
          if (2'(c) == chunk) be_acc_q[64*c +: 64] <= src.byte_en;
          else if (bidx_q == '0) be_acc_q[64*c +: 64] <= '0;
        end
      end
    end
  end

  // Bypass: a flit may use the converter's HFs in the cycle they are made; the HF queue
  // keeps only what is left over.
  assign avail = {1'b0, dq_cnt} + (DQ_CW + 1)'($countones(cv_v));
  always_comb begin
    dv[0] = (dq_cnt != '0) ? dq_out[0] : dq_in[0];
    dv[1] = (dq_cnt >= DQ_CW'(2)) ? dq_out[1] : (dq_cnt == DQ_CW'(1)) ? dq_in[0] : dq_in[1];
  end
  always_comb begin
    logic [1:0] from_q;
    logic [1:0] from_cv;
    from_q  = (dq_cnt >= DQ_CW'(take)) ? take : 2'(dq_cnt);
    from_cv = take - from_q;
    dq_pop  = from_q;
    // converter lanes not used by the flit go to the queue
    dq_push = cv_v & ~((from_cv == 2'd2) ? 4'b0011 : (from_cv == 2'd1) ? 4'b0001 : 4'b0000);
  end

  // Fast first HF: a control HF decided with nothing pending takes its first data HF
  // (the lower half of its first segment's first beat) straight from the source FIFO;
  // the converter is idle then, and later sends only the upper half of that beat.
  /* verilator lint_off UNUSEDSIGNAL */  // only the source / first-beat fields are used
  seg_t      f_seg;
  txq_beat_t f_src;
  /* verilator lint_on UNUSEDSIGNAL */
  logic      f_src_v;
  always_comb begin
    f_seg = '0;
    for (int q = 7; q >= 0; q--) if (seg_v[q]) f_seg = seg_d[q];
  end
  assign f_src      = f_seg.is_req ? origf_out : rddf_out;
  assign f_src_v    = f_seg.is_req ? origf_v : rddf_v;
  assign fast_first = decide_ctrl && !swap && c_hfs != '0 && f_src_v && !(AUTH && c_items != '0);

  // ------------------------------------------------------------------ flit sequencing
  assign out_free    = !fv_q || flit_ready;
  assign ctrl_slot   = !hold_q && pend_q <= 8'd1;
  assign swap        = (pend_q == 8'd1);
  assign emit_hold   = out_free && hold_q && avail >= (DQ_CW + 1)'(1);
  assign emit_data   = out_free && !hold_q && pend_q >= 8'd2 && avail >= (DQ_CW + 1)'(2);
  assign can_decide  = out_free && flit_ready && ctrl_slot && (!swap || avail >= (DQ_CW + 1)'(1));
  assign decide_msg  = can_decide && msg_due;
  assign decide_ctrl = can_decide && !msg_due && (ctrl_any || swap);

  assign req_pop = decide_ctrl ? c_nreq : 3'd0;
  assign rsp_pop = decide_ctrl ? c_nrsp : 4'd0;
  assign take    = emit_data ? 2'd2 : (emit_hold || ((decide_msg || decide_ctrl) && swap)) ? 2'd1 : 2'd0;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      for (int c = 0; c < CR_CLASSES; c++) begin
        for (int kk = 0; kk < CR_KEYS; kk++) begin
          cr_q[c][kk]  <= '0;
          ret_q[c][kk] <= '0;
        end
      end
      ret_q[CR_REQ_CMD][0]  <= CNT_W'(INIT_REQ_CMD);
      ret_q[CR_RSP_CMD][0]  <= CNT_W'(INIT_RSP_CMD);
      ret_q[CR_REQ_DATA][0] <= CNT_W'(INIT_REQ_DATA);
      ret_q[CR_RSP_DATA][0] <= CNT_W'(INIT_RSP_DATA);
      init_q    <= SEND_INIT;
      fc_age_q  <= '0;
      init_hf_q <= CNT_W'(INIT_HFS);
      val_q     <= '0;
      ptr_q     <= '0;
      req_out_q <= '0;
      rsp_out_q <= '0;
      pend_q    <= '0;
      hold_q    <= 1'b0;
      lo_q      <= '0;
      fv_q      <= 1'b0;
      flit      <= '0;
      flit_m0   <= 1'b0;
      flit_m1   <= 1'b0;
    end else begin
      // credits: granted by the peer / to be returned
      for (int c = 0; c < CR_CLASSES; c++) begin
        for (int kk = 0; kk < CR_KEYS; kk++) begin
          cr_q[c][kk]  <= cr_q[c][kk] + CNT_W'(fc_add[c][kk]) - (decide_ctrl ? cr_use[c][kk] : '0);
          ret_q[c][kk] <= ret_q[c][kk] + CNT_W'(cr_ret[c][kk]) - (decide_ctrl ? ret_use[c][kk] : '0);
        end
      end

      if (fv_q && flit_ready) fv_q <= 1'b0;

      if (emit_hold) begin
        flit    <= {dv[0].hf, lo_q};
        flit_m0 <= 1'b0;
        flit_m1 <= dv[0].m;
        fv_q    <= 1'b1;
        hold_q  <= 1'b0;
        pend_q  <= pend_q - 8'd1;
      end

      if (emit_data) begin
        flit      <= {dv[1].hf, dv[0].hf};
        flit_m0   <= dv[0].m;
        flit_m1   <= dv[1].m;
        fv_q      <= 1'b1;
        pend_q    <= pend_q - 8'd2;
        req_out_q <= cur_req;
        rsp_out_q <= cur_rsp;
      end

      if (decide_msg) begin
        flit      <= {swap ? dv[0].hf : 256'b0, INIT_HF};
        flit_m0   <= 1'b1;
        flit_m1   <= swap && dv[0].m;
        fv_q      <= 1'b1;
        pend_q    <= swap ? 8'd0 : pend_q;
        init_q    <= 1'b0;
        req_out_q <= cur_req;
        rsp_out_q <= cur_rsp;
      end

      if (decide_ctrl) begin
        if (init_hf_q != '0) init_hf_q <= init_hf_q - CNT_W'(1);
        if (!fc_left) fc_age_q <= '0;
        else if (int'(fc_age_q) < FC_WAIT) fc_age_q <= fc_age_q + 4'd1;
        req_out_q <= cur_req + {1'b0, c_nreq};
        rsp_out_q <= cur_rsp + c_nrsp;
        for (int i = 0; i < 4; i++) begin
          if (ld_v[i]) begin
            tag_q[ld_row[i]][ld_way[i]] <= ld_hi[i];
            val_q[ld_row[i]][ld_way[i]] <= 1'b1;
            ptr_q[ld_row[i]]            <= ld_way[i] + 2'd1;
          end
        end
        if (swap) begin
          flit    <= {dv[0].hf, ctrl};
          flit_m0 <= 1'b0;
          flit_m1 <= dv[0].m;
          fv_q    <= 1'b1;
          pend_q  <= c_hfs;
        end else if (AUTH && c_items != '0) begin
          flit    <= {auth_hf, ctrl};  // AuthTags HF
          flit_m0 <= 1'b0;
          flit_m1 <= 1'b0;
          fv_q    <= 1'b1;
          pend_q  <= c_hfs;
        end else if (fast_first) begin
          flit    <= {f_src.err ? POISON_HF : f_src.data[255:0], ctrl};
          flit_m0 <= 1'b0;
          flit_m1 <= f_src.err;
          fv_q    <= 1'b1;
          pend_q  <= c_hfs - 8'd1;
        end else if (c_hfs != '0) begin
          lo_q   <= ctrl;           // the upper HF is the first data HF of this control HF
          hold_q <= 1'b1;
          pend_q <= c_hfs;
        end else begin
          flit    <= {256'b0, ctrl};  // MANDATORY NOP
          flit_m0 <= 1'b0;
          flit_m1 <= 1'b0;
          fv_q    <= 1'b1;
        end
      end
    end
  end

  assign flit_valid = fv_q;

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      a_one_action : assert ($onehot0({emit_hold, emit_data, decide_msg, decide_ctrl}));
      a_dq_has_decided : assert (8'(dq_cnt) <= pend_q);
      a_fast_idle : assert (!fast_first || (seg_cnt == '0 && dq_cnt == '0 && !half_q));
    end
  end
`endif
endmodule
