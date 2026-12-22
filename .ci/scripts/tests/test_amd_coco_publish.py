# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Tests of amd_coco_publish.py.

    python3 -m unittest discover -s .ci/scripts/tests -v

The pages are made in a temporary directory, in the layout the nightly and the
bench publisher write on gh-pages. No test reaches GitHub or a CoCo server:
the run lookup and the server's opener are stand-ins. When the coco package
can be imported, the payloads are also checked against its own models.
"""

from __future__ import annotations

import contextlib
import email.message
import gzip
import io
import json
import pathlib
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from typing import Any, Optional
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import amd_coco_publish as publish  # noqa: E402

REPO = "ROCm/nixl"
STAMP = "20261221T033056Z"
OLDER = "20261220T032820Z"
BRANCH = "for-upstream/feat/rocm-wheels"
SLUG = "for-upstream-feat-rocm-wheels"
SHA = "0742f2400cb4ae5140c7eab33e49461a8513241e"
SHARD = f"{STAMP}-{SLUG}-50725836713.a1"
FEATURE = "for-upstream/feat/nvme-kv-nixlbench"

# The fields of the Data API's models, which reject a missing or an unknown one.
SESSION_FIELDS = {
    "session_id",
    "config_name",
    "machine_name",
    "environment_name",
    "config_snapshot_json",
    "launch_command",
    "working_directory",
    "started_at",
    "label",
    "trigger_kind",
    "trigger_uri",
    "orchestrator_version",
}
HARDWARE_FIELDS = {
    "label",
    "gpu_marketing_name",
    "gfx_identifier",
    "amdgpu_devices",
    "nic_identifier",
    "nic_devices",
    "os_pretty_name",
    "kernel_release",
    "amdgpu_kmd_version",
    "display_label",
    "notes",
}
STACK_FIELDS = {
    "name",
    "fingerprint",
    "components",
    "fabric_name",
    "fabric_provider",
    "fabric_device",
}
HEADER_FIELDS = {
    "kind",
    "launch_session_id",
    "hardware_set_id",
    "software_stack_id",
    "software_stack_name",
    "started_at",
    "test_type",
    "test_name",
    "subtype",
    "tag",
    "test_tags",
    "label",
    "execution_kind",
    "command",
    "working_directory",
    "env_snapshot",
    "stdout_log_uri",
    "topology_nodes",
    "topology_ppn",
    "topology_partition",
    "iteration",
    "fingerprint",
}
FINISH_FIELDS = {
    "status",
    "error_message",
    "node_list",
    "started_at",
    "finished_at",
    "stdout_log_uri",
}
IDENTITY_FIELDS = {
    "software_stack_id",
    "software_stack_name",
    "hardware_set_id",
    "hardware_label",
    "gpu_marketing_name",
    "gfx_identifier",
    "run_started_at",
    "execution_kind",
    "os_pretty_name",
    "kernel_release",
    "node_count",
}
LEAF_FIELDS = {
    "test_name",
    "outcome",
    "error_message",
    "details_json",
    "started_at",
    "finished_at",
}


def check(name: str, status: str = "PASS", detail: str = "") -> dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "detail": detail,
        "duration_s": 0.25,
        "bytes": None,
        "path": None,
    }


def branch(
    name: str = BRANCH,
    slug: str = SLUG,
    supported: bool = True,
    tests: Optional[list[dict[str, Any]]] = None,
    jobs: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    if tests is None:
        tests = [
            {
                "job": "test",
                "rocm": "10.2.0",
                "script": "rocm_wheel_smoke_test.py",
                "checks": [check("import"), check("ais-transfer", "SKIP", "no dir")],
            },
            {
                "job": "rocjitsu-2vm",
                "rocm": "10.2.0",
                "script": "rocm_wheel_two_node_test.py",
                "label": "stage1-target",
                "checks": [check("listen")],
            },
        ]
    if jobs is None:
        jobs = [
            {"name": "build", "result": "success", "duration_s": 1691.0},
            {"name": "unit", "result": "success", "duration_s": 289.0},
        ]
    return {
        "branch": name,
        "slug": slug,
        "sha": SHA,
        "passed": supported,
        "results": {
            "schema": 1,
            "ref": name,
            "sha": SHA,
            "version": "1.6.0.dev20261221",
            "supported": supported,
            "jobs": jobs if supported else [],
            "tests": tests if supported else [],
            "nixlbench": {
                "enabled": supported,
                "wheel": {"file": "nixlbench.whl", "sha256": "ba98"},
            },
        },
    }


def bench_run(uid: str, lane: str, rocm: str = "10.2.0", **over: Any) -> dict[str, Any]:
    run = {
        "kind": "run",
        "run_uid": uid,
        "status": "complete",
        "lane": lane,
        "rocm_version": rocm,
        "env_class": "gha-container",
        "features": [],
        "merge_tree": None,
        "nixlbench_version": "1.6.0.dev20261221",
        "nixlbench_sha256": "ba98",
        "started_at": "2026-12-21T04:10:06Z",
        "finished_at": "2026-12-21T04:16:43Z",
    }
    run.update(over)
    return run


def bench_case(uid: str, key: str, status: str = "pass", **over: Any) -> dict[str, Any]:
    case = {
        "kind": "case",
        "run_uid": uid,
        "case_uid": f"{uid}-{key}",
        "case_key": key,
        "variant": "head",
        "round": 0,
        "backend": "POSIX",
        "status": status,
        "skip_reason": None,
        "blocked_by": [],
        "error_class": "",
        "error_excerpt": "",
        "duration_s": 0.202,
        "cmdline": "nixlbench --backend=POSIX",
        "started_at": "2026-12-21T04:10:06Z",
    }
    case.update(over)
    return case


def shard_entry(
    shard_id: str = SHARD, stamp: str = STAMP, **over: Any
) -> dict[str, Any]:
    entry = {
        "id": shard_id,
        "stamp": stamp,
        "slug": SLUG,
        "path": f"night/{stamp}/{SLUG}/{shard_id.rsplit('-', 1)[1]}",
        "authoritative": True,
        "lanes": {"bench-container/10.2.0": {}, "vm2-net/10.2.0": {}},
        "superseded_by": {},
    }
    entry.update(over)
    return entry


class PagesCase(unittest.TestCase):
    """A test that needs a checkout of gh-pages."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.nights: dict[str, dict[str, Any]] = {}
        self.shards: list[dict[str, Any]] = []
        self.quarantine: list[str] = []
        self.events = {50721620626: "schedule", 50579013595: "workflow_dispatch"}

    def write_json(self, rel: str, value: Any) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def write_records(self, rel: str, rows: list[dict[str, Any]]) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row) + "\n")

    def night(
        self, stamp: str = STAMP, run_id: int = 50721620626, branches: Any = None
    ) -> None:
        self.nights[stamp] = {
            "schema": 1,
            "run_id": run_id,
            "stamp": stamp,
            "branches": branches if branches is not None else [branch()],
        }

    def shard(
        self,
        entry: dict[str, Any],
        runs: list[dict[str, Any]],
        cases: list[dict[str, Any]],
        tests: Optional[list[dict[str, Any]]] = None,
    ) -> None:
        self.shards.append(entry)
        base = f"data/bench/v1/{entry['path']}"
        self.write_records(f"{base}/runs.ndjson.gz", runs)
        self.write_records(f"{base}/cases.ndjson.gz", cases)
        self.write_records(f"{base}/tests.ndjson.gz", tests or [])

    def scrape(self, **options: Any) -> dict[str, Any]:
        self.write_json(
            "data/nightly/index.json",
            {"schema": 1, "runs": [{"stamp": stamp} for stamp in self.nights]},
        )
        for stamp, summary in self.nights.items():
            self.write_json(f"data/nightly/{stamp}/summary.json", summary)
        self.write_json(
            "data/bench/v1/manifest.json",
            {"quarantine": self.quarantine, "shards": self.shards},
        )
        lookup = publish.RunLookup(REPO, None, fetch=self.fetch)
        with contextlib.redirect_stderr(io.StringIO()) as self.stderr:
            return publish.scrape(
                publish.Pages(self.root, "a16a189e"), lookup, **options
            )

    def fetch(self, url: str, headers: Any) -> bytes:
        run_id = int(url.rsplit("/", 1)[1])
        if run_id not in self.events:
            raise urllib.error.URLError("unreachable")
        return json.dumps(
            {
                "event": self.events[run_id],
                "status": "completed",
                "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
                "updated_at": "2026-12-21T04:07:50Z",
            }
        ).encode()

    def runs_of(self, session: dict[str, Any], test_type: str) -> list[dict[str, Any]]:
        return [run for run in session["runs"] if run["test_type"] == test_type]


