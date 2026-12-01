# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Tests of rocm_wheel_unit_test.py: what it keeps and says about a binary.

python3 -m unittest discover -s .ci/scripts/tests -v
"""

from __future__ import annotations

import os
import pathlib
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import rocm_wheel_unit_test as unit  # noqa: E402

GTEST_FAILING = """\
[==========] Running 3 tests from 2 test suites.
[ RUN      ] alpha.Passes
[       OK ] alpha.Passes (0 ms)
[ RUN      ] alpha.Breaks
../test/alpha.cpp:12: Failure
Expected equality of these values:
[  FAILED  ] alpha.Breaks (3 ms)
[ RUN      ] beta/0.Breaks
[  FAILED  ] beta/0.Breaks, where GetParam() = 4 (1 ms)
[==========] 3 tests from 2 test suites ran. (4 ms total)
[  PASSED  ] 1 test.
[  FAILED  ] 2 tests, listed below:
[  FAILED  ] alpha.Breaks
[  FAILED  ] beta/0.Breaks, where GetParam() = 4

 2 FAILED TESTS
"""


class Binaries(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)

    def binary(self, name: str, script: str) -> str:
        path = self.dir / name
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return str(path)

    def printing(self, name: str, text: str, code: int = 0) -> str:
        (self.dir / f"{name}.txt").write_text(text)
        return self.binary(name, f'cat "$0.txt"\nexit {code}\n')

    def log(self, name: str) -> str:
        return str(self.dir / f"{name}.log")

    def test_pass_reports_the_last_line_and_keeps_the_output(self) -> None:
        path = self.binary("ok", "echo first\necho to-stderr >&2\necho Test done\n")
        self.assertEqual(unit.run_binary(path, log=self.log("ok")), "Test done")
        kept = pathlib.Path(self.log("ok")).read_text().splitlines()
        self.assertEqual(kept[0], f"$ {path}")
        self.assertEqual(kept[1:-1], ["first", "to-stderr", "Test done"])
        self.assertEqual(kept[-1], "$ exit 0")

    def test_pass_of_a_gtest_binary_reports_the_count(self) -> None:
        text = "[  PASSED  ] 207 tests.\n[  SKIPPED ] 44 tests, listed below:\n"
        path = self.printing("gt", text)
        self.assertEqual(unit.run_binary(path), "[  PASSED  ] 207 tests.")

    def test_pass_does_not_report_a_log_line(self) -> None:
        log = "E1201 15:43:05.986837    1824 posix_backend.cpp:244] Error preparing"
        path = self.printing("ok", f"checked\n{log}\n")
        self.assertEqual(unit.run_binary(path, log=self.log("ok")), "checked")
        self.assertIn(log, pathlib.Path(self.log("ok")).read_text())
        self.assertEqual(unit.run_binary(self.printing("ok", f"{log}\n")), "exit 0")

    def test_buffered_output_survives_the_timeout(self) -> None:
        if not unit.LINE_BUFFERED:
            self.skipTest("no stdbuf here")
        # puts() goes through C stdio, which buffers when it writes to a file,
        # and the sleep keeps the process from flushing before it is killed.
        script = "exec python3 -c 'import ctypes, time\n" + (
            'libc = ctypes.CDLL(None); libc.puts(b"reached the peer"); time.sleep(30)\''
            "\n"
        )
        with self.assertRaises(unit.CheckFailed) as caught:
            unit.run_binary(self.binary("hang", script), timeout=2, log=self.log("h"))
        self.assertEqual(
            str(caught.exception), "timed out after 2s after: reached the peer"
        )

    def test_silent_pass(self) -> None:
        self.assertEqual(unit.run_binary(self.binary("quiet", "exit 0\n")), "exit 0")

    def test_gtest_failure_names_the_tests_not_the_last_lines(self) -> None:
        path = self.printing("gt", GTEST_FAILING + "E1130 noise after the summary\n", 1)
        with self.assertRaises(unit.CheckFailed) as caught:
            unit.run_binary(path, log=self.log("gt"))
        self.assertEqual(
            str(caught.exception), "exit 1: 2 failed: alpha.Breaks, beta/0.Breaks"
        )
        kept = pathlib.Path(self.log("gt")).read_text()
        self.assertIn("../test/alpha.cpp:12: Failure", kept)
        self.assertTrue(kept.endswith("$ exit 1\n"))

    def test_many_gtest_failures_are_counted_and_cut(self) -> None:
        names = [f"suite.Test{i}" for i in range(unit.MAX_NAMED + 3)]
        text = "".join(f"[  FAILED  ] {name} (1 ms)\n" for name in names)
        with self.assertRaises(unit.CheckFailed) as caught:
            unit.run_binary(self.printing("gt", text, 1))
        said = str(caught.exception)
        self.assertTrue(said.startswith(f"exit 1: {len(names)} failed: suite.Test0, "))
        self.assertTrue(said.endswith(" and 3 more"))
        self.assertNotIn(names[unit.MAX_NAMED], said)

    def test_other_failure_reports_the_last_lines(self) -> None:
        script = "for i in 1 2 3 4 5 6 7; do echo line $i; done\nexit 3\n"
        with self.assertRaises(unit.CheckFailed) as caught:
            unit.run_binary(self.binary("bad", script))
        self.assertEqual(
            str(caught.exception),
            "exit 3: line 3 | line 4 | line 5 | line 6 | line 7",
        )

    def test_failure_without_output(self) -> None:
        with self.assertRaises(unit.CheckFailed) as caught:
            unit.run_binary(self.binary("bad", "exit 2\n"))
        self.assertEqual(str(caught.exception), "exit 2: (no output)")

    def test_timeout_keeps_the_output_and_names_the_running_test(self) -> None:
        script = (
            'echo "[ RUN      ] alpha.Passes"\n'
            'echo "[       OK ] alpha.Passes (0 ms)"\n'
            'echo "[ RUN      ] alpha.Hangs"\n'
            "echo waiting for the peer >&2\n"
            "exec sleep 30\n"
        )
        with self.assertRaises(unit.CheckFailed) as caught:
            unit.run_binary(self.binary("hang", script), timeout=1, log=self.log("h"))
        self.assertEqual(str(caught.exception), "timed out after 1s in alpha.Hangs")
        kept = pathlib.Path(self.log("h")).read_text().splitlines()
        self.assertIn("waiting for the peer", kept)
        self.assertEqual(kept[-1], "$ stopped at the 1s timeout")

    def test_timeout_outside_gtest_reports_the_last_line(self) -> None:
        script = "echo connecting\nexec sleep 30\n"
        with self.assertRaises(unit.CheckFailed) as caught:
            unit.run_binary(self.binary("hang", script), timeout=1)
        self.assertEqual(str(caught.exception), "timed out after 1s after: connecting")

    def test_timeout_without_output(self) -> None:
        with self.assertRaises(unit.CheckFailed) as caught:
            unit.run_binary(self.binary("hang", "exec sleep 30\n"), timeout=1)
        self.assertEqual(str(caught.exception), "timed out after 1s (no output)")

    def test_no_log_leaves_nothing_behind(self) -> None:
        before = set(os.listdir(tempfile.gettempdir()))
        unit.run_binary(self.binary("ok", "echo done\n"))
        left = set(os.listdir(tempfile.gettempdir())) - before
        self.assertFalse([name for name in left if name.startswith("unit-")])


class NixlTest(unittest.TestCase):
    def test_target_and_initiator_are_both_logged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "bin").mkdir()
            binary = root / "bin" / "nixl_test"
            binary.write_text('#!/bin/sh\necho "$1 says hello"\n')
            binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
            logs = root / "logs"
            logs.mkdir()
            sleep, unit.time.sleep = unit.time.sleep, lambda _: None
            try:
                detail = unit.check_nixl_test(str(root), 10, logs_dir=str(logs))
            finally:
                unit.time.sleep = sleep
            self.assertEqual(detail, "initiator says hello")
            self.assertEqual(
                (logs / "nixl_test.target.log").read_text(), "target says hello\n"
            )
            self.assertIn("initiator says hello", (logs / "nixl_test.log").read_text())


class Parsing(unittest.TestCase):
    def test_failed_tests(self) -> None:
        self.assertEqual(
            unit.failed_tests(GTEST_FAILING.splitlines()),
            ["alpha.Breaks", "beta/0.Breaks"],
        )

    def test_running_test_is_empty_once_every_test_has_ended(self) -> None:
        self.assertEqual(unit.running_test(GTEST_FAILING.splitlines()), "")


if __name__ == "__main__":
    unittest.main()
