# M5: TL flow control, compression, address caches, line rate

Spec sections: 5.4 (efficiency), 5.5–5.6 (address caches), 5.7 (packing limits, catch buffers), 5.8 (flow control), 5.9 (fields).
This note builds on M4 (`tl_txrx.md`). Authentication stays out of scope (M8).

## Blocks

```
ualink_tl                      one TL instance
 ├─ tl_tx    UPLI -> flits     packer, Tx address cache, TL credit counters, FC field generation
 └─ tl_rx    flits -> UPLI     decoder, Rx address cache, header queues, data buffers, credit returns
     fc_add  : credits the peer granted (decoded FC fields)        tl_rx -> tl_tx
     cr_ret  : credits freed as UPLI drains the Rx buffers         tl_rx -> tl_tx
```

## `tl_tx` packing policy

`tl_tx` implements the M2 packer `TlTxPacker` with
`PackerConfig(rsp_in_order=True, send_init=True)` (compression and address caches on), with `TxCredits` gating. It is checked flit for flit against that model.

At each control slot, in this order:

1. **Init message.** After reset the credit-return counters hold the Rx capacities, and they leave as FC fields. The first control slot after the initial credits carries the Initial-Credit-Release-Complete message, even if more credits were freed meanwhile; no request or response leaves before it (CS 5.8). Its payload bit 0 is 1 only in Shared Data Buffer mode.
2. **Requests**, in order, at ascending sectors. Stop at the first request that cannot be placed. A request can't be placed when:
   - the rate limit is reached (4 outstanding);
   - the cap is reached (2 uncompressed / 4 compressed);
   - the 2-sector reserve kept for waiting responses would be broken;
   - credits are short;
   - no sector is left.

   A request is compressed (2 sectors) when Table 5-32 allows it and its `ReqAddr[56:20]` hits in the Tx cache. Otherwise, if the command has a compressed form, it is sent uncompressed with `CLOAD=1` into the round-robin victim way. Later requests in the same control HF see that load.
3. **Responses**, in arrival order (read and write responses share one queue). Each goes to the first free legal position: compressed (1 sector) when the status is OKAY, else uncompressed (2 sectors). A read response must also sit above the previous read response of the same control HF: read data leaves one in-order FIFO, so wire order must equal arrival order. Write responses may fill gaps below, so the receiver can see two write responses swapped (5.7 allows any response order). Stop at the first response that doesn't fit: no response is skipped. Limits: 8 outstanding, caps of 8 compressed / 4 uncompressed.

   The request loop leaves 2 sectors for waiting responses, or 3 once 8 or more are waiting (`rsp_backlog=8` in the model). Without the third sector, a 1:1 mix of compressed 256-byte requests and responses packs 3 requests + 2 responses per control HF and the responses pile up; reads then reach only 16/17 = 0.941. With it the packer alternates (3, 2) and (2, up to 4), about 21 data HFs per control HF.
