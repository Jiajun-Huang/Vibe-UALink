// Receive PCS, one PL (DL/PL 3.3, 3.4.3; docs/spec_notes/pcs_notes.md P5-P9).
//
// Alignment (P6): the PMA delivers 544-bit words at any bit offset. While unlocked every offset of each
// word is searched for the alignment markers (lanes 0 and 1); a candidate is confirmed by a second marker
// at the same codeword phase; locked, the codeword boundary is kept and lost on loss of signal, no marker
// for 3 x (AM_PERIOD + RAM_PERIOD) codewords (three markers missed in a row), or 3 uncorrectable
// codewords in a row.
// FEC pipeline, one codeword per 10 words of this PL (P5): S1 collects the codeword and computes the 30
// syndromes; S2 runs inversionless Berlekamp-Massey (3 iterations per word) and the error evaluator; S3
// runs the Chien search and Forney (55 positions per word) and corrects; S4 sends the codeword to the RS,
// 8 blocks per word: an uncorrectable codeword with sync headers 00 (R11), an AM codeword (markers found
// after the FEC) with AM_BLK in its first 20 blocks (the descrambler does not advance over them), others
// de-transcoded and descrambled; the first two blocks descrambled after an uncorrectable codeword also
// get sync header 00 (their keystream depends on uncorrected bits, P8). Before lock (and for the first codeword after it, while the descrambler
// synchronizes) the RS gets Local Fault ordered sets. Latency 3 codewords + 1 word.
module pcs_rx_lane
  import rs_pkg::*;
  import pcs_pkg::*;
