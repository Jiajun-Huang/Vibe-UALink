// UPLI parity at the accelerator boundary of a station (CS 3.1.1, 3.1.2, 3.1.4.1): even parity, the count
// of set bits in a group including its parity bit is even.
//
// Inbound (accelerator -> station), checked at the receiving end:
//   *Vld parity every cycle; control parity (Req, ReqAddr, OrigDataFields, RdRsp, WrRsp) when *Vld;
//   CreditVld parity every cycle, Credit field parity when any CreditVld.
//   A failure is a UPLI Control Error: the beat or credit return is dropped and ctl_err pulses (ualink_ras
//   then puts the TL into Drop Mode). Data parity (OrigData, OrigDataByteEn, RdRspData) failures with good
//   control are UPLI Data Errors: the beat goes on poisoned (OrigDataError / RdRspDataError set, parity is
//   implicitly regenerated), poison pulses.
// Outbound (station -> accelerator): parity generated for every beat and credit return.
// Parity bundles: Req {atag, addr, ctl, vld}; OrigData {data[7:0], byte_en, fields, vld};
// RdRsp {atag, data[7:0], ctl, vld}; WrRsp {atag, ctl, vld}; credit returns {ctl, vld}.
module upli_parity
  import ualink_pkg::*;
(
    // ---------------- inbound beats: accelerator side, then station side
    input  logic            a_o_req_vld,
    input  upli_req_t       a_o_req,
    input  logic [3:0]      a_o_req_par,
    input  logic            a_o_orig_vld,
    input  upli_origdata_t  a_o_orig,
    input  logic [10:0]     a_o_orig_par,
    input  logic            a_c_rd_vld,
    input  upli_rdrsp_t     a_c_rd,
    input  logic [10:0]     a_c_rd_par,
    input  logic            a_c_wr_vld,
    input  upli_wrrsp_t     a_c_wr,
    input  logic [2:0]      a_c_wr_par,
    output logic            s_o_req_vld,
    output logic            s_o_orig_vld,
    output upli_origdata_t  s_o_orig,
    output logic            s_c_rd_vld,
    output upli_rdrsp_t     s_c_rd,
    output logic            s_c_wr_vld,
    // ---------------- inbound credit returns (for the station's outbound channels)
    input  upli_credit_t    a_c_req_cr,
    input  upli_credit_t    a_c_orig_cr,
    input  upli_credit_t    a_o_rd_cr,
    input  upli_credit_t    a_o_wr_cr,
    input  logic [3:0][1:0] a_cr_par,          // {ctl, vld} of c_req_cr, c_orig_cr, o_rd_cr, o_wr_cr
    output upli_credit_t    s_c_req_cr,
    output upli_credit_t    s_c_orig_cr,
    output upli_credit_t    s_o_rd_cr,
    output upli_credit_t    s_o_wr_cr,
    // ---------------- outbound: parity for the accelerator
    input  logic            o_rd_vld,
    input  upli_rdrsp_t     o_rd,
    input  logic            o_wr_vld,
    input  upli_wrrsp_t     o_wr,
    input  logic            c_req_vld,
    input  upli_req_t       c_req,
    input  logic            c_orig_vld,
    input  upli_origdata_t  c_orig,
    input  upli_credit_t    o_req_cr,
    input  upli_credit_t    o_orig_cr,
    input  upli_credit_t    c_rd_cr,
    input  upli_credit_t    c_wr_cr,
    output logic [10:0]     o_rd_par,
    output logic [2:0]      o_wr_par,
    output logic [3:0]      c_req_par,
    output logic [10:0]     c_orig_par,
    output logic [3:0][1:0] cr_par,            // {ctl, vld} of o_req_cr, o_orig_cr, c_rd_cr, c_wr_cr
    // ---------------- errors
    output logic [21:0]     err,               // this cycle's failures, bits as CSR PAR_ERR
    output logic            ctl_err,
    output logic [1:0]      poison
);
  function automatic logic [1:0] cr_gen(upli_credit_t c);
    return {credit_parity(c), ^c.vld};
  endfunction

  // ---------------- checks
  logic [21:0] e;
  logic [3:0]  cr_bad;
  upli_credit_t [3:0] a_cr;
  assign a_cr = {a_o_wr_cr, a_o_rd_cr, a_c_orig_cr, a_c_req_cr};

  always_comb begin
    e = '0;
    e[0]  = a_o_req_vld ^ a_o_req_par[0];
    e[1]  = a_o_req_vld && (req_parity(a_o_req) ^ a_o_req_par[1]);
    e[2]  = a_o_req_vld && (req_addr_parity(a_o_req) ^ a_o_req_par[2]);
    e[3]  = a_o_orig_vld ^ a_o_orig_par[0];
    e[4]  = a_o_orig_vld && (origdata_fields_parity(a_o_orig) ^ a_o_orig_par[1]);
    e[5]  = a_c_rd_vld ^ a_c_rd_par[0];
    e[6]  = a_c_rd_vld && (rdrsp_parity(a_c_rd) ^ a_c_rd_par[1]);
    e[7]  = a_c_wr_vld ^ a_c_wr_par[0];
    e[8]  = a_c_wr_vld && (wrrsp_parity(a_c_wr) ^ a_c_wr_par[1]);
    for (int k = 0; k < 4; k++) begin
      e[9 + k]  = ^a_cr[k].vld ^ a_cr_par[k][0];
      e[13 + k] = |a_cr[k].vld && (credit_parity(a_cr[k]) ^ a_cr_par[k][1]);
    end
    e[17] = a_o_orig_vld && !e[3] && !e[4] &&
            ((origdata_parity(a_o_orig) != a_o_orig_par[10:3]) ||
             (origdata_byte_en_parity(a_o_orig) ^ a_o_orig_par[2]));
    e[18] = a_c_rd_vld && !e[5] && !e[6] && (rdrsp_data_parity(a_c_rd) != a_c_rd_par[9:2]);
    // CS 3.1.1 / 8.5 AuthTag parity (control errors)
    e[19] = a_o_req_vld && (req_auth_tag_parity(a_o_req) ^ a_o_req_par[3]);
    e[20] = a_c_rd_vld  && (rdrsp_auth_tag_parity(a_c_rd) ^ a_c_rd_par[10]);
    e[21] = a_c_wr_vld  && (wrrsp_auth_tag_parity(a_c_wr) ^ a_c_wr_par[2]);
  end
  assign err     = e;
  assign ctl_err = |e[16:0] || |e[21:19];
  assign poison  = e[18:17];
  for (genvar k = 0; k < 4; k++) begin : g_cr
    assign cr_bad[k] = e[9 + k] || e[13 + k];
  end

  // ---------------- inbound: drop on control errors, poison on data errors
  assign s_o_req_vld  = a_o_req_vld && !(e[0] || e[1] || e[2] || e[19]);
  assign s_o_orig_vld = a_o_orig_vld && !(e[3] || e[4]);
  assign s_c_rd_vld   = a_c_rd_vld && !(e[5] || e[6] || e[20]);
  assign s_c_wr_vld   = a_c_wr_vld && !(e[7] || e[8] || e[21]);
  always_comb begin
    s_o_orig = a_o_orig;
    s_o_orig.error = a_o_orig.error | e[17];
    s_c_rd = a_c_rd;
    s_c_rd.data_error = a_c_rd.data_error | e[18];
  end
  always_comb begin
    s_c_req_cr  = a_c_req_cr;
    s_c_orig_cr = a_c_orig_cr;
    s_o_rd_cr   = a_o_rd_cr;
    s_o_wr_cr   = a_o_wr_cr;
    if (cr_bad[0]) s_c_req_cr.vld = '0;
    if (cr_bad[1]) s_c_orig_cr.vld = '0;
    if (cr_bad[2]) s_o_rd_cr.vld = '0;
    if (cr_bad[3]) s_o_wr_cr.vld = '0;
  end

  // ---------------- outbound parity
  assign o_rd_par   = {rdrsp_auth_tag_parity(o_rd) & o_rd_vld, rdrsp_data_parity(o_rd),
                       rdrsp_parity(o_rd) & o_rd_vld, o_rd_vld};
  assign o_wr_par   = {wrrsp_auth_tag_parity(o_wr) & o_wr_vld, wrrsp_parity(o_wr) & o_wr_vld, o_wr_vld};
  assign c_req_par  = {req_auth_tag_parity(c_req) & c_req_vld, req_addr_parity(c_req) & c_req_vld,
                       req_parity(c_req) & c_req_vld, c_req_vld};
  assign c_orig_par = {origdata_parity(c_orig), origdata_byte_en_parity(c_orig),
                       origdata_fields_parity(c_orig) & c_orig_vld, c_orig_vld};
  assign cr_par     = {cr_gen(c_wr_cr), cr_gen(c_rd_cr), cr_gen(o_orig_cr), cr_gen(o_req_cr)};
endmodule
