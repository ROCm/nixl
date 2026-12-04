# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Tests for amd_bench_integration.py, on repositories made for each test."""

from __future__ import annotations

import contextlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import amd_bench_integration as integration  # noqa: E402

AUTHOR = ("-c", "user.name=Test", "-c", "user.email=test@invalid")


def call(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = integration.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class ApplyTest(unittest.TestCase):
    """A clone whose remote 'origin' has main, a base branch and two features."""

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.tmp = pathlib.Path(holder.name)
        self.origin = self.tmp / "origin"
        self.origin.mkdir()
        self.git(self.origin, "init", "--quiet", "--initial-branch=main")
        # Upstream, and the base that left it at its first commit.
        self.commit(self.origin, "shared.txt", "one\n", "upstream 1")
        self.git(self.origin, "branch", "base")
        self.commit(self.origin, "shared.txt", "one\ntwo\n", "upstream 2")
        # A feature started from the newer upstream.
        self.git(self.origin, "checkout", "--quiet", "-b", "feat/kv")
        self.commit(self.origin, "kv.txt", "kv 1\n", "kv 1")
        self.commit(self.origin, "kv.txt", "kv 1\nkv 2\n", "kv 2")
        # Another built on the first.
        self.git(self.origin, "checkout", "--quiet", "-b", "feat/bench")
        self.commit(self.origin, "bench.txt", "bench\n", "bench 1")
        self.git(self.origin, "checkout", "--quiet", "base")
        self.commit(self.origin, "base.txt", "base\n", "base 1")
        self.clone = self.tmp / "clone"
        self.git(self.tmp, "clone", "--quiet", str(self.origin), str(self.clone))
        self.git(self.clone, "checkout", "--quiet", "--detach", "origin/base")
        self.out = self.tmp / "dist" / "integration.json"

    def git(self, where: pathlib.Path, *args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(where), *AUTHOR, "-c", "commit.gpgsign=false", *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()

    def commit(self, where: pathlib.Path, name: str, text: str, subject: str) -> None:
        (where / name).write_text(text, encoding="utf-8")
        self.git(where, "add", name)
        self.git(where, "commit", "--quiet", "-m", subject)

    def apply(
        self, *branches: str, upstream: str = "origin/main"
    ) -> tuple[int, str, str]:
        return call(
            "apply",
            "--repo",
            str(self.clone),
            "--upstream",
            upstream,
            "--out",
            str(self.out),
            *branches,
        )

    def test_a_branchs_own_commits_are_applied_and_upstreams_are_not(self) -> None:
        base = self.git(self.clone, "rev-parse", "HEAD")
        code, out, err = self.apply("feat/kv")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("2 of 2 commit(s) applied", out)
        self.assertEqual((self.clone / "kv.txt").read_text(), "kv 1\nkv 2\n")
        self.assertEqual((self.clone / "base.txt").read_text(), "base\n")
        # The newer upstream the feature was started from did not come with it.
        self.assertEqual((self.clone / "shared.txt").read_text(), "one\n")
        result = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(result["schema"], 1)
        self.assertEqual(result["base_sha"], base)
        self.assertEqual(
            result["tree"], self.git(self.clone, "rev-parse", "HEAD^{tree}")
        )
        self.assertEqual(
            result["upstream_sha"], self.git(self.clone, "rev-parse", "origin/main")
        )
        self.assertEqual(
            result["features"],
            [
                {
                    "branch": "feat/kv",
                    "sha": self.git(self.clone, "rev-parse", "origin/feat/kv"),
                    "commits": 2,
                    "applied": 2,
                }
            ],
        )
        self.assertEqual(self.git(self.clone, "status", "--porcelain"), "")

    def test_a_branch_built_on_another_brings_its_commits(self) -> None:
        code, out, _ = self.apply("feat/bench")
        self.assertEqual(code, 0)
        self.assertIn("3 of 3 commit(s) applied", out)
        self.assertTrue((self.clone / "bench.txt").is_file())
        self.assertTrue((self.clone / "kv.txt").is_file())

    def test_commits_two_branches_share_are_applied_once(self) -> None:
        code, _, _ = self.apply("feat/kv", "feat/bench")
        self.assertEqual(code, 0)
        result = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(
            [(f["branch"], f["commits"], f["applied"]) for f in result["features"]],
            [("feat/kv", 2, 2), ("feat/bench", 3, 1)],
        )
        self.assertEqual(
            self.git(self.clone, "rev-list", "--count", "origin/base..HEAD"), "3"
        )

    def test_a_commit_that_does_not_apply_is_named(self) -> None:
        self.git(self.origin, "checkout", "--quiet", "-b", "feat/clash", "main")
        self.commit(self.origin, "base.txt", "another\n", "clash with the base")
        self.git(self.clone, "fetch", "--quiet", "origin")
        before = self.git(self.clone, "rev-parse", "HEAD")
        code, out, err = self.apply("feat/clash")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("of feat/clash ('clash with the base') does not apply", err)
        self.assertIn("base.txt", err)
        self.assertFalse(self.out.exists())
        # Left as it was found.
        self.assertEqual(self.git(self.clone, "rev-parse", "HEAD"), before)
        self.assertEqual(self.git(self.clone, "status", "--porcelain"), "")

    def test_what_cannot_be_used_is_refused(self) -> None:
        for branches, upstream, said in (
            (("feat/none",), "origin/main", "no refs/remotes/origin/feat/none"),
            (("feat/kv",), "origin/none", "upstream revision"),
            ((), "origin/main", "no branch to apply"),
            (("feat/kv", "feat/kv"), "origin/main", "named twice"),
            (("../feat",), "origin/main", "not usable"),
        ):
            with self.subTest(branches=branches, upstream=upstream):
                code, _, err = self.apply(*branches, upstream=upstream)
                self.assertEqual(code, 2)
                self.assertIn(said, err)
                self.assertFalse(self.out.exists())
        (self.clone / "base.txt").write_text("changed\n", encoding="utf-8")
        code, _, err = self.apply("feat/kv")
        self.assertEqual(code, 2)
        self.assertIn("not committed", err)


if __name__ == "__main__":
    unittest.main()
