# Spec reading notes: issues and this project's interpretation

Inconsistencies or unclear points found in UALink Common Spec Rev 2.0, and the interpretation this project uses.
Re-check every item when a new spec revision or errata comes out.

## Field extraction (M1)

| # | Where | Issue | Interpretation |
|---|---|---|---|
| 1 | Table 5-27 vs 5-35 / 5-38 | Table 5-27 lists only FTYPE 0x0..0x5. Table 5-35's header says FTYPE=0x6 but its description says 0x4; Table 5-38's header says 0x7 but its description is the 0x5 text. | The **table headers** win: 0x6 = compressed single-beat BlockRead response, 0x7 = compressed BlockWriteFull / multi-beat BlockRead response. Otherwise these could not be told apart from 0x4/0x5. |
| 2 | 5.9.2 text | "An Uncompressed Requests consists of 2 sectors" | Typo: it means Uncompressed **Response**, 2 sectors. |
| 3 | Table 5-40 vs UPLI *Pool | In TL flow-control fields `t` = 0 means pool, 1 means VC. UPLI ReqPool etc. and the POOL bit of TL request/response fields use 1 = pool, 0 = VC: **opposite polarity**. | Implemented exactly as specified; the two are handled separately and commented in `tl_fc`. |
| 4 | 5.1.1 / Table 5-2 | How a multi-sector field's bits map to sectors is not stated. | Field bits [32i +: 32] go in sector (start + i). FTYPE is the top nibble of the field, i.e. [31:28] of its highest sector. Scanning from sector 7 downward with the Table 5-2 alignment rules gives a unique parse. |
| 5 | Table 2-15 / 2-18 | RdRspTypeInfo / WrRspTypeInfo value b'01 is reserved. | Not defined in the enum; treated as a protocol error on receipt (M7 RAS). |
| 6 | Table 5-29 CLOAD | Says "ReqAddr[56:20] (ADDR[54:18])". | Each address-cache entry is 37 bits and caches a 1 MB region; a compressed request's ADDR carries only ReqAddr[19:6]. |

## Naming

- UPLI `RdRspTypeInfo` / `WrRspTypeInfo` are called `rsp_type` in generated code, because `type_info` is a C++ keyword and Verilator reports SYMRSVDWORD.
- Other UPLI signals are converted from CamelCase to snake_case, e.g. `SrcPhysAccID` becomes `src_phys_acc_id`.

## TL reference model (M2)

These notes are in English from here on.

### Spec gaps: the spec does not say, so the model picks

| # | Where | What is missing | Choice in `dv/model/ualink/tl` |
|---|---|---|---|
| 10 | 5.3 | 5.3 says poison replaces data HFs "in pairs per 64 B beat". It does not say what a receiver does when only one HF of a beat is poisoned. | The Rx raises a protocol error. Poisoned payload is modelled as 0. |
| 11 | 5.1.2 | Messages delay sequencing, with two listed exceptions. Nothing covers a message landing where the swapped final data HF or the AuthTags HF must go. Both of those positions are fixed by other rules. | The message may not take that slot. The Tx sequencer defers it by one HF. |
| 12 | 5.1.1 auth | The AuthTags HF holds up to four 8-byte tags. Neither the byte position of each tag nor the value of unused slots is given. | Tag *i* (the *i*-th request/response, counted from the low sector) is in bytes [8i+7:8i]. Unused slots must be 0. |
| 15 | 5.6 | CLOAD/CWAY tell the Rx which way was loaded. How the Tx chooses that way is implementation-defined. | Round-robin per row. The Rx just follows CLOAD/CWAY. |
| 17 | 5.3, 5.6 | "The Rx TL interface on which the error occurs stops forwarding all received TL Flits after an error is detected." Not said: what happens to items received before the bad flit and still queued, to items received in part, and how the Rx starts again. | `tl_rx` stops completely, for every `err` bit: from the cycle after the detection no request, data beat, response, message or credit leaves, whether it was received before or after the error. A queue overflow or a lost header leaves later queue entries in doubt, a request received without all its data cannot be completed, and 5.3 rules out poisoning as the remedy, so there is no safe set to let through. A burst already started on UPLI ends early (CS 3.1.3 item 5). Only reset restarts it. The Tx direction of the TL is not stopped by `tl_rx`; the station does that with Drop Mode (ras_notes A10). A link reset is such a reset too (ras_notes A11). |
| 18 | 5.8 | Shared Data Buffer mode lets the peer spend the pool data credits of either class on either kind of data. The receiver cannot see which class a beat was paid from, and the spec does not say to which class its credit goes back. | The credit goes back to the class of the data that was held. The sum over both classes stays what was advertised, and in this mode only the sum limits the peer. `tl_rx` sizes both data buffers for the sum (`REQ_DATA + RSP_DATA`), which is simple but takes twice the storage of one shared memory; the parameter is off by default and no top level sets it. More beats than the sum are an overflow error. |

### Implied: derived from the example tables rather than stated

| # | Where | What had to be derived | Rule used (checked against the tables) |
|---|---|---|---|
| 7 | 5.1.1 swap rule | The swap rule is described by example. The precise condition is not stated. | The lower HF is a control slot whenever 0 or 1 data HFs are pending. With 1 pending, the final data HF goes to the upper HF. Tx and Rx share this state machine (`stream.py`). |
| 13 | 5.4 | The text doesn't say what counts as "data" in the efficiency figures. | Only data and atomic-operand HFs count. Byte enables, AuthTags, control and NOP HFs are overhead. This gives 88.89 / 92.31 / 94.12 / 95.24 %. |
| 14 | 5.7 | Items retire "one per flit", but the text doesn't say whether that happens before or after the current flit issues. | The decrement (floor 0) happens before the current flit issues. Only this order reproduces the Req Cnt columns of Tables 5-24 and 5-25. |

### Model decisions: the spec is clear, recorded for readers of the code

| # | Topic | Note |
|---|---|---|
| 8 | Atomics | Operands are labelled `OP0`/`OP1` (one 64 B beat), followed by one byte-enable HF, as in Table 5-8. Atomics are never compressible (Table 5-33). |
| 9 | Byte enables | Derived from the command class: Write, WriteMulticast, VDC writes and atomics carry byte enables. WriteFull variants and UPLI Write Messages do not. |
| 16 | Compressed responses | They carry no SrcAccID (Tables 5-34..5-38). The decoded response has `src = 0`. |
