#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Publisher of the AMD nightly's results to a CoCo dashboard server.

    amd_coco_publish.py scrape (--pages DIR | --pages-repo URL) --out FILE
        [--repo OWNER/NAME] [--cache DIR] [--last N] [--stamp STAMP]...
        [--branch BRANCH]... [--trigger-kind auto|manual] [--no-github-api]
        [--machine NAME] [--config-template TEMPLATE]
    amd_coco_publish.py push --report FILE [--url URL] [--token-file FILE]
        [--ca-file FILE] [--dry-run]
    amd_coco_publish.py publish <the options of scrape and of push>

scrape reads what the nightly published on gh-pages (data/nightly and
data/bench/v1) and writes a report: one session for each branch of each night
that could build ROCm wheels, holding the jobs of the nightly, the checks of
the wheel lanes, and the cases and probes of the bench lanes that speak for
the night. --pages takes a checkout of gh-pages; --pages-repo fetches one with
git into --cache. The GitHub API is asked once for each nightly run, for the
event that started it; the answer is kept in --cache.

push sends a report to a CoCo server through its Data API, as the user the
token was made for. The server is --url or COCO_WEB_URL, and the token is
COCO_WEB_TOKEN or the first line of --token-file; it is never an argument.
Every id in a report is derived from what it names, so a report can be sent
again and a night can be scraped and sent again: both update the same rows.

A session is 'scheduled', which is what the dashboard's tiles read, only when
GitHub says a schedule started the nightly; a nightly started any other way is
'manual'. A nightly whose event GitHub did not tell is left out of the report,
for a later run to publish, unless --trigger-kind manual asks for it as
'manual'. --last counts the newest nightly runs, those started by hand
included.

