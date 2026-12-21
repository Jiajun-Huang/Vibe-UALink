// UALinkSec engine of one UALink port (CS 8.5.7), on the port's UPLI streams between the station's UPLI
// blocks (plaintext, a_* in / d_* out) and the TL (protected, t_* out / r_* in). The behaviour is that of
// the Python model dv/model/ualink/sec/engine.py (SecPort); interpretations in docs/spec_notes/sec_notes.md.
//
// Per peer accelerator (one UALink security resource, 8.5.7.8), separately for TX (to the peer) and RX (from
// the peer): the derived key per stream (request / read response / write response), the precomputed next
// key, the epoch, the master key in use (0 / 1) and the IV counter per stream.
//   TX engine: one transaction at a time (store and forward): collect it, AES-256-GCM it (sec_gcm), send it.
//              It also sends the KeyDerive messages: KEYROLL_REQ when cfg_threshold transactions used the
//              key (or for a key swap), and the answers the RX engine asks for.
//   RX engine: collect a transaction, check and decrypt it, pass it to the accelerator or consume it (a
//              KeyDerive message); an integrity failure drops it and stops the source (8.5.11). A KEYROLL_REQ
//              waits while the previous flow of that peer is unfinished (S6).
//   KDF:       one sec_kdf shared by all key derivations (initial keys, next keys).
// ISOLATE write responses pass unprotected (8.5.3). en = 0: plain pass-through.
// Responses find their peer through the table of outstanding request tags (8.5.1.1, S5).
module sec_port
  import ualink_pkg::*;
