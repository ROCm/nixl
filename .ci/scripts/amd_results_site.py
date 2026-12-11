#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Results site for the AMD nightly: nightly summaries in, one static page out.

    amd_results_site.py add --site DIR --summary nightly-summary.json
    amd_results_site.py render --site DIR
    amd_results_site.py kvbench-summary --cases cases.tsv --out FILE ...
    amd_results_site.py add-kvbench --site DIR --summary kvbench-summary.json

'add' copies the summary to DIR/data/nightly/<stamp>/summary.json and rebuilds
DIR/data/nightly/index.json from the stamp directories on disk, newest first.
It never removes anything; adding the same stamp again replaces that summary.
'render' writes one page, which lists the runs as plain HTML and, in a
browser, loads index.json and the summaries to draw the history and trends,
and prints its name: DIR/index.html, or DIR/classic.html once the app of
.ci/site is published (DIR/site.json is there) and holds index.html itself.
Every URL in the page is relative, so the site works from any sub-path.

The summary is {"schema": 1, "run_id", "stamp": "YYYYMMDDTHHMMSSZ",
"upstream_main_sha", "branches": [{"branch", "slug", "sha", "passed",
"reason", "wheels_artifact", "results": <results.json of that branch>}]}.
"branches" may also be an object keyed by branch name, and the results.json
fields may sit in the branch entry itself instead of under "results".

'kvbench-summary' turns the cases.tsv that amd_kvbench_guest.sh leaves into the
summary of one "AMD KVBench" run: {"schema": 1, "stamp", "run_id",
"run_attempt", "repository", "source_run_id", "branch", "sha", "version",
"rocm", "passed", "reason", "cases": [{"name", "status": pass, fail or skip,
"required", "seconds", "description"}]}. A run passes when it has cases and
every required one passed. 'add-kvbench' copies such a summary to
DIR/data/kvbench/<stamp>/summary.json and rebuilds DIR/data/kvbench/index.json,
as 'add' does for a night; 'render' lists the runs under the nights.

Standard library only.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import pathlib
import re
import shutil
import sys
import time
from typing import Any, Optional

STAMP_RE = re.compile(r"\d{8}T\d{6}Z")
NIGHTLY = pathlib.PurePath("data", "nightly")
KVBENCH = pathlib.PurePath("data", "kvbench")
KVBENCH_STATUSES = ("pass", "fail", "skip")
# The runs of KVBench the page lists.
KVBENCH_ROWS = 30
# Written by the "AMD Results Site" workflow next to the app it publishes. With
# it there the app owns index.html, and this page moves aside to classic.html.
APP_MARKER = "site.json"
# Written only once the bench publisher has put its landing page on the site,
# so that the page never links to a file that is not there.
BENCH_LINK = (
    '<p><a href="bench/index.html">nixlbench runs: failures, skips and blocked'
    " lanes of each bench run</a></p>\n"
)


class SiteError(Exception):
    pass


def warn(message: str) -> None:
    sys.stderr.write(f"amd_results_site.py: {message}\n")


def write_text(path: pathlib.Path, text: str) -> None:
    scratch = path.with_name(path.name + ".tmp")
    scratch.write_text(text, encoding="utf-8")
    os.replace(scratch, path)


def load_summary(path: pathlib.Path) -> dict[str, Any]:
    try:
        summary = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SiteError(f"cannot read {path}: {exc}") from exc
    if not isinstance(summary, dict):
        raise SiteError(f"{path} is not a JSON object")
    stamp = summary.get("stamp")
    if not isinstance(stamp, str) or not STAMP_RE.fullmatch(stamp):
        raise SiteError(f"{path} has no 'stamp' of the form YYYYMMDDTHHMMSSZ")
    return summary


def supported(results: dict[str, Any]) -> Optional[bool]:
    """What the plan job found; None when it did not get as far as finding out.

    results.json has "supported": false for a plan job that failed as well as
    for one that found the branch cannot build ROCm wheels.
    """
    value = results.get("supported")
    if value is not False:
        return value if value is True else None
    jobs = results.get("jobs")
    planned = any(
        isinstance(job, dict)
        and job.get("name") == "plan"
        and job.get("result") == "success"
        for job in (jobs if isinstance(jobs, list) else [])
    )
    return False if planned else None


