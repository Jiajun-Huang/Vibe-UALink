// RAS (CS 3.1) control and status of an accelerator station (ualink_ras). Port fields are 4 wide whatever
// NUM_PORTS is; unused ports read 0.
// definitions-only package: not every constant is referenced
/* verilator lint_off UNUSEDPARAM */
package ras_pkg;
  // control, from configuration (ualink_csr) and the UPLI parity checker (upli_parity)
  typedef struct packed {
    logic       en;              // enter TL Drop Mode on errors (else errors are only logged)
    logic       clr;             // pulse: leave Drop Mode, clear the log (firmware recovery, after the cleanup)
    logic       data_err_as_ctl; // CS 3.1.4.1: escalate UPLI Data Errors to Control Errors (Drop Mode)
    logic       ext_ctl_err;     // pulse: UPLI Control Error found at the interface (parity)
    logic [1:0] ext_poison;      // per-channel pulses: [0] OrigData data/BE error, [1] RdRsp data error
  } ras_ctl_t;

  localparam logic RAS_LINK_DOWN = 1'b0;   // first error types
  localparam logic RAS_CTL_ERR   = 1'b1;

  typedef struct packed {
    logic [3:0]  drop;        // TL Drop Mode per port
    logic [3:0]  link_down;   // sticky: Link Down error per port
    logic [3:0]  iso_sent;    // sticky: ISOLATE Write Response delivered to the Originator per port
    logic        ctl_err;     // sticky: UPLI Control Error (parity, credit, TDM, PortID, overflow)
    logic        poison;      // sticky: UPLI Data Error (beat poisoned and forwarded)
    logic        first_vld;   // first error record
    logic        first_type;  // RAS_LINK_DOWN / RAS_CTL_ERR
    logic [1:0]  first_port;  // the port of a first Link Down
    logic [31:0] drop_cnt;    // beats dropped in Drop Mode (saturating)
    logic [31:0] poison_cnt;  // beats poisoned (saturating)
  } ras_stat_t;
endpackage
/* verilator lint_on UNUSEDPARAM */
