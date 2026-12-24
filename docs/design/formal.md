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
| 4.3 | `*ClkReq` / `*ClkAck` stay up until reset; an Ack answers a Req | `a_conn_hold`, `a_*_ack_needs_req` | proven |
| 4.3 | Ready to latch before raising Ack | `p_orig_ack_ready`, `p_comp_ack_ready` | proven for `ready_i`; the station ties it to 1 |
| 4.3 | The Originator does not wait for the Completer | `p_orig_no_wait` | proven |
| 4.3, 2.7.8 | No credit or beat before the connection is up | `a_cr_needs_conn`, `a_beat_needs_conn` | proven |
| 2.5 | A valid beat's PortID is the TDM phase; Req and OrigData share one phase | detector: `upli_tdm`; senders: `p_tdm`, `p_port` | proven |
| 2.6 | CreditInitDone at least one cycle after the last initial credit, then stays | `a_init_done_after_last`, `a_init_done_hold` | proven |
| 2.6 | The sender waits for more than one consecutive CreditInitDone cycle | `upli_credit_err`: `p_snd_init` | proven |
| 2.6 | Credits never exceed the buffers; no overflow | `p_conserve`, `p_no_overflow`, `upli_in_chan`: `p_err` | proven |
| 2.6 | A credit returns with the VC and Pool of its beat | `upli_in_chan`: `p_playback` | proven |
| 2.6 (implied) | Freed credits do come back | `p_return_live`, within 5 cycles | proven |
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
| 9.4, 9.6 | A crossbar moves each item once, unchanged, packets contiguous | `sw_xbar`: `p_xfer`, `p_one`, `p_data`, `p_contig` | proven for the crossbar only |
| 9.5 | Starvation-free arbitration | `sw_xbar`: `p_fair`, at most N - 1 packets ahead | proven for the crossbar only |
| 9.7 | All entries deny after reset; IDs beyond the table deny | `sw_route_table`: `p_allow` | proven |
| 9.7 | An entry routes to its Station and Port | `p_egress` | proven |
| DL 2.6.4 | A flit is accepted only if good, in sequence, and explicit while ambiguous or in replay | `dl_llr`: `p_enq`, `p_rx_state` | proven |
| DL 2.6.5 - 2.6.7 | Sequence numbers, replay order, Ack / Replay Request, explicit header every 7th flit | `p_src`, `p_seq`, `p_entry`, `p_explicit`, `p_request`, `p_ack` | proven |
| DL 2.6.6.8 | The Ack timeout fires when due | `p_timeout` | proven |
| DL 2.6 | Payload arrives once and in order over a lossy link | `dl_llr_pair`: `p_in_order`, `p_no_ghost` | bounded, 22 cycles from reset |
| DL 2.7.1 | Every transition of one link state machine | `dl_link`: `p_next` | proven, with the interpretations in `dl_notes.md` |
| DL 3.2.4, 3.2.10 | What each codeword carries (PwrDn, Idle, Fault, data) and its control blocks | `rs_tx`: `p_kind`, `p_block`, `p_data` | proven, one and two ports |
| DL 3.3.7 | AM grid; power up through RAMs: 7 counted RAMs, the AM where `am_next_count` says, no data before | `rs_tx`: `p_am`, `p_hold`, `p_count`, `p_target` | proven, one and two ports |
| DL App. B | `tx_pd_group_start` on the first DL flit of each codeword group | `rs_tx`: `p_group` | **known failure, #30**: missed when the last data flit was a whole number of AM periods ago |
| DL 3.2.8 | Data flits reach the DL whole, in order, unchanged; `rx_pd_data_err` exactly on bad ones | `rs_rx`: `p_beat`, `p_err` | proven |
| DL 3.2.6, 802.3 81.3.4 | `link_fault` state diagram | `rs_rx`: `p_link_fault` | **known failure, #29**: the column count does not restart at each sequence |

"A well-formed TL stream" means offsets, Last and NumBeats are consistent at the input of the block. `tl_rx` proves
that its outputs are such a stream (`p_orig`, `p_rdrsp_pos`). "Legal TL traffic" is what a correct TL transmitter
sends within the credits it was given; the harness header lists it. Illegal traffic (#15) and Shared Data Buffer mode
(#26) are outside this proof.

## Not proven

- DL Link Resiliency (`dl_resil`): the rules between the two sub state machines. PCS state machines.
- TL packing (`tl_tx`), UALinkSec control, the INC engines: simulation against the reference model.
- AES-GCM, FEC and floating-point arithmetic: reference model and known answers; poor targets for SMT solvers.
- 2.7.9 ordering end to end, and request-to-response deadlock freedom (2.7.8): need more than one block.

## Notes

- `tl_rx` is proven in groups, one task each. A group may assume earlier groups in the same cycle, but itself and later
  groups only one cycle before. SBY runs `chformal -assume -early`, which can undo such a delay, and then groups assume
  each other in the same cycle and pass whatever the RTL does. `tl_rx.sby` prevents this; keep that line, and check
  every change to the groups with an injected bug.
- Results hold for the parameters in the `.sby` files. Data widths are small where the block never looks at data.
- `sw_xbar` may change `out_data` while `out_valid && !out_ready`: consumers must sample on the handshake only.
- Large `case` statements (such as `req_cmd_data_kind`) become ROMs in Yosys. ROM contents are unconstrained in
  the induction step, which gives false failures (never false passes): run `memory_map -rom-only` after `prep`.
