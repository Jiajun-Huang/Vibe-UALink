// KDF-KMAC256 (CS 8.5.7.2; NIST SP 800-108r1 4.4, SP 800-185): key = KMAC256(K, X, 256, "KDF") with K the
// 256-bit master key and X the 88-bit context (Table 8-7). One Keccak-f[1600] round per cycle: three
// absorbed blocks of 24 rounds each, 72 cycles from start to done. One derivation at a time.
module sec_kdf (
    input  logic         clk,
    input  logic         rst_n,
    input  logic         start,                // accepted when !busy
    input  logic [255:0] master,               // byte 0 in [255:248]
    input  logic [87:0]  context_x,            // byte 0 (the first byte) in [87:80]
    output logic         busy,
    output logic         done,                 // one cycle, key valid with it
    output logic [255:0] key                   // byte 0 in [255:248]
);
  import sec_pkg::*;

  localparam int RATE = 1088;

  logic [1599:0] st_q;
  logic [1:0]    blk_q;                        // block being permuted
  logic [4:0]    rnd_q;
  logic          run_q;
  logic [255:0]  mk_q;
  logic [87:0]   ctx_q;

  // the block absorbed next, with the key / context inserted
  function automatic logic [RATE-1:0] block(input logic [1:0] n, input logic [255:0] k, input logic [87:0] x);
    logic [RATE-1:0] b;
    b = (n == 2'd0) ? KMAC_BLK0 : (n == 2'd1) ? KMAC_BLK1 : KMAC_BLK2;
    if (n == 2'd1)
      for (int j = 0; j < 32; j++) b[8*(KMAC_KEY_OFF+j) +: 8] = k[255-8*j -: 8];
    if (n == 2'd2)
      for (int j = 0; j < 11; j++) b[8*(KMAC_CTX_OFF+j) +: 8] = x[87-8*j -: 8];
    return b;
  endfunction

  logic [1599:0] rnd_out;
  always_comb rnd_out = keccak_round(st_q, KECCAK_RC[rnd_q]);

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      run_q <= 1'b0;
      done  <= 1'b0;
      blk_q <= '0;
      rnd_q <= '0;
    end else begin
      done <= 1'b0;
      if (start && !run_q) begin
        run_q <= 1'b1;
        blk_q <= '0;
        rnd_q <= '0;
      end else if (run_q) begin
        if (rnd_q == 5'd23) begin
          rnd_q <= '0;
          if (blk_q == 2'd2) begin
            run_q <= 1'b0;
            done  <= 1'b1;
          end else begin
            blk_q <= blk_q + 2'd1;
          end
        end else begin
          rnd_q <= rnd_q + 5'd1;
        end
      end
    end
  end

  always_ff @(posedge clk) begin
    if (start && !run_q) begin
      mk_q  <= master;
      ctx_q <= context_x;
      st_q  <= {512'h0, block(2'd0, master, context_x)};       // absorb block 0 into the zero state
    end else if (run_q) begin
      if (rnd_q == 5'd23 && blk_q != 2'd2)
        st_q <= rnd_out ^ {512'h0, block(blk_q + 2'd1, mk_q, ctx_q)};
      else
        st_q <= rnd_out;
    end
  end

  assign busy = run_q;
  // squeeze: the first 32 bytes of the state, byte j in [8j +: 8]
  always_comb
    for (int j = 0; j < 32; j++) key[255-8*j -: 8] = st_q[8*j +: 8];
endmodule
