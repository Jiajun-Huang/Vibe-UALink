# vibe_ualink

A complete UALink 2.0 IP implementation and verification environment, vibe coded with Claude (Opus 5.5).
It is synthesizable SystemVerilog from the accelerator's UPLI interface down to the PMA interface (PCS and RS-FEC included), with a register space and RAS, plus a switch with in-network collectives.
Everything is verified against a Python reference model with cocotb, Verilator and SymbiYosys.

## What is implemented

| Block | Spec | Status | Verified by |
|---|---|---|---|
| UPLI | CS ch. 2, 4.3 | Connection handshake, per-port TDM, credit flow control for all 4 channels and VCs, SVA checkers | Random tests against a credit model; k-induction proof (no overflow, credit conservation) |
| Transaction Layer | CS ch. 5 | Tx packer and Rx decoder; compressed and uncompressed requests and responses; address caches; TL credits and flow-control fields; catch buffers; line rate | Flit-by-flit against the model; spec example tables 5-5..5-25 |
| Data Link Layer | DL/PL ch. 2 | 640 B flits, CRC, link level replay, link states, DL messages; Link Resiliency (two PLs per DL), Link Width Negotiation and Link Folding (PwrDn), error containment (uerr) | DL pair with burst errors, local faults, link down / up; two full nodes folding / unfolding, PL faults, negotiation conflicts, containment |
| Station | CS ch. 4 | NUM_PORTS = 1/2/4, parameterised UPLI / TL credits and buffers | Two stations end to end: random reads / writes, lossy links, all credits home |
| Switch | CS ch. 9 | Per-port TL + DL, Route Tables, non-blocking request / response crossbars | 4 accelerators + switch: all-to-all, hot spot, lossy links |
| INC Collective Primitives | CS 6.2 | Group Tables, ReadReduce / WriteMulticast / WriteFullMulticast / AtomicNRMulticast, reduction for every ReduceOp / DataType / rounding mode | ALU bit-exact against the model (numpy cross-checked); Collectives mixed with ordinary traffic |
| INC Block Collectives | CS 6.3 | Submission Queues and Control Block Queues, Allocate / Deallocate (drain only) / Invoke, BROADCAST / REDUCE / ALL-REDUCE, strided and widening, Address Mask Register, status buffers, termination | Per-port SQ programs through the switch: status buffers and every output line against the model; lossy links |
| Reconciliation Sublayer | DL/PL 3.2, 3.3.5, 3.3.7, 3.8, App. B | DL flits ↔ 64B/66B blocks; Idle / Fault / PwrDn / Start flits; AM and RAM markers; rate matching; link fault signaling; link events | Lockstep against the model; two full nodes end to end over a 64B/66B channel model, with a bidirectional stress test |
| PCS / RS-FEC | DL/PL 3.3, 3.4 | Scrambler, 256b/257b transcoding, alignment markers, RS(544,514) encoder and full decoder (Berlekamp-Massey, Chien, Forney), alignment lock, FEC counters; 544-bit PMA interface | PCS against the model, bit-exact on transmit, with random bit offsets, symbol errors and power down; two full nodes linked at the PMA |
| Security (UALinkSec) | CS 8.5 | Per-port engine at the UPLI boundary: AES-256-GCM encryption and 8-byte authentication tags, PCRC, KMAC256 key derivation, KeyDerive flows on a threshold, SW key swap between two master keys, integrity failure handling; TL AuthTags half-flits; `SEC_*` registers | AES / GCM / KMAC against published vectors; engine against the model with tampering; two stations and two register-managed `ualink_accel` end to end with key rolls and a swap |
| Registers and RAS | CS 3.1 | APB3 register space generated from YAML (`docs/csr.md`); UPLI parity check / generation; TL Drop Mode on Link Down or UPLI Control Errors, ISOLATE responses, poisoning of Data Errors, error log, counters, interrupt | Firmware that uses only the registers; Link Down and parity errors with Originators in Isolation Mode; registers against the hardware |

Where the spec left a choice open, the interpretation is recorded in `docs/spec_notes/`. The design notes are in `docs/design/`.

## What is not implemented

* **Vendor-defined Block Collective types** (CTYPE 0x70-0x7F, 0xF0-0xFF): refused as invalid.
* **INC security** (CS 8.6), the UALinkSec swap timers, and more than one transaction in flight per port
  direction in the security engine (its throughput is bounded by the GCM latency).
