// RAS error handling of an accelerator station (CS 3.1.3, 3.1.4): TL Drop Mode and the ISOLATE Write
// Response. Errors are a Link Down (a port's link leaves DL Up) and UPLI Control Errors (the station's own
// credit / TDM / PortID / overflow checks, and parity errors from upli_parity). With ctl.en either one
// puts the TL into Drop Mode for all ports (the accelerator rule, 3.1.4.3: the Originator goes to Isolation
// Mode anyway); a Link Down also queues one credited ISOLATE Write Response to the Originator on that port.
// ualink_station applies the drop gates between the UPLI blocks and the TL. Drop Mode and the log last
// until ctl.clr (firmware, after the recovery the Manageability spec describes).
module ualink_ras
  import ualink_pkg::*;
  import ras_pkg::*;
#(
    parameter int NUM_PORTS = 4
) (
    input  logic                  clk,
    input  logic                  rst_n,
    input  ras_ctl_t              ctl,
    input  logic [NUM_PORTS-1:0]  link_up,
    input  logic                  int_ctl_err,     // pulse: a station UPLI check failed
    input  logic [5:0]            drop_beats,      // beats dropped this cycle
    output logic [NUM_PORTS-1:0]  drop,
    output logic [NUM_PORTS-1:0]  iso_valid,       // ISOLATE Write Response to send on port p
    input  logic [NUM_PORTS-1:0]  iso_ready,
    output upli_wrrsp_t [NUM_PORTS-1:0] iso_wr,
    output ras_stat_t             stat
);
  localparam int NP = NUM_PORTS;
  logic [NP-1:0] up_q, down_ev, drop_q, ldown_q, iso_q, isent_q;
  logic          ctl_q, pois_q, fvld_q, ftype_q;
  logic [1:0]    fport_q;
  logic [31:0]   dcnt_q, pcnt_q;
  logic          err_now, ctl_now, held_ctl_q, poison_any;
  logic [1:0]    down_port;
  logic [5:0]    poison_inc;

  assign down_ev    = up_q & ~link_up;
  assign ctl_now    = int_ctl_err || ctl.ext_ctl_err || (ctl.data_err_as_ctl && poison_any) || held_ctl_q;
  assign poison_any = |ctl.ext_poison;
  assign poison_inc = {5'b0, ctl.ext_poison[0]} + {5'b0, ctl.ext_poison[1]};
  assign err_now    = |down_ev || ctl_now;

  always_comb begin
    down_port = '0;
    for (int p = NP - 1; p >= 0; p--) if (down_ev[p]) down_port = 2'(p);
  end

  function automatic logic [31:0] sat_add(logic [31:0] a, logic [5:0] b);
    logic [32:0] s;
    s = {1'b0, a} + 33'(b);
    return s[32] ? '1 : s[31:0];
  endfunction

  always_ff @(posedge clk) begin
    if (!rst_n || ctl.clr) begin
      drop_q  <= '0;
      ldown_q <= '0;
      iso_q   <= '0;
      isent_q <= '0;
      ctl_q   <= 1'b0;
      pois_q  <= rst_n && poison_any;           // a Data Error in the cycle of ctl.clr belongs to the new log
      fvld_q  <= 1'b0;
      ftype_q <= RAS_LINK_DOWN;
      fport_q <= '0;
      dcnt_q  <= '0;
      pcnt_q  <= rst_n ? 32'(poison_inc) : '0;
    end else begin
      ldown_q <= ldown_q | down_ev;
      ctl_q   <= ctl_q | ctl_now;
      pois_q  <= pois_q | poison_any;
      if (ctl.en && err_now) drop_q <= '1;
      iso_q   <= (iso_q & ~iso_ready) | (ctl.en ? down_ev : '0);
      isent_q <= isent_q | (iso_q & iso_ready);
      if (err_now && !fvld_q) begin
        fvld_q  <= 1'b1;
        ftype_q <= |down_ev ? RAS_LINK_DOWN : RAS_CTL_ERR;
        fport_q <= down_port;
      end
      dcnt_q <= sat_add(dcnt_q, drop_beats);
      pcnt_q <= sat_add(pcnt_q, poison_inc);
    end
  end

  // An error in the cycle of ctl.clr is a new one: it is taken in the next cycle, after the clear
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      up_q       <= '0;
      held_ctl_q <= 1'b0;
    end else begin
      if (!ctl.clr) up_q <= link_up;
      held_ctl_q <= ctl.clr && ctl_now;
    end
  end

  assign drop      = drop_q;
  assign iso_valid = iso_q & drop_q;
  for (genvar p = 0; p < NP; p++) begin : g_iso
    always_comb begin
      iso_wr[p]          = '0;
      iso_wr[p].port_id  = 2'(p);
      iso_wr[p].status   = WRRSP_STATUS_ISOLATE;
      iso_wr[p].rsp_type = RSP_TYPE_INFO_UNICAST;
      iso_wr[p].pool     = 1'b1;              // from the pool credits the Originator gave
    end
  end

  always_comb begin
    stat            = '0;
    stat.drop       = 4'(drop_q);
    stat.link_down  = 4'(ldown_q);
    stat.iso_sent   = 4'(isent_q);
    stat.ctl_err    = ctl_q;
    stat.poison     = pois_q;
    stat.first_vld  = fvld_q;
    stat.first_type = ftype_q;
    stat.first_port = fport_q;
    stat.drop_cnt   = dcnt_q;
    stat.poison_cnt = pcnt_q;
  end
endmodule
