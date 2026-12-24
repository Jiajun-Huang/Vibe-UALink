# Formal proofs and what they show

`make formal` runs every `flows/oss/formal/*.sby` (SymbiYosys, yosys-slang, Bitwuzla). `prove_*` tasks are
unbounded proofs by k-induction for the listed parameters; `cover_*` tasks show that the interesting cases are
reachable, so the proofs are not vacuous. Spec = UALink Common Specification 2.0; "DL" = DL/PL Specification 2.0.

Rules for a new proof:

- Write the property from the spec clause and the wires, not from the RTL. RTL internals appear only in helper
  invariants (`h_*`); a proof result rests on the `p_*` and checker (`a_*`) assertions.
- Every `assume` is a rule of the other side of the interface. It is stated in the harness header.
- Break the RTL on purpose and check that the proof fails on the expected property.

## Spec clause to property

| Spec | Rule (short) | Property | Status |
|---|---|---|---|
| 4.1 | No `*ClkReq` in the first cycle after reset | `upli_conn`: `a_req_after_reset` | proven |
| 3.1.3, 3.1.4.3 | Drop Mode and a link reset cut no write and no Read Response burst | `tl_link_reset`: `p_pair`, `p_whole`, `p_rd_*`, `p_whole_wr`, `p_beats`, `p_burst` | proven for the gates around the TL only; a data beat the source never sends is assumed away |
| 4.3 | `*ClkReq` / `*ClkAck` stay up until reset; an Ack answers a Req | `a_conn_hold`, `a_*_ack_needs_req` | proven |
| 4.3 | Ready to latch before raising Ack | `p_orig_ack_ready`, `p_comp_ack_ready` | proven for `ready_i`; the station ties it to 1 |
| 4.3 | The Originator does not wait for the Completer | `p_orig_no_wait` | proven |
| 4.3, 2.7.8 | No credit or beat before the connection is up | `a_cr_needs_conn`, `a_beat_needs_conn` | proven |
| 2.5 | A valid beat's PortID is the TDM phase; Req and OrigData share one phase | detector: `upli_tdm`; senders: `p_tdm`, `p_port` | proven |
| 2.6 | CreditInitDone at least one cycle after the last initial credit, then stays | `a_init_done_after_last`, `a_init_done_hold` | proven |
| 2.6 | The sender waits for more than one consecutive CreditInitDone cycle | `upli_credit_err`: `p_snd_init` | proven |
| 2.6 | Credits never exceed the buffers; no overflow | `p_conserve`, `p_no_overflow`, `upli_in_chan`: `p_err` | proven |
| 2.6 | A credit returns with the VC and Pool of its beat | `upli_in_chan`: `p_playback` | proven |
| 2.6 (implied) | Freed credits do come back | `p_return_live`, within 5 cycles, whatever the other VCs do | proven |
| 2.6 | Pool only, VC only or both; each VC has its own count | `upli_credit`, `upli_credit_err`, `upli_in_chan` with free counts | proven for every VC, see below |
| 2.6 | A beat on a VC without buffers or credits is flagged, dropped, and disturbs no credit count | `p_rcv_err`, `p_rcv_ev`, `p_rcv_no_bufs`, `p_err_ev`, `p_rcv_conserve`, `upli_in_chan` `ill` tasks | proven |
| 2.6 | A VC with credits of its own does not use the pool | `upli_out_req`, `upli_out_rsp`: `p_pool_last` | proven |
| 2.6, 2.7.8 | No beat without a credit | `a_beat_has_credit` on `upli_out_req`, `upli_out_rsp` | proven |
| 2.7.8 | A Write / Atomic leaves with its first data beat, holding all its credits | `p_wr_first`, `p_wr_credits` | proven |
| 2.7.8 | OrigData contiguous, ascending offset, Last on the final beat | `p_contig`, `p_last` | proven, given a well-formed TL stream |
| 2.7.8 | No Write / Atomic during another one's data; Reads may | `p_wr_first`, `p_progress` | proven |
| 2.7.8 | Multi-beat RdRsp contiguous, ascending, Last on the final beat | `upli_out_rsp`: `p_start`, `p_contig`, `p_last` | proven, given a well-formed TL stream |
| 2.7.8 | WrRsp and RdRsp beats are not blocked | `p_wr_exact`, `p_rd_progress` | proven for the send side: no blocking of one by the other |
| 5.1, 5.9 | Every request and response leaves the TL once, in order, with the fields of Tables 5-29 to 5-39 | `tl_rx`: `p_req`, `p_wrrsp`, `p_rdrsp`, `p_none` | proven for legal TL traffic, with and without AUTH |
| 5.1.1, 5.3 | Every data beat goes to its own request or response, with its byte enables and poison | `p_orig`, `p_data_*`, `p_rdrsp_pos` | proven for legal TL traffic |
| 5.8 | Each item and beat taken returns one credit, with its class, VC and Pool | `p_cr_num`, `p_cr_key` | proven for each VC, class and the pool |
| 5.8 | FC fields and messages reach the Tx side; legal traffic raises no error | `p_fc`, `p_msg`, `p_err` | proven |
| 5.8 | An item uses credits of its own VC, or of the pool as its POOL bit says, and never more than granted | `tl_tx_credit`: `p_spend`, `p_spend_sh` | proven for each VC, class and the pool |
| 5.8 | Freed credits go back once, in at most one FC field per class and VC; none is lost | `p_return`, `p_no_lost` | proven for each VC, class and the pool |
| 5.8, 9.5 | A freed credit is returned, whatever else is sent | `p_fair`, within 5 control Half-Flits | proven for each VC, class and the pool; the spec gives no number |
| 9.4, 9.6 | A crossbar moves each item once, unchanged, packets contiguous | `sw_xbar`: `p_xfer`, `p_one`, `p_data`, `p_contig` | proven for the crossbar only |
| 9.5 | Starvation-free arbitration | `sw_xbar`: `p_fair`, at most N - 1 packets ahead | proven for the crossbar only |
| 9.7 | All entries deny after reset; IDs beyond the table deny | `sw_route_table`: `p_allow` | proven |
| 9.7 | An entry routes to its Station and Port | `p_egress` | proven |
| DL 2.6.4 | A flit is accepted only if good, in sequence, and explicit while ambiguous or in replay | `dl_llr`: `p_enq`, `p_rx_state` | proven |
| DL 2.6.5 - 2.6.7 | Sequence numbers, replay order, Ack / Replay Request, explicit header every 7th flit | `p_src`, `p_seq`, `p_entry`, `p_explicit`, `p_request`, `p_ack` | proven |
| DL 2.6.6.8 | The Ack timeout fires when due | `p_timeout` | proven |
| DL 2.6.6.11 | A flit created at a folded width is followed by a NOP when it is replayed at full width | `dl_llr`: `p_pace`, `p_src`, `p_seq` | proven |
| DL 2.6 | Payload arrives once and in order over a lossy link | `dl_llr_pair`: `p_in_order`, `p_no_ghost` | bounded, 22 cycles from reset |
| DL 2.7.1 | Every transition of one link state machine | `dl_link`: `p_next` | proven, with the interpretations in `dl_notes.md` |
| DL 3.2.4, 3.2.10 | What each codeword carries (PwrDn, Idle, Fault, data) and its control blocks | `rs_tx`: `p_kind`, `p_block`, `p_data` | proven, one and two ports |
| DL 3.3.7 | AM grid; power up through RAMs: 7 counted RAMs, the AM where `am_next_count` says, no data before | `rs_tx`: `p_am`, `p_hold`, `p_count`, `p_target` | proven, one and two ports |
| DL App. B | `tx_pd_group_start` on the first DL flit of each codeword group | `rs_tx`: `p_group` | proven on a small configuration (AM period 4, groups of 2) |
| DL 3.2.8 | Data flits reach the DL whole, in order, unchanged; `rx_pd_data_err` exactly on bad ones | `rs_rx`: `p_beat`, `p_err` | proven |
| DL 3.2.6, 802.3 81.3.4 | `link_fault` state diagram | `rs_rx`: `p_link_fault` | proven |