* **SerDes and multi-lane PCS**: one PCS lane per PL (no lane distribution, codeword interleave or symbol multiplexing); the PMA / SerDes is a testbench channel model at the 544-bit word interface. The alignment marker values are transcribed from 802.3 and not checked against the published tables (`docs/spec_notes/pcs_notes.md`).
* **Isolation Mode** belongs to the accelerator's UPLI Originator, outside this IP; the test agent models it. Recovery after Drop Mode is a station reset (Manageability spec).
* **Physical implementation**: lint-clean; blocks synthesize latch-free with generic Yosys synthesis (`make synth SYNTH_TOP=...`), but there is no technology mapping, timing closure or area numbers yet; no functional-coverage closure.

## Verification environment

Verification is two things only: the pyuvm VIP in `dv/vip/` (UVM structure in Python on cocotb, with free
simulators) and formal proofs in `flows/oss/formal/` (SymbiYosys). The Python reference model in `dv/model/`
is what both check against. See `dv/vip/README.md` for the VIP and its rule table.

| UVM role | Here |
|---|---|
| Reference model / predictor | `dv/model/ualink/` (TL packer / decoder, DL, INC, RS, PCS channel) |
| Agents (driver + monitor + sequencer) | `dv/vip/ualink_vip/upli/` (UPLI Originator and Completer, any port count) |
| Sequences | `dv/vip/ualink_vip/seq_lib/` (random traffic), `coll/seq.py` (INC and Block Collective programs) |
| Scoreboards / checkers | `env/scoreboard.py` (reference memory), `env/ordering.py`, `coll/checker.py`, `dl/txcheck.py` (every DL flit), the monitors' protocol rules, end-of-test system checks (`sys/`) |
| Environments | `sys/station.py` (two stations), `sys/switch.py` (four accelerators through the switch) |
| Link / channel models | `pl/links.py`: DL-PL level, 64B/66B level (RS), PMA level |
| Firmware model | `apb/`: APB master and link bring-up through the register space |
| Block-level tests | `dv/vip/tests/blocks/`: TL, DL, RS, PCS, security, INC ALU, UPLI credit, package bit order, each against the model |
| Assertions | SVA in the RTL and `dv/sva/`; formal in `flows/oss/formal/` |
| Tests / regression | `dv/vip/tests/test_*.py`, `dv/vip/selftest/`, `dv/model/tests/`; `make regress` |

## Layout

```
rtl/          synthesizable SystemVerilog: common / upli / tl / dl / pl / sec / switch / inc / top
spec/yaml/    signal tables and field layouts extracted from the spec (source of truth for code generation)
spec/scripts/ environment setup, code generation
dv/           model (Python reference model) / vip (pyuvm VIP, tests, testbenches) / sva
flows/oss/    lint rules, formal proofs (SymbiYosys + yosys-slang), synthesis script (Yosys + yosys-slang)
docs/         plan, design notes, spec interpretation notes
```

## Quick start

```bash
bash spec/scripts/setup_oss_tools.sh   # installs tools into tools/ and .venv/ inside the repo
source env.sh                          # once per new terminal
make regress                           # generated-file check + lint + formal + all tests
make test K=tl_rx WAVES=1              # one test, with an FST waveform in build/tl_rx/
make waves T=tl_rx                     # open it in Surfer
```

Tools: slang + Verible + Verilator lint, Verilator 5 + cocotb 2 simulation, Surfer waveforms (FST),
SymbiYosys and Yosys with the yosys-slang SystemVerilog front end. See `docs/ENV_SETUP.md`.

## Changing a field definition

1. Edit `spec/yaml/*.yaml` (the single source of truth).
2. `make gen` regenerates `rtl/common/ualink_pkg.sv`, `dv/model/ualink/_gen.py` and `dv/vip/tests/tb/ualink_pkg_probe.sv` (and, from `spec/yaml/csr.yaml` and the PCS model, `rtl/top/ualink_csr.sv`, `docs/csr.md`, `rtl/pl/pcs_pkg.sv`).
3. `make regress`: its cocotb cross-check verifies that the SV structs and the Python codecs agree bit for bit.

> The spec PDFs are copyrighted and are not committed. Keep local copies in `docs/` or `spec/pdf/` (`*.pdf` is ignored).
