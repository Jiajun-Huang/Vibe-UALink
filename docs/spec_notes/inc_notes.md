# INC interpretation notes (CS chapter 6, Tables 2-3..2-6, 2-9, 6-1)

Where the Common Spec leaves a choice open or is inconsistent, this is what the model (`dv/model/ualink/inc`)
and the RTL do.

**I1 Reduction order.** 6.5 asks for a fixed reduction order. The switch reduces the Ranks of a ReadReduce in
ascending Physical Accelerator ID: acc = x[r0]; acc = f(acc, x[r1]); ... It buffers all Ranks' data and
reduces after the last Read Response, so arrival order never matters.

**I2 Table 2-5, 0x70-0x73.** The table lists 0x70 FP8maximumNumber/E5M2, 0x71 FP8minimumNumber/E4M3,
0x72 FP8minimumNumber/E5M2, 0x73 FP8minimumNumber/E4M3 (0x71 and 0x73 identical, no maximumNumber/E4M3).
Following the pattern of 0x6C-0x6F: 0x70 maximumNumber/E5M2, 0x71 minimumNumber/E5M2,
0x72 maximumNumber/E4M3, 0x73 minimumNumber/E4M3.

**I3 ReadReduce layout.** The Requester's ReqAddr A and ReqLen L give the output: 4(L+1) bytes of n output
elements at A. Legal only if A and 4(L+1) are multiples of the output element size and the range stays in
one 256-byte block (else TARGET ABORT, 6.2.1). ReqLen counts doublewords and the TL carries ReqAddr[56:2]
only, so A is also a multiple of 4: byte and halfword reductions start on a doubleword. Input element i is at A + i x (input size), output element i
at A + i x (output size) (same address, 2.7.4.5). The replicated ReadReduce reads the whole doublewords that
hold the input elements: ReqLen = ceil(n x input size / 4) - 1, ReqAttr = 0xFF (Table 2-9). Response beats
are those of a read of (A, L); bytes outside the output range are zero. Bitwise AND / OR / XOR ("all
datatypes") work bytewise, so any alignment is legal.

**I4 Stochastic rounding.** Implementation defined (6.6). For rounding step s of output element i,
r = ((seed << 16 | i << 8 | s) x 0x9E3779B1 mod 2^32) >> 24 (seed = ReqAttr of the Requester's ReadReduce,
s = Rank position 1..n-1 for the adds, 0xFF for the final conversion); the result rounds away from zero iff
floor(dropped fraction x 256) + r >= 256. The same seed and order give the same result (6.5).

**I5 Rounding mode use.** The RoundMode applies to every rounding of an Add reduction: each add in the
intermediate format and the final conversion to the output format. Up-conversions are exact. All five IEEE
modes and SR are implemented (6.6 requires RNE only). For any other reduction RoundMode must be 0, else
TARGET ABORT.

**I6 FP8 special values.** E4M3 has no infinity: an overflow that IEEE rounds to infinity gives NaN
(S.1111.111), an overflow towards zero gives the largest finite value (448), and an infinity converted to
E4M3 gives NaN. E5M2 follows IEEE.

**I7 NaN results and min/max ties.** A NaN result is the first NaN operand in reduction order (quieted in the
formats with a quiet bit); infinity - infinity gives the default quiet NaN. For the min/max functions
-0 < +0 in every family (allowed for maxNum/minNum, required by the 2019 functions), and equal operands
return the accumulator.

**I8 Member identification.** Responses to a Collective's replicas are matched by Requester ID, Tag and
read/write (the Tag is passed unchanged, 6.2.2) and attributed to a member by the switch port they arrive
on (a compressed Response carries no SrcPhysAccID). So the members of a Collective must route to distinct
egress ports through the Requester's Route Table; a group where two members share a port, or a member has
no route, is answered with TARGET ABORT like the other checks of 6.2.1. TARGET ABORT and the final
Response go back to the port the Collective came in on, with RspTypeInfo = COLLECTIVE.

## Block Collectives (CS 6.3, M9)

**B1 Requester and group.** The Requesting Accelerator of a Block Collective request (Allocate, Deallocate,
Invoke) is the Accelerator ID register of the port it arrives on (6.3.8 "reconstituted"); the Invoke's
ReqDstPhysAccID is the GroupID. All Block\* Requests carry SrcPhysAccID = Requester, DstPhysAccID = the
target Accelerator, and the Invoke's ASI, AuthTag, MetaData and VC (6.3.9). BlockRead: ReqLen = 63 (256
bytes), NumBeats = 0, Attr = 0xFF (as a Read); BlockWriteFull: ReqLen = 63, NumBeats = 3, all bytes enabled,
Attr = 0. Members and their ports are checked as for the Primitives (I8): distinct egress ports through the
Requester's port's Route Table, else Invalid Invocation.

