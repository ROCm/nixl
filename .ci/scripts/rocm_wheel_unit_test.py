#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Run the nixl C++ unit tests shipped in the nixl-tests artifact.

Each test binary is run as a subprocess with a timeout.  Results are written as
JSON using the same Reporter format as rocm_wheel_smoke_test.py so the existing
rocm-wheels results pipeline picks them up without changes.

With --logs-dir, everything each binary prints is kept there as <check>.log,
whether it passes, fails or is stopped at the timeout.

    rocm_wheel_unit_test.py --tests-dir DIR [--json-out FILE] [--timeout S]
                            [--logs-dir DIR]
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Optional


class Reporter:
    """Identical contract to the one in rocm_wheel_smoke_test.py."""

    def __init__(
        self,
        script: str = "",
        expect_rocm: str = "",
        json_out: Optional[str] = None,
    ) -> None:
        self.failed = False
        self.json_out = json_out
        self.begun = self.mark = time.monotonic()
        self.pending: Optional[dict[str, Any]] = None
        self.record: dict[str, Any] = {
            "script": script,
            "expect_rocm": expect_rocm,
            "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "duration_s": 0.0,
            "checks": [],
        }
        if json_out:
            try:
                self._write()
            except OSError as exc:
                sys.exit(f"cannot write --json-out {json_out}: {exc}")

    def _write(self) -> None:
        if not self.json_out:
            return
        self.record["duration_s"] = round(time.monotonic() - self.begun, 6)
        scratch = f"{self.json_out}.tmp"
        with open(scratch, "w", encoding="utf-8") as fh:
            json.dump(self.record, fh, indent=1)
            fh.write("\n")
        os.replace(scratch, self.json_out)

    def _save(self) -> None:
        try:
            self._write()
        except OSError as exc:
            sys.stderr.write(f"cannot write --json-out {self.json_out}: {exc}\n")

    def line(self, status: str, name: str, detail: str) -> None:
        if status == "FAIL":
            self.failed = True
        print(f"{status} {name}: {detail}", flush=True)
        now = time.monotonic()
        if self.pending is not None and self.pending["name"] == name:
            self.record["checks"].remove(self.pending)
            self.pending = None
        self.record["checks"].append(
            {
                "name": name,
                "status": status,
                "detail": str(detail),
                "duration_s": round(now - self.mark, 6),
                "bytes": None,
                "path": None,
            }
        )
        self.mark = now
        self._save()

    def run(self, name: str, check: Callable[[], str]) -> bool:
        self.pending = {
            "name": name,
            "status": "FAIL",
            "detail": "started but did not finish",
            "duration_s": 0.0,
            "bytes": None,
            "path": None,
        }
        self.record["checks"].append(self.pending)
        self._save()
        try:
            detail = check()
            self.line("PASS", name, detail)
            return True
        except CheckFailed as exc:
            self.line("FAIL", name, str(exc))
            return False
        except Exception as exc:  # noqa: BLE001
            self.line("FAIL", name, f"unexpected error: {exc}")
            return False


class CheckFailed(Exception):
    pass


# How many failed gtest names a result line carries; the log has them all.
MAX_NAMED = 8

# A line of NIXL's log, "E1201 15:43:05.986837    1824 file.cpp:244] ...".
# Tests that pass print these too, so one is not what a passing binary said.
LOG_LINE = re.compile(r"[IWEF]\d{4} \d\d:\d\d:\d\d\.\d+ ")

# A binary writing to a file buffers its output, and what is in the buffer is
# lost when the binary is killed at the timeout. stdbuf, where there is one,
# makes it write line by line.
LINE_BUFFERED = ["stdbuf", "-oL", "-eL"] if shutil.which("stdbuf") else []


