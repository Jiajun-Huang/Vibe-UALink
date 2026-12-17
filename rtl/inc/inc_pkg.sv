// In-Network Collective reductions (CS Table 2-5, 6.6; docs/spec_notes/inc_notes.md), bit-exact with the
// Python model dv/model/ualink/inc (fp.py, reduce.py).
//
// Floating point: an add computes the sum exactly enough for one correct rounding (operands aligned in a
// 67-bit field with a sticky bit) and rounds once to the target format; conversions round once. Formats:
// FP64, FP32, FP16, BF16, E5M2, E4M3 (no infinities). Rounding: RNE RNA RZ RU RD and SR (I4).
// One element per call (up to 64 bits); the engine runs several lanes in parallel.

// function library: not every constant is referenced, functions use parts of their locals
/* verilator lint_off UNUSEDPARAM */
/* verilator lint_off UNUSEDSIGNAL */
package inc_pkg;

  typedef enum logic [2:0] {F_FP64 = 3'd0, F_FP32 = 3'd1, F_FP16 = 3'd2, F_BF16 = 3'd3, F_E5M2 = 3'd4,
                            F_E4M3 = 3'd5} fmt_e;
  typedef enum logic [2:0] {K_IMIN = 3'd0, K_IMAX = 3'd1, K_IADD = 3'd2, K_AND = 3'd3, K_OR = 3'd4,
                            K_XOR = 3'd5, K_FADD = 3'd6, K_FMM = 3'd7} kind_e;
  typedef enum logic [2:0] {MM_NUM2008 = 3'd0, MM_IEEE2019 = 3'd1, MM_NUMBER2019 = 3'd2, MM_FP8 = 3'd3,
                            MM_FP8NUM = 3'd4} mm_e;

  localparam logic [2:0] RM_RNE = 3'd0, RM_RNA = 3'd1, RM_RZ = 3'd2, RM_RU = 3'd3, RM_RD = 3'd4, RM_SR = 3'd7;
  localparam logic [1:0] FN_INIT = 2'd0, FN_STEP = 2'd1, FN_FINAL = 2'd2;

  typedef struct packed {
    logic       legal;
    kind_e      kind;
    logic [3:0] isz;      // input element bytes
    logic [3:0] osz;      // output element bytes
    logic       sgn;      // signed integer
    fmt_e       fin;
    fmt_e       fmid;
    fmt_e       fout;
    mm_e        mm;
    logic       is_max;
  } rop_t;

  // ---------------------------------------------------------------- formats
  function automatic int fmt_eb(fmt_e f);
    case (f)
      F_FP64:  return 11;
      F_FP32:  return 8;
      F_FP16:  return 5;
      F_BF16:  return 8;
      F_E5M2:  return 5;
      default: return 4;
    endcase
  endfunction

  function automatic int fmt_mb(fmt_e f);
    case (f)
      F_FP64:  return 52;
      F_FP32:  return 23;
      F_FP16:  return 10;
      F_BF16:  return 7;
      F_E5M2:  return 2;
      default: return 3;
    endcase
  endfunction

  function automatic int fmt_bytes(fmt_e f);
    return (1 + fmt_eb(f) + fmt_mb(f)) / 8;
  endfunction

  // ---------------------------------------------------------------- ReduceOp/DataType (Table 2-5, I2)
  function automatic rop_t rop_decode(logic [6:0] c);
    rop_t r;
    r       = '0;
    r.legal = 1'b1;
    r.fin   = F_FP64;
    r.fmid  = F_FP64;
    r.fout  = F_FP64;
    if (c < 7'h08 || (c >= 7'h08 && c < 7'h10)) begin
      logic [2:0] t;
      t      = c[2:0];
      r.kind = (c < 7'h08) ? K_IMIN : K_IMAX;
      r.isz  = 4'd1 << t[2:1];
      r.osz  = r.isz;
      r.sgn  = t[0];
    end else if (c < 7'h14) begin
      r.kind = K_IADD;
      r.isz  = 4'd1 << c[1:0];
      r.osz  = r.isz;
    end else if (c <= 7'h16) begin
      r.kind = (c == 7'h14) ? K_AND : (c == 7'h15) ? K_OR : K_XOR;
      r.isz  = 4'd1;
      r.osz  = 4'd1;
    end else if (c >= 7'h40 && c <= 7'h53) begin
      r.kind = K_FADD;
      case (c)
        7'h40: begin r.fin = F_FP64; r.fmid = F_FP64; r.fout = F_FP64; end
        7'h41: begin r.fin = F_FP32; r.fmid = F_FP32; r.fout = F_FP32; end
        7'h42: begin r.fin = F_FP16; r.fmid = F_FP16; r.fout = F_FP16; end
        7'h43: begin r.fin = F_BF16; r.fmid = F_BF16; r.fout = F_BF16; end
        7'h44: begin r.fin = F_FP16; r.fmid = F_FP32; r.fout = F_FP16; end
        7'h45: begin r.fin = F_BF16; r.fmid = F_FP32; r.fout = F_BF16; end
        7'h46: begin r.fin = F_E5M2; r.fmid = F_FP16; r.fout = F_E5M2; end
        7'h47: begin r.fin = F_E5M2; r.fmid = F_BF16; r.fout = F_E5M2; end
        7'h48: begin r.fin = F_E5M2; r.fmid = F_FP32; r.fout = F_E5M2; end
        7'h49: begin r.fin = F_E4M3; r.fmid = F_FP16; r.fout = F_E4M3; end
        7'h4A: begin r.fin = F_E4M3; r.fmid = F_BF16; r.fout = F_E4M3; end
        7'h4B: begin r.fin = F_E4M3; r.fmid = F_FP32; r.fout = F_E4M3; end
        7'h4C: begin r.fin = F_E5M2; r.fmid = F_FP16; r.fout = F_FP16; end
        7'h4D: begin r.fin = F_E5M2; r.fmid = F_BF16; r.fout = F_BF16; end
        7'h4E: begin r.fin = F_E5M2; r.fmid = F_FP32; r.fout = F_FP32; end
        7'h4F: begin r.fin = F_E4M3; r.fmid = F_FP16; r.fout = F_FP16; end
        7'h50: begin r.fin = F_E4M3; r.fmid = F_BF16; r.fout = F_BF16; end
        7'h51: begin r.fin = F_E4M3; r.fmid = F_FP32; r.fout = F_FP32; end
        7'h52: begin r.fin = F_FP16; r.fmid = F_FP32; r.fout = F_FP32; end
        default: begin r.fin = F_BF16; r.fmid = F_FP32; r.fout = F_FP32; end
      endcase
      r.isz = 4'(fmt_bytes(r.fin));
      r.osz = 4'(fmt_bytes(r.fout));
    end else if (c >= 7'h54 && c <= 7'h6B) begin
      logic [6:0] o;
      o      = c - 7'h54;
      r.kind = K_FMM;
      case (o[4:2])
        3'd0: begin r.mm = MM_NUM2008;    r.is_max = 1'b1; end
        3'd1: begin r.mm = MM_NUM2008;    r.is_max = 1'b0; end
        3'd2: begin r.mm = MM_IEEE2019;   r.is_max = 1'b1; end
        3'd3: begin r.mm = MM_IEEE2019;   r.is_max = 1'b0; end
        3'd4: begin r.mm = MM_NUMBER2019; r.is_max = 1'b1; end
        default: begin r.mm = MM_NUMBER2019; r.is_max = 1'b0; end
      endcase
      r.fin = fmt_e'({1'b0, o[1:0]});      // FP64 FP32 FP16 BF16
    end else if (c >= 7'h6C && c <= 7'h73) begin
      r.kind   = K_FMM;
      r.mm     = (c < 7'h70) ? MM_FP8 : MM_FP8NUM;
      r.is_max = !c[0];
      r.fin    = c[1] ? F_E4M3 : F_E5M2;
    end else begin
      r.legal = 1'b0;
    end
    if (r.kind == K_FMM) begin
      r.fmid = r.fin;
      r.fout = r.fin;
      r.isz  = 4'(fmt_bytes(r.fin));
      r.osz  = r.isz;
    end
    return r;
  endfunction

  // legal ReduceOp/DataType and RoundMode (I5)
  function automatic logic rop_legal(logic [6:0] c, logic [2:0] rm);
    rop_t r;
    r = rop_decode(c);
    if (!r.legal) return 1'b0;
    if (r.kind == K_FADD) return rm <= RM_RD || rm == RM_SR;
    return rm == 3'd0;
  endfunction

  // stochastic-rounding random value (I4)
  function automatic logic [7:0] rand8(logic [7:0] seed, logic [7:0] elem, logic [7:0] step);
    logic [31:0] k;
    k = {8'd0, seed, elem, step} * 32'h9E37_79B1;
    return k[31:24];
  endfunction

  // ---------------------------------------------------------------- encodings
  function automatic logic [63:0] fp_qnan(fmt_e f, logic s);
    int eb, mb;
    eb = fmt_eb(f);
    mb = fmt_mb(f);
    if (f == F_E4M3) return {56'd0, s, 7'h7F};
    return (64'(s) << (eb + mb)) | (((64'd1 << eb) - 64'd1) << mb) | (64'd1 << (mb - 1));
  endfunction

  function automatic logic [63:0] fp_inf(fmt_e f, logic s);
    int eb, mb;
    eb = fmt_eb(f);
    mb = fmt_mb(f);
    return (64'(s) << (eb + mb)) | (((64'd1 << eb) - 64'd1) << mb);
  endfunction

  function automatic logic [63:0] fp_maxf(fmt_e f, logic s);
    int eb, mb;
    eb = fmt_eb(f);
    mb = fmt_mb(f);
    if (f == F_E4M3) return {56'd0, s, 7'h7E};
    return (64'(s) << (eb + mb)) | (((64'd1 << eb) - 64'd2) << mb) | ((64'd1 << mb) - 64'd1);
  endfunction

  function automatic logic fp_sign(fmt_e f, logic [63:0] x);
    return x[fmt_eb(f) + fmt_mb(f)];
  endfunction

  function automatic logic fp_is_nan(fmt_e f, logic [63:0] x);
    int eb, mb;
    logic [63:0] e, m;
    eb = fmt_eb(f);
    mb = fmt_mb(f);
    e  = (x >> mb) & ((64'd1 << eb) - 64'd1);
    m  = x & ((64'd1 << mb) - 64'd1);
    if (f == F_E4M3) return e == 64'hF && m == 64'h7;
    return e == ((64'd1 << eb) - 64'd1) && m != 64'd0;
  endfunction

  function automatic logic fp_is_inf(fmt_e f, logic [63:0] x);
    int eb, mb;
    logic [63:0] e, m;
    eb = fmt_eb(f);
    mb = fmt_mb(f);
    e  = (x >> mb) & ((64'd1 << eb) - 64'd1);
    m  = x & ((64'd1 << mb) - 64'd1);
    return f != F_E4M3 && e == ((64'd1 << eb) - 64'd1) && m == 64'd0;
  endfunction

  function automatic logic fp_is_snan(fmt_e f, logic [63:0] x);
    return f != F_E4M3 && fp_is_nan(f, x) && !x[fmt_mb(f) - 1];
  endfunction

  function automatic logic [63:0] fp_quiet(fmt_e f, logic [63:0] x);
    if (f != F_E4M3 && fp_is_nan(f, x)) return x | (64'd1 << (fmt_mb(f) - 1));
    return x;
  endfunction

  // ---------------------------------------------------------------- unpacked finite values
  typedef struct packed {
    logic               zero;
    logic               sign;
    logic signed [13:0] exp;     // exponent of the significand's MSB
    logic [52:0]        sig;     // sig[52] = 1 (subnormals normalised)
  } fpu_t;

  function automatic fpu_t fp_unpack(fmt_e f, logic [63:0] x);
    fpu_t u;
    int eb, mb, bias, k;
    logic [63:0] e, m;
    eb     = fmt_eb(f);
    mb     = fmt_mb(f);
    bias   = (1 << (eb - 1)) - 1;
    e      = (x >> mb) & ((64'd1 << eb) - 64'd1);
    m      = x & ((64'd1 << mb) - 64'd1);
    u      = '0;
    u.sign = x[eb + mb];
    if (e == 64'd0 && m == 64'd0) begin
      u.zero = 1'b1;
    end else if (e == 64'd0) begin
      k = 0;
      for (int i = 0; i < 52; i++) if (m[i]) k = i;
      u.exp = 14'(1 - bias - mb + k);
      u.sig = 53'(m << (52 - k));
    end else begin
      u.exp = 14'(int'(e) - bias);
      u.sig = 53'((m << (52 - mb)) | (64'd1 << 52));
    end
    return u;
  endfunction

  // round (-1)^s * sig[63].sig[62:0] * 2^e (+ sticky below) to format f (I5, I6)
  function automatic logic [63:0] fp_round(fmt_e f, logic s, logic signed [13:0] e, logic [63:0] sig,
                                           logic sticky, logic [2:0] rm, logic [7:0] r8);
    int eb, mb, p, bias, emin, ds, biased;
    logic [63:0] sh, kept, mant;
    logic [64:0] kept2;
    logic        st, rbit, rest, up, ovf, to_inf;
    logic [8:0]  sr;
    eb   = fmt_eb(f);
    mb   = fmt_mb(f);
    p    = mb + 1;
    bias = (1 << (eb - 1)) - 1;
    emin = 1 - bias;
    ds   = (int'(e) < emin) ? emin - int'(e) : 0;
    if (ds >= 64) begin
      sh = '0;
      st = sticky | (sig != '0);
    end else begin
      sh = sig >> ds;
      st = sticky | ((sig & ((64'd1 << ds) - 64'd1)) != '0);
    end
    kept = sh >> (64 - p);
    rbit = sh[63-p];
    rest = st | ((sh & ((64'd1 << (63 - p)) - 64'd1)) != '0);
    sr   = {1'b0, 8'(sh >> (56 - p))} + {1'b0, r8};
    case (rm)
      RM_RNE:  up = rbit && (rest || kept[0]);
      RM_RNA:  up = rbit;
      RM_RZ:   up = 1'b0;
      RM_RU:   up = (rbit || rest) && !s;
      RM_RD:   up = (rbit || rest) && s;
      default: up = sr[8];
    endcase
    kept2 = {1'b0, kept} + 65'(up);
    if (ds == 0) begin
      biased = int'(e) + bias;
      if (kept2[p]) begin
        biased = biased + 1;
        mant   = '0;
      end else begin
        mant = kept2[63:0] & ((64'd1 << mb) - 64'd1);
      end
    end else begin
      biased = int'(kept2[mb]);
      mant   = kept2[63:0] & ((64'd1 << mb) - 64'd1);
    end
    if (f == F_E4M3) ovf = biased > 15 || (biased == 15 && mant > 64'd6);
    else ovf = biased >= (1 << eb) - 1;
    if (ovf) begin
      to_inf = rm == RM_RNE || rm == RM_RNA || rm == RM_SR || (rm == RM_RU && !s) || (rm == RM_RD && s);
      if (!to_inf) return fp_maxf(f, s);
      return (f == F_E4M3) ? fp_qnan(f, s) : fp_inf(f, s);
    end
    return (64'(s) << (eb + mb)) | (64'(biased) << mb) | mant;
  endfunction

  // ---------------------------------------------------------------- operations
  function automatic logic [63:0] fp_convert(fmt_e src, fmt_e dst, logic [63:0] x, logic [2:0] rm,
                                             logic [7:0] r8);
    fpu_t u;
    int smb, dmb, deb;
    logic s;
    logic [63:0] pay;
    smb = fmt_mb(src);
    dmb = fmt_mb(dst);
    deb = fmt_eb(dst);
    s   = fp_sign(src, x);
    if (fp_is_nan(src, x)) begin
      if (dst == F_E4M3 || src == F_E4M3) return fp_qnan(dst, s);
      pay = x & ((64'd1 << smb) - 64'd1);
      pay = (dmb >= smb) ? (pay << (dmb - smb)) : (pay >> (smb - dmb));
      return (64'(s) << (deb + dmb)) | (((64'd1 << deb) - 64'd1) << dmb) | pay | (64'd1 << (dmb - 1));
    end
    if (fp_is_inf(src, x)) return (dst == F_E4M3) ? fp_qnan(dst, s) : fp_inf(dst, s);
    u = fp_unpack(src, x);
    if (u.zero) return 64'(s) << (deb + dmb);
    return fp_round(dst, u.sign, u.exp, {u.sig, 11'd0}, 1'b0, rm, r8);
  endfunction

  function automatic logic [63:0] fp_add(fmt_e f, logic [63:0] a, logic [63:0] b, logic [2:0] rm,
                                         logic [7:0] r8);
    fpu_t ua, ub, L, S;
    int d, lz;
    logic [66:0] lx, sx, res, shf;
    logic        st, sgn;
    logic signed [13:0] ex;
    int w;
    w = 1 + fmt_eb(f) + fmt_mb(f);
    if (fp_is_nan(f, a)) return fp_quiet(f, a);
    if (fp_is_nan(f, b)) return fp_quiet(f, b);
    if (fp_is_inf(f, a) || fp_is_inf(f, b)) begin
      if (fp_is_inf(f, a) && fp_is_inf(f, b) && a != b) return fp_qnan(f, 1'b0);
      return fp_is_inf(f, a) ? a : b;
    end
    ua = fp_unpack(f, a);
    ub = fp_unpack(f, b);
    if (ua.zero && ub.zero) return (ua.sign == ub.sign) ? a : (64'(rm == RM_RD) << (w - 1));
    if (ua.zero) return b;
    if (ub.zero) return a;
    if (ua.exp > ub.exp || (ua.exp == ub.exp && ua.sig >= ub.sig)) begin
      L = ua;
      S = ub;
    end else begin
      L = ub;
      S = ua;
    end
    d  = int'(L.exp) - int'(S.exp);
    // [66] carry, [65:13] significand, [12:1] guard, [0] sticky
    lx = {1'b0, L.sig, 13'd0};
    sx = {1'b0, S.sig, 13'd0};
    if (d >= 66) begin
      st = 1'b1;
      sx = '0;
    end else begin
      st = (sx & ((67'd1 << d) - 67'd1)) != '0;
      sx = sx >> d;
    end
    sx[0] = sx[0] | st;
    sgn   = L.sign;
    res   = (L.sign == S.sign) ? lx + sx : lx - sx;
    if (res == '0) return 64'(rm == RM_RD) << (w - 1);
    if (res[66]) begin
      ex = L.exp + 14'sd1;
      return fp_round(f, sgn, ex, res[66:3], |res[2:0], rm, r8);
    end
    lz = 0;
    for (int i = 65; i >= 0; i--) begin
      if (res[i] && lz == 0) lz = 66 - i;
    end
    lz  = lz - 1;                                   // leading zeros below bit 65
    shf = res << lz;
    ex  = L.exp - 14'(lz);
    return fp_round(f, sgn, ex, shf[65:2], |shf[1:0], rm, r8);
  endfunction

  function automatic logic fp_less(fmt_e f, logic [63:0] a, logic [63:0] b);
    logic sa, sb;
    sa = fp_sign(f, a);
    sb = fp_sign(f, b);
    if (sa != sb) return sa;
    return sa ? (a > b) : (a < b);
  endfunction

  function automatic logic [63:0] fp_minmax(fmt_e f, mm_e mm, logic is_max, logic [63:0] a, logic [63:0] b);
    logic na, nb, lt;
    na = fp_is_nan(f, a);
    nb = fp_is_nan(f, b);
    case (mm)
      MM_NUM2008: begin
        if (fp_is_snan(f, a) || fp_is_snan(f, b)) return fp_quiet(f, na ? a : b);
        if (na && nb) return fp_quiet(f, a);
        if (na) return b;
        if (nb) return a;
      end
      MM_IEEE2019, MM_FP8: begin
        if (na || nb) return fp_quiet(f, na ? a : b);
      end
      default: begin
        if (na && nb) return fp_quiet(f, a);
        if (na) return b;
        if (nb) return a;
      end
    endcase
    if (a == b) return a;
    lt = fp_less(f, a, b);
    return is_max ? (lt ? b : a) : (lt ? a : b);
  endfunction

  // ---------------------------------------------------------------- one reduction step of one element
  //   FN_INIT   accumulator from the first Rank's element (up-converted for an Add)
  //   FN_STEP   accumulator op next Rank's element
  //   FN_FINAL  output element from the accumulator (down-converted for an Add if needed)
  function automatic logic [63:0] inc_alu(rop_t r, logic [2:0] rm, logic [7:0] r8, logic [1:0] fn,
                                          logic [63:0] a, logic [63:0] x);
    int n;
    logic [63:0] mask, sa, sx;
    n    = 8 * int'(r.isz);
    mask = (n == 64) ? '1 : ((64'd1 << n) - 64'd1);
    case (fn)
      FN_INIT:  return (r.kind == K_FADD) ? fp_convert(r.fin, r.fmid, x & mask, RM_RNE, 8'd0) : (x & mask);
      FN_FINAL: return (r.kind == K_FADD && r.fout != r.fmid) ? fp_convert(r.fmid, r.fout, a, rm, r8) : a;
      default: begin
        case (r.kind)
          K_AND:  return a & x & mask;
          K_OR:   return (a | x) & mask;
          K_XOR:  return (a ^ x) & mask;
          K_IADD: return (a + x) & mask;
          K_IMIN, K_IMAX: begin
            sa = a & mask;
            sx = x & mask;
            if (r.sgn) begin
              sa = sa ^ (64'd1 << (n - 1));     // offset binary: signed order as unsigned
              sx = sx ^ (64'd1 << (n - 1));
            end
            if (r.kind == K_IMAX) return (sx > sa) ? (x & mask) : (a & mask);
            return (sx < sa) ? (x & mask) : (a & mask);
          end
          K_FMM:   return fp_minmax(r.fin, r.mm, r.is_max, a, x & mask);
          default: return fp_add(r.fmid, a, fp_convert(r.fin, r.fmid, x & mask, RM_RNE, 8'd0), rm, r8);
        endcase
      end
    endcase
  endfunction

endpackage : inc_pkg
/* verilator lint_on UNUSEDSIGNAL */
/* verilator lint_on UNUSEDPARAM */