**B2 Write Responses.** Allocate, Deallocate and Invoke are each answered at once with an OKAY Write
Response (6.3: "always ... OKAY"; the same for Allocate and Deallocate, whose outcome is in the status
buffer), RspTypeInfo = 0, back to the ingress port. Completers answer Block\* Requests with RspTypeInfo =
BLOCK; those Responses go to the Block engine (tags are the engine's own, 6.3).

**B3 Submission Queues.** Per port: 64 SQs and a Control Block Queue of `BC_CBQ` entries. Allocate takes
quota = NumberQueues + 1 entries from the port's free entries; an entry is in use from Invoke acceptance
until the Collective's status write has its Response. Checks at acceptance, in this order:
Allocate: SQ being deallocated -> Invalid (0x01); allocated -> Duplicate (0x02); quota > free entries ->
Invalid (0x01). An allocation takes effect at acceptance (there is no "being allocated" window): Requests from
one port on one VC are accepted in order, so an Invoke sent after its Allocate finds the SQ allocated.
Deallocate: SQ not allocated or already being deallocated -> Invalid (0x01).
Invoke: SQ not allocated or being deallocated -> Invalid Invocation; in-use entries = quota -> Insufficient
Resources (0x2); then the group, field and alignment checks (B4) -> Invalid Invocation.

**B4 Invoke checks.** Invalid Invocation if: group entry invalid, Requester not a member, fewer than two
members, member routes (B1), BTYPE != 0, CTYPE not in 0x00-0x02 / 0x80-0x82 or implemented vendor-defined
CTYPEs 0x70-0x73 / 0xF0-0xF3 (unallocated vendor sub-opcodes 0x74-0x7F / 0xF4-0xFF are rejected), Invoke not
one 64-byte beat at a 64-byte aligned address (ReqLen = 15, NumBeats = 0, ReqAddr[5:0] = 0), Poisoned Control
Block OrigData, non-zero reserved Control Block bytes (Table 6-8), M > 4 for vendor SCATTER / GATHER /
ALLGATHER (0x70-0x72 / 0xF0-0xF2), and for REDUCE / ALL-REDUCE / VENDOR_REDUCE_SCATTER (0x73 / 0xF3):
ROPDT[7] or RMODE[7:3] set, ROPDT / RoundMode not legal (I5), or an output element smaller than the input
element (no 256-byte output block). ROPDT and RMODE are ignored for BROADCAST, VENDOR_SCATTER, VENDOR_GATHER,
and VENDOR_ALLGATHER.

**B5 Deallocate and the DO bit.** 6.3.3's procedure applies to both DO values: new Invokes for the SQ are
refused, the SQ's queued Collectives end with Terminated (IStatus 3) without starting, a running one stops
issuing Block\* Requests, waits for the outstanding ones, and ends Terminated (V1 also set if an error came
in). When every Collective the SQ held has its status written, the Deallocate's status (0x00) is written;
after that Response, DO = 0 frees the SQ's entries, DO = 1 makes the SQ active again with its quota.

**B6 Status buffer contents.** Allocate / Deallocate: byte 0 = {1, status[6:0]}, bytes 1..255 zero, at
StatusBufferAddress[56:8] << 8 (no Address Mask: there is no Base Address). Invoke (Figure 6-16 positions;
Table 6-4 gives BStatus 10 and AccID 11 bits, the figure 4 and 10, which match RdRspStatus / WrRspStatus and
Physical Accelerator IDs): V0[127], V1[126], IStatus[91:88], W[80], BStatus[79:76], AccID[73:64],
FailAddr[56:0]; bytes 16..255 zero. One status write per Invoke, at the end:
success V0 = 1, IStatus = 0; refused at acceptance V0 = 1, IStatus = 1 / 2; a Block\* error V1 = 1 with
W, BStatus, AccID (the Accelerator the failing Request went to), FailAddr (its 256-byte address), V0 = 0;
terminated V0 = 1, IStatus = 3, plus V1 if an error came in. The first error is reported.

**B7 Processing order.** One Collective at a time; per port the Control Block Queue is served in arrival
order, the ports round robin. Within a Collective, one step at a time: its BlockReads (BROADCAST: 1 block from
Requester; VENDOR_SCATTER: M consecutive blocks from Requester at in_cur + 256 * rank in ascending member ID
order; all others: 1 block from every member, ascending ID), then copy/pack/reduction, then its BlockWriteFulls
(REDUCE / VENDOR_GATHER: Requester; VENDOR_REDUCE_SCATTER: member at rank b mod M; BROADCAST / ALL-REDUCE /
VENDOR_SCATTER / VENDOR_ALLGATHER: every member, ascending ID; VENDOR_SCATTER writes each member's unique block,
others write out_blks blocks in address order); a step ends when all its Responses are in. A Response is taken as
soon as its Request was sent, also while the step's other Requests still wait for their egress. An error Response stops new Requests; the
step's Requests already issued complete. Reduction order: ascending Physical Accelerator ID (I1).

**B8 Addresses.** Base = Invoke ReqAddr with [21:0] = 0. With in_blks = M for VENDOR_SCATTER (else 1) and
out_blks = M for VENDOR_GATHER / VENDOR_ALLGATHER (else r = output element bytes / input element bytes, 1/2/4,
BROADCAST/VENDOR_SCATTER = 1): step (x, y) starts at input cursor
Base + (I_OFF << 8) + 256 * (y * (in_blks * (XSIZE + 1) + SSIZE + 1) + in_blks * x) (non-strided: y = 0,
x = 0..LEN) reading in_blks consecutive blocks (+ 256 * rank), and writes out_blks consecutive output blocks at
Base + (O_OFF << 8) + 256 * (y * (out_blks * (XSIZE + 1) + SSIZE2 + 1) + out_blks * x + k), k = 0..out_blks-1.
The Address Mask Register is one register for the switch (`cfg_bc_amask` = bits [56:24]). Status buffer at
Base + (S_OFF << 8). Every generated address is masked (6.3.6): (a & ~M) | (Base & M), M = mask register bits
[56:24]. Sums wrap at 57 bits.

**B9 Stochastic rounding in Block Collectives.** For element e of input block number b (counting the
Collective's input blocks from 0 in processing order) and rounding step s (as I4):
h = (SSEED + b) x 0x9E3779B1 mod 2^32, r = ((h XOR (e << 8 | s)) x 0x9E3779B1 mod 2^32) >> 24.

**B10 Data errors.** A BlockRead Response beat with RdRspDataError marks, in every BlockWriteFull of that
input block, the output beats holding elements read from it (6.3.9); BROADCAST copies the marks.
