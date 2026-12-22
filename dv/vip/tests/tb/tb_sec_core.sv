// UALinkSec crypto cores against the Python model: AES-256 pipeline, KDF-KMAC256, GF(2^128) product.
module tb_sec_core (
    input  logic         clk,
    input  logic         rst_n,
    input  logic         aes_in_valid,
    input  logic [255:0] aes_key,
    input  logic [127:0] aes_blk,
    input  logic [7:0]   aes_id,
    output logic         aes_out_valid,
    output logic [127:0] aes_out,
    output logic [7:0]   aes_out_id,
    input  logic         kdf_start,
    input  logic [255:0] kdf_master,
    input  logic [87:0]  kdf_ctx,
    output logic         kdf_busy,
    output logic         kdf_done,
    output logic [255:0] kdf_key,
    input  logic [127:0] gx,
    input  logic [127:0] gy,
    output logic [127:0] gz,
    input  logic           g_start,
    input  logic           g_encrypt,
    input  logic           g_enc_en,
    input  logic           g_pcrc_en,
    input  logic [255:0]   g_key,
    input  logic [95:0]    g_iv,
    input  logic [255:0]   g_aad,
    input  logic [5:0]     g_aad_len,
    input  logic [2367:0]  g_msg,
    input  logic [2367:0]  g_mask,
    input  logic [8:0]     g_msg_len,
    output logic           g_busy,
    output logic           g_done,
    output logic [2367:0]  g_out,
    output logic [63:0]    g_tag,
    input  logic           gp_start,
    input  logic           gp_out_ready,
    output logic           gp_in_ready,
    output logic           gp_active,
    output logic           gp_done,
    output logic [2367:0]  gp_out,
    output logic [63:0]    gp_tag
);
  /* verilator lint_off PINCONNECTEMPTY */
  sec_gcm #(.AADB(32), .MSGB(296), .NFLIGHT(1)) u_gcm (
      .clk, .rst_n, .start(g_start), .encrypt(g_encrypt), .enc_en(g_enc_en), .pcrc_en(g_pcrc_en), .key(g_key),
      .iv(g_iv), .aad(g_aad), .aad_len(g_aad_len), .msg(g_msg), .mask(g_mask), .msg_len(g_msg_len),
      .out_ready(1'b1), .in_ready(), .active(), .busy(g_busy), .done(g_done), .out(g_out), .tag(g_tag)
  );
  sec_gcm #(.AADB(32), .MSGB(296), .NFLIGHT(4)) u_gcm_pipe (
      .clk, .rst_n, .start(gp_start), .encrypt(g_encrypt), .enc_en(g_enc_en), .pcrc_en(g_pcrc_en), .key(g_key),
      .iv(g_iv), .aad(g_aad), .aad_len(g_aad_len), .msg(g_msg), .mask(g_mask), .msg_len(g_msg_len),
      .out_ready(gp_out_ready), .in_ready(gp_in_ready), .active(gp_active), .busy(), .done(gp_done),
      .out(gp_out), .tag(gp_tag)
  );
  /* verilator lint_on PINCONNECTEMPTY */
  sec_aes256 #(.IDW(8)) u_aes (.clk, .rst_n, .in_valid(aes_in_valid), .in_key(aes_key), .in_blk(aes_blk),
                               .in_id(aes_id), .out_valid(aes_out_valid), .out_blk(aes_out), .out_id(aes_out_id));
  sec_kdf u_kdf (.clk, .rst_n, .start(kdf_start), .master(kdf_master), .context_x(kdf_ctx), .busy(kdf_busy),
                 .done(kdf_done), .key(kdf_key));
  assign gz = sec_pkg::gf128_mul(gx, gy);
endmodule