def branch_entries(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """One {"branch", "slug", "passed", "supported", "version", "sha"} each."""
    branches = summary.get("branches") or []
    if isinstance(branches, dict):
        branches = [
            {"branch": name, **entry}
            for name, entry in branches.items()
            if isinstance(entry, dict)
        ]
    entries = []
    for entry in branches:
        if not isinstance(entry, dict):
            continue
        results = entry.get("results")
        if not isinstance(results, dict):
            results = entry
        branch = entry.get("branch") or results.get("ref") or "?"
        entries.append(
            {
                "branch": branch,
                "slug": entry.get("slug") or branch,
                "passed": entry.get("passed") is True,
                "supported": supported(results),
                "version": results.get("version"),
                "sha": entry.get("sha") or results.get("sha"),
            }
        )
    return entries


def scan(site: pathlib.Path) -> list[dict[str, Any]]:
    """Every run on disk, newest first."""
    runs = []
    directory = site / NIGHTLY
    stamps = (
        sorted(
            (entry.name for entry in directory.iterdir() if entry.is_dir()),
            reverse=True,
        )
        if directory.is_dir()
        else []
    )
    for stamp in stamps:
        path = directory / stamp / "summary.json"
        if not STAMP_RE.fullmatch(stamp) or not path.is_file():
            continue
        try:
            summary = load_summary(path)
        except SiteError as exc:
            warn(f"{exc}; left out of the index")
            continue
        runs.append(
            {
                "stamp": stamp,
                "run_id": summary.get("run_id"),
                "upstream_main_sha": summary.get("upstream_main_sha"),
                "branches": branch_entries(summary),
            }
        )
    return runs


def add(site: pathlib.Path, summary_path: pathlib.Path) -> str:
    stamp = load_summary(summary_path)["stamp"]
    target = site / NIGHTLY / stamp
    target.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(summary_path, target / "summary.json")
    index = {"schema": 1, "runs": scan(site)}
    write_text(site / NIGHTLY / "index.json", json.dumps(index, indent=1) + "\n")
    return stamp


def kvbench_cases(path: pathlib.Path) -> list[dict[str, Any]]:
    """The cases of cases.tsv: NAME, STATUS, SECONDS, DESCRIPTION and NEED.

    A file that is missing or empty has no case: the job ended before any ran.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise SiteError(f"cannot read {path}: {exc}") from exc
    cases = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) != 5:
            raise SiteError(f"{path}:{number} has {len(fields)} fields, not 5")
        name, status, seconds, description, need = fields
        if status not in KVBENCH_STATUSES or need not in ("required", "optional"):
            raise SiteError(f"{path}:{number} has the result '{status}' '{need}'")
        try:
            taken: Optional[float] = float(seconds)
        except ValueError:
            taken = None
        cases.append(
            {
                "name": name,
                "status": status,
                "required": need == "required",
                "seconds": taken,
                "description": description,
            }
        )
    return cases


def kvbench_summary(
    cases: list[dict[str, Any]], meta: dict[str, Any]
) -> dict[str, Any]:
    failed = [c["name"] for c in cases if c["required"] and c["status"] != "pass"]
    if not cases:
        reason: Optional[str] = "no case ran"
    elif failed:
        reason = "did not pass: " + ", ".join(failed)
    else:
        reason = None
    return {
        "schema": 1,
        **meta,
        "passed": reason is None,
        "reason": reason,
        "cases": cases,
    }


def load_kvbench(path: pathlib.Path) -> dict[str, Any]:
    summary = load_summary(path)
    cases = summary.get("cases")
    if not isinstance(cases, list) or not all(
        isinstance(case, dict)
        and isinstance(case.get("name"), str)
        and case.get("status") in KVBENCH_STATUSES
        for case in cases
    ):
        raise SiteError(f"{path} has no list of 'cases' with a name and a status each")
    return summary


def scan_kvbench(site: pathlib.Path) -> list[dict[str, Any]]:
    """Every KVBench run on disk, newest first, with the result of each case."""
    runs = []
    directory = site / KVBENCH
    stamps = (
        sorted(
            (entry.name for entry in directory.iterdir() if entry.is_dir()),
            reverse=True,
        )
        if directory.is_dir()
        else []
    )
    for stamp in stamps:
        path = directory / stamp / "summary.json"
        if not STAMP_RE.fullmatch(stamp) or not path.is_file():
            continue
        try:
            summary = load_kvbench(path)
        except SiteError as exc:
            warn(f"{exc}; left out of the index")
            continue
        run = {
            key: summary.get(key)
            for key in ("run_id", "source_run_id", "branch", "sha", "version", "rocm")
        }
        run["stamp"] = stamp
        run["passed"] = summary.get("passed") is True
        run["cases"] = [
            {
                "name": case["name"],
                "status": case["status"],
                "required": case.get("required") is not False,
                "seconds": case.get("seconds"),
            }
            for case in summary["cases"]
        ]
        runs.append(run)
    return runs


def add_kvbench(site: pathlib.Path, summary_path: pathlib.Path) -> str:
    stamp = load_kvbench(summary_path)["stamp"]
    target = site / KVBENCH / stamp
    target.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(summary_path, target / "summary.json")
    index = {"schema": 1, "runs": scan_kvbench(site)}
    write_text(site / KVBENCH / "index.json", json.dumps(index, indent=1) + "\n")
    return stamp


def stamp_text(stamp: str) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.strptime(stamp, "%Y%m%dT%H%M%SZ"))


def branch_cell(branch: dict[str, Any]) -> str:
    if branch["passed"]:
        state = "passed"
    elif branch["supported"] is False:
        state = "not supported"
    else:
        state = "FAILED"
    parts = [f"<b>{html.escape(str(branch['branch']))}</b> {state}"]
    if branch.get("version"):
        parts.append(html.escape(str(branch["version"])))
    if branch.get("sha"):
        parts.append(f"<code>{html.escape(str(branch['sha'])[:10])}</code>")
    return " ".join(parts)


def run_rows(runs: list[dict[str, Any]]) -> str:
    rows = []
    for run in runs:
        stamp = run["stamp"]
        upstream: Optional[str] = run.get("upstream_main_sha")
        cells = [
            f'<a href="data/nightly/{stamp}/summary.json">{stamp_text(stamp)}</a>',
            "<br>".join(branch_cell(branch) for branch in run["branches"])
            or "no branch",
            f"<code>{html.escape(str(upstream)[:10])}</code>" if upstream else "",
        ]
        rows.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    if not rows:
        rows.append('<tr><td colspan="3">No run has been published yet.</td></tr>')
    return "\n".join(rows)


def kvbench_section(runs: list[dict[str, Any]]) -> str:
    """The KVBench runs as a table, or nothing before the first one."""
    if not runs:
        return ""
    rows = []
    for run in runs[:KVBENCH_ROWS]:
        stamp = run["stamp"]
        cases = []
        for case in run["cases"]:
            word = case["status"]
            if word == "fail" and not case["required"]:
                word = "fail (allowed)"
            cases.append(f"{html.escape(case['name'])}: {word}")
        branch = [f"<b>{html.escape(str(run.get('branch') or '?'))}</b>"]
        if run.get("version"):
            branch.append(html.escape(str(run["version"])))
        if run.get("sha"):
            branch.append(f"<code>{html.escape(str(run['sha'])[:10])}</code>")
        cells = [
            f'<a href="data/kvbench/{stamp}/summary.json">{stamp_text(stamp)}</a>',
            " ".join(branch),
            "passed" if run["passed"] else "FAILED",
            "<br>".join(cases) or "no case ran",
        ]
        rows.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    return KVBENCH_SECTION.replace("@@ROWS@@", "\n".join(rows))


def page_name(site: pathlib.Path) -> str:
    """Where the page goes: the root, until the app of .ci/site holds it."""
    return "classic.html" if (site / APP_MARKER).is_file() else "index.html"


def render(site: pathlib.Path) -> str:
    site.mkdir(parents=True, exist_ok=True)
    bench = BENCH_LINK if (site / "bench" / "index.html").is_file() else ""
    # One pass, so that nothing a run holds can fill another placeholder.
    filled = {
        "@@BENCH@@": bench,
        "@@RUNS@@": run_rows(scan(site)),
        "@@KVBENCH@@": kvbench_section(scan_kvbench(site)),
    }
    page = re.sub("|".join(filled), lambda found: filled[found.group(0)], PAGE)
    name = page_name(site)
    write_text(site / name, page)
    return name


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    adder = commands.add_parser("add", help="add one nightly summary to the site")
    adder.add_argument("--site", required=True, type=pathlib.Path, metavar="DIR")
    adder.add_argument("--summary", required=True, type=pathlib.Path, metavar="FILE")
    renderer = commands.add_parser("render", help="write the page")
    renderer.add_argument("--site", required=True, type=pathlib.Path, metavar="DIR")
    summariser = commands.add_parser(
        "kvbench-summary", help="write the summary of one KVBench run"
    )
    summariser.add_argument("--cases", required=True, type=pathlib.Path, metavar="FILE")
    summariser.add_argument("--out", required=True, type=pathlib.Path, metavar="FILE")
    summariser.add_argument("--stamp", required=True)
    summariser.add_argument("--run-id", required=True, type=int)
    summariser.add_argument("--run-attempt", required=True, type=int)
    summariser.add_argument("--repository", required=True)
    summariser.add_argument("--source-run-id", required=True, type=int)
    summariser.add_argument("--branch", required=True)
    summariser.add_argument("--sha", required=True)
    summariser.add_argument("--version", default="")
    summariser.add_argument("--rocm", required=True)
    kvbench = commands.add_parser("add-kvbench", help="add one KVBench run to the site")
    kvbench.add_argument("--site", required=True, type=pathlib.Path, metavar="DIR")
    kvbench.add_argument("--summary", required=True, type=pathlib.Path, metavar="FILE")
    args = parser.parse_args()
    try:
        if args.command == "add":
            stamp = add(args.site, args.summary)
            sys.stdout.write(f"{NIGHTLY / stamp / 'summary.json'}\n")
        elif args.command == "kvbench-summary":
            if not STAMP_RE.fullmatch(args.stamp):
                raise SiteError("--stamp is not of the form YYYYMMDDTHHMMSSZ")
            meta = {
                "stamp": args.stamp,
                "run_id": args.run_id,
                "run_attempt": args.run_attempt,
                "repository": args.repository,
                "source_run_id": args.source_run_id,
                "branch": args.branch,
                "sha": args.sha,
                "version": args.version or None,
                "rocm": args.rocm,
            }
            summary = kvbench_summary(kvbench_cases(args.cases), meta)
            write_text(args.out, json.dumps(summary, indent=1) + "\n")
            sys.stdout.write(
                "passed\n" if summary["passed"] else f"{summary['reason']}\n"
            )
        elif args.command == "add-kvbench":
            stamp = add_kvbench(args.site, args.summary)
            sys.stdout.write(f"{KVBENCH / stamp / 'summary.json'}\n")
        else:
            sys.stdout.write(f"{render(args.site)}\n")
    except (SiteError, OSError) as exc:
        warn(str(exc))
        return 1
    return 0


KVBENCH_SECTION = """
<h2>KVBench</h2>
<p class="muted">KVBench, run in a QEMU guest on the wheels of each night. A
case that is not required can fail without failing the run.</p>
<table id="kvbench">
<thead><tr><th>Run</th><th>Branch</th><th>Result</th><th>Cases</th></tr></thead>
<tbody>
@@ROWS@@
</tbody>
</table>
<p class="muted">Each run links to its summary.json; the list of runs is
<a href="data/kvbench/index.json">data/kvbench/index.json</a>.</p>
"""


PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>NIXL on ROCm: nightly results</title>
<style>
:root {
  color-scheme: light dark;
  --bg: #ffffff; --fg: #1f2328; --muted: #59636e; --rule: #d1d9e0;
  --card: #f6f8fa; --series: #2a78d6;
  --pass: #1baf7a; --fail: #d03b3b; --skip: #fab219;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0d1117; --fg: #e6edf3; --muted: #9198a1; --rule: #3d444d;
    --card: #151b23; --series: #5b9dea;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0 auto; padding: 1.5rem 1rem 3rem; max-width: 76rem;
  background: var(--bg); color: var(--fg);
  font: 15px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
}
h1 { font-size: 1.6rem; margin: 0 0 .25rem; }
h2 { font-size: 1.25rem; margin: 2.5rem 0 .25rem; padding-top: 1rem;
     border-top: 1px solid var(--rule); }
h3 { font-size: 1rem; margin: 1.5rem 0 .5rem; }
p { margin: .4rem 0; }
a { color: var(--series); }
code { font: 12px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.muted { color: var(--muted); }
.note { border-left: 3px solid var(--skip); padding: .4rem .8rem;
        background: var(--card); margin: .8rem 0; }
table { border-collapse: collapse; }
#runs td, #runs th, #kvbench td, #kvbench th { text-align: left; vertical-align: top;
  padding: .3rem .9rem .3rem 0; border-bottom: 1px solid var(--rule); }
.scroll { overflow-x: auto; }
.grid { font-size: 12px; }
.grid th { font-weight: 400; text-align: left; white-space: nowrap;
  padding: 1px 10px 1px 0; }
.grid thead th { color: var(--muted); text-align: center; padding: 0 1px 3px; }
.grid td { padding: 1px; }
.grid tr.group th { font-weight: 600; padding-top: 6px; }
.grid tr.check th { padding-left: 1.6rem; color: var(--muted); }
.grid button { font: inherit; color: inherit; background: none; border: 0;
  padding: 0; cursor: pointer; text-align: left; }
.grid button::before { content: "\25B8\00A0"; }
.grid button[aria-expanded="true"]::before { content: "\25BE\00A0"; }
.cell { display: block; width: 20px; height: 20px; line-height: 20px;
  border-radius: 4px; text-align: center; font-size: 12px; font-weight: 700; }
.cell.pass { background: var(--pass); color: #04281b; }
.cell.fail { background: var(--fail); color: #ffffff; }
.cell.skip { background: var(--skip); color: #3a2800; }
.cell.none { border: 1px solid var(--rule); color: var(--muted); }
.legend { display: flex; flex-wrap: wrap; gap: .3rem 1.2rem; font-size: 12px;
  color: var(--muted); margin: .4rem 0 .6rem; }
.legend span { display: inline-flex; align-items: center; gap: .4rem; }
.cards { display: grid; gap: .8rem;
  grid-template-columns: repeat(auto-fill, minmax(17rem, 1fr)); }
.card { background: var(--card); border: 1px solid var(--rule);
  border-radius: 8px; padding: .6rem .7rem .4rem; min-width: 0; }
.card .name { font-size: 12px; color: var(--muted); overflow-wrap: anywhere; }
.card .value { font-size: 1.25rem; font-weight: 600; }
.card .path { font-size: 12px; }
.card svg { display: block; width: 100%; height: auto; margin-top: .3rem; }
.card svg text { font-size: 10px; fill: var(--muted); }
.card svg .axis { stroke: var(--rule); stroke-width: 1; }
.card svg .line { fill: none; stroke: var(--series); stroke-width: 2;
  stroke-linejoin: round; stroke-linecap: round; }
.card svg .dot { fill: var(--series); stroke: var(--card); stroke-width: 2; }
.card svg .hit { fill: transparent; }
.card details { font-size: 12px; color: var(--muted); margin-top: .2rem; }
.card details td { padding: 0 .8rem 0 0; }
#tip { position: fixed; z-index: 10; max-width: 26rem; pointer-events: none;
  background: var(--fg); color: var(--bg); font-size: 12px; line-height: 1.35;
  padding: .35rem .5rem; border-radius: 6px; white-space: pre-wrap;
  overflow-wrap: anywhere; display: none; }
</style>
</head>
<body>
<h1>NIXL on ROCm: nightly results</h1>
<p class="muted">Each night the nixl-rocm wheels are built from the branches
below and tested in a clean container and in QEMU guests with an emulated GPU.
This page shows how each branch has fared, night by night.</p>
@@BENCH@@<p class="note">The transfer rates come from emulated devices on shared GitHub
runners. Each one is the bytes a check moved divided by the time the whole
check took, set-up included. They are here to show trends, not to measure
performance.</p>

<div id="live"></div>
<noscript><p class="note">The history grids and the trends need JavaScript.
The list of runs below does not.</p></noscript>

<h2>Runs</h2>
<table id="runs">
<thead><tr><th>Night</th><th>Branches</th><th>Upstream main</th></tr></thead>
<tbody>
@@RUNS@@
</tbody>
</table>
<p class="muted">Each night links to its summary.json; the list of nights is
<a href="data/nightly/index.json">data/nightly/index.json</a>.</p>
@@KVBENCH@@<div id="tip" role="tooltip"></div>

<script>
"use strict";
(function () {
  var NIGHTS = 45;
  var SVG = "http://www.w3.org/2000/svg";
  var live = document.getElementById("live");
  var tip = document.getElementById("tip");

  function el(tag, attrs, text) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (key) {
      node.setAttribute(key, attrs[key]);
    });
    if (text !== undefined && text !== null) { node.textContent = text; }
    return node;
  }
  function svg(tag, attrs) {
    var node = document.createElementNS(SVG, tag);
    Object.keys(attrs || {}).forEach(function (key) {
      node.setAttribute(key, attrs[key]);
    });
    return node;
  }
  function number(value) {
    return typeof value === "number" && isFinite(value) ? value : null;
  }
  function when(stamp) {
    return stamp.slice(0, 4) + "-" + stamp.slice(4, 6) + "-" + stamp.slice(6, 8) +
      " " + stamp.slice(9, 11) + ":" + stamp.slice(11, 13) + " UTC";
  }
  function day(stamp) { return stamp.slice(4, 6) + "-" + stamp.slice(6, 8); }
  function seconds(value) {
    if (value < 1) { return Math.round(value * 1000) + " ms"; }
    if (value < 60) { return value.toFixed(value < 10 ? 2 : 1) + " s"; }
    var minutes = Math.floor(value / 60);
    if (minutes < 60) { return minutes + "m " + Math.round(value % 60) + "s"; }
    return Math.floor(minutes / 60) + "h " + (minutes % 60) + "m";
  }
  function bytes(value) {
    var units = ["B", "KiB", "MiB", "GiB", "TiB"];
    var index = 0;
    while (value >= 1024 && index < units.length - 1) { value /= 1024; index += 1; }
    return (index === 0 ? String(value) : value.toFixed(value < 10 ? 2 : 1)) +
      " " + units[index];
  }
  function rate(value) { return bytes(value) + "/s"; }

  function branchesOf(summary) {
    var list = summary.branches || [];
    if (!Array.isArray(list)) {
      list = Object.keys(list).map(function (name) {
        return Object.assign({branch: name}, list[name]);
      });
    }
    return list.filter(function (entry) {
      return entry && typeof entry === "object";
    }).map(function (entry) {
      var results = entry.results && typeof entry.results === "object" ?
        entry.results : entry;
      var jobs = Array.isArray(results.jobs) ? results.jobs : [];
      // A failed plan job leaves supported false too; that is a failure.
      var planned = jobs.some(function (job) {
        return job && job.name === "plan" && job.result === "success";
      });
      return {
        branch: entry.branch || results.ref || "?",
        sha: entry.sha || results.sha || "",
        passed: entry.passed === true,
        reason: entry.reason || "",
        unsupported: results.supported === false && planned,
        version: results.version || "",
        jobs: jobs,
        wheels: Array.isArray(results.wheels) ? results.wheels : [],
        tests: Array.isArray(results.tests) ? results.tests : []
      };
    });
  }

  function statusOfJob(result) {
    if (result === "success") { return "pass"; }
    if (result === "skipped") { return "skip"; }
    return result ? "fail" : "none";
  }
  function statusOfCheck(status) {
    return {PASS: "pass", FAIL: "fail", SKIP: "skip"}[status] || "none";
  }
  var GLYPH = {pass: "✓", fail: "✗", skip: "–", none: "·"};
  var WORD = {pass: "pass", fail: "fail", skip: "skip", none: "not run"};

  function cell(status, text) {
    var td = el("td");
    var mark = el("span", {"class": "cell " + status, "data-tip": text,
      "aria-label": WORD[status]}, GLYPH[status]);
    td.appendChild(mark);
    return td;
  }
  function gridRow(kind, label, runs, pick) {
    var tr = el("tr", {"class": kind});
    tr.appendChild(el("th", {scope: "row"}, label));
    runs.forEach(function (run) {
      var found = run.data ? pick(run.data) : null;
      var status = found ? found.status : "none";
      var lines = [when(run.stamp), label + ": " + WORD[status]];
      if (found && found.detail) { lines.push(found.detail); }
      tr.appendChild(cell(status, lines.join("\n")));
    });
    return tr;
  }
  function testKey(test) {
    return [test.job, test.rocm, test.label].filter(function (part) {
      return part !== undefined && part !== null && part !== "";
    }).join(" · ");
  }
  function overall(checks) {
    var seen = {};
    checks.forEach(function (check) { seen[statusOfCheck(check.status)] = true; });
    if (seen.fail) { return "fail"; }
    if (seen.pass) { return "pass"; }
    return seen.skip ? "skip" : "none";
  }
  // Names in the order they first appear, newest run first, so the rows
  // follow the current test list and retired ones sink to the bottom.
  function names(runs, list) {
    var order = [];
    runs.slice().reverse().forEach(function (run) {
      if (!run.data) { return; }
      list(run.data).forEach(function (name) {
        if (order.indexOf(name) < 0) { order.push(name); }
      });
    });
    return order;
  }

  function grid(runs) {
    var table = el("table", {"class": "grid"});
    var head = el("tr");
    head.appendChild(el("th"));
    runs.forEach(function (run) {
      head.appendChild(el("th", {scope: "col", "data-tip": when(run.stamp)},
        day(run.stamp)));
    });
    var thead = el("thead");
    thead.appendChild(head);
    table.appendChild(thead);
    var body = el("tbody");
    table.appendChild(body);
    body.appendChild(gridRow("group", "Night", runs, function (data) {
      if (data.passed) { return {status: "pass"}; }
      if (data.unsupported) {
        return {status: "skip", detail: data.reason ||
          "this branch cannot build ROCm wheels yet"};
      }
      return {status: "fail", detail: data.reason};
    }));
    names(runs, function (data) {
      return data.jobs.map(function (job) { return job.name; });
    }).forEach(function (name) {
      body.appendChild(gridRow("check", "job: " + name, runs, function (data) {
        var job = data.jobs.filter(function (j) { return j.name === name; })[0];
        return job ? {status: statusOfJob(job.result), detail: job.result} : null;
      }));
    });
    var last = runs[runs.length - 1];
    names(runs, function (data) { return data.tests.map(testKey); })
    .forEach(function (key, index) {
      function entry(data) {
        return data.tests.filter(function (t) { return testKey(t) === key; })[0];
      }
      function checksOf(data) {
        var test = entry(data);
        return test && Array.isArray(test.checks) ? test.checks : null;
      }
      var id = "g" + Math.random().toString(36).slice(2) + index;
      var latest = last.data ? checksOf(last.data) : null;
      var open = latest !== null && overall(latest) === "fail";
      var group = gridRow("group", "", runs, function (data) {
        var checks = checksOf(data);
        return checks ? {status: overall(checks)} : null;
      });
      var button = el("button", {type: "button", "aria-expanded": String(open),
        "aria-controls": id}, key);
      group.firstChild.appendChild(button);
      Array.prototype.forEach.call(group.querySelectorAll(".cell"), function (c) {
        c.setAttribute("data-tip", c.getAttribute("data-tip").replace("\n: ",
          "\n" + key + ": "));
      });
      table.appendChild(el("tbody")).appendChild(group);
      var rows = el("tbody", {id: id});
      rows.hidden = !open;
      names(runs, function (data) {
        return (checksOf(data) || []).map(function (c) { return c.name; });
      }).forEach(function (name) {
        rows.appendChild(gridRow("check", name, runs, function (data) {
          var check = (checksOf(data) || []).filter(function (c) {
            return c.name === name;
          })[0];
          return check ? {status: statusOfCheck(check.status),
            detail: check.detail} : null;
        }));
      });
      table.appendChild(rows);
      button.addEventListener("click", function () {
        rows.hidden = !rows.hidden;
        button.setAttribute("aria-expanded", String(!rows.hidden));
      });
    });
    var wrap = el("div", {"class": "scroll"});
    wrap.appendChild(table);
    return wrap;
  }

  function legend() {
    var box = el("div", {"class": "legend"});
    ["pass", "fail", "skip", "none"].forEach(function (status) {
      var item = el("span");
      item.appendChild(el("span", {"class": "cell " + status}, GLYPH[status]));
      item.appendChild(document.createTextNode(WORD[status]));
      box.appendChild(item);
    });
    return box;
  }

  // One measure over the nights: points is [{stamp, value, note}] with gaps
  // left out; a gap breaks the line.
  function card(name, points, runs, format, path) {
    var box = el("div", {"class": "card"});
    box.appendChild(el("div", {"class": "name"}, name));
    var latest = points[points.length - 1];
    var stale = latest.stamp === runs[runs.length - 1].stamp ? "" :
      " (" + day(latest.stamp) + ")";
    box.appendChild(el("div", {"class": "value"}, format(latest.value) + stale));
    if (path) { box.appendChild(el("div", {"class": "path"}, "path: " + path)); }
    var W = 280, H = 96, L = 6, R = 6, T = 8, B = 16;
    var values = points.map(function (p) { return p.value; });
    var low = Math.min.apply(null, values), high = Math.max.apply(null, values);
    if (high === low) { high = low + (Math.abs(low) || 1); low = Math.min(low, 0); }
    var slots = Math.max(runs.length - 1, 1);
    function x(stamp) {
      var index = runs.map(function (r) { return r.stamp; }).indexOf(stamp);
      return L + (W - L - R) * (runs.length > 1 ? index / slots : 0.5);
    }
    function y(value) { return T + (H - T - B) * (1 - (value - low) / (high - low)); }
    var chart = svg("svg", {viewBox: "0 0 " + W + " " + (H + 12), role: "img",
      "aria-label": name + ", " + points.length + " nights, latest " +
        format(latest.value)});
    chart.appendChild(svg("line", {"class": "axis", x1: L, x2: W - R,
      y1: H - B + 0.5, y2: H - B + 0.5}));
    var d = "", previous = -2;
    points.forEach(function (p) {
      var index = runs.map(function (r) { return r.stamp; }).indexOf(p.stamp);
      d += (index === previous + 1 ? "L" : "M") + x(p.stamp).toFixed(1) + " " +
        y(p.value).toFixed(1);
      previous = index;
    });
    chart.appendChild(svg("path", {"class": "line", d: d}));
    points.forEach(function (p) {
      chart.appendChild(svg("circle", {"class": "dot", cx: x(p.stamp).toFixed(1),
        cy: y(p.value).toFixed(1), r: 3.5}));
      chart.appendChild(svg("circle", {"class": "hit", cx: x(p.stamp).toFixed(1),
        cy: y(p.value).toFixed(1), r: 9, "data-tip": when(p.stamp) + "\n" +
          format(p.value) + (p.note ? "\n" + p.note : "")}));
    });
    function label(text, px, py, anchor) {
      var node = svg("text", {x: px, y: py, "text-anchor": anchor});
      node.textContent = text;
      chart.appendChild(node);
    }
    label(day(runs[0].stamp), L, H + 8, "start");
    label(day(runs[runs.length - 1].stamp), W - R, H + 8, "end");
    label("min " + format(Math.min.apply(null, values)) + "  max " +
      format(Math.max.apply(null, values)), W / 2, H + 8, "middle");
    box.appendChild(chart);
    var details = el("details");
    details.appendChild(el("summary", {}, "Table"));
    var table = el("table");
    points.slice().reverse().forEach(function (p) {
      var tr = el("tr");
      tr.appendChild(el("td", {}, when(p.stamp)));
      tr.appendChild(el("td", {}, format(p.value)));
      tr.appendChild(el("td", {}, p.note || ""));
      table.appendChild(tr);
    });
    details.appendChild(table);
    box.appendChild(details);
    return box;
  }

  // collect(data) returns [{name, value, note}] for one night of one branch.
  function trend(title, runs, collect, format, withPath) {
    var series = {}, order = [];
    runs.forEach(function (run) {
      if (!run.data) { return; }
      collect(run.data).forEach(function (item) {
        if (number(item.value) === null) { return; }
        if (!series[item.name]) { series[item.name] = []; order.push(item.name); }
        series[item.name].push({stamp: run.stamp, value: item.value,
          note: item.note});
      });
    });
    var box = document.createDocumentFragment();
    if (!order.length) { return box; }
    box.appendChild(el("h3", {}, title));
    var cards = el("div", {"class": "cards"});
    order.forEach(function (name) {
      var paths = [];
      series[name].forEach(function (p) {
        if (withPath && p.note && paths.indexOf(p.note) < 0) { paths.push(p.note); }
      });
      cards.appendChild(card(name, series[name], runs, format,
        withPath ? (paths.reverse().join(", then earlier ") || "not reported") :
          ""));
    });
    box.appendChild(cards);
    return box;
  }

  function section(branch, runs) {
    var box = el("section");
    box.appendChild(el("h2", {}, branch));
    var latest = runs.slice().reverse().filter(function (r) { return r.data; })[0];
    var line = el("p");
    if (latest) {
      var data = latest.data;
      var state = data.passed ? "pass" : (data.unsupported ? "skip" : "fail");
      var mark = el("span", {"class": "cell " + state,
        style: "display:inline-block;margin-right:.5rem"}, GLYPH[state]);
      line.appendChild(mark);
      line.appendChild(document.createTextNode(
        (data.passed ? "Passed" : data.unsupported ? "Skipped" : "Failed") +
        " on " + when(latest.stamp) +
        (data.version ? " · version " + data.version : "") +
        (data.sha ? " · commit " + data.sha.slice(0, 10) : "") +
        (data.reason ? " · " + data.reason : data.unsupported ?
          " · this branch cannot build ROCm wheels yet" : "")));
    }
    box.appendChild(line);
    box.appendChild(el("h3", {}, "History"));
    box.appendChild(legend());
    box.appendChild(grid(runs));
    box.appendChild(trend("Job durations", runs, function (data) {
      return data.jobs.map(function (job) {
        return {name: job.name, value: job.duration_s, note: job.result};
      });
    }, seconds, false));
    box.appendChild(trend("Test durations", runs, function (data) {
      return data.tests.map(function (test) {
        var total = 0;
        (test.checks || []).forEach(function (c) {
          total += number(c.duration_s) || 0;
        });
        return {name: testKey(test), value: total};
      });
    }, seconds, false));
    box.appendChild(trend("Wheel sizes", runs, function (data) {
      return data.wheels.map(function (wheel) {
        return {name: "Python " + (wheel.python || "?"), value: wheel.bytes,
          note: wheel.file};
      });
    }, bytes, false));
    var rates = trend("Transfer rates", runs, function (data) {
      var found = [];
      data.tests.forEach(function (test) {
        (test.checks || []).forEach(function (c) {
          if (c.status === "PASS" && number(c.bytes) !== null &&
              number(c.duration_s) > 0) {
            found.push({name: testKey(test) + " · " + c.name,
              value: c.bytes / c.duration_s, note: c.path || ""});
          }
        });
      });
      return found;
    }, rate, true);
    if (rates.childNodes.length) {
      box.appendChild(rates);
      box.appendChild(el("p", {"class": "muted"}, "Emulated devices on shared " +
        "runners: read these for trends only. The path is the transport or " +
        "storage path the check reported."));
    }
    return box;
  }

  function show(runs) {
    var branches = [];
    runs.slice().reverse().forEach(function (run) {
      (run.summary ? branchesOf(run.summary) : []).forEach(function (b) {
        if (branches.indexOf(b.branch) < 0) { branches.push(b.branch); }
      });
    });
    branches.forEach(function (branch) {
      live.appendChild(section(branch, runs.map(function (run) {
        var data = (run.summary ? branchesOf(run.summary) : [])
          .filter(function (b) { return b.branch === branch; })[0];
        return {stamp: run.stamp, data: data || null};
      })));
    });
  }

  function json(url) {
    return fetch(url, {cache: "no-store"}).then(function (response) {
      if (!response.ok) { throw new Error(url + ": HTTP " + response.status); }
      return response.json();
    });
  }

  document.addEventListener("mouseover", function (event) {
    var target = event.target.closest ? event.target.closest("[data-tip]") : null;
    if (!target) { tip.style.display = "none"; return; }
    tip.textContent = target.getAttribute("data-tip");
    tip.style.display = "block";
  });
  document.addEventListener("mousemove", function (event) {
    if (tip.style.display !== "block") { return; }
    var width = tip.offsetWidth, height = tip.offsetHeight;
    var left = Math.min(event.clientX + 14, window.innerWidth - width - 8);
    var top = event.clientY + 16;
    if (top + height > window.innerHeight - 8) { top = event.clientY - height - 10; }
    tip.style.left = Math.max(left, 8) + "px";
    tip.style.top = Math.max(top, 8) + "px";
  });

  json("data/nightly/index.json").then(function (index) {
    var stamps = (index.runs || []).slice(0, NIGHTS).map(function (run) {
      return run.stamp;
    }).reverse();
    return Promise.all(stamps.map(function (stamp) {
      return json("data/nightly/" + stamp + "/summary.json").then(
        function (summary) { return {stamp: stamp, summary: summary}; },
        function () { return {stamp: stamp, summary: null}; });
    }));
  }).then(function (runs) {
    if (runs.length) { show(runs); }
  }).catch(function (error) {
    live.appendChild(el("p", {"class": "note"},
      "The results could not be loaded (" + error.message + ")."));
  });
}());
</script>
</body>
</html>
"""


if __name__ == "__main__":
    sys.exit(main())
