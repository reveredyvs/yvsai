"""Writing a file too large to fit in one reply."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from yvsai.tools.builtin import WriteFile, state


class Slices(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.w = WriteFile()

    def test_three_slices_make_one_file(self):
        """No read between them."""
        f = self.dir / "script.py"
        self.w.run(path=str(f), content="one\n")
        self.w.run(path=str(f), content="two\n", append=True)
        self.w.run(path=str(f), content="three\n", append=True)
        self.assertEqual(f.read_text(), "one\ntwo\nthree\n")

    def test_appending_to_nothing_creates_it(self):
        f = self.dir / "new.txt"
        out = self.w.run(path=str(f), content="hello\n", append=True)
        self.assertEqual(f.read_text(), "hello\n")
        self.assertNotIn("error", out.lower())

    def test_the_default_still_replaces_the_file(self):
        """Append is opt-in. write_file has always meant the whole file, and a
        model that forgets the flag must not silently double a file."""
        f = self.dir / "x.txt"
        self.w.run(path=str(f), content="first\n")
        self.w.run(path=str(f), content="second\n")
        self.assertEqual(f.read_text(), "second\n")

    def test_the_result_says_which_it_did(self):
        f = self.dir / "y.txt"
        self.w.run(path=str(f), content="a\n")
        out = self.w.run(path=str(f), content="b\n", append=True)
        self.assertIn("ppend", out)

    def test_an_unread_file_is_still_protected(self):
        """The control."""
        f = self.dir / "theirs.txt"
        f.write_text("written by someone else\n")
        out = self.w.run(path=str(f), content="mine\n")
        self.assertIn("error", out.lower())
        self.assertEqual(f.read_text(), "written by someone else\n")


if __name__ == "__main__":
    unittest.main()


class TheHarnessSaysHow(unittest.TestCase):
    """Stated in the prompt as well as in the description, because by the time
    the description is being read the model has already chosen to write the
    whole file in one call."""

    def test_slicing_is_in_the_harness(self):
        from yvsai.core.params import HARNESS

        self.assertIn("slices", HARNESS)
        self.assertIn("append=true", HARNESS)


class Durability(unittest.TestCase):
    """A write that is not crash-durable can lose the file on power loss."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tool = WriteFile()
        self.path = os.path.join(self.tmp.name, "a.txt")

    def test_the_temp_file_is_fsynced_before_rename(self):
        calls = []

        real_replace = os.replace
        real_fsync = os.fsync

        def fake_fsync(fd):
            calls.append("fsync")
            return real_fsync(fd)

        def fake_replace(src, dst):
            calls.append("replace")
            return real_replace(src, dst)

        os.fsync = fake_fsync
        os.replace = fake_replace
        try:
            self.tool.run(path=self.path, content="hello\n")
        finally:
            os.fsync = real_fsync
            os.replace = real_replace
        self.assertIn("fsync", calls)
        self.assertIn("replace", calls)
        self.assertLess(calls.index("fsync"), calls.index("replace"))

    def test_the_directory_is_fsynced_after_the_rename(self):
        # Durability needs a second fsync on the parent directory after
        # the rename, so the rename itself is durable.
        calls = []

        real_replace = os.replace
        real_fsync = os.fsync

        def fake_fsync(fd):
            calls.append("fsync")
            return real_fsync(fd)

        def fake_replace(src, dst):
            calls.append("replace")
            return real_replace(src, dst)

        os.fsync = fake_fsync
        os.replace = fake_replace
        try:
            self.tool.run(path=self.path, content="hello\n")
        finally:
            os.fsync = real_fsync
            os.replace = real_replace
        # At least two fsyncs: one before the rename (the temp) and one
        # after (the directory). The last fsync must follow the rename.
        self.assertGreaterEqual(calls.count("fsync"), 2)
        last_fsync = len(calls) - 1 - calls[::-1].index("fsync")
        last_replace = len(calls) - 1 - calls[::-1].index("replace")
        self.assertGreater(last_fsync, last_replace)


class Permissions(unittest.TestCase):
    """Overwriting a file must not reset its mode bits."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tool = WriteFile()
        self.path = os.path.join(self.tmp.name, "run.sh")
        with open(self.path, "w") as fh:
            fh.write("#!/bin/sh\necho hi\n")
        os.chmod(self.path, 0o755)
        # The model must have read the file for the write to be
        # allowed.
        from pathlib import Path as _P
        from yvsai.tools.builtin import state as _state

        _state.record(_P(self.path))

    def test_overwrite_preserves_the_executable_bit(self):
        self.tool.run(path=self.path, content="#!/bin/sh\necho bye\n")
        mode = os.stat(self.path).st_mode & 0o777
        self.assertEqual(mode, 0o755)

    def test_overwrite_preserves_other_mode_bits(self):
        os.chmod(self.path, 0o640)
        self.tool.run(path=self.path, content="data\n")
        mode = os.stat(self.path).st_mode & 0o777
        self.assertEqual(mode, 0o640)


class Staleness(unittest.TestCase):
    """A file that changed on disk since the model read it must refuse to be
    overwritten."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tool = WriteFile()
        self.path = os.path.join(self.tmp.name, "a.txt")
        with open(self.path, "w") as fh:
            fh.write("original\n")

    def test_a_file_changed_since_read_is_refused(self):
        # Simulate: model read the file, then a user/linter changed it.
        state.record(Path(self.path))
        time.sleep(0.01)  # ensure mtime differs
        with open(self.path, "a") as fh:
            fh.write("user edit\n")
        out = self.tool.run(path=self.path, content="clobber\n")
        self.assertIn("changed on disk", out)
        # The user's edit survives.
        with open(self.path) as fh:
            self.assertIn("user edit", fh.read())

    def test_an_unchanged_file_is_writable(self):
        state.record(Path(self.path))
        out = self.tool.run(path=self.path, content="new\n")
        self.assertNotIn("changed on disk", out)
        with open(self.path) as fh:
            self.assertEqual(fh.read(), "new\n")