4. **FC fields** fill the free sectors that remain. A stream of items must not starve them (CS 2.7.8, 9.5: without Response credits the peer's responses are stuck), so both item loops leave room: one sector once half of the pool credits this TL advertised for a class are waiting, and one for every field to send when a credit has waited through `FC_WAIT` = 4 control HFs (`fc_low`, `fc_wait` in the model). Field *i* carries, for each class, that class's *i*-th non-zero key in the order pool, VC0..VC3: at most 7 CMD credits or 31 data credits per field.

**Credits (5.8).** An item needs one CMD credit, plus one data credit per 64-byte beat, all of the same kind. A VC credit of the item's VC is used when there are enough of them; otherwise pool credits. The item's POOL bit records the choice.

**Address cache.** 4 ways, with `2**ROW_BITS` rows indexed by `DSTACCID mod rows`. Both ends of a link must use the same `ROW_BITS`. The full spec size is `ROW_BITS = 10`.

**Line rate.** A converter turns data segments into HFs: one or two beats per cycle (two only within a segment without byte enables, using the source FIFO's look-ahead entry), or one byte-enable HF. A flit takes its data HFs from a small HF queue, or straight from the converter in the same cycle (bypass). A control HF decided with nothing pending takes its first data HF directly from the source FIFO head; the converter then sends only the upper half of that beat. Without the two-beat step, every half-beat realignment (after a swap or a fast first HF) cost a cycle, because the input arrives at exactly one beat per cycle; with it the queue builds slack while control HFs go out. Measured: 1.000 flit/cycle on the table streams. A write with byte enables still costs about one extra cycle per request.

**Interface changes from M4.** `tl_tx` gains `fc_add` / `cr_ret`. `tl_rx` has no flit back-pressure (`flit_ready` is tied to 1), reports up to two messages per flit (`msg_valid[1:0]`, `msg_hf[1:0]`), and adds `fc_add`, `cr_ret`, `peer_init_done` and two error bits: 8 overflow, 9 FC OR rule. Bit 2 is now an empty-cache hit, not "compressed field".

## `tl_rx`

- **No back-pressure on flits** (5.7: the receiver must keep up). A whole control HF is decoded in one cycle: up to 4 requests, 8 responses and 8 FC fields.
- **Rx address cache.** Uncompressed `CLOAD=1` requests load it; compressed requests read it, seeing loads made earlier in the same control HF (Table 5-23). A compressed request that hits an empty entry is a protocol error.
- **Catch buffers.** The spec's catch buffers (4 request / 8 response entries, shifting one per flit) are folded into multi-write header queues. These take all fields of a control HF in one cycle, so no separate catch stage is needed. The source rate limits are still checked.
- **Data.** Data HFs are classified on arrival and walked through the item segments at 2 HFs per cycle, then written into a request-data buffer and a response-data buffer (one 64-byte beat per entry). Write beats wait in the buffer until their byte-enable HF patches them in.
- **Credits.** Queue and buffer sizes are the credits advertised at reset (all pool credits): `REQ_Q`, `RSP_Q`, `REQ_DATA`, `RSP_DATA`. As UPLI takes an item, one credit of the same kind (pool or VC, as recorded from the item's POOL/VCHAN) goes back through `cr_ret`. A write that would overflow a queue or buffer means the peer broke the credit rules: it sets an error flag.
- **Errors are fatal** (5.3). Any `err` bit stops the receiver from the next cycle until reset (a link reset counts, ras_notes A11): nothing more leaves, no item, beat, message or credit, and later flits are ignored (tl_notes 17). The station also enters Drop Mode (ras_notes A10).
- **Credits.** Queue and buffer sizes are the credits advertised at reset (all pool credits): `REQ_Q`, `RSP_Q`, `REQ_DATA`, `RSP_DATA`. As UPLI takes an item, one credit of the same kind (pool or VC, as recorded from the item's POOL/VCHAN) goes back through `cr_ret`. With `SHARED_DATA_BUF = 1` (5.8) both data buffers hold `REQ_DATA + RSP_DATA` beats, since the peer may use all data credits for one kind (tl_notes 18). A write that would overflow a queue or buffer means the peer broke the credit rules: it sets an error flag.
- **Outputs.** Requests leave in order on the Req channel; OrigData beats leave once committed. Responses leave in wire order, one per cycle, split onto RdRsp / WrRsp. Compressed responses carry no SrcAccID; Table 5-30 says to drive it as 0.

## Verification

1. `tl_tx` vs `TlTxPacker` flit for flit: preloaded batches, with peer credits (pool backstop plus random VC credits) and credit returns driven before each batch. Cache state carries across batches, so hits, misses and evictions all occur.
2. `tl_tx` streaming: random timing; the Python `RxDecoder` checks the stream and recovers the items.
3. `tl_rx` vs `RxDecoder`: streams from the general packer, with compressed fields, cache loads, FC fields, messages and poison, plus negative tests.
4. Loopback of two `ualink_tl` instances with small buffers, so credits throttle traffic. Random reads/writes both ways with end-to-end data checks; each link is also decoded by the model.
5. Efficiency (5.4): steady streams matching Tables 5-17 to 5-22 must reach at least the efficiency the table shows, at about one flit per cycle.

## Results (seed 1; seeds 2-4 also pass)

| Check | Result |
| --- | --- |
| `tl_tx` vs `TlTxPacker` | 714 flits bit-exact over 40 preloaded batches; 101 of 194 requests compressed, 100 credit returns, init message |
| `tl_tx` streaming | 1000 flits decode to 300 requests / 400 responses under credit back-pressure |
| `tl_rx` vs `RxDecoder` (closed credit loop) | 873 flits, 370 compressed fields, 40 messages, 52 poisoned HFs, 120 FC credits; every credit returned |
| `tl_rx` errors | 10 directed cases, each sets exactly its bit |
| loopback, 4-entry Rx buffers | 300 requests each way in 1946 cycles (M4: 3991), about 500 compressed fields per direction |
| Table 5-18 (WriteFulls) | steady-state efficiency 0.9542, 1.000 flit/cycle |
| Table 5-20 (Reads) | 0.9552, 1.000 flit/cycle |
| Table 5-22 (mixed) | 0.9560, 1.000 flit/cycle |

The table value for all three is 1280/1344 = 0.9524. Steady state leaves out the first and last 5 % of the flits (cache load, credit init, and the response tail at the end of a finite run).
