// DL message service (DL 2.4), one DL port. Mirrors dv/model/ualink/dl/msg.py.
//
// - Channel 0 (TL flits) is offline after reset and after every link down. On entering DL Up the
//   service requests it online, unless a request from the peer is already being answered; the
//   Ack / confirming-Ack exchange follows 2.4.3.1 (dl_notes D8).
//   Channel 4 (UART) stays offline: received UART messages are discarded.
// - Basic messages (2.4.2): requests from the req_basic port (one outstanding), and responses to
//   every received request.
// - Link Width Negotiation (2.4.3.3, dl_notes D23) with LW = 1 (Link Resiliency): requests from lw_req
//   (accelerators only, LW_REQ = 1), responses by the 2.4.3.3 rules and the soft lockout, conflicts by the
//   winner rules; complete when an Ack was sent and an Ack received (lw_done, lw_done_ini = the completed
//   request was ours). With LW = 0 every Link Width request is NACKed.
// Outgoing DWords wait in a queue for an alternative sector (dl_pack).
module dl_msg
  import ualink_pkg::*;
#(
    parameter int OQ     = 8,
    parameter bit LW     = 1'b0,
    parameter bit LW_REQ = 1'b1
) (
    input  logic         clk,
    input  logic         rst_n,
    input  logic         flush,        // DL Fault / Idle
    input  logic         up_start,     // pulse: DL Up entered
    // configuration (2.4.2)
    input  logic [9:0]   cfg_dev_id,
    input  logic [1:0]   cfg_dev_type,
    input  logic [11:0]  cfg_port,
    input  logic [15:0]  cfg_rate,
    // basic requests: 0 TL rate, 1 device ID, 2 port number, 3 Tx ready
    input  logic         req_basic,
    input  logic [1:0]   req_type,
    output logic         req_busy,
    // received messages (dl_unpack) and messages to send (dl_pack)
    input  logic         rx_valid,
    input  logic [31:0]  rx_dw,
    output logic         tx_valid,
    output logic [31:0]  tx_dw,
    input  logic         tx_pop,
    // status
    output logic         tl_tx_open,   // TL flits may be sent
    output logic         tl_rx_open,   // received TL flits are accepted
    output logic [15:0]  peer_rate,
    output logic [9:0]   peer_dev_id,
    output logic [11:0]  peer_port,
    output logic [2:0]   peer_valid,   // {port, id, rate}
    // Link Width Negotiation: 0000 full width, 0001 PL0 active, 1001 PL1 active
    input  logic         lw_req,       // pulse: request lw_tgt with priority lw_prio
    input  logic [3:0]   lw_tgt,
    input  logic         lw_prio,
    input  logic [3:0]   lw_cur,       // current width; 4'hF while a PL is changing state (requests NACKed)
    input  logic         lw_lock_clr,  // firmware clears the soft lockout
    output logic         lw_busy,
    output logic         lw_lock,      // soft lockout
    output logic         lw_done,      // pulse: negotiation complete
    output logic [3:0]   lw_done_tgt,
    output logic         lw_done_ini,
    output logic         lw_nack,      // pulse: our request was NACKed
    output logic         err           // unexpected / malformed message, or queue overflow
);
  localparam logic [3:0] ONLINE0 = 4'b1000;

  function automatic logic [31:0] m_hdr(logic [3:0] mclass, logic [2:0] mtype);
    logic [31:0] d;
    d = '0;
    d[5:2] = mclass;
    d[8:6] = mtype;
    return d;
  endfunction
  function automatic logic [31:0] m_ctl(logic [2:0] mtype, logic [3:0] cmd, logic [3:0] tgt, logic [3:0] rsp);
    logic [31:0] d;
    d = m_hdr(DL_MCLASS_CONTROL, mtype);
    d[23:20] = cmd;
    d[19:16] = tgt;
    d[27:24] = rsp;
    return d;
  endfunction

  logic        online_q;
  logic        own_v_q, conf_v_q, basic_v_q;
  logic [3:0]  own_q, conf_q;
  logic [2:0]  basic_t_q;
  logic [15:0] rate_q;
  logic [9:0]  id_q;
  logic [11:0] port_q;
  logic [2:0]  pv_q;
  logic        lo_v_q, lo_p_q, lc_v_q, lock_q;
  logic [3:0]  lo_t_q, lc_t_q;

  // ------------------------------------------------------------------ received message
  logic [3:0]  mclass, cmd, tgt, rsp;
  logic [2:0]  mtype;
  logic        ack;
  logic        o_v, er;
  logic [31:0] o_d;
  logic        n_online, n_own_v, n_conf_v, n_basic_v;
  logic [3:0]  n_own, n_conf;
  logic [2:0]  n_basic_t;
  logic [15:0] n_rate;
  logic [9:0]  n_id;
  logic [11:0] n_port;
  logic [2:0]  n_pv;
  logic        own_new;
  logic [31:0] own_d;
  logic        n_lo_v, n_lo_p, n_lc_v, n_lock, done, done_ini, nack;
  logic [3:0]  n_lo_t, n_lc_t, done_tgt;
  logic        prio, lw_valid, lw_ack, lw_win, lw_same;

  assign mclass = rx_dw[5:2];
  assign mtype  = rx_dw[8:6];
  assign ack    = rx_dw[12];
  assign cmd    = rx_dw[23:20];
  assign tgt    = rx_dw[19:16];
  assign rsp    = rx_dw[27:24];

  function automatic logic lw_code(logic [3:0] t);
    return t == 4'b0000 || t == 4'b0001 || t == 4'b1001;
  endfunction
  // conflicting requests (2.4.3.3): does request a win over request b?
  /* verilator lint_off UNUSEDSIGNAL */
  function automatic logic lw_beats(logic [3:0] ta, logic pa, logic [3:0] tb, logic pb);
    if (ta[0] && tb[0] && ta[3] != tb[3]) return !ta[3];                // PL0 wins
    if (pa && pb) return ta[0] && !tb[0];                               // the smaller with Priority
    if (pa || pb) return pa;
    return !ta[0] && tb[0];                                             // the widest
  endfunction
  /* verilator lint_on UNUSEDSIGNAL */

  function automatic logic [31:0] basic_req(logic [2:0] t, logic [9:0] id, logic [1:0] dt, logic [11:0] pn,
                                            logic [15:0] rate);
    logic [31:0] d;
    d = m_hdr(DL_MCLASS_BASIC, t);
    case (t)
      DL_MTYPE_TL_RATE:   d[31:16] = rate;
      DL_MTYPE_DEVICE_ID: begin d[25:16] = id; d[30:29] = dt; d[31] = 1'b1; end
      DL_MTYPE_PORT_NUM:  begin d[27:16] = pn; d[31] = 1'b1; end
      default: ;
    endcase
    return d;
  endfunction

  always_comb begin
    n_online = online_q;  n_own_v = own_v_q;  n_own = own_q;  n_conf_v = conf_v_q;  n_conf = conf_q;
    n_basic_v = basic_v_q;  n_basic_t = basic_t_q;  n_rate = rate_q;  n_id = id_q;  n_port = port_q;  n_pv = pv_q;
    o_v = 1'b0;  o_d = '0;  er = 1'b0;
    own_new = 1'b0;  own_d = '0;
    n_lo_v = lo_v_q;  n_lo_p = lo_p_q;  n_lo_t = lo_t_q;  n_lc_v = lc_v_q;  n_lc_t = lc_t_q;
    n_lock = lock_q && !lw_lock_clr;
    done = 1'b0;  done_ini = 1'b0;  done_tgt = '0;  nack = 1'b0;
    prio = rx_dw[15];  lw_valid = 1'b0;  lw_ack = 1'b0;  lw_win = 1'b0;  lw_same = 1'b0;
    if (rx_valid) begin
      if (rx_dw[0]) begin
        er = 1'b1;                                            // compressed messages: not supported
      end else if (mclass == DL_MCLASS_BASIC && mtype == DL_MTYPE_NOOP) begin
        // DL 2.4.2.5: Basic No-Op is silently accepted with no response
      end else if (mclass == DL_MCLASS_BASIC && mtype inside {DL_MTYPE_TX_READY, DL_MTYPE_TL_RATE,
                                                               DL_MTYPE_DEVICE_ID, DL_MTYPE_PORT_NUM}) begin
        if (!ack) begin                                       // a request: respond
          o_v = 1'b1;
          o_d = m_hdr(DL_MCLASS_BASIC, mtype);
          o_d[12] = 1'b1;
          case (mtype)
            DL_MTYPE_TL_RATE: begin n_rate = rx_dw[31:16]; n_pv[0] = 1'b1; end
            DL_MTYPE_DEVICE_ID: begin
              if (rx_dw[31]) begin n_id = rx_dw[25:16]; n_pv[1] = 1'b1; end
              o_d[25:16] = cfg_dev_id;  o_d[30:29] = cfg_dev_type;  o_d[31] = 1'b1;
            end
            DL_MTYPE_PORT_NUM: begin
              if (rx_dw[31]) begin n_port = rx_dw[27:16]; n_pv[2] = 1'b1; end
              o_d[27:16] = cfg_port;  o_d[31] = 1'b1;
            end
            default: ;
          endcase
        end else if (!basic_v_q || basic_t_q != mtype) begin
          er = 1'b1;
        end else begin
          n_basic_v = 1'b0;
          if (mtype == DL_MTYPE_DEVICE_ID && rx_dw[31]) begin n_id = rx_dw[25:16]; n_pv[1] = 1'b1; end
          if (mtype == DL_MTYPE_PORT_NUM && rx_dw[31]) begin n_port = rx_dw[27:16]; n_pv[2] = 1'b1; end
        end
      end else if (mclass == DL_MCLASS_CONTROL && mtype == DL_MTYPE_CHANNEL) begin
        if (cmd == DL_MCMD_REQUEST) begin
          o_v = 1'b1;
          if (tgt[2:0] != 3'd0) begin
            o_d = m_ctl(DL_MTYPE_CHANNEL, DL_MCMD_NACK, tgt, tgt);
          end else begin
            if (online_q == tgt[3]) er = 1'b1;   // logged, Acked anyway
            n_conf_v = 1'b1;
            n_conf   = tgt;
            o_d = m_ctl(DL_MTYPE_CHANNEL, DL_MCMD_ACK, tgt, tgt);
          end
        end else if (cmd == DL_MCMD_ACK) begin
          if (own_v_q && rsp == own_q) begin
            if (own_q[2:0] == 3'd0) n_online = own_q[3];
            o_v = 1'b1;
            o_d = m_ctl(DL_MTYPE_CHANNEL, DL_MCMD_ACK, own_q, tgt);
            n_own_v = 1'b0;
          end else if (conf_v_q && rsp == conf_q) begin
            if (conf_q[2:0] == 3'd0) n_online = conf_q[3];
            n_conf_v = 1'b0;
          end else begin
            er = 1'b1;
          end
        end else if (cmd == DL_MCMD_NACK || cmd == DL_MCMD_PENDING) begin
          n_own_v = 1'b0;                                      // the peer re-requests (2.4.3.1.3)
        end else begin
          er = 1'b1;
        end
      end else if (mclass == DL_MCLASS_CONTROL && mtype == DL_MTYPE_LINK_WIDTH && !LW) begin
        if (cmd == DL_MCMD_REQUEST) begin
          o_v = 1'b1;
          o_d = m_ctl(DL_MTYPE_LINK_WIDTH, DL_MCMD_NACK, 4'h0, tgt);
        end
      end else if (mclass == DL_MCLASS_CONTROL && mtype == DL_MTYPE_LINK_WIDTH) begin
        if (cmd == DL_MCMD_REQUEST) begin
          // 2.4.3.3 response rules: a fold is Acked; a return to full width unless Priority is set or the
          // soft lockout holds; the current width, PL0 <-> PL1 and invalid codes are NACKed
          lw_valid = lw_code(tgt) && lw_code(lw_cur) && tgt != lw_cur && !(tgt[0] && lw_cur[0]);
          lw_ack   = lw_valid && (tgt[0] || (!prio && !lock_q));
          lw_same  = lo_v_q && lo_t_q == tgt && lo_p_q == prio;
          lw_win   = lo_v_q && !lw_same && lw_beats(lo_t_q, lo_p_q, tgt, prio);
          o_v = 1'b1;
          if (lw_ack && !lw_win && !lc_v_q) begin
            if (prio) n_lock = 1'b1;
            o_d    = m_ctl(DL_MTYPE_LINK_WIDTH, DL_MCMD_ACK, tgt, tgt);
            n_lc_v = 1'b1;
            n_lc_t = tgt;
            if (lw_same) n_lo_v = 1'b0;                    // identical requests: both sides respond
          end else begin
            o_d = m_ctl(DL_MTYPE_LINK_WIDTH, DL_MCMD_NACK, lo_v_q ? lo_t_q : lw_cur, tgt);
          end
        end else if (cmd == DL_MCMD_ACK) begin
          if (lo_v_q && rsp == lo_t_q) begin              // our request Acked: confirm, complete
            o_v      = 1'b1;
            o_d      = m_ctl(DL_MTYPE_LINK_WIDTH, DL_MCMD_ACK, lo_t_q, tgt);
            n_lo_v   = 1'b0;
            done     = 1'b1;
            done_ini = 1'b1;
            done_tgt = lo_t_q;
          end else if (lc_v_q && rsp == lc_t_q) begin      // the confirming Ack of a request we Acked
            n_lc_v   = 1'b0;
            done     = 1'b1;
            done_tgt = lc_t_q;
          end else begin
            er = 1'b1;
          end
        end else if (cmd == DL_MCMD_NACK || cmd == DL_MCMD_PENDING) begin
          if (lo_v_q && rsp == lo_t_q) begin
            n_lo_v = 1'b0;
            nack   = 1'b1;
          end
        end else begin
          er = 1'b1;
        end
      end else if (mclass != DL_MCLASS_UART) begin
        er = 1'b1;
      end
    end
    // local requests (after the received message in the same cycle)
    // on DL Up: request channel 0 online, unless the peer's request already did (we Acked it in DL NOP)
    if (up_start && !n_own_v && !n_online && !n_conf_v) begin
      own_new = 1'b1;
      own_d   = m_ctl(DL_MTYPE_CHANNEL, DL_MCMD_REQUEST, ONLINE0, 4'h0);
      n_own_v = 1'b1;
      n_own   = ONLINE0;
    end else if (req_basic && !basic_v_q) begin
      own_new   = 1'b1;
      n_basic_v = 1'b1;
      n_basic_t = (req_type == 2'd0) ? DL_MTYPE_TL_RATE : (req_type == 2'd1) ? DL_MTYPE_DEVICE_ID :
                  (req_type == 2'd2) ? DL_MTYPE_PORT_NUM : DL_MTYPE_TX_READY;
      own_d     = basic_req(n_basic_t, cfg_dev_id, cfg_dev_type, cfg_port, cfg_rate);
    end else if (LW && LW_REQ && lw_req && !lo_v_q && !lc_v_q && !n_lc_v &&
                 !own_v_q && !conf_v_q && !n_own_v && !n_conf_v) begin
      own_new   = 1'b1;
      own_d     = m_ctl(DL_MTYPE_LINK_WIDTH, DL_MCMD_REQUEST, lw_tgt, 4'h0);
      own_d[15] = lw_prio;
      n_lo_v    = 1'b1;
      n_lo_t    = lw_tgt;
      n_lo_p    = lw_prio;
      if (lw_prio) n_lock = 1'b1;
    end
  end

  // ------------------------------------------------------------------ outgoing queue
  logic [$clog2(OQ+1)-1:0] cnt, space;
  logic [0:0][31:0]        q_out;
  logic                    ovf;
  ualink_mfifo #(.W(32), .DEPTH(OQ), .NIN(2), .NOUT(1)) u_oq (
      .clk, .rst_n(rst_n && !flush),
      .in_valid({own_new, o_v}), .in_data({own_d, o_d}),
      .space, .overflow(ovf),
      .out_data(q_out), .count(cnt), .pop(tx_pop)
  );
  assign tx_valid = cnt != '0;
  assign tx_dw    = q_out[0];
  assign req_busy = basic_v_q || flush;
  assign tl_tx_open = online_q;
  assign tl_rx_open = online_q || (conf_v_q && conf_q == ONLINE0);
  assign peer_rate   = rate_q;
  assign peer_dev_id = id_q;
  assign peer_port   = port_q;
  assign peer_valid  = pv_q;
  assign err = er || ovf;
  assign lw_busy     = lo_v_q || lc_v_q;
  assign lw_lock     = lock_q;
  assign lw_done     = done;
  assign lw_done_tgt = done_tgt;
  assign lw_done_ini = done_ini;
  assign lw_nack     = nack;
  logic unused;
  assign unused = ^{space, rx_dw[15:13], rx_dw[11:9], rx_dw[1]};

  always_ff @(posedge clk) begin
    if (!rst_n || flush) begin
      online_q <= 1'b0;  own_v_q <= 1'b0;  own_q <= '0;  conf_v_q <= 1'b0;  conf_q <= '0;
      basic_v_q <= 1'b0;  basic_t_q <= '0;
      lo_v_q <= 1'b0;  lo_p_q <= 1'b0;  lo_t_q <= '0;  lc_v_q <= 1'b0;  lc_t_q <= '0;
    end else begin
      lo_v_q <= n_lo_v;  lo_p_q <= n_lo_p;  lo_t_q <= n_lo_t;  lc_v_q <= n_lc_v;  lc_t_q <= n_lc_t;
      online_q <= n_online;  own_v_q <= n_own_v;  own_q <= n_own;  conf_v_q <= n_conf_v;  conf_q <= n_conf;
      basic_v_q <= n_basic_v;  basic_t_q <= n_basic_t;
    end
    if (!rst_n) begin
      rate_q <= '0;  id_q <= '0;  port_q <= '0;  pv_q <= '0;  lock_q <= 1'b0;
    end else begin
      rate_q <= n_rate;  id_q <= n_id;  port_q <= n_port;  pv_q <= n_pv;  lock_q <= n_lock;
    end
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n && !flush) begin
      a_pop_valid : assert (!tx_pop || tx_valid);
    end
  end
`endif
endmodule
