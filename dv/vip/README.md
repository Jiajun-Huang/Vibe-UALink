# UALink VIP (pyuvm)

Reusable verification IP for UALink interfaces. Nothing
here knows about a DUT: an agent binds to a set of signals by prefix, plays a configurable side, and
checks the protocol on whatever is on the wire. Built on [pyuvm](https://github.com/pyuvm/pyuvm)
(UVM class library in Python on cocotb), so it runs on Verilator and, unchanged, on commercial simulators.

Status: the UPLI agent is complete for the commands below (self-test, coverage and one injected violation
per rule); the TL flit agent is a placeholder.

## Layout

```
ualink_vip/
  cfg.py          UpliCfg: prefix, role, active/passive, ports, VCs, buffers, delays, seed
  checks.py       rule table (ID -> spec section) and the Checker every component reports through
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
    coverage.py     covergroups on cocotb-coverage (req / wdata / rsp / credit / flow), YAML export
    agent.py        UpliAgent
  env/            UpliScoreboard (DUT-independent memory consistency), UpliOrderChecker (end-to-end 2.7.9
                  ordering across a DUT), UpliEnv
  seq_lib/        UpliRandRwSeq (command mix with atomics, doubleword-granular ranges, ByteEnable patterns,
                  poison), UpliAtomicCheckSeq, UpliWriteReadSeq
  covreport.py    merges coverage files, reports holes per group with spec sections
  dl/             DlTxChecker: every DL flit one DL transmits against the DL rules (DL-TX-1..8)
  pl/             link / channel models below the DL: DL-PL level (StationPl), 64B/66B (RsPl), PMA (PmaPl)
  apb/            APB master and firmware model (link bring-up through the register space)
  sys/            system environments: StationEnv (two stations, UPLI agents on both sides, end-of-test
                  error / link / security checks), SwitchEnv (four accelerators through the switch)
  coll/           collectives: CollWorld (member memories), INC / Block Collective sequences, a Completer
                  that answers INC / Block accesses, CollChecker (every status buffer, every output line)
  block.py        BlockTest: base of the block-level tests (an RTL block against its Python model)
  sim.py          build-and-run helper on cocotb_tools.runner (build/<name>, WAVES=1 for FST)
  tlflit/         TL stimulus helpers (stim.py); TL <-> DL flit agent (placeholder)
selftest/         VIP <-> VIP on a DUT-less harness, with the dv/sva checkers bound in
tests/            the IP's tests: station_tests.py / accel_tests.py / switch_tests.py (system level) and
                  blocks/ (block level), pytest entries test_*.py, source lists srcs.py, harnesses tb/
cov_regress.sh    self-test at NUM_PORTS 1/2/4 over N seeds -> build/cov/report.md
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
| UPLI-TO-1 | 3.1.3 | every request gets its response within the timeout |
| UPLI-ISO-1 | 3.1.3 | no new request after the Originator received ISOLATE |
| UPLI-PAR-1 | 3.1.1, 3.1.2 | control parity: *Vld, Req / ReqAddr / OrigData fields / RdRsp / WrRsp, CreditVld and Credit fields |
| UPLI-PAR-2 | 3.1.1, 3.1.2 | data parity: OrigData, OrigDataByteEn, RdRspData |
| UPLI-ORD-1 | 2.7.9 | requests of one source/destination pair, VC and 256 B region arrive in order |
| SB-DATA-1 | - | read data matches what was written (scoreboard) |

Every rule except UPLI-CONN-1..3, CR-1, CR-3 and ORD-1 has an injected violation in the self-test
(`selftest/vip_upli_injections.py`, 28 of them); UPLI-ORD-1 is unit tested (`selftest/test_rules.py`);
connection and credit-init rules are also checked by the SVA in `dv/sva` on the same harness.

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
| UpliRandTest | 400 random reads / writes (whole beats and doubleword ranges) under tight credits on every channel: no protocol error (Python monitor and SVA, including the parity cross-check against `ualink_pkg`), every read correct |
| UpliAtomicTest | directed ADD / SWAP / CAS with known results, then random atomics including unsupported kinds (TARGET_ABORT) |
| UpliStressTest | 9000 requests of every supported kind (atomics, poisoned writes) against a slow (0..400 cycles), out-of-order Completer with 5% error responses (which then have no effect), DataError and single-beat read responses: deep outstanding queues, Tag wrap |
| UpliIsolateTest | the Completer sends ISOLATE mid-traffic: the Originator stops issuing, CMPTOs what is outstanding, the rest drains with all credits back |
| UpliNoCreditTest | negative: an Originator that ignores credits is caught as UPLI-CR-2 (and, with the SVA on, by `a_beat_has_credit`) |
| UpliBadDataTest | negative: a Completer that corrupts read data is caught as SB-DATA-1 |
| UpliInjectTest | negative, `INJECT=<name>` (28 of them): one violation, the rule it targets must be reported |
| test_rules.py | unit tests of `rules.py` and the ordering checker |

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

## Next

1. Remaining coverage holes: UPLI Write Messages and VDC (need vendor definitions).
2. TL flit agent on top of `ualink.tl` (packer / decoder), then DL and switch-port agents.
