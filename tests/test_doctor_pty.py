from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.pty_screen import Driver  # noqa: E402


def _dead_pid() -> int:
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


class AStartAfterACrash(unittest.TestCase):
    def boot(self, crashed: bool) -> list[str]:
        d = Driver(cols=100, rows=40, env={"YVSAI_NO_DOCTOR": None})
        home = Path(d.home)
        # Something the doctor fails on: an mcp.json that does not
        # parse.
        (home / "mcp.json").write_text("{nope")
        if crashed:
            run = home / "doctor" / "running"
            run.mkdir(parents=True)
            pid = _dead_pid()
            (run / f"{pid}.json").write_text(
                json.dumps({"pid": pid, "start": "1"})
            )
        with d:
            d._pump(1.5)
            return d.snap()

    def test_the_findings_are_under_the_banner(self):
        rows = self.boot(crashed=True)
        hit = [i for i, r in enumerate(rows) if "⚠ Doctor" in r]
        self.assertTrue(hit, "\n".join(rows))
        line = rows[hit[0]]
        self.assertIn("mcp.json", line)
        self.assertIn("/mcp edit", line)
        # Below the box, never above it.
        wordmark = next(i for i, r in enumerate(rows) if "yvsai" in r)
        self.assertGreater(hit[0], wordmark)

    def test_a_clean_start_says_nothing(self):
        rows = self.boot(crashed=False)
        self.assertFalse(any("⚠ Doctor" in r for r in rows), "\n".join(rows))


if __name__ == "__main__":
    unittest.main()
