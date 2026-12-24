# M6: Data Link and the end-to-end station (UPLI + TL + DL)

Spec references: **DL** = *UALink 200G Data Link and Physical Layers 2.0* (section numbers prefixed "DL").
**CS** = *UALink Common Specification 2.0*. Ambiguities and choices are numbered D1.. in
`docs/spec_notes/dl_notes.md`.

## 1. Scope

The goal is a complete, parameterised accelerator-side station that works end to end over a link:

```
 accelerator UPLI (TDM, credits)          accelerator UPLI
          |                                      |
   ualink_station A  ==== PL model ====  ualink_station B
   (UPLI ports, NUM_PORTS x [TL + DL])   (identical)
```

| In scope | Spec | Notes |
|---|---|---|
| 640 B DL flit, segment headers, packing rules, TL flit mapping | DL 2.3 | Exact byte map from Figure 2-4 (`spec/yaml/dl_flit.yaml`) |
| CRC-32 | DL 2.3.7, App. A | Checked against the Appendix A example |
| Link level replay: both header formats, every Rx/Tx flag and counter, replay buffer, forward-progress timeout | DL 2.6 | Rules implemented one for one, with the rule names as comments |
| DL link states DL Fault / Idle / NOP / Up | DL 2.7.1 | Single PL per DL (no resiliency) |
| DL message service: alternative sectors, message arbitration | DL 2.4.1 | |
| Basic messages: TL Rate Notification, Device ID, Port Number, Tx Ready (responder) | DL 2.4.2 | Requesters driven by register-style inputs |
| Tx pacing to the peer's TL rate, per port: `peer_rate` / 31250 TL flits per TDM slot of the port | DL 2.4.2.2, 2.5 | `dl_pack` |
| Control messages: Channel On/Offline negotiation (channel 0 = TL flits) | DL 2.4.3.2 | Channel 0 must be online before any TL flit is sent |
| DL-to-PL interface, TDM over the station's ports | DL App. B | |
| UPLI ports with TDM, credits and connection handshake on all 4 channels | CS 2.5, 2.6, 4.3 | Reuses the M3 blocks |
| Parameters: number of ports, UPLI credits, TL credits, DL sizes | | See section 4 |

| Out of scope (for now) | Why |
|---|---|
| Link resiliency, link folding, DL PwrDn, Link Width Negotiation (always NACKed), Tx Ready requester | Optional features (DL 2.8, 2.9) |
| UART messages (channel 4 stays offline; received UART messages are discarded) | Firmware channel, optional for data transfer |
| Rx rate adaptation | Single clock: UPLI clock = DL clock, so this end never asks for a lower rate |
| RS / PCS / FEC / SerDes | Replaced by a cycle-level PL model in the testbench (section 6) |
| TL error containment and recovery after link down | done: ras_notes A10, A11 |

## 2. Conventions

- A **DL flit** is 640 bytes, byte 0 first on the wire. `S<x>.B<y>` is byte y of payload sector x; the
  byte index of every sector byte, segment header and flit header byte comes from Figure 2-4 (40 rows x 16 bytes).
- **DL-PL beat** (App. B): 64 bytes, beat k = flit bytes 64k..64k+63, byte 64k in `data[511:504]`.
  Ten beats per flit.
- **TL flit to DL sectors**: TL flit bits `[32k+31:32k]` are TL sector k (the TL model convention);
  TL sector k byte y = bits `[32k+8y+7 : 32k+8y]`. TL sector k goes to DL payload sector (start + k) (DL 2.3.5).
- **Flit header**: FH0 = header bits [7:0], FH1 = [15:8], FH2 = [23:16]. **CRC**: standard reflected CRC-32
  (IEEE 802.3, zlib) over bytes 0..639 with the CRC bytes zero; stored little-endian in bytes 636..639.
  Both orders are the only ones that reproduce Appendix A (`0x4009BC57`, transmitted as `0xEA3D9002`).
- **DL message DWord** in an alternative sector: DWord bit 8y+i = byte y bit i.

## 3. RTL blocks

