# M3: UPLI connection, TDM and credit flow control (RTL)

Spec sections: 2.5 (TDM), 2.6 (credits), 2.7.8 (channel rules), 4.1 (reset), 4.3 (connection handshake).

## Blocks (`rtl/upli/`)

| Module | Side | Function |
|---|---|---|
| `upli_conn` | either | One side of the connection handshake (`*ClkReq`/`*ClkAck`). Gives `credit_en` (our outbound interface is connected, so we may send credits) and `beat_en` (both directions are connected, so beats may flow). |
| `upli_credit_sender` | channel sender | Holds the credits the peer released, per port: one pool counter and one counter per VC. Watches `CreditInitDone` until it has been high for `INIT_HOLD` (>1) consecutive cycles, then ignores it (2.6). Spends one credit per issued beat. |
| `upli_credit_receiver` | channel receiver | Releases the initial credits (pool + per-VC buffer counts of each port), then raises `CreditInitDone` at least one cycle after the last release. Afterwards it returns a credit for every freed buffer, coalescing up to 4 per return (`Num+1`). It also tracks granted-but-unused credits and flags any beat that arrives without one. |
| `upli_tdm` | either | TDM phase tracker and checker. The first valid beat locks the phase. From then on, every valid beat must carry the current phase in its PortID. For Req and OrigData, the Req channel locks the phase and OrigData is checked against it. |

All signals are synchronous to `clk`. Reset is active-low and synchronous (`UPLIReset_N`). Credit-return outputs are registered.

## Interface choices

