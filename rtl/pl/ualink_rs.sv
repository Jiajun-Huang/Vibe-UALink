// UALink Reconciliation Sublayer, NP ports (DL/PL spec 3.2; docs/design/rs.md).
//
// DL side: the App. B DL-PL interface, TDM over the ports: port p owns the cycles with
// tx_pd_port_id = rx_pd_port_id = p (a free-running counter). PCS side, per port and TDM the same way:
// one word of 8 64B/66B blocks per slot towards the PCS (pcs_tx_*, R13) and up to 8 blocks per word from
// it, tagged with their port (pcs_rx_*).
// With cfg_resil (Link Resiliency) and 4 ports the TDM calendar is 0, 2, 1, 3 (App. B.1), and the port with
// cfg_pl_id = 1 (PL B) starts its codewords half a codeword after PL A (3.8.1, rs_tx).
module ualink_rs
  import rs_pkg::*;
#(
    parameter int NP         = 1,       // 1, 2 or 4
    parameter int R2V        = 3,       // the DL's tx_pd_ready -> tx_dp_valid delay
    parameter int AM_PERIOD  = 4096,
    parameter int RAM_PERIOD = 32,
    parameter int RM_PERIOD  = 1024,
    parameter int GROUP      = 4
) (
    input  logic              clk,
    input  logic              rst_n,
    // ---------------- DL-PL interface (App. B)
    input  logic              tx_dp_active,
    input  logic              tx_dp_valid,
    input  logic              tx_dp_flit_start,
    input  logic [1:0]        tx_dp_port_id,
    input  logic [511:0]      tx_dp_data,
    input  logic [2:0]        tx_dp_command,
    input  logic              tx_dp_uerr,
    output logic              tx_pd_ready,
    output logic [1:0]        tx_pd_port_id,
    output logic              tx_pd_flit_start,
    output logic              tx_pd_group_start,
    output logic              rx_pd_valid,
    output logic [1:0]        rx_pd_port_id,
    output logic              rx_pd_flit_start,
    output logic [511:0]      rx_pd_data,
    output logic              rx_pd_data_err,
    output logic [3:0]        rx_pd_link_event,
    // ---------------- RS-PCS
    output logic              pcs_tx_valid,
    output logic [1:0]        pcs_tx_port_id,
    output blk_t [7:0]        pcs_tx_blk,
    output logic              pcs_tx_flit_start,
    output logic              pcs_tx_am,
    input  logic              pcs_rx_valid,
    input  logic [1:0]        pcs_rx_port_id,
    input  logic [3:0]        pcs_rx_n,
    input  blk_t [7:0]        pcs_rx_blk,
    // ---------------- management
    input  logic              cfg_resil,
    input  logic [NP-1:0]     cfg_pl_id,
    input  logic              cfg_ram_en,
    output logic [NP-1:0][1:0] link_fault,
    output logic [NP-1:0][1:0] err          // sticky: [0] transmit, [1] receive
);
  if (NP != 1 && NP != 2 && NP != 4) begin : g_bad_np
    $error("ualink_rs: NP must be 1, 2 or 4");
  end

  logic [1:0] c_q, pid;
  always_ff @(posedge clk) begin
    if (!rst_n) c_q <= '0;
    else c_q <= (int'(c_q) == NP - 1) ? 2'd0 : c_q + 2'd1;
  end
  assign pid = (cfg_resil && NP == 4) ? {c_q[0], c_q[1]} : c_q;

  logic [NP-1:0]             t_ready, t_fs, t_gs, t_pv, t_pfs, t_pam;
  blk_t [NP-1:0][7:0]        t_blk;
  logic [NP-1:0]             r_valid, r_fs, r_derr, r_idle;
  logic [NP-1:0][511:0]      r_data;
  logic [NP-1:0][3:0]        r_ev;

  for (genvar p = 0; p < NP; p++) begin : g_port
    logic slot;
    assign slot = pid == 2'(p);
    rs_tx #(.NP(NP), .R2V(R2V), .AM_PERIOD(AM_PERIOD), .RAM_PERIOD(RAM_PERIOD), .RM_PERIOD(RM_PERIOD),
            .GROUP(GROUP)) u_tx (
        .clk, .rst_n, .slot,
        .dp_slot(tx_dp_port_id == 2'(p)), .dp_active(tx_dp_active), .dp_valid(tx_dp_valid),
        .dp_flit_start(tx_dp_flit_start), .dp_data(tx_dp_data), .dp_command(tx_dp_command), .dp_uerr(tx_dp_uerr),
        .pd_ready(t_ready[p]), .pd_flit_start(t_fs[p]), .pd_group_start(t_gs[p]),
        .link_fault(link_fault[p]), .idle_rx(r_idle[p]),
        .cfg_resil, .cfg_pl_id(cfg_pl_id[p]), .cfg_ram_en,
        .pcs_valid(t_pv[p]), .pcs_blk(t_blk[p]), .pcs_flit_start(t_pfs[p]), .pcs_am(t_pam[p]), .err(err[p][0])
    );
    rs_rx u_rx (
        .clk, .rst_n, .in_valid(pcs_rx_valid && pcs_rx_port_id == 2'(p)), .in_n(pcs_rx_n), .in_blk(pcs_rx_blk),
        .cfg_resil, .slot,
        .pd_valid(r_valid[p]), .pd_flit_start(r_fs[p]), .pd_data(r_data[p]), .pd_data_err(r_derr[p]),
        .pd_link_event(r_ev[p]), .link_fault(link_fault[p]), .idle_rx(r_idle[p]), .err(err[p][1])
    );
  end

  always_comb begin
    tx_pd_ready       = 1'b0;
    tx_pd_flit_start  = 1'b0;
    tx_pd_group_start = 1'b0;
    pcs_tx_valid      = 1'b0;
    pcs_tx_blk        = '0;
    pcs_tx_flit_start = 1'b0;
    pcs_tx_am         = 1'b0;
    rx_pd_valid       = 1'b0;
    rx_pd_flit_start  = 1'b0;
    rx_pd_data        = '0;
    rx_pd_data_err    = 1'b0;
    rx_pd_link_event  = EV_NOP;
    for (int p = 0; p < NP; p++) begin
      if (pid == 2'(p)) begin
        tx_pd_ready       = t_ready[p];
        tx_pd_flit_start  = t_fs[p];
        tx_pd_group_start = t_gs[p];
        pcs_tx_valid      = t_pv[p];
        pcs_tx_blk        = t_blk[p];
        pcs_tx_flit_start = t_pfs[p];
        pcs_tx_am         = t_pam[p];
        rx_pd_valid       = r_valid[p];
        rx_pd_flit_start  = r_fs[p];
        rx_pd_data        = r_data[p];
        rx_pd_data_err    = r_derr[p];
        rx_pd_link_event  = r_ev[p];
      end
    end
  end
  assign tx_pd_port_id  = pid;
  assign rx_pd_port_id  = pid;
  assign pcs_tx_port_id = pid;
endmodule
