// TL transmit (M4): UPLI beats -> 64-byte TL flits (spec 5.1, 5.3, 5.7, 5.9).
//
// Policy (docs/design/tl_txrx.md): each control HF holds at most one uncompressed
// request (sectors 7:4) and two uncompressed responses (sectors 1:0, 3:2); read and
// write responses are picked round-robin. Sequencing follows spec 5.1.1: the lower
// HF is a control slot when <= 1 data HF is pending (swap rule), and a control HF
// without data is followed by a MANDATORY NOP. One half-flit is produced per cycle.
// Python model: ualink.tl.m4.M4Packer + ualink.tl.stream.TxSequencer.
module tl_tx
  import ualink_pkg::*;
#(
    parameter int REQ_DEPTH  = 8,    // request headers
    parameter int ORIG_DEPTH = 16,   // OrigData beats
    parameter int RSP_DEPTH  = 8,    // read-response headers
    parameter int RD_DEPTH   = 16,   // read-response data beats
    parameter int WR_DEPTH   = 8     // write responses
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
    // TL flits to the DL (flit_ready also gates the start of the next flit)
    output logic           flit_valid,
    input  logic           flit_ready,
    output logic [511:0]   flit,
    output logic           flit_m0,
    output logic           flit_m1
);
  localparam logic [255:0] POISON_HF = {248'b0, MSG_DATA_POISONED};
  localparam int SEGQ = 8;

  typedef struct packed {
    tl_unc_req_t f;
    logic [2:0]  nbeats;  // OrigData beats that follow (0 = none)
    logic        be;      // a byte-enable HF follows the data
    logic [1:0]  chunk0;  // ReqAddr[7:6]: BE-HF chunk of beat 0
  } txq_req_t;

  typedef struct packed {
    tl_unc_rsp_t f;
    logic [2:0]  nbeats;  // read data beats (0 for write responses)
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

  // ------------------------------------------------------------------ UPLI -> TL field conversion
  // (each function reads only the UPLI fields the TL field carries)
  /* verilator lint_off UNUSEDSIGNAL */
  function automatic txq_req_t mk_req(upli_req_t r);
    txq_req_t  q;
    req_data_e kind;
    kind       = req_cmd_data_kind(r.cmd);
    q          = '0;
    q.f.ftype    = FTYPE_UNC_REQ;
    q.f.cmd      = r.cmd;
    q.f.vchan    = r.vc;
    q.f.asi      = r.asi;
    q.f.tag      = r.tag;
    q.f.pool     = 1'b1;
    q.f.attr     = r.attr;
    q.f.len      = r.len;
    q.f.metadata = r.meta_data;
    q.f.addr     = r.addr[56:2];
    q.f.srcaccid = r.src_phys_acc_id;
    q.f.dstaccid = r.dst_phys_acc_id;
    q.f.numbeats = r.num_beats;
    q.nbeats     = (kind == REQ_DATA_WRITE || kind == REQ_DATA_ATOMIC) ? {1'b0, r.num_beats} + 3'd1 : 3'd0;
    q.be         = req_cmd_has_be(r.cmd);
    q.chunk0     = r.addr[7:6];
    return q;
  endfunction

  function automatic txq_rsp_t mk_rdrsp(upli_rdrsp_t b);
    txq_rsp_t q;
    q            = '0;
    q.f.ftype    = FTYPE_UNC_RSP;
    q.f.vchan    = b.vc;
    q.f.tag      = b.tag;
    q.f.pool     = 1'b1;
    q.f.len      = b.num_beats;
    q.f.offset   = (b.num_beats == 2'd0) ? b.offset : 2'd0;   // single-beat mode keeps its offset
    q.f.status   = b.status;
    q.f.rd_wr    = 1'b1;
    q.f.last     = (b.num_beats == 2'd0) ? b.last : 1'b1;
    q.f.srcaccid = b.src_phys_acc_id;
    q.f.dstaccid = b.dst_phys_acc_id;
    q.f.rsptype  = b.rsp_type;
    q.nbeats     = {1'b0, b.num_beats} + 3'd1;
    return q;
  endfunction

  function automatic txq_rsp_t mk_wrrsp(upli_wrrsp_t w);
    txq_rsp_t q;
    q            = '0;
    q.f.ftype    = FTYPE_UNC_RSP;
    q.f.vchan    = w.vc;
    q.f.tag      = w.tag;
    q.f.pool     = 1'b1;
    q.f.status   = w.status;
    q.f.srcaccid = w.src_phys_acc_id;
    q.f.dstaccid = w.dst_phys_acc_id;
    q.f.rsptype  = w.rsp_type;
    return q;
  endfunction

  /* verilator lint_on UNUSEDSIGNAL */

  // UPLI fields the TL does not carry in M4 (PortID: one port; AuthTag: no auth; Pool: UPLI-local)
  logic unused;
  assign unused = ^{req.port_id, req.auth_tag, req.pool, orig.port_id, orig.offset, orig.last, orig.vc,
                    orig.pool, rdrsp.port_id, rdrsp.auth_tag, rdrsp.pool, wrrsp.port_id, wrrsp.auth_tag,
                    wrrsp.pool};

  // ------------------------------------------------------------------ input queues
  txq_req_t  reqf_out;
  txq_req_t  reqf_out1;
  logic      reqf_v;
  logic      reqf_v1;
  logic [1:0] reqf_pop;
  txq_beat_t origf_out;
  txq_beat_t origf_out1;
  logic      origf_v;
  logic      origf_v1;
  logic [1:0] origf_pop;
  txq_rsp_t  rdhf_out;
  txq_rsp_t  rdhf_out1;
  logic      rdhf_v;
  logic      rdhf_v1;
  logic      rdhf_in_ready;
  logic [1:0] rdhf_pop;
  txq_beat_t rddf_out;
  txq_beat_t rddf_out1;
  logic      rddf_v;
  logic      rddf_v1;
  logic      rddf_in_ready;
  logic [1:0] rddf_pop;
  txq_rsp_t  wrf_out;
  txq_rsp_t  wrf_out1;
  logic      wrf_v;
  logic      wrf_v1;
  logic [1:0] wrf_pop;

  /* verilator lint_off PINCONNECTEMPTY */
  ualink_fifo #(.W($bits(txq_req_t)), .DEPTH(REQ_DEPTH)) u_reqf (
      .clk, .rst_n, .in_valid(req_valid), .in_ready(req_ready), .in_data(mk_req(req)),
      .out_valid(reqf_v), .out_data(reqf_out), .out_valid1(reqf_v1), .out_data1(reqf_out1),
      .pop(reqf_pop), .count()
  );
  ualink_fifo #(.W($bits(txq_beat_t)), .DEPTH(ORIG_DEPTH)) u_origf (
      .clk, .rst_n, .in_valid(orig_valid), .in_ready(orig_ready), .in_data({orig.data, orig.byte_en, orig.error}),
      .out_valid(origf_v), .out_data(origf_out), .out_valid1(origf_v1), .out_data1(origf_out1),
      .pop(origf_pop), .count()
  );

  // read responses: every beat goes to the data queue; the first beat of a response also
  // goes to the header queue (multi-beat: offset 0 of NumBeats+1; single-beat: every beat)
  logic [1:0] rd_rem_q;
  logic       rd_is_hdr;
  logic       rd_take;
  assign rd_is_hdr   = (rd_rem_q == 2'd0);
  assign rdrsp_ready = rddf_in_ready && (!rd_is_hdr || rdhf_in_ready);
  assign rd_take     = rdrsp_valid && rdrsp_ready;
  always_ff @(posedge clk) begin
    if (!rst_n) rd_rem_q <= '0;
    else if (rd_take) rd_rem_q <= rd_is_hdr ? rdrsp.num_beats : rd_rem_q - 2'd1;
  end

  ualink_fifo #(.W($bits(txq_rsp_t)), .DEPTH(RSP_DEPTH)) u_rdhf (
      .clk, .rst_n, .in_valid(rd_take && rd_is_hdr), .in_ready(rdhf_in_ready), .in_data(mk_rdrsp(rdrsp)),
      .out_valid(rdhf_v), .out_data(rdhf_out), .out_valid1(rdhf_v1), .out_data1(rdhf_out1),
      .pop(rdhf_pop), .count()
  );
  ualink_fifo #(.W($bits(txq_beat_t)), .DEPTH(RD_DEPTH)) u_rddf (
      .clk, .rst_n, .in_valid(rd_take), .in_ready(rddf_in_ready), .in_data({rdrsp.data, 64'b0, rdrsp.data_error}),
      .out_valid(rddf_v), .out_data(rddf_out), .out_valid1(rddf_v1), .out_data1(rddf_out1),
      .pop(rddf_pop), .count()
  );
  ualink_fifo #(.W($bits(txq_rsp_t)), .DEPTH(WR_DEPTH)) u_wrf (
      .clk, .rst_n, .in_valid(wrrsp_valid), .in_ready(wrrsp_ready), .in_data(mk_wrrsp(wrrsp)),
      .out_valid(wrf_v), .out_data(wrf_out), .out_valid1(wrf_v1), .out_data1(wrf_out1),
      .pop(wrf_pop), .count()
  );
  /* verilator lint_on PINCONNECTEMPTY */

  // look-ahead ports used only by the response picker
  logic unused_peek;
  assign unused_peek = ^{reqf_out1, reqf_v1, origf_out1, origf_v1, rddf_out1, rddf_v1, rddf_out.byte_en};

  // ------------------------------------------------------------------ state
  logic                     slot_hi_q;   // 0: building the lower HF, 1: the upper HF
  logic [255:0]             lo_q;
  logic                     m0_q;
  logic [7:0]               pend_q;      // data HFs still to send
  seg_t [SEGQ-1:0]          seg_q;
  logic [3:0]               seg_cnt_q;
  logic [2:0]               bidx_q;      // beat index within the head segment
  logic                     half_q;      // 1: upper half of the current beat is latched
  logic [255:0]             hi_q;
  logic                     hi_err_q;
  logic [255:0]             be_acc_q;
  logic                     ptr_q;       // response round-robin: 0 prefer read, 1 prefer write
  logic [3:0]               req_out_q;   // 5.7 source rate limits: outstanding items
  logic [3:0]               rsp_out_q;
  logic                     fv_q;

  // ------------------------------------------------------------------ next data HF
  seg_t       seg;
  txq_beat_t  src_head;
  logic       src_v;
  logic       in_beats;
  logic       dv;
  logic [255:0] dhf;
  logic       dm;
  logic [1:0] chunk;

  assign seg      = seg_q[0];
  assign src_head = seg.is_req ? origf_out : rddf_out;
  assign src_v    = seg.is_req ? origf_v : rddf_v;
  assign in_beats = (bidx_q < seg.nbeats);
  assign chunk    = seg.chunk0 + bidx_q[1:0];

  always_comb begin
    dv  = 1'b0;
    dhf = '0;
    dm  = 1'b0;
    if (seg_cnt_q != '0) begin
      if (half_q) begin
        dv  = 1'b1;
        dhf = hi_err_q ? POISON_HF : hi_q;
        dm  = hi_err_q;
      end else if (in_beats) begin
        dv  = src_v;
        dhf = src_head.err ? POISON_HF : src_head.data[255:0];
        dm  = src_head.err;
      end else begin
        dv  = 1'b1;  // byte-enable HF
        dhf = be_acc_q;
      end
    end
  end

  // ------------------------------------------------------------------ control HF builder
  logic [3:0] cur_req;
  logic [3:0] cur_rsp;
  logic [3:0] allow_req;
  logic [3:0] allow_rsp;
  logic       s0;
  logic       s1;
  logic       p0;
  logic       p1;
  logic       rd_av1;
  logic       wr_av1;
  logic       rq;
  txq_rsp_t   rsp0;
  txq_rsp_t   rsp1;
  logic [255:0] ctrl_hf;
  seg_t [2:0] new_seg;
  logic [1:0] new_n;
  logic [7:0] new_hfs;

  assign cur_req   = (req_out_q == '0) ? '0 : req_out_q - 4'd1;
  assign cur_rsp   = (rsp_out_q == '0) ? '0 : rsp_out_q - 4'd1;
  assign allow_req = 4'd4 - cur_req;
  assign allow_rsp = 4'd8 - cur_rsp;

  always_comb begin
    // 0 = read queue, 1 = write queue: take the preferred queue if it has an entry
    s0     = ptr_q ? wrf_v : !rdhf_v;
    p0     = (allow_rsp >= 4'd1) && (s0 ? wrf_v : rdhf_v);
    rd_av1 = (p0 && !s0) ? rdhf_v1 : rdhf_v;
    wr_av1 = (p0 && s0) ? wrf_v1 : wrf_v;
    s1     = s0 ? (rd_av1 ? 1'b0 : 1'b1) : (wr_av1 ? 1'b1 : 1'b0);   // prefer the other queue
    p1     = p0 && (allow_rsp >= 4'd2) && (s1 ? wr_av1 : rd_av1);
    rsp0   = s0 ? wrf_out : rdhf_out;
    rsp1   = s1 ? ((p0 && s0) ? wrf_out1 : wrf_out) : ((p0 && !s0) ? rdhf_out1 : rdhf_out);
    rq     = reqf_v && (allow_req >= 4'd1);

    ctrl_hf          = '0;
    ctrl_hf[63:0]    = p0 ? rsp0.f : '0;
    ctrl_hf[127:64]  = p1 ? rsp1.f : '0;
    ctrl_hf[255:128] = rq ? reqf_out.f : '0;

    new_seg = '0;
    new_n   = '0;
    new_hfs = '0;
    if (p0 && !s0) begin
      new_seg[new_n] = '{is_req: 1'b0, nbeats: rsp0.nbeats, be: 1'b0, chunk0: 2'd0};
      new_n          = new_n + 2'd1;
      new_hfs        = new_hfs + {4'b0, rsp0.nbeats, 1'b0};
    end
    if (p1 && !s1) begin
      new_seg[new_n] = '{is_req: 1'b0, nbeats: rsp1.nbeats, be: 1'b0, chunk0: 2'd0};
      new_n          = new_n + 2'd1;
      new_hfs        = new_hfs + {4'b0, rsp1.nbeats, 1'b0};
    end
    if (rq && reqf_out.nbeats != '0) begin
      new_seg[new_n] = '{is_req: 1'b1, nbeats: reqf_out.nbeats, be: reqf_out.be, chunk0: reqf_out.chunk0};
      new_n          = new_n + 2'd1;
      new_hfs        = new_hfs + {4'b0, reqf_out.nbeats, 1'b0} + {7'b0, reqf_out.be};
    end
  end

  // ------------------------------------------------------------------ sequencing
  logic ctrl_slot;
  logic do_ctrl;
  logic do_lo_data;
  logic out_free;
  logic do_hi;
  logic d_adv;
  logic seg_done;

  assign ctrl_slot  = !slot_hi_q && (pend_q <= 8'd1);
  // a new flit is started (its lower HF decided) only while the DL asserts flit_ready,
  // so the DL can hold the TL off without the TL committing queued items to a flit
  assign do_ctrl    = flit_ready && ctrl_slot && (pend_q != '0 || p0 || rq);
  assign do_lo_data = flit_ready && !slot_hi_q && !ctrl_slot && dv;
  assign out_free   = !fv_q || flit_ready;
  assign do_hi      = slot_hi_q && out_free && (pend_q == '0 || dv);
  assign d_adv      = do_lo_data || (do_hi && pend_q != '0);
  assign seg_done   = d_adv && (half_q ? (bidx_q + 3'd1 == seg.nbeats && !seg.be) : !in_beats);

  assign reqf_pop  = {1'b0, do_ctrl && rq};
  assign rdhf_pop  = do_ctrl ? 2'({1'b0, p0 && !s0} + {1'b0, p1 && !s1}) : 2'd0;
  assign wrf_pop   = do_ctrl ? 2'({1'b0, p0 && s0} + {1'b0, p1 && s1}) : 2'd0;
  assign origf_pop = {1'b0, d_adv && !half_q && in_beats && seg.is_req};
  assign rddf_pop  = {1'b0, d_adv && !half_q && in_beats && !seg.is_req};

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      slot_hi_q <= 1'b0;
      lo_q      <= '0;
      m0_q      <= 1'b0;
      pend_q    <= '0;
      seg_cnt_q <= '0;
      bidx_q    <= '0;
      half_q    <= 1'b0;
      hi_q      <= '0;
      hi_err_q  <= 1'b0;
      be_acc_q  <= '0;
      ptr_q     <= 1'b0;
      req_out_q <= '0;
      rsp_out_q <= '0;
      fv_q      <= 1'b0;
      flit      <= '0;
      flit_m0   <= 1'b0;
      flit_m1   <= 1'b0;
    end else begin
      if (fv_q && flit_ready) fv_q <= 1'b0;

      // lower HF: control slot or data
      if (do_ctrl) begin
        lo_q      <= ctrl_hf;
        m0_q      <= 1'b0;
        slot_hi_q <= 1'b1;
        pend_q    <= pend_q + new_hfs;
        for (int i = 0; i < 3; i++) begin
          if (2'(i) < new_n) seg_q[seg_cnt_q + 4'(i)] <= new_seg[i];
        end
        seg_cnt_q <= seg_cnt_q + {2'b0, new_n};
        ptr_q     <= p1 ? !s1 : p0 ? !s0 : ptr_q;
        req_out_q <= cur_req + {3'b0, rq};
        rsp_out_q <= cur_rsp + {3'b0, p0} + {3'b0, p1};
      end else if (do_lo_data) begin
        lo_q      <= dhf;
        m0_q      <= dm;
        slot_hi_q <= 1'b1;
        req_out_q <= cur_req;
        rsp_out_q <= cur_rsp;
      end

      // upper HF: data, or the MANDATORY NOP when the control HF implied no data
      if (do_hi) begin
        flit      <= {(pend_q != '0) ? dhf : 256'b0, lo_q};
        flit_m0   <= m0_q;
        flit_m1   <= (pend_q != '0) && dm;
        fv_q      <= 1'b1;
        slot_hi_q <= 1'b0;
      end

      // data HF bookkeeping
      if (d_adv) begin
        pend_q <= pend_q - 8'd1;
        if (half_q) begin
          half_q <= 1'b0;
          bidx_q <= bidx_q + 3'd1;
        end else if (in_beats) begin
          half_q   <= 1'b1;
          hi_q     <= src_head.data[511:256];
          hi_err_q <= src_head.err;
          if (seg.is_req && seg.be) begin
            for (int k = 0; k < 4; k++) begin
              if (2'(k) == chunk) be_acc_q[64*k +: 64] <= src_head.byte_en;
              else if (bidx_q == '0) be_acc_q[64*k +: 64] <= '0;
            end
          end
        end
        if (seg_done) begin
          for (int i = 0; i < SEGQ - 1; i++) seg_q[i] <= seg_q[i+1];
          seg_cnt_q <= seg_cnt_q - 4'd1;
          bidx_q    <= '0;
          half_q    <= 1'b0;
        end
      end
    end
  end

  assign flit_valid = fv_q;

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      a_one_hf_per_cycle : assert (!(do_ctrl && d_adv));
      a_segq_room : assert (!do_ctrl || seg_cnt_q + {2'b0, new_n} <= 4'(SEGQ));
      a_pend_consistent : assert ((pend_q == '0) == (seg_cnt_q == '0));
    end
  end
`endif
endmodule
