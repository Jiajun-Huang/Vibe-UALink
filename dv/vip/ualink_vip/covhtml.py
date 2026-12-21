"""VCS URG-style self-contained HTML coverage report generator (Functional + optional RTL Code Coverage).

Generates <out_dir>/index.html with zero external dependencies (opens directly via file://):
  - Dashboard     overall scorecards, By-Layer table, By-Group table with spec sections & URG color bars
  - Hierarchy     left tree (Layer -> Group -> CoverPoint / Cross), right bin-level hit/goal/status viewer
  - Holes         flat filterable closure checklist of all uncovered bins across the stack
  - RTL Code Cov  per-file Line & Branch coverage parsed from Verilator/LCOV .info + links to genhtml sources
  - Runs          all merged test runs
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
from pathlib import Path


def parse_lcov_info(info_path: str | Path, repo_root: Path | None = None) -> dict | None:
    """Parse LCOV .info (from verilator_coverage --write-info) into per-file Line/Branch summaries."""
    p = Path(info_path)
    if not p.is_file():
        return None
    files = []
    cur = None
    for raw in p.read_text(errors="replace").splitlines():
        line = raw.strip()
        if line.startswith("SF:"):
            sf = line[3:]
            rel = sf
            if repo_root is not None:
                try:
                    rel = str(Path(sf).resolve().relative_to(repo_root.resolve()))
                except Exception:
                    if "/rtl/" in sf:
                        rel = "rtl/" + sf.split("/rtl/", 1)[1]
            cur = {"file": rel, "abs": sf, "lf": 0, "lh": 0, "brf": 0, "brh": 0}
        elif cur is not None:
            if line.startswith("LF:"):
                cur["lf"] = int(line[3:])
            elif line.startswith("LH:"):
                cur["lh"] = int(line[3:])
            elif line.startswith("BRF:"):
                cur["brf"] = int(line[4:])
            elif line.startswith("BRH:"):
                cur["brh"] = int(line[4:])
            elif line == "end_of_record":
                # Filter to RTL design files when present
                if cur["lf"] > 0 or cur["brf"] > 0:
                    cur["dir"] = str(Path(cur["file"]).parent)
                    files.append(cur)
                cur = None
    files.sort(key=lambda x: x["file"])
    tot_lf = sum(f["lf"] for f in files)
    tot_lh = sum(f["lh"] for f in files)
    tot_brf = sum(f["brf"] for f in files)
    tot_brh = sum(f["brh"] for f in files)
    return {
        "files": files,
        "lf": tot_lf,
        "lh": tot_lh,
        "brf": tot_brf,
        "brh": tot_brh,
    }


def _git_rev() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], stderr=subprocess.DEVNULL,
                                       text=True).strip()
    except Exception:
        return "unknown"


def build_payload(runs, items, group_spec: dict[str, str], layer_order: tuple[str, ...],
                  layer_of_fn, rtl_info: dict | None = None, rtl_html_rel: str | None = None) -> dict:
    """Assemble structured JSON payload consumed by the interactive HTML dashboard."""
    groups_map: dict[str, dict] = {}
    layers_map: dict[str, dict] = {}
    holes_flat = []
    tot_c = tot_n = tot_hits = 0

    for name in sorted(items):
        it = items[name]
        group, point = name.rsplit(".", 1)
        at_least = int(it.get("at_least", 1))
        bins_list = []
        pc = 0
        for b, h in sorted(it["bins"].items()):
            h = int(h)
            covered = h >= at_least
            pc += int(covered)
            tot_hits += h
            bins_list.append({"name": b, "hits": h, "goal": at_least, "covered": covered})
            if not covered:
                holes_flat.append({
                    "layer": layer_of_fn(group).upper(),
                    "group": group,
                    "point": point,
                    "bin": b,
                    "hits": h,
                    "goal": at_least,
                })
        pn = len(bins_list)
        tot_c += pc
        tot_n += pn
        lay = layer_of_fn(group)

        g = groups_map.setdefault(group, {
            "id": group,
            "layer": lay.upper(),
            "spec": group_spec.get(group.split(".")[-1], ""),
            "covered": 0,
            "total": 0,
            "points": [],
        })
        g["covered"] += pc
        g["total"] += pn
        g["points"].append({
            "name": point,
            "full": name,
            "covered": pc,
            "total": pn,
            "pct": round(100.0 * pc / max(pn, 1), 1),
            "bins": bins_list,
        })

        l = layers_map.setdefault(lay, {
            "id": lay,
            "name": lay.upper(),
            "covered": 0,
            "total": 0,
            "groups": [],
        })
        l["covered"] += pc
        l["total"] += pn
        if group not in l["groups"]:
            l["groups"].append(group)

    ordered_keys = [k for k in layer_order if k in layers_map] + [k for k in sorted(layers_map) if k not in layer_order]
    layers = []
    for k in ordered_keys:
        l = layers_map[k]
        l["pct"] = round(100.0 * l["covered"] / max(l["total"], 1), 1)
        layers.append(l)

    groups = []
    for gname in sorted(groups_map):
        g = groups_map[gname]
        g["pct"] = round(100.0 * g["covered"] / max(g["total"], 1), 1)
        groups.append(g)

    rtl_data = None
    if rtl_info is not None:
        rtl_data = {
            "lf": rtl_info["lf"],
            "lh": rtl_info["lh"],
            "line_pct": round(100.0 * rtl_info["lh"] / max(rtl_info["lf"], 1), 1) if rtl_info["lf"] else 0.0,
            "brf": rtl_info["brf"],
            "brh": rtl_info["brh"],
            "branch_pct": round(100.0 * rtl_info["brh"] / max(rtl_info["brf"], 1), 1) if rtl_info["brf"] else 0.0,
            "html_index": rtl_html_rel,
            "files": [
                {
                    "file": f["file"],
                    "dir": f["dir"],
                    "lh": f["lh"],
                    "lf": f["lf"],
                    "line_pct": round(100.0 * f["lh"] / max(f["lf"], 1), 1) if f["lf"] else 0.0,
                    "brh": f["brh"],
                    "brf": f["brf"],
                    "branch_pct": round(100.0 * f["brh"] / max(f["brf"], 1), 1) if f["brf"] else None,
                    "href": (f"{Path(rtl_html_rel).parent.as_posix()}/{f['file']}.gcov.html"
                             if rtl_html_rel else None),
                }
                for f in rtl_info["files"]
            ],
        }

    return {
        "title": "UALink 2.0 Verification Coverage Report",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "git_rev": _git_rev(),
        "runs": list(runs),
        "summary": {
            "covered": tot_c,
            "total": tot_n,
            "pct": round(100.0 * tot_c / max(tot_n, 1), 1),
            "hits": tot_hits,
            "holes": len(holes_flat),
            "n_groups": len(groups),
            "n_points": sum(len(g["points"]) for g in groups),
            "n_runs": len(runs),
        },
        "layers": layers,
        "groups": groups,
        "holes": holes_flat,
        "rtl": rtl_data,
    }


def write_html_report(out_dir: str | Path, payload: dict) -> Path:
    """Write VCS URG-style interactive HTML report to <out_dir>/index.html."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    data_json = json.dumps(payload, separators=(",", ":")).replace("</", "<\\/")
    html = _HTML_TEMPLATE.replace("__COV_DATA__", data_json)
    index = out / "index.html"
    index.write_text(html, encoding="utf-8")
    return index


