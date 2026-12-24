// UALinkSec configuration and status of a station (sec_port per UALink port, CS 8.5.7, 8.5.8).
package sec_cfg_pkg;
  localparam int SEC_NPEER = 2;          // peer accelerators per port (UALink security resources)

  typedef struct packed {
    logic                          en;              // UALinkSec on (all ports)
    logic                          enc;             // encryption
    logic                          auth;            // authentication
    logic                          pcrc;            // PCRC (with authentication)
    logic                          inc_en;          // CS 8.6: protect collective traffic on the accelerator-switch link
    logic                          start;           // pulse: derive the initial keys
    logic                          swap;            // pulse: SW key swap
    logic [15:0]                   swap_delay;      // CS 8.5.7.4.2 swap window delay in cycles (0 = immediate)
    logic [15:0]                   swap_timeout;    // CS 8.5.7.4.2 swap completion timeout in cycles (0 = disabled)
    logic [31:0]                   threshold;       // transactions per derived key
    logic [9:0]                    acc_id;          // this accelerator's ID (normally CFG.cfg_dev_id)
    logic [SEC_NPEER-1:0][9:0]     peer_id;
    logic [SEC_NPEER-1:0][9:0]     peer_port_base;  // port p reaches the peer's port peer_port_base + p
    logic [SEC_NPEER-1:0]          peer_en;         // security resource (peer) in use
    logic [1:0][255:0]             master;          // master keys 0 / 1 (byte 0 in [255:248])
    logic [9:0]                    inc_id;          // the link's neighbour: Switch ID (switch side: Accelerator ID)
    logic [9:0]                    inc_port_base;   // port p's neighbour port is inc_port_base + p
    logic [1:0][255:0]             inc_master;      // INC master keys 0 / 1 (8.6.4), never equal to master
  } sec_cfg_t;

  typedef struct packed {
    logic [3:0]                    inc_err;         // per port: an INC KeyRoll reached an accelerator port (8.7)
    logic [3:0]                    inc_failed;      // per port: neighbour isolated, integrity failure (8.6.7)
    logic [3:0]                    swap_timeout;    // per port: sticky swap completion timeout (CS 8.5.7.4.2)
    logic [3:0]                    swap_active;     // per port: swap in progress (delay window or pending)
    logic [3:0]                    ready;           // per port: initial keys derived
    logic [3:0][SEC_NPEER-1:0]     failed;          // per port and peer: source stopped (integrity failure)
    logic [3:0][1:0]               err;             // per port: [0] unknown peer, [1] reserved tag used
    logic [3:0][15:0]              rolls;           // per port: KeyDerive flows started
    logic [3:0][15:0]              swaps;           // per port: key swaps completed
    logic [3:0][15:0]              auth_fail;       // per port: integrity failures
  } sec_stat_t;
endpackage
