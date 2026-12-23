// Station receive side of one inbound UPLI channel (CS 2.5, 2.6): beats from the accelerator into
// per-port buffers, credits released for exactly those buffers.
//
// Each port has POOL_BUFS pool entries plus VC_BUFS entries per VC (0..NUM_VC-1); the buffer is one
// FIFO of that total size, since the credits already bound what can be in it. A beat is pushed into
// the FIFO of its PortID with the credit class it used; when the owner pops it (out_ready), that
// class is freed and returned through upli_credit_receiver. Ports >= NUM_PORTS release no credits;
// a beat for one of them is an error, and so is a beat without a credit. Both are dropped: storing the
// latter would return a credit that never existed.
module upli_in_chan #(
    parameter int W         = 64,     // beat payload width
    parameter int NUM_PORTS = 4,
    parameter int POOL_BUFS = 4,
    parameter int VC_BUFS   = 1,
    parameter int NUM_VC    = 4,
    parameter int CNT_W     = 8
) (
    input  logic                         clk,
    input  logic                         rst_n,
    input  logic                         credit_en,
    // beat from the accelerator
    input  logic                         beat_vld,
    input  logic [1:0]                   beat_port,
    input  logic [1:0]                   beat_vc,
    input  logic                         beat_pool,
    input  logic [W-1:0]                 beat_data,
    // per-port output to the TL
    output logic [NUM_PORTS-1:0]         out_valid,
    input  logic [NUM_PORTS-1:0]         out_ready,
    output logic [NUM_PORTS-1:0][W-1:0]  out_data,
    // credit return to the accelerator
    output logic [3:0]                   cr_vld,
    output logic [3:0]                   cr_pool,
    output logic [3:0][1:0]              cr_vc,
    output logic [3:0][1:0]              cr_num,
    output logic [3:0]                   cr_init_done,
    output logic                         err,            // sticky: bad PortID, buffer overflow, credit error
    output logic                         err_ev          // the same, in the cycle of every one
);
  localparam int BUFS  = POOL_BUFS + NUM_VC * VC_BUFS;
  localparam int DEPTH = (BUFS <= 2) ? 2 : (1 << $clog2(BUFS));

  logic [3:0]      free_vld, free_pool;
  logic [3:0][1:0] free_vc;
  logic [3:0]      rcv_err, rcv_err_ev, r_vld, r_init_done;
  logic            bad_port, ovf;
  logic [NUM_PORTS-1:0] in_rdy;

  for (genvar p = 0; p < NUM_PORTS; p++) begin : g_port
    logic [W+2:0] head;
    logic         push;
    assign push = beat_vld && beat_port == 2'(p) && !rcv_err_ev[p];
    /* verilator lint_off PINCONNECTEMPTY */
    ualink_fifo #(.W(W + 3), .DEPTH(DEPTH)) u_buf (
        .clk, .rst_n,
        .in_valid(push), .in_ready(in_rdy[p]), .in_data({beat_pool, beat_vc, beat_data}),
        .out_valid(out_valid[p]), .out_data(head), .out_valid1(), .out_data1(),
        .pop({1'b0, out_valid[p] && out_ready[p]}), .count()
    );
    /* verilator lint_on PINCONNECTEMPTY */
    assign out_data[p]  = head[W-1:0];
    assign free_vld[p]  = out_valid[p] && out_ready[p];
    assign free_pool[p] = head[W+2];
    assign free_vc[p]   = head[W+1:W];
  end
  for (genvar p = NUM_PORTS; p < 4; p++) begin : g_unused
    assign free_vld[p]  = 1'b0;
    assign free_pool[p] = 1'b0;
    assign free_vc[p]   = '0;
  end

  /* verilator lint_off PINCONNECTEMPTY */
  upli_credit_receiver #(.POOL_BUFS(POOL_BUFS), .VC_BUFS(VC_BUFS), .NUM_VC(NUM_VC), .CNT_W(CNT_W)) u_rcv (
      .clk, .rst_n, .credit_en,
      .beat_vld, .beat_port, .beat_vc, .beat_pool,
      .free_vld, .free_pool, .free_vc,
      .cr_vld(r_vld), .cr_pool, .cr_vc, .cr_num, .cr_init_done(r_init_done), .err(rcv_err), .err_ev(rcv_err_ev),
      .dbg_pend(), .dbg_grant()
  );
  /* verilator lint_on PINCONNECTEMPTY */
  for (genvar p = 0; p < 4; p++) begin : g_cr
    assign cr_vld[p]       = r_vld[p] && p < NUM_PORTS;
    assign cr_init_done[p] = r_init_done[p] && p < NUM_PORTS;
  end

  assign err_ev   = bad_port || ovf || (|rcv_err_ev);
  assign bad_port = beat_vld && int'(beat_port) >= NUM_PORTS;
  always_comb begin
    ovf = 1'b0;
    for (int p = 0; p < NUM_PORTS; p++) begin
      if (beat_vld && beat_port == 2'(p) && !rcv_err_ev[p] && !in_rdy[p]) ovf = 1'b1;
    end
  end
  always_ff @(posedge clk) begin
    if (!rst_n) err <= 1'b0;
    else if (bad_port || ovf || |rcv_err) err <= 1'b1;
  end

`ifndef SYNTHESIS
  always_ff @(posedge clk) begin
    if (rst_n) begin
      a_no_overflow : assert (!ovf);
    end
  end
`endif
endmodule
