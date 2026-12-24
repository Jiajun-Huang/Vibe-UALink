# Link Folding, PCS / RS-FEC, register space and RAS (M11-M13)

## M11: DL power management and Link Folding

`ualink_dl` now drives the RS's `tx_dp_command` (PwrDn) and `tx_dp_uerr`:

* **Link Resiliency** (`DL_RESIL = 1`, NUM_PORTS 1 or 2): each DL runs on two PLs (A, B). `dl_resil` spreads
  DL flits over the active PLs and merges them back in order on receive; a shared FIFO with filler flits
  keeps the PLs in step. Each PL has its own DL sub state machine (`dl_sub_state`).
* **Link Width Negotiation / Link Folding**: `lw_req` with a target PL mask (`lw_tgt`), priority and lockout
  (`lw_prio`, `lw_lock`, `lw_lock_clr`); the folded PL goes through DL PwrDn and its PMD is switched off
  (`pl_off`); `cfg_recover_en` lets a PL that recovers come back (unfold).
* **Error containment**: `dl_err_inject` (or an egress error) sends the poisoned flit with an inverted CRC,
  raises `tx_dp_uerr` for `DL_UERR_HOLD` cycles and takes the DL to DL Idle; the far side follows.

Interpretations: `docs/spec_notes/dl_notes.md` D18-D25. Tests: `Resil* tests in `station_tests.py`` (clean, skew,
lossy with rate matching, PL fault, fold / unfold, recover, negotiation conflicts / priority / lockout,
containment) and `contain` in `station_tests.py`.

## M12: PCS, RS-FEC and the PMA interface

```
ualink_station_phy           ualink_station_rs + ualink_pcs; PMA words of 544 bits, TDM over the PLs
 └─ ualink_pcs               NPL PLs time-sharing one TX and one RX lane engine
     ├─ pcs_tx_lane          scramble, 256b/257b transcode, alignment markers, RS(544,514) encode
     └─ pcs_rx_lane          alignment search / lock, syndromes, Berlekamp-Massey, Chien / Forney,
                             correct, detect AMs, de-transcode, descramble; FEC counters
```

The Python model (`dv/model/ualink/pl/fec.py`, `pcs_phy.py`) is the source of the GF tables and constants:
`spec/scripts/gen_pcs_pkg.py` writes `rtl/pl/pcs_pkg.sv`. The RX lane is a 4-stage codeword pipeline
(syndromes over 10 words, 3 BM iterations per word, Chien at 55 positions per word, output), so it keeps
up with one 544-bit word per cycle. Decisions: `docs/spec_notes/pcs_notes.md` P1-P10.

Verification:

* model unit tests (field arithmetic, generator, 1-15 errors corrected, 16+ detected, scrambler, transcoder,
  markers, round trips);
* `blocks/blk_pcs.py`: the PCS alone against the model, bit-exact on transmit, at NPL 1/2/4: random bit
  offsets, symbol errors (corrected and uncorrectable), PMD power down and relock;
* `station_tests.py (`test_station_phy`)`: two full nodes linked at the PMA by `ualink_vip.pl.pma_channel.PmaLink` (latency, skew, symbol
  errors, uncorrectable codewords, loss of signal), NUM_PORTS 1/2/4 and with Link Resiliency.

## M13: register space, UPLI parity and RAS

```
ualink_accel                 the accelerator station product: everything below plus management
 ├─ upli_parity              UPLI parity check (inbound) and generation (outbound), CS 3.1.1
 ├─ ualink_station_phy       (M12), its ualink_station has ualink_ras inside
 └─ ualink_csr               APB3 register space, generated from spec/yaml/csr.yaml (docs/csr.md)
```

* **Register space** (`docs/csr.md`): configuration, firmware enables, Link Width requests, link / PL / PCS
  status, FEC counters, DL event counters, RAS status and counters, UPLI parity log, interrupt enable /
  status (link changes, first RAS error, parity). `spec/scripts/gen_csr.py` writes the RTL, the Python map
  (`dv/model/ualink/csr_map.py`) and the reference from one YAML.
* **RAS** (`ualink_ras`, CS 3.1.3-3.1.4): a Link Down, a UPLI Control Error or a TL Rx error puts the TL into Drop Mode
  for all ports (the accelerator rule); beats between the UPLI blocks and the TL are dropped both ways
  (inbound ones still return their credits); a Link Down also sends a credited ISOLATE Write Response to
  the Originator on that port. A UPLI Data Error poisons the beat and lets it through. Firmware reads the
  log and clears it (`CTRL.ras_clr`).
* **Isolation Mode** lives in the accelerator's Originator (outside the station); the test agent implements
  it: ISOLATE or a per-request watchdog -> no new requests, dummy CMPTO for everything outstanding,
  responses discarded, credits still returned.

Decisions: `docs/spec_notes/ras_notes.md`. Tests: `ras_link_down` and `ras_ctl_err` in
`station_tests.py (`test_station_phy`)` (plain RAS pins); `accel_tests.py` with firmware that uses only the registers
(`ualink_vip/apb`): traffic with register cross-checks, parity poison, parity control error with interrupt and
recovery.