- Credit-return buses use the spec shapes: `vld[3:0]`, `pool[3:0]`, `vc[3:0][1:0]`, `num[3:0][1:0]` and `init_done[3:0]`, with one entry per port. Credit-return signals are not TDM'd (2.6).
- Pool polarity is the UPLI one: `pool = 1` means a pool credit. This is the opposite of the TL FC field `t` bit (see tl_notes #3).
- Each port returns at most one (pool or VC) credit group per cycle; this is a limit of the spec signal set. The receiver arbitrates pool first, then VCs round-robin.
- Coalescing (Num > 0) matters mostly during initial release. After init, a port frees at most one buffer per cycle and returns one group per cycle, so returns normally carry one credit each. Formal `c_return` / `c_coalesce` covers show both cases are reachable.
- The sender exposes its counts. The caller checks for enough credits before issuing a multi-beat request (a write needs 1 Req credit plus N OrigData credits, per 2.7.8).

## Buffers per port and per VC

Credits are per port and per channel, and the receiver releases as many as it has buffers for each VC and for the
pool (2.6). Nothing in 2.6 asks for equal counts, so each inbound channel takes a table of its own,
`upli_bufs_t` in `rtl/common/upli_cfg_pkg.sv`: `BUFS[port][class]`, class 0..3 = that VC, 4 = pool.

| Level | Table | Scalar form (same on every port) |
|---|---|---|
| `upli_credit_receiver`, `upli_in_chan` | `BUFS` | `POOL_BUFS`, `VC_BUFS`, `NUM_VC` |
| `ualink_station`, `_rs`, `_phy`, `ualink_accel` | `UPLI_REQ_BUFS`, `UPLI_ORIG_BUFS`, `UPLI_RD_BUFS`, `UPLI_WR_BUFS` | `UPLI_<CH>_POOL`, `UPLI_<CH>_VC`, `UPLI_NUM_VC` |

The default of a table is built from the scalars, so a design that sets only those is unchanged; a table that is
given replaces them. `upli_bufs_same(pool, vc, num_vc)` builds the uniform table, and single entries can be written
as `'{...}` patterns or changed in a constant function. `upli_in_chan` gives every port a FIFO of its own total,
rounded up to a power of two.

Elaboration fails when
- an entry does not fit `CNT_W` bits, or
- a port in use has no credits at all, or
- on a port in use, pool + VC credits of a supported VC are below `MIN_BEATS`. A port supports the VCs that have VC
  credits, and all of VCs 0..`NUM_VC`-1 if it has pool credits; a VC without either is simply not supported there (2.6), and the
  peer must not use it on that port. The sender needs credits for a whole transfer before it starts (2.7.8), so
  a supported VC with fewer would wait forever. `ualink_station` sets
  `MIN_BEATS` = 4 for OrigData and RdRsp (256 bytes) and 1 for Req and WrRsp. A Completer could answer
  reads in single-beat mode with fewer RdRsp credits, but the receiver cannot make it choose that mode.

**A VC in use needs credits along the whole path.** The check above sees one channel of one station. A Response
uses the VC of its Request, so traffic on a VC of port p passes four sets of UPLI buffers:

| Step | Channels | Buffers of |
|---|---|---|
| Request enters | Req, and OrigData for writes and atomics | the station of the requesting accelerator |
| Request leaves | Req, and OrigData for writes and atomics | the accelerator at the other end |
| Response enters | RdRsp or WrRsp | the station at the other end |
| Response leaves | RdRsp or WrRsp | the requesting accelerator |

A VC that carries reads and writes in both directions therefore needs credits (its own or pool) on all four
channels, in the station and the accelerator at both ends of the link. If one is missing, the traffic on that VC
waits there forever, and nothing reports an error. The integrator has to check this.

The sender side needs no configuration: `upli_credit_sender` counts what each port was given, and `upli_out_req` /
`upli_out_rsp` compare a transfer only with the counts of its own port and VC. The peer's buffers have the
same `MIN_BEATS` need, which cannot be checked at elaboration.

Tests: `test_upli_credit[port]`, `test_upli_in_chan_port_bufs` (exact release, every buffer filled, full return),
`test_upli_in_chan_param_checks` (elaboration errors), `UpliPortCreditTest` (VIP) and
`test_station_port_credits` (two stations, both directions, different tables on every channel and port on the
station and the accelerator side). The VIP checks each initial release against the buffers (UPLI-CR-5).

## Assertions

Immediate assertions sit in clocked blocks under `ifndef SYNTHESIS`. They are checked in Verilator simulation (`--assert`) and proven with SymbiYosys (`read -formal`).

- The sender never issues a beat without a credit, or before initial credit release is complete.
- Sender counters never overflow.
- The receiver never releases a credit before `credit_en`. `CreditInitDone` never deasserts, and is never set in the same cycle as a credit release that is part of the initial set.
- `*ClkReq`/`*ClkAck` never deassert before reset. An ack is given only for a request. `*ClkReq` is not asserted in the first cycle after reset.
- TDM: valid beats match the locked phase.

## Formal proof (`flows/oss/formal/upli_credit.sby`)

A sender and a receiver are wired back to back. Beats and buffer frees are unconstrained, except that the harness only lets the sender issue when it reports a credit, and only frees buffers that are occupied. k-induction proves:

1. **No overflow:** buffer occupancy per (port, pool/VC) never exceeds the buffer count.
2. **Conservation:** sender credits + credits in flight on the return bus + receiver pending returns + occupancy == buffer count.
3. The receiver's "beat without credit" error never fires.
4. `a_pending_picked`: whenever a credit is pending, the return arbiter selects a class (added in M6 after
   the station test found VC 3 starved by a 3-bit round-robin index; see `docs/design/dl_station.md` section 7).

5. `p_return_live`: once the interface is connected, a pending credit is on the return bus within 5 cycles.
   Conservation alone also holds for a receiver that never returns anything.

The proof runs with `NUM_VC` = 2 and 4. With 2, VC 3 never has a credit, so the VC 3 starvation bug above is
invisible; with 4 (the station default) reintroducing it fails the proof.

What this proof assumes: the harness issues a beat only when the sender reports a credit. The station's issuing
logic is proven to do so in `upli_out_req.sby` and `upli_out_rsp.sby`. `formal.md` maps spec clauses to proofs.

## Formal proof of the error detectors (`upli_credit_err.sby`)

`upli_credit.sby` drives only legal traffic, so it cannot tell a working `err` from one tied to 0. Here the
sender and the receiver are separate, with free inputs: beats without a credit, early beats, a glitching
`CreditInitDone`, too many returned credits. Against references built from the interface wires, k-induction
proves per port that the sender's `init_complete` needs `INIT_HOLD` consecutive `CreditInitDone` cycles, and
that each `err` is set exactly when a violation was seen. A credit returned in the same cycle as a beat counts
for that beat (`upli_credit_chk` is stricter).

## Formal proofs of the connection and TDM (`upli_conn.sby`, `upli_tdm.sby`)

`upli_conn.sby`: an Originator side (`WAIT_FOR_PEER = 0`) and a Completer side (`WAIT_FOR_PEER = 1`) back to
back, with `upli_conn_chk` on the wires, free start / ready inputs. k-induction proves the checker's rules
(sticky Req / Ack, no Req in the first cycle after reset, an Ack only answers a Req), that `credit_en` /
`beat_en` follow the wires and agree on both sides, that the Completer only asks once the Originator half is
up, that Ack waits for the local ready and Req for the local start, that the Originator never waits for the
Completer, and that with start and ready held from reset both halves are up within 5 cycles.

`upli_tdm.sby`: `upli_tdm` against a reference written from the TDM rules (the first lock beat fixes the
phase, it then advances modulo the bifurcation, any mismatched PortID is a sticky error). k-induction proves
`locked`, `err`, and the phase (until the first error) equal the reference every cycle.

Simulation: `dv/vip/tests/blocks/blk_upli_credit.py` (connection orders, initial release, random traffic,
reset mid-stream, beat without credit, TDM) at three parameter sets, through `test_blocks.py`.
