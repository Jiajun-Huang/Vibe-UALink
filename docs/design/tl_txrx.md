# M4: TL transmit and receive (RTL)

Spec sections: 5.1 (half-flit formats and sequencing), 5.3 (poison), 5.7 (rate limits), 5.9 (field layouts).
M4 scope: **uncompressed fields, no authentication, no TL flow-control credits, one UALink port (PortID 0)**.
Compression, address caches, FC fields and catch buffers are M5.

## Interfaces

Both blocks use UPLI-shaped payloads (`ualink_pkg::upli_*_t`) on valid/ready streams. The UPLI credit and TDM logic from M3 wraps these streams in a later step; it is not part of the TL core.

| Block | In | Out |
|---|---|---|
| `tl_tx` | `req` + `orig` (local Originator), `rdrsp` beats + `wrrsp` (local Completer) | 64 B flit + M0/M1 bits |
| `tl_rx` | 64 B flit + M0/M1 bits | `req` + `orig` (to the local Completer), `rdrsp` beats + `wrrsp` (to the local Originator), `msg` events, sticky error flags |

## `tl_tx` packing policy (M4)

Each control HF holds **at most one request and two responses**, always uncompressed:

| Sectors | Field |
|---|---|
| 1:0 | response 0 |
| 3:2 | response 1 |
| 7:4 | request |

- Requests are taken in order. Responses come from two queues, read and write, picked round-robin: after a pick from one queue the other is preferred.
- Rate limits (5.7): requests ≤ 4 outstanding, responses ≤ 8 outstanding, with one of each retired per flit. One request per control HF never reaches the request limit; the response limit does apply.
- The data HF order follows the field order: response 0 data, response 1 data, then request data and its byte-enable HF.
- Sequencing is the M2 role state machine: the lower HF is a control slot when at most one data HF is pending (swap rule), and a control HF with no data gets a mandatory NOP upper HF.
- A poisoned beat (`OrigData.Error` or `RdRsp.DataError`) is sent as two Data-Poisoned message HFs (M bit set).
- Byte enables: beat *b* of a request at address *A* fills BE-HF bytes [8k+7:8k], with k = (A[7:6] + b) mod 4 (5.1.1 example: a 64 B write at 128 uses bytes 16–23).
- Fixed values in M4: TL POOL bit = 1, CLOAD/CWAY = 0, AuthTag = 0.
- When nothing is pending and no item is queued, no flit is sent. Rate-limit windows advance per flit sent, as the receiver counts them.
- A new flit is started (its lower HF decided) only while the DL asserts `flit_ready`. A DL that holds the TL off therefore does not freeze queued items into a flit early. The flit-for-flit test relies on this: it preloads the queues with `flit_ready` low.

The Python model of this policy is `ualink.tl.m4.M4Packer`. It plugs into the M2 `TxSequencer`, so the RTL is checked flit for flit against it.

## `tl_rx`

`tl_rx` accepts any legal uncompressed, non-authenticated stream, not just what `tl_tx` produces: up to two requests and four responses per control HF, FC/NOP fields, inserted messages, poison and swaps. It runs the same role state machine as the model and flags:

- a non-zero upper HF where a MANDATORY NOP is required;
- an illegal FTYPE or a misaligned field (Table 5-2);
- compressed fields (not supported until M5);
- a Data-Poisoned message in a control slot, or a half-poisoned beat;
- a source rate-limit violation (5.7).

Request headers and write responses leave when their field is parsed, in wire order. A write's data beats are released only once its byte-enable HF has arrived, because UPLI carries byte enables with every OrigData beat. WriteFull data gets all-ones byte enables. Read-response beats are released as soon as both HFs of the beat are in.

## Throughput (known M4 limitation)

Both blocks handle **one half-flit per cycle**, so a flit takes at least two cycles. `tl_rx` also spends one cycle per field in a control HF, and stalls the flit input (`flit_ready`) while an output is back-pressured. This is enough for functional work. Line rate (one flit per cycle, catch buffers instead of back-pressure) is planned for M5.

## Verification

1. **Tx vs model, flit for flit:** preloaded queues, random mixes of reads, writes, WriteFulls, atomics, read/write responses and poison; `tl_tx` output == `TxSequencer(M4Packer)`, and the Python `RxDecoder` accepts it.
2. **Rx vs model:** flits from the general M2 packer (several requests per HF, responses at any sector, FC fields, messages, poison) into `tl_rx`; UPLI outputs == expected beats.
3. **Accelerator ↔ accelerator loopback:** two `tl_tx`/`tl_rx` pairs back to back. Each side issues random reads and writes; the other side answers from a memory model. Read data and write completions are checked end to end.
4. **Negative Rx tests:** a non-NOP upper HF where a NOP is required, an illegal FTYPE, a misaligned field, a compressed field, poison in a control slot, a rate violation, a message in the swap position, and a half-poisoned beat. Each sets exactly its own error flag.

Results (seed 1):

| Test | Result |
|---|---|
| Tx vs model | 846 flits in 40 preloaded batches, bit-exact; streaming: 1,053 flits decode to the 300 requests / 400 responses sent |
| Rx vs model | 852 flits (250 requests, 300 responses, FC fields, 40 messages, 76 poisoned HFs) |
| Loopback | 300 requests each way, about 970 flits per direction, every read checked against a reference memory |

Command: `pytest dv/vip/tests/test_blocks.py -k tl` (`SEED=n` picks another seed). The loopback bench also decodes each link with the Python RxDecoder, so a failure can be traced to `tl_tx` or `tl_rx`.
