// UALinkSec engine of one UALink port (CS 8.5.7), on the port's UPLI streams between the station's UPLI
// blocks (plaintext, a_* in / d_* out) and the TL (protected, t_* out / r_* in). The behaviour is that of
// the Python model dv/model/ualink/sec/engine.py (SecPort); interpretations in docs/spec_notes/sec_notes.md.
//
// Per peer accelerator (one UALink security resource, 8.5.7.8), separately for TX (to the peer) and RX (from
// the peer): the derived key per stream (request / read response / write response), the precomputed next
// key, the epoch, the master key in use (0 / 1) and the IV counter per stream.
//   TX engine: 3 decoupled stages (ingress/collect, multi-flight sec_gcm + metadata ring, egress).
//              KeyDerive flows/jobs and plaintext bypass drain in-flight GCM jobs so epoch transitions
//              and ordering stay bit-exact with SecPort.
//   RX engine: 3 decoupled stages (ingress/collect, multi-flight sec_gcm + metadata ring, egress).
//              KeyDerive messages and plaintext bypass drain in-flight GCM jobs; an integrity failure
//              drops the transaction and any later in-flight slots from that peer, stopping the source (8.5.11).
//   KDF:       one sec_kdf shared by all key derivations (initial keys, next keys).
//   Timers:    dual CS 8.5.7.4.2 swap timers: cfg_swap_delay (start window) and cfg_swap_timeout (watchdog).
// ISOLATE write responses pass unprotected (8.5.3). en = 0: plain pass-through.
// Responses find their peer through the table of outstanding request tags (8.5.1.1, S5).
//
// Accelerator-switch link protection for collectives (CS 8.6, sec_notes S11-S16): one more security resource,
// LNK, for the device at the other end of the link, with master keys of its own (cfg_inc_*).
//   IS_SWITCH = 0 (accelerator port): Collective Requests and Responses use LNK, everything else its peer
//   accelerator's resource, end to end.
//   IS_SWITCH = 1 (switch port): only collective traffic is decrypted at the ingress and encrypted at the
//   egress; the rest passes untouched, still protected end to end (8.6: "shall bypass the crypto engine").
module sec_port
  import ualink_pkg::*;
