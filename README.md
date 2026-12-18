# vibe_ualink

A complete UALink 2.0 IP implementation and verification environment, vibe coded with Claude (Opus 5.5).
It is synthesizable SystemVerilog from the accelerator's UPLI interface down to the Reconciliation Sublayer, plus a switch with in-network collectives.
Everything is verified against a Python reference model with cocotb, Verilator and SymbiYosys.

## What is implemented

| Block | Spec | Status | Verified by |
|---|---|---|---|
| UPLI | CS ch. 2, 4.3 | Connection handshake, per-port TDM, credit flow control for all 4 channels and VCs, SVA checkers | Random tests against a credit model; k-induction proof (no overflow, credit conservation) |
| Transaction Layer | CS ch. 5 | Tx packer and Rx decoder; compressed and uncompressed requests and responses; address caches; TL credits and flow-control fields; catch buffers; line rate | Flit-by-flit against the model; spec example tables 5-5..5-25 |
| Data Link Layer | DL/PL ch. 2 | 640 B flits, CRC, link level replay, link states, DL messages | DL pair with burst errors, local faults, link down / up |
| Station | CS ch. 4 | NUM_PORTS = 1/2/4, parameterised UPLI / TL credits and buffers | Two stations end to end: random reads / writes, lossy links, all credits home |
| Switch | CS ch. 9 | Per-port TL + DL, Route Tables, non-blocking request / response crossbars | 4 accelerators + switch: all-to-all, hot spot, lossy links |
| INC Collective Primitives | CS 6.2 | Group Tables, ReadReduce / WriteMulticast / WriteFullMulticast / AtomicNRMulticast, reduction for every ReduceOp / DataType / rounding mode | ALU bit-exact against the model (numpy cross-checked); Collectives mixed with ordinary traffic |
| Reconciliation Sublayer | DL/PL 3.2, 3.3.5, 3.3.7, 3.8, App. B | DL flits ↔ 64B/66B blocks; Idle / Fault / PwrDn / Start flits; AM and RAM markers; rate matching; link fault signaling; link events | Lockstep against the model; two full nodes end to end over a 64B/66B channel model, with a bidirectional stress test |

Where the spec left a choice open, the interpretation is recorded in `docs/spec_notes/`. The design notes are in `docs/design/`.

## What is not implemented

* **INC Block Collectives** (CS 6.3): control-block queues, BlockRead / BlockWriteFull engines (planned as M9).
* **Security** (UALinkSec: encryption, authentication) and **RAS** (error logging, containment, isolation).
* **PCS / FEC / PMA** below the RS: RS-FEC, alignment marker insertion, scrambling, lane distribution, SerDes. Testbenches model them at the 64B/66B interface.
* **DL power management / Link Folding**: the RS handles PwrDn and uerr, but the DL does not drive `tx_dp_command` / `tx_dp_uerr` yet.
* **Configuration space / management**: configuration and status are plain ports, not a register map.
* **Physical implementation**: lint-clean and synthesizable by construction, but no synthesis, timing closure or area numbers yet; no functional-coverage closure.

## Verification environment

The environment is cocotb (Python), not SV UVM: free simulators cannot run the UVM library well. The UVM roles map as follows:

| UVM role | Here |
|---|---|
| Reference model / predictor | `dv/model/ualink/` (TL packer / decoder, DL, INC, RS, PCS channel) |
| Agent (driver + monitor + sequencer) | `dv/cocotb/upli_agent.py` (accelerator: Originator and Completer), `inc_agent.py` |
| Sequences | `gen_requests` in `upli_agent.py` (random reads / writes / atomics) and per-test traffic set-ups |
| Scoreboards | Reference memories and per-request checks in the agents; `dl_pl.TxChecker` (every DL flit against DL rules); lockstep compares in `cocotb_rs.py`, `cocotb_tl_tx.py`; end-of-test credit and error checks |
| Environment / virtual sequencer | `run()` in `cocotb_station.py`, `cocotb_switch.py`, `cocotb_station_rs.py` |
| Link / channel models | `dl_pl.py` (DL-PL level), `rs_pl.py` + `ualink/pl/pcs.py` (64B/66B level) |
| Assertions | SVA in the RTL and `dv/sva/`; formal in `flows/oss/formal/` |
| Tests / regression | `dv/cocotb/test_tl.py`, `dv/model/tests/`; `make regress` |

## Layout

```
rtl/          synthesizable SystemVerilog: common / upli / tl / dl / pl / switch / inc / top
spec/yaml/    signal tables and field layouts extracted from the spec (source of truth for code generation)
spec/scripts/ environment setup, code generation
dv/           model (Python reference model) / cocotb (tests, agents, testbenches) / sva
flows/oss/    lint rules and formal proofs (Verible, Verilator, SymbiYosys)
docs/         plan, design notes, spec interpretation notes
```

## Quick start

```bash
bash spec/scripts/setup_oss_tools.sh   # installs tools into tools/ and .venv/ inside the repo
source env.sh                          # once per new terminal
make regress                           # generated-file check + lint + formal + all tests
```

## Changing a field definition

1. Edit `spec/yaml/*.yaml` (the single source of truth).
2. `make gen` regenerates `rtl/common/ualink_pkg.sv`, `dv/model/ualink/_gen.py` and `dv/cocotb/gen/ualink_pkg_probe.sv`.
3. `make regress`: its cocotb cross-check verifies that the SV structs and the Python codecs agree bit for bit.

> The spec PDFs are copyrighted and are not committed. Keep local copies in `docs/` or `spec/pdf/` (`*.pdf` is ignored).