_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>UALink 2.0 Coverage Report (URG-style)</title>
<style>
:root{
  --bg:#f4f6f9;--card:#ffffff;--border:#d8dee6;--ink:#1b2430;--muted:#5c6b7a;
  --navy:#162d4c;--navy2:#20416b;--accent:#0b66c3;
  --ok:#1e8e3e;--ok-bg:#e6f4ea;--warn:#c77c00;--warn-bg:#fef7e0;--bad:#c5221f;--bad-bg:#fce8e6;
  --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  --sans:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
}
*{box-sizing:border-box}
body{margin:0;font-family:var(--sans);font-size:13px;color:var(--ink);background:var(--bg)}
header{background:var(--navy);color:#fff;padding:12px 20px;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px;border-bottom:3px solid var(--accent)}
header h1{margin:0;font-size:17px;font-weight:600;letter-spacing:.2px}
header .meta{font-size:12px;color:#c7d6ea;font-family:var(--mono)}
nav.tabs{background:var(--navy2);padding:0 20px;display:flex;gap:4px;border-bottom:1px solid #122640;flex-wrap:wrap}
nav.tabs button{background:none;border:none;color:#c7d6ea;padding:9px 14px;cursor:pointer;font-size:13px;font-weight:500;border-bottom:3px solid transparent}
nav.tabs button:hover{color:#fff;background:rgba(255,255,255,.06)}
nav.tabs button.active{color:#fff;border-bottom-color:#58a6ff;background:rgba(255,255,255,.1)}
nav.tabs .pill{background:rgba(255,255,255,.16);padding:1px 6px;border-radius:10px;font-size:11px;margin-left:5px}
main{padding:16px 20px;max-width:1600px;margin:0 auto}
.pane{display:none}.pane.active{display:block}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin-bottom:16px}
.card{background:var(--card);border:1px solid var(--border);border-radius:6px;padding:12px 14px}
.card .lbl{font-size:11px;text-transform:uppercase;color:var(--muted);letter-spacing:.4px}
.card .val{font-size:24px;font-weight:700;margin:4px 0 2px;font-family:var(--mono)}
.card .sub{font-size:12px;color:var(--muted)}
.box{background:var(--card);border:1px solid var(--border);border-radius:6px;margin-bottom:16px;overflow:hidden}
.box-hdr{padding:10px 14px;background:#f8fafc;border-bottom:1px solid var(--border);display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
.box-hdr h2{margin:0;font-size:14px;font-weight:600}
table{width:100%;border-collapse:collapse}
th,td{padding:7px 10px;border-bottom:1px solid #edf1f5;text-align:left;vertical-align:middle}
th{background:#f8fafc;font-size:11px;text-transform:uppercase;color:var(--muted);letter-spacing:.3px;font-weight:600;position:sticky;top:0}
tr:hover td{background:#f7faff}
td.num,th.num{text-align:right;font-family:var(--mono)}
td.mono{font-family:var(--mono);font-size:12px}
a.link{color:var(--accent);text-decoration:none;cursor:pointer;font-weight:500}
a.link:hover{text-decoration:underline}
.bar-wrap{display:inline-flex;align-items:center;gap:8px;min-width:155px}
.bar{width:95px;height:10px;background:#e6ebf1;border-radius:5px;overflow:hidden;display:inline-block}
.bar>span{display:block;height:100%}
.s-ok{color:var(--ok)}.s-warn{color:var(--warn)}.s-bad{color:var(--bad)}
.b-ok{background:var(--ok)}.b-warn{background:var(--warn)}.b-bad{background:var(--bad)}
.badge{display:inline-block;padding:2px 7px;border-radius:4px;font-size:11px;font-weight:600;font-family:var(--mono)}
.badge.ok{background:var(--ok-bg);color:var(--ok)}
.badge.warn{background:var(--warn-bg);color:var(--warn)}
.badge.bad{background:var(--bad-bg);color:var(--bad)}
.split{display:grid;grid-template-columns:320px 1fr;gap:14px;align-items:start}
@media(max-width:900px){.split{grid-template-columns:1fr}}
.tree{background:var(--card);border:1px solid var(--border);border-radius:6px;max-height:78vh;overflow:auto;padding:8px}
.tree-layer{margin-bottom:6px}
.tree-l-hdr{display:flex;justify-content:space-between;padding:5px 8px;border-radius:4px;font-weight:600;cursor:pointer;background:#f1f5f9}
.tree-l-hdr:hover{background:#e6eef8}
.tree-grp{margin:3px 0 3px 10px}
.tree-g-hdr{display:flex;justify-content:space-between;padding:4px 8px;border-radius:4px;cursor:pointer;font-size:12px;font-weight:500}
.tree-g-hdr:hover,.tree-g-hdr.sel{background:#e8f0fe;color:var(--accent)}
.tree-pt{display:flex;justify-content:space-between;padding:3px 8px 3px 18px;border-radius:4px;cursor:pointer;font-size:12px;font-family:var(--mono);color:#334155}
.tree-pt:hover,.tree-pt.sel{background:#e8f0fe;color:var(--accent);font-weight:600}
.toolbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.toolbar input,.toolbar select{padding:5px 8px;border:1px solid var(--border);border-radius:4px;font-size:12px}
.toolbar button{padding:5px 10px;border:1px solid var(--border);background:#fff;border-radius:4px;cursor:pointer;font-size:12px}
.toolbar button.active{background:var(--accent);color:#fff;border-color:var(--accent)}
.hitbar{display:inline-block;height:8px;background:#60a5fa;border-radius:3px;min-width:2px;vertical-align:middle;margin-right:6px}
.muted{color:var(--muted)}
.empty{padding:24px;text-align:center;color:var(--muted)}
</style>
</head>
<body>
<header>
  <div>
    <h1 id="title"></h1>
    <div class="meta" id="meta"></div>
  </div>
  <div id="hdr-score"></div>
</header>
<nav class="tabs" id="tabs"></nav>
<main>
  <section id="pane-dash" class="pane active"></section>
  <section id="pane-groups" class="pane"></section>
  <section id="pane-holes" class="pane"></section>
  <section id="pane-rtl" class="pane"></section>
  <section id="pane-runs" class="pane"></section>
</main>
<script>
const D = __COV_DATA__;
const esc = s => String(s).replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
const cls = p => p >= 90 ? 'ok' : p >= 70 ? 'warn' : 'bad';
const barHtml = pct => `<span class="bar-wrap"><span class="bar"><span class="b-${cls(pct)}" style="width:${Math.min(100,Math.max(0,pct))}%"></span></span><span class="s-${cls(pct)}" style="font-family:var(--mono);font-weight:600">${pct.toFixed(1)}%</span></span>`;
const badgeHtml = pct => `<span class="badge ${cls(pct)}">${pct.toFixed(1)}%</span>`;

document.getElementById('title').textContent = D.title;
document.getElementById('meta').textContent = `Commit ${D.git_rev}  |  Generated ${D.generated_at}  |  ${D.summary.n_runs} merged runs`;
document.getElementById('hdr-score').innerHTML =
  `<span class="badge ${cls(D.summary.pct)}" style="font-size:14px;padding:5px 10px">Functional: ${D.summary.covered}/${D.summary.total} (${D.summary.pct.toFixed(1)}%)</span>` +
  (D.rtl ? ` <span class="badge ${cls(D.rtl.line_pct)}" style="font-size:14px;padding:5px 10px;margin-left:6px">RTL Line: ${D.rtl.lh}/${D.rtl.lf} (${D.rtl.line_pct.toFixed(1)}%)</span>` : '');

const TABS = [
  {id:'dash', label:'Dashboard'},
  {id:'groups', label:'Groups & Bins', pill:D.summary.n_points},
  {id:'holes', label:'Holes', pill:D.summary.holes},
  ...(D.rtl ? [{id:'rtl', label:'RTL Code Coverage', pill:D.rtl.files.length}] : []),
  {id:'runs', label:'Runs', pill:D.summary.n_runs},
];

let curTab = 'dash', selGroup = null, selPoint = null, binFilter = 'all', binQuery = '';
let holeLayer = 'ALL', holeQuery = '';

function renderTabs(){
  document.getElementById('tabs').innerHTML = TABS.map(t =>
    `<button class="${t.id===curTab?'active':''}" onclick="switchTab('${t.id}')">${esc(t.label)}${t.pill!==undefined?`<span class="pill">${t.pill}</span>`:''}</button>`
  ).join('');
  document.querySelectorAll('.pane').forEach(p => p.classList.remove('active'));
  document.getElementById('pane-'+curTab).classList.add('active');
}
function switchTab(id){
  curTab = id;
  renderTabs();
  if(id==='groups') renderGroups();
  if(id==='holes') renderHoles();
  if(id==='rtl') renderRtl();
  if(id==='runs') renderRuns();
}
function openGroup(gid, ptFull){
  selGroup = gid;
  selPoint = ptFull || null;
  switchTab('groups');
}

function renderDash(){
  const s = D.summary;
  let rtlCard = '';
  if(D.rtl){
    rtlCard = `<div class="card"><div class="lbl">RTL Line Coverage</div><div class="val s-${cls(D.rtl.line_pct)}">${D.rtl.line_pct.toFixed(1)}%</div><div class="sub">${D.rtl.lh} / ${D.rtl.lf} lines (${D.rtl.files.length} files)</div></div>` +
      (D.rtl.brf ? `<div class="card"><div class="lbl">RTL Branch Coverage</div><div class="val s-${cls(D.rtl.branch_pct)}">${D.rtl.branch_pct.toFixed(1)}%</div><div class="sub">${D.rtl.brh} / ${D.rtl.brf} branches</div></div>` : '');
  }
  const layerRows = D.layers.map(l => `<tr>
    <td><a class="link" onclick="openGroup('${esc(l.groups[0])}')">${esc(l.name)}</a></td>
    <td class="num">${l.groups.length}</td>
    <td class="num">${l.covered} / ${l.total}</td>
    <td class="num">${l.total - l.covered}</td>
    <td>${barHtml(l.pct)}</td>
  </tr>`).join('');
  const grpRows = D.groups.map(g => `<tr>
    <td><a class="link mono" onclick="openGroup('${esc(g.id)}')">${esc(g.id)}</a></td>
    <td>${esc(g.layer)}</td>
    <td class="muted">${esc(g.spec)}</td>
    <td class="num">${g.points.length}</td>
    <td class="num">${g.covered} / ${g.total}</td>
    <td>${barHtml(g.pct)}</td>
  </tr>`).join('');
  document.getElementById('pane-dash').innerHTML = `
    <div class="cards">
      <div class="card"><div class="lbl">Functional Score</div><div class="val s-${cls(s.pct)}">${s.pct.toFixed(1)}%</div><div class="sub">${s.covered} / ${s.total} bins covered</div></div>
      <div class="card"><div class="lbl">Uncovered Holes</div><div class="val ${s.holes?'s-bad':'s-ok'}">${s.holes}</div><div class="sub"><a class="link" onclick="switchTab('holes')">View closure checklist</a></div></div>
      <div class="card"><div class="lbl">Covergroups / Points</div><div class="val">${s.n_groups} / ${s.n_points}</div><div class="sub">${s.hits.toLocaleString()} total bin hits</div></div>
      <div class="card"><div class="lbl">Merged Runs</div><div class="val">${s.n_runs}</div><div class="sub"><a class="link" onclick="switchTab('runs')">Inspect run list</a></div></div>
      ${rtlCard}
    </div>
    <div class="box">
      <div class="box-hdr"><h2>Coverage by Protocol Layer</h2><span class="muted">Click any layer to drill down (URG green &ge;90%, yellow &ge;70%, red &lt;70%)</span></div>
      <table><thead><tr><th>Layer</th><th class="num">Groups</th><th class="num">Bins</th><th class="num">Holes</th><th>Score</th></tr></thead><tbody>${layerRows}</tbody></table>
    </div>
    <div class="box">
      <div class="box-hdr"><h2>Coverage by Group</h2></div>
      <table><thead><tr><th>Group</th><th>Layer</th><th>Spec Section</th><th class="num">Points</th><th class="num">Bins</th><th>Score</th></tr></thead><tbody>${grpRows}</tbody></table>
    </div>`;
}

function renderGroups(){
  if(!selGroup && D.groups.length) selGroup = D.groups[0].id;
  const gById = Object.fromEntries(D.groups.map(g => [g.id, g]));
  const treeHtml = D.layers.map(l => {
    const grps = l.groups.map(gid => {
      const g = gById[gid];
      const pts = g.points.map(p => `<div class="tree-pt ${selPoint===p.full?'sel':''}" onclick="openGroup('${esc(gid)}','${esc(p.full)}')">
        <span>${esc(p.name)}</span><span class="s-${cls(p.pct)}">${p.covered}/${p.total}</span>
      </div>`).join('');
      return `<div class="tree-grp">
        <div class="tree-g-hdr ${selGroup===gid&&!selPoint?'sel':''}" onclick="openGroup('${esc(gid)}',null)">
          <span class="mono">${esc(gid)}</span>${badgeHtml(g.pct)}
        </div>${pts}
      </div>`;
    }).join('');
    return `<div class="tree-layer"><div class="tree-l-hdr" onclick="openGroup('${esc(l.groups[0])}',null)"><span>${esc(l.name)}</span>${badgeHtml(l.pct)}</div>${grps}</div>`;
  }).join('');

  const g = gById[selGroup];
  let detailHtml = '<div class="empty">Select a group or coverpoint from the hierarchy tree.</div>';
  if(g){
    const pts = selPoint ? g.points.filter(p => p.full === selPoint) : g.points;
    const q = binQuery.toLowerCase();
    const ptBlocks = pts.map(p => {
      const maxH = Math.max(1, ...p.bins.map(b => b.hits));
      const rows = p.bins.filter(b => {
        if(binFilter==='holes' && b.covered) return false;
        if(binFilter==='covered' && !b.covered) return false;
        if(q && !(b.name.toLowerCase().includes(q) || p.name.toLowerCase().includes(q))) return false;
        return true;
      }).map(b => {
        const w = b.hits ? Math.max(3, Math.round(90 * Math.log10(b.hits + 1) / Math.log10(maxH + 1))) : 0;
        return `<tr>
          <td class="mono">${esc(b.name)}</td>
          <td class="num">${b.hits.toLocaleString()}</td>
          <td class="num">${b.goal}</td>
          <td>${b.hits?`<span class="hitbar" style="width:${w}px"></span>`:''}<span class="badge ${b.covered?'ok':'bad'}">${b.covered?'COVERED':'UNCOVERED'}</span></td>
        </tr>`;
      }).join('');
      return `<div class="box">
        <div class="box-hdr">
          <h2 class="mono">${esc(p.full)}</h2>
          <div>${barHtml(p.pct)} <span class="muted mono" style="margin-left:8px">${p.covered}/${p.total}</span></div>
        </div>
        ${rows?`<table><thead><tr><th>Bin</th><th class="num">Hits</th><th class="num">At Least</th><th>Status</th></tr></thead><tbody>${rows}</tbody></table>`:'<div class="empty">No bins match the current filter.</div>'}
      </div>`;
    }).join('');
    detailHtml = `<div class="box"><div class="box-hdr">
      <div><h2 class="mono">${esc(g.id)} <span class="muted" style="font-weight:400;font-size:12px">(${esc(g.spec)})</span></h2></div>
      <div class="toolbar">
        <button class="${binFilter==='all'?'active':''}" onclick="binFilter='all';renderGroups()">All</button>
        <button class="${binFilter==='holes'?'active':''}" onclick="binFilter='holes';renderGroups()">Holes Only</button>
        <button class="${binFilter==='covered'?'active':''}" onclick="binFilter='covered';renderGroups()">Covered Only</button>
        <input placeholder="Filter bins..." value="${esc(binQuery)}" oninput="binQuery=this.value;renderGroups()">
        ${selPoint?`<button onclick="openGroup('${esc(g.id)}',null)">Show All Points</button>`:''}
      </div>
    </div></div>${ptBlocks}`;
  }
  document.getElementById('pane-groups').innerHTML = `<div class="split"><div class="tree">${treeHtml}</div><div>${detailHtml}</div></div>`;
}

function renderHoles(){
  const layers = ['ALL', ...D.layers.map(l => l.name)];
  const q = holeQuery.toLowerCase();
  const rows = D.holes.filter(h => {
    if(holeLayer !== 'ALL' && h.layer !== holeLayer) return false;
    if(q && !(h.group.toLowerCase().includes(q) || h.point.toLowerCase().includes(q) || h.bin.toLowerCase().includes(q))) return false;
    return true;
  }).map(h => `<tr>
    <td><span class="badge bad">${esc(h.layer)}</span></td>
    <td><a class="link mono" onclick="openGroup('${esc(h.group)}','${esc(h.group+'.'+h.point)}')">${esc(h.group)}.${esc(h.point)}</a></td>
    <td class="mono">${esc(h.bin)}</td>
    <td class="num">${h.hits} / ${h.goal}</td>
  </tr>`).join('');
  document.getElementById('pane-holes').innerHTML = `<div class="box">
    <div class="box-hdr">
      <h2>Uncovered Bins (${D.holes.length} total)</h2>
      <div class="toolbar">
        <select onchange="holeLayer=this.value;renderHoles()">${layers.map(l=>`<option ${l===holeLayer?'selected':''}>${esc(l)}</option>`).join('')}</select>
        <input placeholder="Search holes..." value="${esc(holeQuery)}" oninput="holeQuery=this.value;renderHoles()">
      </div>
    </div>
    ${rows?`<table><thead><tr><th>Layer</th><th>Coverpoint</th><th>Uncovered Bin</th><th class="num">Hits / Goal</th></tr></thead><tbody>${rows}</tbody></table>`:'<div class="empty">No uncovered bins match the filter.</div>'}
  </div>`;
}

function renderRtl(){
  if(!D.rtl) return;
  const r = D.rtl;
  const rows = r.files.map(f => `<tr>
    <td class="mono">${f.href?`<a class="link" href="${esc(f.href)}" target="_blank">${esc(f.file)}</a>`:esc(f.file)}</td>
    <td class="num">${f.lh} / ${f.lf}</td>
    <td>${barHtml(f.line_pct)}</td>
    <td class="num">${f.brf ? `${f.brh} / ${f.brf}` : '<span class="muted">-</span>'}</td>
    <td>${f.branch_pct!==null ? barHtml(f.branch_pct) : '<span class="muted">-</span>'}</td>
  </tr>`).join('');
  document.getElementById('pane-rtl').innerHTML = `<div class="box">
    <div class="box-hdr">
      <h2>RTL Code Coverage (Verilator + LCOV)</h2>
      <div>${r.html_index?`<a class="link" href="${esc(r.html_index)}" target="_blank">Open full annotated SystemVerilog source browser (genhtml) &rarr;</a>`:''}</div>
    </div>
    <table><thead><tr><th>RTL File</th><th class="num">Lines</th><th>Line Score</th><th class="num">Branches</th><th>Branch Score</th></tr></thead><tbody>${rows}</tbody></table>
  </div>`;
}

function renderRuns(){
  const rows = D.runs.map((r, i) => `<tr><td class="num">${i+1}</td><td class="mono">${esc(r)}</td></tr>`).join('');
  document.getElementById('pane-runs').innerHTML = `<div class="box">
    <div class="box-hdr"><h2>Merged Verification Runs (${D.runs.length})</h2></div>
    <table><thead><tr><th class="num" style="width:60px">#</th><th>Run Tag</th></tr></thead><tbody>${rows}</tbody></table>
  </div>`;
}

renderTabs();
renderDash();
</script>
</body>
</html>
"""