class ScrapeTest(PagesCase):
    def test_one_session_for_each_branch_that_built_wheels(self) -> None:
        self.night(
            branches=[branch(), branch("main", "main", supported=False)],
        )
        report = self.scrape()
        self.assertEqual(report["schema"], publish.REPORT_SCHEMA)
        self.assertEqual(report["source"]["pages_commit"], "a16a189e")
        self.assertEqual(len(report["sessions"]), 1)
        session = report["sessions"][0]
        self.assertEqual(session["config_name"], f"gha-nixl-nightly-{SLUG}")
        self.assertEqual(session["machine_name"], "gha")
        self.assertEqual(session["started_at"], "2026-12-21T03:30:56Z")
        self.assertEqual(
            session["trigger_uri"],
            f"https://github.com/{REPO}/actions/runs/50721620626",
        )

    def test_only_a_night_a_schedule_started_is_scheduled(self) -> None:
        self.night()
        self.night(OLDER, 50579013595)
        self.night("20261219T032653Z", 1)
        report = self.scrape(last=3)
        kinds = {
            session["stamp"]: session["trigger_kind"] for session in report["sessions"]
        }
        self.assertEqual(kinds, {STAMP: "scheduled", OLDER: "manual"})
        # Not sent as 'manual': the scheduled session of a later run would
        # then stand beside it.
        self.assertEqual(
            [one["stamp"] for one in report["skipped"]], ["20261219T032653Z"]
        )
        self.assertIn("20261219T032653Z is left out", self.stderr.getvalue())

    def test_a_night_github_does_not_know_can_be_asked_for_as_manual(self) -> None:
        self.night("20261219T032653Z", 1)
        report = self.scrape(trigger_kind="manual")
        self.assertEqual(report["skipped"], [])
        self.assertEqual(
            [one["trigger_kind"] for one in report["sessions"]], ["manual"]
        )

    def test_a_branch_with_no_slug_is_left_out(self) -> None:
        nameless = branch()
        nameless["slug"] = ""
        self.night(branches=[nameless])
        self.assertEqual(self.scrape()["sessions"], [])

    def test_manual_can_be_asked_for_and_is_another_session(self) -> None:
        self.night()
        scheduled = self.scrape()["sessions"][0]
        manual = self.scrape(trigger_kind="manual")["sessions"][0]
        self.assertEqual(manual["trigger_kind"], "manual")
        self.assertNotEqual(manual["session_id"], scheduled["session_id"])

    def test_ids_do_not_change_between_scrapes(self) -> None:
        self.night()
        first, second = self.scrape(), self.scrape()
        for one, two in zip(first["sessions"], second["sessions"]):
            self.assertEqual(one["session_id"], two["session_id"])
            self.assertEqual(
                [run["run_id"] for run in one["runs"]],
                [run["run_id"] for run in two["runs"]],
            )
            self.assertEqual(one["stacks"], two["stacks"])
        ids = [run["run_id"] for run in first["sessions"][0]["runs"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_last_takes_the_newest_nights_and_stamp_names_one(self) -> None:
        self.night()
        self.night(OLDER, 50579013595)
        newest = self.scrape(last=1)["sessions"]
        self.assertEqual([one["stamp"] for one in newest], [STAMP])
        named = self.scrape(stamps=[OLDER])["sessions"]
        self.assertEqual([one["stamp"] for one in named], [OLDER])
        with self.assertRaises(publish.PublishError):
            self.scrape(stamps=["20260101T000000Z"])

    def test_branch_filter(self) -> None:
        other = branch("for-upstream/feat/nixl-rocm-wheel", "nixl-rocm-wheel")
        self.night(branches=[branch(), other])
        sessions = self.scrape(branches=[other["branch"]])["sessions"]
        self.assertEqual([one["branch"] for one in sessions], [other["branch"]])

    def test_jobs_and_checks_become_unit_runs(self) -> None:
        self.night()
        session = self.scrape()["sessions"][0]
        (jobs,) = self.runs_of(session, "nixl_ci")
        self.assertEqual(jobs["stack"], f"nixl-{SLUG}")
        self.assertEqual(
            [(leaf["test_name"], leaf["outcome"]) for leaf in jobs["leaves"]],
            [("build", "pass"), ("unit", "pass")],
        )
        smoke, two_node = self.runs_of(session, "nixl_wheel")
        self.assertEqual(smoke["stack"], f"rocm-10.2.0_nixl-{SLUG}")
        self.assertEqual(smoke["test_name"], "rocm_wheel_smoke_test")
        self.assertEqual(smoke["subtype"], "test")
        self.assertEqual(smoke["status"], "passed")
        self.assertEqual(
            [leaf["outcome"] for leaf in smoke["leaves"]], ["pass", "skip"]
        )
        self.assertEqual(smoke["leaves"][1]["error_message"], "no dir")
        self.assertEqual(
            two_node["test_name"], "rocm_wheel_two_node_test[stage1-target]"
        )
        self.assertEqual(two_node["nodes"], 2)

    def test_a_failed_job_fails_its_run(self) -> None:
        jobs = [
            {"name": "build", "result": "failure", "duration_s": 12.0},
            {"name": "test", "result": "skipped", "duration_s": 0.0},
            {"name": "unit", "result": "cancelled", "duration_s": 3.0},
            {"name": "odd", "result": "neutral", "duration_s": 3.0},
        ]
        self.night(branches=[branch(tests=[], jobs=jobs)])
        (run,) = self.scrape()["sessions"][0]["runs"]
        self.assertEqual(run["status"], "failed")
        self.assertEqual(
            [leaf["outcome"] for leaf in run["leaves"]],
            ["fail", "skip", "error", "fail"],
        )

    def test_a_script_with_no_check_is_an_error(self) -> None:
        tests = [{"job": "unit", "rocm": "10.2.0", "script": "x.py", "checks": []}]
        self.night(branches=[branch(tests=tests, jobs=[])])
        (run,) = self.scrape()["sessions"][0]["runs"]
        self.assertEqual(run["status"], "error")
        self.assertEqual(run["error_message"], "the script reported no check")

    def test_two_runs_of_one_identity_get_a_number(self) -> None:
        test = {
            "job": "unit",
            "rocm": "10.2.0",
            "script": "x.py",
            "checks": [check("a")],
        }
        self.night(branches=[branch(tests=[test, dict(test)], jobs=[])])
        runs = self.scrape()["sessions"][0]["runs"]
        self.assertEqual([run["test_name"] for run in runs], ["x", "x #2"])
        self.assertNotEqual(runs[0]["run_id"], runs[1]["run_id"])
        self.assertNotEqual(runs[0]["fingerprint"], runs[1]["fingerprint"])


class BenchTest(PagesCase):
    def setUp(self) -> None:
        super().setUp()
        self.night(branches=[branch(tests=[], jobs=[])])

    def test_cases_become_benchmark_runs_in_coco_words(self) -> None:
        cases = [
            bench_case("u1", "bench-container/posix/WRITE/S"),
            bench_case("u1", "bench-container/posix/READ/S", "fail", error_class="rc"),
            bench_case("u1", "bench-container/ucx/a", "crash", error_excerpt="segv"),
            bench_case("u1", "bench-container/ucx/b", "timeout"),
            bench_case("u1", "bench-container/ucx/c", "skip", skip_reason="budget"),
            bench_case(
                "u1",
                "bench-container/redis/READ/N",
                "blocked",
                blocked_by=["W14", "W15"],
                started_at=None,
                duration_s=None,
                cmdline=None,
            ),
            bench_case("u1", "bench-container/ucx/d", "not-run"),
            bench_case("u1", "bench-container/ucx/e", "new-word"),
        ]
        self.shard(shard_entry(), [bench_run("u1", "bench-container")], cases)
        runs = self.runs_of(self.scrape()["sessions"][0], "nixlbench")
        self.assertEqual(
            [run["status"] for run in runs],
            [
                "passed",
                "failed",
                "error",
                "timeout",
                "skipped",
                "blocked",
                "blocked",
                "failed",
            ],
        )
        self.assertEqual({run["kind"] for run in runs}, {"benchmark"})
        self.assertEqual({run["tag"] for run in runs}, {"bench-container"})
        self.assertEqual(runs[0]["subtype"], "POSIX")
        self.assertIsNone(runs[0]["error_message"])
        self.assertEqual(runs[1]["error_message"], "rc")
        self.assertEqual(runs[2]["error_message"], "segv")
        self.assertEqual(runs[4]["error_message"], "skipped: budget")
        self.assertEqual(runs[5]["error_message"], "blocked by W14, W15")
        self.assertEqual(runs[5]["command"], "")
        self.assertEqual(runs[6]["error_message"], "the lane did not report this case")
        self.assertTrue(runs[0]["log_uri"].endswith(f"/bench/runs/{SHARD}.html"))

    def test_a_short_case_keeps_its_fraction_of_a_second(self) -> None:
        self.shard(
            shard_entry(),
            [bench_run("u1", "bench-container")],
            [bench_case("u1", "bench-container/posix/WRITE/S")],
        )
        (run,) = self.runs_of(self.scrape()["sessions"][0], "nixlbench")
        self.assertEqual(run["started_at"], "2026-12-21T04:10:06Z")
        self.assertEqual(run["finished_at"], "2026-12-21T04:10:06.202000Z")

    def test_variants_and_rounds_are_told_apart(self) -> None:
        key = "bench-container/posix/WRITE/S"
        cases = [
            bench_case("u1", key),
            bench_case("u1", key, variant="aa", round=1),
            bench_case("u1", key, variant="aa", round=2),
        ]
        self.shard(shard_entry(), [bench_run("u1", "bench-container")], cases)
        runs = self.runs_of(self.scrape()["sessions"][0], "nixlbench")
        self.assertEqual(
            [(run["test_name"], run["iteration"]) for run in runs],
            [(key, 1), (f"{key}@aa", 2), (f"{key}@aa", 3)],
        )

    def test_a_superseded_lane_and_a_shard_of_no_authority_are_left_out(self) -> None:
        runs = [bench_run("u1", "bench-container"), bench_run("u2", "vm2-net")]
        cases = [bench_case("u1", "bench-container/a"), bench_case("u2", "vm2-net/a")]
        self.shard(shard_entry(superseded_by={"vm2-net/10.2.0": "later"}), runs, cases)
        later = f"{STAMP}-{SLUG}-50999999999.a1"
        self.shard(
            shard_entry(later, lanes={"vm2-net/10.2.0": {}}),
            [bench_run("u9", "vm2-net")],
            [bench_case("u9", "vm2-net/a", "fail")],
        )
        off = f"{STAMP}-{SLUG}-50888888888.a1"
        self.shard(
            shard_entry(off, authoritative=False),
            [bench_run("u5", "bench-container")],
            [bench_case("u5", "bench-container/zzz")],
        )
        session = self.scrape()["sessions"][0]
        got = {(run["test_name"], run["status"]) for run in session["runs"]}
        self.assertEqual(
            got, {("bench-container/a", "passed"), ("vm2-net/a", "failed")}
        )
        self.assertEqual(
            session["config_snapshot"]["job"]["bench_shards"], [SHARD, later]
        )

    def test_a_shard_of_another_night_or_branch_is_left_out(self) -> None:
        self.shard(
            shard_entry(f"{OLDER}-{SLUG}-1.a1", OLDER),
            [bench_run("u1", "bench-container")],
            [bench_case("u1", "bench-container/a")],
        )
        self.assertEqual(self.scrape()["sessions"][0]["runs"], [])

    def test_two_guests_and_the_lane_with_no_rocm(self) -> None:
        runs = [
            bench_run("u1", "vm2-net", env_class="gha-kvm-vm2"),
            bench_run("u2", "vm2-lfverbs", rocm="none", status="blocked"),
        ]
        cases = [
            bench_case("u1", "vm2-net/a"),
            bench_case("u2", "vm2-lfverbs/a", "blocked", blocked_by=["W15"]),
        ]
        lanes: dict[str, Any] = {"vm2-net/10.2.0": {}, "vm2-lfverbs/none": {}}
        self.shard(shard_entry(lanes=lanes), runs, cases)
        net, verbs = self.scrape()["sessions"][0]["runs"]
        self.assertEqual((net["nodes"], net["stack"]), (2, f"rocm-10.2.0_nixl-{SLUG}"))
        self.assertEqual((verbs["nodes"], verbs["stack"]), (2, f"nixl-{SLUG}"))

    def test_the_integration_build_is_a_stack_of_its_own(self) -> None:
        runs = [
            bench_run("u1", "bench-container"),
            bench_run("u2", "vm1-pcie-kv", features=[FEATURE], merge_tree="5960eb07"),
        ]
        cases = [
            bench_case("u1", "bench-container/a"),
            bench_case("u2", "vm1-pcie-kv/a"),
        ]
        lanes: dict[str, Any] = {
            "bench-container/10.2.0": {},
            "vm1-pcie-kv/10.2.0": {},
        }
        self.shard(shard_entry(lanes=lanes), runs, cases)
        session = self.scrape()["sessions"][0]
        stacks = {stack["name"]: stack for stack in session["stacks"]}
        plain = stacks[f"rocm-10.2.0_nixl-{SLUG}"]
        merged = stacks[f"rocm-10.2.0_nixl-{SLUG}_integration"]
        self.assertNotEqual(plain["fingerprint"], merged["fingerprint"])
        by_type = {
            name: {one["component_type"]: one for one in stack["components"]}
            for name, stack in stacks.items()
        }
        # The card names one nixl build, so every stack must name the same one.
        self.assertEqual(
            by_type[plain["name"]]["nixl"], by_type[merged["name"]]["nixl"]
        )
        self.assertEqual(by_type[plain["name"]]["nixl"]["commit_sha"], SHA)
        self.assertEqual(by_type[plain["name"]]["nixlbench"]["ref"], BRANCH)
        self.assertEqual(
            by_type[merged["name"]]["nixlbench"]["ref"], f"{BRANCH} + {FEATURE}"
        )
        self.assertEqual(
            by_type[merged["name"]]["nixlbench"]["fingerprint"], "5960eb07"
        )

    def test_a_second_integration_build_does_not_pass_for_the_first(self) -> None:
        runs = [
            bench_run("u1", "vm1-pcie-kv", features=[FEATURE], merge_tree="5960eb07"),
            bench_run("u2", "vm1-fabric-kv", features=[FEATURE], merge_tree="5960eb07"),
            bench_run("u3", "vm1-s3", features=[FEATURE], merge_tree="0000aaaa"),
        ]
        cases = [
            bench_case("u1", "vm1-pcie-kv/a"),
            bench_case("u2", "vm1-fabric-kv/a"),
            bench_case("u3", "vm1-s3/a"),
        ]
        lanes: dict[str, Any] = {
            "vm1-pcie-kv/10.2.0": {},
            "vm1-fabric-kv/10.2.0": {},
            "vm1-s3/10.2.0": {},
        }
        self.shard(shard_entry(lanes=lanes), runs, cases)
        first, same, other = self.scrape()["sessions"][0]["runs"]
        self.assertEqual(first["stack"], f"rocm-10.2.0_nixl-{SLUG}_integration")
        self.assertEqual(same["stack"], first["stack"])
        self.assertRegex(
            other["stack"], rf"^rocm-10\.2\.0_nixl-{SLUG}_integration-[0-9a-f]{{8}}$"
        )

    def test_a_shard_whose_path_leaves_the_data_is_left_out(self) -> None:
        self.shard(
            shard_entry(),
            [bench_run("u1", "bench-container")],
            [bench_case("u1", "bench-container/a")],
        )
        for path in ("../../nightly", "/etc", "night/../../x", "", None, 7):
            self.shards[0]["path"] = path
            self.assertEqual(self.scrape()["sessions"][0]["runs"], [], path)
            self.assertIn("no usable path", self.stderr.getvalue())

    def test_a_quarantined_shard_is_left_out(self) -> None:
        self.shard(
            shard_entry(),
            [bench_run("u1", "bench-container")],
            [bench_case("u1", "bench-container/a")],
        )
        self.assertEqual(len(self.scrape()["sessions"][0]["runs"]), 1)
        self.quarantine = [SHARD]
        self.assertEqual(self.scrape()["sessions"][0]["runs"], [])

    def test_a_new_commit_is_a_new_stack(self) -> None:
        self.shard(
            shard_entry(),
            [bench_run("u1", "bench-container")],
            [bench_case("u1", "bench-container/a")],
        )
        before = self.scrape()["sessions"][0]["stacks"]
        self.nights[STAMP]["branches"][0]["sha"] = "f" * 40
        after = self.scrape()["sessions"][0]["stacks"]
        self.assertEqual(
            [stack["name"] for stack in before], [stack["name"] for stack in after]
        )
        for old, new in zip(before, after):
            self.assertNotEqual(old["fingerprint"], new["fingerprint"])

    def test_probes_become_one_unit_run_for_each_lane_and_suite(self) -> None:
        tests = [
            {
                "run_uid": "u1",
                "suite": "probe",
                "test_id": "kv/start",
                "status": "pass",
            },
            {
                "run_uid": "u1",
                "suite": "probe",
                "test_id": "kv/stop",
                "status": "fail",
                "error_excerpt": "exit 1",
            },
            {"run_uid": "u1", "suite": "probe", "test_id": "kv/stop", "status": "skip"},
            {"run_uid": "gone", "suite": "probe", "test_id": "x", "status": "pass"},
        ]
        self.shard(shard_entry(), [bench_run("u1", "bench-container")], [], tests)
        (run,) = self.runs_of(self.scrape()["sessions"][0], "nixl_probe")
        self.assertEqual(run["test_name"], "bench-container/probe")
        self.assertEqual(run["status"], "failed")
        self.assertEqual(
            [(leaf["test_name"], leaf["outcome"]) for leaf in run["leaves"]],
            [("kv/start", "pass"), ("kv/stop", "fail"), ("kv/stop #2", "skip")],
        )
        self.assertEqual(run["leaves"][1]["error_message"], "exit 1")

    def test_the_session_ends_with_its_last_run(self) -> None:
        self.shard(
            shard_entry(),
            [bench_run("u1", "bench-container")],
            [bench_case("u1", "bench-container/a", started_at="2026-12-21T04:22:56Z")],
        )
        session = self.scrape()["sessions"][0]
        self.assertEqual(session["finished_at"], "2026-12-21T04:22:56.202000Z")


class TallyTest(unittest.TestCase):
    def test_counts_as_the_dashboard_does(self) -> None:
        def run(status: str, *outcomes: str) -> dict[str, Any]:
            return {"status": status, "leaves": [{"outcome": one} for one in outcomes]}

        session = {
            "runs": [
                run("failed", "pass", "fail", "skip", "odd"),
                run("blocked", "blocked", "blocked"),
                run("passed"),
                run("timeout"),
            ]
        }
        self.assertEqual(
            publish.tally(session),
            {
                "passed": 2,
                "failed": 2,
                "error": 0,
                "timeout": 1,
                "blocked": 2,
                "skipped": 1,
            },
        )


class PayloadTest(PagesCase):
    def session(self) -> dict[str, Any]:
        self.night()
        self.shard(
            shard_entry(),
            [bench_run("u1", "bench-container")],
            [bench_case("u1", "bench-container/a")],
        )
        return self.scrape()["sessions"][0]

    def items(self, session: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            publish.run_finish_item(
                session,
                run,
                launch_session_id=session["session_id"],
                hardware_set_id="00000000-0000-0000-0000-000000000001",
                stack_id="00000000-0000-0000-0000-000000000002",
            )
            for run in session["runs"]
        ]

    def test_every_payload_has_the_fields_of_its_model_and_no_other(self) -> None:
        session = self.session()
        start = publish.session_start_payload(session)
        self.assertEqual(set(start), {"session", "hardware", "append"})
        self.assertEqual(set(start["session"]), SESSION_FIELDS)
        self.assertEqual(set(start["hardware"]), HARDWARE_FIELDS)
        self.assertIs(start["append"], False)
        stacks = publish.session_stacks_payload(session, "s", "h")
        self.assertEqual(
            set(stacks),
            {"launch_session_id", "hardware_set_id", "compute_hardware", "stacks"},
        )
        for stack in stacks["stacks"]:
            self.assertEqual(set(stack), STACK_FIELDS)
            for component in stack["components"]:
                self.assertIn("component_type", component)
                self.assertIn("component_name", component)
        for item in self.items(session):
            self.assertEqual(
                set(item),
                {
                    "run_id",
                    "header",
                    "finish",
                    "identity",
                    "unit_leaves",
                    "perf_leaves",
                },
            )
            self.assertEqual(set(item["header"]), HEADER_FIELDS)
            self.assertEqual(set(item["finish"]), FINISH_FIELDS)
            self.assertEqual(set(item["identity"]), IDENTITY_FIELDS)
            self.assertIn(item["finish"]["status"], publish.RUN_STATUSES)
            self.assertEqual(item["perf_leaves"], [])
            for leaf in item["unit_leaves"]:
                self.assertEqual(set(leaf), LEAF_FIELDS)
                self.assertIn(leaf["outcome"], publish.LEAF_OUTCOMES)

    def test_the_oldest_version_is_named_while_no_perf_row_is_sent(self) -> None:
        # Versions 3 and later add tables of performance rows and nothing
        # else, and a server refuses a version newer than its own: the
        # production server refused 6 when it read 2 to 5.
        self.assertEqual(publish.PAYLOAD_VERSION, 2)
        for item in self.items(self.session()):
            self.assertEqual(item["perf_leaves"], [])

    def test_coco_accepts_the_payloads(self) -> None:
        try:
            from coco.core.models import ingest_payload as models
        except ImportError:
            self.skipTest("the coco package is not installed")
        self.assertLessEqual(models.MIN_PAYLOAD_VERSION, publish.PAYLOAD_VERSION)
        self.assertGreaterEqual(models.PAYLOAD_VERSION, publish.PAYLOAD_VERSION)
        self.assertLessEqual(publish.REQUEST_ITEMS, models.MAX_REQUEST_ITEMS)
        self.assertLessEqual(publish.REQUEST_LEAVES, models.MAX_REQUEST_LEAVES)
        self.assertEqual(models.MAX_REQUEST_LEAVES, publish.MAX_LEAVES)
        self.assertEqual(models.MAX_DECODED_BYTES, publish.MAX_DECODED_BYTES)
        session = self.session()
        models.SessionStartPayload.model_validate(
            publish.session_start_payload(session)
        )
        models.SessionStacksPayload.model_validate(
            publish.session_stacks_payload(session, "s", "h")
        )
        models.RunFinishPayload.model_validate({"items": self.items(session)})
        models.SessionFinishPayload.model_validate(
            {"launch_session_id": "s", "finished_at": session["finished_at"]}
        )


class ChunksTest(unittest.TestCase):
    @staticmethod
    def item(leaves: int = 0, pad: int = 0) -> dict[str, Any]:
        return {
            "run_id": "r",
            "unit_leaves": [{"test_name": "t"}] * leaves,
            "perf_leaves": [],
            "pad": "x" * pad,
        }

    def test_at_most_fifty_items_in_a_request(self) -> None:
        # The server takes 200, and at one item a second on the production
        # server it cannot answer a request of that size in time.
        sizes = [len(chunk) for chunk in publish.chunks([self.item()] * 120)]
        self.assertEqual(sizes, [50, 50, 20])
        self.assertEqual(publish.chunks([]), [])

    def test_the_leaves_of_a_request_are_capped(self) -> None:
        with mock.patch.object(publish, "REQUEST_LEAVES", 10):
            sizes = [len(chunk) for chunk in publish.chunks([self.item(4)] * 5)]
            self.assertEqual(sizes, [2, 2, 1])
            # More leaves than a request holds, and fewer than the server
            # refuses: the item goes alone.
            sizes = [len(chunk) for chunk in publish.chunks([self.item(11)] * 2)]
            self.assertEqual(sizes, [1, 1])
            with mock.patch.object(publish, "MAX_LEAVES", 20):
                with self.assertRaises(publish.PublishError):
                    publish.chunks([self.item(21)])

    def test_the_bytes_of_a_request_are_capped(self) -> None:
        with mock.patch.object(publish, "MAX_DECODED_BYTES", 4096):
            sizes = [len(chunk) for chunk in publish.chunks([self.item(pad=1500)] * 5)]
            self.assertEqual(sizes, [2, 2, 1])
            with self.assertRaises(publish.PublishError):
                publish.chunks([self.item(pad=5000)])


def http_error(code: int, detail: Any = "no", retry_after: Optional[str] = None) -> Any:
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    body = io.BytesIO(json.dumps({"detail": detail}).encode())
    return urllib.error.HTTPError("http://coco/x", code, "status", headers, body)


class Server:
    """Stands in for urlopen: answers in turn, and keeps what was asked."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.requests: list[urllib.request.Request] = []
        self.slept: list[float] = []

    def __call__(self, request: urllib.request.Request) -> tuple[int, bytes]:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return 200, b"" if answer is None else json.dumps(answer).encode()

    def coco(self, token: str = "coco_secret") -> publish.Coco:
        return publish.Coco(
            "http://coco:8765/", token, opener=self, sleep=self.slept.append
        )


class CocoTest(unittest.TestCase):
    def test_a_write_is_gzip_json_with_the_three_headers(self) -> None:
        server = Server({"ok": True})
        answer = server.coco().write("session-start", {"a": [1, 2]})
        self.assertEqual(answer, {"ok": True})
        (request,) = server.requests
        self.assertEqual(
            request.full_url, "http://coco:8765/api/data/write/session-start"
        )
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer coco_secret")
        self.assertEqual(
            request.get_header("X-coco-payload-version"), str(publish.PAYLOAD_VERSION)
        )
        self.assertEqual(request.get_header("Content-encoding"), "gzip")
        assert isinstance(request.data, bytes)
        self.assertEqual(json.loads(gzip.decompress(request.data)), {"a": [1, 2]})

    def test_whoami_is_a_get_with_no_body(self) -> None:
        server = Server({"run_as_user": "nixl-ci", "token_prefix": "coco_KK"})
        self.assertEqual(server.coco().whoami()["run_as_user"], "nixl-ci")
        (request,) = server.requests
        self.assertEqual(request.full_url, "http://coco:8765/api/data/auth/token")
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)

    def test_an_empty_answer_is_none(self) -> None:
        self.assertIsNone(Server(None).coco().write("session-finish", {}))

    def test_a_busy_server_is_asked_again_after_its_wait(self) -> None:
        server = Server(
            http_error(503, "busy", "7"), urllib.error.URLError("down"), {"ok": 1}
        )
        self.assertEqual(server.coco().write("run-finish", {}), {"ok": 1})
        self.assertEqual(len(server.requests), 3)
        self.assertEqual(server.slept, [7.0, 4.0])

    def test_it_gives_up_after_five_tries(self) -> None:
        server = Server(*[http_error(503, "busy")] * 5)
        with self.assertRaises(publish.ServerError) as caught:
            server.coco().write("run-finish", {})
        self.assertEqual(len(server.requests), 5)
        self.assertIn("after 5 tries", str(caught.exception))

    def test_no_answer_in_time_is_not_a_server_out_of_reach(self) -> None:
        slow = TimeoutError("timed out")
        server = Server(urllib.error.URLError(slow), slow, {"ok": 1})
        self.assertEqual(server.coco().write("session-start", {}), {"ok": 1})
        self.assertEqual(len(server.requests), 3)
        server = Server(*[slow] * 5)
        with self.assertRaises(publish.ServerError) as caught:
            server.coco().write("session-start", {})
        self.assertNotIsInstance(caught.exception, publish.ServerTimeout)
        self.assertIn("no answer from http://coco:8765 in 120 s", str(caught.exception))
        self.assertNotIn("cannot reach", str(caught.exception))

    def test_a_write_can_stop_at_the_first_answer_that_is_late(self) -> None:
        server = Server(TimeoutError("timed out"))
        with self.assertRaises(publish.ServerTimeout):
            server.coco().write("run-finish", {}, retry_timeout=False)
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(server.slept, [])

    def test_a_refusal_is_not_asked_again_and_says_why(self) -> None:
        for code, detail, expected in (
            (409, "versions 2 to 5 are accepted", "versions 2 to 5"),
            (422, [{"loc": ["body", "x"]}], "loc"),
            (500, "a bug", "HTTP 500"),
        ):
            server = Server(http_error(code, detail))
            with self.assertRaises(publish.ServerError) as caught:
                server.coco().write("session-start", {})
            self.assertEqual(len(server.requests), 1)
            self.assertIn(expected, str(caught.exception))

    def test_a_rejected_token_is_named_and_never_shown(self) -> None:
        server = Server(http_error(401, "bad token coco_secret"))
        with self.assertRaises(publish.ServerError) as caught:
            server.coco().whoami()
        self.assertIn("rejected the token", str(caught.exception))
        self.assertNotIn("coco_secret", str(caught.exception))

    def test_an_answer_that_is_not_json_is_an_error(self) -> None:
        class Html(Server):
            def __call__(self, request: urllib.request.Request) -> tuple[int, bytes]:
                return 200, b"<html>"

        with self.assertRaises(publish.ServerError):
            Html().coco().write("session-start", {})

    def test_a_redirect_is_not_followed_and_says_where_it_points(self) -> None:
        error = http_error(302)
        error.headers["Location"] = "https://coco.example/api/data/write/x"
        server = Server(error)
        with self.assertRaises(publish.ServerError) as caught:
            server.coco().write("session-start", {})
        self.assertEqual(len(server.requests), 1)
        self.assertIn("redirects to https://coco.example/", str(caught.exception))
        # The handler the real opener is built with: urllib would send the
        # token on to the new address, and send the write as a read.
        request = urllib.request.Request("http://coco/x", data=b"{}", method="POST")
        handler: Any = publish._NoRedirect()
        self.assertIsNone(
            handler.redirect_request(
                request, None, 302, "Found", {}, "https://elsewhere.example/x"
            )
        )

    def test_the_url_and_the_token_are_checked(self) -> None:
        for url in ("coco.example", "ftp://coco", "http://user:pw@coco", "http://"):
            with self.assertRaises(publish.PublishError):
                publish.Coco(url, "token")
        with self.assertRaises(publish.PublishError):
            publish.Coco("http://coco", "")
        publish.Coco("https://coco.example", "token")
        with self.assertRaises(publish.PublishError) as caught:
            publish.Coco("https://coco.example", "token", ca_file="/no/such/ca.pem")
        self.assertIn("CA file", str(caught.exception))


def ok(count: int = 1) -> dict[str, Any]:
    result = {"status": "ok", "detail": None, "retryable": False}
    return {"results": [result] * count}


START = {"launch_session_id": "S", "hardware_set_id": "H0", "target": None}


class PushTest(PagesCase):
    def session(self) -> dict[str, Any]:
        self.night(branches=[branch(jobs=[])])
        return self.scrape()["sessions"][0]

    def stacks(self, session: dict[str, Any]) -> dict[str, Any]:
        ids = {stack["name"]: f"id-{n}" for n, stack in enumerate(session["stacks"])}
        return {"hardware_set_id": "H1", "software_stacks": ids, "hydrated": False}

    def bodies(self, server: Server) -> list[tuple[str, Any]]:
        out = []
        for request in server.requests:
            assert isinstance(request.data, bytes)
            route = request.full_url.rsplit("/", 1)[1]
            out.append((route, json.loads(gzip.decompress(request.data))))
        return out

    def test_a_session_is_started_given_its_stacks_filled_and_finished(self) -> None:
        session = self.session()
        server = Server(START, self.stacks(session), ok(2), None)
        self.assertEqual(publish.push_session(server.coco(), session), [])
        sent = self.bodies(server)
        self.assertEqual(
            [route for route, _ in sent],
            ["session-start", "session-stacks", "run-finish", "session-finish"],
        )
        self.assertEqual(sent[1][1]["launch_session_id"], "S")
        self.assertEqual(sent[1][1]["hardware_set_id"], "H0")
        items = sent[2][1]["items"]
        self.assertEqual(len(items), 2)
        for item in items:
            # The ids are the server's answers, not the report's.
            self.assertEqual(item["header"]["launch_session_id"], "S")
            self.assertEqual(item["header"]["hardware_set_id"], "H1")
            self.assertEqual(item["identity"]["hardware_set_id"], "H1")
            self.assertTrue(item["header"]["software_stack_id"].startswith("id-"))
        self.assertEqual(
            sent[3][1],
            {"launch_session_id": "S", "finished_at": session["finished_at"]},
        )

    def test_an_item_that_may_pass_later_is_sent_again_alone(self) -> None:
        session = self.session()
        busy = {"status": "error", "detail": "deadlock", "retryable": True}
        first = {"results": [ok()["results"][0], busy]}
        server = Server(START, self.stacks(session), first, ok(1), None)
        self.assertEqual(publish.push_session(server.coco(), session), [])
        sent = self.bodies(server)
        self.assertEqual(len(sent[3][1]["items"]), 1)
        self.assertEqual(
            sent[3][1]["items"][0]["run_id"], sent[2][1]["items"][1]["run_id"]
        )
        self.assertEqual(sent[4][0], "session-finish")
        self.assertEqual(server.slept, [2.0])

    def test_a_request_with_no_answer_in_time_is_sent_again_in_halves(self) -> None:
        tests = [
            {
                "job": "unit",
                "rocm": "10.2.0",
                "script": f"t{n}.py",
                "checks": [check("a")],
            }
            for n in range(4)
        ]
        self.night(branches=[branch(tests=tests, jobs=[])])
        session = self.scrape()["sessions"][0]
        slow = TimeoutError("timed out")
        server = Server(
            START, self.stacks(session), slow, ok(2), slow, ok(1), ok(1), None
        )
        self.assertEqual(publish.push_session(server.coco(), session), [])
        sent = self.bodies(server)
        names = [
            [item["header"]["test_name"] for item in body["items"]]
            for route, body in sent
            if route == "run-finish"
        ]
        # The request that got no answer is not sent again as it was.
        self.assertEqual(
            names,
            [["t0", "t1", "t2", "t3"], ["t0", "t1"], ["t2", "t3"], ["t2"], ["t3"]],
        )
        self.assertEqual(sent[-1][0], "session-finish")

    def test_one_run_with_no_answer_in_time_stops_the_session(self) -> None:
        session = self.session()
        slow = TimeoutError("timed out")
        server = Server(START, self.stacks(session), slow, slow)
        with self.assertRaises(publish.ServerTimeout):
            publish.push_session(server.coco(), session)
        self.assertEqual(self.bodies(server)[-1][0], "run-finish")

    def test_a_refused_item_leaves_the_session_open(self) -> None:
        session = self.session()
        bad = {"status": "error", "detail": "ref 1f2e", "retryable": False}
        answer = {"results": [bad, ok()["results"][0]]}
        server = Server(START, self.stacks(session), answer)
        refused = publish.push_session(server.coco(), session)
        self.assertEqual(refused, ["rocm_wheel_smoke_test: ref 1f2e"])
        self.assertEqual(self.bodies(server)[-1][0], "run-finish")

    def test_push_says_who_writes_and_fails_on_a_refusal(self) -> None:
        session = self.session()
        bad = {"status": "error", "detail": "ref 1f2e", "retryable": False}
        server = Server(
            {"run_as_user": "nixl-ci", "token_prefix": "coco_sec", "label": "trial"},
            START,
            self.stacks(session),
            {"results": [bad, bad]},
        )
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = publish.push({"sessions": [session]}, server.coco())
        self.assertEqual(code, 1)
        self.assertIn("as nixl-ci (token labelled trial)", out.getvalue())
        # Neither the token nor its prefix, which is a part of it.
        self.assertNotIn("coco_sec", out.getvalue() + err.getvalue())
        self.assertIn("2 runs were refused", err.getvalue())

    def test_an_answer_of_another_shape_is_an_error_not_a_crash(self) -> None:
        session = self.session()
        stacks = self.stacks(session)
        short = dict(stacks, software_stacks={})
        for answers in (
            (None,),
            ({"launch_session_id": "S"},),
            (START, {"hardware_set_id": "H1"}),
            (START, short),
            (START, stacks, {"results": [ok()["results"][0]]}),
            (START, stacks, {"results": ["ok", "ok"]}),
            (START, stacks, {}),
        ):
            with self.assertRaises(publish.ServerError):
                publish.push_session(Server(*answers).coco(), session)

    def test_a_report_whose_run_names_no_stack_of_its_session(self) -> None:
        session = self.session()
        session["runs"][0]["stack"] = "gone"
        with self.assertRaises(publish.PublishError):
            with contextlib.redirect_stdout(io.StringIO()):
                publish.push({"sessions": [session]}, None)

    def test_a_dry_run_sends_nothing(self) -> None:
        session = self.session()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(publish.push({"sessions": [session]}, None), 0)
        self.assertIn("nothing was sent", out.getvalue())
        self.assertIn("2 passed, 1 skipped", out.getvalue())


class RunLookupTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cache = pathlib.Path(self._tmp.name)
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.answer: Any = {"event": "schedule", "status": "completed", "extra": 1}

    def fetch(self, url: str, headers: Any) -> bytes:
        self.calls.append((url, dict(headers)))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return json.dumps(self.answer).encode()

    def lookup(self, **options: Any) -> publish.RunLookup:
        return publish.RunLookup(REPO, self.cache, fetch=self.fetch, **options)

    def test_a_finished_run_is_asked_for_once(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=True):
            first = self.lookup().get(7)
            second = self.lookup().get(7)
        assert first is not None
        self.assertEqual(first["event"], "schedule")
        self.assertNotIn("extra", first)
        self.assertEqual(second, first)
        self.assertEqual(len(self.calls), 1)
        url, headers = self.calls[0]
        self.assertEqual(url, f"https://api.github.com/repos/{REPO}/actions/runs/7")
        self.assertNotIn("Authorization", headers)

    def test_a_run_that_has_not_finished_is_asked_for_again(self) -> None:
        self.answer = {"event": "schedule", "status": "in_progress"}
        self.lookup().get(7)
        self.lookup().get(7)
        self.assertEqual(len(self.calls), 2)

    def test_only_its_own_token_is_sent(self) -> None:
        env = {"GITHUB_TOKEN": "classic", publish.GITHUB_TOKEN_ENV: "fine"}
        with mock.patch.dict("os.environ", env, clear=True):
            self.lookup().get(7)
        self.assertEqual(self.calls[0][1]["Authorization"], "Bearer fine")

    def test_a_failure_and_a_lookup_that_is_off_know_nothing(self) -> None:
        self.answer = urllib.error.URLError("down")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(self.lookup().get(7))
        self.assertIsNone(self.lookup(enabled=False).get(8))
        self.assertEqual(len(self.calls), 1)
        self.assertIsNone(self.lookup().get("7"))

    def test_what_was_kept_is_used_when_the_lookup_is_off(self) -> None:
        self.lookup().get(7)
        found = self.lookup(enabled=False).get(7)
        assert found is not None
        self.assertEqual(found["event"], "schedule")


class MainTest(PagesCase):
    def run_main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = publish.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_scrape_then_a_dry_push(self) -> None:
        self.night()
        self.scrape()
        report = self.root / "out" / "report.json"
        code, out, _ = self.run_main(
            "scrape",
            "--pages",
            str(self.root),
            "--cache",
            str(self.root / "cache"),
            "--no-github-api",
            "--trigger-kind",
            "manual",
            "--out",
            str(report),
        )
        self.assertEqual(code, 0)
        self.assertIn("1 sessions", out)
        loaded = publish.load_report(report)
        self.assertEqual(loaded["sessions"][0]["trigger_kind"], "manual")
        code, out, _ = self.run_main("push", "--report", str(report), "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("(manual)", out)

    def test_a_night_left_out_is_exit_one_and_the_rest_is_still_done(self) -> None:
        self.night()
        self.scrape()
        report = self.root / "report.json"
        pages = ("--pages", str(self.root), "--no-github-api")
        code, out, err = self.run_main("scrape", *pages, "--out", str(report))
        self.assertEqual(code, 1)
        self.assertIn("0 sessions, 1 nightly runs left out", out)
        self.assertIn("is left out", err)
        self.assertEqual(publish.load_report(report)["sessions"], [])
        code, out, _ = self.run_main("publish", *pages, "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("nothing was sent", out)

    def test_bad_input_is_exit_two(self) -> None:
        self.night()
        self.scrape()
        pages = ("--pages", str(self.root), "--no-github-api")
        out = ("--out", str(self.root / "r.json"))
        for argv in (
            ("scrape", *pages, *out, "--stamp", "20260101T000000Z"),
            ("scrape", *pages, *out, "--repo", "nixl"),
            ("scrape", *pages, *out, "--config-template", "fixed"),
            ("scrape", *pages, *out, "--config-template", "{{slug}}"),
            ("scrape", *pages, *out, "--config-template", "{slug}-{night}"),
            ("scrape", "--pages", str(self.root / "none"), *out),
            ("push", "--report", str(self.root / "none.json")),
            ("push", "--report", str(self.root / "data/nightly/index.json")),
        ):
            code, _, err = self.run_main(*argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("error:", err)

    def test_a_push_needs_a_server_and_a_token(self) -> None:
        self.night()
        self.scrape()
        report = self.root / "r.json"
        self.run_main(
            "scrape", "--pages", str(self.root), "--no-github-api", "--out", str(report)
        )
        with mock.patch.dict("os.environ", {}, clear=True):
            code, _, err = self.run_main("push", "--report", str(report))
            self.assertEqual(code, 2)
            self.assertIn("no server", err)
            code, _, err = self.run_main(
                "push", "--report", str(report), "--url", "http://127.0.0.1:1"
            )
            self.assertEqual(code, 2)
            self.assertIn("no token", err)


if __name__ == "__main__":
    unittest.main()
