// DL message service (DL 2.4), one DL port. Mirrors dv/model/ualink/dl/msg.py.
//
// - Channel 0 (TL flits) is offline after reset and after every link down. On entering DL Up the
//   service requests it online, unless a request from the peer is already being answered; the
//   Ack / confirming-Ack exchange follows 2.4.3.1 (dl_notes D8).
//   Channel 4 (UART) stays offline: received UART messages are discarded.
// - Basic messages (2.4.2): requests from the req_basic port (one outstanding), and responses to
//   every received request. Link Width requests are NACKed (no folding).
// Outgoing DWords wait in a queue for an alternative sector (dl_pack).
module dl_msg
  import ualink_pkg::*;
#(
    parameter int OQ = 8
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

  assign mclass = rx_dw[5:2];
  assign mtype  = rx_dw[8:6];
  assign ack    = rx_dw[12];
  assign cmd    = rx_dw[23:20];
  assign tgt    = rx_dw[19:16];
  assign rsp    = rx_dw[27:24];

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
    if (rx_valid) begin
      if (rx_dw[0]) begin
        er = 1'b1;                                            // compressed messages: not supported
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
          if (tgt[2:0] != 3'd0 && tgt[2:0] != 3'd4) begin
            o_d = m_ctl(DL_MTYPE_CHANNEL, DL_MCMD_NACK, tgt, tgt);
          end else begin
            if (tgt[2:0] == 3'd4 || online_q == tgt[3]) er = 1'b1;   // logged, Acked anyway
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
          end else if (conf_v_q) begin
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
      end else if (mclass == DL_MCLASS_CONTROL && mtype == DL_MTYPE_LINK_WIDTH) begin
        if (cmd == DL_MCMD_REQUEST) begin
          o_v = 1'b1;
          o_d = m_ctl(DL_MTYPE_LINK_WIDTH, DL_MCMD_NACK, 4'h0, tgt);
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
  logic unused;
  assign unused = ^{space, rx_dw[15:13], rx_dw[11:9], rx_dw[1]};

  always_ff @(posedge clk) begin
    if (!rst_n || flush) begin
      online_q <= 1'b0;  own_v_q <= 1'b0;  own_q <= '0;  conf_v_q <= 1'b0;  conf_q <= '0;
      basic_v_q <= 1'b0;  basic_t_q <= '0;
    end else begin
      online_q <= n_online;  own_v_q <= n_own_v;  own_q <= n_own;  conf_v_q <= n_conf_v;  conf_q <= n_conf;
      basic_v_q <= n_basic_v;  basic_t_q <= n_basic_t;
    end
    if (!rst_n) begin
      rate_q <= '0;  id_q <= '0;  port_q <= '0;  pv_q <= '0;
    end else begin
      rate_q <= n_rate;  id_q <= n_id;  port_q <= n_port;  pv_q <= n_pv;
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
