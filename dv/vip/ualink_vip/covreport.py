"""Merge multi-layer UALink VIP coverage files and report closure & holes.

    python -m ualink_vip.covreport build/cov/*.yml [--merged merged.yml] [--md report.md] [--min-pct 80]

Input: per-test YAML files written by UpliCoverage and LayerCoverage subclasses
({meta, items: {name: {at_least, bins: {bin: hits}}}}).
By default, per-instance prefixes (e.g. upli_a_o, dl_a0, tl_b1) are folded into canonical layer keys
(<layer>.<group>.<point>) so hits merge across stations, ports, and runs; pass --by-instance to keep
every instance separate.
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict

import yaml

from .apb.coverage import GROUP_SPEC as APB_SPEC
from .coll.coverage import GROUP_SPEC as COLL_SPEC
from .covhtml import build_payload, parse_lcov_info, write_html_report
from .dl.coverage import GROUP_SPEC as DL_SPEC
from .pl.coverage import PCS_GROUP_SPEC as PCS_SPEC
from .pl.coverage import RS_GROUP_SPEC as RS_SPEC
from .tlflit.coverage import GROUP_SPEC as TL_SPEC
from .upli.coverage import GROUP_SPEC as UPLI_SPEC

GROUP_SPEC: dict[str, str] = {}
for _d in (UPLI_SPEC, TL_SPEC, DL_SPEC, RS_SPEC, PCS_SPEC, COLL_SPEC, APB_SPEC):
    GROUP_SPEC.update(_d)

LAYER_ORDER = ("upli", "tl", "sec", "dl", "rs", "pcs", "inc", "bc", "apb", "csr")


def canonical_name(name: str, by_instance: bool = False) -> str:
    if by_instance:
        return name
    parts = name.split(".")
    if len(parts) < 3:
        return name
    layer = parts[0].split("_", 1)[0]
    return ".".join([layer, *parts[1:]])


def layer_of(group: str) -> str:
    """Display layer bucket for a group key (e.g. 'tl.sec' -> 'sec', 'upli.req' -> 'upli')."""
    parts = group.split(".")
    g = parts[-1]
    if g in ("sec", "inc", "bc", "csr", "apb", "tl", "dl", "rs", "pcs"):
        return g
    return parts[0].split("_", 1)[0]


def merge(files, by_instance: bool = False):
    items = defaultdict(lambda: {"at_least": 1, "bins": defaultdict(int)})
    runs = []
    seen_runs = set()
    for f in files:
        with open(f) as fh:
            d = yaml.safe_load(fh)
        if not d or "items" not in d or ("runs" in d and "meta" not in d):
            continue
        tag = d.get("meta", {}).get("tag", f)
        if tag not in seen_runs:
            seen_runs.add(tag)
            runs.append(tag)
        for raw_name, it in d["items"].items():
            name = canonical_name(raw_name, by_instance=by_instance)
            m = items[name]
            m["at_least"] = max(m["at_least"], it.get("at_least", 1))
            for b, h in it["bins"].items():
                m["bins"][str(b)] += h
    return runs, items


def summarize(items):
    """-> {group: [(point, covered, size, holes)]}, group = everything before the point name."""
    out = defaultdict(list)
    for name in sorted(items):
        it = items[name]
        group, point = name.rsplit(".", 1)
        holes = [b for b, h in it["bins"].items() if h < it["at_least"]]
        out[group].append((point, len(it["bins"]) - len(holes), len(it["bins"]), holes))
    return out


def totals(items) -> tuple[int, int]:
    tot_c = tot_n = 0
    for it in items.values():
        n = len(it["bins"])
        c = sum(1 for h in it["bins"].values() if h >= it["at_least"])
        tot_c += c
        tot_n += n
    return tot_c, tot_n


def report(runs, items):
    s = summarize(items)
    lines = [f"# UALink Full-Stack VIP Functional Coverage ({len(runs)} runs)", ""]
    tot_c = tot_n = 0
    by_layer: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    group_rows = []
    for group, pts in s.items():
        c = sum(p[1] for p in pts)
        n = sum(p[2] for p in pts)
        tot_c, tot_n = tot_c + c, tot_n + n
        lay = layer_of(group)
        by_layer[lay][0] += c
        by_layer[lay][1] += n
        spec = GROUP_SPEC.get(group.split(".")[-1], "")
        group_rows.append(f"| {group} | {spec} | {c}/{n} | {100 * c / max(n, 1):.1f}% |")

    layer_rows = []
    ordered_layers = [k for k in LAYER_ORDER if k in by_layer] + [k for k in sorted(by_layer) if k not in LAYER_ORDER]
    for lay in ordered_layers:
        lc, ln = by_layer[lay]
        layer_rows.append(f"| {lay.upper()} | {lc}/{ln} | {100 * lc / max(ln, 1):.1f}% |")

    lines += [
        f"Total: **{tot_c}/{tot_n} bins ({100 * tot_c / max(tot_n, 1):.1f}%)**",
        "",
        "## By Layer",
        "",
        "| Layer | Bins | Coverage |",
        "|---|---|---|",
        *layer_rows,
        "",
        "## By Group",
        "",
        "| Group | Spec | Bins | Coverage |",
        "|---|---|---|---|",
        *group_rows,
        "",
        "## Points & Holes",
        "",
        "| Point | Bins | Holes |",
        "|---|---|---|",
    ]
    for group, pts in s.items():
        for point, c, n, holes in pts:
            h = ", ".join(holes[:12]) + (f" ... (+{len(holes) - 12})" if len(holes) > 12 else "")
            lines.append(f"| {group}.{point} | {c}/{n} | {h} |")
    lines += ["", "## Runs", "", *[f"- {r}" for r in runs]]
    return "\n".join(lines) + "\n"


def main(argv=None):
    from pathlib import Path

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--merged", help="write the merged database (YAML)")
    ap.add_argument("--md", help="write the report (Markdown); default: stdout")
    ap.add_argument("--html", help="write VCS URG-style interactive HTML report directory (<dir>/index.html)")
    ap.add_argument("--rtl-info", help="optional LCOV .info file (verilator_coverage --write-info) for RTL tab")
    ap.add_argument("--rtl-html-rel", default="rtl/index.html",
                    help="relative path from --html dir to genhtml RTL source browser (default: rtl/index.html)")
    ap.add_argument("--by-instance", action="store_true", help="do not fold per-instance prefixes")
    ap.add_argument("--min-pct", type=float, default=0.0, help="exit non-zero if total coverage is below this %")
    a = ap.parse_args(argv)
    runs, items = merge(a.files, by_instance=a.by_instance)
    if a.merged:
        with open(a.merged, "w") as f:
            yaml.safe_dump({"runs": runs, "items": {k: {"at_least": v["at_least"], "bins": dict(v["bins"])}
                                                   for k, v in items.items()}}, f, sort_keys=True)
    if a.html:
        repo_root = Path(__file__).resolve().parents[3]
        rtl_info = parse_lcov_info(a.rtl_info, repo_root=repo_root) if a.rtl_info else None
        rtl_rel = a.rtl_html_rel if (rtl_info and (Path(a.html) / a.rtl_html_rel).is_file()) else None
        payload = build_payload(runs, items, GROUP_SPEC, LAYER_ORDER, layer_of,
                                rtl_info=rtl_info, rtl_html_rel=rtl_rel)
        idx = write_html_report(a.html, payload)
        print(f"html report: {idx}")
    text = report(runs, items)
    if a.md:
        with open(a.md, "w") as f:
            f.write(text)
        print(text.split("\n## Points")[0])
    elif not a.html:
        sys.stdout.write(text)
    if a.min_pct > 0.0:
        c, n = totals(items)
        pct = 100.0 * c / max(n, 1)
        if pct < a.min_pct:
            sys.stderr.write(f"coverage {pct:.1f}% < required {a.min_pct:.1f}%\n")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
