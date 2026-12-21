// inc_pkg::inc_alu as a combinational block for cocotb (dv/vip/tests/blocks/blk_inc_alu.py).
module tb_inc_alu
  import inc_pkg::*;
(
    input  logic [6:0]  ropdt,
    input  logic [2:0]  rm,
    input  logic [7:0]  r8,
    input  logic [1:0]  fn,
    input  logic [63:0] a,
    input  logic [63:0] x,
    output logic [63:0] y,
    output logic        legal,
    output logic [3:0]  isz,
    output logic [3:0]  osz
);
  rop_t r;
  assign r     = rop_decode(ropdt);
  assign y     = inc_alu(r, rm, r8, fn, a, x);
  assign legal = rop_legal(ropdt, rm);
  assign isz   = r.isz;
  assign osz   = r.osz;
endmodule
