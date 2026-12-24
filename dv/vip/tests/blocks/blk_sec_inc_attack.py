"""INC security under attack (CS 8.5.11, 8.6.2, 8.6.7), and IV uniqueness (8.5.7.3).

Bench, traffic and checks are those of blk_sec_inc. Each test changes what the model neighbour puts on the link, once;
the DUT must report one integrity failure and isolate the neighbour, and nothing false may be delivered:

  request cases   one collective Request is altered, replayed, lost before the next one, sent in clear, or protected with
                  another key, port, direction or the accelerators' end-to-end keys. Unicast must go on (8.6.7).
  response cases  the same for one collective Response
  neighbour cases every collective comes from a neighbour with swapped master keys or another port number

SecIvTest: no (key, IV) pair is used twice, over KeyDerive flows and a master key swap.
"""
from contextlib import contextmanager
from dataclasses import replace

import cocotb
import pyuvm
from cocotb.triggers import FallingEdge

import blk_sec_inc as m
from ualink.sec import fields as f
from ualink.sec.engine import IncLink, SecCfg, SecPort, Txn
from ualink_vip.block import BlockTest

CFG = SecCfg(threshold=16)
TAMPER_TAG = 0x6F0                 # tag of the Request that blk_sec_inc tampers with
NTH_RSP = 6                        # the collective Response of its kind that is attacked, by number


def hdr(**flip):
    return lambda t: setattr(t, "hdr", replace(t.hdr, **{k: getattr(t.hdr, k) ^ x for k, x in flip.items()}))


def beat(**flip):
    def go(t):
        b = t.beats[-1]
        t.beats[-1] = replace(b, **{k: getattr(b, k) ^ x for k, x in flip.items()})
    return go


REQ_FLIPS = {"tag_lsb": hdr(auth_tag=1), "tag_msb": hdr(auth_tag=1 << 63), "data": beat(data=1 << 300),
             "be": beat(byte_en=1 << 9), "poison": beat(poison=True), "cmd": hdr(cmd=1), "txn_tag": hdr(tag=4),
             "src": hdr(src=2), "dst": hdr(dst=1), "attr": hdr(attr=1), "meta": hdr(meta=1), "len": hdr(len=1),
             "vc": hdr(vc=1), "asi": hdr(asi=1), "addr_lo": hdr(addr=1 << 2), "addr_mid": hdr(addr=1 << 12),
             "addr_hi": hdr(addr=1 << 50)}
OTHER_KEYS = ("wrong_key", "wrong_port", "wrong_dir", "e2e_key")
REQ_CASES = (*REQ_FLIPS, "replay", "replay_old", "drop", "clear", *OTHER_KEYS)
RSP_CASES = [("rdrsp", x) for x in ("tag", "data", "status", "txn", "replay")] + \
            [("wrrsp", x) for x in ("tag", "status", "txn", "replay")]


@contextmanager
def patched(obj, name, new):
    old = getattr(obj, name)
    setattr(obj, name, new)
    try:
        yield
    finally:
        setattr(obj, name, old)


def copy(t):
    h = replace(t.hdr, beats=list(t.hdr.beats)) if t.kind != "req" else replace(t.hdr)
    return Txn(t.kind, h, list(t.beats))


def other_key(case, nbr, t):
    """The Request as a port with another key or identity would protect it: epoch 0, counter 0."""
    link = nbr.link
    mk = {"wrong_key": [bytes(32), bytes(32)], "e2e_key": m.MK}.get(case, m.INC_MK)
    p = SecPort(nbr.id, nbr.port + (case == "wrong_port"), [], [], CFG,
                link=IncLink(link.neighbour, link.port, mk, switch=link.switch != (case == "wrong_dir")))
    p.enable({})
    return p.from_acc(t)


