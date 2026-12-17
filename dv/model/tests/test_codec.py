"""Generated Python codecs: self-consistency + spot checks against the spec tables."""
import random

import pytest

import ualink as u

TL_CLASSES = list(u.TL_FIELD_BY_FTYPE.values())
UPLI_CLASSES = [u.UpliReq, u.UpliRdrsp, u.UpliWrrsp, u.UpliOrigdata]


# ---------------------------------------------------------------- structural consistency
@pytest.mark.parametrize("cls", TL_CLASSES, ids=lambda c: c.__name__)
def test_tl_width_matches_sectors(cls):
    assert cls.WIDTH == cls.SECTORS * u.SECTOR_BITS


@pytest.mark.parametrize("cls", TL_CLASSES, ids=lambda c: c.__name__)
def test_tl_ftype_in_top_nibble(cls):
    raw = cls().pack()
    assert raw >> (cls.WIDTH - 4) == cls.FTYPE


@pytest.mark.parametrize("cls", TL_CLASSES + UPLI_CLASSES, ids=lambda c: c.__name__)
def test_roundtrip_random(cls):
    rng = random.Random(cls.__name__)
    for _ in range(200):
        raw = rng.getrandbits(cls.WIDTH)
        obj = cls.unpack(raw)
        assert obj.pack() == raw
        assert cls(**obj.fields()) == obj


@pytest.mark.parametrize("cls", TL_CLASSES + UPLI_CLASSES, ids=lambda c: c.__name__)
def test_out_of_range_rejected(cls):
    name, msb, lsb = cls.LAYOUT[-1]
    with pytest.raises(ValueError):
        cls(**{name: 1 << (msb - lsb + 1)})


def test_unknown_subfield_rejected():
    with pytest.raises(AttributeError):
        u.TlUncReq(nonexistent=1)


# ---------------------------------------------------------------- spot checks against the spec
def test_upli_widths_table_2_x():
    # sum of the info signal widths in Tables 2-2/2-15/2-18/2-21 (excluding Vld / parity)
    assert u.UpliReq.width_of("addr") == 57
    assert u.UpliReq.width_of("tag") == 11
    assert u.UpliRdrsp.width_of("data") == 512
    assert u.UpliOrigdata.width_of("byte_en") == 64
    assert u.UpliWrrsp.width_of("status") == 4


def test_unc_req_addr_is_dw_aligned_table_5_29():
    # ADDR [79:25] carries ReqAddr[56:2]
    assert u.TlUncReq.width_of("addr") == 55
    req_addr = 0x1_2345_6789_ABCC  # low 2 bits are 0
    f = u.TlUncReq(addr=req_addr >> 2)
    assert (f.pack() >> 25) & ((1 << 55) - 1) == req_addr >> 2


def test_cmp_req_addr_bits_table_5_31():
    # 14-bit ADDR = ReqAddr[19:6]
    assert u.TlCmpReq.width_of("addr") == 14


def test_fc_nop_is_all_zero_table_5_40():
    assert u.TlFcNop().pack() == 0
    assert u.Ftype.FC_NOP == 0


def test_fc_credit_formats():
    c = u.FcCmd(t=1, vc=2, count=5)
    assert c.pack() == 0b1_10_101
    d = u.FcData(t=0, vc=0, count=31)
    assert d.pack() == 31


def test_cmp_cmd_mapping_table_5_33():
    assert u.CMP_CMD_TO_REQ_CMD[0] == u.ReqCmd.READ
    assert u.CMP_CMD_TO_REQ_CMD[6] == u.ReqCmd.WRITE_FULL
    assert u.REQ_CMD_TO_CMP_CMD[u.ReqCmd.BLOCK_WRITE_FULL] == 7
    assert u.ReqCmd.ATOMIC_R not in u.REQ_CMD_TO_CMP_CMD  # atomics are not compressible


def test_req_cmd_bit5_means_origdata_table_2_12():
    # ReqCmd[5]=1 <=> has OrigData
    for cmd, (data, _rsp) in u.REQ_CMD_INFO.items():
        assert bool(cmd & 0x20) == (data != "none"), hex(cmd)


def test_message_types_table_5_28():
    assert u.TlMsg.NOP == 0x00
    assert u.TlMsg.INIT_CREDIT_DONE == 0x01
    assert u.TlMsg.DATA_POISONED == 0x20
