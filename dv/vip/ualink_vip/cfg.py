"""Agent configuration objects (one per interface instance, passed through ConfigDB under the key "cfg")."""
from __future__ import annotations

from dataclasses import dataclass, field

ORIGINATOR = "originator"
COMPLETER = "completer"


@dataclass
class UpliCfg:
    """One UPLI interface (one Originator <-> Completer connection, CS 2.1).

    Signals are found as <prefix>_<name> on the toplevel, the names the ualink_station ports use:
      Originator drives  orig_clk_req orig_clk_ack req_vld req orig_vld orig rd_cr wr_cr
      Completer drives   comp_clk_req comp_clk_ack rd_vld rd wr_vld wr req_cr orig_cr
    Payloads are the packed upli_*_t structs of ualink_pkg; credit buses are upli_credit_t.
    """

    prefix: str
    role: str = ORIGINATOR            # the side this agent plays when active
    active: bool = True               # False: monitor only
    num_ports: int = 4                # UPLI ports time-multiplexed on the interface (TDM, CS 2.5)
    num_vc: int = 4
    my_id: int = 0                    # Physical Accelerator ID of the side this agent plays
    # receive buffers this side releases as credits, per channel: (pool credits, credits per VC), where credits per
    # VC is one count or four; a list has one such entry per port
    rx_bufs: dict = field(default_factory=lambda: {"req": (4, 1), "orig": (8, 1), "rd": (8, 1), "wr": (4, 1)})
    exp_bufs: dict = field(default_factory=dict)      # the same for the channels the peer (DUT) receives, checked
                                                      # against its initial release (UPLI-CR-5); absent: not checked
    init_hold: int = 4                # cycles of CreditInitDone the driver waits before using credits (> 1)
    credit_delay: tuple = (0, 6)      # random delay (cycles) before a freed buffer's credit is returned
    gap: float = 0.2                  # chance of leaving an available beat slot idle
    seed: int = 1
    parity: bool = False              # drive / check the parity signals <prefix>_*_par (CS 3.1.1)
    auth: bool = False                # UALinkSec authentication active (ReqAuthTag may be non-zero)
    # Originator behaviour
    isolation: bool = True            # Isolation Mode on ISOLATE / watchdog (CS 3.1.3)
    watchdog: int | None = None       # cycles a request may wait before the Originator isolates
    # Completer behaviour
    rsp_latency: tuple = (0, 0)       # cycles from a complete request to its response being ready
    rsp_in_order: bool = True         # False: any ready response may go first (out of order per port)
    rsp_err: float = 0.0              # chance of an error status (the request then has no effect)
    rd_data_err: float = 0.0          # chance of a RdRsp beat with DataError
    rd_single_beat: float = 0.0       # chance of answering a read in single-beat mode (CS 2.7.8)
    isolate_at: int | None = None     # cycle at which the Completer sends an ISOLATE Write Response
    atomic_double: tuple = (2,)       # OpTypes the VIP Completer treats as double-operand (CAS)
    # monitor
    checks: bool = True
    chk_init_hold: int = 2            # minimum CreditInitDone cycles before a beat the monitor accepts
    coverage: bool | None = None      # None: the env collects on the first agent of each interface
    region_port: bool = True          # check UPLI-PORT-1 (one port per 256 B region)
    isolate_ok: bool = True           # ISOLATE responses legal here (TL -> accelerator Originator)
    iso_latency: int = 16             # cycles the Originator may still issue requests after ISOLATE
    rsp_timeout: int | None = None    # UPLI-TO-1: cycles a request may wait for its response
    end_checks: bool = True           # UPLI-CR-4 at the end of the test
    cr4_skip: tuple = ()              # channels ("req", "orig", "rd", "wr") left out of UPLI-CR-4
    check_route: bool = True          # UPLI-ROUTE-1 on a Completer: requests name my_id
    member_of: tuple = ()             # Completer: GroupIDs it is a member of (collective replicas name them)
    group_ids: tuple = ()             # Originator: GroupIDs (requests to them are collectives: no scoreboard)
    no_rsp_ids: tuple = ()            # Originator: IDs nobody answers (a switch drops them): no response due
    sb_skip_cmds: tuple = ()          # ReqCmds the scoreboard leaves to another checker (e.g. Block accesses)
    # scoreboard (the first cfg of an interface)
    rsp_errors_ok: bool = True        # False: an error status is SB-RSP-1 (unless the Originator isolated)
    poison_ok: bool = True            # False: a DataError response is SB-RSP-1
    clk: str = "clk"
    rst_n: str = "rst_n"

    def __post_init__(self):
        assert self.role in (ORIGINATOR, COMPLETER), self.role
        assert self.num_ports in (1, 2, 4), self.num_ports
        assert self.init_hold >= 2 and self.chk_init_hold >= 2
