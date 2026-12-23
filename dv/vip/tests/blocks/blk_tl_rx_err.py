"""TL Rx error rule (CS 5.3): after an error on the TL Rx interface no received TL flit may be forwarded."""
import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

from ualink._gen import Ftype, ReqCmd, TlCmpReq, UpliOrigdata, UpliReq
from ualink.tl import Flit, PackerConfig, TlTxPacker, TxSequencer
from ualink.tl.upli import req_to_tl
from ualink_vip.block import BlockTest
from ualink_vip.tlflit.stim import ALL_BE, bits


def write64(tag):
    """64-byte WriteFull; data and address both name the tag."""
    hdr = UpliReq(port_id=0, asi=0, auth_tag=0, src_phys_acc_id=1, dst_phys_acc_id=5, tag=tag, num_beats=0, addr=0x7_0000_0000 + 64 * tag,
                  cmd=ReqCmd.WRITE_FULL, len=15, attr=0, meta_data=0, vc=0, pool=0)
    return hdr, [UpliOrigdata(port_id=0, data=data_of(tag), byte_en=ALL_BE, offset=0, last=1, error=0, vc=0, pool=0)]


def data_of(tag):
    return int.from_bytes(tag.to_bytes(4, "big") * 16, "big")


def flits_of(packer):
    return TxSequencer(packer).run()


async def start(dut, zero):
    cocotb.start_soon(Clock(dut.clk, 2, unit="ns").start())
    for s in zero:
        getattr(dut, s).value = 0


async def reset(dut):
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


async def rx_stop_after_error(dut, chk):
    """CS 5.3: "Any errors occurring on the TL Rx interface (detected by an implementation specific error detection
    scheme) are uncorrectable [...] The Rx TL interface on which the error occurs stops forwarding all received TL
    Flits after an error is detected." Three errors tl_rx detects, each followed by correct writes."""
    await start(dut, ("flit_valid", "req_ready", "orig_ready", "rdrsp_ready", "wrrsp_ready"))
    got_req, got_dat = [], []

    async def send(flits):
        for f in flits:
            dut.flit_valid.value = 1
            dut.flit.value = f.raw
            dut.flit_m0.value, dut.flit_m1.value = int(f.m0), int(f.m1)
            await FallingEdge(dut.clk)
        dut.flit_valid.value = 0

    async def drain(cycles):
        for _ in range(cycles):
            dut.req_ready.value = dut.orig_ready.value = 1
            if bits(dut.req_valid):
                got_req.append(UpliReq.unpack(bits(dut.req)))
            if bits(dut.orig_valid):
                got_dat.append(UpliOrigdata.unpack(bits(dut.orig)))
            await FallingEdge(dut.clk)
        dut.req_ready.value = dut.orig_ready.value = 0

    def writes(tags):
        p = TlTxPacker(PackerConfig(use_addr_cache=False))
        for t in tags:
            p.push_req(req_to_tl(*write64(t)))
        return flits_of(p)

    empty_way = TlCmpReq(ftype=int(Ftype.CMP_REQ), cmd=0b110, vchan=0, asi=0, tag=0x99, pool=1, len=0, metadata=0,
                         addr=0x55, srcaccid=1, dstaccid=5, cway=2).pack()
    cases = (
        # 10 writes against 8 Request CMD credits (16 data credits) while the UPLI side is stopped
        ("credit overflow", writes(range(10)), 8, 8),
        ("compressed request to an empty cache entry", writes([0]) + [
            Flit.of(empty_way, data_of(0x99) & ((1 << 256) - 1)), Flit.of(0, data_of(0x99) >> 256)], 1, 2),
        ("illegal FTYPE", writes([0]) + [Flit.of(0xF << 28, 0)], 1, 1),
    )
    for name, flits, good, bit in cases:
        await reset(dut)
        got_req.clear()
        got_dat.clear()
        await send(flits)
        await ClockCycles(dut.clk, 6)
        await FallingEdge(dut.clk)
        err = bits(dut.err)
        assert err == 1 << bit, f"{name}: err {err:#x}, only bit {bit} expected"
        await drain(30)
        await send(writes(range(0x40, 0x44)))
        await drain(40)
        pairs = [(r.tag, d.data >> 480) for r, d in zip(got_req, got_dat)]
        dut._log.info(f"{name}: err {err:#x}, (request tag, tag in its data) forwarded: "
                      f"{[(hex(a), hex(b)) for a, b in pairs]}")
        late = [hex(r.tag) for r in got_req[good:]]
        if late:
            chk.fail("TL-RXERR-1", f"{name}: requests {late} forwarded after the error was detected")
        bad = [f"{r.tag:#x} (addr {r.addr:#x}) with data of {d.data >> 480:#x}, OrigDataError {d.error}"
               for r, d in zip(got_req, got_dat) if r.tag != d.data >> 480 and not d.error]
        if bad:
            chk.fail("TL-RXERR-1", f"{name}: write data given to the wrong request: {bad}")
        wrong = [f"{r.tag:#x} at {r.addr:#x}" for r in got_req if r.tag == 0x99]
        if wrong:
            chk.fail("TL-RXERR-1", f"{name}: forwarded with an invented address: {wrong}")


@pyuvm.test()
class RxStopAfterErrorTest(BlockTest):
    BODY = staticmethod(rx_stop_after_error)
