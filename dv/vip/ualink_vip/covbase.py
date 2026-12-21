"""Lightweight pure-Python functional coverage container compatible with ualink_vip.covreport.

Each layer (TL/SEC, DL, RS, PCS, INC/BC, APB/CSR) subclasses LayerCoverage, declares its spec-derived
coverpoints and crosses via point() / cross(), samples them inside the layer's protocol checker, and
exports $COV_DIR/<tag>_<layer>_<prefix>.yml in the exact YAML format that covreport.py merges alongside
UpliCoverage (cocotb-coverage).
"""
from __future__ import annotations

import os
from collections import OrderedDict

import yaml


class LayerCoverage:
    """Spec-driven functional covergroup container with zero global mutable state."""

    LAYER: str = "layer"
    GROUP_SPEC: dict[str, str] = {}

    def __init__(self, prefix: str):
        self.prefix = prefix
        self.root = f"{self.LAYER}_{prefix}"
        self._items: OrderedDict[str, dict] = OrderedDict()
        self._crosses: dict[tuple[str, str], tuple[str, str, set[tuple[str, str]]]] = {}

    def point(self, group: str, name: str, bins: list[str] | tuple[str, ...], at_least: int = 1):
        key = f"{self.root}.{group}.{name}"
        self._items[key] = {"at_least": at_least, "bins": {str(b): 0 for b in bins}}

    def cross(self, group: str, name: str, bins_a: list[str] | tuple[str, ...],
              bins_b: list[str] | tuple[str, ...], ignore: set[tuple[str, str]] | tuple = (), at_least: int = 1):
        ign = set(ignore)
        key = f"{self.root}.{group}.{name}"
        self._items[key] = {
            "at_least": at_least,
            "bins": {f"{a} x {b}": 0 for a in bins_a for b in bins_b if (a, b) not in ign},
        }
        self._crosses[(group, name)] = (key, ign)

    def hit(self, group: str, name: str, val: str):
        it = self._items.get(f"{self.root}.{group}.{name}")
        if it is not None:
            k = str(val)
            if k in it["bins"]:
                it["bins"][k] += 1

    def hit_cross(self, group: str, name: str, val_a: str, val_b: str):
        it = self._items.get(f"{self.root}.{group}.{name}")
        if it is not None:
            k = f"{val_a} x {val_b}"
            if k in it["bins"]:
                it["bins"][k] += 1

    def summary(self) -> tuple[int, int, dict[str, tuple[int, int]]]:
        """-> (total_covered, total_bins, {group: (covered, size)})."""
        by_group: dict[str, list[int]] = {}
        tot_c = tot_n = 0
        for full, it in self._items.items():
            grp = full.split(".", 2)[1]
            c = sum(1 for h in it["bins"].values() if h >= it["at_least"])
            n = len(it["bins"])
            tot_c += c
            tot_n += n
            g = by_group.setdefault(grp, [0, 0])
            g[0] += c
            g[1] += n
        return tot_c, tot_n, {g: (v[0], v[1]) for g, v in by_group.items()}

    def to_dict(self, tag: str) -> dict:
        return {
            "meta": {"tag": tag, "layer": self.LAYER, "prefix": self.prefix},
            "items": {
                k: {"at_least": it["at_least"], "bins": dict(it["bins"])}
                for k, it in self._items.items()
            },
        }

    def export(self, tag: str | None, out_dir: str | None = None) -> str | None:
        out = out_dir if out_dir is not None else os.environ.get("COV_DIR")
        if not out or not tag:
            return None
        os.makedirs(out, exist_ok=True)
        path = os.path.join(out, f"{tag}_{self.LAYER}_{self.prefix}.yml")
        with open(path, "w") as fh:
            yaml.safe_dump(self.to_dict(tag), fh, sort_keys=True)
        return path
