# Reconciliation Sublayer (M10)

DL/PL spec 3.2 (with 3.3.5 rate matching, 3.3.7 RAMs, 3.8 PL ID, App. B). Interpretations: `docs/spec_notes/rs_notes.md` (R1-R15).

```
ualink_station_rs             full node down to the RS-PCS interface (rtl/top)
 ├─ ualink_station            UPLI + TL + DL per port, App. B DL-PL interface (M6)
 └─ ualink_rs                 NP ports, TDM on both sides (rtl/pl)
     ├─ rs_tx x NP            codeword scheduler + emit stage
     └─ rs_rx x NP            framing, chunk classification, link fault state machine, DL-side queues
rs_pkg                        64B/66B block type, control block constants, builders, classifier
```

## Interfaces

* **DL side**: App. B, TDM over the ports. Port p owns the cycles where `tx_pd_port_id` = `rx_pd_port_id` = p. This is a free-running counter, the same one the station's DL follows. `tx_dp_command` (PwrDn) and `tx_dp_uerr` are implemented; `ualink_station_rs` ties them to 0 because the DL does not drive them yet (R14).
* **PCS side** (R13), also TDM:
  * Transmit: one word of 8 blocks `{sh[1:0], payload[63:0]}` per port slot (`pcs_tx_blk`), with `pcs_tx_flit_start` on the first word of a codeword and `pcs_tx_am` on Start Flits.
  * Receive: 0-8 blocks per word (`pcs_rx_n`) tagged with their port, with AM Flits already converted by the PCS.
* **Configuration**:
  * `cfg_resil` (Link Resiliency: PL ID in Start Flits, and Local Fault exit needs a PL-ID AM).
  * `cfg_pl_id` per port.
  * `cfg_ram_en` (RAMs at power up, the debug register of 3.2.10, default on).
* **Status**: `link_fault` per port, and sticky `err` per port (transmit beat missing, receive queue overflow).
* **Parameters**: `AM_PERIOD` / `RAM_PERIOD` / `RM_PERIOD` in codewords, `GROUP` (FEC interleave), `R2V` (the DL's ready-to-valid delay).

## Transmit (`rs_tx`)

At every codeword boundary (every 10th slot of the port) the scheduler decides what the codeword carries, in this priority order (R5):
1. PwrDn command → PwrDn Flit.
2. uerr or a received Remote Fault → Idle Flit.
3. Received Local Fault → Remote Fault Flit.
4. AM / RAM slot → Start variant.
5. Rate-matching slot (R6) → Idle Flit.
6. DL active → DL flit (`tx_pd_ready` for 10 slots, `tx_pd_group_start` per R7).
7. Otherwise → Idle Flit.

The codeword counter keeps running in power down, so the AM grid never moves. After PwrDn the RAM power-up sequence (R8) runs: 0xFF markers until an Idle Flit has been received, then 7 counting RAMs, then DL flits, then AMs at the slot the count pointed to.

Decisions go into a small queue. The emit stage runs E = ceil(R2V / NP) + 1 slots behind, which is enough for the DL's beat to have arrived. It sends either the DL beat as 8 data blocks or the generated control blocks.

## Receive (`rs_rx`)

Each PCS word is processed block by block in one cycle (R9-R12):
* **Data flit framing.** A data block after control blocks, or right after a complete data flit, starts a data flit of 80 blocks. Any non-data block inside it raises `rx_pd_data_err`.
* **Control chunks.** Control blocks between data flits form chunks; each chunk becomes a link event or is consumed:
  * Idle, Remote Fault or PwrDn of at least 40 blocks → the matching event; shorter runs are rate-matching Idles and are consumed silently.
  * AM → AM with PL ID 0 / 1, or without PL ID.
  * Anything else → Bad Flit.
* **Link fault state machine.** This is 802.3 81.3.4 at block granularity, with AM-Flit blocks not counted and the Link Resiliency exit rule.
* **Queues.** Data blocks go into a 32-entry queue; one beat per DL slot leaves it once 8 blocks are there. `rx_pd_data_err` comes in the slot after a flit's last beat. Events wait in an 8-entry queue and leave one per slot. Local Fault is a level that takes precedence: it drops queued events and suppresses every flit overlapping the indication (R12).

## Verification

| Test | What |
|---|---|
| `dv/model/tests/test_rs_model.py` | Python model (`dv/model/ualink/pl/rs.py`, PCS / channel model `pcs.py`): block formats, flit/beat mapping, Tx schedule, faults, RAM power-up rules, round trips through the channel with FEC failures, miscorrections, bad sync headers, Idle insertion / deletion, AM PL IDs, Bad Flits, the fault state machine |
| `test_rs[1,2,4]` (`blocks/blk_rs.py`, `tb_rs`) | `ualink_rs` in lockstep with the model. Each port's PCS output is looped back through the channel model. Checked every cycle: `tx_pd_*`, every codeword's 80 blocks and AM sideband, delivered flits / data errors / events, `link_fault`. Tests: clean, lossy (+ Link Resiliency), fault (LF windows, uerr), power (PwrDn + RAMs), power_noram |
| `test_station_rs[1,2,4]` (`station_tests.py`, `tb_station_rs`) | Two `ualink_station_rs` nodes, connected port to port at the 64B/66B level (`ualink_vip/pl/links.py`). The station acceptance flow (random UPLI reads / writes both ways, reference memories, DL rule checks, all credits home) runs as clean, rate_match, lossy and local_fault. **stress**: 400 requests per port each way, back to back (no issue gaps, immediate credit return) in both directions at once, over FEC failures, CRC errors, bad headers, rate matching and Local Faults on both sides |

The integration found two issues outside the RS:
* `dl_rx` reported Local Fault only in its own slot, so with NP > 1 `dl_link`'s fault delay never expired. It now holds the level (dl_notes D16).
* Link Resiliency holds a Local Fault until the next AM with PL ID. The DL fault delay must therefore cover an AM period, or the link goes down (R15). The system testbench runs without Link Resiliency; the unit tests cover it.
