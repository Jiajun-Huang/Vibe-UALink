// TL receive (M4): 64-byte TL flits -> UPLI beats (spec 5.1, 5.3, 5.7, 5.9).
//
// Accepts any legal uncompressed, non-authenticated flit stream (several requests and
// responses per control HF, FC/NOP fields, TL messages, poison, swaps). Runs the same
// role state machine as the Python RxDecoder: the lower HF is a control slot when
// <= 1 data HF is pending; the data HFs are assigned to the open items in wire order.
//
// One flit is taken into a register, then handled one HF / one field per cycle (see
// docs/design/tl_txrx.md, "Throughput"). Request headers and write responses leave
// when their field is parsed; read-response beats leave when both HFs are in; the
// beats of a request with byte enables are held until its byte-enable HF arrives.
// FC fields are parsed and ignored (TL flow control is M5).
module tl_rx
  import ualink_pkg::*;
#(
    parameter int OUT_DEPTH = 4
) (
    input  logic           clk,
    input  logic           rst_n,
    // TL flits from the DL
    input  logic           flit_valid,
    output logic           flit_ready,
    input  logic [511:0]   flit,
    input  logic           flit_m0,
    input  logic           flit_m1,
    // to the local Completer
    output logic           req_valid,
    input  logic           req_ready,
    output upli_req_t      req,
    output logic           orig_valid,
    input  logic           orig_ready,
    output upli_origdata_t orig,
    // to the local Originator
    output logic           rdrsp_valid,
    input  logic           rdrsp_ready,
    output upli_rdrsp_t    rdrsp,
    output logic           wrrsp_valid,
    input  logic           wrrsp_ready,
    output upli_wrrsp_t    wrrsp,
    // TL messages other than Data-Poisoned (one-cycle pulse)
    output logic           msg_valid,
    output logic [255:0]   msg_hf,
    // sticky protocol errors, see ERR_* below
    output logic [7:0]     err
);
  localparam int ERR_NOP         = 0;  // non-zero upper HF where a MANDATORY NOP is required
  localparam int ERR_FTYPE       = 1;  // illegal FTYPE or misaligned field (Table 5-2)
  localparam int ERR_CMP         = 2;  // compressed field (not supported until M5)
  localparam int ERR_POISON_CTRL = 3;  // Data-Poisoned message in a control slot
  localparam int ERR_SWAP_MSG    = 4;  // message where the swapped final data HF belongs
  localparam int ERR_RATE        = 5;  // source rate limit exceeded (5.7)
  localparam int ERR_POISON      = 6;  // half-poisoned beat or poisoned byte-enable HF (5.3)
  localparam int ERR_CMD         = 7;  // reserved ReqCmd

  localparam logic [63:0] ALL_BE = '1;

  typedef enum logic [2:0] {S_IDLE, S_LO, S_FIELDS, S_UP, S_BEF} state_e;

  // an item that still expects data HFs
  typedef struct packed {
    logic        is_req;
    logic [2:0]  nbeats;
    logic        be;
    logic [1:0]  chunk0;  // ReqAddr[7:6]
    logic [1:0]  vc;      // request VC (OrigData beats)
    tl_unc_rsp_t rsp;     // read-response field (beats carry its header)
  } rx_item_t;

  // ------------------------------------------------------------------ state
  state_e          state_q;
  logic [255:0]    lo_q;
  logic [255:0]    up_q;
  logic            m0_q;
  logic            m1_q;
  logic            ctrl_q;     // the lower HF of this flit was a control slot
  logic            swap_q;     // ... with the swapped final data HF in the upper HF
  logic [7:0]      reqm_q;     // request fields still to process (by start sector)
  logic [7:0]      rspm_q;     // response fields still to process
  logic [7:0]      pend_q;     // data HFs still expected
  logic [2:0]      bidx_q;     // beat index within the head item
  logic            half_q;     // lower half of the current beat is held
  logic [255:0]    hold_q;
  logic            hold_bad_q;
  logic [3:0][511:0] stage_q;  // beats of a request with byte enables
  logic [3:0]      stage_bad_q;
  logic [255:0]    be_q;
  logic [2:0]      fl_q;       // byte-enable flush index
  logic            bef_up_q;   // the BE HF came in the lower HF: continue with the upper HF
  logic [3:0]      req_out_q;  // 5.7 rate limits, outstanding items
  logic [3:0]      rsp_out_q;
  logic [7:0]      err_q;

  // ------------------------------------------------------------------ open items
  rx_item_t head;
  rx_item_t item_in;
  logic     item_push;
  logic     item_pop;
  logic     head_v;
  logic     item_ready;

  /* verilator lint_off PINCONNECTEMPTY */
  ualink_fifo #(.W($bits(rx_item_t)), .DEPTH(8)) u_items (
      .clk, .rst_n, .in_valid(item_push), .in_ready(item_ready), .in_data(item_in),
      .out_valid(head_v), .out_data(head), .out_valid1(), .out_data1(),
      .pop({1'b0, item_pop}), .count()
  );
  /* verilator lint_on PINCONNECTEMPTY */

  // ------------------------------------------------------------------ output queues
  upli_req_t      req_in;
  upli_origdata_t orig_in;
  upli_rdrsp_t    rdrsp_in;
  upli_wrrsp_t    wrrsp_in;
  logic req_push;
  logic orig_push;
  logic rdrsp_push;
  logic wrrsp_push;
  logic req_room;
  logic orig_room;
  logic rdrsp_room;
  logic wrrsp_room;

  /* verilator lint_off PINCONNECTEMPTY */
  ualink_fifo #(.W($bits(upli_req_t)), .DEPTH(OUT_DEPTH)) u_req (
      .clk, .rst_n, .in_valid(req_push), .in_ready(req_room), .in_data(req_in),
      .out_valid(req_valid), .out_data(req), .out_valid1(), .out_data1(),
      .pop({1'b0, req_valid && req_ready}), .count()
  );
  ualink_fifo #(.W($bits(upli_origdata_t)), .DEPTH(OUT_DEPTH)) u_orig (
      .clk, .rst_n, .in_valid(orig_push), .in_ready(orig_room), .in_data(orig_in),
      .out_valid(orig_valid), .out_data(orig), .out_valid1(), .out_data1(),
      .pop({1'b0, orig_valid && orig_ready}), .count()
  );
  ualink_fifo #(.W($bits(upli_rdrsp_t)), .DEPTH(OUT_DEPTH)) u_rdrsp (
      .clk, .rst_n, .in_valid(rdrsp_push), .in_ready(rdrsp_room), .in_data(rdrsp_in),
      .out_valid(rdrsp_valid), .out_data(rdrsp), .out_valid1(), .out_data1(),
      .pop({1'b0, rdrsp_valid && rdrsp_ready}), .count()
  );
  ualink_fifo #(.W($bits(upli_wrrsp_t)), .DEPTH(OUT_DEPTH)) u_wrrsp (
      .clk, .rst_n, .in_valid(wrrsp_push), .in_ready(wrrsp_room), .in_data(wrrsp_in),
      .out_valid(wrrsp_valid), .out_data(wrrsp), .out_valid1(), .out_data1(),
      .pop({1'b0, wrrsp_valid && wrrsp_ready}), .count()
  );
  /* verilator lint_on PINCONNECTEMPTY */

  // ------------------------------------------------------------------ control HF decode
  // Scan from sector 7 downwards; the FTYPE nibble of a field's top sector gives its size.
  logic [7:0] dec_reqm;
  logic [7:0] dec_rspm;
  logic       dec_err_ftype;
  logic       dec_err_cmp;
  always_comb begin
    int nxt;
    int n;
    int start;
    logic [3:0] ft;
    logic [127:0] val;
    logic bad;
    dec_reqm      = '0;
    dec_rspm      = '0;
    dec_err_ftype = 1'b0;
    dec_err_cmp   = 1'b0;
    nxt           = 7;
    for (int s = 7; s >= 0; s--) begin
      if (s == nxt) begin
        ft  = lo_q[32*s+28 +: 4];
        n   = int'(ftype_sectors(ft));
        bad = (n == 0);                       // illegal FTYPE
        if (bad) n = 1;
        start = s - n + 1;
        if (start < 0 || (start % n) != 0) begin
          bad   = 1'b1;                       // misaligned field
          start = s;
          n     = 1;
        end
        if (bad) dec_err_ftype = 1'b1;        // a malformed field is dropped, not parsed
        val = '0;
        for (int k = 0; k < 4; k++) begin
          if (k < n) val[32*k +: 32] = lo_q[32*(start+k) +: 32];
        end
        if (!bad && val != '0) begin
          case (ft)
            FTYPE_FC_NOP:  ;  // credits are M5
            FTYPE_UNC_REQ: dec_reqm[start] = 1'b1;
            FTYPE_UNC_RSP: dec_rspm[start] = 1'b1;
            default:       dec_err_cmp = 1'b1;  // FTYPE 3..7
          endcase
        end
        nxt = start - 1;
      end
    end
  end

  logic [2:0] dec_nreq;
  logic [2:0] dec_nrsp;
  always_comb begin
    dec_nreq = '0;
    dec_nrsp = '0;
    for (int s = 0; s < 8; s++) begin
      dec_nreq = dec_nreq + {2'b0, dec_reqm[s]};
      dec_nrsp = dec_nrsp + {2'b0, dec_rspm[s]};
    end
  end

  // 5.7: one item of each kind retires per flit
  logic [3:0] cur_req;
  logic [3:0] cur_rsp;
  assign cur_req = (req_out_q == '0) ? '0 : req_out_q - 4'd1;
  assign cur_rsp = (rsp_out_q == '0) ? '0 : rsp_out_q - 4'd1;

  // ------------------------------------------------------------------ field processing
  logic [7:0]   fmask;
  logic [2:0]   fsel;
  logic         fis_req;
  tl_unc_req_t  freq;
  tl_unc_rsp_t  frsp;
  req_data_e    fkind;
  logic [2:0]   fnbeats;
  logic         fbe;

  assign fmask = reqm_q | rspm_q;
  always_comb begin
    fsel = '0;
    for (int s = 7; s >= 0; s--) begin
      if (fmask[s]) fsel = 3'(s);
    end
  end
  assign fis_req = reqm_q[fsel];
  assign freq    = lo_q[32*fsel +: 128];
  assign frsp    = lo_q[32*fsel +: 64];
  assign fkind   = req_cmd_data_kind(freq.cmd);
  assign fbe     = req_cmd_has_be(freq.cmd);
  assign fnbeats = (fkind == REQ_DATA_WRITE || fkind == REQ_DATA_ATOMIC) ? {1'b0, freq.numbeats} + 3'd1 : 3'd0;

  logic [2:0] rsp_nbeats;
  logic       rsp_single;
  assign rsp_single = (frsp.offset != '0) || !frsp.last;
  assign rsp_nbeats = rsp_single ? 3'd1 : {1'b0, frsp.len} + 3'd1;

  always_comb begin
    req_in                 = '0;
    req_in.asi             = freq.asi;
    req_in.src_phys_acc_id = freq.srcaccid;
    req_in.dst_phys_acc_id = freq.dstaccid;
    req_in.tag             = freq.tag;
    req_in.num_beats       = freq.numbeats;
    req_in.addr            = {freq.addr, 2'b00};
    req_in.cmd             = freq.cmd;
    req_in.len             = freq.len;
    req_in.attr            = freq.attr;
    req_in.meta_data       = freq.metadata;
    req_in.vc              = freq.vchan;

    wrrsp_in                 = '0;
    wrrsp_in.src_phys_acc_id = frsp.srcaccid;
    wrrsp_in.dst_phys_acc_id = frsp.dstaccid;
    wrrsp_in.tag             = frsp.tag;
    wrrsp_in.status          = frsp.status;
    wrrsp_in.rsp_type        = frsp.rsptype;
    wrrsp_in.vc              = frsp.vchan;

    item_in        = '0;
    item_in.is_req = fis_req;
    item_in.nbeats = fis_req ? fnbeats : rsp_nbeats;
    item_in.be     = fis_req && fbe;
    item_in.chunk0 = freq.addr[5:4];
    item_in.vc     = freq.vchan;
    item_in.rsp    = frsp;
  end

  logic f_needs_item;
  logic f_go;
  assign f_needs_item = fis_req ? (fnbeats != '0) : frsp.rd_wr;
  assign f_go = (state_q == S_FIELDS) && (fis_req ? req_room : (frsp.rd_wr || wrrsp_room))
                && (!f_needs_item || item_ready);
  assign req_push  = f_go && fis_req;
  assign wrrsp_push = f_go && !fis_req && !frsp.rd_wr;
  assign item_push = f_go && f_needs_item;

  // ------------------------------------------------------------------ data HF consumption
  logic         t_act;      // an HF is being consumed as data this cycle (or is an inserted message)
  logic [255:0] t_hf;
  logic         t_m;
  logic         t_msg;      // inserted TL message: does not consume a data position
  logic         t_in_beats;
  logic         t_beat_done;
  logic         t_be_hf;
  logic         t_go;
  logic         t_item_done;
  logic [511:0] t_beat;
  logic         t_bad;
  logic         up_is_nop;

  assign up_is_nop  = ctrl_q && !swap_q && pend_q == '0;
  assign t_act      = (state_q == S_LO && !(pend_q <= 8'd1)) || (state_q == S_UP && !up_is_nop);
  assign t_hf       = (state_q == S_UP) ? up_q : lo_q;
  assign t_m        = (state_q == S_UP) ? m1_q : m0_q;
  assign t_msg      = t_m && t_hf[7:0] != MSG_DATA_POISONED;
  assign t_in_beats = (bidx_q < head.nbeats);
  assign t_be_hf    = !t_msg && !t_in_beats;
  assign t_beat_done = !t_msg && t_in_beats && half_q;
  assign t_beat     = t_m ? '0 : {t_hf, hold_q};
  assign t_bad      = hold_bad_q;
  assign t_go       = t_act && (!t_beat_done || head.be ||
                                (head.is_req ? orig_room : rdrsp_room));
  assign t_item_done = t_go && t_beat_done && !head.be && (bidx_q + 3'd1 == head.nbeats);

  // byte-enable flush
  logic bef_go;
  logic bef_done;
  assign bef_go   = (state_q == S_BEF) && orig_room;
  assign bef_done = bef_go && (fl_q + 3'd1 == head.nbeats);
  assign item_pop = t_item_done || bef_done;

  logic [1:0] fl_chunk;
  assign fl_chunk = head.chunk0 + fl_q[1:0];

  always_comb begin
    orig_in  = '0;
    rdrsp_in = '0;
    if (state_q == S_BEF) begin
      orig_in.data    = stage_q[fl_q[1:0]];
      orig_in.byte_en = be_q[64*fl_chunk +: 64];
      orig_in.offset  = fl_q[1:0];
      orig_in.last    = (fl_q + 3'd1 == head.nbeats);
      orig_in.error   = stage_bad_q[fl_q[1:0]];
      orig_in.vc      = head.vc;
    end else begin
      orig_in.data    = t_bad ? '0 : t_beat;
      orig_in.byte_en = ALL_BE;
      orig_in.offset  = bidx_q[1:0];
      orig_in.last    = (bidx_q + 3'd1 == head.nbeats);
      orig_in.error   = t_bad;
      orig_in.vc      = head.vc;
    end
    rdrsp_in.src_phys_acc_id = head.rsp.srcaccid;
    rdrsp_in.dst_phys_acc_id = head.rsp.dstaccid;
    rdrsp_in.tag             = head.rsp.tag;
    rdrsp_in.status          = head.rsp.status;
    rdrsp_in.rsp_type        = head.rsp.rsptype;
    rdrsp_in.vc              = head.rsp.vchan;
    rdrsp_in.data            = t_bad ? '0 : t_beat;
    rdrsp_in.data_error      = t_bad;
    if ((head.rsp.offset != '0) || !head.rsp.last) begin  // single-beat mode
      rdrsp_in.num_beats = '0;
      rdrsp_in.offset    = head.rsp.offset;
      rdrsp_in.last      = head.rsp.last;
    end else begin
      rdrsp_in.num_beats = head.rsp.len;
      rdrsp_in.offset    = bidx_q[1:0];
      rdrsp_in.last      = (bidx_q + 3'd1 == head.nbeats);
    end
  end

  assign orig_push  = (t_go && t_beat_done && head.is_req && !head.be) || bef_go;
  assign rdrsp_push = t_go && t_beat_done && !head.is_req;

  // ------------------------------------------------------------------ messages
  logic lo_ctrl_slot;
  assign lo_ctrl_slot = (pend_q <= 8'd1);
  always_comb begin
    msg_valid = 1'b0;
    msg_hf    = '0;
    if (state_q == S_LO && lo_ctrl_slot && m0_q && lo_q[7:0] != MSG_DATA_POISONED) begin
      msg_valid = 1'b1;
      msg_hf    = lo_q;
    end else if (state_q == S_UP && up_is_nop && m1_q) begin
      msg_valid = 1'b1;
      msg_hf    = up_q;
    end else if (t_go && t_msg && !(state_q == S_UP && swap_q)) begin
      msg_valid = 1'b1;
      msg_hf    = t_hf;
    end
  end

  // ------------------------------------------------------------------ sequencing
  assign flit_ready = (state_q == S_IDLE);

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      state_q     <= S_IDLE;
      lo_q        <= '0;
      up_q        <= '0;
      m0_q        <= 1'b0;
      m1_q        <= 1'b0;
      ctrl_q      <= 1'b0;
      swap_q      <= 1'b0;
      reqm_q      <= '0;
      rspm_q      <= '0;
      pend_q      <= '0;
      bidx_q      <= '0;
      half_q      <= 1'b0;
      hold_q      <= '0;
      hold_bad_q  <= 1'b0;
      stage_bad_q <= '0;
      be_q        <= '0;
      fl_q        <= '0;
      bef_up_q    <= 1'b0;
      req_out_q   <= '0;
      rsp_out_q   <= '0;
      err_q       <= '0;
    end else begin
      case (state_q)
        S_IDLE: begin
          if (flit_valid) begin
            lo_q    <= flit[255:0];
            up_q    <= flit[511:256];
            m0_q    <= flit_m0;
            m1_q    <= flit_m1;
            state_q <= S_LO;
            req_out_q <= cur_req;  // one item of each kind retires per received flit
            rsp_out_q <= cur_rsp;
          end
        end

        S_LO: begin
          if (lo_ctrl_slot) begin
            ctrl_q <= 1'b1;
            swap_q <= (pend_q == 8'd1);
            if (m0_q) begin
              if (lo_q[7:0] == MSG_DATA_POISONED) err_q[ERR_POISON_CTRL] <= 1'b1;
              state_q <= S_UP;
            end else begin
              if (dec_err_ftype) err_q[ERR_FTYPE] <= 1'b1;
              if (dec_err_cmp) err_q[ERR_CMP] <= 1'b1;
              if ({1'b0, dec_nreq} > 4'd4 - req_out_q || {1'b0, dec_nrsp} > 4'd8 - rsp_out_q)
                err_q[ERR_RATE] <= 1'b1;
              req_out_q <= req_out_q + {1'b0, dec_nreq};
              rsp_out_q <= rsp_out_q + {1'b0, dec_nrsp};
              reqm_q    <= dec_reqm;
              rspm_q    <= dec_rspm;
              state_q   <= (dec_reqm | dec_rspm) != '0 ? S_FIELDS : S_UP;
            end
          end else begin
            ctrl_q <= 1'b0;
            swap_q <= 1'b0;
          end
        end

        S_FIELDS: begin
          if (f_go) begin
            reqm_q[fsel] <= 1'b0;
            rspm_q[fsel] <= 1'b0;
            if (fis_req && fkind == REQ_DATA_RSVD) err_q[ERR_CMD] <= 1'b1;
            if (item_push) pend_q <= pend_q + {4'b0, item_in.nbeats, 1'b0} + {7'b0, item_in.be};
            if ((fmask & ~(8'd1 << fsel)) == '0) state_q <= S_UP;
          end
        end

        S_UP: begin
          if (up_is_nop) begin
            if (!m1_q && up_q != '0) err_q[ERR_NOP] <= 1'b1;
            state_q <= S_IDLE;
          end
        end

        S_BEF: begin
          if (bef_go) begin
            fl_q <= fl_q + 3'd1;
            if (bef_done) begin
              fl_q    <= '0;
              bidx_q  <= '0;
              state_q <= bef_up_q ? S_UP : S_IDLE;
            end
          end
        end

        default: state_q <= S_IDLE;
      endcase

      // data HF consumption (S_LO data position, S_UP data position)
      if (t_go) begin
        if (state_q == S_UP && swap_q && t_msg) err_q[ERR_SWAP_MSG] <= 1'b1;
        if (!t_msg) begin
          pend_q <= pend_q - 8'd1;
          if (t_be_hf) begin
            if (t_m) err_q[ERR_POISON] <= 1'b1;
            be_q     <= t_hf;
            fl_q     <= '0;
            bef_up_q <= (state_q == S_LO);
          end else if (!half_q) begin
            hold_q     <= t_hf;
            hold_bad_q <= t_m;
            half_q     <= 1'b1;
          end else begin
            if (t_m != hold_bad_q) err_q[ERR_POISON] <= 1'b1;
            half_q <= 1'b0;
            bidx_q <= t_item_done ? 3'd0 : bidx_q + 3'd1;
            if (head.be) begin
              stage_q[bidx_q[1:0]]     <= t_bad ? '0 : t_beat;
              stage_bad_q[bidx_q[1:0]] <= t_bad;
            end
          end
        end
        // where this HF leaves the flit FSM
        if (!t_msg && t_be_hf) state_q <= S_BEF;
        else state_q <= (state_q == S_LO) ? S_UP : S_IDLE;
      end
    end
  end

  assign err = err_q;

  // UPLI fields not produced in M4 (one port, no auth, UPLI pool chosen by the credit adapter)
  logic unused;
  assign unused = ^{head_v, freq.ftype, freq.cload, freq.cway, freq.pool, frsp.pool, frsp.spare, item_in};

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      a_data_has_item : assert (!(t_act && !t_msg) || head_v);
      a_items_room : assert (!(state_q == S_FIELDS && f_needs_item) || item_ready);
      a_pend_items : assert (state_q == S_BEF || (pend_q == '0) == !head_v);
    end
  end
`endif
endmodule