Exits 0 when done, 1 when a nightly was left out or the server refused or
failed a part of the report, 2 on bad usage or input. Standard library only.
"""

from __future__ import annotations

import argparse
import datetime
import gzip
import hashlib
import json
import os
import pathlib
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

REPORT_SCHEMA = 1
PUBLISHER = "amd_coco_publish/1"

# The oldest version of the Data API's payloads that holds everything this
# script sends. A server refuses a version newer than its own and accepts the
# older ones it still reads, and versions 3 to 6 add only tables of
# performance rows, which are not sent. Naming a newer version would shut out
# a server that is behind it.
PAYLOAD_VERSION = 2

# What one request holds, and how long its answer is waited for. The server
# takes 200 items, but it applies each in a transaction of its own, about one
# a second on the production server, so a request of that size gets no answer
# in time. These are the sizes CoCo's own client sends.
REQUEST_ITEMS = 50
REQUEST_LEAVES = 2_000
TIMEOUT_S = 120
# What the server refuses outright, whatever the request's size.
MAX_LEAVES = 20_000
MAX_DECODED_BYTES = 32 * 1024 * 1024

DEFAULT_REPO = "ROCm/nixl"
DEFAULT_MACHINE = "gha"
DEFAULT_CONFIG_TEMPLATE = "gha-nixl-nightly-{slug}"
DEFAULT_LAST = 2
GITHUB_TOKEN_ENV = "AMD_COCO_GITHUB_TOKEN"

# One hardware set for every lane: the runners are GitHub's and the GPU and
# the NIC are emulated, so nothing here may group with a real machine.
HARDWARE = {
    "label": "gha-rocjitsu",
    "gpu_marketing_name": "rocjitsu emulated GPU",
    "gfx_identifier": "emulated",
    "amdgpu_devices": [],
    "nic_identifier": None,
    "nic_devices": [],
    "os_pretty_name": "GitHub-hosted runner",
    "kernel_release": "unknown",
    "amdgpu_kmd_version": None,
    "display_label": "GitHub CI (emulated)",
    "notes": (
        "GitHub-hosted runners. The GPU is emulated by rocjitsu and the NIC by"
        " rocm-ernic, so a time measured here is not a time of real hardware."
    ),
}

EXECUTION_KIND = "github-actions"
RUN_STATUSES = ("passed", "failed", "error", "timeout", "blocked", "skipped")
LEAF_OUTCOMES = ("pass", "fail", "error", "timeout", "skip", "blocked")

# What the nightly records, in the words CoCo counts. A word that is in none
# of these reads as a failure, which is also how CoCo reads one it does not know.
JOB_OUTCOMES = {
    "success": "pass",
    "failure": "fail",
    "cancelled": "error",
    "timed_out": "timeout",
    "skipped": "skip",
}
CHECK_OUTCOMES = {"PASS": "pass", "FAIL": "fail", "SKIP": "skip"}
PROBE_OUTCOMES = {"pass": "pass", "fail": "fail", "skip": "skip", "timeout": "timeout"}
CASE_STATUSES = {
    "pass": "passed",
    "fail": "failed",
    "timeout": "timeout",
    "crash": "error",
    "skip": "skipped",
    "blocked": "blocked",
    "not-run": "blocked",
}

_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/ROCm/nixl#coco")
_STAMP_RE = re.compile(r"\d{8}T\d{6}Z")
_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")
_VM_COUNT_RE = re.compile(r"(?:^|[^a-z0-9])(?:vm(\d+)|(\d+)vm)(?:$|[^a-z0-9])")
_SHARD_PATH_RE = re.compile(
    r"[A-Za-z0-9_+-][A-Za-z0-9._+-]*(/[A-Za-z0-9_+-][A-Za-z0-9._+-]*)*"
)
_RETRY_CODES = (429, 502, 503, 504)
_REDIRECT_CODES = (301, 302, 303, 307, 308)
_ATTEMPTS = 5
_SESSION_KEYS = ("session_id", "config_name", "machine_name", "trigger_kind", "stamp")


class PublishError(Exception):
    """Bad usage or input: exit 2."""


class ServerError(Exception):
    """The server refused or failed a request: exit 1."""


class ServerTimeout(ServerError):
    """The server gave no answer to a request in time."""


# ── small helpers ────────────────────────────────────────────────────


def _warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)


def _iso(when: datetime.datetime) -> str:
    # With the fraction when there is one: a case can last well under a
    # second, and a run that starts and ends in the same instant reads as one
    # that did not run in its session.
    when = when.astimezone(datetime.timezone.utc)
    form = "%Y-%m-%dT%H:%M:%S.%fZ" if when.microsecond else "%Y-%m-%dT%H:%M:%SZ"
    return when.strftime(form)


def _parse_time(text: Any) -> Optional[datetime.datetime]:
    if not isinstance(text, str) or not text:
        return None
    try:
        when = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return when


def stamp_time(stamp: str) -> datetime.datetime:
    """Returns the UTC time a nightly stamp (YYYYMMDDTHHMMSSZ) names."""
    if not _STAMP_RE.fullmatch(stamp):
        raise PublishError(f"not a stamp: {stamp!r}")
    return datetime.datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(
        tzinfo=datetime.timezone.utc
    )


def _digest(*parts: Any) -> str:
    text = json.dumps(parts, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _uuid(*parts: Any) -> str:
    return str(uuid.uuid5(_NAMESPACE, json.dumps(parts, separators=(",", ":"))))


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return max(float(value), 0.0)


def _text(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value else None


def _node_count(*names: Any) -> int:
    """Returns the number of guests a lane or job name says it runs, 1 if none."""
    for name in names:
        match = _VM_COUNT_RE.search(name) if isinstance(name, str) else None
        if match:
            return max(int(match.group(1) or match.group(2)), 1)
    return 1


def _unique(name: str, seen: dict[str, int]) -> str:
    seen[name] = seen.get(name, 0) + 1
    return name if seen[name] == 1 else f"{name} #{seen[name]}"


def site_url(repo: str) -> str:
    """Returns where GitHub Pages serves gh-pages of *repo*."""
    owner, name = repo.split("/", 1)
    return f"https://{owner.lower()}.github.io/{name}"


# ── what the nightly published ───────────────────────────────────────


class Pages:
    """A checkout of gh-pages."""

    def __init__(self, root: pathlib.Path, commit: Optional[str] = None) -> None:
        self.root = root
        self.commit = commit

    def exists(self, rel: str) -> bool:
        return (self.root / rel).is_file()

    def json(self, rel: str) -> Any:
        try:
            return json.loads((self.root / rel).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PublishError(f"{rel}: {exc}") from exc

    def records(self, rel: str) -> list[dict[str, Any]]:
        """Returns the records of a gzip NDJSON file, one for each line."""
        try:
            with gzip.open(self.root / rel, "rt", encoding="utf-8") as handle:
                rows = [json.loads(line) for line in handle if line.strip()]
        except (OSError, EOFError, ValueError) as exc:
            raise PublishError(f"{rel}: {exc}") from exc
        if not all(isinstance(row, dict) for row in rows):
            raise PublishError(f"{rel}: a line is not an object")
        return rows


def _git(*args: str, cwd: Optional[pathlib.Path] = None) -> str:
    try:
        done = subprocess.run(
            ("git",) + args,
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PublishError(f"git {args[0]}: {exc}") from exc
    if done.returncode != 0:
        tail = done.stderr.strip().splitlines()[-1:] or ["no message"]
        raise PublishError(f"git {args[0]} failed: {tail[0]}")
    return done.stdout


def fetch_pages(url: str, cache: pathlib.Path) -> Pages:
    """Fetches the tip of gh-pages of *url* into *cache* and returns it."""
    work = cache / "gh-pages"
    if not (work / ".git").is_dir():
        work.mkdir(parents=True, exist_ok=True)
        _git("init", "--quiet", cwd=work)
    _git("fetch", "--quiet", "--depth", "1", url, "gh-pages", cwd=work)
    _git("checkout", "--quiet", "--force", "--detach", "FETCH_HEAD", cwd=work)
    return Pages(work, _git("rev-parse", "HEAD", cwd=work).strip())


Fetch = Callable[[str, Mapping[str, str]], bytes]


def _http_get(url: str, headers: Mapping[str, str]) -> bytes:
    request = urllib.request.Request(url, headers=dict(headers))
    with urllib.request.urlopen(request, timeout=30) as response:
        return bytes(response.read())


class RunLookup:
    """What GitHub says of a workflow run, asked once and kept in the cache."""

    KEYS = (
        "event",
        "status",
        "conclusion",
        "html_url",
        "run_started_at",
        "updated_at",
        "run_attempt",
    )

    def __init__(
        self,
        repo: str,
        cache: Optional[pathlib.Path],
        enabled: bool = True,
        fetch: Fetch = _http_get,
    ) -> None:
        self.repo = repo
        self.cache = cache / "runs" / repo.replace("/", "__") if cache else None
        self.enabled = enabled
        self.fetch = fetch

    def get(self, run_id: Any) -> Optional[dict[str, Any]]:
        """Returns the run's event, state and address, or None when not known."""
        if isinstance(run_id, bool) or not isinstance(run_id, int):
            return None
        kept = self.cache / f"{run_id}.json" if self.cache else None
        if kept is not None and kept.is_file():
            try:
                found = json.loads(kept.read_text(encoding="utf-8"))
                if isinstance(found, dict):
                    return found
            except (OSError, ValueError):
                pass
        if not self.enabled:
            return None
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "amd-coco-publish",
        }
        # Not GITHUB_TOKEN: a token the organisation refuses turns a read that
        # works with no token at all into a 403.
        token = os.environ.get(GITHUB_TOKEN_ENV, "")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        url = f"https://api.github.com/repos/{self.repo}/actions/runs/{run_id}"
        try:
            raw = json.loads(self.fetch(url, headers))
        except (OSError, ValueError) as exc:
            _warn(f"GitHub did not describe run {run_id}: {type(exc).__name__}")
            return None
        if not isinstance(raw, dict):
            return None
        found = {key: raw.get(key) for key in self.KEYS}
        if kept is not None and found.get("status") == "completed":
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")
        return found


# ── from the nightly's records to a report ───────────────────────────


def _run_status(outcomes: Sequence[str]) -> str:
    """Returns the status of a run from the outcomes of its leaves."""
    for outcome, status in (
        ("fail", "failed"),
        ("error", "error"),
        ("timeout", "timeout"),
    ):
        if outcome in outcomes:
            return status
    if "pass" in outcomes:
        return "passed"
    if not outcomes:
        return "error"
    return "blocked" if all(one == "blocked" for one in outcomes) else "skipped"


