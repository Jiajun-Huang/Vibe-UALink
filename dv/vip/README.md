# UALink VIP (pyuvm)

Reusable verification IP for UALink interfaces. Nothing
here knows about a DUT: an agent binds to a set of signals by prefix, plays a configurable side, and
checks the protocol on whatever is on the wire. Built on [pyuvm](https://github.com/pyuvm/pyuvm)
(UVM class library in Python on cocotb), so it runs on Verilator and, unchanged, on commercial simulators.

Status: full-stack protocol checking is active across every UALink layer: UPLI (with `dv/sva` bound on all
system testbenches), UALinkSec wire checks, TL flit stream (`TlFlitChecker`), DL (`DlTxChecker`), RS 64B/66B
(`RsTxChecker`), PCS / RS(544,514) FEC (`PcsTxChecker`), Collectives (`CollChecker`), and APB3 (`ApbChecker`).

## Layout

```
ualink_vip/
  cfg.py          UpliCfg: prefix, role, active/passive, ports, VCs, buffers, delays, seed
  checks.py       rule table (ID -> spec section) and the Checker every component reports through
  covbase.py      lightweight pure-Python LayerCoverage container (zero global state, YAML export)
  upli/           UPLI agent (CS chapter 2, 3.1, 4.3)
    rules.py        the protocol rules as pure functions: command classes, geometry, field / ByteEnable
                    legality, status legality, parity, VIP atomic semantics (unit tested, no simulator)
    vif.py          signal binding (<prefix>_<name>), falling-edge timing convention
    items.py        UpliReqItem (stimulus and observed request), UpliRspItem
    credit.py       credit bus codec, sender / receiver credit state (uses ualink.upli.credit)
    tdm.py          TDM phase tracker (same rule as rtl/upli/upli_tdm.sv)
    drivers.py      UpliOriginatorDriver (from a sequencer; 256 B region -> port, Isolation Mode),
                    UpliCompleterDriver (memory with atomics, poison, errors, single-beat reads, ISOLATE)
    monitor.py      checks + transaction assembly -> req_ap / rsp_ap
    coverage.py     UPLI covergroups on cocotb-coverage (req/wdata/rsp/credit/flow/parity + crosses)
    agent.py        UpliAgent
  env/            UpliScoreboard (DUT-independent memory consistency), UpliOrderChecker (end-to-end 2.7.9
                  ordering across a DUT), UpliEnv
  seq_lib/        UpliRandRwSeq (command mix with atomics, doubleword-granular ranges, ByteEnable patterns,
                  poison), UpliAtomicCheckSeq, UpliWriteReadSeq
  covreport.py    merges full-stack YAML coverage files by layer & group, reports holes, --html & --min-pct
  covhtml.py      VCS URG-style interactive HTML dashboard (Functional + optional Verilator/LCOV RTL coverage)
  dl/             DlTxChecker + DlCoverage (CRC, op x payload, explicit spacing, seq/wrap, replay, msgs)
  pl/             link / channel models below the DL: StationPl, RsPl (+ RsTxChecker/RsCoverage),
                  PmaPl (+ PcsTxChecker/PcsCoverage with RS(544,514) FEC, AM/RAM, 256b/257b, TDM)
  apb/            APB3 master, ApbChecker + ApbCsrCoverage (APB-1..3, CSR banks), and firmware model
  b2b/            configurable layer-by-layer B2B environment (B2bEnv, B2bCtl, UpliStationPort,
                  TlPeer/DlPeer/RsPeer/PlPeer) supporting upli/tl/dl/rs/pl x vip2vip/vip2ip/ip2ip
  sys/            system environments: StationEnv (two stations, UPLI agents on both sides, end-of-test
                  error / link / security checks), SwitchEnv (four accelerators through the switch)
  coll/           collectives: CollWorld, INC / Block Collective sequences, CollCompleterDriver,
                  CollChecker + CollCoverage (INC Primitives + Block Collectives)
  block.py        BlockTest: base of the block-level tests (an RTL block against its Python model)
  sim.py          build-and-run helper on cocotb_tools.runner (build/<name>, WAVES=1 for FST)
  tlflit/         TlFlitChecker + TlCoverage (TL FTYPEs/cache/FC/flit shapes + UALinkSec KeyDerive/AuthTags)
selftest/         VIP <-> VIP on a DUT-less harness, with the dv/sva checkers bound in
tests/            the IP's tests: station_tests.py / accel_tests.py / switch_tests.py / b2b_tests.py /
                  efficiency_tests.py / blocks/, pytest entries test_*.py, source lists srcs.py, harnesses tb/
cov_regress.sh    full-stack coverage regression -> build/cov/html/index.html & report.md (--rtl for RTL code cov)
```

## Using it on a DUT

Name the DUT-side UPLI signals `<prefix>_<name>` (the `ualink_station` ports already are: prefixes `o`
and `c`), then give the env one cfg per interface, playing the side the DUT does not:

```python
ConfigDB().set(None, "*", "upli_cfgs", [
    UpliCfg("o", role=ORIGINATOR, my_id=5, num_ports=4),   # the accelerator's Originator on interface O
    UpliCfg("c", role=COMPLETER,  my_id=5, num_ports=4),   # the accelerator's Completer on interface C
])
env = UpliEnv("env", self)
...
await UpliRandRwSeq("rw", n=1000, dst_ids=(9,)).start(env.originator("o").seqr)
await env.drain()
```

Knobs in `UpliCfg`:

- both sides: `parity` (drive and check the `<prefix>_{req,orig,rd,wr}_par` and `<prefix>_*_cr_par` signals,
  layout as `rtl/upli/upli_parity.sv`), `auth` (non-zero ReqAuthTag allowed)
- Originator: `isolation` (Isolation Mode on ISOLATE, CS 3.1.3), `watchdog` (cycles before it isolates itself)
- Completer: `rsp_latency`, `rsp_in_order`, `rsp_err` (error status: the request has no effect),
  `rd_data_err` (DataError), `rd_single_beat` (single-beat RdRsp mode), `isolate_at` (send ISOLATE),
  `atomic_double` (OpTypes taken as double-operand)
- monitor: `rsp_timeout` (UPLI-TO-1), `isolate_ok`, `iso_latency`, `region_port`, `end_checks`

Atomic semantics are implementation defined (CS 2.8); the VIP Completer implements ADD (OpType 0), SWAP (1)
and CAS (2, two 32 B operands) on 4 and 8 B elements and answers anything else with TARGET_ABORT. The
scoreboard uses the same model (`rules.vip_atomic`) only when the Completer is the VIP's; against a DUT it
checks AtomicR old values and treats atomically changed bytes as unknown.

For a DUT between two UPLI interfaces, `UpliOrderChecker` takes the ingress and egress monitors' `req_ap`
and checks 2.7.9 ordering per source / destination / VC / 256 B region (or per VC, SOL; or all, SO).

`active=False` gives a monitor-only agent (checks, transactions, coverage) for an interface between two
DUT blocks. Behaviour changes go through the pyuvm factory, e.g. a Completer with different response
timing or error responses: subclass `UpliCompleterDriver`, override `make_response`, and
`uvm_factory().set_type_override_by_type(UpliCompleterDriver, MyCompleter)`.

## Checks

| ID | CS | Rule |
|---|---|---|
| UPLI-CONN-1 | 4.1, 4.3 | ClkReq / ClkAck signals stay asserted until reset |
| UPLI-CONN-2 | 2.7.8, 4.3 | no beat before both halves of the interface are connected |
| UPLI-CONN-3 | 2.7.8, 4.3 | no credit return before that side's outbound half is connected |
| UPLI-CR-1 | 2.6, 2.7.4 | a beat only after CreditInitDone was seen for more than one cycle |
| UPLI-CR-2 | 2.6, 2.7.8 | a beat only with a credit of its class (VC or pool) on its port |
| UPLI-CR-3 | 2.6 | a credit return carries 1..4 credits |
| UPLI-CR-4 | 2.6 | when the interface is idle every credit has been returned (end of test) |
| UPLI-CR-5 | 2.6 | the initial release per port, VC and pool is exactly the receive buffers there |
| UPLI-TDM-1 | 2.5 | PortID follows the TDM phase locked by the first beat |
| UPLI-REQ-1 | 2.7.4.4 | ReqAddr[1:0] = 0 |
| UPLI-REQ-2 | 2.7.4.7, 2.8 | a request does not cross a 256 B boundary |
| UPLI-REQ-3 | 2.7.4 | ReqNumBeats + 1 = OrigData beats of the request; 0 on read-class requests |
| UPLI-REQ-4 | 2.7.4.7 | WriteFull: whole 64 B beats; Block requests: 256 B aligned, BlockRead ReqAttr 0xFF |
| UPLI-REQ-5 | 2.7.4.7, Table 2-12 | ReqCmd is a defined command or VDC |
| UPLI-REQ-6 | 2.7.4 | ReqAuthTag is zero when authentication is not active |
| UPLI-PORT-1 | 2.7.9 | requests to one 256 B region leave on one port |
| UPLI-ATOM-1 | 2.8 | atomic geometry (element alignment, one beat) and whole-element ByteEnables |
| UPLI-DATA-1 | 2.7.8, 2.8 | first OrigData beat with its Req, the rest on the port's next slots, Offset 0..NumBeats, Last on the final one |
| UPLI-DATA-2 | 2.7.8, 2.7.5.3 | RdRsp: multi-beat mode (contiguous, in order) or single-beat mode (NumBeats 0, any order); every beat of the request exactly once, Last on the final one |
| UPLI-DATA-3 | 2.7.8 | no write / atomic Req on a port while the previous one's OrigData is incomplete |
| UPLI-WBE-1 | 2.8 | Write ByteEnables zero outside ReqAddr/ReqLen; WriteFull ByteEnables all ones |
| UPLI-TAG-1 | 2.7.4 | a Tag is not reused on a port while its request is outstanding |
| UPLI-TAG-2 | 2.7.5, 2.7.6 | a response matches an outstanding request (Dst = ReqSrc, Tag) on the channel its command uses |
| UPLI-RSP-1 | 2.7.5.1, 2.7.6.1 | status is defined; INC-MixedResponses only for Collective / Block requests (Table 6-1); ISOLATE only where allowed |
| UPLI-RSP-2 | 2.7.5, 2.7.6 | response VC matches the request VC |
| UPLI-RSP-3 | 2.7.8 | a WrRsp no earlier than the cycle after the request's last OrigData beat |
| UPLI-RSP-4 | 2.7.5, 2.7.6 | RspTypeInfo names the type of the request (unicast / collective / block) |
| UPLI-TO-1 | 3.1.3 | every request gets its response within the timeout |
| UPLI-ISO-1 | 3.1.3 | no new request after the Originator received ISOLATE |
| UPLI-PAR-1 | 3.1.1, 3.1.2 | control parity: *Vld, Req / ReqAddr / OrigData fields / RdRsp / WrRsp, CreditVld and Credit fields |
| UPLI-PAR-2 | 3.1.1, 3.1.2 | data parity: OrigData, OrigDataByteEn, RdRspData |
| UPLI-ORD-1 | 2.7.9 | requests of one source/destination pair, VC and 256 B region arrive in order |
| UPLI-ROUTE-1 | 2.7.4 | a request reaches the Completer whose ID it names (ReqDstPhysAccID) |
| SB-DATA-1 | - | read data matches what was written (scoreboard) |
| SB-RSP-1 | - | no error response (status or DataError) unless the test allows one (scoreboard) |
| TL-FLIT-1 | 5.1-5.9, 8.5 | every TL flit obeys half-flit sequencing, field layout, cache, rate, FC-OR and auth rules |
| TL-INIT-1 | 5.8, Table 5-4 | every TL message has a defined type and INIT_CREDIT_DONE precedes transactions |
| TL-FC-1 | 5.8 | every TL flow-control field grants a positive count to a legal credit class and VC |
| TL-FC-2 | 2.7.8, 9.5 | credit returns, and the responses that need them, progress during a stream of requests |
| TL-SHARED-1 | 5.8 | a TL that advertises Shared Data Buffer mode holds its pool data credits as either kind |
| TL-RXERR-1 | 5.3 | after an error on the TL Rx interface no received TL flit is forwarded |
| TL-DRAIN-1 | 5.1-5.3 | at end of test no partial multi-half-flit TL request or response remains open |
| SEC-WIRE-1 | 8.5.7.4.1, 8.7 | KeyDerive requests use CMD_WRITE_MSG, reserved tag, legal MetaData/Attr, 1 beat |
| SEC-WIRE-2 | 8.5.1, 8.5.7 | KeyDerive responses use matching channel and protected items carry valid AuthTags |
| DL-TX-1..8 | DL 2.4-2.6 | CRC, op, explicit spacing, NOP, seq continuity, replay identity, packing, TL stream order |
| DL-MSG-1 | DL 2.4 | every transmitted DL message DWord is a defined uncompressed message with legal command |
| DL-SEQ-1 | DL 2.6.6.1 | flit sequence numbers and Ack/ReplayReq sequence numbers are in 1..511 (never 0) |
| DL-PACE-1 | DL 2.4.2.2, 2.5 | a port admits TL flits at the peer's TL rate, normalised to the port's width, not faster |
| DL-RESIL-1 | DL 2.7.1 | Link Resiliency sub state machine transitions and the replay logic reset they cause |
| DL-RESIL-2 | DL 2.6.6.11 | after an unfold, flits created at the folded width are replayed at the folded rate |
| DLPL-1 | DL App. B | DL-PL interface: a flit starts only between flits and is 10 beats long |
| RS-TX-1 | DL/PL 3.2 | every transmitted 64B/66B block has a valid sync header (01 data or 10 control) |
| RS-TX-2 | DL/PL 3.2.4 | every transmitted control block uses a defined UALink block type and ordered set |
| RS-TX-3 | DL/PL 3.2.4 | every 80-block Flit Code Sequence aligns on 10-word boundaries and never mixes data and control |
| RS-TX-4 | DL/PL 3.2.4.6, 3.3.7 | pcs_tx_am matches Start Flit header blocks (0..7) and never asserts on a data flit |
| PCS-TX-1 | DL/PL 3.4.2.4 | every transmitted 5440-bit PMA codeword is a valid RS(544,514) codeword (zero parity residual) |
| PCS-TX-2 | DL/PL 3.3.7, 3.4.2.3 | every transmitted AM/RAM codeword matches all 20 lane marker patterns, complements, and padding |
| PCS-TX-3 | DL/PL 3.4.2.1-2 | every non-AM 257-bit block de-transcodes and descrambles into 4 valid 64B/66B blocks |
| PCS-TX-4 | DL/PL 3.3 | pma_tx_port_id stays within 0..NPL-1 and follows the locked TDM phase |
| APB-1 | APB3 | penable only asserts one cycle after psel setup and drops or starts new setup after pready |
| APB-2 | APB3 | paddr, pwrite, and write pwdata stay stable throughout an APB transfer until pready |
| APB-3 | APB3 | pslverr only asserts when psel, penable, and pready are all high |
| COLL-RSP-1 | 6.2, 6.3, Table 6-1 | collective response type, reduced status, reduced ReadReduce data/error marks, or TARGET ABORT |
| COLL-REP-1 | 6.2.2 | every group member receives exact expected collective replicas and non-members receive none |
| COLL-MEM-1 | 6.2 | multicast write and AtomicNR member memory matches the reference model |
| COLL-BLK-1 | 6.3 | BlockRead / BlockWriteFull address, alignment, length, attributes and context match the Block Collective |
| COLL-BLK-2 | 6.3 | Block Collective status buffers and output lines match the reference model |
| SYS-ERR-1 | - | no block reports an error on its status outputs (UPLI, TL, DL, RS, resiliency) |
| RAS-DROP-1 | 3.1.3, 3.1.4 | every Link Down and every UPLI Control Error puts the TL into Drop Mode and is logged |
| CSR-IRQ-1 | docs/csr.md | every new error event sets its IRQ_STATUS bit, also after firmware cleared it |
| SYS-LINK-1 | - | no link goes down unless the test expects it |
| SYS-LINK-2 | 3.1.4.3 | traffic runs again after a Link Down, without a reset of the station |
| SYS-LINK-4 | 3.1.4.3 | after a Link Down a switch port stays in Drop Mode: no later request passes a lost one |
| SYS-LINK-5 | 3.1.4.3 | a Link Down does not stop the Collectives of accelerators that do not use the link |
| SYS-LINK-3 | DL 2.7.1 | a link reset happens on both sides, and what the old session still sends is no LLR error |
| SYS-SEC-1 | - | UALinkSec: every port ready, no failure, no authentication failure, keys rolled |
| SYS-SEC-2 | 8.5.7, 3.1.4.3 | after a Link Down UALinkSec reports the old keys and runs with new ones |

Every UPLI rule except UPLI-CONN-1..3, CR-1, CR-3 and ORD-1 has an injected violation in the self-test
(`selftest/vip_upli_injections.py`, 29 of them); UPLI-ORD-1, TL-*, SEC-WIRE-*, DL-MSG-1, DL-SEQ-1,
RS-TX-1..4, PCS-TX-1..4, APB-1..3, and COLL-* are unit-tested with negative injections in
`selftest/test_rules.py`; UPLI connection and credit rules are also checked by `dv/sva/upli_if_chk.sv`
bound on the self-test and all five system testbenches.

## Coverage

One collector per interface (the first agent on it), tree `upli_<prefix>.<group>.<point>`. Goals follow the
spec, not the stimulus: what the VIP cannot generate yet shows up as holes.

| Group | CS | Points |
|---|---|---|
| req | 2.7, 2.8, Tables 2-2, 2-10 to 2-12 | every command of Table 2-12 (+ VDC ranges), beats, start chunk, line / doubleword alignment, port, VC, credit class, atomic OpType / OpSize; crosses read/write command x beats, x alignment, port x VC x credit class |
| wdata | 2.7, Table 2-21 | ByteEnable pattern (all / none / single / contiguous / sparse), poisoned beats |
| rsp | 2.7, Tables 2-15 to 2-19 | RdRsp / WrRsp status, RspType, DataError, read beats, multi- / single-beat mode, latency, in / out of order (cross with kind) |
| credit | 2.6 | per channel: credit class used, credits per return (1..4), credits exhausted (VC / pool) |
| flow | 2.5, 2.7, 3.1.3 | outstanding depth per port, Tag range (wrap), back-to-back Req/OrigData runs, Isolation Mode |

```
bash dv/vip/cov_regress.sh 4        # 4 seeds x NUM_PORTS 1/2/4 -> build/cov/report.md, merged.yml
```

With 4 seeds: **185/199 bins (93.0%)**; credit, flow and wdata 100%, req 101/111, rsp 32/36 (illegal
combinations such as doubleword-granular WriteFull are ignore bins, not goals). `build/cov/report.md` lists
every hole with its spec section. The VIP now drives atomics, poisoned
writes, doubleword-granular ranges, single-beat read responses and Isolation Mode; what stays open needs a
switch / INC model or vendor definitions: Block / collective commands, INC_MIXED and the COLLECTIVE / BLOCK
response types, READ_REDUCE, UPLI Write Messages and the VDC ranges.

## Self-test

```
source env.sh
python -m pytest -q dv/vip/selftest           # rules, NUM_PORTS 4 / 2 / 1, negative and injection tests
SEED=7 python -m pytest -q dv/vip/selftest -k np4
python -m pytest -q dv/vip/selftest -k "inject and par_ctl"   # one injection by name
```

| Test | What it shows |
|---|---|
| UpliSmokeTest | write + read-back on every port |
| UpliPortCreditTest | a different credit set on every port and VC (pool only, VC only, mixed), both sides |
| UpliRandTest | 400 random reads / writes (whole beats and doubleword ranges) under tight credits on every channel: no protocol error (Python monitor and SVA, including the parity cross-check against `ualink_pkg`), every read correct |
| UpliAtomicTest | directed ADD / SWAP / CAS with known results, then random atomics including unsupported kinds (TARGET_ABORT) |
| UpliStressTest | 9000 requests of every supported kind (atomics, poisoned writes) against a slow (0..400 cycles), out-of-order Completer with 5% error responses (which then have no effect), DataError and single-beat read responses: deep outstanding queues, Tag wrap |
| UpliIsolateTest | the Completer sends ISOLATE mid-traffic: the Originator stops issuing, CMPTOs what is outstanding, the rest drains with all credits back |
| UpliNoCreditTest | negative: an Originator that ignores credits is caught as UPLI-CR-2 (and, with the SVA on, by `a_beat_has_credit`) |
| UpliBadDataTest | negative: a Completer that corrupts read data is caught as SB-DATA-1 |
| UpliInjectTest | negative, `INJECT=<name>` (29 of them): one violation, the rule it targets must be reported |
| test_rules.py | unit tests of `rules.py` and the ordering checker |
| test_known_failure.py | the known-failure marker accepts the known failure only: not a pass, a build error, a crash or another failure |

## IP tests

Verification of the IP is this VIP plus the formal proofs in `flows/oss/formal/`; there is no other test
bench.

```
python -m pytest -q dv/vip/tests                       # everything
python -m pytest -q dv/vip/tests/test_station.py -k rs # one family
```

| Entry | Tests |
|---|---|
| `test_station.py` | two `ualink_station` nodes (DL-PL level, RS, PMA level, resilient links, security, accelerator top with firmware): clean / mixed / atomic / lossy / fault / rate match / FEC / stress / containment / LOS / RAS / resiliency |
| `test_switch.py` | four accelerators through `ualink_switch`: all-to-all, hot spot, impaired links, unrouted IDs (drop counters), In-Network Collectives, Block Collectives |
| `test_blocks.py` | TL tx / rx / loopback, DL pair, RS, PCS, security core / port, INC ALU, UPLI credit / connection / TDM, `ualink_pkg` bit order |
| `test_b2b.py` | identical UPLI stimulus (`B2bTrafficTest`) across all 15 `(layer, mode)` combinations (`upli`, `tl`, `dl`, `rs`, `pl` x `vip2vip`, `vip2ip`, `ip2ip`) with full-stack protocol checking |
| `test_apb_csr.py` | standalone `ualink_csr` APB3 register suite driven from `spec/yaml/csr.yaml`: reset values, `const`/`rw`/`wo`/`wp`/`ro`/`w1c`/`cnt` fields, IRQ masking, unmapped `pslverr`, and `ApbChecker` (`APB-1..3`) |
| `test_efficiency.py` | sustained bandwidth and protocol efficiency across `upli`/`tl`/`dl`/`pl` (`ip2ip` and `vip2ip`) for 256 B writes, 64 B writes, 256 B reads, and full-duplex 256 B writes with enforced UPLI / TL / DL / PMA wire floors |

### Known failures

A test that shows an open bug stays on main, marked with its GitHub issue:

```python
@known_failure(20, r"a_lock_dst")      # ualink_vip/known.py: issue, pattern of the expected failure
def test_switch_single_beat(np):
```

It is a strict xfail that accepts only this failure. A build error, a crash or another failed check still fails
the run, and so does an unexpected pass. Keep to one bug per pytest case. The fix PR removes the marker and
leaves the test as it is. `pytest -rx` lists the open ones.

## Next

1. Remaining UPLI coverage holes: UPLI Write Messages and VDC (need vendor definitions).
2. Switch-port active B2B peers (multi-port switch topology extensions on `ualink_vip/b2b`).
