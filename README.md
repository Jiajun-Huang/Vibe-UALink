# Vibe-UALink

Synthesizable SystemVerilog RTL implementation and full-stack `pyuvm` verification environment for the UALink 2.0 protocol stack -- from the accelerator UPLI interface down to the PMA interface, plus a multi-port switch with In-Network Collectives (INC). Verified against a Python reference model using open-source tools (Verilator, cocotb, slang, Verible, SymbiYosys, Yosys).

> [!IMPORTANT]
> **Disclaimer:** This is an independent personal and educational/research open-source project. It is **not** affiliated with, endorsed by, sponsored by, or certified by the UALink Consortium. "UALink" is a trademark of the UALink Consortium. This implementation is provided as-is for study and experimentation only, carries no UALink Consortium compliance or patent/IP license, and should not be used commercially without appropriate UALink Consortium membership and compliance verification. Official specification PDFs are copyrighted and are excluded from this repository.

## What Is Implemented

### RTL IP (`rtl/`)

| Layer / Block | Highlights |
|---|---|
| **UPLI** | Connection handshake, 1/2/4-port TDM, 4-channel VC & pool credit flow control, parity generation/checking |
| **Transaction Layer (TL)** | Line-rate Tx packer & Rx decoder, compressed/uncompressed Req/Rsp, `DSTACCID`/`SRCACCID` address caches, Dedicated & Shared Data Buffer modes, flow control, CS 5.10 backoff |
| **Data Link Layer (DL)** | 640 B flits, IEEE CRC-32, Link-Level Replay, DL pacing, basic/control messages, Link Resiliency (dual PL), Link Width Negotiation & Link Folding, error containment |
| **RS & PCS / RS-FEC** | 64B/66B framing, AM/RAM markers, rate matching, fault signaling, scrambler, 256b/257b transcoding, full RS(544,514) encoder & Berlekamp-Massey/Chien/Forney decoder, 544-bit PMA interface |
| **Security (UALinkSec)** | Per-port AES-256-GCM encryption/authentication, PCRC, KMAC256 KeyDerive flows, dual master-key SW swap with hardware timers, TL AuthTags half-flits; INC security (CS 8.6): collectives decrypted and re-encrypted at the switch, unicast end to end |
| **Switch & INC Collectives** | Route tables, non-blocking crossbars, Group tables; INC Primitives (`ReadReduce`, `WriteMulticast`, `WriteFullMulticast`, `AtomicNRMulticast`, full FP/INT ALU & rounding modes) and Block Collectives (`BROADCAST` / `REDUCE` / `ALL-REDUCE`, SQ/CBQ, strided/widening, status buffers) |
| **CSR & RAS (`ualink_accel`)** | YAML-generated APB3 register space (`docs/csr.md`), UPLI parity/poison handling, TL Drop Mode, `ISOLATE` responses, error logging, counters, interrupts |

### Verification & Tooling (`dv/`, `flows/oss/`)

- **Full-Stack pyuvm VIP (`dv/vip/`)**: Protocol checkers across UPLI (+ SVA in `dv/sva/`), TL/UALinkSec, DL, RS, PCS/FEC, INC/BC, and APB3/CSR, verified against the Python reference model (`dv/model/`).
- **Layer-by-Layer B2B Harness**: Reusable stimulus runs across `upli`, `tl`, `dl`, `rs`, and `pl` in `vip2vip`, `vip2ip`, and `ip2ip` configurations.
- **Directed & System Suites**: APB3 CSR register tests, stack bandwidth/protocol efficiency tests, two-station (`ualink_station` / `ualink_accel`) and 4-accelerator switch tests, plus SymbiYosys formal proofs (`flows/oss/formal/`).
- **Coverage & HTML Dashboard**: Interactive VCS URG-style HTML report (`make cov`, optional `CODE_COV=1` for Verilator/LCOV RTL line coverage). Full-stack VIP functional coverage is closed at **100.0% (447/447 bins)** across all 10 layers.

## Scope & Limitations

- **Vendor-defined Block Collective types**: `CTYPE` `0x70-0x73` / `0xF0-0xF3` are SCATTER, GATHER, ALLGATHER and REDUCE-SCATTER; the other vendor codes are refused as invalid.
- **UALinkSec**: two peer accelerators per port, at most two transactions inside a GCM engine. The switch's INC security configuration (CS 8.6) is a port of `ualink_switch`; the switch has no register space. The IV / KDF port field of accelerator-switch links is an interpretation (`docs/spec_notes/sec_notes.md` S12).
- **Switch**: one receive queue per link (no virtual output queues), strict ordering only.
- **SerDes & multi-lane PCS**: Single PCS lane per PL with a 544-bit PMA channel model (no analog SerDes or multi-lane distribution).
- **Physical implementation**: Lint-clean (`slang`, Verible, Verilator) and latch-free under generic Yosys synthesis (`make synth`), with no foundry tech-mapping or timing closure.

## Repository Layout

```text
rtl/          synthesizable SystemVerilog (common, upli, tl, dl, pl, sec, switch, inc, top)
spec/         YAML field/CSR tables (single source of truth) and RTL/Python code generators
dv/           Python reference model (dv/model/), pyuvm VIP & tests (dv/vip/), SVA (dv/sva/)
flows/oss/    lint configs, SymbiYosys formal proofs, Yosys synthesis scripts
docs/         design notes, CSR reference, spec interpretation notes, tool setup guide
```

## Quick Start

```bash
bash spec/scripts/setup_oss_tools.sh   # install open-source toolchain into tools/ and .venv/
source env.sh                          # once per shell
make regress                           # gen-check + lint + formal + full test suite
make cov                               # full-stack functional coverage -> build/cov/html/index.html
make cov CODE_COV=1                    # functional + Verilator/LCOV RTL code coverage
make test K=test_layer_b2b WAVES=1     # run selected tests with FST waveform capture
make waves T=b2b_pl_ip2ip              # open captured waveform in Surfer
```

See [dv/vip/README.md](dv/vip/README.md) for VIP architecture and rule IDs, and [docs/ENV_SETUP.md](docs/ENV_SETUP.md) for toolchain details.
