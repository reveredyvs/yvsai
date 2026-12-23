"""The shell gate reads a command in time that grows with its words."""

from __future__ import annotations

import subprocess
import sys
import unittest

SHAPES = (
    "'timeout' + ' --a' * 200 + ' x'",
    "'timeout' + ' --a' * 200 + ' rm -rf /'",
    "'nice' + ' --a' * 200 + ' docker run x'",
    "'git' + ' -C' * 200 + ' status'",
)

PROG = (
    "import time\n"
    "from yvsai.tools import permissions as P\n"
    "a = P.approvals\n"
    "a.check('true')\n"
    "for cmd in (" + ", ".join(SHAPES) + "):\n"
    "    t = time.perf_counter()\n"
    "    v = a.check(cmd)\n"
    "    print(round((time.perf_counter() - t) * 1000, 1), v.allowed)\n"
)


class ACommandShapedToStallTheGate(unittest.TestCase):
    def test_two_hundred_wrapper_options_are_read_at_once(self):
        try:
            out = subprocess.run(
                [sys.executable, "-c", PROG],
                capture_output=True,
                text=True,
                timeout=20,
            )
        except subprocess.TimeoutExpired:
            self.fail("the shell gate did not answer in 20 s")
        self.assertEqual(out.returncode, 0, out.stderr)
        rows = [line.split() for line in out.stdout.splitlines()]
        self.assertEqual(len(rows), len(SHAPES), out.stdout)
        for shape, (ms, _allowed) in zip(SHAPES, rows, strict=True):
            self.assertLess(float(ms), 100, shape)

    def test_what_the_wrappers_see_through_is_unchanged(self):
        """The control: a long option on a wrapper is still a wrapper's, so
        what runs behind it is still judged."""
        from yvsai.tools import permissions as P

        for cmd in (
            "timeout --signal=KILL 5 rm -rf /",
            "nice --adjustment=5 mkfs.ext4 /dev/sda1",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(P.check_hardline(cmd))


if __name__ == "__main__":
    unittest.main()
