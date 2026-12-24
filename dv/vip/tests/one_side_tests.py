"""A fault close to the DL Up fault delay, so that only one side times out (DL 2.7.1.2, 2.7.1.4).

A Local Fault at b ends just before b's delay. a sees Remote Fault a little longer, goes to DL Fault and resets its
replay logic; b is still in DL Up. b has to follow (a sends Idle), or the two sides go on with different sequence
numbers. And what b sends until then is not for a's new session: no LLR errors at a.
"""
import pyuvm

from station_tests import NP, StationTest, sig
from ualink_vip.pl import RsPlCfg


@pyuvm.test()
class OneSideFaultTest(StationTest):
    N = 400
    SC = dict(allow_resets=True, allow_drop=True, watchdog=20000 * NP)

    def link_cfg(self):
        return RsPlCfg(lf=[("b", 0, 3600, 780)])        # DL_FAULT_DELAY = 800 in the harness

    def scenario(self):
        self.err = {(s, idle): 0 for s in "ab" for idle in ("link down", "link up")}
        prev = {}

        def hook(cyc):
            for s in "ab":
                if sig(s, "dl_ev") & 8 and s in prev:    # dl_ev comes one cycle after the event
                    self.err[(s, "link down" if prev[s] <= 1 else "link up")] += 1
                prev[s] = sig(s, "link_state") & 3
        self.ctl.hooks.append(hook)

    async def finish(self):
        r = self.ctl.link.resets
        self.logger.info(f"link resets {dict(r)}, LLR errors {self.err}")
        assert r[("a", 0)], "a did not reset its link: the fault does not test this"
        if not r[("b", 0)]:
            self.chk.fail("SYS-LINK-3", f"only a reset the link, b did not follow; LLR errors {self.err}")
        if any(self.err.values()):
            self.chk.fail("SYS-LINK-3", f"LLR errors after a link reset: {self.err}")
        # stop here: requests stuck in the stations would also fail the credit checks at the end
        assert not self.chk.errors, self.chk.errors[0]
        self.ctl.checked = True                         # the traffic after a reset is for recovery_tests.py