```
ualink_station #(NUM_PORTS, UPLI_*, TL_*, DL_*)          rtl/top
 ├─ upli_conn x2          interface O (station = Completer of the accelerator's Originator) and
 │                        interface C (station = Originator towards its Completer), CS 4.3
 ├─ upli_in_chan x4       inbound Req, OrigData (O) and RdRsp, WrRsp (C): per-port buffers sized by the
 │                        credits released (upli_credit_receiver), credit return when the TL drains them
 ├─ upli_tdm x3           TDM checks of the inbound beats (Req locks, OrigData follows; RdRsp; WrRsp)
 ├─ upli_out_req          outbound Req + OrigData: TDM phase, credits (upli_credit_sender x2); a write
 │                        leaves only with all its data buffered and credits for the whole transfer,
 │                        Req + first OrigData in one cycle, the rest contiguous (CS 2.7.8)
 ├─ upli_out_rsp          outbound RdRsp + WrRsp: multi-beat read responses as contiguous groups
 ├─ port[p] (p < NUM_PORTS)
 │   ├─ ualink_tl         M5 TL, Rx queue sizes = TL credits
 │   └─ ualink_dl                                           rtl/dl
 │       ├─ dl_pack       TL flits + DL messages -> payload sectors + segment headers (DL 2.3.4),
 │       │                one half segment per TDM slot, carry-over across segments and flits
 │       ├─ dl_llr        all LLR state and rules (2.6): Rx ingress / ack-replay / enqueuing,
 │       │                Tx source / scheduling / forward progress, replay buffer pointers
 │       ├─ dl_tx         beat stream to the PL: NOP / built flit / replay entry, header, CRC per beat,
 │       │                replay buffer storage
 │       ├─ dl_rx         beat assembly, CRC check, data_err / link events, event queue to dl_llr
 │       ├─ dl_unpack     accepted payload flits -> TL flits (+ M0/M1) and DL messages, rule checks
 │       ├─ dl_msg        message service: channel 0 negotiation, basic-message requests/responses
 │       └─ dl_link       DL Fault / Idle / NOP / Up
 └─ DL-PL TDM (in the top) tx_pd_port_id selects the DL that pops a beat; tx_dp_* come R2V cycles later
                          with tx_dp_port_id = tx_pd_port_id delayed by R2V; rx_pd_port_id selects the DL
```

Throughput target: each DL builds one flit in 10 cycles (one half segment per cycle), the PL rate of an
x4 port. With fewer lanes per port the PL slot rate drops to 1/NUM_PORTS and the DL keeps up trivially.

## 4. Parameters

| Parameter | Meaning |
|---|---|
| `NUM_PORTS` | 1, 2 or 4: station bifurcation x4 / x2 / x1 (CS 2.5). Sets the UPLI and DL-PL TDM length |
| `UPLI_<CH>_POOL`, `UPLI_<CH>_VC`, `UPLI_NUM_VC` | Station receive buffers per port for each inbound UPLI channel (Req, OrigData, RdRsp, WrRsp): pool credits and per-VC credits it releases, the same on every port |
| `UPLI_<CH>_BUFS` | The same buffers as a [port][class] table, when ports or VCs differ; replaces `_POOL` / `_VC` (`docs/design/upli_credit.md`) |
| `TL_REQ_Q`, `TL_RSP_Q`, `TL_REQ_DATA`, `TL_RSP_DATA` | TL Rx buffers per port = TL credits advertised to the peer (CS 5.8) |
| `DL_REPLAY` | Tx replay buffer depth in DL flits (< 255, DL 2.6.6.5); should cover the RTT |
| `DL_R2V` | DL-PL ready-to-valid delay in cycles (App. B.3) |
| `DL_GROUP` | Flits per FEC code-word group (1, 2 or 4) |
| `DL_ACK_TIMEOUT`, `DL_REPLAY_LIMIT`, `DL_FAULT_DELAY` | Tx_ack_time_out, Rx_replay_limit, DL Up fault delay (defaults scaled down for simulation) |

## 5. Link bring-up sequence

