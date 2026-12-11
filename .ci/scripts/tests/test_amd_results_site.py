# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Tests of the root page amd_results_site.py renders, its bench link and KVBench.

python3 -m unittest discover -s .ci/scripts/tests -v
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import amd_results_site as site  # noqa: E402

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "amd_results_site.py"
NOTE = '<p class="note">The transfer rates come from emulated devices'
SUMMARY: dict[str, Any] = {
    "schema": 1,
    "run_id": "44814378049",
    "stamp": "20261120T033018Z",
    "upstream_main_sha": "0123456789abcdef0123",
    "branches": [
        {
            "branch": "for-upstream/feat/rocm-wheels",
            "slug": "for-upstream-feat-rocm-wheels",
            "sha": "5a84605a50fe69a86689",
            "passed": True,
            "results": {"supported": True, "version": "1.6.0"},
        }
    ],
}


class RootPage(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.site = pathlib.Path(scratch.name) / "site"
        summary = pathlib.Path(scratch.name) / "nightly-summary.json"
        summary.write_text(json.dumps(SUMMARY), encoding="utf-8")
        site.add(self.site, summary)

    def page(self) -> str:
        site.render(self.site)
        return (self.site / "index.html").read_text(encoding="utf-8")

    def publish_bench(self) -> None:
        (self.site / "bench").mkdir()
        (self.site / "bench" / "index.html").write_text("<p>bench</p>\n")

    def test_the_template_holds_the_placeholder_before_the_note(self) -> None:
        self.assertEqual(site.PAGE.count("@@BENCH@@"), 1)
        self.assertEqual(site.PAGE.count("@@RUNS@@"), 1)
        self.assertEqual(site.PAGE.count("@@KVBENCH@@"), 1)
        self.assertIn("\n@@BENCH@@" + NOTE, site.PAGE)
        self.assertEqual(
            site.BENCH_LINK,
            '<p><a href="bench/index.html">nixlbench runs: failures, skips and'
            " blocked lanes of each bench run</a></p>\n",
        )

    def test_without_a_bench_page_the_root_page_does_not_change(self) -> None:
        page = self.page()
        rows = site.run_rows(site.scan(self.site))
        self.assertIn("2026-11-20 03:30 UTC", rows)
        self.assertEqual(
            page,
            site.PAGE.replace("@@BENCH@@", "")
            .replace("@@RUNS@@", rows)
            .replace("@@KVBENCH@@", ""),
        )
        self.assertNotIn("KVBench", page)
        self.assertNotIn("bench/", page)
        self.assertNotIn("nixlbench", page)
        self.assertNotIn("@@", page)

    def test_a_bench_directory_without_its_page_is_not_linked(self) -> None:
        plain = self.page()
        (self.site / "bench" / "runs").mkdir(parents=True)
        (self.site / "bench" / "runs" / "x.html").write_text("x\n")
        self.assertEqual(self.page(), plain)
        (self.site / "bench" / "index.html").mkdir()
        self.assertEqual(self.page(), plain)

    def test_with_a_bench_page_the_link_is_before_the_note(self) -> None:
        plain = self.page()
        self.publish_bench()
        page = self.page()
        self.assertEqual(page.count(site.BENCH_LINK), 1)
        self.assertEqual(page.count("bench/index.html"), 1)
        self.assertIn("night by night.</p>\n" + site.BENCH_LINK + NOTE, page)
        self.assertEqual(page.replace(site.BENCH_LINK, ""), plain)
        self.assertNotIn("@@", page)

    def test_a_run_cannot_fill_the_placeholder(self) -> None:
        summary = dict(SUMMARY, stamp="20261121T033018Z")
        summary["branches"] = [
            dict(SUMMARY["branches"][0], branch="@@BENCH@@ @@RUNS@@", slug="x")
        ]
        path = self.site.parent / "second.json"
        path.write_text(json.dumps(summary), encoding="utf-8")
        site.add(self.site, path)
        self.publish_bench()
        page = self.page()
        self.assertEqual(page.count(site.BENCH_LINK), 1)
        self.assertIn("<b>@@BENCH@@ @@RUNS@@</b>", page)

    def test_the_command_still_runs_isolated(self) -> None:
        self.publish_bench()
        done = subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT), "render", "--site", self.site],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(done.stdout, "index.html\n")
        page = (self.site / "index.html").read_text(encoding="utf-8")
        self.assertEqual(page.count(site.BENCH_LINK), 1)
        self.assertFalse((self.site / "index.html.tmp").exists())

    def test_with_the_app_published_the_page_moves_to_classic(self) -> None:
        plain = self.page()
        app = "<!doctype html><div id=root></div>\n"
        (self.site / "index.html").write_text(app, encoding="utf-8")
        (self.site / site.APP_MARKER).write_text("{}\n", encoding="utf-8")
        self.assertEqual(site.render(self.site), "classic.html")
        self.assertEqual((self.site / "index.html").read_text(encoding="utf-8"), app)
        self.assertEqual(
            (self.site / "classic.html").read_text(encoding="utf-8"), plain
        )
        (self.site / site.APP_MARKER).unlink()
        self.assertEqual(site.render(self.site), "index.html")


CASES = (
    "etcd\tpass\t1\tAn etcd server\trequired\n"
    "unit\tpass\t0\tKVBench's unit tests\trequired\n"
    "ct-perftest-vram\tfail\t4\tGPU memory\toptional\n"
)
META: dict[str, Any] = {
    "stamp": "20261211T040000Z",
    "run_id": 48659132761,
    "run_attempt": 1,
    "repository": "ROCm/nixl",
    "source_run_id": 48465452906,
    "branch": "for-upstream/feat/rocm-wheels",
    "sha": "92e642adf3770dedc87cc0ddb30dce5a6d3173b7",
    "version": "1.6.0.dev20261210",
    "rocm": "10.2.0",
}


