# vibe_ualink implementation plan

References: UALink Common Specification Rev 2.0 ("the spec"; section numbers below refer to it) and
UALink 200G Data Link and Physical Layers 2.0 ("DL spec", sections prefixed "DL").

## 1. Scope

The Common Spec covers the **Protocol Layer (UPLI) and the Transaction Layer (TL)**, plus the RAS, collective, security and switch requirements built on them.
The DL (640 B DL flit, CRC, link level replay, DL messages) is in the separate DL spec and is implemented in M6.
The PHY (RS/PCS/FEC, based on IEEE 802.3dj) is replaced by a cycle-level PL model in the testbench, behind the
DL-to-PL interface of DL Appendix B.

| Priority | Block | Spec sections | Notes |
|---|---|---|---|
| P0 | UPLI interface + credit flow control | 2.1–2.7, 4 | 4 channels (Req / OrigData / RdRsp / WrRsp), credit return, reset and connection handshake |
| P0 | TL Tx packing / Rx unpacking | 5.1–5.4, 5.7, 5.9 | Control/Data/Message half-flits, mandatory NOP, swap rule, field layouts |
| P0 | DL: flit packing, CRC, link level replay, link states, DL messages | DL 2.1–2.7, App. A/B | No resiliency, folding or UART yet |
| P1 | TL flow-control fields & catch buffer | 5.7–5.8, 5.10 | Pool/VC credits, backoff |
| P1 | TL compression + address-cache sync | 5.5–5.6 | CLOAD/CWAY, Tx/Rx address caches |
| P1 | Switch core | 2.4, 9 | Routing table, stations/ports, bifurcation, non-blocking, lossless |
| P2 | RAS | 3 | End-to-end data protection, poison, drop/isolate modes, timeouts |
| P2 | Security | 8 | AES-GCM authentication/encryption, AuthTags half-flit, KDF, key rotation |
| P3 | In-Network Collectives | 6 | Broadcast/Reduce/All-Reduce, block collectives |
| — | Manageability | 7 | Mostly a software/register model; no RTL for now |

## 2. Languages

| Purpose | Choice | Reason |
|---|---|---|
| RTL | **SystemVerilog-2017, synthesizable subset** | Industry delivery standard, supported by Synopsys and open-source tools. Packages and structs describe flit fields. |
| Field definitions | **YAML as the single source of truth → code generation** | The spec has many signal and bit-field tables (Table 2-x, 5.9). Writing them once in YAML and generating the SV package, Python codecs and docs avoids three hand-copied versions drifting apart. |
| Reference model | **Python 3** | Bit-exact flit packing/unpacking and a transaction-level UPLI model, used directly by the VIP's scoreboards and checkers. |
| Testbench | **pyuvm VIP (`dv/vip`) on cocotb 2.x + pytest**, plus formal (SymbiYosys) | Free. UVM-structured, constrained-random tests and coverage in Python; the same tests run on Verilator now and VCS later. Verification is the VIP and formal only. |
| Assertions | **SVA** (`dv/sva`) | Protocol checkers (no credit overrun, unique tags, NOP/swap rules), shared by simulation and formal. |
| Build | Makefile + `.f` filelists | One filelist for open-source and commercial flows. |

Considered but not chosen: Chisel/SpinalHDL (generated code is hard to hand over for review, and unfamiliar to Synopsys-background teams); pure UVM (Verilator's UVM support is still limited, so the free flow wouldn't run smoothly; a UVM environment can be added once VCS is available).

## 3. Toolchain (all free)

