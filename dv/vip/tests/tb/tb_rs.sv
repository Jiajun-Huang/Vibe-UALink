// ualink_rs alone for cocotb (dv/vip/tests/blocks/blk_rs.py): Python drives the DL side and loops each port's
// PCS output back to its input through a PCS / channel model. Blocks are flattened for cocotb.
module tb_rs
  import rs_pkg::*;
#(
    parameter int NP         = 2,
    parameter int R2V        = 3,
    parameter int AM_PERIOD  = 256,
    parameter int RAM_PERIOD = 2,
    parameter int RM_PERIOD  = 32,
    parameter int GROUP      = 2
) (
    input  logic                clk,
    input  logic                rst_n,
    input  logic                tx_dp_active,
    input  logic                tx_dp_valid,
    input  logic                tx_dp_flit_start,
    input  logic [1:0]          tx_dp_port_id,
    input  logic [511:0]        tx_dp_data,
    input  logic [2:0]          tx_dp_command,
    input  logic                tx_dp_uerr,
    output logic                tx_pd_ready,
    output logic [1:0]          tx_pd_port_id,
    output logic                tx_pd_flit_start,
    output logic                tx_pd_group_start,
    output logic                rx_pd_valid,
    output logic [1:0]          rx_pd_port_id,
    output logic                rx_pd_flit_start,
    output logic [511:0]        rx_pd_data,
    output logic                rx_pd_data_err,
    output logic [3:0]          rx_pd_link_event,
    output logic                pcs_tx_valid,
    output logic [1:0]          pcs_tx_port_id,
    output logic [527:0]        pcs_tx_blk,
    output logic                pcs_tx_flit_start,
    output logic                pcs_tx_am,
    input  logic                pcs_rx_valid,
    input  logic [1:0]          pcs_rx_port_id,
    input  logic [3:0]          pcs_rx_n,
    input  logic [527:0]        pcs_rx_blk,
    input  logic                cfg_resil,
    input  logic [NP-1:0]       cfg_pl_id,
    input  logic                cfg_ram_en,
    output logic [2*NP-1:0]     link_fault,
    output logic [2*NP-1:0]     err
);
  blk_t [7:0] tblk, rblk;
  assign pcs_tx_blk = tblk;
  assign rblk       = pcs_rx_blk;
  ualink_rs #(.NP(NP), .R2V(R2V), .AM_PERIOD(AM_PERIOD), .RAM_PERIOD(RAM_PERIOD), .RM_PERIOD(RM_PERIOD),
              .GROUP(GROUP)) u_rs (
      .clk, .rst_n,
      .tx_dp_active, .tx_dp_valid, .tx_dp_flit_start, .tx_dp_port_id, .tx_dp_data, .tx_dp_command, .tx_dp_uerr,
      .tx_pd_ready, .tx_pd_port_id, .tx_pd_flit_start, .tx_pd_group_start,
      .rx_pd_valid, .rx_pd_port_id, .rx_pd_flit_start, .rx_pd_data, .rx_pd_data_err, .rx_pd_link_event,
      .pcs_tx_valid, .pcs_tx_port_id, .pcs_tx_blk(tblk), .pcs_tx_flit_start, .pcs_tx_am,
      .pcs_rx_valid, .pcs_rx_port_id, .pcs_rx_n, .pcs_rx_blk(rblk),
      .cfg_resil, .cfg_pl_id, .cfg_ram_en, .link_fault, .err
  );
endmodule
