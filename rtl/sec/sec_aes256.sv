// AES-256 forward cipher (FIPS 197), fully pipelined: one block per cycle, LAT = 15 cycles. The key
// schedule runs alongside each block (stage r derives w[4r .. 4r+7] from the previous window), so any
// block may use a different key and no round keys are stored.
module sec_aes256 #(
    parameter int IDW = 8                      // user tag carried with each block
) (
    input  logic           clk,
    input  logic           rst_n,
    input  logic           in_valid,
    input  logic [255:0]   in_key,             // key byte 0 in [255:248]
    input  logic [127:0]   in_blk,             // block byte 0 in [127:120]
    input  logic [IDW-1:0] in_id,
    output logic           out_valid,
    output logic [127:0]   out_blk,
    output logic [IDW-1:0] out_id
);
  import sec_pkg::*;

  localparam int NR = 14;

  logic           v_q  [NR+1];
  logic [127:0]   s_q  [NR+1];
  logic [255:0]   kw_q [NR+1];                 // stage r: words w[4r .. 4r+7]
  logic [IDW-1:0] id_q [NR+1];

  // stage 0: AddRoundKey with w[0..3]
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      v_q[0] <= 1'b0;
    end else begin
      v_q[0] <= in_valid;
    end
  end
  always_ff @(posedge clk) begin
    s_q[0]  <= in_blk ^ in_key[255:128];
    kw_q[0] <= in_key;
    id_q[0] <= in_id;
  end

  for (genvar r = 1; r <= NR; r++) begin : g_round
    logic [255:0] kw_n;
    always_comb kw_n = key_next(kw_q[r-1], r);
    always_ff @(posedge clk) begin
      if (!rst_n) v_q[r] <= 1'b0;
      else        v_q[r] <= v_q[r-1];
    end
    always_ff @(posedge clk) begin
      s_q[r]  <= aes_round(s_q[r-1], kw_n[255:128], r == NR);
      kw_q[r] <= kw_n;
      id_q[r] <= id_q[r-1];
    end
  end

  assign out_valid = v_q[NR];
  assign out_blk   = s_q[NR];
  assign out_id    = id_q[NR];

  // the last window's second half (w[60..63]) does not exist in AES-256
  logic unused;
  assign unused = ^kw_q[NR][127:0];
endmodule