async def attack_request(dut, case):
    real, sent, hits = SecPort.from_acc, [], []

    def from_acc(self, t):
        if self.link is None or t.kind != "req" or t.hdr.tag != TAMPER_TAG:
            out = real(self, t)
            if self.link is not None:
                sent.extend(copy(o) for o in out if o.kind == "req" and o.hdr.cmd in f.INC_CMDS)
            return out
        hits.append(t)
        with patched(SecPort, "from_acc", real):
            if case in ("replay", "replay_old"):         # an earlier collective, bit for bit
                out = [sent[-1 if case == "replay" else 0]]
            elif case == "drop":                         # one is lost, the next one arrives
                real(self, t)
                out = real(self, Txn("req", replace(t.hdr, tag=TAMPER_TAG + 1), t.beats))
            elif case in OTHER_KEYS:
                out = other_key(case, self, t)
            elif case == "clear":
                out = [Txn("req", replace(t.hdr, auth_tag=0), t.beats)]
            else:
                out = real(self, t)[:1]
        out = [copy(o) for o in out]
        if case in REQ_FLIPS:
            REQ_FLIPS[case](out[0])
        out[0].hdr = replace(out[0].hdr, addr=out[0].hdr.addr ^ (1 << 30))      # undoes blk_sec_inc's own flip
        return out

    with patched(SecPort, "from_acc", from_acc):
        await m.run(dut, CFG, 300, tamper_at=100)        # checks the isolation, and that unicast goes on
    assert len(hits) == 1, f"{len(hits)} attacks"


async def caught(dut, run, attacked=lambda: True):
    """blk_sec_inc without tamper_at stops at the first integrity failure on the link: here it has to."""
    try:
        await run
    except AssertionError as e:
        if "integrity failure on the link" not in str(e):
            raise
        assert attacked(), "integrity failure before the attack"
        assert m.bits(dut.st_auth_fail) == 1, f"{m.bits(dut.st_auth_fail)} integrity failures"
        return
    raise AssertionError("the attack was not detected" if attacked() else "the traffic had no Response to attack")


async def attack_response(dut, kind, what):
    real, seen, hits = SecPort.from_acc, [], []

    def from_acc(self, t):
        out = real(self, t)
        if self.link is None or t.kind != kind or not t.hdr.rsp_type:
            return out
        i = next(i for i, o in enumerate(out) if o.kind == kind and o.hdr.tag == t.hdr.tag)
        seen.append(copy(out[i]))
        if len(seen) == NTH_RSP:
            hits.append(t)
            o = out[i] = copy(out[i] if what != "replay" else seen[-2])
            if what == "data":
                o.hdr.beats[0] = replace(o.hdr.beats[0], data=o.hdr.beats[0].data ^ 1)
            elif what != "replay":
                k, x = {"tag": ("auth_tag", 1 << 40), "status": ("status", 1), "txn": ("tag", 1)}[what]
                setattr(o.hdr, k, getattr(o.hdr, k) ^ x)
        return out

    with patched(SecPort, "from_acc", from_acc):
        await caught(dut, m.run(dut, CFG, 300), attacked=lambda: bool(hits))


async def wrong_neighbour(dut, what):
    def port(i, port, peers, master, cfg, link=None):
        if link is not None and what == "key":
            link = replace(link, master=m.INC_MK[::-1])
        return SecPort(i, port + (link is not None and what == "port"), peers, master, cfg, link=link)

    with patched(m, "SecPort", port):
        await caught(dut, m.run(dut, CFG, 300))


async def unique_ivs(dut):
    seen, twice = set(), []

    async def watch():
        while True:
            await FallingEdge(dut.clk)
            for g in ("tg", "rg"):
                if m.bits(getattr(dut, f"{g}_start")):
                    k = (g, m.bits(getattr(dut, f"{g}_key")), m.bits(getattr(dut, f"{g}_iv")))
                    if k in seen:
                        twice.append(f"{g} {k[2]:#x}")
                    seen.add(k)
    cocotb.start_soon(watch())
    await m.run(dut, SecCfg(threshold=8), 400, swap_at=150)
    dut._log.info(f"{len(seen)} (key, IV) pairs, {len(twice)} of them twice")
    assert len(seen) > 300 and not twice, f"IV used again with the same key: {twice[:4]}"


def add(name, body, *args):
    """One pyuvm test per case."""
    async def go(dut):
        await body(dut, *args)
    cls = type(name, (BlockTest,), {"BODY": staticmethod(go), "__module__": __name__})
    globals()[name] = pyuvm.test()(cls)


for _c in REQ_CASES:
    add(f"Attack_req_{_c}", attack_request, _c)
for _k, _c in RSP_CASES:
    add(f"Attack_{_k}_{_c}", attack_response, _k, _c)
for _c in ("key", "port"):
    add(f"Attack_neighbour_{_c}", wrong_neighbour, _c)
add("SecIvTest", unique_ivs)
