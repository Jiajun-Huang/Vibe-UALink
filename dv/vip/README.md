# UALink VIP (pyuvm)

Reusable verification IP for UALink interfaces. Unlike the test-specific agents in `dv/cocotb/`, nothing
here knows about a DUT: an agent binds to a set of signals by prefix, plays a configurable side, and
checks the protocol on whatever is on the wire. Built on [pyuvm](https://github.com/pyuvm/pyuvm)
(UVM class library in Python on cocotb), so it runs on Verilator and, unchanged, on commercial simulators.

Status: **skeleton**. The UPLI agent works end to end (self-test below); the TL flit agent is a placeholder.

## Layout

```
ualink_vip/
  cfg.py          UpliCfg: prefix, role, active/passive, ports, VCs, buffers, delays, seed
  checks.py       rule table (ID -> spec section) and the Checker every component reports through
  upli/           UPLI agent (CS chapter 2, 4.3)
    vif.py          signal binding (<prefix>_<name>), falling-edge timing convention
    items.py        UpliReqItem (stimulus and observed request), UpliRspItem
    credit.py       credit bus codec, sender / receiver credit state (uses ualink.upli.credit)
    tdm.py          TDM phase tracker (same rule as rtl/upli/upli_tdm.sv)
    drivers.py      UpliOriginatorDriver (from a sequencer), UpliCompleterDriver (memory responder)
    monitor.py      checks + transaction assembly -> req_ap / rsp_ap
    coverage.py     covergroups on cocotb-coverage (req / wdata / rsp / credit / flow), YAML export
    agent.py        UpliAgent
  env/            UpliScoreboard (DUT-independent memory consistency), UpliEnv
  seq_lib/        UpliRandRwSeq (command mix, ByteEnable patterns), UpliWriteReadSeq
  covreport.py    merges coverage files, reports holes per group with spec sections
  tlflit/         TL <-> DL flit agent (placeholder)
selftest/         VIP <-> VIP on a DUT-less harness, with the dv/sva checkers bound in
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

Completer knobs in `UpliCfg`: `rsp_latency`, `rsp_in_order`, `rsp_err` (error status), `rd_data_err`
(DataError). An error Write Response is injected after the write has landed, so the scoreboard's memory
model stays exact; dropped writes are not modelled yet.

`active=False` gives a monitor-only agent (checks, transactions, coverage) for an interface between two
DUT blocks. Behaviour changes go through the pyuvm factory, e.g. a Completer with different response
timing or error responses: subclass `UpliCompleterDriver`, override `make_response`, and
`uvm_factory().set_type_override_by_type(UpliCompleterDriver, MyCompleter)`.

## Checks

| ID | CS | Rule |
|---|---|---|
| UPLI-CONN-1 | 4.1, 4.3 | ClkReq / ClkAck stay asserted until reset |
| UPLI-CONN-2 | 4.3 | no beat before both halves are connected |
| UPLI-CONN-3 | 4.3 | no credit return before that side's outbound half is connected |
| UPLI-CR-1 | 2.6 | a beat only after CreditInitDone was seen for more than one cycle |
| UPLI-CR-2 | 2.6 | a beat only with a credit of its class on its port |
| UPLI-CR-3 | 2.6 | a credit return carries 1..4 credits |
| UPLI-TDM-1 | 2.5 | PortID follows the TDM phase locked by the first beat |
| UPLI-DATA-1 | 2.7 | OrigData beats in order, Offset 0..NumBeats, Last on the final one |
| UPLI-DATA-2 | 2.7 | RdRsp beats in order, Offset 0..NumBeats, Last on the final one |
| UPLI-TAG-1 | 2.7 | no Tag reuse on a port while outstanding |
| UPLI-TAG-2 | 2.7 | every response matches an outstanding request of the right kind |
| SB-DATA-1 | - | read data matches what was written (scoreboard) |

## Coverage

One collector per interface (the first agent on it), tree `upli_<prefix>.<group>.<point>`. Goals follow the
spec, not the stimulus: what the VIP cannot generate yet shows up as holes.

| Group | CS | Points |
|---|---|---|
| req | 2.7, Tables 2-2, 2-12 | every command of Table 2-12 (+ VDC ranges), beats, start chunk, port, VC, credit class; crosses read/write command x beats, port x VC x credit class |
| wdata | 2.7, Table 2-21 | ByteEnable pattern (all / none / single / contiguous / sparse), poisoned beats |
| rsp | 2.7, Tables 2-15 to 2-19 | RdRsp / WrRsp status, RspType, DataError, read beats, latency, in / out of order (cross with kind) |
| credit | 2.6 | per channel: credit class used, credits per return (1..4), credits exhausted (VC / pool) |
| flow | 2.5, 2.7 | outstanding depth per port, Tag range (wrap), back-to-back Req/OrigData runs |

```
bash dv/vip/cov_regress.sh 4        # 4 seeds x NUM_PORTS 1/2/4 -> build/cov/report.md, merged.yml
```

With 4 seeds: **160/178 bins (89.9%)**; credit and flow 100%. The 18 holes are features the VIP does not
drive yet: 13 commands (atomics, Block / collective commands, READ_REDUCE, UPLI write messages, VDC),
the INC_MIXED status and COLLECTIVE / BLOCK response types (INC), and poisoned OrigData.

## Self-test

```
source env.sh
python -m pytest -q dv/vip/selftest           # NUM_PORTS 4 / 2 / 1 + negative tests
SEED=7 python -m pytest -q dv/vip/selftest -k np4
```

| Test | What it shows |
|---|---|
| UpliSmokeTest | write + read-back on every port |
| UpliRandTest | 400 random reads / writes under tight credits on every channel: no protocol error (Python monitor and SVA), every read correct |
| UpliStressTest | 9000 requests against a slow (0..400 cycles), out-of-order Completer with 5% error responses and DataError: deep outstanding queues, Tag wrap |
| UpliNoCreditTest | negative: an Originator that ignores credits is caught as UPLI-CR-2 (and, with the SVA on, by `a_beat_has_credit`) |
| UpliBadDataTest | negative: a Completer that corrupts read data is caught as SB-DATA-1 |

## Next

1. Hook the UPLI agents to `ualink_station` (interfaces `o` and `c`) next to the existing station tests.
2. Close the coverage holes: atomics (and their scoreboard semantics), poisoned writes, dropped error writes.
3. Complete the checkers (parity, field legality, response fields, 2.7.9 ordering, response timeout, credits
   all returned at the end, ISOLATE / poison), each with a negative test that injects the violation.
4. TL flit agent on top of `ualink.tl` (packer / decoder), then DL and switch-port agents.
