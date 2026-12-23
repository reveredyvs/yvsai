from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import sandbox_home
from yvsai.store import memory_pages as MP
from yvsai.store.memory_pages import Memory
from yvsai.tools.pages_tools import PageList, PageRead

T1 = "2026-12-01T09:00:00+00:00"
T2 = "2026-12-03T14:30:00+00:00"
T3 = "2026-12-07T18:45:00+00:00"


class _Dated(unittest.TestCase):
    ZONE = "UTC"

    def setUp(self):
        self.addCleanup(_zone(self.ZONE))
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-mdate-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        sandbox_home(self, self.home)
        self.mem = Memory(
            global_dir=self.home / "g",
            project_dir=self.home / "p",
            index_path=self.home / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)
        real = MP._now
        self.addCleanup(setattr, MP, "_now", real)

    def save(self, when: str, body: str):
        MP._now = lambda: when
        self.mem.write("project", "durable", body, name="uv")
        return self.mem.read("uv").meta


def _zone(name: str):
    """Run under a local zone: the stamps are UTC on disk, the session clock
    the model reads against is local."""
    import time

    env = mock.patch.dict("os.environ", {"TZ": name})
    env.start()
    time.tzset()

    def undo():
        env.stop()
        time.tzset()

    return undo


class APageCarriesItsDates(_Dated):
    def test_a_new_page_is_stamped_once(self):
        meta = self.save(T1, "uv not pip")
        self.assertEqual(meta["created"], T1)
        self.assertEqual(meta["updated"], T1)
        self.assertNotIn("previous_update", meta)

    def test_an_update_keeps_the_first_stamp_and_adds_its_own(self):
        self.save(T1, "uv not pip")
        meta = self.save(T2, "uv, never pip")
        self.assertEqual(meta["created"], T1)
        self.assertEqual(meta["updated"], T2)
        self.assertEqual(meta["previous_update"], T1)

    def test_a_further_update_keeps_the_last_one_and_the_new_one(self):
        self.save(T1, "uv not pip")
        self.save(T2, "uv, never pip")
        meta = self.save(T3, "uv everywhere")
        self.assertEqual(meta["created"], T1)
        self.assertEqual(meta["updated"], T3)
        self.assertEqual(meta["previous_update"], T2)


class TheModelReadsThem(_Dated):
    def test_a_read_says_saved_updated_and_before_that(self):
        self.save(T1, "uv not pip")
        self.save(T2, "uv, never pip")
        self.save(T3, "uv everywhere")
        line = PageRead(self.mem)._revision_line("uv", self.mem.read("uv"))
        self.assertIn("saved 2026-12-01 09:00 UTC", line)
        self.assertIn("updated 2026-12-07 18:45 UTC", line)
        self.assertIn("before that 2026-12-03 14:30 UTC", line)

    def test_a_page_never_updated_says_only_when_it_was_saved(self):
        self.save(T1, "uv not pip")
        line = PageRead(self.mem)._revision_line("uv", self.mem.read("uv"))
        self.assertIn("saved 2026-12-01 09:00 UTC", line)
        self.assertNotIn("before that", line)


class TimesAreTheSessionClocks(_Dated):
    """A page saved at 15:32 on the session's clock read back as "updated
    14:32"."""

    ZONE = "CET-1"

    def test_the_footer_is_in_local_time_with_its_zone(self):
        self.save(T1, "uv not pip")
        line = PageRead(self.mem)._revision_line("uv", self.mem.read("uv"))
        self.assertIn("saved 2026-12-01 10:00 CET", line)

    def test_a_date_only_stamp_is_shown_as_written(self):
        self.save(T1, "uv not pip")
        page = self.mem.read("uv")
        page.meta["created"] = "2026-09-13"
        line = PageRead(self.mem)._revision_line("uv", page)
        self.assertIn("saved 2026-09-13", line)


class TheListSaysWhenEachPageMoved(_Dated):
    def test_each_row_has_its_saved_and_updated_dates(self):
        self.save(T1, "uv not pip")
        self.save(T3, "uv everywhere")
        out = PageList(self.mem).run()
        row = next(ln for ln in out.splitlines() if ln.startswith("- uv "))
        self.assertIn("saved 2026-12-01", row)
        self.assertIn("updated 2026-12-07", row)

    def test_a_page_saved_once_says_only_saved(self):
        self.save(T1, "uv not pip")
        out = PageList(self.mem).run()
        row = next(ln for ln in out.splitlines() if ln.startswith("- uv "))
        self.assertIn("saved 2026-12-01", row)
        self.assertNotIn("updated", row)

    def test_the_view_still_reads_the_rows(self):
        self.save(T1, "uv not pip")
        out = PageList(self.mem).run()
        items = PageList(self.mem).view({}, out)["items"]
        self.assertTrue(any(i.startswith("uv · project") for i in items))


class AnOlderVersionCanBeRead(_Dated):
    def test_version_opens_the_archived_text(self):
        self.save(T1, "uv not pip")
        self.save(T2, "uv, never pip")
        self.save(T3, "uv everywhere")
        out = PageRead(self.mem).run(name="uv", version=1)
        self.assertTrue(out.startswith("uv not pip"), out)
        self.assertIn("version 1 of 3", out)

    def test_the_current_read_says_older_versions_exist(self):
        self.save(T1, "uv not pip")
        self.save(T2, "uv, never pip")
        out = PageRead(self.mem).run(name="uv")
        self.assertIn("version=1", out)

    def test_a_version_that_does_not_exist_says_which_do(self):
        self.save(T1, "uv not pip")
        self.save(T2, "uv, never pip")
        out = PageRead(self.mem).run(name="uv", version=7)
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("1", out)

    def test_the_current_version_by_number_is_the_page(self):
        self.save(T1, "uv not pip")
        self.save(T2, "uv, never pip")
        out = PageRead(self.mem).run(name="uv", version=2)
        self.assertTrue(out.startswith("uv, never pip"), out)

    def test_the_description_says_how(self):
        self.assertIn("version", PageRead.description)
        self.assertIn("version", PageRead.parameters["properties"])


if __name__ == "__main__":
    unittest.main()