def failed_tests(lines: list[str]) -> list[str]:
    """The tests a gtest binary reported as failed, in order, each once."""
    names: list[str] = []
    for line in lines:
        if not line.startswith("[  FAILED  ]"):
            continue
        # "[  FAILED  ] Suite.Name (12 ms)", "[  FAILED  ] Suite.Name, where ..."
        # and the summary's "[  FAILED  ] 2 tests, listed below:".
        name = line[len("[  FAILED  ]") :].split(",")[0].split("(")[0].strip()
        if "." in name and name not in names:
            names.append(name)
    return names


def running_test(lines: list[str]) -> str:
    """The gtest test that had started and not finished, or ''."""
    current = ""
    for line in lines:
        if line.startswith("[ RUN      ]"):
            current = line[len("[ RUN      ]") :].strip()
        elif line.startswith(("[       OK ]", "[  FAILED  ]", "[  SKIPPED ]")):
            current = ""
    return current


def describe_failure(lines: list[str]) -> str:
    """What to say about a binary that failed, from everything it printed."""
    names = failed_tests(lines)
    if names:
        more = len(names) - MAX_NAMED
        listed = ", ".join(names[:MAX_NAMED]) + (
            f" and {more} more" if more > 0 else ""
        )
        return f"{len(names)} failed: {listed}"
    return " | ".join(lines[-5:]) if lines else "(no output)"


def run_binary(
    path: str,
    args: Optional[list[str]] = None,
    env: Optional[dict[str, str]] = None,
    timeout: int = 120,
    log: Optional[str] = None,
) -> str:
    """Run a test binary and return a brief result string; raise CheckFailed on failure.

    Everything the binary prints goes to the file @a log as it is printed, so a
    binary that fails or is stopped at the timeout leaves all of it behind.
    """
    cmd = [path] + (args or [])
    merged_env = {**os.environ, **(env or {})}
    scratch = None
    if log is None:
        scratch = tempfile.NamedTemporaryFile(
            prefix="unit-", suffix=".log", delete=False
        )
        scratch.close()
        log = scratch.name
    try:
        timed_out = False
        code = 0
        with open(log, "wb") as out:
            out.write(f"$ {' '.join(cmd)}\n".encode())
            out.flush()
            try:
                code = subprocess.run(
                    LINE_BUFFERED + cmd,
                    env=merged_env,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    timeout=timeout,
                ).returncode
            except subprocess.TimeoutExpired:
                timed_out = True
            out.write(
                (
                    f"$ stopped at the {timeout}s timeout\n"
                    if timed_out
                    else f"$ exit {code}\n"
                ).encode()
            )
        with open(log, encoding="utf-8", errors="replace") as fh:
            lines = [line for line in fh.read().splitlines()[1:-1] if line.strip()]
    finally:
        if scratch is not None:
            os.unlink(scratch.name)
    if timed_out:
        test = running_test(lines)
        where = (
            f"in {test}"
            if test
            else (f"after: {lines[-1]}" if lines else "(no output)")
        )
        raise CheckFailed(f"timed out after {timeout}s {where}")
    if code != 0:
        raise CheckFailed(f"exit {code}: {describe_failure(lines)}")
    # A gtest binary ends with its skipped and disabled tests; report the count.
    passed = [line for line in lines if line.startswith("[  PASSED  ]")]
    said = [line for line in lines if not LOG_LINE.match(line)]
    return (passed or said or ["exit 0"])[-1]


# One guest test that depends on the network it runs in: it expects a connect
# to an unreachable address to time out or report no route, and QEMU's
# user-mode network answers differently.
GTEST_EXCLUDED = "MetadataExchangeTestFixture.SocketSendLocalAndInvalidateLocal"

