# Switch (M7)

UALink switch per CS chapter 9, built from the same blocks as the accelerator station.

## 1. Structure

```
ualink_switch #(NUM_STATIONS, NUM_PORTS, RT_ENTRIES, TL_*, DL_*)       rtl/switch
 ├─ g_st[s].u_stack   ualink_stack (rtl/top): NUM_PORTS x (TL + DL) and the DL-PL TDM of one station;
 │                    the accelerator station uses the same block behind its UPLI
 ├─ g_in[g]           per port g = s * NUM_PORTS + p
 │   ├─ u_rt          sw_route_table: Route Table of port g (9.7, 9.7.1)
 │   └─ ingress       request packets: header from the TL's Req queue, then num_beats + 1 data beats from
 │                    its OrigData queue for data commands; RdRsp beats and WrRsps route one by one
 ├─ u_xq, u_xr, u_xw  sw_xbar: request, read-response and write-response crossbars
 ├─ g_sec[g]          with SEC = 1: sec_port (IS_SWITCH = 1) between the TL and the core of every port
 └─ g_eg[g]           egress: PortID = port number of g; header -> TL Req queue, beats -> OrigData queue
```

The switch core talks to each port's TL through valid/ready channels, the "suitable vendor-defined
interface" of 9.1. The UPLI behaviours it must keep are kept: a write's data beats follow its request
contiguously on the egress, the beats of a multi-beat read response stay contiguous, and PortID is regenerated
per port (2.4). A single-beat-mode beat (NumBeats = 0, 2.7.8) is a packet of its own.

## 2. Requirements and how they are met

| Spec | Requirement | Implementation |
|---|---|---|
| 9.1 | Full TL + DL per port; route each Request / Response independently by Destination Accelerator ID | `ualink_stack` per station; each request packet, RdRsp beat and WrRsp looks up its ingress port's Route Table |
| 9.2 | Station bifurcation x4 / x2 / x1 | `NUM_PORTS` = 1 / 2 / 4 (one setting for all stations, as 2.4 requires in a Pod) |
| 9.3 | Lossless; LLR per link; flow control never drops | DL replay per link; TL credits per link; the core only back-pressures |
| 9.4 | Requests never block Responses; ingress / egress independent | Three crossbars with separate queues: requests, read responses, write responses |
| 9.4 | Pair independence (should, blocking allowed within a station's ports) | An ingress waits only while its head packet's egress is busy; a TL receive queue is one FIFO per link (TL credits are per link, not per destination), so a congested destination can hold that link's later packets. Logged as a known limit; virtual output queues would reduce it |
| 9.5 | Starvation-free arbitration | Round robin per egress over the ingresses that want it, per packet |
| 9.6 | Strict ordering per port pair (mandatory) | Items of one ingress leave in order and an egress takes a whole packet at a time |
| 9.7 | Route Table per port: allow / deny, egress station + port; deny after reset; IDs beyond the table denied; denied items dropped silently and logged | `sw_route_table` (`RT_ENTRIES` >= ports); entries naming a missing station / port also deny; `drop_req_cnt`, `drop_rsp_cnt`, `drop_last_id` per port. A denied write's data beats are dropped with it |
| 9.7.2 | Every egress reachable from every ingress, U-turn included | Full crossbars |
| 9.8 | Configuration | Route Table write port; DL device ID |

Collectives: [inc.md](inc.md). INC security (8.6, `SEC` = 1): collective traffic is decrypted at the ingress
port and encrypted again at the egress port, unicast traffic passes still encrypted; see [sec.md](sec.md).
Not implemented: Drop Mode for UPLI Control Errors (3.1.3; a Link Down is handled per port, ras_notes A11), non-strict
ordering (optional).

## 3. Verification

`dv/vip/tests/switch_tests.py` (`ualink_vip.sys.switch`) on `tb_switch_sys`: four `ualink_station` accelerators with UPLI agents and one
switch of four stations, NUM_PORTS = 1 / 2 / 4. Accelerator a (ID 7 / 1 / 12 / 4) is linked port by port to
switch station 2 / 0 / 3 / 1; every port's Route Table is programmed for its port plane (one entry written
wrong first, then rewritten).

| Test | Stimulus | Checked |
|---|---|---|
| `clean` | All-to-all random reads / writes (1-4 beats) from every accelerator port, U-turn included, ~10 % to IDs with no entry or beyond the table | Read data against reference memories; request headers and data unchanged; responses reach the right originator; drops equal the requests with no route, no response dropped; every DL flit rule-checked; all UPLI credits home; no error flag; no link down |
| `hotspot` | Every accelerator sends only to one accelerator | Same; arbitration, packet locking and TL back-pressure through the switch |
| `lossy` | `clean` with CRC errors, FEC failures and lost flits on all links | Same |
| `inc_sec`, `bc_sec` | Collective Primitives / Block Collectives with UALinkSec on, next to protected and clear unicast | See `docs/design/sec.md` |
| `inc`, `inc_lossy` | Collective Primitives mixed with ordinary traffic (IDs 3 / 0 / 2 / 1, Group Tables on every port) | See `docs/design/inc.md` |

Each originator uses address regions of its own in every destination memory, so its reference model of each
destination memory is exact while all accelerators write concurrently.
