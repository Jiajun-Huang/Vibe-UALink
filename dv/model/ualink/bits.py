"""位精确结构体基类。

子类 (由 scripts/gen_fields.py 生成) 只需给出:
    WIDTH  = 总位宽
    LAYOUT = ((name, msb, lsb), ...)     与 SV packed struct 的位序完全一致

用法:
    f = TlUncReq(cmd=0x03, tag=5, addr=0x1234)
    raw = f.pack()                       # -> int
    g = TlUncReq.unpack(raw)             # -> TlUncReq, g == f
"""
from __future__ import annotations

from typing import ClassVar


class BitStruct:
    WIDTH: ClassVar[int] = 0
    LAYOUT: ClassVar[tuple[tuple[str, int, int], ...]] = ()
    FTYPE: ClassVar[int | None] = None

    __slots__ = ("_v",)

    def __init__(self, **kw: int) -> None:
        v = {name: 0 for name, _, _ in self.LAYOUT}
        if self.FTYPE is not None:
            v["ftype"] = self.FTYPE
        for k, val in kw.items():
            if k not in v:
                raise AttributeError(f"{type(self).__name__} 没有子字段 {k!r}")
            v[k] = val
        object.__setattr__(self, "_v", v)
        for name, msb, lsb in self.LAYOUT:
            self._check(name, msb, lsb, v[name])

    @staticmethod
    def _check(name: str, msb: int, lsb: int, val: int) -> None:
        w = msb - lsb + 1
        if not 0 <= int(val) < (1 << w):
            raise ValueError(f"{name}={val:#x} 超出 {w} 位")

    @classmethod
    def width_of(cls, name: str) -> int:
        for n, msb, lsb in cls.LAYOUT:
            if n == name:
                return msb - lsb + 1
        raise AttributeError(name)

    def __getattr__(self, name: str) -> int:
        try:
            return object.__getattribute__(self, "_v")[name]
        except KeyError:
            raise AttributeError(f"{type(self).__name__} 没有子字段 {name!r}") from None

    def __setattr__(self, name: str, val: int) -> None:
        for n, msb, lsb in self.LAYOUT:
            if n == name:
                self._check(n, msb, lsb, val)
                self._v[name] = int(val)
                return
        raise AttributeError(f"{type(self).__name__} 没有子字段 {name!r}")

    def pack(self) -> int:
        raw = 0
        for name, _, lsb in self.LAYOUT:
            raw |= int(self._v[name]) << lsb
        return raw

    @classmethod
    def unpack(cls, raw: int):
        if not 0 <= raw < (1 << cls.WIDTH):
            raise ValueError(f"raw 超出 {cls.WIDTH} 位")
        obj = cls.__new__(cls)
        object.__setattr__(obj, "_v", {
            name: (raw >> lsb) & ((1 << (msb - lsb + 1)) - 1) for name, msb, lsb in cls.LAYOUT
        })
        return obj

    def fields(self) -> dict[str, int]:
        return dict(self._v)

    def __eq__(self, other: object) -> bool:
        return type(self) is type(other) and self._v == other._v  # type: ignore[attr-defined]

    def __hash__(self) -> int:
        return hash((type(self).__name__, self.pack()))

    def __repr__(self) -> str:
        body = ", ".join(f"{k}={v:#x}" for k, v in self._v.items() if v)
        return f"{type(self).__name__}({body})"
