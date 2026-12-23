from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Store(unittest.TestCase):
    def setUp(self):
        from yvsai.core import session_files as sf

        self.sf = sf
        self.tmp = Path(tempfile.mkdtemp())
        self.store = self.tmp / "baselines"
        p = mock.patch.object(sf, "_dir", lambda: self.store)
        p.start()
        self.addCleanup(p.stop)
        sf._cache.clear()
        self.work = self.tmp / "work"
        self.work.mkdir()

    def write(self, name: str, text: str) -> Path:
        p = self.work / name
        p.write_text(text)
        return p


class TheFirstWriteIsKept(_Store):
    def test_first_write_kept_second_ignored(self):
        p = self.write("a.py", "one\ntwo\nthree\n")
        self.sf.remember(str(p))
        p.write_text("one\nTWO\nthree\n")
        self.sf.remember(str(p))
        p.write_text("ONE\nTWO\nthree\n")
        rows, n, adds, dels = self.sf.changes()
        self.assertEqual(n, 1)
        self.assertEqual((rows[0].adds, rows[0].dels), (2, 2))

    def test_a_child_is_named(self):
        p = self.write("b.py", "x\n")
        with mock.patch.object(self.sf, "_who", lambda: "agent scribe"):
            self.sf.remember(str(p))
        p.write_text("y\n")
        self.assertEqual(self.sf.changes()[0][0].by, "agent scribe")

    def test_remember_never_raises(self):
        with mock.patch.object(self.sf, "_dir", lambda: 1 / 0):
            self.sf.remember("/nope")  # no exception


class TheCounts(_Store):
    def test_edit_three_lines(self):
        p = self.write("c.py", "a\nb\nc\nd\n")
        self.sf.remember(str(p))
        p.write_text("A\nB\nC\nd\n")
        r = self.sf.changes()[0][0]
        self.assertEqual((r.adds, r.dels, r.state), (3, 3, ""))

    def test_a_new_file(self):
        p = self.work / "new.py"
        self.sf.remember(str(p))
        p.write_text("1\n2\n")
        r = self.sf.changes()[0][0]
        self.assertEqual((r.adds, r.dels, r.state), (2, 0, "new"))

    def test_a_deleted_file(self):
        p = self.write("gone.py", "1\n")
        self.sf.remember(str(p))
        p.unlink()
        r = self.sf.changes()[0][0]
        self.assertEqual(r.state, "deleted")

    def test_too_large_has_no_counts(self):
        p = self.write("big.txt", "x\n")
        with mock.patch.object(self.sf, "MAX_BLOB", 1):
            self.sf.remember(str(p))
            p.write_text("y\n")
            r = self.sf.changes()[0][0]
        self.assertEqual(r.state, "large")
        self.assertIsNone(r.adds)

    def test_binary_has_no_counts(self):
        p = self.work / "b.bin"
        p.write_bytes(b"\x00\x01")
        self.sf.remember(str(p))
        p.write_bytes(b"\x00\x02")
        r = self.sf.changes()[0][0]
        self.assertEqual(r.state, "binary")
        self.assertIsNone(r.adds)

    def test_unchanged_since_is_cached(self):
        p = self.write("d.py", "a\n")
        self.sf.remember(str(p))
        p.write_text("b\n")
        self.sf.changes()
        with mock.patch.object(self.sf, "_count", side_effect=AssertionError):
            self.sf.changes()  # cached: no recount

    def test_totals_and_newest_first(self):
        a = self.write("a.py", "1\n")
        self.sf.remember(str(a))
        b = self.write("b.py", "1\n")
        os.utime(b, None)
        self.sf.remember(str(b))
        a.write_text("1\n2\n")
        b.write_text("2\n")
        rows, n, adds, dels = self.sf.changes()
        self.assertEqual(n, 2)
        self.assertEqual((adds, dels), (2, 1))
        self.assertEqual(Path(rows[0].path).name, "b.py")

    def test_limit_keeps_totals(self):
        for i in range(5):
            p = self.write(f"f{i}.py", "a\n")
            self.sf.remember(str(p))
            p.write_text("b\n")
        rows, n, _, _ = self.sf.changes(limit=2)
        self.assertEqual((len(rows), n), (2, 5))


class TheDiff(_Store):
    def test_a_unified_diff_against_the_start(self):
        p = self.write("e.py", "a\nb\n")
        self.sf.remember(str(p))
        p.write_text("a\nB\n")
        lines = self.sf.diff_lines(str(p))
        self.assertIn("-b", lines)
        self.assertIn("+B", lines)

    def test_a_path_nobody_wrote_says_so(self):
        self.assertEqual(
            self.sf.diff_lines(str(self.work / "nope")),
            ["(this conversation has not written it)"],
        )

    def test_controls_are_shown_not_sent(self):
        p = self.write("f.py", "x\n")
        self.sf.remember(str(p))
        p.write_text("\x1b]0;owned\x07\n")
        self.assertFalse(
            any("\x1b" in ln for ln in self.sf.diff_lines(str(p)))
        )


class TheWriteDoorRemembers(unittest.TestCase):
    def test_registry_calls_remember_for_each_target(self):
        src = (
            Path(__file__).resolve().parents[1] / "src/yvsai/tools/registry.py"
        ).read_text()
        self.assertIn("session_files", src)
        self.assertIn(".remember(dest)", src)


if __name__ == "__main__":
    unittest.main()