1. Reset: DL Fault. When the PL reports no fault: DL Idle. The PL sends Idle control flits.
2. Firmware sets `dl_enable` (one transition per write, DL 2.7.1.2): DL NOP, NOP flits only.
3. Ten NOP flits sent and two consecutive good DL flits received: DL Up.
4. `dl_msg` requests Channel 0 online; the peer Acks; a confirming Ack completes it (DL 2.4.3.1).
5. Channel 0 online: the DL accepts TL flits. The TL sends its initial FC fields and
   Initial Credit Release Complete (CS 5.8) and traffic starts.

## 6. Verification

Results (M6): Python model 27 tests; `blocks/blk_dl_pair.py` 5 tests x 12 seeds; `station_tests` 2 tests x
NUM_PORTS 1/2/4 x 4 seeds; full `make regress` green. Problems the tests found and their fixes are in
section 7.

| Level | What | Checked against |
|---|---|---|
| Python model (`dv/model/ualink/dl`) | Byte map, CRC, packer and unpacker, flit rule checker, LLR Tx/Rx rule engines, messages | Spec examples: App. A CRC, Figures 2-6..2-8 mappings, Table 2-1 sector counts, Figure 2-19 ranges; random lossy-link runs reach lossless in-order delivery |
| `ualink_dl` (`blocks/blk_dl_pair.py`) | Two DLs through the PL model, with CRC corruption, FEC fails, dropped flits, local faults | Every Tx flit decoded and rule-checked by the Python model; TL flit streams delivered exactly once and in order |
| `ualink_station` (`station_tests.py`) | Two stations, accelerator UPLI agents with credits and TDM, random reads/writes on all ports | End-to-end data, tags and ordering; every UPLI and TL credit returned at the end; runs for NUM_PORTS = 1, 2, 4 |

| Test | Stimulus | Checked |
|---|---|---|
| `CleanLinkTest` | Two DLs, error-free PL | Bring-up, channel 0 negotiation, basic messages both ways, 500 TL flits each way exactly once in order |
| `LossyLinkTest` | 5 % CRC errors, 3 % FEC failures, 3 % lost flits, groups of 2 | Same, through replays |
| `BurstErrorsTest` | 30 % CRC errors, 10 % lost flits, groups of 1 | Rx_ambiguous, repeated replay requests, replay limit; still exact delivery |
| `ShortLocalFaultTest` | Local faults shorter than the DL Up fault delay, on each side | Link stays up (Remote Fault / Idle handling, D11), replay recovers |
| `LinkDownAndUpTest` | Long local fault | DL Fault -> Idle -> NOP -> Up with firmware enables, traffic resumes |
| `StationCleanTest` / `.lossy` | Two stations, NUM_PORTS 1/2/4, random reads / writes (1-4 beats) on every port both ways, small UPLI and TL credits, lossy links | Read data against reference memories, headers and data unchanged, every DL flit rule-checked, every UPLI credit back with its owner at the end, no error flags |

## 7. Problems found during M6

| Where | Problem | Fix |
|---|---|---|
| `upli_credit_receiver` (M3) | The round-robin index was 3 bits: `rr_q + k` wrapped at 8, so with `rr_q = 4` VC 3 was never selected; a VC 3 credit pending alone was never returned (credit leak, eventually a deadlock). The M3 proof covered only safety. | 4-bit index; new assertion `a_pending_picked` (any pending credit is selected), proven by k-induction |
| DL, local fault | A local fault drops flits silently; after 8+ lost payload flits a 3-bit sequence number aliases and wrong data would be enqueued | Each flit time of local fault counts as a bad flit (dl_notes D15) |
| DL, link state | After a short local fault the partner's Idle answers to Remote Fault took the link down | The "10 us since local fault" condition of DL Up -> Idle is implemented (D11) |
| DL, LLR | An Ack during a replay skips acknowledged flits; the jump was not visible in command headers | Explicit header after the skip (D14); first-replay header payload bit fixed (D13) |
| DL, Tx | A flush in the middle of a flit aborted it | A flit in progress is always finished (the PL stops only at flit boundaries) |
| DL, channel 0 | A request received in DL NOP was Acked and then a second, redundant request sent on DL Up | No own request when the peer's is already being answered |