class KVBench(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = pathlib.Path(scratch.name)
        self.site = self.scratch / "site"
        nightly = self.scratch / "nightly-summary.json"
        nightly.write_text(json.dumps(SUMMARY), encoding="utf-8")
        site.add(self.site, nightly)

    def summary(self, cases: str = CASES, **meta: Any) -> pathlib.Path:
        tsv = self.scratch / "cases.tsv"
        tsv.write_text(cases, encoding="utf-8")
        summary = site.kvbench_summary(site.kvbench_cases(tsv), {**META, **meta})
        path = self.scratch / f"kvbench-{summary['stamp']}.json"
        path.write_text(json.dumps(summary), encoding="utf-8")
        return path

    def test_an_optional_case_may_fail(self) -> None:
        summary = json.loads(self.summary().read_text())
        self.assertTrue(summary["passed"])
        self.assertIsNone(summary["reason"])
        self.assertEqual(
            [(c["name"], c["status"], c["required"]) for c in summary["cases"]],
            [
                ("etcd", "pass", True),
                ("unit", "pass", True),
                ("ct-perftest-vram", "fail", False),
            ],
        )
        self.assertEqual(summary["cases"][0]["seconds"], 1.0)

    def test_a_required_case_that_fails_fails_the_run(self) -> None:
        cases = CASES.replace("unit\tpass", "unit\tfail")
        summary = json.loads(self.summary(cases).read_text())
        self.assertFalse(summary["passed"])
        self.assertEqual(summary["reason"], "did not pass: unit")

    def test_no_case_is_not_a_pass(self) -> None:
        for cases in ("", "\n"):
            summary = json.loads(self.summary(cases).read_text())
            self.assertFalse(summary["passed"])
            self.assertEqual(summary["reason"], "no case ran")
        self.assertEqual(site.kvbench_cases(self.scratch / "missing.tsv"), [])

    def test_a_line_that_is_not_a_case_is_refused(self) -> None:
        for cases in ("etcd\tpass\t1\tx\n", "etcd\tbroken\t1\tx\trequired\n"):
            with self.assertRaises(site.SiteError):
                self.summary(cases)

    def test_the_index_lists_the_runs_newest_first(self) -> None:
        site.add_kvbench(self.site, self.summary())
        site.add_kvbench(self.site, self.summary(stamp="20261212T040000Z", run_id=2))
        index = json.loads((self.site / "data/kvbench/index.json").read_text())
        self.assertEqual(index["schema"], 1)
        self.assertEqual(
            [run["stamp"] for run in index["runs"]],
            ["20261212T040000Z", "20261211T040000Z"],
        )
        run = index["runs"][1]
        self.assertEqual(run["source_run_id"], META["source_run_id"])
        self.assertEqual(run["branch"], META["branch"])
        self.assertTrue(run["passed"])
        self.assertEqual(
            run["cases"][2],
            {
                "name": "ct-perftest-vram",
                "status": "fail",
                "required": False,
                "seconds": 4.0,
            },
        )
        # The nights are left alone.
        nights = json.loads((self.site / "data/nightly/index.json").read_text())
        self.assertEqual(len(nights["runs"]), 1)

    def test_a_summary_without_cases_is_not_added(self) -> None:
        path = self.scratch / "bad.json"
        path.write_text(json.dumps({"stamp": META["stamp"]}), encoding="utf-8")
        with self.assertRaises(site.SiteError):
            site.add_kvbench(self.site, path)
        self.assertFalse((self.site / "data" / "kvbench").exists())

    def test_the_page_lists_the_runs_after_the_nights(self) -> None:
        site.render(self.site)
        plain = (self.site / "index.html").read_text(encoding="utf-8")
        site.add_kvbench(self.site, self.summary(branch="<b>@@RUNS@@"))
        site.render(self.site)
        page = (self.site / "index.html").read_text(encoding="utf-8")
        self.assertNotEqual(page, plain)
        self.assertNotIn("@@KVBENCH@@", page)
        self.assertIn("<h2>KVBench</h2>", page)
        self.assertLess(page.index('<table id="runs">'), page.index("<h2>KVBench</h2>"))
        self.assertIn('href="data/kvbench/20261211T040000Z/summary.json"', page)
        self.assertIn("<b>&lt;b&gt;@@RUNS@@</b>", page)
        self.assertIn("ct-perftest-vram: fail (allowed)", page)
        self.assertIn("<td>passed</td>", page)

    def test_the_commands_run_isolated(self) -> None:
        tsv = self.scratch / "cases.tsv"
        tsv.write_text(CASES, encoding="utf-8")
        out = self.scratch / "kvbench-summary.json"
        command = [sys.executable, "-I", "-B", str(SCRIPT), "kvbench-summary"]
        command += ["--cases", str(tsv), "--out", str(out)]
        for key, value in META.items():
            command += ["--" + key.replace("_", "-"), str(value)]
        done = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual(
            (done.returncode, done.stdout, done.stderr), (0, "passed\n", "")
        )
        self.assertEqual(json.loads(out.read_text())["cases"][1]["name"], "unit")
        done = subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT), "add-kvbench"]
            + ["--site", str(self.site), "--summary", str(out)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(done.stdout, "data/kvbench/20261211T040000Z/summary.json\n")


if __name__ == "__main__":
    unittest.main()