#(
    parameter int NPEER = 2
) (
    input  logic                  clk,
    input  logic                  rst_n,
    // ---------------- configuration (8.5.8), static while en
    input  logic                  en,
    input  logic                  cfg_enc,
    input  logic                  cfg_auth,
    input  logic                  cfg_pcrc,
    input  logic [31:0]           cfg_threshold,      // transactions per derived key
    input  logic [9:0]            cfg_acc_id,
    input  logic [9:0]            cfg_port_num,
    input  logic [NPEER-1:0]      cfg_peer_en,        // security resource in use (a peer accelerator)
    input  logic [NPEER-1:0][9:0] cfg_peer_id,
    input  logic [NPEER-1:0][9:0] cfg_peer_port,      // the port number each peer uses towards us
    input  logic [1:0][255:0]     cfg_master,         // master keys 0 / 1
    input  logic                  start,              // pulse: derive the initial keys (master key 0)
    input  logic                  swap_req,           // pulse: SW key swap (8.5.7.4.2)
    input  logic [15:0]           cfg_swap_delay,     // CS 8.5.7.4.2 swap window delay in cycles (0 = immediate)
    output logic                  ready,              // initial keys derived
    output logic [15:0]           st_rolls,           // KeyDerive flows started (TX)
    output logic [15:0]           st_swaps,           // key swaps completed (TX)
    output logic [15:0]           st_auth_fail,       // integrity failures (RX)
    output logic [NPEER-1:0]      st_failed,          // RX: source stopped
    output logic [1:0]            st_err,             // sticky: [0] unknown peer, [1] reserved tag used
    // ---------------- accelerator -> link, plaintext
    input  logic                  a_req_v,
    output logic                  a_req_r,
    input  upli_req_t             a_req,
    input  logic                  a_orig_v,
    output logic                  a_orig_r,
    input  upli_origdata_t        a_orig,
    input  logic                  a_rd_v,
    output logic                  a_rd_r,
    input  upli_rdrsp_t           a_rd,
    input  logic                  a_wr_v,
    output logic                  a_wr_r,
    input  upli_wrrsp_t           a_wr,
    // ---------------- -> TL, protected
    output logic                  t_req_v,
    input  logic                  t_req_r,
    output upli_req_t             t_req,
    output logic                  t_orig_v,
    input  logic                  t_orig_r,
    output upli_origdata_t        t_orig,
    output logic                  t_rd_v,
    input  logic                  t_rd_r,
    output upli_rdrsp_t           t_rd,
    output logic                  t_wr_v,
    input  logic                  t_wr_r,
    output upli_wrrsp_t           t_wr,
    // ---------------- TL ->, protected
    input  logic                  r_req_v,
    output logic                  r_req_r,
    input  upli_req_t             r_req,
    input  logic                  r_orig_v,
    output logic                  r_orig_r,
    input  upli_origdata_t        r_orig,
    input  logic                  r_rd_v,
    output logic                  r_rd_r,
    input  upli_rdrsp_t           r_rd,
    input  logic                  r_wr_v,
    output logic                  r_wr_r,
    input  upli_wrrsp_t           r_wr,
    // ---------------- link -> accelerator, plaintext
    output logic                  d_req_v,
    input  logic                  d_req_r,
    output upli_req_t             d_req,
    output logic                  d_orig_v,
    input  logic                  d_orig_r,
    output upli_origdata_t        d_orig,
    output logic                  d_rd_v,
    input  logic                  d_rd_r,
    output upli_rdrsp_t           d_rd,
    output logic                  d_wr_v,
    input  logic                  d_wr_r,
    output upli_wrrsp_t           d_wr
);
  localparam int PW   = (NPEER > 1) ? $clog2(NPEER) : 1;
  localparam int MSGB = 296;                       // 4 x (64 data + 8 BE) + 4 address bytes, rounded
  localparam int AADB = 32;                        // 16 + 3 x 4

  localparam logic [1:0] K_REQ = 2'd0, K_RD = 2'd1, K_WR = 2'd2;
  localparam logic [1:0] S_REQ = 2'd0, S_RD = 2'd1, S_WR = 2'd2;
  localparam logic [5:0] CMD_WRITE_MSG = 6'h2A;
  // KeyDerive tags (sec_notes S7): the top 64 are reserved; towards peer i a type-t message uses 0x7FF - 3i - (3 - t)
  localparam logic [10:0] TAG_SEC_BASE = 11'h7C0;
  localparam logic [3:0] ST_ISOLATE = 4'hF;
  // TX jobs the RX engine asks for, per peer
  localparam int J_WR7FD = 0;   // WrRsp to the peer's KEYROLL_REQ
  localparam int J_REQ7FE = 1;  // KEYROLL_RDRSP request
  localparam int J_RD7FE = 2;   // RdRsp to the peer's KEYROLL_RDRSP, then switch our TX read stream
  localparam int J_WR7FF = 3;   // WrRsp to the peer's KEYROLL_WRRSP, then switch our TX write stream
  localparam int J_REQ7FF = 4;  // KEYROLL_WRRSP request
  // TX post actions
  localparam logic [1:0] P_NONE = 2'd0, P_SWREQ = 2'd1, P_SWRD = 2'd2, P_SWWR = 2'd3;

  // ------------------------------------------------------------------ one transaction
  typedef struct packed {
    logic [1:0]        kind;
    upli_req_t         rq;
    upli_rdrsp_t       rd;      // read response header (from the first beat)
    upli_wrrsp_t       wr;
    logic [3:0][511:0] dat;
    logic [3:0][63:0]  be;
    logic [3:0]        err;
    logic [3:0]        last;
    logic [3:0][1:0]   off;
    logic [3:0][1:0]   bvc;
    logic [2:0]        nb;      // data beats
  } txn_t;

  typedef struct packed {
    logic [8*AADB-1:0] aad;
    logic [5:0]        alen;
    logic [8*MSGB-1:0] msg;
    logic [8*MSGB-1:0] mask;
    logic [8:0]        mlen;
  } gjob_t;

  // AAD / MSG of a transaction (Tables 8-16 to 8-26, sec_notes S1-S4, S9)
  function automatic gjob_t mk_job(txn_t t);
    gjob_t       j;
    int          pos;
    logic        hbe;
    logic [31:0] am;
    j   = '0;
    pos = 0;
    am  = {18'b0, t.rq.addr[17:8], t.rq.addr[5:2]};
    hbe = req_cmd_has_be(t.rq.cmd);
    case (t.kind)
      K_REQ: begin
        j.aad[105:0] = {t.rq.tag, t.rq.vc, t.rq.asi, t.rq.src_phys_acc_id, t.rq.dst_phys_acc_id, t.rq.num_beats,
                        t.rq.addr[56:52], t.rq.addr[51:20], t.rq.addr[19:18], t.rq.addr[7:6], t.rq.cmd, t.rq.len,
                        t.rq.attr, t.rq.meta_data};
        j.alen = 6'd16;
        if (t.nb == '0) begin
          j.msg[31:0]  = am;
          j.mask[31:0] = 32'h3FFF;
          pos = 4;
        end else begin
          j.aad[116:112] = {t.bvc[0], t.off[0], t.last[0]};
          for (int i = 0; i < 4; i++) begin
            if (i < int'(t.nb)) begin
              if (i > 0) begin
                j.aad[128 + 32*(i-1) +: 32] = {27'b0, t.bvc[i], t.off[i], t.last[i]};
                j.alen = j.alen + 6'd4;
              end
              if (!t.err[i]) begin
                j.msg[8*pos +: 512]  = t.dat[i];
                j.mask[8*pos +: 512] = '1;
                pos += 64;
              end
              if (i == 0) begin
                j.msg[8*pos +: 32]  = am;
                j.mask[8*pos +: 32] = 32'h3FFF;
                pos += 4;
              end
              if (hbe) begin
                j.msg[8*pos +: 64]  = t.be[i];
                j.mask[8*pos +: 64] = '1;
                pos += 8;
              end
            end
          end
        end
      end
      K_RD: begin
        for (int i = 0; i < 4; i++) begin
          if (i < int'(t.nb)) begin
            j.aad[32*i +: 32] = {t.rd.vc, t.rd.tag, t.rd.dst_phys_acc_id, t.rd.num_beats, t.rd.status, t.off[i],
                                 t.last[i]};
            j.alen = j.alen + 6'd4;
            if (!t.err[i]) begin
              j.msg[8*pos +: 512]  = t.dat[i];
              j.mask[8*pos +: 512] = '1;
              pos += 64;
            end
          end
        end
      end
      default: begin
        j.aad[31:0] = {5'b0, t.wr.vc, t.wr.tag, t.wr.dst_phys_acc_id, t.wr.status};
        j.alen      = 6'd4;
      end
    endcase
    j.mlen = 9'(pos);
    return j;
  endfunction

  /* verilator lint_off UNUSEDSIGNAL */  // address MSG padding, request fields other than the command
  // put the (de/en)crypted MSG back into the transaction's fields
  function automatic txn_t apply(txn_t t, logic [8*MSGB-1:0] o);
    int          pos;
    logic        hbe;
    logic [31:0] am;
    pos = 0;
    hbe = req_cmd_has_be(t.rq.cmd);
    am  = '0;
    if (t.kind == K_REQ) begin
      if (t.nb == '0) begin
        am = o[31:0];
      end else begin
        for (int i = 0; i < 4; i++) begin
          if (i < int'(t.nb)) begin
            if (!t.err[i]) begin
              t.dat[i] = o[8*pos +: 512];
              pos += 64;
            end
            if (i == 0) begin
              am = o[8*pos +: 32];
              pos += 4;
            end
            if (hbe) begin
              t.be[i] = o[8*pos +: 64];
              pos += 8;
            end
          end
        end
      end
      t.rq.addr[5:2]  = am[3:0];
      t.rq.addr[17:8] = am[13:4];
    end else if (t.kind == K_RD) begin
      for (int i = 0; i < 4; i++) begin
        if (i < int'(t.nb) && !t.err[i]) begin
          t.dat[i] = o[8*pos +: 512];
          pos += 64;
        end
      end
    end
    return t;
  endfunction

  function automatic logic [10:0] sec_tag(logic [PW-1:0] p, logic [1:0] typ);
    return 11'h7FF - 11'(3 * int'(p)) - 11'(3 - int'(typ));
  endfunction

  function automatic logic [1:0] tag_type(logic [10:0] tag);
    return 2'(3 - (int'(11'h7FF - tag) % 3));
  endfunction

  function automatic logic [2:0] req_beats(upli_req_t r);
    req_data_e k;
    k = req_cmd_data_kind(r.cmd);
    return (k == REQ_DATA_WRITE || k == REQ_DATA_ATOMIC) ? {1'b0, r.num_beats} + 3'd1 : 3'd0;
  endfunction
  /* verilator lint_on UNUSEDSIGNAL */

  // KeyDerive messages (sec_notes S7)
  function automatic txn_t kr_req(logic [9:0] src, logic [9:0] dst, logic [10:0] tag, logic [1:0] typ, logic swap);
    txn_t t;
    t           = '0;
    t.kind      = K_REQ;
    t.rq.src_phys_acc_id = src;
    t.rq.dst_phys_acc_id = dst;
    t.rq.tag    = tag;
    t.rq.cmd    = CMD_WRITE_MSG;
    t.rq.meta_data = {6'b0, typ};
    t.rq.attr   = {7'b0, swap};
    t.be[0]     = '1;
    t.last[0]   = 1'b1;
    t.nb        = 3'd1;
    return t;
  endfunction

  function automatic txn_t kr_rsp(logic [9:0] src, logic [9:0] dst, logic [10:0] tag, logic is_rd);
    txn_t t;
    t      = '0;
    t.kind = is_rd ? K_RD : K_WR;
    t.rd.src_phys_acc_id = src;
    t.rd.dst_phys_acc_id = dst;
    t.rd.tag  = tag;
    t.wr.src_phys_acc_id = src;
    t.wr.dst_phys_acc_id = dst;
    t.wr.tag  = tag;
    t.last[0] = 1'b1;
    t.nb      = is_rd ? 3'd1 : 3'd0;
    return t;
  endfunction

  // ------------------------------------------------------------------ per-peer state
  logic [NPEER-1:0][2:0][255:0] tx_key, rx_key;
  logic [NPEER-1:0][255:0]      tx_nxt, rx_nxt;
  logic [NPEER-1:0]             tx_nxt_v, rx_nxt_v, tx_nxt_swap, rx_nxt_swap, tx_mk, rx_mk;
  logic [NPEER-1:0][31:0]       tx_epoch, rx_epoch, tx_used;
  logic [NPEER-1:0][2:0][31:0]  tx_ctr, rx_ctr;
  logic [NPEER-1:0][1:0]        tx_stage, rx_stage;
  logic [NPEER-1:0]             swap_pend, swap_queued, rx_failed;
  logic [15:0]                  swap_tmr_q;
  logic                         swap_arm_q, swap_fire;
  logic [1:0][NPEER-1:0]        init_pend;          // [0] TX, [1] RX
  logic [NPEER-1:0][4:0]        jf;                 // TX jobs asked by the RX engine
  logic [NPEER-1:0][2:0][10:0]  jtag;               // tags of the peer's KeyDerive requests (type 1..3) to echo
  logic [PW-1:0]                tag_peer [2048];
  logic [2047:0]                tag_plain;          // 1 = outbound request went in clear (unconfigured peer)
  logic                         started;
  assign swap_fire = (swap_req && cfg_swap_delay == 16'd0) || (swap_arm_q && swap_tmr_q == 16'd1);

  // ------------------------------------------------------------------ peer lookups
  function automatic logic [PW:0] find(logic [9:0] id, logic [NPEER-1:0][9:0] ids, logic [NPEER-1:0] ena);
    logic [PW:0] r;
    r = '0;
    for (int p = NPEER - 1; p >= 0; p--) if (ena[p] && ids[p] == id) r = {1'b1, PW'(p)};
    return r;
  endfunction

  // ------------------------------------------------------------------ KDF
  logic         kdf_start, kdf_busy, kdf_done;
  logic [255:0] kdf_master, kdf_key;
  logic [87:0]  kdf_ctx;
  logic         kj_v_q, kj_dir_q, kj_init_q, kj_swap_q;
  logic [PW-1:0] kj_p_q;
  logic         kn_v, kn_dir, kn_init, kn_swap;
  logic [PW-1:0] kn_p;
  always_comb begin
    logic        mk;
    logic [31:0] ep;
    logic [9:0]  src, dst, prt;
    kn_v    = 1'b0;
    kn_dir  = 1'b0;
    kn_init = 1'b0;
    kn_swap = 1'b0;
    kn_p    = '0;
    for (int d = 1; d >= 0; d--) begin
      for (int p = NPEER - 1; p >= 0; p--) begin
        if (cfg_peer_en[p] && (init_pend[d][p] || !(d == 0 ? tx_nxt_v[p] : rx_nxt_v[p]))) begin
          kn_v    = 1'b1;
          kn_dir  = d[0];
          kn_p    = PW'(p);
          kn_init = init_pend[d][p];
          kn_swap = (d == 0) ? tx_nxt_swap[p] : rx_nxt_swap[p];
        end
      end
    end
    mk = kn_dir ? rx_mk[kn_p] : tx_mk[kn_p];
    ep = kn_dir ? rx_epoch[kn_p] : tx_epoch[kn_p];
    if (!kn_init) begin
      if (kn_swap) begin
        mk = !mk;
        ep = '0;
      end else begin
        ep = ep + 32'd1;
      end
    end
    src = kn_dir ? cfg_peer_id[kn_p] : cfg_acc_id;
    dst = kn_dir ? cfg_acc_id : cfg_peer_id[kn_p];
    prt = kn_dir ? cfg_peer_port[kn_p] : cfg_port_num;
    kdf_ctx    = {6'b0, src, 6'b0, dst, 6'b0, prt, 8'b0, ep};
    kdf_master = cfg_master[mk];
  end
  assign kdf_start = en && started && kn_v && !kdf_busy && !kj_v_q;

  /* verilator lint_off PINCONNECTEMPTY */
  sec_kdf u_kdf (
      .clk, .rst_n, .start(kdf_start), .master(kdf_master), .context_x(kdf_ctx), .busy(kdf_busy),
      .done(kdf_done), .key(kdf_key)
  );
  /* verilator lint_on PINCONNECTEMPTY */

  // ------------------------------------------------------------------ GCM units
  logic              tg_start, tg_busy, tg_done, rg_start, rg_busy, rg_done;
  logic [255:0]      tg_key, rg_key;
  logic [95:0]       tg_iv, rg_iv;
  gjob_t             tg_job, rg_job;
  logic [8*MSGB-1:0] tg_out, rg_out;
  logic [63:0]       tg_tag, rg_tag;

  sec_gcm #(.AADB(AADB), .MSGB(MSGB)) u_tgcm (
      .clk, .rst_n, .start(tg_start), .encrypt(1'b1), .enc_en(cfg_enc), .pcrc_en(cfg_pcrc && cfg_auth),
      .key(tg_key), .iv(tg_iv), .aad(tg_job.aad), .aad_len(tg_job.alen), .msg(tg_job.msg), .mask(tg_job.mask),
      .msg_len(tg_job.mlen), .busy(tg_busy), .done(tg_done), .out(tg_out), .tag(tg_tag)
  );
  sec_gcm #(.AADB(AADB), .MSGB(MSGB)) u_rgcm (
      .clk, .rst_n, .start(rg_start), .encrypt(1'b0), .enc_en(cfg_enc), .pcrc_en(cfg_pcrc && cfg_auth),
      .key(rg_key), .iv(rg_iv), .aad(rg_job.aad), .aad_len(rg_job.alen), .msg(rg_job.msg), .mask(rg_job.mask),
      .msg_len(rg_job.mlen), .busy(rg_busy), .done(rg_done), .out(rg_out), .tag(rg_tag)
  );

  // ================================================================== TX engine
  typedef enum logic [2:0] {T_IDLE, T_COLL, T_GCM, T_WAIT, T_OUT} tst_e;
  tst_e          ts_q;
  txn_t          tb_q;
  logic [PW-1:0] tp_q;
  logic [1:0]    tsm_q;      // stream
  logic          tplain_q;   // unprotected (ISOLATE)
  logic          tdrop_q;    // drop illegal reserved-tag accelerator request without transmitting
  logic          tacc_q;     // from the accelerator (counts towards the threshold)
  logic [1:0]    tpost_q;
  logic [2:0]    tcnt_q;     // beats collected / sent
  logic          thdr_q;     // request header sent
  logic [1:0]    trr_q;      // round robin over req / rd / wr

  // job selection (T_IDLE)
  logic          tj_v;       // a job asked by the RX engine
  logic [PW-1:0] tj_p;
  logic [2:0]    tj_k;
  logic          tf_v;       // a KeyDerive flow to start
  logic [PW-1:0] tf_p;
  logic [1:0]    ta_sel;     // accelerator stream chosen (3 = none)
  logic [PW:0]   ta_peer;
  always_comb begin
    tj_v = 1'b0;
    tj_p = '0;
    tj_k = '0;
    tf_v = 1'b0;
    tf_p = '0;
    for (int p = NPEER - 1; p >= 0; p--) begin
      if (jf[p] != '0) begin
        tj_v = 1'b1;
        tj_p = PW'(p);
        for (int k = 4; k >= 0; k--) if (jf[p][k]) tj_k = 3'(k);
      end
      if (cfg_peer_en[p] && tx_stage[p] == 2'd0 && tx_used[p] >= cfg_threshold && tx_nxt_v[p]) begin
        tf_v = 1'b1;
        tf_p = PW'(p);
      end
    end
    ta_sel = 2'd3;
    for (int i = 2; i >= 0; i--) begin
      case (2'((int'(trr_q) + i) % 3))
        2'd0:    if (a_req_v) ta_sel = 2'd0;
        2'd1:    if (a_rd_v) ta_sel = 2'd1;
        default: if (a_wr_v) ta_sel = 2'd2;
      endcase
    end
    case (ta_sel)
      2'd0:    ta_peer = find(a_req.dst_phys_acc_id, cfg_peer_id, cfg_peer_en);
      2'd1:    ta_peer = find(a_rd.dst_phys_acc_id, cfg_peer_id, cfg_peer_en);
      default: ta_peer = find(a_wr.dst_phys_acc_id, cfg_peer_id, cfg_peer_en);
    endcase
  end

  logic t_go_job, t_go_flow, t_go_acc;
  assign t_go_job  = en && ready && ts_q == T_IDLE && tj_v;
  assign t_go_flow = en && ready && ts_q == T_IDLE && !tj_v && tf_v;
  assign t_go_acc  = en && ready && ts_q == T_IDLE && !tj_v && !tf_v && ta_sel != 2'd3;

  // accelerator-side pops
  logic ta_req_pop, ta_rd_pop, ta_wr_pop, ta_orig_pop, ta_rdc_pop;
  assign ta_req_pop  = t_go_acc && ta_sel == 2'd0;
  assign ta_rd_pop   = (t_go_acc && ta_sel == 2'd1) || ta_rdc_pop;
  assign ta_wr_pop   = t_go_acc && ta_sel == 2'd2;
  assign ta_orig_pop = ts_q == T_COLL && tb_q.kind == K_REQ && a_orig_v;
  assign ta_rdc_pop  = ts_q == T_COLL && tb_q.kind == K_RD && a_rd_v;

  // the transaction the selection starts; answers echo the tag of the peer's KeyDerive request
  txn_t t_new;
  always_comb begin
    logic [9:0]    pid;
    logic [PW-1:0] p;
    p     = tj_v ? tj_p : tf_p;
    pid   = cfg_peer_id[p];
    t_new = '0;
    if (t_go_job) begin
      case (tj_k)
        3'(J_WR7FD):  t_new = kr_rsp(cfg_acc_id, pid, jtag[p][0], 1'b0);
        3'(J_REQ7FE): t_new = kr_req(cfg_acc_id, pid, sec_tag(p, 2'd2), 2'd2, 1'b0);
        3'(J_RD7FE):  t_new = kr_rsp(cfg_acc_id, pid, jtag[p][1], 1'b1);
        3'(J_WR7FF):  t_new = kr_rsp(cfg_acc_id, pid, jtag[p][2], 1'b0);
        default:      t_new = kr_req(cfg_acc_id, pid, sec_tag(p, 2'd3), 2'd3, 1'b0);
      endcase
    end else if (t_go_flow) begin
      t_new = kr_req(cfg_acc_id, pid, sec_tag(p, 2'd1), 2'd1, tx_nxt_swap[tf_p]);
    end else begin
      case (ta_sel)
        2'd0: begin
          t_new.kind = K_REQ;
          t_new.rq   = a_req;
          t_new.nb   = req_beats(a_req);
        end
        2'd1: begin
          t_new.kind    = K_RD;
          t_new.rd      = a_rd;
          t_new.dat[0]  = a_rd.data_error ? 512'b0 : a_rd.data;
          t_new.err[0]  = a_rd.data_error;
          t_new.off[0]  = a_rd.offset;
          t_new.last[0] = a_rd.last;
          t_new.bvc[0]  = a_rd.vc;
          t_new.nb      = (a_rd.num_beats == 2'd0) ? 3'd1 : {1'b0, a_rd.num_beats} + 3'd1;
        end
        default: begin
          t_new.kind = K_WR;
          t_new.wr   = a_wr;
        end
      endcase
    end
  end

  assign tg_job = mk_job(tb_q);
  assign tg_key = tx_key[tp_q][tsm_q];
  assign tg_iv  = {30'b0, cfg_acc_id, cfg_peer_id[tp_q], cfg_port_num, tsm_q, 2'b0, tx_ctr[tp_q][tsm_q]};
  assign tg_start = ts_q == T_GCM && !tg_busy;

  // TX output to the TL
  logic t_out_done;
  always_comb begin
    t_req          = tb_q.rq;
    t_orig         = '0;
    t_orig.port_id = tb_q.rq.port_id;
    t_orig.data    = tb_q.dat[tcnt_q[1:0]];
    t_orig.byte_en = tb_q.be[tcnt_q[1:0]];
    t_orig.offset  = tb_q.off[tcnt_q[1:0]];
    t_orig.last    = tb_q.last[tcnt_q[1:0]];
    t_orig.error   = tb_q.err[tcnt_q[1:0]];
    t_orig.vc      = tb_q.bvc[tcnt_q[1:0]];
    t_rd            = tb_q.rd;
    t_rd.data       = tb_q.dat[tcnt_q[1:0]];
    t_rd.offset     = tb_q.off[tcnt_q[1:0]];
    t_rd.last       = tb_q.last[tcnt_q[1:0]];
    t_rd.data_error = tb_q.err[tcnt_q[1:0]];
    t_wr            = tb_q.wr;
    if (!en) begin
      t_req  = a_req;
      t_orig = a_orig;
      t_rd   = a_rd;
      t_wr   = a_wr;
    end
  end
  logic e_t_req_v, e_t_orig_v, e_t_rd_v, e_t_wr_v;
  assign e_t_req_v  = ts_q == T_OUT && tb_q.kind == K_REQ && !thdr_q;
  assign e_t_orig_v = ts_q == T_OUT && tb_q.kind == K_REQ && tcnt_q < tb_q.nb;
  assign e_t_rd_v   = ts_q == T_OUT && tb_q.kind == K_RD && tcnt_q < tb_q.nb;
  assign e_t_wr_v   = ts_q == T_OUT && tb_q.kind == K_WR && !thdr_q;
  assign t_out_done = ts_q == T_OUT && (tb_q.kind == K_RD ? tcnt_q == tb_q.nb
                                       : (thdr_q && (tb_q.kind == K_WR || tcnt_q == tb_q.nb)));

  always_ff @(posedge clk) begin
    if (!rst_n || !en) begin
      ts_q     <= T_IDLE;
      trr_q    <= '0;
      tcnt_q   <= '0;
      thdr_q   <= 1'b0;
      tplain_q <= 1'b0;
      tdrop_q  <= 1'b0;
      tacc_q   <= 1'b0;
      tpost_q  <= P_NONE;
      tp_q     <= '0;
      tsm_q    <= '0;
    end else begin
      case (ts_q)
        T_IDLE: begin
          if (t_go_job || t_go_flow || t_go_acc) begin
            tb_q     <= t_new;
            tcnt_q   <= 3'd1;            // a read response's first beat is in t_new
            thdr_q   <= 1'b0;
            tplain_q <= 1'b0;
            tdrop_q  <= 1'b0;
            tacc_q   <= t_go_acc;
            tpost_q  <= P_NONE;
            if (t_go_job) begin
              tp_q <= tj_p;
              case (tj_k)
                3'(J_WR7FD): begin tsm_q <= S_WR; ts_q <= T_GCM; end
                3'(J_REQ7FE), 3'(J_REQ7FF): begin tsm_q <= S_REQ; ts_q <= T_GCM; end
                3'(J_RD7FE): begin tsm_q <= S_RD; tpost_q <= P_SWRD; ts_q <= T_GCM; end
                default: begin tsm_q <= S_WR; tpost_q <= P_SWWR; ts_q <= T_GCM; end
              endcase
              if (tj_k != 3'(J_RD7FE)) tcnt_q <= '0;
            end else if (t_go_flow) begin
              tp_q    <= tf_p;
              tsm_q   <= S_REQ;
              tpost_q <= P_SWREQ;
              tcnt_q  <= '0;
              ts_q    <= T_GCM;
            end else begin
              trr_q <= (ta_sel == 2'd2) ? 2'd0 : ta_sel + 2'd1;
              tp_q  <= ta_peer[PW-1:0];
              case (ta_sel)
                2'd0: begin
                  tsm_q  <= S_REQ;
                  tcnt_q <= '0;
                  if (a_req.tag >= TAG_SEC_BASE) begin
                    // CS 8.5.7.4.1: block accelerator requests using reserved KeyDerive tags
                    tdrop_q <= 1'b1;
                    ts_q    <= (req_beats(a_req) != '0) ? T_COLL : T_IDLE;
                  end else begin
                    ts_q <= (req_beats(a_req) != '0) ? T_COLL : T_GCM;
                  end
                end
                2'd1: begin
                  tsm_q <= S_RD;
                  ts_q  <= (a_rd.num_beats != 2'd0) ? T_COLL : T_GCM;
                end
                default: begin
                  tsm_q  <= S_WR;
                  tcnt_q <= '0;
                  if (a_wr.status == ST_ISOLATE) begin
                    tplain_q <= 1'b1;
                    ts_q     <= T_OUT;
                  end else begin
                    ts_q <= T_GCM;
                  end
                end
              endcase
              if (!ta_peer[PW] && !(ta_sel == 2'd0 && a_req.tag >= TAG_SEC_BASE)) begin  // unconfigured peer: clear
                tplain_q <= 1'b1;
                if ((ta_sel == 2'd0 && req_beats(a_req) != '0) || (ta_sel == 2'd1 && a_rd.num_beats != '0)) begin
                  ts_q <= T_COLL;
                end else begin
                  ts_q   <= T_OUT;
                  tcnt_q <= '0;
                end
              end
            end
          end
        end
        T_COLL: begin
          if (ta_orig_pop || ta_rdc_pop) begin
            tb_q.dat[tcnt_q[1:0]]  <= ta_orig_pop ? (a_orig.error ? 512'b0 : a_orig.data)
                                                  : (a_rd.data_error ? 512'b0 : a_rd.data);
            tb_q.be[tcnt_q[1:0]]   <= ta_orig_pop ? a_orig.byte_en : 64'b0;
            tb_q.err[tcnt_q[1:0]]  <= ta_orig_pop ? a_orig.error : a_rd.data_error;
            tb_q.off[tcnt_q[1:0]]  <= ta_orig_pop ? a_orig.offset : a_rd.offset;
            tb_q.last[tcnt_q[1:0]] <= ta_orig_pop ? a_orig.last : a_rd.last;
            tb_q.bvc[tcnt_q[1:0]]  <= ta_orig_pop ? a_orig.vc : a_rd.vc;
            tcnt_q <= tcnt_q + 3'd1;
            if (tcnt_q + 3'd1 == tb_q.nb) begin
              ts_q   <= tdrop_q ? T_IDLE : tplain_q ? T_OUT : T_GCM;
              if (tplain_q || tdrop_q) tcnt_q <= '0;
            end
          end
        end
        T_GCM: if (tg_start) ts_q <= T_WAIT;
        T_WAIT: begin
          if (tg_done) begin
            tb_q             <= apply(tb_q, tg_out);
            tb_q.rq.auth_tag <= cfg_auth ? tg_tag : 64'b0;
            tb_q.rd.auth_tag <= cfg_auth ? tg_tag : 64'b0;
            tb_q.wr.auth_tag <= cfg_auth ? tg_tag : 64'b0;
            tcnt_q           <= '0;
            ts_q             <= T_OUT;
          end
        end
        T_OUT: begin
          if ((e_t_req_v && t_req_r) || (e_t_wr_v && t_wr_r)) thdr_q <= 1'b1;
          if ((e_t_orig_v && t_orig_r) || (e_t_rd_v && t_rd_r)) tcnt_q <= tcnt_q + 3'd1;
          if (t_out_done) ts_q <= T_IDLE;
        end
        default: ts_q <= T_IDLE;
      endcase
    end
  end

  // ================================================================== RX engine
  typedef enum logic [2:0] {R_IDLE, R_COLL, R_GCM, R_WAIT, R_OUT} rst_e;
  rst_e          rs_q;
  txn_t          rb_q;
  logic [PW-1:0] rp_q;
  logic [1:0]    rsm_q;
  logic          rplain_q;
  logic          rdrop_q;    // from a stopped source: collect and drop
  logic [2:0]    rcnt_q;
  logic          rhdr_q;
  logic [1:0]    rrr_q;

  logic [PW:0]   rq_peer;
  logic [PW-1:0] rd_peer, wr_peer;
  logic          rq_kr, rq_ok, rq_swapsel;
  logic [1:0]    ra_sel;
  always_comb begin
    logic [PW-1:0] p;
    rq_peer = find(r_req.src_phys_acc_id, cfg_peer_id, cfg_peer_en);
    rd_peer = tag_peer[r_rd.tag];
    wr_peer = tag_peer[r_wr.tag];
    p       = rq_peer[PW-1:0];
    rq_kr   = r_req.cmd == CMD_WRITE_MSG && r_req.tag >= TAG_SEC_BASE && r_req.meta_data == 8'd1;
    // a KEYROLL_REQ waits for the previous flow and for the next key (S6)
    rq_ok      = !rq_kr || !rq_peer[PW] || rx_failed[p]
                 || (rx_stage[p] == 2'd0 && rx_nxt_v[p] && rx_nxt_swap[p] == r_req.attr[0]);
    rq_swapsel = en && ready && rs_q == R_IDLE && r_req_v && rq_kr && rq_peer[PW] && !rx_failed[p]
                 && rx_stage[p] == 2'd0 && rx_nxt_swap[p] != r_req.attr[0];
    ra_sel = 2'd3;
    for (int i = 2; i >= 0; i--) begin
      case (2'((int'(rrr_q) + i) % 3))
        2'd0:    if (r_req_v && rq_ok) ra_sel = 2'd0;
        2'd1:    if (r_rd_v) ra_sel = 2'd1;
        default: if (r_wr_v) ra_sel = 2'd2;
      endcase
    end
  end

  logic r_go;
  assign r_go = en && ready && rs_q == R_IDLE && ra_sel != 2'd3;
  logic ra_req_pop, ra_rd_pop, ra_wr_pop, ra_orig_pop, ra_rdc_pop;
  assign ra_req_pop  = r_go && ra_sel == 2'd0;
  assign ra_rd_pop   = (r_go && ra_sel == 2'd1) || ra_rdc_pop;
  assign ra_wr_pop   = r_go && ra_sel == 2'd2;
  assign ra_orig_pop = rs_q == R_COLL && rb_q.kind == K_REQ && r_orig_v;
  assign ra_rdc_pop  = rs_q == R_COLL && rb_q.kind == K_RD && r_rd_v;

  assign rg_job   = mk_job(rb_q);
  assign rg_key   = rx_key[rp_q][rsm_q];
  assign rg_iv    = {30'b0, cfg_peer_id[rp_q], cfg_acc_id, cfg_peer_port[rp_q], rsm_q, 2'b0, rx_ctr[rp_q][rsm_q]};
  assign rg_start = rs_q == R_GCM && !rg_busy;

  // classification of a checked transaction (header fields are in clear)
  logic r_tag_bad, r_kr_rqs, r_kr_req, r_kr_rd, r_kr_wr, r_kr_rsp_rd, r_kr_rsp_wr, r_kr_rsp_req;
  logic [63:0] r_got_tag;
  always_comb begin
    r_got_tag    = (rb_q.kind == K_REQ) ? rb_q.rq.auth_tag : (rb_q.kind == K_RD) ? rb_q.rd.auth_tag : rb_q.wr.auth_tag;
    r_tag_bad    = cfg_auth && rg_tag != r_got_tag;
    r_kr_rqs     = rb_q.kind == K_REQ && rb_q.rq.cmd == CMD_WRITE_MSG && rb_q.rq.tag >= TAG_SEC_BASE;
    r_kr_req     = r_kr_rqs && rb_q.rq.meta_data == 8'd1;
    r_kr_rd      = r_kr_rqs && rb_q.rq.meta_data == 8'd2;
    r_kr_wr      = r_kr_rqs && rb_q.rq.meta_data == 8'd3;
    r_kr_rsp_rd  = rb_q.kind == K_RD && rb_q.rd.tag >= TAG_SEC_BASE && tag_type(rb_q.rd.tag) == 2'd2;
    r_kr_rsp_wr  = rb_q.kind == K_WR && rb_q.wr.tag >= TAG_SEC_BASE && tag_type(rb_q.wr.tag) == 2'd3;
    r_kr_rsp_req = rb_q.kind == K_WR && rb_q.wr.tag >= TAG_SEC_BASE && tag_type(rb_q.wr.tag) == 2'd1;
  end
  logic r_check;     // the GCM result of this transaction is in this cycle
  logic r_consume;
  assign r_check   = rs_q == R_WAIT && rg_done;
  assign r_consume = r_kr_rqs || r_kr_rsp_rd || r_kr_rsp_wr || r_kr_rsp_req;

  // RX output to the accelerator
  logic r_out_done;
  always_comb begin
    d_req          = rb_q.rq;
    d_orig         = '0;
    d_orig.port_id = rb_q.rq.port_id;
    d_orig.data    = rb_q.dat[rcnt_q[1:0]];
    d_orig.byte_en = rb_q.be[rcnt_q[1:0]];
    d_orig.offset  = rb_q.off[rcnt_q[1:0]];
    d_orig.last    = rb_q.last[rcnt_q[1:0]];
    d_orig.error   = rb_q.err[rcnt_q[1:0]];
    d_orig.vc      = rb_q.bvc[rcnt_q[1:0]];
    d_rd            = rb_q.rd;
    d_rd.data       = rb_q.dat[rcnt_q[1:0]];
    d_rd.offset     = rb_q.off[rcnt_q[1:0]];
    d_rd.last       = rb_q.last[rcnt_q[1:0]];
    d_rd.data_error = rb_q.err[rcnt_q[1:0]];
    d_wr            = rb_q.wr;
    if (!en) begin
      d_req  = r_req;
      d_orig = r_orig;
      d_rd   = r_rd;
      d_wr   = r_wr;
    end
  end
  logic e_d_req_v, e_d_orig_v, e_d_rd_v, e_d_wr_v;
  assign e_d_req_v  = rs_q == R_OUT && rb_q.kind == K_REQ && !rhdr_q;
  assign e_d_orig_v = rs_q == R_OUT && rb_q.kind == K_REQ && rcnt_q < rb_q.nb;
  assign e_d_rd_v   = rs_q == R_OUT && rb_q.kind == K_RD && rcnt_q < rb_q.nb;
  assign e_d_wr_v   = rs_q == R_OUT && rb_q.kind == K_WR && !rhdr_q;
  assign r_out_done = rs_q == R_OUT && (rb_q.kind == K_RD ? rcnt_q == rb_q.nb
                                       : (rhdr_q && (rb_q.kind == K_WR || rcnt_q == rb_q.nb)));

  always_ff @(posedge clk) begin
    if (!rst_n || !en) begin
      rs_q     <= R_IDLE;
      rrr_q    <= '0;
      rcnt_q   <= '0;
      rhdr_q   <= 1'b0;
      rplain_q <= 1'b0;
      rdrop_q  <= 1'b0;
      rp_q     <= '0;
      rsm_q    <= '0;
    end else begin
      case (rs_q)
        R_IDLE: begin
          if (r_go) begin
            rrr_q    <= (ra_sel == 2'd2) ? 2'd0 : ra_sel + 2'd1;
            rhdr_q   <= 1'b0;
            rplain_q <= 1'b0;
            rdrop_q  <= 1'b0;
            rb_q     <= '0;
            case (ra_sel)
              2'd0: begin
                rb_q.kind <= K_REQ;
                rb_q.rq   <= r_req;
                rb_q.nb   <= req_beats(r_req);
                rp_q      <= rq_peer[PW-1:0];
                rsm_q     <= S_REQ;
                rcnt_q    <= '0;
                rdrop_q   <= rq_peer[PW] && rx_failed[rq_peer[PW-1:0]];
                rplain_q  <= !rq_peer[PW];
                rs_q      <= (req_beats(r_req) != '0) ? R_COLL
                           : (!rq_peer[PW] ? R_OUT : rx_failed[rq_peer[PW-1:0]] ? R_IDLE : R_GCM);
              end
              2'd1: begin
                rb_q.kind    <= K_RD;
                rb_q.rd      <= r_rd;
                rb_q.dat[0]  <= r_rd.data;
                rb_q.err[0]  <= r_rd.data_error;
                rb_q.off[0]  <= r_rd.offset;
                rb_q.last[0] <= r_rd.last;
                rb_q.bvc[0]  <= r_rd.vc;
                rb_q.nb      <= (r_rd.num_beats == 2'd0) ? 3'd1 : {1'b0, r_rd.num_beats} + 3'd1;
                rp_q         <= rd_peer;
                rsm_q        <= S_RD;
                rcnt_q       <= 3'd1;
                rplain_q     <= tag_plain[r_rd.tag];
                rdrop_q      <= !tag_plain[r_rd.tag] && rx_failed[rd_peer];
                rs_q         <= (r_rd.num_beats != 2'd0) ? R_COLL
                              : (tag_plain[r_rd.tag] ? R_OUT : rx_failed[rd_peer] ? R_IDLE : R_GCM);
              end
              default: begin
                rb_q.kind <= K_WR;
                rb_q.wr   <= r_wr;
                rp_q      <= wr_peer;
                rsm_q     <= S_WR;
                rcnt_q    <= '0;
                if (r_wr.status == ST_ISOLATE || tag_plain[r_wr.tag]) begin
                  rplain_q <= 1'b1;
                  rs_q     <= R_OUT;
                end else begin
                  rs_q <= rx_failed[wr_peer] ? R_IDLE : R_GCM;
                end
              end
            endcase
          end
        end
        R_COLL: begin
          if (ra_orig_pop || ra_rdc_pop) begin
            rb_q.dat[rcnt_q[1:0]]  <= ra_orig_pop ? r_orig.data : r_rd.data;
            rb_q.be[rcnt_q[1:0]]   <= ra_orig_pop ? r_orig.byte_en : 64'b0;
            rb_q.err[rcnt_q[1:0]]  <= ra_orig_pop ? r_orig.error : r_rd.data_error;
            rb_q.off[rcnt_q[1:0]]  <= ra_orig_pop ? r_orig.offset : r_rd.offset;
            rb_q.last[rcnt_q[1:0]] <= ra_orig_pop ? r_orig.last : r_rd.last;
            rb_q.bvc[rcnt_q[1:0]]  <= ra_orig_pop ? r_orig.vc : r_rd.vc;
            rcnt_q <= rcnt_q + 3'd1;
            if (rcnt_q + 3'd1 == rb_q.nb) begin
              rcnt_q <= '0;
              rs_q   <= rdrop_q ? R_IDLE : rplain_q ? R_OUT : R_GCM;
            end
          end
        end
        R_GCM: if (rg_start) rs_q <= R_WAIT;
        R_WAIT: begin
          if (rg_done) begin
            rb_q             <= apply(rb_q, rg_out);
            rb_q.rq.auth_tag <= '0;
            rb_q.rd.auth_tag <= '0;
            rb_q.wr.auth_tag <= '0;
            rcnt_q           <= '0;
            rs_q             <= (r_tag_bad || r_consume) ? R_IDLE : R_OUT;
          end
        end
        R_OUT: begin
          if ((e_d_req_v && d_req_r) || (e_d_wr_v && d_wr_r)) rhdr_q <= 1'b1;
          if ((e_d_orig_v && d_orig_r) || (e_d_rd_v && d_rd_r)) rcnt_q <= rcnt_q + 3'd1;
          if (r_out_done) rs_q <= R_IDLE;
        end
        default: rs_q <= R_IDLE;
      endcase
    end
  end

  // ================================================================== per-peer state updates
  logic t_gcm_go, r_gcm_go;
  assign t_gcm_go = tg_start;
  assign r_gcm_go = rg_start;

  always_ff @(posedge clk) begin
    if (!rst_n || !en) begin
      started      <= 1'b0;
      init_pend    <= '0;
      tx_nxt_v     <= '0;
      rx_nxt_v     <= '0;
      tx_nxt_swap  <= '0;
      rx_nxt_swap  <= '0;
      tx_mk        <= '0;
      rx_mk        <= '0;
      tx_stage     <= '0;
      rx_stage     <= '0;
      swap_pend    <= '0;
      swap_queued  <= '0;
      swap_tmr_q   <= '0;
      swap_arm_q   <= 1'b0;
      tag_plain    <= '0;
      rx_failed    <= '0;
      jf           <= '0;
      kj_v_q       <= 1'b0;
      st_rolls     <= '0;
      st_swaps     <= '0;
      st_auth_fail <= '0;
      st_err       <= '0;
    end else if (start) begin
      started     <= 1'b1;
      init_pend   <= {cfg_peer_en, cfg_peer_en};
      tx_nxt_v    <= '0;
      rx_nxt_v    <= '0;
      tx_nxt_swap <= '0;
      rx_nxt_swap <= '0;
      tx_mk       <= '0;
      rx_mk       <= '0;
      tx_stage    <= '0;
      rx_stage    <= '0;
      swap_pend   <= '0;
      swap_queued <= '0;
      swap_tmr_q  <= '0;
      swap_arm_q  <= 1'b0;
      tag_plain   <= '0;
      rx_failed   <= '0;
      jf          <= '0;
      kj_v_q      <= 1'b0;
      for (int p = 0; p < NPEER; p++) begin
        tx_epoch[p] <= '0;
        rx_epoch[p] <= '0;
        tx_used[p]  <= '0;
        tx_ctr[p]   <= '0;
        rx_ctr[p]   <= '0;
      end
    end else begin
      // ---- KDF
      if (kdf_start) begin
        kj_v_q    <= 1'b1;
        kj_dir_q  <= kn_dir;
        kj_p_q    <= kn_p;
        kj_init_q <= kn_init;
        kj_swap_q <= kn_swap;
      end
      if (kdf_done) begin
        kj_v_q <= 1'b0;
        if (kj_init_q) begin
          init_pend[kj_dir_q][kj_p_q] <= 1'b0;
          for (int s = 0; s < 3; s++) begin
            if (kj_dir_q) rx_key[kj_p_q][s] <= kdf_key;
            else tx_key[kj_p_q][s] <= kdf_key;
          end
        end else if (!kj_dir_q) begin
          if (tx_nxt_swap[kj_p_q] == kj_swap_q && !tx_nxt_v[kj_p_q]) begin
            tx_nxt[kj_p_q]   <= kdf_key;
            tx_nxt_v[kj_p_q] <= 1'b1;
          end
        end else begin
          if (rx_nxt_swap[kj_p_q] == kj_swap_q && !rx_nxt_v[kj_p_q]) begin
            rx_nxt[kj_p_q]   <= kdf_key;
            rx_nxt_v[kj_p_q] <= 1'b1;
          end
        end
      end

      // ---- TX engine events
      if (t_go_job) jf[tj_p][tj_k] <= 1'b0;
      if (t_go_acc && !ta_peer[PW]) st_err[0] <= 1'b1;
      if (t_go_acc && ta_sel == 2'd0 && a_req.tag >= TAG_SEC_BASE) st_err[1] <= 1'b1;
      if (t_go_acc && ta_sel == 2'd0 && a_req.tag < TAG_SEC_BASE) tag_plain[a_req.tag] <= !ta_peer[PW];
      if (t_gcm_go) begin
        tx_ctr[tp_q][tsm_q] <= tx_ctr[tp_q][tsm_q] + 32'd1;
        if (tacc_q) tx_used[tp_q] <= tx_used[tp_q] + 32'd1;
        if (tb_q.kind == K_REQ) tag_peer[tb_q.rq.tag] <= tp_q;
      end
      if (t_out_done && !tplain_q) begin
        case (tpost_q)
          P_SWREQ: begin
            tx_key[tp_q][S_REQ] <= tx_nxt[tp_q];
            tx_ctr[tp_q][S_REQ] <= '0;
            tx_stage[tp_q]      <= 2'd1;
            tx_used[tp_q]       <= '0;
            st_rolls            <= st_rolls + 16'd1;
          end
          P_SWRD: begin
            tx_key[tp_q][S_RD] <= tx_nxt[tp_q];
            tx_ctr[tp_q][S_RD] <= '0;
          end
          P_SWWR: begin                      // flow done: advance the epoch, precompute the next key
            tx_key[tp_q][S_WR] <= tx_nxt[tp_q];
            tx_ctr[tp_q][S_WR] <= '0;
            tx_stage[tp_q]     <= 2'd0;
            tx_nxt_v[tp_q]     <= 1'b0;
            if (tx_nxt_swap[tp_q]) begin
              tx_mk[tp_q]       <= !tx_mk[tp_q];
              tx_epoch[tp_q]    <= '0;
              tx_nxt_swap[tp_q] <= 1'b0;
              swap_pend[tp_q]   <= 1'b0;
              if ((swap_pend & ~(NPEER'(1) << tp_q)) == '0) st_swaps <= st_swaps + 16'd1;
              if (swap_queued[tp_q]) begin
                swap_queued[tp_q] <= 1'b0;
                swap_pend[tp_q]   <= 1'b1;
                tx_nxt_swap[tp_q] <= 1'b1;
                tx_used[tp_q]     <= cfg_threshold;
              end
            end else begin
              tx_epoch[tp_q] <= tx_epoch[tp_q] + 32'd1;
              if (swap_pend[tp_q] || swap_fire) begin   // a swap asked during this flow: next flow swaps
                tx_nxt_swap[tp_q] <= 1'b1;
                tx_used[tp_q]     <= cfg_threshold;
              end
            end
          end
          default: ;
        endcase
      end

      // ---- RX engine events
      if (rq_swapsel) begin
        rx_nxt_swap[rq_peer[PW-1:0]] <= r_req.attr[0];
        rx_nxt_v[rq_peer[PW-1:0]]    <= 1'b0;
      end
      if (r_go && ra_sel == 2'd0 && !rq_peer[PW]) st_err[0] <= 1'b1;
      if (r_gcm_go) rx_ctr[rp_q][rsm_q] <= rx_ctr[rp_q][rsm_q] + 32'd1;
      if (r_check) begin
        if (r_tag_bad) begin
          rx_failed[rp_q] <= 1'b1;
          st_auth_fail    <= st_auth_fail + 16'd1;
        end else if (r_kr_req) begin         // B RX: switch the request stream, answer, ask for the read stream
          rx_key[rp_q][S_REQ] <= rx_nxt[rp_q];
          rx_ctr[rp_q][S_REQ] <= '0;
          rx_stage[rp_q]      <= 2'd1;
          jf[rp_q][J_WR7FD]   <= 1'b1;
          jf[rp_q][J_REQ7FE]  <= 1'b1;
          jtag[rp_q][0]       <= rb_q.rq.tag;
        end else if (r_kr_rd) begin
          jf[rp_q][J_RD7FE] <= 1'b1;
          jtag[rp_q][1]     <= rb_q.rq.tag;
        end else if (r_kr_wr) begin
          jf[rp_q][J_WR7FF] <= 1'b1;
          jtag[rp_q][2]     <= rb_q.rq.tag;
        end else if (r_kr_rsp_rd) begin      // B RX: switch the read stream, ask for the write stream
          rx_key[rp_q][S_RD]  <= rx_nxt[rp_q];
          rx_ctr[rp_q][S_RD]  <= '0;
          rx_stage[rp_q]      <= 2'd2;
          jf[rp_q][J_REQ7FF]  <= 1'b1;
        end else if (r_kr_rsp_wr) begin      // B RX: switch the write stream, flow done
          rx_key[rp_q][S_WR] <= rx_nxt[rp_q];
          rx_ctr[rp_q][S_WR] <= '0;
          rx_stage[rp_q]     <= 2'd0;
          rx_nxt_v[rp_q]     <= 1'b0;
          if (rx_nxt_swap[rp_q]) begin
            rx_mk[rp_q]       <= !rx_mk[rp_q];
            rx_epoch[rp_q]    <= '0;
            rx_nxt_swap[rp_q] <= 1'b0;
          end else begin
            rx_epoch[rp_q] <= rx_epoch[rp_q] + 32'd1;
          end
        end
      end

      // ---- SW key swap (CS 8.5.7.4.2): optional cfg_swap_delay timer, queued if swap already active
      if (swap_req && cfg_swap_delay != 16'd0) begin
        swap_arm_q <= 1'b1;
        swap_tmr_q <= cfg_swap_delay;
      end else if (swap_arm_q) begin
        if (swap_tmr_q <= 16'd1) swap_arm_q <= 1'b0;
        else swap_tmr_q <= swap_tmr_q - 16'd1;
      end
      if (swap_fire) begin
        for (int p = 0; p < NPEER; p++) begin
          if (cfg_peer_en[p]) begin
            if (tx_nxt_swap[p]) begin
              swap_queued[p] <= 1'b1;
            end else begin
              swap_pend[p] <= 1'b1;
              if (tx_stage[p] == 2'd0 && !(t_out_done && tp_q == PW'(p) && tpost_q == P_SWREQ)) begin
                tx_nxt_swap[p] <= 1'b1;
                tx_nxt_v[p]    <= 1'b0;
                tx_used[p]     <= cfg_threshold;
              end
            end
          end
        end
      end
    end
  end

  assign ready     = en && started && init_pend == '0;
  assign st_failed = rx_failed;

  // ================================================================== ports: engine or pass-through
  always_comb begin
    if (en) begin
      a_req_r  = ta_req_pop;
      a_orig_r = ta_orig_pop;
      a_rd_r   = ta_rd_pop;
      a_wr_r   = ta_wr_pop;
      t_req_v  = e_t_req_v;
      t_orig_v = e_t_orig_v;
      t_rd_v   = e_t_rd_v;
      t_wr_v   = e_t_wr_v;
      r_req_r  = ra_req_pop;
      r_orig_r = ra_orig_pop;
      r_rd_r   = ra_rd_pop;
      r_wr_r   = ra_wr_pop;
      d_req_v  = e_d_req_v;
      d_orig_v = e_d_orig_v;
      d_rd_v   = e_d_rd_v;
      d_wr_v   = e_d_wr_v;
    end else begin
      a_req_r  = t_req_r;
      a_orig_r = t_orig_r;
      a_rd_r   = t_rd_r;
      a_wr_r   = t_wr_r;
      t_req_v  = a_req_v;
      t_orig_v = a_orig_v;
      t_rd_v   = a_rd_v;
      t_wr_v   = a_wr_v;
      r_req_r  = d_req_r;
      r_orig_r = d_orig_r;
      r_rd_r   = d_rd_r;
      r_wr_r   = d_wr_r;
      d_req_v  = r_req_v;
      d_orig_v = r_orig_v;
      d_rd_v   = r_rd_v;
      d_wr_v   = r_wr_v;
    end
  end
endmodule
