# RAS and management interpretation notes (CS 3.1, 3.1.1-3.1.4)

What `ualink_ras`, `upli_parity`, `ualink_csr` and the test agent's Originator do where the spec leaves a
choice open.

| # | Spec | Question | Decision |
|---|---|---|---|
| A1 | 3.1.3, 3.1.4 | Drop Mode scope at an accelerator TL. | All ports, for a Link Down and for a UPLI Control Error alike (3.1.4.3: the Originator goes to Isolation Mode anyway). Configurable off (`CFG.ras_en` = 0: errors are only logged). |
| A2 | 3.1.3 | Where Drop Mode drops. | Between the UPLI channel blocks and the TL, both directions, every channel: inbound beats are popped (their credits return), TL output is consumed. Beats already handed to the UPLI output buffers before Drop Mode may still go out; a multi-beat read response only partly buffered then stays there until reset (3.1.3 item 5 allows terminating bursts). |
| A3 | 3.1.4.3, Fig. 3-9 | The ISOLATE Write Response. | One per Link Down event, on the port of the down link, status ISOLATE (0xF), tag 0, unicast, from the pool credits the Originator gave. Not sent for Control Errors (the Originator times out instead, Table 3.1.4). |
| A4 | 3.1.4.2 | What counts as a UPLI Control Error at the station. | Parity (`upli_parity`: Vld, control, ReqAddr, CreditVld and Credit fields) and the station's own checks: PortID out of range, buffer overflow, credit errors, TDM violations (`UPLI_ERR`). The parity errors are the spec's Control Errors; the station's checks are Protocol Errors (3.1.2), which the table in 3.1.4 handles the same way. Every violation counts, also after `ras_clr` left Drop Mode. A beat without a credit is dropped without using or returning one, and a credit return beyond what the counter holds is dropped, so the credit counts stay right. AuthTag parity is not checked (no UALinkSec yet). |
| A5 | 3.1.2, 3.1.4.2 | A beat with a control parity error. | Dropped at the boundary; its credit is not returned (3.1.3 item 3: "certain errors corrupt information necessary to return credits accurately"). A credit return with bad parity is dropped likewise. |
| A6 | 3.1.4.1 | Data Errors. | OrigData data or byte-enable parity, RdRsp data parity: OrigDataError / RdRspDataError set and the beat forwarded; counted (`RAS_POISON_CNT`). The TL then carries a Data-Poisoned message for the beat (tl_notes 10), so the data itself does not arrive. No "Data Errors as Control Errors" mode. |
| A7 | 3.1.3 | Leaving Drop Mode. | Only by firmware (`CTRL.ras_clr`, clears the log too) or reset. The TL is not reset by it: the Manageability spec's recovery (station or accelerator reset) is outside this IP. |
| A8 | 3.1.3 | Isolation Mode at the accelerator's Originator. | Outside the station; modelled by the test agent: on ISOLATE or when a request's watchdog expires, all ports: no new requests (started bursts finish), dummy CMPTO for every outstanding request, responses discarded with credits returned. |
| A9 | Manageability spec | Register interface. | Not defined by the UALink specs used here: this IP's map (`docs/csr.md`) on APB3, one interrupt line. |