#(
    parameter int NPEER       = 2,
    parameter int GCM_FLIGHTS = 2,
    parameter bit IS_SWITCH   = 1'b0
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
    input  logic                  cfg_inc_en,         // CS 8.6: protect collective traffic on this link
    input  logic [9:0]            cfg_inc_id,         // the neighbour: Switch ID (accelerator port) / Accelerator ID
    input  logic [9:0]            cfg_inc_port,       // the neighbour's port number
    input  logic [1:0][255:0]     cfg_inc_master,     // INC master keys 0 / 1 (8.6.4)
    input  logic                  start,              // pulse: derive the initial keys (master key 0)
    input  logic                  swap_req,           // pulse: SW key swap (8.5.7.4.2)
    input  logic [15:0]           cfg_swap_delay,     // CS 8.5.7.4.2 swap window delay in cycles (0 = immediate)
    input  logic [15:0]           cfg_swap_timeout,   // CS 8.5.7.4.2 swap completion timeout in cycles (0 = off)
    output logic                  ready,              // initial keys derived
    output logic [15:0]           st_rolls,           // KeyDerive flows started (TX)
    output logic [15:0]           st_swaps,           // key swaps completed (TX)
    output logic [15:0]           st_auth_fail,       // integrity failures (RX)
    output logic [NPEER-1:0]      st_failed,          // RX: source stopped
    output logic                  st_inc_failed,      // RX: neighbour isolated (8.6.7)
    output logic [2:0]            st_err,             // sticky: [0] unknown peer, [1] reserved tag used,
                                                      // [2] an INC KeyRoll reached an accelerator (8.7)
    output logic                  st_swap_active,     // live: swap delay window or swap completion pending
    output logic                  st_swap_timeout,    // sticky: swap completion timer expired (CS 8.5.7.4.2)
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
    input  logic                  a_rd_inc,           // switch port: the response is an INC engine's own
    input  logic                  a_wr_inc,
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
  localparam int NR    = NPEER + 1;                // security resources: the peers, then the link's neighbour
  localparam int PW    = $clog2(NR);
  localparam logic [PW-1:0] LNK = PW'(NPEER);
  localparam int GF_W  = (GCM_FLIGHTS > 1) ? $clog2(GCM_FLIGHTS) : 1;
  localparam int GF_CW = $clog2(GCM_FLIGHTS + 1);
  localparam int OCC_W = $clog2(2 * GCM_FLIGHTS + 2);
  localparam int MSGB  = 296;                      // 4 x (64 data + 8 BE) + 4 address bytes, rounded
  localparam int AADB = 32;                        // 16 + 3 x 4

  localparam logic [1:0] K_REQ = 2'd0, K_RD = 2'd1, K_WR = 2'd2;
  localparam logic [1:0] S_REQ = 2'd0, S_RD = 2'd1, S_WR = 2'd2;
  localparam logic [5:0] CMD_WRITE_MSG = 6'h2A;
  // KeyDerive tags (sec_notes S7): the top 64 are reserved; towards peer i a type-t message uses 0x7FF - 3i - (3 - t)
  localparam logic [10:0] TAG_SEC_BASE = 11'h7C0;
  localparam int LNK_TAG_IDX = 20;                 // the link's KeyDerive tags: 0x7C1 - 0x7C3 (S14)
  localparam logic [3:0] ST_ISOLATE = 4'hF;
  // KDF context / IV device type of the source (Tables 8-9, 8-10, 8-27, 8-28): 1 accelerator, 2 switch
  localparam logic [1:0] DT_TX = IS_SWITCH ? 2'b10 : 2'b01;
  localparam logic [1:0] DT_RX = IS_SWITCH ? 2'b01 : 2'b10;
  // TX jobs the RX engine asks for, per peer
  localparam int J_WR7FD = 0;   // WrRsp to the peer's KEYROLL_REQ
  localparam int J_REQ7FE = 1;  // KEYROLL_RDRSP request
  localparam int J_RD7FE = 2;   // RdRsp to the peer's KEYROLL_RDRSP, then switch our TX read stream
  localparam int J_WR7FF = 3;   // WrRsp to the peer's KEYROLL_WRRSP, then switch our TX write stream
  localparam int J_REQ7FF = 4;  // KEYROLL_WRRSP request
  // TX post actions
  localparam logic [1:0] P_NONE = 2'd0, P_SWREQ = 2'd1, P_SWRD = 2'd2, P_SWWR = 2'd3;

  // ------------------------------------------------------------------ one transaction & flight metadata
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

  typedef struct packed {
    txn_t          txn;
    logic [PW-1:0] p;
    logic [1:0]    post;
    logic          is_kd;
  } tmeta_t;

  typedef struct packed {
    txn_t          txn;
    logic [PW-1:0] p;
    logic          is_kd;
  } rmeta_t;

  typedef struct packed {
    upli_req_t         rq;
    logic [3:0][511:0] dat;
    logic [3:0][63:0]  be;
    logic [3:0]        err;
    logic [3:0]        last;
    logic [3:0][1:0]   off;
    logic [3:0][1:0]   bvc;
    logic [2:0]        nb;
  } req_out_t;

  typedef struct packed {
    logic              is_wr;
    upli_rdrsp_t       rd;
    upli_wrrsp_t       wr;
    logic [3:0][511:0] dat;
    logic [3:0]        err;
    logic [3:0]        last;
    logic [3:0][1:0]   off;
    logic [2:0]        nb;
  } rsp_out_t;

  function automatic logic [GF_W-1:0] gf_inc(input logic [GF_W-1:0] p);
    if (GCM_FLIGHTS == 1) return '0;
    else return (int'(p) == GCM_FLIGHTS - 1) ? '0 : (p + GF_W'(1));
  endfunction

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
    return 11'h7FF - 11'(3 * ((p == LNK) ? LNK_TAG_IDX : int'(p))) - 11'(3 - int'(typ));
  endfunction

  function automatic logic [1:0] tag_type(logic [10:0] tag);
    return 2'(3 - (int'(11'h7FF - tag) % 3));
  endfunction

  function automatic logic is_link_tag(logic [10:0] tag);
    return tag >= sec_tag(LNK, 2'd1) && tag <= sec_tag(LNK, 2'd3);
  endfunction

  // a Request between an accelerator and the switch's INC engines (8.6.5): it uses the link's keys
  function automatic logic is_inc_cmd(logic [5:0] c);
    return c == REQ_CMD_READ_REDUCE || c == REQ_CMD_WRITE_MULTICAST || c == REQ_CMD_WRITE_FULL_MULTICAST ||
           c == REQ_CMD_ATOMIC_NR_MULTICAST || c == REQ_CMD_BLOCK_COLL_INVOKE ||
           c == REQ_CMD_BLOCK_COLL_ALLOCATE || c == REQ_CMD_BLOCK_COLL_DEALLOCATE ||
           c == REQ_CMD_BLOCK_READ || c == REQ_CMD_BLOCK_WRITE_FULL;
  endfunction

  // KeyInfo[1] (Table 2-14): a KeyRoll for an INC switch (8.7)
  function automatic logic is_inc_keyroll(upli_req_t r);
    return r.cmd == CMD_WRITE_MSG && r.meta_data >= 8'd1 && r.meta_data <= 8'd3 && r.attr[1];
  endfunction

  // a KeyDerive message this engine handles; a switch port leaves the accelerators' own ones alone
  function automatic logic is_keyroll(upli_req_t r);
    return IS_SWITCH ? is_inc_keyroll(r) : (r.cmd == CMD_WRITE_MSG && r.tag >= TAG_SEC_BASE);
  endfunction

  function automatic logic [2:0] req_beats(upli_req_t r);
    req_data_e k;
    k = req_cmd_data_kind(r.cmd);
    return (k == REQ_DATA_WRITE || k == REQ_DATA_ATOMIC) ? {1'b0, r.num_beats} + 3'd1 : 3'd0;
  endfunction

  function automatic req_out_t mk_req_out(txn_t t);
    return '{rq: t.rq, dat: t.dat, be: t.be, err: t.err, last: t.last, off: t.off, bvc: t.bvc, nb: t.nb};
  endfunction

  function automatic rsp_out_t mk_rsp_out(txn_t t);
    return '{is_wr: (t.kind == K_WR), rd: t.rd, wr: t.wr, dat: t.dat, err: t.err, last: t.last, off: t.off, nb: t.nb};
  endfunction
  /* verilator lint_on UNUSEDSIGNAL */

  // KeyDerive messages (sec_notes S7)
  function automatic txn_t kr_req(logic [9:0] src, logic [9:0] dst, logic [10:0] tag, logic [1:0] typ, logic swap,
                                  logic inc);
    txn_t t;
    t           = '0;
    t.kind      = K_REQ;
    t.rq.src_phys_acc_id = src;
    t.rq.dst_phys_acc_id = dst;
    t.rq.tag    = tag;
    t.rq.cmd    = CMD_WRITE_MSG;
    t.rq.meta_data = {6'b0, typ};
    t.rq.attr   = {6'b0, inc, swap};
    t.be[0]     = '1;
    t.last[0]   = 1'b1;
    t.nb        = 3'd1;
    return t;
  endfunction

  function automatic txn_t kr_rsp(logic [9:0] src, logic [9:0] dst, logic [10:0] tag, logic is_rd, logic inc);
    txn_t t;
    t      = '0;
    t.kind = is_rd ? K_RD : K_WR;
    t.rd.src_phys_acc_id = src;
    t.rd.dst_phys_acc_id = dst;
    t.rd.tag  = tag;
    t.wr.src_phys_acc_id = src;
    t.wr.dst_phys_acc_id = dst;
    t.wr.tag  = tag;
    t.rd.rsp_type = inc ? RSP_TYPE_INFO_COLLECTIVE : RSP_TYPE_INFO_UNICAST;
    t.wr.rsp_type = inc ? RSP_TYPE_INFO_COLLECTIVE : RSP_TYPE_INFO_UNICAST;
    t.last[0] = 1'b1;
    t.nb      = is_rd ? 3'd1 : 3'd0;
    return t;
  endfunction

  // ------------------------------------------------------------------ per-peer state
  logic [NR-1:0][2:0][255:0] tx_key, rx_key;
  logic [NR-1:0][255:0]      tx_nxt, rx_nxt;
  logic [NR-1:0]             tx_nxt_v, rx_nxt_v, tx_nxt_swap, rx_nxt_swap, tx_mk, rx_mk;
  logic [NR-1:0][31:0]       tx_epoch, rx_epoch, tx_used;
  logic [NR-1:0][2:0][31:0]  tx_ctr, rx_ctr;
  logic [NR-1:0][1:0]        tx_stage, rx_stage;
  logic [NR-1:0]             tx_flow_open_q;
  logic [NR-1:0]             swap_pend, swap_queued, rx_failed;
  logic [15:0]                  swap_tmr_q, swap_to_tmr_q;
  logic                         swap_arm_q, swap_to_arm_q, swap_fire;
  logic [1:0][NR-1:0]        init_pend;          // [0] TX, [1] RX
  logic [NR-1:0][4:0]        jf;                 // TX jobs asked by the RX engine
  logic [NR-1:0][2:0][10:0]  jtag;               // tags of the peer's KeyDerive requests (type 1..3) to echo
  logic [PW-1:0]                tag_peer [2048];
  logic [2047:0]                tag_plain;          // 1 = outbound request went in clear (unconfigured peer)
  logic                         started;
  assign swap_fire      = (swap_req && cfg_swap_delay == 16'd0) || (swap_arm_q && swap_tmr_q == 16'd1);
  assign st_swap_active = swap_arm_q || (|swap_pend) || (|swap_queued);

  // ------------------------------------------------------------------ security resources: the peers and the link
  logic [NR-1:0]      res_en;
  logic [NR-1:0][9:0] res_id, res_port;
  assign res_en   = {cfg_inc_en, cfg_peer_en};
  assign res_id   = {cfg_inc_id, cfg_peer_id};
  assign res_port = {cfg_inc_port, cfg_peer_port};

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
      for (int p = NR - 1; p >= 0; p--) begin
        if (res_en[p] && (init_pend[d][p] || !(d == 0 ? tx_nxt_v[p] : rx_nxt_v[p]))) begin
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
    src = kn_dir ? res_id[kn_p] : cfg_acc_id;
    dst = kn_dir ? cfg_acc_id : res_id[kn_p];
    prt = kn_dir ? res_port[kn_p] : cfg_port_num;
    if (kn_p == LNK) begin             // Tables 8-27 / 8-28, with the source port above the device type (S12)
      kdf_ctx    = {4'b0, prt, kn_dir ? DT_RX : DT_TX, 6'b0, src, 6'b0, dst, 8'b0, ep};
      kdf_master = cfg_inc_master[mk];
    end else begin                     // Table 8-7
      kdf_ctx    = {6'b0, src, 6'b0, dst, 6'b0, prt, 8'b0, ep};
      kdf_master = cfg_master[mk];
    end
  end
  assign kdf_start = en && started && kn_v && !kdf_busy && !kj_v_q;

  /* verilator lint_off PINCONNECTEMPTY */
  sec_kdf u_kdf (
      .clk, .rst_n, .start(kdf_start), .master(kdf_master), .context_x(kdf_ctx), .busy(kdf_busy),
      .done(kdf_done), .key(kdf_key)
  );
  /* verilator lint_on PINCONNECTEMPTY */

  // ------------------------------------------------------------------ Multi-flight GCM units
  logic              tg_start, tg_out_ready, tg_in_ready, tg_active, tg_done;
  logic              rg_start, rg_out_ready, rg_in_ready, rg_active, rg_done;
  logic [255:0]      tg_key, rg_key;
  logic [95:0]       tg_iv, rg_iv;
  gjob_t             tg_job, rg_job;
  logic [8*MSGB-1:0] tg_out, rg_out;
  logic [63:0]       tg_tag, rg_tag;

  /* verilator lint_off PINCONNECTEMPTY */
  sec_gcm #(.AADB(AADB), .MSGB(MSGB), .NFLIGHT(GCM_FLIGHTS)) u_tgcm (
      .clk, .rst_n(rst_n && en), .start(tg_start), .encrypt(1'b1), .enc_en(cfg_enc),
      .pcrc_en(cfg_pcrc && cfg_auth), .key(tg_key), .iv(tg_iv), .aad(tg_job.aad), .aad_len(tg_job.alen),
      .msg(tg_job.msg), .mask(tg_job.mask), .msg_len(tg_job.mlen), .out_ready(tg_out_ready),
      .in_ready(tg_in_ready), .active(tg_active), .busy(), .done(tg_done), .out(tg_out), .tag(tg_tag)
  );
  sec_gcm #(.AADB(AADB), .MSGB(MSGB), .NFLIGHT(GCM_FLIGHTS)) u_rgcm (
      .clk, .rst_n(rst_n && en), .start(rg_start), .encrypt(1'b0), .enc_en(cfg_enc),
      .pcrc_en(cfg_pcrc && cfg_auth), .key(rg_key), .iv(rg_iv), .aad(rg_job.aad), .aad_len(rg_job.alen),
      .msg(rg_job.msg), .mask(rg_job.mask), .msg_len(rg_job.mlen), .out_ready(rg_out_ready),
      .in_ready(rg_in_ready), .active(rg_active), .busy(), .done(rg_done), .out(rg_out), .tag(rg_tag)
  );
  /* verilator lint_on PINCONNECTEMPTY */

  // ================================================================== TX engine (3 stages)
  typedef enum logic [1:0] {TI_IDLE, TI_COLL, TI_PUSH} tist_e;
  tist_e            ti_s_q;
  txn_t             ti_b_q;
  logic [PW-1:0]    ti_p_q;
  logic [1:0]       ti_sm_q;
  logic             ti_plain_q;
  logic             ti_drop_q;
  logic             ti_acc_q;
  logic [1:0]       ti_post_q;
  logic             ti_kd_q;
  logic [2:0]       ti_cnt_q;
  logic [1:0]       trr_q;
  logic             tx_kd_inflight_q;

  tmeta_t           tmeta_q [GCM_FLIGHTS];
  logic [GF_W-1:0]  tmeta_wr_q, tmeta_rd_q;
  logic [GF_CW-1:0] tg_req_cnt_q;
  tmeta_t           tm_head;

  // Separate TX Request and Response output queues so blocked Requests never block Responses (CS 9.4)
  req_out_t         to_req_q [GCM_FLIGHTS];
  logic [GF_W-1:0]  to_req_wr_q, to_req_rd_q;
  logic [GF_CW-1:0] to_req_cnt_q;
  logic             to_req_hdr_q;
  logic [2:0]       to_req_bcnt_q;
  req_out_t         to_req_head;

  logic             to_rsp_v_q;
  rsp_out_t         to_rsp_b_q;
  logic [2:0]       to_rsp_cnt_q;

  always_comb begin
    tm_head     = '0;
    to_req_head = '0;
    for (int s = 0; s < GCM_FLIGHTS; s++) begin
      if (tmeta_rd_q == GF_W'(s)) tm_head = tmeta_q[s];
      if (to_req_rd_q == GF_W'(s)) to_req_head = to_req_q[s];
    end
  end

  logic [OCC_W-1:0] tx_req_occ;
  logic             tx_req_can_accept;
  assign tx_req_occ        = OCC_W'(to_req_cnt_q) + OCC_W'(tg_req_cnt_q)
                           + OCC_W'(ti_s_q != TI_IDLE && ti_b_q.kind == K_REQ);
  assign tx_req_can_accept = int'(tx_req_occ) < GCM_FLIGHTS;

  // job selection (TI_IDLE)
  logic          tj_v, tj_is_req, tj_can_go;       // a job asked by the RX engine
  logic [PW-1:0] tj_p;
  logic [2:0]    tj_k;
  logic          tf_v, tf_can_go;                  // a KeyDerive flow to start
  logic [PW-1:0] tf_p;
  logic [1:0]    ta_sel;                           // accelerator stream chosen (3 = none)
  logic [PW:0]   ta_peer;
  logic          ta_inc, ta_rsvd, ta_dead;         // collective; reserved tag used; neighbour isolated (8.6.7)
  always_comb begin
    tj_v = 1'b0;
    tj_p = '0;
    tj_k = '0;
    tf_v = 1'b0;
    tf_p = '0;
    for (int p = NR - 1; p >= 0; p--) begin
      if (jf[p] != '0 && !(PW'(p) == LNK && rx_failed[p])) begin
        tj_v = 1'b1;
        tj_p = PW'(p);
        for (int k = 4; k >= 0; k--) if (jf[p][k]) tj_k = 3'(k);
      end
      if (res_en[p] && tx_stage[p] == 2'd0 && tx_used[p] >= cfg_threshold && tx_nxt_v[p]
          && !(PW'(p) == LNK && rx_failed[p])) begin
        tf_v = 1'b1;
        tf_p = PW'(p);
      end
    end
    tj_is_req = (tj_k == 3'(J_REQ7FE) || tj_k == 3'(J_REQ7FF));
    tj_can_go = tj_v && (!tj_is_req || tx_req_can_accept);
    tf_can_go = tf_v && tx_req_can_accept;

    ta_sel = 2'd3;
    for (int i = 2; i >= 0; i--) begin
      case (2'((int'(trr_q) + i) % 3))
        2'd0:    if (a_req_v && tx_req_can_accept && !tj_v && !tf_v) ta_sel = 2'd0;
        2'd1:    if (a_rd_v) ta_sel = 2'd1;
        default: if (a_wr_v) ta_sel = 2'd2;
      endcase
    end
    case (ta_sel)
      2'd0: begin
        ta_inc  = is_inc_cmd(a_req.cmd);
        ta_peer = find(a_req.dst_phys_acc_id, cfg_peer_id, cfg_peer_en);
      end
      2'd1: begin
        ta_inc  = IS_SWITCH ? a_rd_inc : (a_rd.rsp_type != RSP_TYPE_INFO_UNICAST);
        ta_peer = find(a_rd.dst_phys_acc_id, cfg_peer_id, cfg_peer_en);
      end
      default: begin
        ta_inc  = IS_SWITCH ? a_wr_inc : (a_wr.rsp_type != RSP_TYPE_INFO_UNICAST);
        ta_peer = find(a_wr.dst_phys_acc_id, cfg_peer_id, cfg_peer_en);
      end
    endcase
    if (ta_inc) ta_peer = {cfg_inc_en, LNK};
    else if (IS_SWITCH) ta_peer = '0;              // passes, protected end to end
    ta_rsvd = ta_sel == 2'd0 && a_req.tag >= TAG_SEC_BASE && (ta_inc || !IS_SWITCH);
    ta_dead = ta_peer == {1'b1, LNK} && rx_failed[LNK];
  end

  logic t_go_job, t_go_flow, t_go_acc;
  assign t_go_job   = en && ready && ti_s_q == TI_IDLE && !tx_kd_inflight_q && !tg_active && tj_can_go;
  assign t_go_flow  = en && ready && ti_s_q == TI_IDLE && !tx_kd_inflight_q && !tg_active && !tj_can_go && tf_can_go;
  assign t_go_acc   = en && ready && ti_s_q == TI_IDLE && !tx_kd_inflight_q
                      && !tj_can_go && !tf_can_go && ta_sel != 2'd3;

  // accelerator-side pops
  logic ta_req_pop, ta_rd_pop, ta_wr_pop, ta_orig_pop, ta_rdc_pop;
  assign ta_req_pop  = t_go_acc && ta_sel == 2'd0;
  assign ta_rd_pop   = (t_go_acc && ta_sel == 2'd1) || ta_rdc_pop;
  assign ta_wr_pop   = t_go_acc && ta_sel == 2'd2;
  assign ta_orig_pop = ti_s_q == TI_COLL && ti_b_q.kind == K_REQ && a_orig_v;
  assign ta_rdc_pop  = ti_s_q == TI_COLL && ti_b_q.kind == K_RD && a_rd_v;

  // the transaction the selection starts; answers echo the tag of the peer's KeyDerive request
  txn_t t_new;
  always_comb begin
    logic [9:0]    pid;
    logic [PW-1:0] p;
    p     = tj_v ? tj_p : tf_p;
    pid   = res_id[p];
    t_new = '0;
    if (t_go_job) begin
      case (tj_k)
        3'(J_WR7FD):  t_new = kr_rsp(cfg_acc_id, pid, jtag[p][0], 1'b0, p == LNK);
        3'(J_REQ7FE): t_new = kr_req(cfg_acc_id, pid, sec_tag(p, 2'd2), 2'd2, 1'b0, p == LNK && !IS_SWITCH);
        3'(J_RD7FE):  t_new = kr_rsp(cfg_acc_id, pid, jtag[p][1], 1'b1, p == LNK);
        3'(J_WR7FF):  t_new = kr_rsp(cfg_acc_id, pid, jtag[p][2], 1'b0, p == LNK);
        default:      t_new = kr_req(cfg_acc_id, pid, sec_tag(p, 2'd3), 2'd3, 1'b0, p == LNK && !IS_SWITCH);
      endcase
    end else if (t_go_flow) begin
      t_new = kr_req(cfg_acc_id, pid, sec_tag(p, 2'd1), 2'd1, tx_nxt_swap[tf_p], p == LNK && !IS_SWITCH);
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

  logic t_plain_go, tg_pop, tg_req_push, tg_req_pop;
  assign tg_job       = mk_job(ti_b_q);
  assign tg_key       = tx_key[ti_p_q][ti_sm_q];
  // Table 8-8; the link: Tables 8-9 / 8-10 with the source port above the device type (S12)
  assign tg_iv        = (ti_p_q == LNK)
                        ? {28'b0, cfg_port_num, DT_TX, cfg_acc_id, cfg_inc_id, ti_sm_q, 2'b0, tx_ctr[ti_p_q][ti_sm_q]}
                        : {30'b0, cfg_acc_id, res_id[ti_p_q], cfg_port_num, ti_sm_q, 2'b0, tx_ctr[ti_p_q][ti_sm_q]};
  assign tg_start     = ti_s_q == TI_PUSH && !ti_plain_q && tg_in_ready;
  assign t_plain_go   = ti_s_q == TI_PUSH && ti_plain_q && !tg_active
                        && ((ti_b_q.kind == K_REQ) ? (int'(to_req_cnt_q) < GCM_FLIGHTS) : !to_rsp_v_q);
  assign tg_out_ready = (tm_head.txn.kind == K_REQ) ? (int'(to_req_cnt_q) < GCM_FLIGHTS) : !to_rsp_v_q;
  assign tg_pop       = tg_done && tg_out_ready;
  assign tg_req_push  = tg_start && (ti_b_q.kind == K_REQ);
  assign tg_req_pop   = tg_pop && (tm_head.txn.kind == K_REQ);

  // TX output to the TL
  logic to_req_v, e_t_req_v, e_t_orig_v, e_t_rd_v, e_t_wr_v;
  logic t_req_push, t_req_pop, t_rsp_push, t_rsp_pop;
  txn_t t_push_txn;
  logic t_mute;           // 8.6.7: nothing more goes to an isolated neighbour, also from inside u_tgcm
  assign t_mute = tm_head.p == LNK && rx_failed[LNK];

  always_comb begin
    if (tg_pop) begin
      t_push_txn             = apply(tm_head.txn, tg_out);
      t_push_txn.rq.auth_tag = cfg_auth ? tg_tag : 64'b0;
      t_push_txn.rd.auth_tag = cfg_auth ? tg_tag : 64'b0;
      t_push_txn.wr.auth_tag = cfg_auth ? tg_tag : 64'b0;
    end else begin
      t_push_txn = ti_b_q;
    end
  end

  assign to_req_v   = to_req_cnt_q != '0;
  assign e_t_req_v  = to_req_v && !to_req_hdr_q;
  assign e_t_orig_v = to_req_v && (to_req_bcnt_q < to_req_head.nb);
  assign e_t_rd_v   = to_rsp_v_q && !to_rsp_b_q.is_wr && (to_rsp_cnt_q < to_rsp_b_q.nb);
  assign e_t_wr_v   = to_rsp_v_q && to_rsp_b_q.is_wr;

  assign t_req_push = (tg_pop && !t_mute && tm_head.txn.kind == K_REQ) || (t_plain_go && ti_b_q.kind == K_REQ);
  assign t_req_pop  = to_req_v && (to_req_hdr_q || (e_t_req_v && t_req_r))
                      && ((to_req_bcnt_q + 3'(e_t_orig_v && t_orig_r)) == to_req_head.nb);
  assign t_rsp_push = (tg_pop && !t_mute && tm_head.txn.kind != K_REQ) || (t_plain_go && ti_b_q.kind != K_REQ);
  assign t_rsp_pop  = to_rsp_v_q && (to_rsp_b_q.is_wr ? t_wr_r
                      : ((to_rsp_cnt_q + 3'(e_t_rd_v && t_rd_r)) == to_rsp_b_q.nb));

  always_comb begin
    t_req          = to_req_head.rq;
    t_orig         = '0;
    t_orig.port_id = to_req_head.rq.port_id;
    t_orig.data    = to_req_head.dat[to_req_bcnt_q[1:0]];
    t_orig.byte_en = to_req_head.be[to_req_bcnt_q[1:0]];
    t_orig.offset  = to_req_head.off[to_req_bcnt_q[1:0]];
    t_orig.last    = to_req_head.last[to_req_bcnt_q[1:0]];
    t_orig.error   = to_req_head.err[to_req_bcnt_q[1:0]];
    t_orig.vc      = to_req_head.bvc[to_req_bcnt_q[1:0]];
    t_rd            = to_rsp_b_q.rd;
    t_rd.data       = to_rsp_b_q.dat[to_rsp_cnt_q[1:0]];
    t_rd.offset     = to_rsp_b_q.off[to_rsp_cnt_q[1:0]];
    t_rd.last       = to_rsp_b_q.last[to_rsp_cnt_q[1:0]];
    t_rd.data_error = to_rsp_b_q.err[to_rsp_cnt_q[1:0]];
    t_wr            = to_rsp_b_q.wr;
    if (!en) begin
      t_req  = a_req;
      t_orig = a_orig;
      t_rd   = a_rd;
      t_wr   = a_wr;
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n || !en) begin
      ti_s_q           <= TI_IDLE;
      trr_q            <= '0;
      ti_cnt_q         <= '0;
      ti_plain_q       <= 1'b0;
      ti_drop_q        <= 1'b0;
      ti_acc_q         <= 1'b0;
      ti_post_q        <= P_NONE;
      ti_kd_q          <= 1'b0;
      ti_p_q           <= '0;
      ti_sm_q          <= '0;
      tx_kd_inflight_q <= 1'b0;
      tmeta_wr_q       <= '0;
      tmeta_rd_q       <= '0;
      tg_req_cnt_q     <= '0;
      to_req_wr_q      <= '0;
      to_req_rd_q      <= '0;
      to_req_cnt_q     <= '0;
      to_req_hdr_q     <= 1'b0;
      to_req_bcnt_q    <= '0;
      to_rsp_v_q       <= 1'b0;
      to_rsp_cnt_q     <= '0;
    end else begin
      case ({tg_req_push, tg_req_pop})
        2'b10:   tg_req_cnt_q <= tg_req_cnt_q + GF_CW'(1);
        2'b01:   tg_req_cnt_q <= tg_req_cnt_q - GF_CW'(1);
        default: ;
      endcase
      // Stage 1: TX Ingress / Collect / Push
      case (ti_s_q)
        TI_IDLE: begin
          if (t_go_job || t_go_flow || t_go_acc) begin
            ti_b_q     <= t_new;
            ti_cnt_q   <= 3'd1;          // a read response's first beat is in t_new
            ti_plain_q <= 1'b0;
            ti_drop_q  <= 1'b0;
            ti_acc_q   <= t_go_acc;
            ti_post_q  <= P_NONE;
            ti_kd_q    <= t_go_job || t_go_flow;
            if (t_go_job) begin
              tx_kd_inflight_q <= 1'b1;
              ti_p_q           <= tj_p;
              case (tj_k)
                3'(J_WR7FD): begin ti_sm_q <= S_WR; ti_s_q <= TI_PUSH; end
                3'(J_REQ7FE), 3'(J_REQ7FF): begin ti_sm_q <= S_REQ; ti_s_q <= TI_PUSH; end
                3'(J_RD7FE): begin ti_sm_q <= S_RD; ti_post_q <= P_SWRD; ti_s_q <= TI_PUSH; end
                default: begin ti_sm_q <= S_WR; ti_post_q <= P_SWWR; ti_s_q <= TI_PUSH; end
              endcase
              if (tj_k != 3'(J_RD7FE)) ti_cnt_q <= '0;
            end else if (t_go_flow) begin
              tx_kd_inflight_q <= 1'b1;
              ti_p_q           <= tf_p;
              ti_sm_q          <= S_REQ;
              ti_post_q        <= P_SWREQ;
              ti_cnt_q         <= '0;
              ti_s_q           <= TI_PUSH;
            end else begin
              trr_q  <= (ta_sel == 2'd2) ? 2'd0 : ta_sel + 2'd1;
              ti_p_q <= ta_peer[PW-1:0];
              case (ta_sel)
                2'd0: begin
                  ti_sm_q  <= S_REQ;
                  ti_cnt_q <= '0;
                  if (ta_rsvd) begin
                    // CS 8.5.7.4.1: block accelerator requests using reserved KeyDerive tags
                    ti_drop_q <= 1'b1;
                    ti_s_q    <= (req_beats(a_req) != '0) ? TI_COLL : TI_IDLE;
                  end else begin
                    ti_s_q <= (req_beats(a_req) != '0) ? TI_COLL : TI_PUSH;
                  end
                end
                2'd1: begin
                  ti_sm_q <= S_RD;
                  ti_s_q  <= (a_rd.num_beats != 2'd0) ? TI_COLL : TI_PUSH;
                end
                default: begin
                  ti_sm_q  <= S_WR;
                  ti_cnt_q <= '0;
                  if (a_wr.status == ST_ISOLATE) ti_plain_q <= 1'b1;
                  ti_s_q <= TI_PUSH;
                end
              endcase
              if (ta_dead) begin                   // 8.6.7: dropped, the neighbour gets nothing more
                ti_drop_q <= 1'b1;
                ti_s_q    <= ((ta_sel == 2'd0 && req_beats(a_req) != '0) || (ta_sel == 2'd1 && a_rd.num_beats != '0))
                             ? TI_COLL : TI_IDLE;
              end
              if (!ta_peer[PW] && !ta_rsvd) begin  // unconfigured peer: clear; switch: end-to-end traffic as it is
                ti_plain_q <= 1'b1;
                if ((ta_sel == 2'd0 && req_beats(a_req) != '0) || (ta_sel == 2'd1 && a_rd.num_beats != '0)) begin
                  ti_s_q <= TI_COLL;
                end else begin
                  ti_s_q   <= TI_PUSH;
                  ti_cnt_q <= '0;
                end
              end
            end
          end
        end
        TI_COLL: begin
          if (ta_orig_pop || ta_rdc_pop) begin
            ti_b_q.dat[ti_cnt_q[1:0]]  <= ta_orig_pop ? (a_orig.error ? 512'b0 : a_orig.data)
                                                      : (a_rd.data_error ? 512'b0 : a_rd.data);
            ti_b_q.be[ti_cnt_q[1:0]]   <= ta_orig_pop ? a_orig.byte_en : 64'b0;
            ti_b_q.err[ti_cnt_q[1:0]]  <= ta_orig_pop ? a_orig.error : a_rd.data_error;
            ti_b_q.off[ti_cnt_q[1:0]]  <= ta_orig_pop ? a_orig.offset : a_rd.offset;
            ti_b_q.last[ti_cnt_q[1:0]] <= ta_orig_pop ? a_orig.last : a_rd.last;
            ti_b_q.bvc[ti_cnt_q[1:0]]  <= ta_orig_pop ? a_orig.vc : a_rd.vc;
            ti_cnt_q <= ti_cnt_q + 3'd1;
            if (ti_cnt_q + 3'd1 == ti_b_q.nb) begin
              ti_s_q   <= ti_drop_q ? TI_IDLE : TI_PUSH;
              ti_cnt_q <= '0;
            end
          end
        end
        TI_PUSH: begin
          if (tg_start) begin
            for (int s = 0; s < GCM_FLIGHTS; s++) begin
              if (tmeta_wr_q == GF_W'(s)) begin
                tmeta_q[s].txn   <= ti_b_q;
                tmeta_q[s].p     <= ti_p_q;
                tmeta_q[s].post  <= ti_post_q;
                tmeta_q[s].is_kd <= ti_kd_q;
              end
            end
            tmeta_wr_q <= gf_inc(tmeta_wr_q);
            ti_s_q     <= TI_IDLE;
          end else if (t_plain_go) begin
            ti_s_q <= TI_IDLE;
          end
        end
        default: ti_s_q <= TI_IDLE;
      endcase

      // Stage 3: TX Egress (separate Request & Response queues to t_*)
      if (tg_pop) begin
        tmeta_rd_q <= gf_inc(tmeta_rd_q);
        if (tm_head.is_kd) tx_kd_inflight_q <= 1'b0;
      end

      if (t_req_push) begin
        for (int s = 0; s < GCM_FLIGHTS; s++) begin
          if (to_req_wr_q == GF_W'(s)) to_req_q[s] <= mk_req_out(t_push_txn);
        end
        to_req_wr_q <= gf_inc(to_req_wr_q);
      end
      if (t_req_pop) begin
        to_req_rd_q   <= gf_inc(to_req_rd_q);
        to_req_hdr_q  <= 1'b0;
        to_req_bcnt_q <= '0;
      end else if (to_req_v) begin
        if (e_t_req_v && t_req_r)   to_req_hdr_q  <= 1'b1;
        if (e_t_orig_v && t_orig_r) to_req_bcnt_q <= to_req_bcnt_q + 3'd1;
      end
      case ({t_req_push, t_req_pop})
        2'b10:   to_req_cnt_q <= to_req_cnt_q + GF_CW'(1);
        2'b01:   to_req_cnt_q <= to_req_cnt_q - GF_CW'(1);
        default: ;
      endcase

      if (t_rsp_push) begin
        to_rsp_v_q   <= 1'b1;
        to_rsp_b_q   <= mk_rsp_out(t_push_txn);
        to_rsp_cnt_q <= '0;
      end else if (t_rsp_pop) begin
        to_rsp_v_q   <= 1'b0;
        to_rsp_cnt_q <= '0;
      end else if (to_rsp_v_q && e_t_rd_v && t_rd_r) begin
        to_rsp_cnt_q <= to_rsp_cnt_q + 3'd1;
      end
    end
  end

  // ================================================================== RX engine (3 stages)
  typedef enum logic [1:0] {RI_IDLE, RI_COLL, RI_PUSH} rist_e;
  rist_e            ri_s_q;
  txn_t             ri_b_q;
  logic [PW-1:0]    ri_p_q;
  logic [1:0]       ri_sm_q;
  logic             ri_plain_q;
  logic             ri_drop_q;
  logic             ri_kd_q;
  logic [2:0]       ri_cnt_q;
  logic [1:0]       rrr_q;
  logic             rx_kd_inflight_q;

  rmeta_t           rmeta_q [GCM_FLIGHTS];
  logic [GF_W-1:0]  rmeta_wr_q, rmeta_rd_q;
  logic [GF_CW-1:0] rg_req_cnt_q;
  rmeta_t           rm_head;

  // Separate RX Request and Response output queues so blocked Requests never block Responses (CS 9.4)
  req_out_t         ro_req_q [GCM_FLIGHTS];
  logic [GF_W-1:0]  ro_req_wr_q, ro_req_rd_q;
  logic [GF_CW-1:0] ro_req_cnt_q;
  logic             ro_req_hdr_q;
  logic [2:0]       ro_req_bcnt_q;
  req_out_t         ro_req_head;

  logic             ro_rsp_v_q;
  rsp_out_t         ro_rsp_b_q;
  logic [2:0]       ro_rsp_cnt_q;

  always_comb begin
    rm_head     = '0;
    ro_req_head = '0;
    for (int s = 0; s < GCM_FLIGHTS; s++) begin
      if (rmeta_rd_q == GF_W'(s)) rm_head = rmeta_q[s];
      if (ro_req_rd_q == GF_W'(s)) ro_req_head = ro_req_q[s];
    end
  end

  logic [OCC_W-1:0] rx_req_occ;
  logic             rx_req_can_accept;
  assign rx_req_occ        = OCC_W'(ro_req_cnt_q) + OCC_W'(rg_req_cnt_q)
                           + OCC_W'(ri_s_q != RI_IDLE && ri_b_q.kind == K_REQ && !ri_kd_q);
  assign rx_req_can_accept = int'(rx_req_occ) < GCM_FLIGHTS;

  logic [PW:0]   rq_peer;
  logic [PW-1:0] rd_peer, wr_peer;
  logic          r_rd_plain, r_wr_plain;
  logic          rq_lnk, rd_lnk, wr_lnk;     // collective traffic and the link's own KeyDerive messages
  logic          rq_kr, rq_ok, rq_is_kd, rd_is_kd, wr_is_kd, rq_need_swapsel, rx_kd_wait, rx_drained, rq_swapsel;
  logic [1:0]    ra_sel;
  assign rx_drained = !rg_active && !ro_rsp_v_q;

  always_comb begin
    logic [PW-1:0] p;
    // 8.6.5: a switch port tells collective traffic by ReqCmd / RspTypeInfo; an accelerator port tells
    // Requests by ReqCmd and Responses by the tag of the Request they answer
    rq_lnk     = is_inc_cmd(r_req.cmd) || (is_keyroll(r_req) && (IS_SWITCH || is_link_tag(r_req.tag)));
    rd_lnk     = IS_SWITCH && r_rd.rsp_type != RSP_TYPE_INFO_UNICAST;
    wr_lnk     = IS_SWITCH && r_wr.rsp_type != RSP_TYPE_INFO_UNICAST;
    rq_peer    = rq_lnk ? {cfg_inc_en, LNK} : IS_SWITCH ? '0 : find(r_req.src_phys_acc_id, cfg_peer_id, cfg_peer_en);
    rd_peer    = IS_SWITCH ? LNK : tag_peer[r_rd.tag];
    wr_peer    = IS_SWITCH ? LNK : tag_peer[r_wr.tag];
    r_rd_plain = IS_SWITCH ? !(rd_lnk && cfg_inc_en) : tag_plain[r_rd.tag];
    r_wr_plain = (r_wr.status == ST_ISOLATE) || (IS_SWITCH ? !(wr_lnk && cfg_inc_en) : tag_plain[r_wr.tag]);
    p          = rq_peer[PW-1:0];
    rq_kr      = is_keyroll(r_req) && r_req.meta_data == 8'd1 && (IS_SWITCH || !r_req.attr[1]);
    // a KEYROLL_REQ waits for the previous flow and for the next key (S6)
    rq_ok           = !rq_kr || !rq_peer[PW] || rx_failed[p]
                      || (rx_stage[p] == 2'd0 && rx_nxt_v[p] && rx_nxt_swap[p] == r_req.attr[0]);
    rq_is_kd        = rq_peer[PW] && !rx_failed[p] && is_keyroll(r_req);
    rd_is_kd        = !r_rd_plain && !rx_failed[rd_peer] && r_rd.tag >= TAG_SEC_BASE;
    wr_is_kd        = !r_wr_plain && !rx_failed[wr_peer] && r_wr.tag >= TAG_SEC_BASE;
    rq_need_swapsel = r_req_v && rq_kr && rq_peer[PW] && !rx_failed[p]
                      && rx_stage[p] == 2'd0 && rx_nxt_swap[p] != r_req.attr[0];
    rx_kd_wait      = rq_need_swapsel || (r_req_v && rq_ok && rq_is_kd) || (r_rd_v && rd_is_kd)
                      || (r_wr_v && wr_is_kd);
    rq_swapsel      = en && ready && ri_s_q == RI_IDLE && !rx_kd_inflight_q && rx_drained && rq_need_swapsel;

    ra_sel = 2'd3;
    if (!(rx_kd_wait && !rx_drained)) begin
      for (int i = 2; i >= 0; i--) begin
        case (2'((int'(rrr_q) + i) % 3))
          2'd0:    if (r_req_v && rq_ok && (rq_is_kd || rx_req_can_accept)) ra_sel = 2'd0;
          2'd1:    if (r_rd_v) ra_sel = 2'd1;
          default: if (r_wr_v) ra_sel = 2'd2;
        endcase
      end
    end
  end

  // 8.7, from a source without a security resource (KeyRolls always have a data beat, so RI_COLL drops it)
  logic rq_inc_bad;
  assign rq_inc_bad = !IS_SWITCH && !rq_peer[PW] && is_inc_keyroll(r_req);

  logic r_go;
  assign r_go = en && ready && ri_s_q == RI_IDLE && !rx_kd_inflight_q && ra_sel != 2'd3;
  logic ra_req_pop, ra_rd_pop, ra_wr_pop, ra_orig_pop, ra_rdc_pop;
  assign ra_req_pop  = r_go && ra_sel == 2'd0;
  assign ra_rd_pop   = (r_go && ra_sel == 2'd1) || ra_rdc_pop;
  assign ra_wr_pop   = r_go && ra_sel == 2'd2;
  assign ra_orig_pop = ri_s_q == RI_COLL && ri_b_q.kind == K_REQ && r_orig_v;
  assign ra_rdc_pop  = ri_s_q == RI_COLL && ri_b_q.kind == K_RD && r_rd_v;

  logic r_plain_go, r_push_drop, rg_req_push, rg_req_pop;
  assign rg_job       = mk_job(ri_b_q);
  assign rg_key       = rx_key[ri_p_q][ri_sm_q];
  assign rg_iv        = (ri_p_q == LNK)
                        ? {28'b0, cfg_inc_port, DT_RX, cfg_inc_id, cfg_acc_id, ri_sm_q, 2'b0, rx_ctr[ri_p_q][ri_sm_q]}
                        : {30'b0, res_id[ri_p_q], cfg_acc_id, res_port[ri_p_q], ri_sm_q, 2'b0,
                           rx_ctr[ri_p_q][ri_sm_q]};
  assign r_push_drop  = ri_s_q == RI_PUSH && !ri_plain_q && rx_failed[ri_p_q];
  assign rg_start     = ri_s_q == RI_PUSH && !ri_plain_q && !rx_failed[ri_p_q] && rg_in_ready;
  assign r_plain_go   = ri_s_q == RI_PUSH && ri_plain_q && !rg_active
                        && ((ri_b_q.kind == K_REQ) ? (int'(ro_req_cnt_q) < GCM_FLIGHTS) : !ro_rsp_v_q);
  assign rg_out_ready = (rm_head.txn.kind == K_REQ) ? (rm_head.is_kd || int'(ro_req_cnt_q) < GCM_FLIGHTS) : !ro_rsp_v_q;

  // classification of a checked transaction at the head of u_rgcm (header fields are in clear)
  logic r_inc_bad;        // 8.7: a KeyRoll with INC KeyRoll set is not for an accelerator: dropped, error
  logic r_tag_bad, r_kr_rqs, r_kr_req, r_kr_rd, r_kr_wr, r_kr_rsp_rd, r_kr_rsp_wr, r_kr_rsp_req;
  logic [63:0] r_got_tag;
  always_comb begin
    r_got_tag    = (rm_head.txn.kind == K_REQ) ? rm_head.txn.rq.auth_tag
                 : (rm_head.txn.kind == K_RD)  ? rm_head.txn.rd.auth_tag : rm_head.txn.wr.auth_tag;
    r_tag_bad    = cfg_auth && rg_tag != r_got_tag;
    r_inc_bad    = !IS_SWITCH && rm_head.txn.kind == K_REQ && is_inc_keyroll(rm_head.txn.rq);
    r_kr_rqs     = rm_head.txn.kind == K_REQ && is_keyroll(rm_head.txn.rq) && !r_inc_bad;
    r_kr_req     = r_kr_rqs && rm_head.txn.rq.meta_data == 8'd1;
    r_kr_rd      = r_kr_rqs && rm_head.txn.rq.meta_data == 8'd2;
    r_kr_wr      = r_kr_rqs && rm_head.txn.rq.meta_data == 8'd3;
    r_kr_rsp_rd  = rm_head.txn.kind == K_RD && rm_head.txn.rd.tag >= TAG_SEC_BASE
                   && tag_type(rm_head.txn.rd.tag) == 2'd2;
    r_kr_rsp_wr  = rm_head.txn.kind == K_WR && rm_head.txn.wr.tag >= TAG_SEC_BASE
                   && tag_type(rm_head.txn.wr.tag) == 2'd3;
    r_kr_rsp_req = rm_head.txn.kind == K_WR && rm_head.txn.wr.tag >= TAG_SEC_BASE
                   && tag_type(rm_head.txn.wr.tag) == 2'd1;
  end
  logic r_check, r_consume, r_valid_pop;
  assign r_check     = rg_done && rg_out_ready;
  assign r_consume   = r_inc_bad || r_kr_rqs || r_kr_rsp_rd || r_kr_rsp_wr || r_kr_rsp_req;
  assign r_valid_pop = r_check && !rx_failed[rm_head.p] && !r_tag_bad && !r_consume;
  assign rg_req_push = rg_start && (ri_b_q.kind == K_REQ) && !ri_kd_q;
  assign rg_req_pop  = r_check && (rm_head.txn.kind == K_REQ) && !rm_head.is_kd;

  // RX output to the accelerator
  logic ro_req_v, e_d_req_v, e_d_orig_v, e_d_rd_v, e_d_wr_v;
  logic r_req_push, r_req_pop, r_rsp_push, r_rsp_pop;
  txn_t r_push_txn;

  always_comb begin
    if (r_check) begin
      r_push_txn             = apply(rm_head.txn, rg_out);
      r_push_txn.rq.auth_tag = '0;
      r_push_txn.rd.auth_tag = '0;
      r_push_txn.wr.auth_tag = '0;
    end else begin
      r_push_txn = ri_b_q;
    end
  end

  assign ro_req_v   = ro_req_cnt_q != '0;
  assign e_d_req_v  = ro_req_v && !ro_req_hdr_q;
  assign e_d_orig_v = ro_req_v && (ro_req_bcnt_q < ro_req_head.nb);
  assign e_d_rd_v   = ro_rsp_v_q && !ro_rsp_b_q.is_wr && (ro_rsp_cnt_q < ro_rsp_b_q.nb);
  assign e_d_wr_v   = ro_rsp_v_q && ro_rsp_b_q.is_wr;

  assign r_req_push = (r_valid_pop && rm_head.txn.kind == K_REQ) || (r_plain_go && ri_b_q.kind == K_REQ);
  assign r_req_pop  = ro_req_v && (ro_req_hdr_q || (e_d_req_v && d_req_r))
                      && ((ro_req_bcnt_q + 3'(e_d_orig_v && d_orig_r)) == ro_req_head.nb);
  assign r_rsp_push = (r_valid_pop && rm_head.txn.kind != K_REQ) || (r_plain_go && ri_b_q.kind != K_REQ);
  assign r_rsp_pop  = ro_rsp_v_q && (ro_rsp_b_q.is_wr ? d_wr_r
                      : ((ro_rsp_cnt_q + 3'(e_d_rd_v && d_rd_r)) == ro_rsp_b_q.nb));

  always_comb begin
    d_req          = ro_req_head.rq;
    d_orig         = '0;
    d_orig.port_id = ro_req_head.rq.port_id;
    d_orig.data    = ro_req_head.dat[ro_req_bcnt_q[1:0]];
    d_orig.byte_en = ro_req_head.be[ro_req_bcnt_q[1:0]];
    d_orig.offset  = ro_req_head.off[ro_req_bcnt_q[1:0]];
    d_orig.last    = ro_req_head.last[ro_req_bcnt_q[1:0]];
    d_orig.error   = ro_req_head.err[ro_req_bcnt_q[1:0]];
    d_orig.vc      = ro_req_head.bvc[ro_req_bcnt_q[1:0]];
    d_rd            = ro_rsp_b_q.rd;
    d_rd.data       = ro_rsp_b_q.dat[ro_rsp_cnt_q[1:0]];
    d_rd.offset     = ro_rsp_b_q.off[ro_rsp_cnt_q[1:0]];
    d_rd.last       = ro_rsp_b_q.last[ro_rsp_cnt_q[1:0]];
    d_rd.data_error = ro_rsp_b_q.err[ro_rsp_cnt_q[1:0]];
    d_wr            = ro_rsp_b_q.wr;
    if (!en) begin
      d_req  = r_req;
      d_orig = r_orig;
      d_rd   = r_rd;
      d_wr   = r_wr;
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n || !en) begin
      ri_s_q           <= RI_IDLE;
      rrr_q            <= '0;
      ri_cnt_q         <= '0;
      ri_plain_q       <= 1'b0;
      ri_drop_q        <= 1'b0;
      ri_kd_q          <= 1'b0;
      ri_p_q           <= '0;
      ri_sm_q          <= '0;
      rx_kd_inflight_q <= 1'b0;
      rmeta_wr_q       <= '0;
      rmeta_rd_q       <= '0;
      rg_req_cnt_q     <= '0;
      ro_req_wr_q      <= '0;
      ro_req_rd_q      <= '0;
      ro_req_cnt_q     <= '0;
      ro_req_hdr_q     <= 1'b0;
      ro_req_bcnt_q    <= '0;
      ro_rsp_v_q       <= 1'b0;
      ro_rsp_cnt_q     <= '0;
    end else begin
      case ({rg_req_push, rg_req_pop})
        2'b10:   rg_req_cnt_q <= rg_req_cnt_q + GF_CW'(1);
        2'b01:   rg_req_cnt_q <= rg_req_cnt_q - GF_CW'(1);
        default: ;
      endcase
      // Stage 1: RX Ingress / Collect / Push
      case (ri_s_q)
        RI_IDLE: begin
          if (r_go) begin
            rrr_q      <= (ra_sel == 2'd2) ? 2'd0 : ra_sel + 2'd1;
            ri_plain_q <= 1'b0;
            ri_drop_q  <= 1'b0;
            ri_kd_q    <= (ra_sel == 2'd0 && rq_is_kd) || (ra_sel == 2'd1 && rd_is_kd) || (ra_sel == 2'd2 && wr_is_kd);
            ri_b_q     <= '0;
            case (ra_sel)
              2'd0: begin
                ri_b_q.kind <= K_REQ;
                ri_b_q.rq   <= r_req;
                ri_b_q.nb   <= req_beats(r_req);
                ri_p_q      <= rq_peer[PW-1:0];
                ri_sm_q     <= S_REQ;
                ri_cnt_q    <= '0;
                ri_drop_q   <= rq_peer[PW] ? rx_failed[rq_peer[PW-1:0]] : rq_inc_bad;
                ri_plain_q  <= !rq_peer[PW];
                if (rq_is_kd) rx_kd_inflight_q <= 1'b1;
                ri_s_q      <= (req_beats(r_req) != '0) ? RI_COLL
                             : ((!rq_peer[PW] || !rx_failed[rq_peer[PW-1:0]]) ? RI_PUSH : RI_IDLE);
              end
              2'd1: begin
                ri_b_q.kind    <= K_RD;
                ri_b_q.rd      <= r_rd;
                ri_b_q.dat[0]  <= r_rd.data;
                ri_b_q.err[0]  <= r_rd.data_error;
                ri_b_q.off[0]  <= r_rd.offset;
                ri_b_q.last[0] <= r_rd.last;
                ri_b_q.bvc[0]  <= r_rd.vc;
                ri_b_q.nb      <= (r_rd.num_beats == 2'd0) ? 3'd1 : {1'b0, r_rd.num_beats} + 3'd1;
                ri_p_q         <= rd_peer;
                ri_sm_q        <= S_RD;
                ri_cnt_q       <= 3'd1;
                ri_plain_q     <= r_rd_plain;
                ri_drop_q      <= !r_rd_plain && rx_failed[rd_peer];
                if (rd_is_kd) rx_kd_inflight_q <= 1'b1;
                ri_s_q         <= (r_rd.num_beats != 2'd0) ? RI_COLL
                                : ((r_rd_plain || !rx_failed[rd_peer]) ? RI_PUSH : RI_IDLE);
              end
              default: begin
                ri_b_q.kind <= K_WR;
                ri_b_q.wr   <= r_wr;
                ri_p_q      <= wr_peer;
                ri_sm_q     <= S_WR;
                ri_cnt_q    <= '0;
                if (r_wr_plain) begin
                  ri_plain_q <= 1'b1;
                  ri_s_q     <= RI_PUSH;
                end else begin
                  if (wr_is_kd) rx_kd_inflight_q <= 1'b1;
                  ri_s_q <= rx_failed[wr_peer] ? RI_IDLE : RI_PUSH;
                end
              end
            endcase
          end
        end
        RI_COLL: begin
          if (ra_orig_pop || ra_rdc_pop) begin
            ri_b_q.dat[ri_cnt_q[1:0]]  <= ra_orig_pop ? r_orig.data : r_rd.data;
            ri_b_q.be[ri_cnt_q[1:0]]   <= ra_orig_pop ? r_orig.byte_en : 64'b0;
            ri_b_q.err[ri_cnt_q[1:0]]  <= ra_orig_pop ? r_orig.error : r_rd.data_error;
            ri_b_q.off[ri_cnt_q[1:0]]  <= ra_orig_pop ? r_orig.offset : r_rd.offset;
            ri_b_q.last[ri_cnt_q[1:0]] <= ra_orig_pop ? r_orig.last : r_rd.last;
            ri_b_q.bvc[ri_cnt_q[1:0]]  <= ra_orig_pop ? r_orig.vc : r_rd.vc;
            ri_cnt_q <= ri_cnt_q + 3'd1;
            if (ri_cnt_q + 3'd1 == ri_b_q.nb) begin
              ri_cnt_q <= '0;
              ri_s_q   <= ri_drop_q ? RI_IDLE : RI_PUSH;
            end
          end
        end
        RI_PUSH: begin
          if (r_push_drop) begin
            rx_kd_inflight_q <= 1'b0;
            ri_s_q           <= RI_IDLE;
          end else if (rg_start) begin
            for (int s = 0; s < GCM_FLIGHTS; s++) begin
              if (rmeta_wr_q == GF_W'(s)) begin
                rmeta_q[s].txn   <= ri_b_q;
                rmeta_q[s].p     <= ri_p_q;
                rmeta_q[s].is_kd <= ri_kd_q;
              end
            end
            rmeta_wr_q <= gf_inc(rmeta_wr_q);
            ri_s_q     <= RI_IDLE;
          end else if (r_plain_go) begin
            ri_s_q <= RI_IDLE;
          end
        end
        default: ri_s_q <= RI_IDLE;
      endcase

      // Stage 3: RX Egress (separate Request & Response queues to d_*)
      if (r_check) begin
        rmeta_rd_q       <= gf_inc(rmeta_rd_q);
        rx_kd_inflight_q <= 1'b0;
      end

      if (r_req_push) begin
        for (int s = 0; s < GCM_FLIGHTS; s++) begin
          if (ro_req_wr_q == GF_W'(s)) ro_req_q[s] <= mk_req_out(r_push_txn);
        end
        ro_req_wr_q <= gf_inc(ro_req_wr_q);
      end
      if (r_req_pop) begin
        ro_req_rd_q   <= gf_inc(ro_req_rd_q);
        ro_req_hdr_q  <= 1'b0;
        ro_req_bcnt_q <= '0;
      end else if (ro_req_v) begin
        if (e_d_req_v && d_req_r)   ro_req_hdr_q  <= 1'b1;
        if (e_d_orig_v && d_orig_r) ro_req_bcnt_q <= ro_req_bcnt_q + 3'd1;
      end
      case ({r_req_push, r_req_pop})
        2'b10:   ro_req_cnt_q <= ro_req_cnt_q + GF_CW'(1);
        2'b01:   ro_req_cnt_q <= ro_req_cnt_q - GF_CW'(1);
        default: ;
      endcase

      if (r_rsp_push) begin
        ro_rsp_v_q   <= 1'b1;
        ro_rsp_b_q   <= mk_rsp_out(r_push_txn);
        ro_rsp_cnt_q <= '0;
      end else if (r_rsp_pop) begin
        ro_rsp_v_q   <= 1'b0;
        ro_rsp_cnt_q <= '0;
      end else if (ro_rsp_v_q && e_d_rd_v && d_rd_r) begin
        ro_rsp_cnt_q <= ro_rsp_cnt_q + 3'd1;
      end
    end
  end

  // ================================================================== per-peer state updates
  logic swap_last_done;
  assign swap_last_done = tg_pop && (tm_head.post == P_SWWR)
                          && tx_nxt_swap[tm_head.p] && !swap_queued[tm_head.p]
                          && ((swap_pend & ~(NR'(1) << tm_head.p)) == '0);

  always_ff @(posedge clk) begin
    if (!rst_n || !en) begin
      started         <= 1'b0;
      init_pend       <= '0;
      tx_nxt_v        <= '0;
      rx_nxt_v        <= '0;
      tx_nxt_swap     <= '0;
      rx_nxt_swap     <= '0;
      tx_mk           <= '0;
      rx_mk           <= '0;
      tx_stage        <= '0;
      rx_stage        <= '0;
      tx_flow_open_q  <= '0;
      swap_pend       <= '0;
      swap_queued     <= '0;
      swap_tmr_q      <= '0;
      swap_arm_q      <= 1'b0;
      swap_to_tmr_q   <= '0;
      swap_to_arm_q   <= 1'b0;
      st_swap_timeout <= 1'b0;
      tag_plain       <= '0;
      rx_failed       <= '0;
      jf              <= '0;
      kj_v_q          <= 1'b0;
      st_rolls        <= '0;
      st_swaps        <= '0;
      st_auth_fail    <= '0;
      st_err          <= '0;
    end else if (start) begin
      started         <= 1'b1;
      init_pend       <= {res_en, res_en};
      tx_nxt_v        <= '0;
      rx_nxt_v        <= '0;
      tx_nxt_swap     <= '0;
      rx_nxt_swap     <= '0;
      tx_mk           <= '0;
      rx_mk           <= '0;
      tx_stage        <= '0;
      rx_stage        <= '0;
      tx_flow_open_q  <= '0;
      swap_pend       <= '0;
      swap_queued     <= '0;
      swap_tmr_q      <= '0;
      swap_arm_q      <= 1'b0;
      swap_to_tmr_q   <= '0;
      swap_to_arm_q   <= 1'b0;
      st_swap_timeout <= 1'b0;
      tag_plain       <= '0;
      rx_failed       <= '0;
      jf              <= '0;
      kj_v_q          <= 1'b0;
      for (int p = 0; p < NR; p++) begin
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
      if (t_go_job)  jf[tj_p][tj_k]       <= 1'b0;
      if (t_go_flow) tx_flow_open_q[tf_p] <= 1'b1;
      if (t_go_acc && !ta_peer[PW] && !ta_inc && !IS_SWITCH) st_err[0] <= 1'b1;
      if (t_go_acc && ta_rsvd) st_err[1] <= 1'b1;
      if (t_go_acc && ta_sel == 2'd0 && !ta_rsvd) tag_plain[a_req.tag] <= !ta_peer[PW];
      if (tg_start) begin
        tx_ctr[ti_p_q][ti_sm_q] <= tx_ctr[ti_p_q][ti_sm_q] + 32'd1;
        if (ti_acc_q) tx_used[ti_p_q] <= tx_used[ti_p_q] + 32'd1;
        if (ti_b_q.kind == K_REQ) tag_peer[ti_b_q.rq.tag] <= ti_p_q;
      end
      if (tg_pop) begin
        case (tm_head.post)
          P_SWREQ: begin
            tx_key[tm_head.p][S_REQ] <= tx_nxt[tm_head.p];
            tx_ctr[tm_head.p][S_REQ] <= '0;
            tx_stage[tm_head.p]      <= 2'd1;
            tx_used[tm_head.p]       <= '0;
            st_rolls                 <= st_rolls + 16'd1;
          end
          P_SWRD: begin
            tx_key[tm_head.p][S_RD] <= tx_nxt[tm_head.p];
            tx_ctr[tm_head.p][S_RD] <= '0;
          end
          P_SWWR: begin                      // flow done: advance the epoch, precompute the next key
            tx_key[tm_head.p][S_WR]    <= tx_nxt[tm_head.p];
            tx_ctr[tm_head.p][S_WR]    <= '0;
            tx_stage[tm_head.p]        <= 2'd0;
            tx_flow_open_q[tm_head.p]  <= 1'b0;
            tx_nxt_v[tm_head.p]        <= 1'b0;
            if (tx_nxt_swap[tm_head.p]) begin
              tx_mk[tm_head.p]       <= !tx_mk[tm_head.p];
              tx_epoch[tm_head.p]    <= '0;
              tx_nxt_swap[tm_head.p] <= 1'b0;
              swap_pend[tm_head.p]   <= 1'b0;
              if ((swap_pend & ~(NR'(1) << tm_head.p)) == '0) st_swaps <= st_swaps + 16'd1;
              if (swap_queued[tm_head.p]) begin
                swap_queued[tm_head.p] <= 1'b0;
                swap_pend[tm_head.p]   <= 1'b1;
                tx_nxt_swap[tm_head.p] <= 1'b1;
                tx_used[tm_head.p]     <= cfg_threshold;
              end
            end else begin
              tx_epoch[tm_head.p] <= tx_epoch[tm_head.p] + 32'd1;
              if (swap_pend[tm_head.p] || swap_fire) begin   // a swap asked during this flow: next flow swaps
                tx_nxt_swap[tm_head.p] <= 1'b1;
                tx_used[tm_head.p]     <= cfg_threshold;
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
      if (r_go && ra_sel == 2'd0 && !rq_peer[PW] && !rq_lnk && !IS_SWITCH) st_err[0] <= 1'b1;
      if (r_go && ra_sel == 2'd0 && rq_inc_bad) st_err[2] <= 1'b1;
      if (rg_start) rx_ctr[ri_p_q][ri_sm_q] <= rx_ctr[ri_p_q][ri_sm_q] + 32'd1;
      if (r_check) begin
        if (rx_failed[rm_head.p]) begin
          // peer already stopped by an earlier in-flight failure: drop silently
        end else if (r_tag_bad) begin
          rx_failed[rm_head.p] <= 1'b1;
          st_auth_fail         <= st_auth_fail + 16'd1;
        end else if (r_inc_bad) begin
          st_err[2] <= 1'b1;
        end else if (r_kr_req) begin         // B RX: switch the request stream, answer, ask for the read stream
          rx_key[rm_head.p][S_REQ] <= rx_nxt[rm_head.p];
          rx_ctr[rm_head.p][S_REQ] <= '0;
          rx_stage[rm_head.p]      <= 2'd1;
          jf[rm_head.p][J_WR7FD]   <= 1'b1;
          jf[rm_head.p][J_REQ7FE]  <= 1'b1;
          jtag[rm_head.p][0]       <= rm_head.txn.rq.tag;
        end else if (r_kr_rd) begin
          jf[rm_head.p][J_RD7FE] <= 1'b1;
          jtag[rm_head.p][1]     <= rm_head.txn.rq.tag;
        end else if (r_kr_wr) begin
          jf[rm_head.p][J_WR7FF] <= 1'b1;
          jtag[rm_head.p][2]     <= rm_head.txn.rq.tag;
        end else if (r_kr_rsp_rd) begin      // B RX: switch the read stream, ask for the write stream
          rx_key[rm_head.p][S_RD]  <= rx_nxt[rm_head.p];
          rx_ctr[rm_head.p][S_RD]  <= '0;
          rx_stage[rm_head.p]      <= 2'd2;
          jf[rm_head.p][J_REQ7FF]  <= 1'b1;
        end else if (r_kr_rsp_wr) begin      // B RX: switch the write stream, flow done
          rx_key[rm_head.p][S_WR] <= rx_nxt[rm_head.p];
          rx_ctr[rm_head.p][S_WR] <= '0;
          rx_stage[rm_head.p]     <= 2'd0;
          rx_nxt_v[rm_head.p]     <= 1'b0;
          if (rx_nxt_swap[rm_head.p]) begin
            rx_mk[rm_head.p]       <= !rx_mk[rm_head.p];
            rx_epoch[rm_head.p]    <= '0;
            rx_nxt_swap[rm_head.p] <= 1'b0;
          end else begin
            rx_epoch[rm_head.p] <= rx_epoch[rm_head.p] + 32'd1;
          end
        end
      end

      // ---- SW key swap Timer 1 (delay window) & Timer 2 (completion timeout) (CS 8.5.7.4.2)
      if (swap_req) st_swap_timeout <= 1'b0;

      if (swap_req && cfg_swap_delay != 16'd0) begin
        swap_arm_q <= 1'b1;
        swap_tmr_q <= cfg_swap_delay;
      end else if (swap_arm_q) begin
        if (swap_tmr_q <= 16'd1) swap_arm_q <= 1'b0;
        else swap_tmr_q <= swap_tmr_q - 16'd1;
      end

      if (swap_fire) begin
        for (int p = 0; p < NR; p++) begin
          if (res_en[p]) begin
            if (tx_nxt_swap[p]) begin
              swap_queued[p] <= 1'b1;
            end else begin
              swap_pend[p] <= 1'b1;
              if (!tx_flow_open_q[p] && !(t_go_flow && tf_p == PW'(p))) begin
                tx_nxt_swap[p] <= 1'b1;
                tx_nxt_v[p]    <= 1'b0;
                tx_used[p]     <= cfg_threshold;
              end
            end
          end
        end
        if ((|res_en) && (cfg_swap_timeout != 16'd0)) begin
          swap_to_arm_q <= 1'b1;
          swap_to_tmr_q <= cfg_swap_timeout;
        end
      end else if (swap_last_done || ((swap_pend == '0) && !swap_arm_q)) begin
        swap_to_arm_q <= 1'b0;
      end else if (swap_to_arm_q) begin
        if (swap_to_tmr_q <= 16'd1) begin
          swap_to_arm_q <= 1'b0;
          if (|swap_pend) begin
            st_swap_timeout <= 1'b1;
            swap_pend       <= '0;
            swap_queued     <= '0;
            for (int p = 0; p < NR; p++) begin
              if (!tx_flow_open_q[p] && !(t_go_flow && tf_p == PW'(p))) begin
                tx_nxt_swap[p] <= 1'b0;
                tx_nxt_v[p]    <= 1'b0;
              end
            end
          end
        end else begin
          swap_to_tmr_q <= swap_to_tmr_q - 16'd1;
        end
      end
    end
  end

  assign ready     = en && started && init_pend == '0;
  assign st_failed     = rx_failed[NPEER-1:0];
  assign st_inc_failed = rx_failed[LNK];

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