#(
    parameter int AM_PERIOD  = 4096,       // codewords
    parameter int RAM_PERIOD = 32
) (
    input  logic          clk,
    input  logic          rst_n,
    input  logic          en,               // a PMA word of this PL
    input  logic [WB-1:0] din,
    input  logic          sd,               // PMA signal detect
    output logic          out_valid,        // the cycle after en: 8 blocks for the RS
    output blk_t [7:0]    out_blk,
    output logic          lock,
    // per codeword, with its last S3 word
    output logic          cw_done,
    output logic          cw_corr,          // corrected (errors found)
    output logic          cw_uncorr,
    output logic [4:0]    cw_nsym           // symbols corrected
);
  localparam int GAP = 3 * (AM_PERIOD + RAM_PERIOD);   // an uncorrectable AM codeword may hide one marker
  localparam int GW  = $clog2(GAP + 2);
  localparam blk_t LF_BLK = '{sh: SH_CTRL, p: P_LF};
  localparam blk_t AMB    = '{sh: SH_CTRL, p: {{7{8'hFF}}, BT_START}};

  typedef logic [NPAR-1:0][9:0] syn_t;
  typedef logic [NPAR:0][9:0] poly_t;       // coefficients 0..30, low first

  // ---------------- GF helpers for the pipeline
  // a * alpha^j
  function automatic logic [9:0] mul_a(input logic [9:0] a, input int j);
    return (a == '0) ? '0 : GF_EXP[int'(GF_LOG[a]) + j];
  endfunction

  // syndromes after ns more symbols (Horner, symbol s = sym[10s +: 10])
  function automatic syn_t syn_upd(input syn_t s_in, input logic [WB+9:0] sym, input int ns);
    syn_t s;
    s = s_in;
    for (int i = 0; i < 55; i++)
      if (i < ns)
        for (int j = 0; j < NPAR; j++) s[j] = mul_a(s[j], j) ^ sym[10*i +: 10];
    return s;
  endfunction

  // one inversionless Berlekamp-Massey iteration r: {lam, b, gamma, L}
  typedef struct packed {
    poly_t      lam;
    poly_t      b;
    logic [9:0] gamma;
    logic [5:0] l;
  } bm_t;

  function automatic bm_t bm_iter(input bm_t st, input syn_t s, input int r);
    bm_t o;
    logic [9:0] d;
    poly_t xb;
    d = '0;
    for (int i = 0; i <= NPAR; i++)
      if (i <= int'(st.l) && i <= r) d = d ^ gf_mul(st.lam[i], s[r-i]);
    xb = {st.b[NPAR-1:0], 10'd0};
    for (int i = 0; i <= NPAR; i++) o.lam[i] = gf_mul(st.gamma, st.lam[i]) ^ gf_mul(d, xb[i]);
    if (d != '0 && 2 * int'(st.l) <= r) begin
      o.b     = st.lam;
      o.l     = 6'(r + 1 - int'(st.l));
      o.gamma = d;
    end else begin
      o.b     = xb;
      o.l     = st.l;
      o.gamma = st.gamma;
    end
    return o;
  endfunction

  // error evaluator Omega = S Lambda mod x^30 (coefficients 0..14 suffice when correctable)
  function automatic logic [TCORR-1:0][9:0] omega(input syn_t s, input poly_t lam);
    logic [TCORR-1:0][9:0] om;
    for (int i = 0; i < TCORR; i++) begin
      om[i] = '0;
      for (int k = 0; k <= i; k++) om[i] = om[i] ^ gf_mul(s[i-k], lam[k]);
    end
    return om;
  endfunction

  // Chien + Forney over positions base .. base + 54: {roots, corrections (symbol k at [10k +: 10])}
  function automatic logic [550+5:0] chien(input poly_t lam, input logic [TCORR-1:0][9:0] om, input int base);
    logic [549:0] corr;
    logic [5:0] n;
    logic [9:0] y, yo, yd, e;
    int lx, li;
    corr = '0;
    n = '0;
    for (int k = 0; k < 55; k++) begin
      li = base + k;
      if (li < NSYM) begin
        lx = (480 + li) % 1023;            // log of X^-1, X = alpha^(543 - li)
        y = '0;
        for (int c = TCORR; c >= 0; c--) y = mul_a(y, lx) ^ lam[c];
        if (y == '0) begin
          n = n + 6'd1;
          yo = '0;
          for (int c = TCORR - 1; c >= 0; c--) yo = mul_a(yo, lx) ^ om[c];
          yd = '0;                         // Lambda'(x) = sum over odd c of lam[c] x^(c-1)
          for (int c = TCORR; c >= 1; c--) yd = mul_a(yd, lx) ^ ((c % 2 == 1) ? lam[c] : 10'd0);
          if (yo != '0 && yd != '0) begin
            // e = X * Omega / Lambda': logs (543 - li) + log yo - log yd
            e = GF_EXP[(int'(GF_LOG[yo]) + 2046 - int'(GF_LOG[yd]) + (543 - li)) % 1023];
            corr[10*k +: 10] = e;
          end
        end
      end
    end
    return {n, corr};
  endfunction

  // ---------------- alignment
  typedef enum logic [1:0] {A_SEARCH, A_CHECK, A_LOCK} al_e;
  al_e             al_q;
  logic [WB-1:0]   prev_q;
  logic [9:0]      off_q;
  logic [3:0]      ph_q;                  // codeword word index of the aligned word at this en
  logic [GW-1:0]   gap_q;
  logic [1:0]      unc_run_q;
  logic            hit_any;
  logic [9:0]      hit_off;
  logic [2*WB-1:0] win;
  logic [WB-1:0]   aw;
  logic            mk_ok;
  assign win = {din, prev_q};
  assign aw  = win[{1'b0, off_q} +: WB];
  // the marker at the expected place, up to 6 bits in error
  always_comb begin
    logic [SRCH_BITS-1:0] dif;
    dif   = (aw[SRCH_BITS-1:0] ^ SRCH_PAT) & SRCH_MASK;
    mk_ok = $countones(dif) <= 6;
  end
  // search: the lowest offset in the older word where the marker starts (exact)
  always_comb begin
    hit_any = 1'b0;
    hit_off = '0;
    if (en && sd && al_q != A_LOCK)
      for (int o = WB - 1; o >= 0; o--)
        if ((win[o +: SRCH_BITS] & SRCH_MASK) == SRCH_PAT) begin
          hit_any = 1'b1;
          hit_off = 10'(o);
        end
  end

  // ---------------- pipeline state
  logic             s1_v_q;                 // S1 collecting a codeword aligned from its word 0
  logic [WB*9-1:0] s1_buf_q;                // words 0..8 (word 9 goes straight to S2)
  syn_t             s1_s_q;
  logic [9:0]       s1_gear_q;
  logic [3:0]       s1_gn_q;
  logic             s2_v_q, s2_nz_q;
  logic [CW_BITS-1:0] s2_buf_q;
  syn_t             s2_s_q;
  bm_t              s2_bm_q;
  logic             s3_v_q, s3_nz_q;
  logic [CW_BITS-1:0] s3_buf_q;
  poly_t            s3_lam_q;
  logic [5:0]       s3_l_q, s3_n_q;
  logic [TCORR-1:0][9:0] s3_om_q;
  logic             s4_v_q, s4_unc_q;
  logic [MSG_BITS-1:0] s4_buf_q;
  logic [57:0]      dsc_q;
  logic [1:0]       taint_q;                // blocks still to flag after an uncorrectable codeword
  logic             synced_q;               // S4 may send: locked, and the descrambler ran over a codeword
  logic [3:0]       ph;                     // codeword phase of this en
  logic             aligned;                // the aligned word at this en belongs to a codeword
  logic             start_new;              // a candidate found at this en (its word 0 is aw at hit_off)

  assign start_new = hit_any && al_q == A_SEARCH;
  assign aligned   = al_q != A_SEARCH || start_new;
  assign ph        = start_new ? 4'd0 : ph_q;

  // S1 inputs for this en
  logic [WB-1:0]    aw_now;
  logic [WB+9:0]    s1_cat;
  logic [3:0]       s1_gn;
  int               s1_nb, s1_ns;
  assign aw_now = start_new ? win[{1'b0, hit_off} +: WB] : aw;
  always_comb begin
    s1_gn  = (ph == 4'd0) ? 4'd0 : s1_gn_q;
    s1_cat = ((WB + 10)'(aw_now) << s1_gn) | (WB + 10)'((ph == 4'd0) ? 10'd0 : s1_gear_q);
    s1_nb  = int'(s1_gn) + WB;
    s1_ns  = s1_nb / 10;
  end

  // heavy next-state logic, evaluated on this PL's words only
  syn_t             s1_s_n;                 // syndromes including this word
  bm_t              bm_n;                   // S2 after this word's 3 iterations
  logic [550+5:0]   ch;                     // S3: roots and corrections of this word's 55 positions
  logic             s3_run;
  always_comb begin
    s1_s_n = s1_s_q;
    if (en) s1_s_n = syn_upd((ph == 4'd0) ? '0 : s1_s_q, s1_cat, s1_ns);
  end
  always_comb begin
    bm_n = s2_bm_q;
    if (en && s2_nz_q)
      bm_n = bm_iter(bm_iter(bm_iter(s2_bm_q, s2_s_q, 3 * int'(ph)), s2_s_q, 3 * int'(ph) + 1), s2_s_q,
                     3 * int'(ph) + 2);
  end
  assign s3_run = s3_nz_q && int'(s3_l_q) <= TCORR;
  always_comb begin
    ch = '0;
    if (en && s3_run) ch = chien(s3_lam_q, s3_om_q, 55 * int'(ph));
  end
  logic [5:0] s3_roots;
  logic       s3_unc;
  assign s3_roots = s3_n_q + ch[555:550];
  assign s3_unc   = s3_nz_q && (!s3_run || s3_roots != s3_l_q);

  // S4: an AM codeword (all 20 lanes' markers after the FEC)
  logic s4_am;
  assign s4_am = !s4_unc_q && (s4_buf_q[AM_BITS-1:0] & POST_MASK) == POST_PAT;

  // S4 output word
  blk_t [7:0]       o_blk;
  logic [57:0]      o_dsc;
  logic [1:0]       o_taint;
  always_comb begin
    logic [58+4*66-1:0] r;
    int t;
    r = '0;
    o_dsc = dsc_q;
    o_taint = taint_q;
    for (int b = 0; b < 8; b++) o_blk[b] = LF_BLK;
    for (int h = 0; h < 2; h++) begin
      t = 2 * int'(ph) + h;
      if (s4_am && t < AM_XBLKS) begin
        for (int b = 0; b < 4; b++) o_blk[4*h+b] = AMB;
      end else begin
        r = dxcode(s4_buf_q[XB*t +: XB], o_dsc);
        o_dsc = r[58+4*66-1 -: 58];
        for (int b = 0; b < 4; b++) begin
          o_blk[4*h+b] = r[66*b +: 66];
          if (s4_unc_q || o_taint != 2'd0) o_blk[4*h+b].sh = 2'b00;
          if (o_taint != 2'd0) o_taint = o_taint - 2'd1;
        end
      end
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      al_q      <= A_SEARCH;
      prev_q    <= '0;
      off_q     <= '0;
      ph_q      <= '0;
      gap_q     <= '0;
      unc_run_q <= '0;
      s1_v_q    <= 1'b0;
      s1_buf_q  <= '0;
      s1_s_q    <= '0;
      s1_gear_q <= '0;
      s1_gn_q   <= '0;
      s2_v_q    <= 1'b0;
      s2_nz_q   <= 1'b0;
      s2_buf_q  <= '0;
      s2_s_q    <= '0;
      s2_bm_q   <= '0;
      s3_v_q    <= 1'b0;
      s3_nz_q   <= 1'b0;
      s3_buf_q  <= '0;
      s3_lam_q  <= '0;
      s3_l_q    <= '0;
      s3_n_q    <= '0;
      s3_om_q   <= '0;
      s4_v_q    <= 1'b0;
      s4_unc_q  <= 1'b0;
      s4_buf_q  <= '0;
      dsc_q     <= '0;
      taint_q   <= '0;
      synced_q  <= 1'b0;
      out_valid <= 1'b0;
      out_blk   <= '0;
      cw_done   <= 1'b0;
      cw_corr   <= 1'b0;
      cw_uncorr <= 1'b0;
      cw_nsym   <= '0;
    end else begin
      out_valid <= 1'b0;
      cw_done   <= 1'b0;
      cw_corr   <= 1'b0;
      cw_uncorr <= 1'b0;
      if (en) begin
        prev_q <= din;
        // ---------------- alignment state
        if (!sd) begin
          al_q <= A_SEARCH;
        end else if (start_new) begin
          al_q  <= A_CHECK;
          off_q <= hit_off;
          gap_q <= '0;
        end else if (al_q != A_SEARCH && ph == 4'd0) begin
          if (mk_ok) begin
            al_q  <= A_LOCK;
            gap_q <= '0;
          end else if (int'(gap_q) >= GAP) begin
            al_q <= A_SEARCH;
          end else begin
            gap_q <= gap_q + 1'b1;
          end
        end
        ph_q <= (ph == 4'd9) ? 4'd0 : ph + 4'd1;
        // ---------------- S1: collect and syndromes
        if (ph != 4'd9) s1_buf_q[WB*int'(ph) +: WB] <= aw_now;
        s1_s_q    <= s1_s_n;
        s1_gn_q   <= 4'(s1_nb - 10 * s1_ns);
        s1_gear_q <= 10'(s1_cat >> (10 * s1_ns));
        if (ph == 4'd0) s1_v_q <= aligned && sd;
        else if (!(aligned && sd)) s1_v_q <= 1'b0;
        // ---------------- S2: Berlekamp-Massey, 3 iterations per word (30 in all)
        s2_bm_q <= bm_n;
        // ---------------- S3: Chien / Forney, 55 positions per word
        if (s3_run && ph != 4'd9) begin
          s3_n_q <= s3_roots;
          s3_buf_q[550*int'(ph) +: 550] <= s3_buf_q[550*int'(ph) +: 550] ^ ch[549:0];
        end
        // ---------------- S4: to the RS
        out_valid <= 1'b1;
        out_blk   <= (s4_v_q && synced_q) ? o_blk : {8{LF_BLK}};
        if (s4_v_q) begin
          dsc_q   <= o_dsc;
          taint_q <= (s4_unc_q && ph == 4'd9) ? 2'd2 : o_taint;
        end
        // ---------------- codeword boundary: hand over
        if (ph == 4'd9) begin
          // S3 -> S4
          // (positions 495..543 of this word: message bits from 4950, the rest parity)
          s4_v_q    <= s3_v_q;
          s4_unc_q  <= s3_unc;
          s4_buf_q  <= s3_buf_q[MSG_BITS-1:0] ^ MSG_BITS'({ch[549:0], 4950'd0});
          synced_q  <= s4_v_q && al_q == A_LOCK; // decided per codeword, at its boundary
          cw_done   <= s3_v_q;
          cw_corr   <= s3_v_q && s3_nz_q && !s3_unc;
          cw_uncorr <= s3_v_q && s3_unc;
          cw_nsym   <= s3_unc ? 5'd0 : 5'(s3_l_q);
          // S2 -> S3
          s3_v_q   <= s2_v_q;
          s3_nz_q  <= s2_nz_q;
          s3_buf_q <= s2_buf_q;
          s3_lam_q <= s2_nz_q ? bm_n.lam : '0;
          s3_l_q   <= s2_nz_q ? bm_n.l : '0;
          s3_om_q  <= s2_nz_q ? omega(s2_s_q, bm_n.lam) : '0;
          s3_n_q   <= '0;
          // S1 -> S2
          s2_v_q   <= s1_v_q && aligned && sd;
          s2_buf_q <= {aw_now, s1_buf_q[WB*9-1:0]};
          s2_s_q   <= s1_s_n;
          s2_nz_q  <= s1_s_n != '0;
          s2_bm_q  <= '{lam: poly_t'(1), b: poly_t'(1), gamma: 10'd1, l: '0};
        end
      end
      // a new alignment: the codewords in flight belong to the old one
      if (en && start_new) begin
        s2_v_q  <= 1'b0;
        s2_nz_q <= 1'b0;
        s3_v_q  <= 1'b0;
        s3_nz_q <= 1'b0;
        s4_v_q  <= 1'b0;
      end
      // uncorrectable run and the rest of the lock rules
      if (cw_done) begin
        unc_run_q <= cw_uncorr ? ((unc_run_q == 2'd3) ? 2'd3 : unc_run_q + 2'd1) : 2'd0;
      end
      if (al_q == A_LOCK && unc_run_q == 2'd3) begin
        al_q      <= A_SEARCH;
        unc_run_q <= '0;
      end
    end
  end
  assign lock = al_q == A_LOCK;
endmodule
