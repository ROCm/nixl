#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""The source tree of the bench's integration build.

'apply' is run by the integration job of .github/workflows/amd-nightly-bench.yml
in a clone that has the base commit checked out: the commit the night's wheels
were built from. For each branch it is given, it applies the commits the
branch has on top of upstream to that checkout, in order, so that a change
that is not on the wheels branch yet can be benched together with it. Nothing
is pushed: the commits exist in the job's workspace only.

The branch's own commits are applied, not the branch merged: a branch that
was started from a newer upstream than the base would bring upstream's
changes with it, and those are not what is being benched.

    amd_bench_integration.py apply --repo DIR --upstream REV [--remote NAME]
        --out FILE BRANCH...

REV is upstream's main as the clone has it, which must be current: a commit
of upstream that it lacks would be taken for one of the branch's own. BRANCH
is looked up as refs/remotes/<remote>/BRANCH.
FILE says what was built: the base, the tree, and each branch with its commit
and how many of its commits were applied. Exits 1 when a commit does not
apply, naming it and the files in conflict, and 2 on anything else.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys
from typing import Any, Sequence

SCHEMA = 1
BRANCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
# The commits are never pushed; an author has to be named to make them.
IDENTITY = (
    "-c",
    "user.name=AMD bench integration",
    "-c",
    "user.email=amd-bench-integration@invalid",
    "-c",
    "commit.gpgsign=false",
)


class IntegrationError(Exception):
    """What was asked for cannot be done; nothing of it is a conflict."""


class Conflict(Exception):
    """A commit of a branch does not apply to the base."""


def clean(text: str) -> str:
    """text on one line, starting no workflow command."""
    return " ".join(text.split()).replace("::", ": :")


def git(repo: pathlib.Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if check and done.returncode != 0:
        raise IntegrationError(
            f"git {' '.join(args[:2])} failed: {clean(done.stderr) or done.returncode}"
        )
    return done.stdout.strip()


def succeeds(repo: pathlib.Path, *args: str) -> bool:
    return (
        subprocess.run(
            ["git", "-C", str(repo), *args],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        == 0
    )


def resolve(repo: pathlib.Path, remote: str, name: str) -> str:
    if not BRANCH_RE.fullmatch(name) or ".." in name:
        raise IntegrationError("a branch name is not usable")
    ref = f"refs/remotes/{remote}/{name}"
    if not succeeds(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"):
        raise IntegrationError(f"the clone has no {ref}")
    return git(repo, "rev-parse", f"{ref}^{{commit}}")


def apply_branch(
    repo: pathlib.Path, upstream: str, name: str, sha: str, done: set[str]
) -> dict[str, Any]:
    """Applies the commits NAME has on top of upstream to the checkout.

    done holds the commits already applied, which a branch built on another
    one of the list shares with it.
    """
    fork = git(repo, "merge-base", upstream, sha)
    commits = git(repo, "rev-list", "--reverse", "--no-merges", f"{fork}..{sha}")
    wanted = commits.split()
    applied = 0
    for commit in wanted:
        if commit in done or succeeds(
            repo, "merge-base", "--is-ancestor", commit, "HEAD"
        ):
            continue
        before = git(repo, "rev-parse", "HEAD")
        picked = subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                *IDENTITY,
                "cherry-pick",
                "--empty=drop",
                commit,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        if picked.returncode != 0:
            files = git(repo, "diff", "--name-only", "--diff-filter=U", check=False)
            subject = git(repo, "log", "-1", "--format=%s", commit)
            git(repo, "cherry-pick", "--abort", check=False)
            raise Conflict(
                f"commit {commit[:12]} of {name} ('{clean(subject)}') does not "
                f"apply to the base; in conflict: "
                f"{', '.join(files.split()) or clean(picked.stdout)[-300:]}"
            )
        done.add(commit)
        if git(repo, "rev-parse", "HEAD") != before:
            applied += 1
    return {"branch": name, "sha": sha, "commits": len(wanted), "applied": applied}


def cmd_apply(args: argparse.Namespace) -> int:
    repo = args.repo
    if not succeeds(repo, "rev-parse", "--git-dir"):
        raise IntegrationError(f"{repo} is not a git checkout")
    if git(repo, "status", "--porcelain", "--untracked-files=no"):
        raise IntegrationError(f"{repo} has changes that are not committed")
    if not args.branch:
        raise IntegrationError("no branch to apply")
    if len(set(args.branch)) != len(args.branch):
        raise IntegrationError("a branch is named twice")
    base = git(repo, "rev-parse", "HEAD")
    if not succeeds(
        repo, "rev-parse", "--verify", "--quiet", f"{args.upstream}^{{commit}}"
    ):
        raise IntegrationError("the clone does not have the upstream revision")
    upstream = git(repo, "rev-parse", f"{args.upstream}^{{commit}}")
    branches = [(name, resolve(repo, args.remote, name)) for name in args.branch]
    done: set[str] = set()
    features = [apply_branch(repo, upstream, name, sha, done) for name, sha in branches]
    tree = git(repo, "rev-parse", "HEAD^{tree}")
    result = {
        "schema": SCHEMA,
        "base_sha": base,
        "upstream_sha": upstream,
        "tree": tree,
        "features": features,
    }
    try:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    except OSError as exc:
        raise IntegrationError(f"cannot write {args.out}: {exc}") from exc
    for feature in features:
        print(
            f"{feature['branch']} at {feature['sha'][:12]}: {feature['applied']} of "
            f"{feature['commits']} commit(s) applied"
        )
    print(f"base {base[:12]}, tree {tree[:12]}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    apply = commands.add_parser("apply", help="apply the branches' commits")
    apply.add_argument("--repo", type=pathlib.Path, required=True)
    apply.add_argument("--remote", default="origin")
    apply.add_argument("--upstream", required=True)
    apply.add_argument("--out", type=pathlib.Path, required=True)
    apply.add_argument("branch", nargs="*")
    apply.set_defaults(run=cmd_apply)
    args = parser.parse_args(argv)
    try:
        return int(args.run(args))
    except Conflict as exc:
        sys.stderr.write(f"amd_bench_integration.py: {exc}\n")
        return 1
    except IntegrationError as exc:
        sys.stderr.write(f"amd_bench_integration.py: {exc}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
