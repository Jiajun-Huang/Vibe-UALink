"""Merge VIP coverage files and report holes.

    python -m ualink_vip.covreport build/cov/*.yml [--merged merged.yml] [--md report.md]

Input: the per-test files UpliCoverage writes ({meta, items: {name: {at_least, bins: {bin: hits}}}}).
Hits are summed bin by bin; the goal is the union of all bins seen (so the 4-port runs bring the port 2/3
bins). A bin is covered when its total reaches at_least. Groups are reported with their spec sections.
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict

import yaml

from .upli.coverage import GROUP_SPEC


def merge(files):
    items = defaultdict(lambda: {"at_least": 1, "bins": defaultdict(int)})
    runs = []
    for f in files:
        with open(f) as fh:
            d = yaml.safe_load(fh)
        runs.append(d.get("meta", {}).get("tag", f))
        for name, it in d["items"].items():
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


def report(runs, items):
    s = summarize(items)
    lines = [f"# UALink VIP coverage ({len(runs)} runs)", ""]
    tot_c = tot_n = 0
    rows = []
    for group, pts in s.items():
        c = sum(p[1] for p in pts)
        n = sum(p[2] for p in pts)
        tot_c, tot_n = tot_c + c, tot_n + n
        spec = GROUP_SPEC.get(group.split(".")[-1], "")
        rows.append(f"| {group} | {spec} | {c}/{n} | {100 * c / n:.1f}% |")
    lines += [f"Total: **{tot_c}/{tot_n} bins ({100 * tot_c / max(tot_n, 1):.1f}%)**", "",
              "| Group | CS | Bins | |", "|---|---|---|---|", *rows, "", "## Points", "",
              "| Point | Bins | Holes |", "|---|---|---|"]
    for group, pts in s.items():
        for point, c, n, holes in pts:
            h = ", ".join(holes[:12]) + (f" ... (+{len(holes) - 12})" if len(holes) > 12 else "")
            lines.append(f"| {group}.{point} | {c}/{n} | {h} |")
    lines += ["", "## Runs", "", *[f"- {r}" for r in runs]]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--merged", help="write the merged database (YAML)")
    ap.add_argument("--md", help="write the report (Markdown); default: stdout")
    a = ap.parse_args(argv)
    runs, items = merge(a.files)
    if a.merged:
        with open(a.merged, "w") as f:
            yaml.safe_dump({"runs": runs, "items": {k: {"at_least": v["at_least"], "bins": dict(v["bins"])}
                                                   for k, v in items.items()}}, f, sort_keys=True)
    text = report(runs, items)
    if a.md:
        with open(a.md, "w") as f:
            f.write(text)
        print(text.split("\n## Points")[0])
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