# The CPU-only subset of upstream's .gitlab/test_cpp.sh, in its order, plus
# ucx_worker_test and the unit binary. Each entry is a check name and the
# command line, with the binary named relative to bin/.
BINARIES: list[tuple[str, list[str]]] = [
    ("desc_example", ["desc_example"]),
    ("agent_example", ["agent_example"]),
    ("nixl_example", ["nixl_example"]),
    ("ucx_backend_test", ["ucx_backend_test"]),
    ("nixl_posix_test", ["nixl_posix_test", "-n", "128", "-s", "1048576"]),
    ("nixl_posix_aio_test", ["nixl_posix_aio_test"]),
    ("nixl_posix_test_uring", ["nixl_posix_test", "-n", "128", "-s", "1048576", "-U"]),
    ("nixl_posix_uring_test", ["nixl_posix_uring_test"]),
    ("ucx_backend_multi", ["ucx_backend_multi"]),
    ("ucx_worker_test", ["ucx_worker_test"]),
    ("serdes_test", ["serdes_test"]),
    ("gtest", ["gtest", f"--gtest_filter=-{GTEST_EXCLUDED}"]),
    ("test_plugin", ["test_plugin"]),
    ("unit", ["unit"]),
]


def log_path(logs_dir: Optional[str], name: str) -> Optional[str]:
    return os.path.join(logs_dir, f"{name}.log") if logs_dir else None


def check_binary(
    tests_dir: str,
    command: list[str],
    timeout: int,
    log: Optional[str] = None,
) -> str:
    env = {"UCX_ROCM_COPY_SIGPOOL_MAX_ELEMS": "32768"}
    return run_binary(
        os.path.join(tests_dir, "bin", command[0]),
        args=command[1:],
        env=env,
        timeout=timeout,
        log=log,
    )


def check_nixl_test(
    tests_dir: str,
    timeout: int,
    port: int = 18515,
    logs_dir: Optional[str] = None,
) -> str:
    """nixl_test as a target and an initiator talking over loopback."""
    binary = os.path.join(tests_dir, "bin", "nixl_test")
    target_log = log_path(logs_dir, "nixl_test.target") or os.devnull
    with open(target_log, "wb") as out:
        target = subprocess.Popen(
            [binary, "target", "127.0.0.1", str(port)],
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    try:
        time.sleep(3)
        detail = run_binary(
            binary,
            args=["initiator", "127.0.0.1", str(port)],
            timeout=timeout,
            log=log_path(logs_dir, "nixl_test"),
        )
        try:
            code = target.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise CheckFailed(f"target still running after {timeout}s")
        if code != 0:
            raise CheckFailed(f"target exit {code}")
        return detail
    finally:
        if target.poll() is None:
            target.kill()


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--tests-dir",
        required=True,
        help="Directory produced by contrib/Dockerfile.tests (contains bin/ and lib/).",
    )
    p.add_argument(
        "--json-out",
        metavar="FILE",
        help="Write JSON results here (updated after each check).",
    )
    p.add_argument(
        "--timeout",
        type=int,
        default=600,
        help="Per-binary timeout in seconds (default: 600).",
    )
    p.add_argument(
        "--logs-dir",
        metavar="DIR",
        help="Keep everything each binary prints here, as <check>.log.",
    )
    return p.parse_args()


def main() -> int:
    args = parse_args()
    tests_dir = os.path.abspath(args.tests_dir)

    reporter = Reporter(
        script=os.path.basename(__file__),
        json_out=args.json_out,
    )

    logs_dir = os.path.abspath(args.logs_dir) if args.logs_dir else None
    if logs_dir:
        os.makedirs(logs_dir, exist_ok=True)

    checks: list[tuple[str, Callable[[], str]]] = [
        (
            name,
            functools.partial(
                check_binary,
                tests_dir,
                command,
                args.timeout,
                log_path(logs_dir, name),
            ),
        )
        for name, command in BINARIES
    ]
    checks.append(
        (
            "nixl_test",
            lambda: check_nixl_test(tests_dir, args.timeout, logs_dir=logs_dir),
        )
    )

    for name, fn in checks:
        reporter.run(name, fn)
    return 1 if reporter.failed else 0


if __name__ == "__main__":
    sys.exit(main())