class _Session:
    """One branch of one night, as it is being put together."""

    def __init__(
        self,
        *,
        repo: str,
        stamp: str,
        branch: Mapping[str, Any],
        session_id: str,
        run_url: str,
    ) -> None:
        results = branch.get("results")
        self.results: Mapping[str, Any] = results if isinstance(results, dict) else {}
        self.repo = repo
        self.stamp = stamp
        self.slug = str(branch.get("slug") or "")
        self.branch = str(branch.get("branch") or "")
        self.sha = _text(branch.get("sha")) or _text(self.results.get("sha"))
        self.version = _text(self.results.get("version"))
        self.session_id = session_id
        self.run_url = run_url
        self.started = stamp_time(stamp)
        self.stacks: dict[str, dict[str, Any]] = {}
        self.runs: list[dict[str, Any]] = []
        self._names: dict[str, dict[str, int]] = {}
        self._builds: dict[str, str] = {}

    # Every stack of a session names the same nixl, so the dashboard's card can
    # name one build. What only some lanes ran is the nixlbench component.
    def stack(self, rocm: Any, bench: Optional[Mapping[str, Any]] = None) -> str:
        """Returns the name of the stack for a ROCm version, making it if new."""
        rocm = rocm if isinstance(rocm, str) and rocm not in ("", "none") else None
        features = [str(one) for one in (bench or {}).get("features") or []]
        name = f"nixl-{self.slug}" if rocm is None else f"rocm-{rocm}_nixl-{self.slug}"
        if features:
            # One integration build a night is the rule. A second one, of
            # other branches or of another tree, may not pass for the first.
            build = _digest(features, (bench or {}).get("merge_tree"))
            name += "_integration"
            if self._builds.setdefault(name, build) != build:
                name += f"-{build[:8]}"
        if name in self.stacks:
            return name
        components: list[dict[str, Any]] = [
            {
                "component_type": "nixl",
                "component_name": "nixl-rocm",
                "version": self.version,
                "ref": self.branch,
                "source_url": f"https://github.com/{self.repo}",
                "source_kind": "git",
                "commit_sha": self.sha,
            }
        ]
        if rocm is not None:
            components.append(
                {
                    "component_type": "rocm",
                    "component_name": f"rocm-{rocm}",
                    "version": rocm,
                }
            )
        nixlbench = self._nixlbench(features, bench) if rocm is not None else None
        if nixlbench is not None:
            components.append(nixlbench)
        self.stacks[name] = {
            "name": name,
            "fingerprint": _digest("stack", name, components),
            "components": components,
        }
        return name

    def _nixlbench(
        self, features: Sequence[str], bench: Optional[Mapping[str, Any]]
    ) -> Optional[dict[str, Any]]:
        record = self.results.get("nixlbench")
        wheel = record.get("wheel") if isinstance(record, dict) else None
        if features and bench is not None:
            # The integration build: the branch with other branches' commits
            # applied, which only the bench run knows.
            return {
                "component_type": "nixlbench",
                "component_name": "nixlbench-rocm",
                "version": _text(bench.get("nixlbench_version")) or self.version,
                "ref": " + ".join([self.branch, *features]),
                "source_url": f"https://github.com/{self.repo}",
                "source_kind": "git",
                "commit_sha": self.sha,
                "fingerprint": _text(bench.get("merge_tree"))
                or _text(bench.get("nixlbench_sha256")),
            }
        if not isinstance(wheel, dict):
            return None
        return {
            "component_type": "nixlbench",
            "component_name": "nixlbench-rocm",
            "version": self.version,
            "ref": self.branch,
            "source_url": f"https://github.com/{self.repo}",
            "source_kind": "git",
            "commit_sha": self.sha,
            "fingerprint": _text(wheel.get("sha256")),
        }

    def add(
        self,
        *,
        kind: str,
        stack: str,
        test_type: str,
        test_name: str,
        subtype: Optional[str],
        tag: Optional[str],
        nodes: int,
        iteration: int = 1,
        status: str,
        error_message: Optional[str] = None,
        command: str = "",
        log_uri: str,
        started: Optional[datetime.datetime] = None,
        seconds: float = 0.0,
        leaves: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        # Two runs of a session may not share an identity: the second gets a number.
        scope = json.dumps([stack, test_type, subtype, tag, nodes, iteration])
        test_name = _unique(test_name, self._names.setdefault(scope, {}))
        identity = [stack, test_type, subtype, tag, test_name, nodes, iteration]
        begin = started or self.started
        self.runs.append(
            {
                "run_id": _uuid("run", self.session_id, *identity),
                "kind": kind,
                "stack": stack,
                "test_type": test_type,
                "test_name": test_name,
                "subtype": subtype,
                "tag": tag,
                "test_tags": [one for one in (subtype, tag) if one],
                "label": f"{stack}__{test_name}",
                "command": command,
                "log_uri": log_uri,
                "nodes": nodes,
                "ppn": 1,
                "iteration": iteration,
                "fingerprint": _digest(
                    "test", test_type, subtype, tag, test_name, nodes
                ),
                "started_at": _iso(begin),
                "finished_at": _iso(begin + datetime.timedelta(seconds=seconds)),
                "status": status if status in RUN_STATUSES else "failed",
                "error_message": None if status == "passed" else error_message,
                "leaves": list(leaves),
            }
        )

    def finished(self, fallback: Optional[datetime.datetime]) -> str:
        ends = [_parse_time(run["finished_at"]) for run in self.runs]
        last = max([end for end in ends if end] + [fallback or self.started])
        return _iso(max(last, self.started))


def _leaf(
    name: str, outcome: str, message: Optional[str], details: Mapping[str, Any]
) -> dict[str, Any]:
    kept = {key: value for key, value in details.items() if value not in (None, "")}
    return {
        "test_name": name,
        "outcome": outcome if outcome in LEAF_OUTCOMES else "fail",
        "error_message": message if outcome != "pass" else None,
        "details": kept or None,
    }


def _add_jobs(session: _Session, finished: Optional[datetime.datetime]) -> None:
    """The jobs of the nightly: a job that failed may have left no check."""
    jobs = [job for job in session.results.get("jobs") or [] if isinstance(job, dict)]
    if not jobs:
        return
    seen: dict[str, int] = {}
    leaves = []
    for job in jobs:
        result = str(job.get("result") or "")
        outcome = JOB_OUTCOMES.get(result, "fail")
        leaves.append(
            _leaf(
                _unique(str(job.get("name") or "job"), seen),
                outcome,
                f"the job's result is {result or 'not recorded'}",
                {"duration_s": job.get("duration_s"), "result": result},
            )
        )
    seconds = (finished - session.started).total_seconds() if finished else 0.0
    session.add(
        kind="unit",
        stack=session.stack(None),
        test_type="nixl_ci",
        test_name="jobs",
        subtype=None,
        tag=None,
        nodes=1,
        status=_run_status([leaf["outcome"] for leaf in leaves]),
        error_message="a job of the nightly did not succeed",
        command=f"AMD Nightly on {session.branch}",
        log_uri=session.run_url,
        seconds=max(seconds, 0.0),
        leaves=leaves,
    )


def _add_wheel_tests(session: _Session) -> None:
    """The checks of the wheel lanes, one run for each script a job ran."""
    for test in session.results.get("tests") or []:
        if not isinstance(test, dict):
            continue
        job = str(test.get("job") or "test")
        script = str(test.get("script") or "checks")
        label = _text(test.get("label"))
        stem = script[:-3] if script.endswith(".py") else script
        seen: dict[str, int] = {}
        leaves = []
        seconds = 0.0
        for check in test.get("checks") or []:
            if not isinstance(check, dict):
                continue
            outcome = CHECK_OUTCOMES.get(str(check.get("status") or ""), "fail")
            seconds += _number(check.get("duration_s"))
            leaves.append(
                _leaf(
                    _unique(str(check.get("name") or "check"), seen),
                    outcome,
                    _text(check.get("detail")),
                    {
                        "detail": check.get("detail"),
                        "duration_s": check.get("duration_s"),
                        "bytes": check.get("bytes"),
                        "path": check.get("path"),
                    },
                )
            )
        session.add(
            kind="unit",
            stack=session.stack(test.get("rocm")),
            test_type="nixl_wheel",
            test_name=f"{stem}[{label}]" if label else stem,
            subtype=job,
            tag=None,
            nodes=_node_count(job),
            status=_run_status([leaf["outcome"] for leaf in leaves]),
            error_message=(
                "a check failed" if leaves else "the script reported no check"
            ),
            command=script,
            log_uri=session.run_url,
            seconds=seconds,
            leaves=leaves,
        )


def _case_message(case: Mapping[str, Any]) -> Optional[str]:
    parts = []
    blocked_by = case.get("blocked_by")
    if isinstance(blocked_by, list) and blocked_by:
        parts.append("blocked by " + ", ".join(str(one) for one in blocked_by))
    for key, lead in (("skip_reason", "skipped: "), ("error_class", "")):
        if _text(case.get(key)):
            parts.append(f"{lead}{case[key]}")
    if _text(case.get("error_excerpt")):
        parts.append(str(case["error_excerpt"]))
    if not parts and case.get("status") == "not-run":
        parts.append("the lane did not report this case")
    return "; ".join(parts) or None


def live_lanes(shard: Mapping[str, Any]) -> list[str]:
    """Returns the lane keys a shard speaks for, as amd-bench.md defines it."""
    lanes = shard.get("lanes")
    superseded = shard.get("superseded_by")
    if shard.get("authoritative") is not True or not isinstance(lanes, dict):
        return []
    gone = superseded if isinstance(superseded, dict) else {}
    return [key for key in lanes if key not in gone]


def _add_bench(
    session: _Session, pages: Pages, shard: Mapping[str, Any], site: str
) -> None:
    """The cases and the probes of the lanes one bench shard speaks for."""
    lanes = set(live_lanes(shard))
    shard_id = str(shard.get("id") or "")
    path = shard.get("path")
    if not lanes:
        return
    # The path is read from a file: it must stay under data/bench/v1.
    if not isinstance(path, str) or not _SHARD_PATH_RE.fullmatch(path):
        _warn(f"the shard {shard_id} has no usable path and is left out")
        return
    base = f"data/bench/v1/{path}"
    if not pages.exists(f"{base}/runs.ndjson.gz"):
        return
    page = f"{site}/bench/runs/{shard_id}.html"
    runs = {
        str(run.get("run_uid")): run
        for run in pages.records(f"{base}/runs.ndjson.gz")
        if f"{run.get('lane')}/{run.get('rocm_version')}" in lanes
    }
    for case in pages.records(f"{base}/cases.ndjson.gz"):
        run = runs.get(str(case.get("run_uid")))
        if run is None:
            continue
        lane = str(run.get("lane") or "")
        name = str(case.get("case_key") or case.get("case_uid") or "case")
        variant = _text(case.get("variant"))
        if variant and variant != "head":
            name += f"@{variant}"
        round_ = case.get("round")
        session.add(
            kind="benchmark",
            stack=session.stack(run.get("rocm_version"), run),
            test_type="nixlbench",
            test_name=name,
            subtype=_text(case.get("backend")),
            tag=lane,
            nodes=_node_count(lane, run.get("env_class")),
            iteration=round_ + 1 if isinstance(round_, int) and round_ >= 0 else 1,
            status=CASE_STATUSES.get(str(case.get("status") or ""), "failed"),
            error_message=_case_message(case),
            command=_text(case.get("cmdline")) or "",
            log_uri=page,
            started=_parse_time(case.get("started_at"))
            or _parse_time(run.get("started_at")),
            seconds=_number(case.get("duration_s")),
        )
    if not pages.exists(f"{base}/tests.ndjson.gz"):
        return
    suites: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for test in pages.records(f"{base}/tests.ndjson.gz"):
        if str(test.get("run_uid")) in runs:
            key = (str(test.get("run_uid")), str(test.get("suite") or "tests"))
            suites.setdefault(key, []).append(test)
    for (run_uid, suite), tests in suites.items():
        run = runs[run_uid]
        lane = str(run.get("lane") or "")
        seen: dict[str, int] = {}
        leaves = [
            _leaf(
                _unique(str(test.get("test_id") or "test"), seen),
                PROBE_OUTCOMES.get(str(test.get("status") or ""), "fail"),
                _text(test.get("error_excerpt")),
                {
                    "duration_s": test.get("duration_s"),
                    "sanitizer": test.get("sanitizer"),
                },
            )
            for test in tests
        ]
        session.add(
            kind="unit",
            stack=session.stack(run.get("rocm_version"), run),
            test_type="nixl_probe",
            test_name=f"{lane}/{suite}",
            subtype=suite,
            tag=lane,
            nodes=_node_count(lane, run.get("env_class")),
            status=_run_status([leaf["outcome"] for leaf in leaves]),
            error_message="a probe failed",
            command=f"{suite} of the {lane} lane",
            log_uri=page,
            started=_parse_time(run.get("started_at")),
            seconds=sum(_number(test.get("duration_s")) for test in tests),
            leaves=leaves,
        )


def build_session(
    *,
    repo: str,
    pages: Pages,
    summary: Mapping[str, Any],
    branch: Mapping[str, Any],
    shards: Iterable[Mapping[str, Any]],
    meta: Optional[Mapping[str, Any]],
    machine: str,
    config_template: str,
    trigger_kind: str,
) -> dict[str, Any]:
    """Returns the session of one branch of one night."""
    stamp = str(summary.get("stamp") or "")
    slug = str(branch.get("slug") or "")
    run_id = summary.get("run_id")
    event = meta.get("event") if meta else None
    if trigger_kind == "auto":
        trigger_kind = "scheduled" if event == "schedule" else "manual"
    run_url = _text(meta.get("html_url") if meta else None) or (
        f"https://github.com/{repo}/actions/runs/{run_id}"
    )
    session = _Session(
        repo=repo,
        stamp=stamp,
        branch=branch,
        session_id=_uuid("session", repo, stamp, slug, trigger_kind),
        run_url=run_url,
    )
    nightly_end = _parse_time(meta.get("updated_at") if meta else None)
    _add_jobs(session, nightly_end)
    _add_wheel_tests(session)
    used = []
    for shard in shards:
        if shard.get("stamp") == stamp and shard.get("slug") == slug:
            before = len(session.runs)
            _add_bench(session, pages, shard, site_url(repo))
            if len(session.runs) > before:
                used.append(str(shard.get("id")))
    config_name = config_template.format(slug=slug)
    return {
        "session_id": session.session_id,
        "config_name": config_name,
        "machine_name": machine,
        "stamp": stamp,
        "branch": session.branch,
        "sha": session.sha,
        "trigger_kind": trigger_kind,
        "trigger_uri": run_url,
        "started_at": _iso(session.started),
        "finished_at": session.finished(nightly_end),
        "launch_command": f"AMD Nightly, run {run_id} of {repo}",
        "config_snapshot": {
            "job": {
                "name": config_name,
                "publisher": PUBLISHER,
                "repository": repo,
                "branch": session.branch,
                "stamp": stamp,
                "nightly_run_id": run_id,
                "nightly_event": event,
                "bench_shards": used,
                "pages_commit": pages.commit,
            },
            "machine": {"name": machine},
            "test_configs": [],
        },
        "hardware": dict(HARDWARE),
        "stacks": list(session.stacks.values()),
        "runs": session.runs,
    }


def scrape(
    pages: Pages,
    lookup: RunLookup,
    *,
    repo: str = DEFAULT_REPO,
    last: int = DEFAULT_LAST,
    stamps: Sequence[str] = (),
    branches: Sequence[str] = (),
    machine: str = DEFAULT_MACHINE,
    config_template: str = DEFAULT_CONFIG_TEMPLATE,
    trigger_kind: str = "auto",
) -> dict[str, Any]:
    """Returns the report of the chosen nights of *pages*."""
    index = pages.json("data/nightly/index.json")
    known = sorted(
        {
            str(run.get("stamp"))
            for run in (index.get("runs") if isinstance(index, dict) else None) or []
            if isinstance(run, dict) and _STAMP_RE.fullmatch(str(run.get("stamp")))
        },
        reverse=True,
    )
    for stamp in stamps:
        if stamp not in known:
            raise PublishError(f"no nightly with the stamp {stamp} was published")
    chosen = sorted(set(stamps), reverse=True) if stamps else known[: max(last, 0)]
    shards: list[dict[str, Any]] = []
    if pages.exists("data/bench/v1/manifest.json"):
        manifest = pages.json("data/bench/v1/manifest.json")
        if not isinstance(manifest, dict):
            raise PublishError("data/bench/v1/manifest.json is not an object")
        quarantine = manifest.get("quarantine") or []
        shards = [
            shard
            for shard in manifest.get("shards") or []
            if isinstance(shard, dict) and shard.get("id") not in quarantine
        ]
    sessions = []
    skipped = []
    for stamp in chosen:
        summary = pages.json(f"data/nightly/{stamp}/summary.json")
        if not isinstance(summary, dict) or summary.get("stamp") != stamp:
            raise PublishError(f"data/nightly/{stamp}/summary.json is not of {stamp}")
        meta = lookup.get(summary.get("run_id"))
        if trigger_kind == "auto" and not _text(meta.get("event") if meta else None):
            # Sent as 'manual' it would stay beside the 'scheduled' session a
            # later run makes of the same night, so it is not sent at all.
            reason = "GitHub did not say what started its run"
            _warn(f"the nightly {stamp} is left out: {reason}")
            skipped.append({"stamp": stamp, "reason": reason})
            continue
        for branch in summary.get("branches") or []:
            results = branch.get("results") if isinstance(branch, dict) else None
            if not isinstance(results, dict) or results.get("supported") is not True:
                continue
            if not _text(branch.get("slug")) or not _text(branch.get("branch")):
                continue
            if branches and branch.get("branch") not in branches:
                continue
            sessions.append(
                build_session(
                    repo=repo,
                    pages=pages,
                    summary=summary,
                    branch=branch,
                    shards=shards,
                    meta=meta,
                    machine=machine,
                    config_template=config_template,
                    trigger_kind=trigger_kind,
                )
            )
    return {
        "schema": REPORT_SCHEMA,
        "publisher": PUBLISHER,
        "generated_at": _iso(datetime.datetime.now(datetime.timezone.utc)),
        "source": {"repository": repo, "pages_commit": pages.commit},
        "sessions": sessions,
        "skipped": skipped,
    }


def tally(session: Mapping[str, Any]) -> dict[str, int]:
    """Counts the tests of a session as the dashboard does.

    A run with leaves counts each leaf, and a run without counts as one.
    """
    counts = {status: 0 for status in RUN_STATUSES}
    by_outcome = {
        "pass": "passed",
        "fail": "failed",
        "error": "error",
        "timeout": "timeout",
        "skip": "skipped",
        "blocked": "blocked",
    }
    for run in session["runs"]:
        if run["status"] in ("blocked", "skipped") or not run["leaves"]:
            counts[run["status"]] += max(len(run["leaves"]), 1)
            continue
        for leaf in run["leaves"]:
            counts[by_outcome.get(leaf["outcome"], "failed")] += 1
    return counts


# ── from a report to the server ──────────────────────────────────────


def load_report(path: pathlib.Path) -> dict[str, Any]:
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PublishError(f"{path}: {exc}") from exc
    if not isinstance(report, dict) or report.get("schema") != REPORT_SCHEMA:
        raise PublishError(f"{path}: not a report of schema {REPORT_SCHEMA}")
    sessions = report.get("sessions")
    if not isinstance(sessions, list) or not all(
        isinstance(one, dict) and all(key in one for key in _SESSION_KEYS)
        for one in sessions
    ):
        raise PublishError(f"{path}: 'sessions' is not a list of sessions")
    return report


def session_start_payload(session: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "session": {
            "session_id": session["session_id"],
            "config_name": session["config_name"],
            "machine_name": session["machine_name"],
            "environment_name": session["machine_name"],
            "config_snapshot_json": session["config_snapshot"],
            "launch_command": session["launch_command"],
            "working_directory": "",
            "started_at": session["started_at"],
            "label": None,
            "trigger_kind": session["trigger_kind"],
            "trigger_uri": session["trigger_uri"],
            "orchestrator_version": PUBLISHER,
        },
        "hardware": session["hardware"],
        "append": False,
    }


def session_stacks_payload(
    session: Mapping[str, Any], launch_session_id: str, hardware_set_id: str
) -> dict[str, Any]:
    return {
        "launch_session_id": launch_session_id,
        "hardware_set_id": hardware_set_id,
        "compute_hardware": None,
        "stacks": [
            {
                "name": stack["name"],
                "fingerprint": stack["fingerprint"],
                "components": stack["components"],
                "fabric_name": None,
                "fabric_provider": None,
                "fabric_device": None,
            }
            for stack in session["stacks"]
        ],
    }


def run_finish_item(
    session: Mapping[str, Any],
    run: Mapping[str, Any],
    *,
    launch_session_id: str,
    hardware_set_id: str,
    stack_id: str,
) -> dict[str, Any]:
    """Returns the item that writes one run, its row included, and its leaves."""
    hardware = session["hardware"]
    return {
        "run_id": run["run_id"],
        "header": {
            "kind": run["kind"],
            "launch_session_id": launch_session_id,
            "hardware_set_id": hardware_set_id,
            "software_stack_id": stack_id,
            "software_stack_name": run["stack"],
            "started_at": run["started_at"],
            "test_type": run["test_type"],
            "test_name": run["test_name"],
            "subtype": run["subtype"],
            "tag": run["tag"],
            "test_tags": run["test_tags"],
            "label": run["label"],
            "execution_kind": EXECUTION_KIND,
            "command": run["command"],
            "working_directory": "",
            "env_snapshot": {},
            "stdout_log_uri": run["log_uri"],
            "topology_nodes": run["nodes"],
            "topology_ppn": run["ppn"],
            "topology_partition": None,
            "iteration": run["iteration"],
            "fingerprint": run["fingerprint"],
        },
        "finish": {
            "status": run["status"],
            "error_message": run["error_message"],
            "node_list": None,
            "started_at": run["started_at"],
            "finished_at": run["finished_at"],
            "stdout_log_uri": run["log_uri"],
        },
        "identity": {
            "software_stack_id": stack_id,
            "software_stack_name": run["stack"],
            "hardware_set_id": hardware_set_id,
            "hardware_label": hardware["label"],
            "gpu_marketing_name": hardware["gpu_marketing_name"],
            "gfx_identifier": hardware["gfx_identifier"],
            "run_started_at": run["started_at"],
            "execution_kind": EXECUTION_KIND,
            "os_pretty_name": hardware["os_pretty_name"],
            "kernel_release": hardware["kernel_release"],
            "node_count": run["nodes"],
        },
        "unit_leaves": [
            {
                "test_name": leaf["test_name"],
                "outcome": leaf["outcome"],
                "error_message": leaf["error_message"],
                "details_json": leaf["details"],
                "started_at": None,
                "finished_at": None,
            }
            for leaf in run["leaves"]
        ],
        "perf_leaves": [],
    }


def _encode(payload: Any) -> bytes:
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def chunks(items: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Splits items between requests, each of the size a request holds.

    An item with more leaves than a request holds goes alone.
    """
    out: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    leaves = 0
    size = 0
    for item in items:
        item_leaves = len(item["unit_leaves"]) + len(item["perf_leaves"])
        item_size = len(_encode(item)) + 1
        if item_leaves > MAX_LEAVES or item_size + 16 > MAX_DECODED_BYTES:
            raise PublishError(
                f"run {item['run_id']} is larger than one request may be"
            )
        if current and (
            len(current) >= REQUEST_ITEMS
            or leaves + item_leaves > REQUEST_LEAVES
            or size + item_size + 16 > MAX_DECODED_BYTES
        ):
            out.append(current)
            current, leaves, size = [], 0, 0
        current.append(item)
        leaves += item_leaves
        size += item_size
    if current:
        out.append(current)
    return out


Opener = Callable[[urllib.request.Request], tuple[int, bytes]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuses to follow a redirect.

    urllib would send the token on to wherever the answer points, and would
    turn a write into a read on the way.
    """

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class Coco:
    """The Data API of one CoCo server."""

    def __init__(
        self,
        url: str,
        token: str,
        ca_file: Optional[str] = None,
        opener: Optional[Opener] = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise PublishError("the server's URL needs http:// or https:// and a host")
        if parts.username or parts.password:
            raise PublishError("the server's URL must carry no credentials")
        if not token:
            raise PublishError("no token: set COCO_WEB_TOKEN or give --token-file")
        self.url = url.rstrip("/")
        self._token = token
        handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
        if parts.scheme == "https":
            try:
                context = ssl.create_default_context(cafile=ca_file)
            except (OSError, ssl.SSLError) as exc:
                raise PublishError(f"the CA file cannot be used: {exc}") from exc
            handlers.append(urllib.request.HTTPSHandler(context=context))
        self._director = urllib.request.build_opener(*handlers)
        self._opener = opener or self._open
        self._sleep = sleep

    def _open(self, request: urllib.request.Request) -> tuple[int, bytes]:
        with self._director.open(request, timeout=TIMEOUT_S) as response:
            return int(response.status), bytes(response.read())

    def pause(self, seconds: float) -> None:
        self._sleep(seconds)

    def _request(
        self,
        method: str,
        route: str,
        body: Optional[bytes],
        retry_timeout: bool = True,
    ) -> Any:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "X-Coco-Payload-Version": str(PAYLOAD_VERSION),
            "Accept": "application/json",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Encoding"] = "gzip"
        failure = "no answer"
        for attempt in range(_ATTEMPTS):
            request = urllib.request.Request(
                f"{self.url}/api/data/{route}",
                data=body,
                headers=headers,
                method=method,
            )
            wait = 2.0
            try:
                status, answer = self._opener(request)
                if not answer:
                    return None
                try:
                    return json.loads(answer)
                except ValueError as exc:
                    raise ServerError(
                        f"{route}: HTTP {status} is not JSON; is this a CoCo server?"
                    ) from exc
            except urllib.error.HTTPError as exc:
                detail = _detail(exc)
                if exc.code == 401:
                    raise ServerError(
                        f"{route}: the server rejected the token; check it, or"
                        " make another on the server's API Tokens page"
                    ) from exc
                if exc.code in _REDIRECT_CODES:
                    where = exc.headers.get("Location") if exc.headers else None
                    raise ServerError(
                        f"{route}: the server redirects to {where or 'another address'};"
                        " give that scheme and host as the URL"
                    ) from exc
                if exc.code not in _RETRY_CODES:
                    raise ServerError(f"{route}: HTTP {exc.code}: {detail}") from exc
                failure = f"HTTP {exc.code}: {detail}"
                after = exc.headers.get("Retry-After") if exc.headers else None
                if after and after.isdigit():
                    wait = min(float(after), 30.0)
            except (urllib.error.URLError, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                if isinstance(reason, TimeoutError):
                    # The server was reached and may still be at work on the
                    # request, which is not the same as no server.
                    failure = f"no answer from {self.url} in {TIMEOUT_S} s"
                    if not retry_timeout:
                        raise ServerTimeout(f"{route}: {failure}") from exc
                else:
                    failure = f"cannot reach {self.url}: {type(reason).__name__}"
            if attempt + 1 < _ATTEMPTS:
                self._sleep(wait * (attempt + 1))
        raise ServerError(f"{route}: {failure}, after {_ATTEMPTS} tries")

    def whoami(self) -> dict[str, Any]:
        found = self._request("GET", "auth/token", None)
        return found if isinstance(found, dict) else {}

    def write(self, route: str, payload: Any, retry_timeout: bool = True) -> Any:
        """Sends one write. With *retry_timeout* off, no answer in time raises
        ServerTimeout at once, for the caller to send less."""
        body = gzip.compress(_encode(payload), mtime=0)
        return self._request("POST", f"write/{route}", body, retry_timeout)


def _detail(exc: urllib.error.HTTPError) -> str:
    """Returns what the server said of an error, and closes its answer."""
    try:
        body = json.loads(exc.read())
    except (OSError, ValueError):
        return str(exc.reason)
    finally:
        exc.close()
    detail = body.get("detail") if isinstance(body, dict) else None
    text = detail if isinstance(detail, str) else json.dumps(detail or body)
    return text[:500]


def _items(
    session: Mapping[str, Any],
    launch_session_id: str,
    hardware_set_id: str,
    stack_ids: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Returns the item of every run of a session, under the ids given."""
    items = []
    for run in session["runs"]:
        stack_id = stack_ids.get(run["stack"])
        if not isinstance(stack_id, str):
            raise PublishError(
                f"the run {run['test_name']} names the stack {run['stack']},"
                " which its session does not hold"
            )
        items.append(
            run_finish_item(
                session,
                run,
                launch_session_id=launch_session_id,
                hardware_set_id=hardware_set_id,
                stack_id=stack_id,
            )
        )
    return items


def _answer(answer: Any, key: str, kind: type, route: str) -> Any:
    """Returns one field of a write's answer, which must be of *kind*."""
    value = answer.get(key) if isinstance(answer, dict) else None
    if not isinstance(value, kind):
        raise ServerError(f"{route}: the answer has no usable '{key}'")
    return value


def _send_runs(coco: Coco, items: Sequence[dict[str, Any]]) -> list[str]:
    """Sends the items of one request and returns what the server refused.

    An item the server says it may take later is sent again after a pause.
    """
    refused: list[str] = []
    pending = items
    for attempt in range(_ATTEMPTS):
        answer = coco.write("run-finish", {"items": pending}, retry_timeout=False)
        results = _answer(answer, "results", list, "run-finish")
        if len(results) != len(pending) or not all(
            isinstance(result, dict) for result in results
        ):
            raise ServerError("run-finish: the answer does not match the items")
        again = []
        for item, result in zip(pending, results):
            if result.get("status") == "ok":
                continue
            if result.get("retryable") and attempt + 1 < _ATTEMPTS:
                again.append(item)
            else:
                name = item["header"]["test_name"]
                refused.append(f"{name}: {result.get('detail')}")
        if not again:
            break
        coco.pause(2.0 * (attempt + 1))
        pending = again
    return refused


def push_session(coco: Coco, session: Mapping[str, Any]) -> list[str]:
    """Writes one session and returns what the server refused of it."""
    started = coco.write("session-start", session_start_payload(session))
    launch_id = _answer(started, "launch_session_id", str, "session-start")
    hardware_id = _answer(started, "hardware_set_id", str, "session-start")
    stacks = coco.write(
        "session-stacks", session_stacks_payload(session, launch_id, hardware_id)
    )
    hardware_id = _answer(stacks, "hardware_set_id", str, "session-stacks")
    stack_ids = _answer(stacks, "software_stacks", dict, "session-stacks")
    for stack in session["stacks"]:
        _answer(stack_ids, stack["name"], str, "session-stacks")
    refused: list[str] = []
    pending = chunks(_items(session, launch_id, hardware_id, stack_ids))[::-1]
    while pending:
        chunk = pending.pop()
        try:
            refused += _send_runs(coco, chunk)
        except ServerTimeout:
            # The same request would only run out of time again, and the
            # server applies an item at a time: send it as two.
            if len(chunk) == 1:
                raise
            middle = len(chunk) // 2
            pending += [chunk[middle:], chunk[:middle]]
    if not refused:
        coco.write(
            "session-finish",
            {"launch_session_id": launch_id, "finished_at": session["finished_at"]},
        )
    return refused


def describe(session: Mapping[str, Any]) -> str:
    counts = tally(session)
    shown = ", ".join(f"{n} {name}" for name, n in counts.items() if n) or "no test"
    return (
        f"{session['stamp']} {session['config_name']} ({session['trigger_kind']}):"
        f" {len(session['runs'])} runs on {len(session['stacks'])} stacks, {shown}"
    )


def push(report: Mapping[str, Any], coco: Optional[Coco]) -> int:
    """Sends every session of *report*; with no server, only checks it."""
    if coco is not None:
        who = coco.whoami()
        # The token is named by its label. Its prefix is a part of the token,
        # and this line may end in a log others read.
        print(
            f"writing to {coco.url} as {who.get('run_as_user')}"
            f" (token labelled {who.get('label') or 'nothing'})",
            flush=True,
        )
    failed = 0
    for session in report["sessions"]:
        # A session can take minutes: say which one is being sent as it starts.
        print(describe(session), flush=True)
        if coco is None:
            # The same work as a send, less the requests.
            stack_ids = {stack["name"]: "stack" for stack in session["stacks"]}
            chunks(_items(session, session["session_id"], "hardware", stack_ids))
            continue
        refused = push_session(coco, session)
        for line in refused[:20]:
            print(f"  refused: {line}", file=sys.stderr)
        if refused:
            failed += 1
            print(
                f"  {len(refused)} runs were refused; the session is left open",
                file=sys.stderr,
            )
    if coco is None:
        print("dry run: nothing was sent")
    return 1 if failed else 0


# ── command line ─────────────────────────────────────────────────────


def _default_cache() -> pathlib.Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return pathlib.Path(base) / "amd-coco-publish"


def _add_scrape_options(parser: argparse.ArgumentParser) -> None:
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--pages", type=pathlib.Path, metavar="DIR")
    source.add_argument("--pages-repo", metavar="URL")
    parser.add_argument("--repo", default=DEFAULT_REPO, metavar="OWNER/NAME")
    parser.add_argument("--cache", type=pathlib.Path, default=None, metavar="DIR")
    parser.add_argument("--last", type=int, default=DEFAULT_LAST, metavar="N")
    parser.add_argument("--stamp", action="append", default=[], metavar="STAMP")
    parser.add_argument("--branch", action="append", default=[], metavar="BRANCH")
    parser.add_argument("--trigger-kind", choices=("auto", "manual"), default="auto")
    parser.add_argument("--no-github-api", action="store_true")
    parser.add_argument("--machine", default=DEFAULT_MACHINE, metavar="NAME")
    parser.add_argument(
        "--config-template", default=DEFAULT_CONFIG_TEMPLATE, metavar="TEMPLATE"
    )


def _add_push_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--url", default=None, metavar="URL")
    parser.add_argument("--token-file", type=pathlib.Path, metavar="FILE")
    parser.add_argument("--ca-file", default=None, metavar="FILE")
    parser.add_argument("--dry-run", action="store_true")


def _scrape(args: argparse.Namespace) -> dict[str, Any]:
    if not _REPO_RE.fullmatch(args.repo):
        raise PublishError(f"--repo is not OWNER/NAME: {args.repo!r}")
    template = args.config_template
    try:
        named = template.format(slug="a") != template.format(slug="b")
    except (IndexError, KeyError, ValueError):
        named = False
    if not named:
        raise PublishError("--config-template must hold {slug} and no other field")
    cache = args.cache or _default_cache()
    if args.pages is not None:
        if not args.pages.is_dir():
            raise PublishError(f"--pages is not a directory: {args.pages}")
        pages = Pages(args.pages)
    else:
        url = args.pages_repo or f"https://github.com/{args.repo}.git"
        pages = fetch_pages(url, cache)
    lookup = RunLookup(args.repo, cache, enabled=not args.no_github_api)
    return scrape(
        pages,
        lookup,
        repo=args.repo,
        last=args.last,
        stamps=args.stamp,
        branches=args.branch,
        machine=args.machine,
        config_template=args.config_template,
        trigger_kind=args.trigger_kind,
    )


def _write_report(report: Mapping[str, Any], path: pathlib.Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    left_out = len(report["skipped"])
    print(
        f"{path}: {len(report['sessions'])} sessions"
        + (f", {left_out} nightly runs left out" if left_out else "")
    )


def _server(args: argparse.Namespace) -> Optional[Coco]:
    if args.dry_run:
        return None
    url = args.url or os.environ.get("COCO_WEB_URL", "")
    if not url:
        raise PublishError("no server: give --url or set COCO_WEB_URL")
    token = os.environ.get("COCO_WEB_TOKEN", "")
    if args.token_file is not None:
        try:
            lines = args.token_file.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise PublishError(f"--token-file: {exc}") from exc
        token = lines[0].strip() if lines else ""
    ca_file = args.ca_file or os.environ.get("COCO_WEB_CA_FILE") or None
    return Coco(url, token, ca_file)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Publish the AMD nightly's results to a CoCo server.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    scraper = commands.add_parser("scrape", help="write a report from gh-pages")
    _add_scrape_options(scraper)
    scraper.add_argument("--out", type=pathlib.Path, required=True, metavar="FILE")
    pusher = commands.add_parser("push", help="send a report to a CoCo server")
    pusher.add_argument("--report", type=pathlib.Path, required=True, metavar="FILE")
    _add_push_options(pusher)
    both = commands.add_parser("publish", help="scrape, then push")
    _add_scrape_options(both)
    both.add_argument("--out", type=pathlib.Path, default=None, metavar="FILE")
    _add_push_options(both)
    args = parser.parse_args(argv)
    try:
        if args.command == "scrape":
            report = _scrape(args)
            _write_report(report, args.out)
            return 1 if report["skipped"] else 0
        if args.command == "push":
            return push(load_report(args.report), _server(args))
        # The server and the token are checked before the fetch.
        coco = _server(args)
        report = _scrape(args)
        if args.out is not None:
            _write_report(report, args.out)
        return max(push(report, coco), 1 if report["skipped"] else 0)
    except PublishError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
