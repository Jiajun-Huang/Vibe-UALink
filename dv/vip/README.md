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
    coverage.py     cmd x beats, port, VC x credit class
    agent.py        UpliAgent
  env/            UpliScoreboard (DUT-independent memory consistency), UpliEnv
  seq_lib/        UpliRandRwSeq, UpliWriteReadSeq
  tlflit/         TL <-> DL flit agent (placeholder)
selftest/         VIP <-> VIP on a DUT-less harness, with the dv/sva checkers bound in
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

## Self-test

```
source env.sh
python -m pytest -q dv/vip/selftest           # NUM_PORTS 4 / 2 / 1 + negative tests
SEED=7 python -m pytest -q dv/vip/selftest -k np4
```

| Test | What it shows |
|---|---|
| UpliSmokeTest | write + read-back on every port |
| UpliRandTest | 400 random reads / writes under tight credits: no protocol error (Python monitor and SVA), every read correct, all coverage bins hit |
| UpliNoCreditTest | negative: an Originator that ignores credits is caught as UPLI-CR-2 (and, with the SVA on, by `a_beat_has_credit`) |
| UpliBadDataTest | negative: a Completer that corrupts read data is caught as SB-DATA-1 |

## Next

1. Hook the UPLI agents to `ualink_station` (interfaces `o` and `c`) next to the existing station tests.
2. More UPLI coverage: atomics, multicast writes, error / ISOLATE responses, parity; cocotb-coverage database.
3. Error injection knobs in the cfg (late credits, bad PortID, tag reuse, parity), each with a negative test.
4. TL flit agent on top of `ualink.tl` (packer / decoder), then DL and switch-port agents.