| Step | Open-source tool (primary) | Synopsys equivalent (optional, with a license) |
|---|---|---|
| Simulation | **Verilator 5.x** (multithreaded, FST waveforms) | VCS |
| Test framework | **pyuvm** on cocotb + pytest + cocotb-coverage | VCS + UVM / Synopsys UALink VIP |
| Waveforms | **Surfer** (new, fast) / GTKWave | Verdi |
| Lint / format | **Verible** (lint + format) + Verilator `--lint-only` | VC SpyGlass Lint |
| CDC | Mostly a single clock domain by design; async FIFOs use proven structures + review | VC SpyGlass CDC |
| Formal | **SymbiYosys** (Yosys + Bitwuzla/Boolector) | VC Formal |
| Synthesis estimates | **Yosys** (rough area/timing) | Design Compiler / Fusion Compiler |
| Environment | **OSS CAD Suite** (YosysHQ's all-in-one binaries: Verilator/Yosys/SBY/iverilog/GTKWave) + Python venv, all installed inside the repo | — |
| CI | GitHub Actions (optional) | — |

Runtime environment: **WSL Ubuntu 24.04**. A Linux server can use the same install script, `spec/scripts/setup_oss_tools.sh`, for an identical setup. See `docs/ENV_SETUP.md`.

## 4. Architecture (RTL hierarchy)

```
ualink_station                accelerator-side UALink station, NUM_PORTS = 1/2/4 (M6)
 ├─ upli_conn x2, upli_in_chan x4, upli_out_req, upli_out_rsp
 │                            4 UPLI channels each way: TDM, credits, handshake (M3 blocks, M6)
 └─ port[p]
     ├─ ualink_tl             one TL: tl_tx + tl_rx, credit paths wired (M5)
     │   ├─ tl_tx             packer (Tx address cache, compression, TL credits, FC fields,
     │   │                    init message) + data HF path, one flit per cycle (M4, M5)
     │   └─ tl_rx             one flit per cycle: role tracking, all fields, Rx address cache,
     │                        multi-write header queues (= catch buffers), data walker,
     │                        credit returns (M4, M5)
     └─ ualink_dl             640 B DL flits, CRC, link level replay, link states, messages (M6):
                              dl_pack, dl_llr, dl_tx, dl_rx, dl_unpack, dl_msg, dl_link
 (DL-PL TDM in the top)       DL-to-PL interface of DL Appendix B, TDM over the ports (M6)
 (ualink_station: ualink_ras) TL Drop Mode gates and ISOLATE responses (M13)
 (ualink_dl: dl_resil)        Link Resiliency, Link Folding, PwrDn, containment (M11)
ualink_station_rs             full node down to the RS-PCS interface (M10): ualink_station + ualink_rs
 └─ ualink_rs                 Reconciliation Sublayer, NP ports: rs_tx (codeword scheduler: DL / Idle /
                              Fault / PwrDn flits, AMs, RAMs, rate matching), rs_rx (framing, link events,
                              link fault state machine); 64B/66B words of 8 blocks to / from the PCS
ualink_station_phy            full node down to the PMA (M12): ualink_station_rs + ualink_pcs
 └─ ualink_pcs                pcs_tx_lane / pcs_rx_lane: scrambler, 256b/257b, AMs, RS(544,514) FEC
 (ualink_station: sec_port)   UALinkSec per port, SEC = 1 (M14): sec_gcm x 2, sec_kdf, TL AUTH = 1
ualink_accel                  the station with management (M13): ualink_station_phy + upli_parity +
                              ualink_csr (APB3 register space, interrupt; SEC_* registers)
ualink_switch                 NUM_STATIONS x NUM_PORTS switch (M7): one ualink_stack per station
 ├─ ualink_stack              the station's link side, shared with ualink_station: TL + DL per port, DL-PL TDM
 ├─ sw_route_table x N        per-port Route Table (9.7), 4th / 5th lookups for INC / Block members
 ├─ sw_xbar x 3               request / read-response / write-response crossbars, N+2 ports
 ├─ sw_inc                    Primitives INC engine (M8): Group Tables, replication, response and
 │                            data reduction (inc_pkg: every ReduceOp / DataType and RoundMode)
 └─ sw_bc                     Block Collectives engine (M9): Submission Queues, Control Block Queues,
                              BlockRead / reduce / BlockWriteFull per 256-byte block, status buffers
```

## 5. Verification strategy

1. **Python reference model first**: the example tables in spec 5.2/5.4 (Tables 5-5 to 5-22) become unit tests. RTL work starts once the model passes all of them.
2. **RTL vs model, flit by flit**: cocotb drives UPLI, captures the Tx flits and compares them bit by bit with the model.
3. **Loopback tests**: Acc TL → dl_stub → Switch/Acc TL, checking read/write data, tags and the ordering rules (2.7.9) end to end.
4. **SVA protocol checkers** run in every simulation; SymbiYosys proves the credit counters and packing rules.
5. **Functional coverage**: command type × size × compressed/uncompressed × flit position (lower/upper/swap).
6. **Verification IP** (`dv/vip`, pyuvm): DUT-independent agents with spec-traced protocol checks, a memory-consistency scoreboard and coverage, self-tested VIP against VIP with the SVA bound in. Starts with UPLI; TL flit, DL and switch-port agents follow. See `dv/vip/README.md`.

## 6. Milestones

| Milestone | Content | Done when |
|---|---|---|
| M0 | Repo, layout, environment scripts, plan | ✅ |
| M1 | Spec extraction: UPLI signal tables and TL field layouts in YAML + generator | ✅ SV package / Python codecs agree bit for bit in a cocotb cross-check |
| M2 | Python TL reference model | ✅ Replays spec Tables 5-5..5-25 (5.2, 5.3, 5.4, 5.6, 5.7) plus randomized packer -> Rx round trips |
| M3 | UPLI connection, TDM and credit flow-control RTL + SVA | ✅ Random single-channel cocotb tests against a Python credit model (3 configs). k-induction proofs (SymbiYosys) of no buffer overflow and credit conservation, of the connection handshake (`upli_conn.sby`) and of the TDM phase tracker against a reference (`upli_tdm.sby`). See `docs/design/upli_credit.md` |
| M4 | TL Tx/Rx (uncompressed, no authentication) | ✅ `tl_tx` matches the model flit for flit (bits and M0/M1); `tl_rx` matches the model decoder on streams from the general M2 packer (FC fields, messages, poison), plus 8 error checks; Acc↔Acc loopback with 300 random reads/writes each way, data checked end to end. One half-flit per cycle (line rate came in M5). See `docs/design/tl_txrx.md` |
| M5 | TL flow-control fields, catch buffer, compression and address caches | ✅ `tl_tx` matches the M5 packer flit for flit (compression, cache loads/evictions, credits, FC fields, init message); `tl_rx` matches the model decoder in a closed credit loop, plus 10 error checks; `ualink_tl` loopback with 4-entry Rx buffers; Tables 5-18/5-20/5-22 streams reach 0.954-0.956 efficiency (table 0.952) at 1.000 flit/cycle. See `docs/design/tl_m5.md` |
| M6 | DL (DL spec ch. 2) + parameterised end-to-end station: UPLI ports (TDM, credits, handshake) + TL + DL per port | ✅ Two stations over a PL model, NUM_PORTS = 1/2/4: random UPLI reads/writes delivered end to end with CRC errors, FEC fails and dropped flits recovered by link level replay; DL flits rule-checked by the model; all credits returned. DL pair tests add burst errors, local faults and link down / up. See `docs/design/dl_station.md` |
| M7 | Switch (CS ch. 9): per-port TL + DL, Route Tables, non-blocking request / response crossbars | ✅ 4 accelerators + 1 switch, NUM_PORTS = 1/2/4: all-to-all random traffic incl. U-turn, hot spot, lossy links; no loss, no deadlock, denied IDs dropped and counted, all credits home. See `docs/design/switch.md` |
| M8 | INC Collective Primitives (CS 6.2): Group Table, ReadReduce / WriteMulticast / WriteFullMulticast / AtomicNRMulticast replication, response and data reduction for every ReduceOp / DataType (Table 2-5) and rounding mode | ✅ Python model (bit-exact with numpy); reduction ALU bit-exact with the model for every ReduceOp / DataType × RoundMode; engine in the switch (`sw_inc`): Collectives mixed with ordinary traffic at NUM_PORTS = 1/2/4, clean and lossy links, reduced data / status / data errors against the model, refusals answered TARGET ABORT. See `docs/design/inc.md` |
| M10 | Reconciliation Sublayer (DL/PL 3.2, 3.3.5, 3.3.7, 3.8, App. B): DL flits <-> 64B/66B blocks, control flits, AM / RAM / rate matching, link fault signaling, link events | ✅ Python model + PCS / channel model; `ualink_rs` in lockstep with the model at NP = 1/2/4 (AM Flits, FEC failures, bad headers, Idle insertion / deletion, Local Faults, PwrDn + RAM power up); two full nodes (`ualink_station_rs`) end to end over the 64B/66B channel, incl. a bidirectional back-to-back stress test. See `docs/design/rs.md` |
| M9 | INC Block Collectives (CS 6.3): control-block queues, allocate / deallocate / invoke, BlockRead / BlockWriteFull engine, strided access, status buffers | ✅ Python model; engine in the switch (`sw_bc`): per-port Submission Queue programs (refusals, BROADCAST / REDUCE / ALL-REDUCE, strided, widening, address masking, read / write / data errors, deallocation, termination) mixed with ordinary traffic and Collective Primitives at NUM_PORTS = 1/2/4, clean and lossy links; status buffers and every output line against the model. See `docs/design/inc.md` |
| M11 | DL power management, Link Resiliency, Link Width Negotiation / Link Folding, error containment (DL 2.7.x, RS PwrDn / uerr) | ✅ Two full nodes over the 64B/66B channel with two PLs per DL: skew, rate matching, PL faults, fold / unfold, recovery, negotiation conflicts / priority / lockout, containment; DL flits rule-checked. See `docs/design/phy_ras.md` |
| M12 | PCS + RS(544,514) FEC + PMA interface (DL/PL 3.3, 3.4) | ✅ Python model; `ualink_pcs` bit-exact with the model on transmit at NPL 1/2/4, corrects 1-15 symbol errors, flags the rest, relocks after power down; two full nodes linked at the PMA (bit offsets, symbol errors, loss of signal, containment, Link Resiliency). See `docs/design/phy_ras.md` |
| M13 | Register space, UPLI parity, RAS (CS 3.1) | ✅ `ualink_accel` pair managed by register-level firmware only: registers agree with the hardware, interrupts; Link Down and UPLI Control Errors -> Drop Mode, ISOLATE, Originators in Isolation Mode; Data Errors poisoned and delivered. See `docs/design/phy_ras.md`, `docs/csr.md` |
| M14 | Security (UALinkSec, CS 8.5) | ✅ AES-256-GCM / KMAC256 cores against published vectors and the model; `sec_port` per port against model peers (key rolls, swap, PCRC, tampering); TL AuthTags; two stations and two register-managed `ualink_accel` end to end with key rolls and a swap. See `docs/design/sec.md` |
| M15 | INC security (CS 8.6) | ✅ Collective traffic protected per accelerator-switch link with INC master keys, unicast end to end through the switch untouched; `sec_port` as accelerator and as switch port against model peers; Collective Primitives through a secured switch. Block Collectives through a secured switch hang on a `sw_bc` bug (`docs/design/inc.md`, Limits). See `docs/design/sec.md` |
| VIP | UALink VIP on pyuvm (`dv/vip`) | 🚧 UPLI agent complete for non-INC traffic: Originator (256 B region -> port, Isolation Mode) / Completer (memory with atomics, poison, error statuses, single-beat reads, ISOLATE) / passive; 31 spec-traced rules (field legality, ByteEnables, atomics, OrigData / RdRsp sequencing, response fields and timing, parity, timeout, isolation, credits returned, 2.7.9 ordering), each with an injected-violation test or unit test; scoreboard models failed / poisoned writes and atomics; spec-based coverage merged over seeds: 185/199 bins (93%), holes = Block / collective / INC, READ_REDUCE, Write Messages, VDC. Next: on `ualink_station`, then the TL flit agent |

## 7. From code to a physical product

The RTL is technology-independent. There are three levels, each harder and more expensive than the last:

| Stage | How | What it proves | Rough cost |
|---|---|---|---|
| A. Small FPGA functional check | Fully open-source flow (Yosys + nextpnr) on a small board such as Lattice ECP5; two boards linked over a low-speed parallel or serial connection | UPLI/TL logic works on real hardware | Boards from a few hundred to ~1500 CNY; tools free |
| B. High-speed FPGA prototype | Two FPGA cards with QSFP28/QSFP-DD (AMD Alveo / VCU118 / Intel Agilex dev kits, used ones are fine). The vendor's free 100G/25G Ethernet MAC/PCS IP is the physical layer, with our DL adapter + TL + UPLI on top. Spec 1.3.4 already allows a 100G-serial rate. | End-to-end reads/writes, switch forwarding and performance on a real link; demo-able to customers and investors | Boards from thousands to tens of thousands of CNY; Vivado/Quartus for large devices may need a paid license (some boards include one) |
| C. ASIC | Open PDKs (IHP SG13G2 / SkyWater 130 / GF180) + OpenROAD for an MPW tape-out of the digital part | Only that the digital logic can be taped out; these processes cannot do 200G SerDes | Academic/open shuttles are fairly cheap |

**A real 200G/lane product** needs an advanced node (5 nm/3 nm class) plus third-party 224G SerDes IP; one tape-out costs tens of millions of USD, which is not a realistic starting point for an individual. The realistic routes to market are:

1. **Sell or license soft IP (controller IP)**: deliver UPLI + TL (+ DL) RTL, the verification environment and an FPGA reference design to companies building AI accelerators or switches. This is also how Synopsys, Cadence and others sell UALink IP.
2. **FPGA products**: e.g. a UALink protocol analyzer/bridge card or an interoperability test platform, shippable on FPGAs.
3. Either way, **join the UALink Consortium** before commercial use (implementation rights, IP protection, compliance/interop testing).

## 8. Notes

- The spec in use is an **Evaluation Copy**. Per its Legal Notice, non-members may only read and reference it, and implementations get no consortium IP protection. Keep the repo **private**, keep the PDF out of git (excluded in `.gitignore`), and refer to section and table numbers in code instead of copying large passages.
