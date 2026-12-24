"""Protocol rules the VIP checks, each with an ID and the spec section it comes from.

The ID goes into every error message, so a failure points straight at the rule; the table is also the
compliance matrix (README.md lists it). Spec text is not copied here, only section numbers.
"""
from __future__ import annotations

# ID -> (CS section, what is checked)
RULES = {
    # connection, credits, TDM
    "UPLI-CONN-1": ("4.1, 4.3", "ClkReq / ClkAck signals stay asserted until reset"),
    "UPLI-CONN-2": ("2.7.8, 4.3", "no beat before both halves of the interface are connected"),
    "UPLI-CONN-3": ("2.7.8, 4.3", "no credit return before that side's outbound half is connected"),
    "UPLI-CR-1": ("2.6, 2.7.4", "a beat only after CreditInitDone was seen for more than one cycle"),
    "UPLI-CR-2": ("2.6, 2.7.8", "a beat only with a credit of its class (VC or pool) on its port"),
    "UPLI-CR-3": ("2.6", "a credit return carries 1..4 credits"),
    "UPLI-CR-4": ("2.6", "when the interface is idle every credit has been returned (end of test)"),
    "UPLI-CR-5": ("2.6", "the initial release per port, VC and pool is exactly the receive buffers there"),
    "UPLI-TDM-1": ("2.5", "PortID follows the TDM phase locked by the first beat"),
    # request fields
    "UPLI-REQ-1": ("2.7.4.4", "ReqAddr[1:0] = 0"),
    "UPLI-REQ-2": ("2.7.4.7, 2.8", "a request does not cross a 256 B boundary"),
    "UPLI-REQ-3": ("2.7.4", "ReqNumBeats + 1 = OrigData beats of the request; 0 on read-class requests"),
    "UPLI-REQ-4": ("2.7.4.7", "WriteFull: whole 64 B beats; Block requests: 256 B aligned, BlockRead ReqAttr 0xFF"),
    "UPLI-REQ-5": ("2.7.4.7, Table 2-12", "ReqCmd is a defined command or VDC"),
    "UPLI-REQ-6": ("2.7.4", "ReqAuthTag is zero when authentication is not active"),
    "UPLI-PORT-1": ("2.7.9", "requests to one 256 B region leave on one port"),
    "UPLI-ATOM-1": ("2.8", "atomic geometry (element alignment, one beat) and whole-element ByteEnables"),
    # data beats
    "UPLI-DATA-1": ("2.7.8, 2.8", "first OrigData beat with its Req, the rest on the port's next slots, "
                    "Offset 0..NumBeats, Last on the final one"),
    "UPLI-DATA-2": ("2.7.8, 2.7.5.3", "RdRsp: multi-beat mode (contiguous, in order) or single-beat mode "
                    "(NumBeats 0, any order); every beat of the request exactly once, Last on the final one"),
    "UPLI-DATA-3": ("2.7.8", "no write / atomic Req on a port while the previous one's OrigData is incomplete"),
    "UPLI-WBE-1": ("2.8", "Write ByteEnables zero outside ReqAddr/ReqLen; WriteFull ByteEnables all ones"),
    # responses
    "UPLI-TAG-1": ("2.7.4", "a Tag is not reused on a port while its request is outstanding"),
    "UPLI-TAG-2": ("2.7.5, 2.7.6", "a response matches an outstanding request (Dst = ReqSrc, Tag) on the "
                   "channel its command uses"),
    "UPLI-RSP-1": ("2.7.5.1, 2.7.6.1", "status is defined; INC-MixedResponses only for Collective / Block requests (Table 6-1); "
                   "ISOLATE only where allowed"),
    "UPLI-RSP-2": ("2.7.5, 2.7.6", "response VC matches the request VC"),
    "UPLI-RSP-3": ("2.7.8", "a WrRsp no earlier than the cycle after the request's last OrigData beat"),
    "UPLI-RSP-4": ("2.7.5, 2.7.6", "RspTypeInfo names the type of the request (unicast / collective / block)"),
    "UPLI-TO-1": ("3.1.3", "every request gets its response within the timeout"),
    "UPLI-ISO-1": ("3.1.3", "no new request after the Originator received ISOLATE"),
    # parity
    "UPLI-PAR-1": ("3.1.1, 3.1.2", "control parity: *Vld, Req / ReqAddr / OrigData fields / RdRsp / WrRsp, "
                   "CreditVld and Credit fields"),
    "UPLI-PAR-2": ("3.1.1, 3.1.2", "data parity: OrigData, OrigDataByteEn, RdRspData"),
    # end to end
    "UPLI-ORD-1": ("2.7.9", "requests of one source/destination pair, VC and 256 B region arrive in order"),
    "UPLI-ROUTE-1": ("2.7.4", "a request reaches the Completer whose ID it names (ReqDstPhysAccID)"),
    "SB-DATA-1": ("-", "read data matches what was written (scoreboard)"),
    "SB-RSP-1": ("-", "no error response (status or DataError) unless the test allows one (scoreboard)"),
    # DL: every DL flit a DL transmits, before the channel (ualink.dl model)
    "DL-TX-1": ("DL", "a transmitted DL flit has a good CRC"),
    "DL-TX-2": ("DL", "the flit header op is not reserved"),
    "DL-TX-3": ("DL", "an explicit flit header at least every 7 flits"),
    "DL-TX-4": ("DL", "a NOP flit carries no payload"),
    "DL-TX-5": ("DL", "flit sequence numbers continue (or are announced by an explicit header)"),
    "DL-TX-6": ("DL", "a payload flit is new or a replay identical to the original"),
    "DL-TX-7": ("DL", "new payload flits unpack under the packing rules"),
    "DL-TX-8": ("DL", "the TL flits carried are the TL flits handed to the DL, in order"),
    "DL-MSG-1": ("DL 2.4", "every transmitted DL message DWord is a defined uncompressed message with legal command"),
    "DL-SEQ-1": ("DL 2.6.6.1", "flit sequence numbers and Ack/ReplayReq sequence numbers are in 1..511 (never 0)"),
    "DL-PACE-1": ("DL 2.4.2.2, 2.5", "a port admits TL flits at the peer's TL rate, normalised to the port's width, not faster"),
    "DL-RESIL-1": ("DL 2.7.1", "Link Resiliency sub state machine transitions and the replay logic reset they cause"),
    "DL-RESIL-2": ("DL 2.6.6.11", "after an unfold, flits created at the folded width are replayed at the folded rate"),
    "DLPL-1": ("DL App. B", "DL-PL interface: a flit starts only between flits and is 10 beats long"),
    # TL: every TL flit unpacked from a transmitted DL flit (ualink.tl model)
    "TL-FLIT-1": ("5.1-5.9, 8.5", "every TL flit obeys half-flit sequencing, field layout, cache, rate, FC-OR and auth rules"),
    "TL-INIT-1": ("5.8, Table 5-4", "every TL message has a defined type and INIT_CREDIT_DONE precedes transactions"),
    "TL-FC-1": ("5.8", "every TL flow-control field grants a positive count to a legal credit class and VC"),
    "TL-FC-2": ("2.7.8, 9.5", "credit returns, and the responses that need them, progress during a stream of requests"),
    "TL-SHARED-1": ("5.8", "a TL that advertises Shared Data Buffer mode holds its pool data credits as either kind"),
    "TL-RXERR-1": ("5.3", "after an error on the TL Rx interface no received TL flit is forwarded"),
    "TL-DRAIN-1": ("5.1-5.3", "at end of test no partial multi-half-flit TL request or response remains open"),
    # UALinkSec wire protocol (CS 8.5)
    "SEC-WIRE-1": ("8.5.7.4.1, 8.7", "KeyDerive requests use CMD_WRITE_MSG, reserved tag, legal MetaData/Attr, 1 beat"),
    "SEC-WIRE-2": ("8.5.1, 8.5.7", "KeyDerive responses use matching channel and protected items carry valid AuthTags"),
    # Reconciliation Sublayer: 64B/66B stream (DL/PL 3.2, 3.3.7)
    "RS-TX-1": ("DL/PL 3.2", "every transmitted 64B/66B block has a valid sync header (01 data or 10 control)"),
    "RS-TX-2": ("DL/PL 3.2.4", "every transmitted control block uses a defined UALink block type and ordered set"),
    "RS-TX-3": ("DL/PL 3.2.4", "every 80-block Flit Code Sequence aligns on 10-word boundaries and never mixes data and control"),
    "RS-TX-4": ("DL/PL 3.2.4.6, 3.3.7", "pcs_tx_am matches Start Flit header blocks (0..7) and never asserts on a data flit"),
    # PCS / RS(544,514) FEC at the 544-bit PMA interface (DL/PL 3.3, 3.4)
    "PCS-TX-1": ("DL/PL 3.4.2.4", "every transmitted 5440-bit PMA codeword is a valid RS(544,514) codeword (zero parity residual)"),
    "PCS-TX-2": ("DL/PL 3.3.7, 3.4.2.3", "every transmitted AM/RAM codeword matches all 20 lane marker patterns, complements, and padding"),
    "PCS-TX-3": ("DL/PL 3.4.2.1-2", "every non-AM 257-bit block de-transcodes and descrambles into 4 valid 64B/66B blocks"),
    "PCS-TX-4": ("DL/PL 3.3", "pma_tx_port_id stays within 0..NPL-1 and follows the locked TDM phase"),
    # APB3 management bus (AMBA APB3 / CS 3.1)
    "APB-1": ("APB3", "penable only asserts one cycle after psel setup and drops or starts new setup after pready"),
    "APB-2": ("APB3", "paddr, pwrite, and write pwdata stay stable throughout an APB transfer until pready"),
    "APB-3": ("APB3", "pslverr only asserts when psel, penable, and pready are all high"),
    # collectives (CS chapter 6)
    "COLL-RSP-1": ("6.2, 6.3, Table 6-1", "collective response type, reduced status, reduced ReadReduce data/error marks, or TARGET ABORT"),
    "COLL-REP-1": ("6.2.2", "every group member receives exact expected collective replicas and non-members receive none"),
    "COLL-MEM-1": ("6.2", "multicast write and AtomicNR member memory matches the reference model"),
    "COLL-BLK-1": ("6.3", "BlockRead / BlockWriteFull address, alignment, length, attributes and context match the Block Collective"),
    "COLL-BLK-2": ("6.3", "Block Collective status buffers and output lines match the reference model"),
    # system: status of the blocks under test
    "SYS-ERR-1": ("-", "no block reports an error on its status outputs (UPLI, TL, DL, RS, resiliency)"),
    "RAS-DROP-1": ("3.1.3, 3.1.4", "every Link Down and every UPLI Control Error puts the TL into Drop Mode and is logged"),
    "CSR-IRQ-1": ("docs/csr.md", "every new error event sets its IRQ_STATUS bit, also after firmware cleared it"),
    "SYS-LINK-1": ("-", "no link goes down unless the test expects it"),
    "SYS-LINK-2": ("3.1.4.3", "traffic runs again after a Link Down, without a reset of the station"),
    "SYS-LINK-4": ("3.1.4.3", "after a Link Down a switch port stays in Drop Mode: no later request passes a lost one"),
    "SYS-LINK-5": ("3.1.4.3", "a Link Down does not stop the Collectives of accelerators that do not use the link"),
    "SYS-LINK-3": ("DL 2.7.1", "a link reset happens on both sides, and what the old session still sends is no LLR error"),
    "SYS-SEC-1": ("-", "UALinkSec: every port ready, no failure, no authentication failure, keys rolled"),
    "SYS-SEC-2": ("8.5.7, 3.1.4.3", "after a Link Down UALinkSec reports the old keys and runs with new ones"),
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
