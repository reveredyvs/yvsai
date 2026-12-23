"""The topic map (`core/telegram/topics.py`): which conversation each
private-chat topic belongs to, written by the daemon alone and read back after
a restart.
"""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from yvsai.core.telegram import topics


class _Map(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "telegram" / "topics.json"

    def topic(self, thread=101, uuid="u-1", **kw) -> topics.Topic:
        base = dict(
            thread=thread,
            uuid=uuid,
            row=7,
            scope="proj",
            folder="/home/x/proj",
            title="fix the parser",
            made=1000.0,
            last=1000.0,
        )
        base.update(kw)
        return topics.Topic(**base)


class TheMapSurvivesARestart(_Map):
    def test_an_added_topic_reads_back(self):
        m = topics.Map(self.path)
        m.add(self.topic())
        again = topics.Map(self.path)
        self.assertEqual(again.by_thread(101), self.topic())
        self.assertEqual(again.by_uuid("u-1").thread, 101)

    def test_an_update_reads_back(self):
        m = topics.Map(self.path)
        m.add(self.topic())
        got = m.update(101, watch=True, header_mid=55, title="renamed")
        self.assertTrue(got.watch)
        again = topics.Map(self.path).by_thread(101)
        self.assertEqual((again.watch, again.header_mid), (True, 55))
        self.assertEqual(again.title, "renamed")

    def test_an_update_of_no_topic_is_none(self):
        self.assertIsNone(topics.Map(self.path).update(5, watch=True))

    def test_an_unknown_field_is_refused(self):
        m = topics.Map(self.path)
        m.add(self.topic())
        with self.assertRaises(TypeError):
            m.update(101, nope=1)

    def test_a_returned_topic_is_a_copy(self):
        m = topics.Map(self.path)
        m.add(self.topic())
        m.by_thread(101).title = "changed behind the map's back"
        self.assertEqual(m.by_thread(101).title, "fix the parser")

    def test_all_and_by_cron(self):
        m = topics.Map(self.path)
        m.add(self.topic(thread=3, uuid="a", made=3.0))
        m.add(self.topic(thread=1, uuid="", cron_task="nightly", made=1.0))
        self.assertEqual([t.thread for t in m.all()], [1, 3])
        self.assertEqual(m.by_cron("nightly").thread, 1)
        self.assertIsNone(m.by_cron("weekly"))
        self.assertIsNone(m.by_uuid(""))

    def test_the_file_is_private(self):
        topics.Map(self.path).add(self.topic())
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_a_broken_file_is_set_aside_not_lost(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{broken")
        m = topics.Map(self.path)
        self.assertEqual(m.all(), [])
        aside = [p for p in self.path.parent.iterdir() if ".bad" in p.name]
        self.assertEqual(len(aside), 1)
        self.assertEqual(aside[0].read_text(), "{broken")

    def test_an_entry_with_unknown_keys_still_reads(self):
        self.path.parent.mkdir(parents=True)
        entry = {"thread": 9, "uuid": "u", "later_field": 1}
        self.path.write_text(json.dumps({"version": 1, "topics": [entry]}))
        self.assertEqual(topics.Map(self.path).by_thread(9).uuid, "u")


class ADroppedTopicIsGone(_Map):
    def test_dropped_and_after_a_restart(self):
        m = topics.Map(self.path)
        m.add(self.topic())
        m.drop(101)
        self.assertIsNone(m.by_uuid("u-1"))
        self.assertIsNone(m.by_thread(101))
        self.assertIsNone(topics.Map(self.path).by_uuid("u-1"))
        m.drop(101)


class NamesAreCut(unittest.TestCase):
    def test_a_long_title_is_128(self):
        name = topics.name_for("x" * 300, "/home/x/proj")
        self.assertEqual(len(name), 128)
        self.assertTrue(name.endswith("…"))

    def test_no_title_is_the_folder(self):
        self.assertEqual(topics.name_for("", "/home/x/proj"), "proj")
        self.assertEqual(topics.name_for("  ", "/home/x/proj/"), "proj")

    def test_nothing_is_a_new_conversation(self):
        self.assertEqual(topics.name_for("", ""), "new conversation")

    def test_one_line_with_no_controls(self):
        self.assertEqual(
            topics.name_for("  fix\nthe\tparser\x1b[31m  ", ""),
            "fix the parser[31m",
        )

    def test_the_cut_is_in_utf16_units(self):
        name = topics.name_for("😀" * 100, "")
        self.assertLessEqual(len(name.encode("utf-16-le")) // 2, 128)


class Links(unittest.TestCase):
    def test_a_topic_link(self):
        self.assertEqual(
            topics.link("yvsai_bot", 42), "https://t.me/yvsai_bot/42"
        )
        self.assertEqual(
            topics.link("@yvsai_bot", 7), "https://t.me/yvsai_bot/7"
        )


if __name__ == "__main__":
    unittest.main()
