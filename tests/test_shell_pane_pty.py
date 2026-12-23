"""The shell pane through the real binary, under a pty, read off pyte."""

from __future__ import annotations

import os
import re
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pty_screen import HAVE_PYTE, Driver  # noqa: E402

PS1 = "pane$ "


def _rule(rows):
    return next(
        (i for i, r in enumerate(rows) if r.startswith("◤━ shell")), -1
    )


@unittest.skipUnless(HAVE_PYTE, "pyte is the dev pin the driver reads with")
class AShellInTheRealProgram(unittest.TestCase):
    def test_open_type_interrupt_leave_and_quit(self):
        env = {"SHELL": "/bin/sh", "PS1": PS1, "ENV": None}
        with Driver(cols=100, rows=30, env=env) as d:
            f = d.run(
                [
                    ("open", b"/shell\r", 15.0, PS1.strip()),
                    ("typed", b"echo PANE-$((6*7))\r", 8.0, "PANE-42"),
                    ("pid", b"echo SH=$$\r", 8.0, "SH="),
                    ("sleep", b"sleep 30\r", 1.0),
                    ("int", b"\x03", 1.0),
                    ("after", b"echo after-$((1+1))\r", 8.0, "after-2"),
                    # The mockup's own use is a build
                    # printing without end: the key that
                    # leaves must still be seen.
                    ("flood", b"yes\r", 1.0),
                    ("away", b"\x00", 1.5),
                    ("again", b"\x00", 1.0),
                    ("stopped", b"\x03", 1.0),
                    ("calm", b"clear; echo calm-$((2+1))\r", 8.0, "calm-3"),
                    ("back", b"\x00", 1.5),
                ]
            )
            rows = f["typed"]
            rule = _rule(rows)
            self.assertGreater(rule, 0, "\n".join(rows))
            self.assertIn("focused · ^` back to the conversation", rows[rule])
            # In the pane, and nowhere above it.
            here = [i for i, r in enumerate(rows) if "PANE-42" in r]
            self.assertTrue(here and all(i > rule for i in here), rows)
            # The footer is the shell's.
            self.assertIn("^` back to the conversation", rows[-1])
            # Ctrl-C stopped the job, not the program.
            self.assertGreater(_rule(f["after"]), 0, "\n".join(f["after"]))
            pid = int(
                re.search(
                    r"SH=(\d+)", "\n".join(f["pid"][_rule(f["pid"]) :])
                ).group(1)
            )
            os.kill(pid, 0)  # the control: the shell is alive
            away = f["away"]
            self.assertIn(
                "^` to the shell", away[_rule(away)], "\n".join(away)
            )
            self.assertNotIn("back to the conversation", away[-1])
            self.assertGreater(_rule(f["calm"]), 0, "\n".join(f["calm"]))
            # Back with the conversation: the rule offers the key.
            back = f["back"]
            self.assertIn("^` to the shell", back[_rule(back)])
            # Ctrl-D in an empty composer quits, and the shell goes
            # too.
            os.write(d.fd, b"\x04")
            d._pump(5.0)
            end = time.monotonic() + 5.0
            while time.monotonic() < end:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                self.fail("the shell outlived the program")


if __name__ == "__main__":
    unittest.main()