"A well-formed TL stream" means offsets, Last and NumBeats are consistent at the input of the block. `tl_rx` proves
that its outputs are such a stream (`p_orig`, `p_rdrsp_pos`). "Legal TL traffic" is what a correct TL transmitter
sends within the credits it was given; the harness header lists it. What `tl_rx` does after an Rx error, and a `tl_rx`
that advertises Shared Data Buffer mode, are outside this proof (tested in `test_blocks.py`).

## UPLI credits: which VC configurations are proven

The buffer counts enter the receive side only as reset values. The `any` tasks therefore start in the reset state with
a free constant count for each of the 4 ports and 5 classes (VC 0..3, pool). A VC that `NUM_VC` leaves out is a VC with
count 0, so one proof covers `NUM_VC` 0..4, pool only, VC only, mixed, and counts that differ per port and per VC. The
`vcN` tasks prove, per fixed configuration, that a reset gives exactly that state (`p_reset`).
The `tabN` tasks do so for two `BUFS` tables with different counts on every port and VC. They switch off the
`MIN_BEATS` check of `upli_in_chan`, which only rejects tables at elaboration.

| Block | Free counts (`any`) | Fixed configurations |
|---|---|---|
| `upli_credit` (sender + receiver) | every count 0..15 (4-bit counters) and 0..255 (8-bit, as in the station), per port and class | `NUM_VC` 0..4 with pool + VC; 1..4 VC only; 4 pool only; 2 uneven tables |
| `upli_credit_err` (illegal traffic) | the same | the same |
| `upli_in_chan` | every mix that fits a FIFO of 2, 4, 8 (2 ports), 8 (1, 2, 4 ports) or 16 (1 port, 8-bit counters); with illegal beats: FIFO of 8, 1, 2 and 4 ports | the same |
| `upli_out_req`, `upli_out_rsp` | every VC on every beat; the peer returns any credits up to 15 per port and class, or none for some VC | 1, 2 and 4 ports |

