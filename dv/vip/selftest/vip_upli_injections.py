"""Injected violations of the UPLI VIP self-test (UpliInjectTest), one or more per rule, as plain data so
pytest can list them without a simulator. The drivers that do the injecting are InjOrig / InjComp in
vip_upli_selftest.py; "full" in the sequence knobs means the command mix with atomics (FULL_MIX)."""

# INJECT -> (rule, Originator knobs, Completer knobs, sequence knobs)
INJECTIONS = {
    "addr_unaligned": ("UPLI-REQ-1", {}, {}, {}),
    "cross_256": ("UPLI-REQ-2", {}, {}, {}),
    "numbeats_read": ("UPLI-REQ-3", {}, {}, {}),
    "writefull_unaligned": ("UPLI-REQ-4", {}, {}, {}),
    "bad_cmd": ("UPLI-REQ-5", {}, {}, {}),
    "auth_tag": ("UPLI-REQ-6", {}, {}, {}),
    "region_port": ("UPLI-PORT-1", {}, {}, {}),
    "atomic_be": ("UPLI-ATOM-1", {}, {}, dict(cmds="full")),
    "writefull_be": ("UPLI-WBE-1", {}, {}, {}),
    "be_outside": ("UPLI-WBE-1", {}, {}, dict(dw=1.0)),
    "orig_offset": ("UPLI-DATA-1", {}, {}, {}),
    "orig_late": ("UPLI-DATA-1", {}, {}, {}),
    "pipelined_write": ("UPLI-DATA-3", {}, {}, {}),
    "rd_offset": ("UPLI-DATA-2", {}, {}, {}),
    "rd_last": ("UPLI-DATA-2", {}, {}, {}),
    "bad_status": ("UPLI-RSP-1", {}, {}, {}),
    "isolate_here": ("UPLI-RSP-1", {}, dict(isolate_ok=False), {}),
    "wrong_vc": ("UPLI-RSP-2", {}, {}, {}),
    "wrong_type": ("UPLI-RSP-4", {}, {}, {}),
    "wrong_dst": ("UPLI-TAG-2", {}, {}, {}),
    "early_wrrsp": ("UPLI-RSP-3", {}, {}, {}),
    "drop_rsp": ("UPLI-TO-1", {}, dict(rsp_timeout=400), {}),
    "isolate_ignored": ("UPLI-ISO-1", dict(isolation=False), dict(isolate_at=150), {}),
    "credit_leak": ("UPLI-CR-4", {}, {}, {}),
    "init_short": ("UPLI-CR-5", {}, {}, {}),
    "tag_reuse": ("UPLI-TAG-1", {}, {}, {}),
    "tdm_port": ("UPLI-TDM-1", {}, {}, {}),
    "par_ctl": ("UPLI-PAR-1", {}, {}, {}),
    "par_data": ("UPLI-PAR-2", {}, {}, {}),
    "par_credit": ("UPLI-PAR-1", {}, {}, {}),
}

INJECT_NAMES = sorted(INJECTIONS)
