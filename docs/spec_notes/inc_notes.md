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