Not vacuous: covers show, for every class with buffers, that all its buffers fill and that a credit comes back after the
initial release. In the `any` task they also show it for each class as the only one with buffers, and while all other
classes of the port are full.

By design, not a proof gap:

- Each port and channel is one in-order stream, on the send side (`upli_out_*`) and on the receive side (`upli_in_chan`
  has one FIFO per port). A beat that waits for a credit or for the TL blocks the beats behind it, also on other VCs.
  VCs are separate credit accounts, not separate queues. Ports, and the Request and Response channels, do not block
  each other.
- An illegal beat is dropped and flagged (`err_ev`, then `err`); the channel goes on with right counts and order.

Not covered: `upli_in_chan` with a FIFO larger than 16; liveness of the whole loop when the owner never frees a buffer.

## Not proven

- DL Link Resiliency (`dl_resil`): the rules between the two sub state machines. PCS state machines.
- TL packing (beyond the credits of `tl_tx`), UALinkSec control, the INC engines: simulation against the reference model.
- AES-GCM, FEC and floating-point arithmetic: reference model and known answers; poor targets for SMT solvers.
- 2.7.9 ordering end to end, and request-to-response deadlock freedom (2.7.8): need more than one block.

## Notes

- `tl_rx` is proven in groups, one task each. A group may assume earlier groups in the same cycle, but itself and later
  groups only one cycle before. SBY runs `chformal -assume -early`, which can undo such a delay, and then groups assume
  each other in the same cycle and pass whatever the RTL does. `tl_rx.sby` prevents this; keep that line, and check
  every change to the groups with an injected bug.
- `tl_tx_credit`: the request and response queues are cut and replaced by what `p_ent_*` proves at their inputs; that
  they keep order and contents is `ualink_mfifo`'s proof. The proof has no AUTH mode, and does not check
  that Requests wait for Initial Credit Release Complete (`test_tl_init_order` does).
- Results hold for the parameters in the `.sby` files. Data widths are small where the block never looks at data.
- `sw_xbar` may change `out_data` while `out_valid && !out_ready`: consumers must sample on the handshake only.
- Large `case` statements (such as `req_cmd_data_kind`) become ROMs in Yosys. ROM contents are unconstrained in
  the induction step, which gives false failures (never false passes): run `memory_map -rom-only` after `prep`.
