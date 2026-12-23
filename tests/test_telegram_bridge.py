"""One poller of the bot at a time."""

from __future__ import annotations

import os
import tempfile
import unittest


class Lock(unittest.TestCase):
    """Flock is per open-file-description, so two PollLocks on the same path
    exclude each other even in one process."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev is not None
                else os.environ.pop("YVSAI_HOME", None)
            )
        )

    def test_one_poller_at_a_time(self):
        from yvsai.core.telegram.bridge import PollLock

        a, b = PollLock(), PollLock()
        self.assertTrue(a.acquire())
        self.assertFalse(b.acquire())  # someone already polls
        a.release()
        self.assertTrue(b.acquire())  # freed on release
        b.release()


if __name__ == "__main__":
    unittest.main()
