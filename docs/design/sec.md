# UALinkSec (M14, CS 8.5) and INC security (CS 8.6)

UALinkSec protects every transaction between two accelerators with AES-256-GCM (8-byte tag): confidentiality
(encryption), integrity (authentication) and, optionally, a PCRC over the plaintext. It works per UALink port,
on the UPLI streams between the station's UPLI blocks and the TL, so the TL, DL and PHY carry ciphertext.

```
ualink_station (SEC = 1)
 └─ port[p]
     ├─ upli_* (station side)   plaintext UPLI streams
     ├─ sec_port               one engine per port (NPEER security resources = peer accelerators, plus one
     │                         for the switch at the other end of the link)
     │   ├─ TX engine          collect a transaction, encrypt + tag (sec_gcm), send; KeyDerive messages
     │   ├─ RX engine          collect, check + decrypt (sec_gcm), deliver / consume / drop
     │   ├─ sec_kdf            KMAC256 key derivation, shared by all derivations of the port
     │   └─ sec_gcm x 2        AES-256-GCM (sec_aes256 pipeline), GHASH, PCRC (CRC-32C), 8-byte tag
     └─ ualink_tl (AUTH = 1)   carries the tags: AuthTags half-flit, at most 4 items per control HF
```

## Configuration and status

`sec_cfg_pkg::sec_cfg_t` / `sec_stat_t` are the station's ports (`ualink_station`, `_rs`, `_phy`); in
`ualink_accel` they are the `SEC_*` registers (`docs/csr.md`, 0x400-0x4FC):

| Register | Use |
|---|---|
| `SEC_CTRL` | `sec_en` (all ports; 0 resets the engines), `sec_enc`, `sec_auth`, `sec_pcrc`; pulses `sec_start` (derive the initial keys from master key 0) and `sec_swap` (SW key swap) |
| `SEC_CTRL.sec_inc_en`, `SEC_INC_PEER` | INC security on, the switch's ID and its port number on our port 0 |
| `SEC_SWAP_DELAY` | start window and completion watchdog of a key swap (S8) |
| `SEC_THRESHOLD` | transactions per derived key before a KeyDerive flow |
| `SEC_PEER{i}` | security resource i: peer accelerator ID, its port number on our port 0 (port p: + p), enable |
| `SEC_MK{0..15}`, `SEC_INC_MK{0..15}` | master keys 0 and 1 between accelerators / towards the switch, write-only (read 0) |
| `SEC_INC_STATUS` | per port: switch isolated after an integrity failure, INC KeyRoll received (sticky) |
| `SEC_STATUS`, `SEC_SWAPS`, `SEC_CNT_P{p}` | keys ready, failed sources, errors; swaps, KeyDerive flows, integrity failures |

Firmware programs keys, peers and modes, sets `sec_en`, pulses `sec_start` and only then lets the
accelerator send: with `sec_en = 0` the engine is a plain pass-through, so earlier requests would leave in
clear and fail the peer's integrity check.

## Engine

* **Per peer and direction**: the derived key per stream (request / read response / write response), the
  precomputed next key, the epoch, the master key in use and the 32-bit IV counter per stream. IV =
  `{30'b0, src, dst, port, stream, vc = 0, counter}`; KDF context = `{src, dst, port, epoch}` (8.5.8).
* **TX**: store and forward, up to `GCM_FLIGHTS` = 2 transactions inside the GCM engine (S11). Priority: KeyDerive answers the RX engine asked
  for, then a new flow (threshold reached or swap), then the accelerator streams round robin. Requests
  record their tag -> peer (responses carry no source ID when compressed: S5).
* **KeyDerive flow** (8.5.7.4): KEYROLL_REQ on the request stream, then the read and write response streams
  switch in turn, each with its answer (UPLI Write Messages, `docs/spec_notes/sec_notes.md` S7). The next key
  is derived in the background; a KEYROLL_REQ waits at the receiver until the previous flow is complete and
  the next key is ready (S6).
* **Key swap** (8.5.7.4.2): every enabled pair's next flow derives from the other master key with epoch 0
  (Attr[0] = 1); a swap asked during a flow applies to the next one.
* **Integrity failure** (8.5.11): the transaction is dropped, the source is marked failed and its later
  transactions are collected and dropped; counted in `auth_fail`.
* **ISOLATE** write responses and traffic to / from accelerators that are not configured pass in clear.

## INC security (CS 8.6)

A switch computes on collective data, so it must see it in clear. Collective traffic is therefore protected
hop by hop, on each accelerator-switch link; all other traffic stays protected end to end between the
accelerators, and the switch passes it on untouched, without having its keys.

```
accelerator a: sec_port                 switch port: sec_port (IS_SWITCH = 1)       crossbars
  unicast      peer resource ─── ciphertext, end to end ──► bypass ──────────────► route
  collective   LNK resource ──── ciphertext, this link ───► decrypt, check ──────► sw_inc / sw_bc (clear)
               LNK resource ◄─── ciphertext, this link ──── encrypt, tag ◄──────── replicas, results
```

* `sec_port` has one more security resource, `LNK`, for the neighbour on the link: INC master keys, IV and
  KDF context with the device type (accelerator / switch) and port of the source (S12), KeyDerive messages
  with Attr[1] (S14). Flows, thresholds, swaps and failure handling are the ones above.
* The switch classifies by command, RspTypeInfo and tag (S13). `ualink_switch` has a `sec_cfg` per port.
* An integrity failure on collective traffic isolates the neighbour in both directions (S15).
* The request and response paths have separate output queues, so a blocked request never holds a response (9.4).

## Verification

| Test | What |
|---|---|
| `test_sec_crypto`, `test_sec_engine` (model) | AES / GCM / KMAC / KDF against published vectors; two model ports end to end, KeyDerive flows, swaps, tampering |
| `test_sec_core` | `sec_aes256`, `sec_kdf`, GF(2^128) and `sec_gcm` against the model (random jobs) |
| `test_sec_port` | `sec_port` RTL between model peers B and C: enc + auth with a swap, auth + PCRC, enc only, tampering -> integrity failure and source stop |
| `test_tl_loop[1]` | TL with AUTH = 1: AuthTags half-flits, tags delivered with their items |
| `test_sec_inc[acc]`, `test_sec_inc[switch]` | one `sec_port` as accelerator or switch port against model peers: collective traffic on the link keys next to end-to-end unicast (bit-exact bypass in the switch), key rolls, a swap; tampering -> isolation in both directions while unicast goes on; INC security off; INC KeyRoll at an accelerator |
| `test_switch_inc_sec`, `test_switch_bc_sec` | four accelerators through a switch with SEC = 1: Collective Primitives / Block Collectives under the link keys next to unicast protected between accelerators and unicast in clear, key rolls and swaps on both kinds of keys |
| `test_station_sec` | two stations (2 ports, SEC = 1) end to end, clean / local fault / lossy links, many KeyDerive flows |
| `test_accel_sec` | two `ualink_accel` over the PMA with FEC errors, configured by firmware through the registers only, a key swap mid-traffic; the status registers agree, the keys read back 0 |

Limitations: at most `GCM_FLIGHTS` = 2 transactions in the GCM engine per direction and port; NPEER = 2 peer
accelerators per port (traffic to others passes in clear and is reported in `SEC_STATUS`). The switch's
security configuration is a port of `ualink_switch`: the switch has no register space of its own.
