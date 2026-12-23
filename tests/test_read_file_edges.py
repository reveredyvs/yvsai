"""read_file at the edges of a file, where "nothing" needs a reason."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools.builtin import ReadFile  # noqa: E402


class ReadingPastTheEnd(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="yvsai-readedge-"))
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.f = self.d / "x.txt"
        self.f.write_text("a\nb\nc\n")
        self.r = ReadFile()

    def test_it_says_the_offset_is_past_the_end(self):
        out = self.r.run(path=str(self.f), offset=99)
        self.assertIn("99", out)
        self.assertIn("3", out)
        self.assertIn("past", out.lower())

    def test_it_does_not_print_a_backwards_range(self):
        """`showing 99-98` is the arithmetic leaking out."""
        self.assertNotIn("99-98", self.r.run(path=str(self.f), offset=99))

    def test_the_last_line_still_reads_normally(self):
        """The boundary, and the control: offset == total is a real read, not
        an overrun."""
        out = self.r.run(path=str(self.f), offset=3)
        self.assertIn("c", out)
        self.assertNotIn("past", out.lower())

    def test_one_past_the_last_line_is_an_overrun(self):
        self.assertIn("past", self.r.run(path=str(self.f), offset=4).lower())

    def test_an_empty_file_says_it_is_empty(self):
        """Distinct from an overrun: there is nothing to come back for, so
        pointing at offset=1 would be advice that cannot work."""
        empty = self.d / "empty.txt"
        empty.write_text("")
        out = self.r.run(path=str(empty))
        self.assertIn("empty", out.lower())

    def test_an_ordinary_read_is_unchanged(self):
        out = self.r.run(path=str(self.f))
        self.assertIn("a", out)
        self.assertNotIn("past", out.lower())
        self.assertNotIn("empty", out.lower())


class TheCharCapTellsTheTruth(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="yvsai-readcap-"))
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.f = self.d / "wide.txt"
        # 200 chars a line, 600 lines: 40k chars is reached long before
        # the end, so the default limit is not what cuts it
        self.f.write_text("\n".join("x" * 200 for _ in range(600)) + "\n")
        self.r = ReadFile()

    def _rows(self, out):
        return [ln for ln in out.splitlines() if "\t" in ln]

    def _last(self, out):
        return int(self._rows(out)[-1].split("\t")[0])

    def test_the_cut_lands_on_a_whole_line(self):
        out = self.r.run(path=str(self.f), limit=600)
        self.assertNotIn("… truncated", out)
        for row in self._rows(out):
            _num, _tab, content = row.partition("\t")
            self.assertEqual(len(content), 200)

    def test_the_header_range_matches_what_arrived(self):
        out = self.r.run(path=str(self.f), limit=600)
        last = self._last(out)
        self.assertLess(last, 600)
        self.assertIn(f"showing 1-{last}", out)
        self.assertNotIn("showing 1-600", out)

    def test_the_footer_resumes_with_no_gap(self):
        out = self.r.run(path=str(self.f), limit=600)
        last = self._last(out)
        self.assertIn(f"offset={last + 1}", out)
        nxt = self.r.run(path=str(self.f), offset=last + 1, limit=1)
        self.assertIn(f"\n{last + 1}\t", "\n" + nxt)

    def test_a_read_that_fits_is_untouched(self):
        """The control: a file under the cap keeps its exact range and no
        truncation wording appears."""
        narrow = self.d / "narrow.txt"
        narrow.write_text("\n".join(f"line {i}" for i in range(50)) + "\n")
        out = self.r.run(path=str(narrow), limit=50)
        self.assertNotIn("… truncated", out)
        self.assertNotIn("more lines", out)
