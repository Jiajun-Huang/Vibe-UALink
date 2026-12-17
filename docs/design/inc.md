# In-Network Collectives: Collective Primitives (M8)

CS chapter 6, Tables 2-3..2-6, 2-9, 6-1. Interpretations: [inc_notes.md](../spec_notes/inc_notes.md) (I1-I8).
Implementation option (6.7): Collective Primitives (all four commands, every ReduceOp/DataType and RoundMode).
Block Collectives are M9.

## Structure

```
 port g ingress ──┬─ ordinary Request ── Route Table ──► request xbar ──► egress q
                  └─ ReadReduce / Write[Full]Multicast / AtomicNRMulticast ──► xbar port N
                                                                                  │
          ┌──────────────────────────── sw_inc (xbar port N on all three xbars) ◄─┘
          │ accept ► check (Group Table[g], Accelerator ID reg[g], Route Table[g] per member)
          │        ► replicate in member ID order ──► request xbar ──► members
          │ Responses with RspTypeInfo = COLLECTIVE ◄── rd / wr xbars ◄── members
          │ match slot (Requester ID, Tag, rd/wr), member by ingress port; status (Table 6-1)
          │ ReadReduce: store member data ► reduce LANES elements/cycle, ascending ID
          └► one Response to the Requester's port (rd / wr xbar)
```

| Part | File |
|---|---|
| ReduceOp/DataType decode, FP formats, rounding, add / convert / min-max, one-element reduction step | `rtl/inc/inc_pkg.sv` |
| Engine | `rtl/switch/sw_inc.sv` |
| Switch integration (steering, N+1-port crossbars, 4th Route Table lookup, config) | `rtl/switch/ualink_switch.sv` |
| Reference model | `dv/model/ualink/inc/{fp,reduce}.py` |

Parameters: `INC_GROUPS` Group Table entries per port, `INC_SLOTS` Collectives in flight,
`INC_LANES` reduction lanes. Configuration: `cfg_gt_*` (Group Table of a port: valid, mask of radix bits),
`cfg_acc_*` (Accelerator ID register of a port). Status: `inc_coll_cnt`, `inc_abort_cnt`, `inc_stray_cnt`.

## Requirements

| CS | Requirement | Where |
|---|---|---|
| 6.2.1 | Group Table per port, valid + radix-wide mask, indexed by GroupID | `sw_inc` `gtv_q`/`gtm_q` |
| 6.2.1 | Accelerator ID register per port; ReadReduce replicas' SrcPhysAccID from it | `acc_q`, replica build |
| 6.2.1 | TARGET ABORT (ReadReduce: fixed data) for: invalid entry, Requester not a member, < 2 members, bad region, illegal ROPDT / RoundMode | `pre_err`, `S_ERR` |
| 6.2.1 | Replicas routed by the Route Table of the Requester's port (isolation) | 4th lookup, `S_CHECK` |
| 6.2.2 | ASI, Tag, NumBeats, Addr, Cmd, Len (not ReadReduce), MetaData, VC unchanged; DstPhysAccID = GroupID | replica build |
| 6.2.2 | ReadReduce: ReqAttr = 0xFF on replicas, member ReqLen | replica build |
| 6.2.2 | OrigDataError passed to every replica | beats replayed as received |
| 6.2.2 | Track outstanding Responses, reduce, one final Response | slots, `s_pend_q` |
| 6.4 / Table 6-1 | Status reduction (OKAY + X = X, X + X = X, else INC_MIXED) | `st_reduce` |
| 6.4 | Data errors of member data propagate to the reduced beats | `f_em` / `foe_q` (I3) |
| 6.5 | Reproducible: fixed reduction order and SR random from (seed, element, step) | I1, I4 |
| 6.6 / Table 2-5 | All ReduceOp/DataTypes, all RoundModes | `inc_pkg` |
| 9.4 | Requests never block Responses | response side always ready |

## Limits

* One Collective is checked and replicated at a time; `INC_SLOTS` wait for Responses.
* A member's Response is identified by the port it arrives on, so members must sit behind distinct egress
  ports of the Requester's plane (checked: else TARGET ABORT, I8).
* The data store holds 256 bytes per member per slot (`INC_SLOTS` x radix x 2 Kib).
* Reduction: (members + 1) cycles per `INC_LANES` elements.

## Verification

| Test | What |
|---|---|
| `dv/model/tests/test_inc_model.py` | FP16/32/64 add and convert bit-exact against numpy (RNE); every mode within one ulp on the right side for FP32/16, BF16, E5M2, E4M3; FP8 limits; min/max NaN and signed-zero rules; ROPDT table; SR reproducible and unbiased; ReadReduce layout; Table 6-1 |
| `cocotb_inc_alu` (`test_inc_alu`) | `inc_pkg::inc_alu` against the model, every legal ROPDT x RoundMode, 2-6 Ranks, inputs biased to subnormals / overflow / NaN / Inf / zeros: 36 500 reductions per run (seed soaks of 182 500 x 3 clean) |
| `cocotb_switch.inc`, `inc_lossy` (`test_switch[1,2,4]`) | 4 accelerators through the switch: Collectives mixed with ordinary traffic; random ROPDT, RoundMode, seed, region; groups of 2, 3, 4; refused Collectives (invalid group, not a member, single member, illegal ROPDT/RoundMode, misaligned, crossing 256 B); member error statuses giving DECODE_ERROR / TARGET_ABORT / INC_MIXED and data errors; replicas checked at every member; reduced data against the model; multicast and atomic data in every member memory; engine counters |
