"""Protocol rules the VIP checks, each with an ID and the spec section it comes from.

The ID goes into every error message, so a failure points straight at the rule; the table is also the
compliance matrix (README.md lists it). Spec text is not copied here, only section numbers.
"""
from __future__ import annotations

# ID -> (CS section, what is checked)
RULES = {
    "UPLI-CONN-1": ("4.1, 4.3", "ClkReq / ClkAck signals stay asserted until reset"),
    "UPLI-CONN-2": ("4.3", "no beat before both halves of the interface are connected"),
    "UPLI-CONN-3": ("4.3", "no credit return before that side's outbound half is connected"),
    "UPLI-CR-1": ("2.6", "a beat only after CreditInitDone was seen for more than one cycle"),
    "UPLI-CR-2": ("2.6", "a beat only with a credit of its class (VC or pool) on its port"),
    "UPLI-CR-3": ("2.6", "a credit return carries 1..4 credits"),
    "UPLI-TDM-1": ("2.5", "PortID follows the TDM phase locked by the first beat"),
    "UPLI-DATA-1": ("2.7", "OrigData beats of a request in order: Offset 0..NumBeats, Last on the final one"),
    "UPLI-DATA-2": ("2.7", "RdRsp beats of a request in order: Offset 0..NumBeats, Last on the final one"),
    "UPLI-TAG-1": ("2.7", "a Tag is not reused on a port while its request is outstanding"),
    "UPLI-TAG-2": ("2.7", "a response matches an outstanding request of the right kind"),
    "SB-DATA-1": ("-", "read data matches what was written (scoreboard)"),
}


class Checker:
    """Collects rule violations for one component; they fail the test in check_phase."""

    def __init__(self, logger, where):
        self.logger, self.where, self.errors = logger, where, []

    def fail(self, rule, msg, cycle=None):
        assert rule in RULES, rule
        at = f" @c{cycle}" if cycle is not None else ""
        text = f"[{rule}] {self.where}{at}: {msg}  (CS {RULES[rule][0]})"
        self.errors.append(text)
        if len(self.errors) <= 20:
            self.logger.error(text)

    def expect(self, cond, rule, msg, cycle=None):
        if not cond:
            self.fail(rule, msg, cycle)
        return cond
