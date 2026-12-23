"""The agent manifest: a fixed, derived record the parent reads as structure."""

from __future__ import annotations

import importlib
import os
import tempfile
import unittest


class _Home(unittest.TestCase):
    def setUp(self):
        from yvsai import paths

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        importlib.reload(paths)
        from yvsai.core import agents, child

        importlib.reload(agents)
        from yvsai.tools import suggest

        importlib.reload(suggest)
        self.a = agents
        self.child = child
        self.suggest = suggest
        self.root = agents.create(goal="root", depth=0)
        # Put back, not left set.
        self.addCleanup(agents.set_self, agents.me())
        agents.set_self(self.root)

    def _repl(self, written=None, history=None):
        class _R:
            pass

        r = _R()
        r._written = dict(written or {})
        r.history = list(history or [])
        return r


class TheFloorIsWrittenToTheAgentDir(_Home):
    def test_write_then_read_round_trips(self):
        m = {"summary": "done", "done": True, "files_touched": ["/x"]}
        self.a.write_manifest(self.root.id, m)
        got = self.a.read_manifest(self.root.id)
        self.assertEqual(got["summary"], "done")
        self.assertTrue(got["done"])

    def test_both_machine_and_human_forms_exist(self):
        self.a.write_manifest(self.root.id, {"summary": "s", "done": False})
        self.assertTrue(self.a.manifest_file(self.root.id).exists())
        self.assertTrue(self.a.result_file(self.root.id).exists())
        # The human form leads with the summary.
        self.assertIn("s", self.a.result_file(self.root.id).read_text())

    def test_it_lands_under_the_agent_dir_not_the_cwd(self):
        self.a.write_manifest(self.root.id, {"summary": "s"})
        self.assertIn(self.root.id, str(self.a.manifest_file(self.root.id)))


class ItIsDerivedNotAuthored(_Home):
    def test_files_and_sources_come_from_stamps(self):
        repl = self._repl(written={"/tmp/out.txt": 1})
        m = self.child._build_manifest(
            repl, self.root, "the summary", True, None, ""
        )
        self.assertEqual(m["files_touched"], ["/tmp/out.txt"])
        self.assertEqual(
            m["artifacts"], [{"path": "/tmp/out.txt", "description": ""}]
        )
        self.assertEqual(m["summary"], "the summary")
        self.assertTrue(m["done"])

    def test_a_crashed_child_still_lists_what_it_wrote(self):
        repl = self._repl(written={"/tmp/half.txt": 1})
        m = self.child._build_manifest(
            repl, self.root, "", False, ["the agent crashed: boom"], ""
        )
        self.assertEqual(m["files_touched"], ["/tmp/half.txt"])
        self.assertFalse(m["done"])
        self.assertIn("crashed", " ".join(m["open_questions"]))
        self.assertEqual(m["summary"], "")

    def test_blocked_rides_in_open_questions(self):
        m = self.child._build_manifest(
            self._repl(), self.root, "s", False, None, "need the password"
        )
        self.assertTrue(any("password" in q for q in m["open_questions"]))
        self.assertEqual(m["blocked"], "need the password")

    def test_the_shape_is_fixed(self):
        m = self.child._build_manifest(
            self._repl(), self.root, "s", True, None, ""
        )
        self.assertEqual(set(m), set(self.a.MANIFEST_FIELDS))


class SuggestMemoryIsProposeOnly(_Home):
    def test_a_suggestion_lands_in_status_and_the_manifest(self):
        out = self.suggest.SuggestMemory().run(text="the user prefers JSON")
        self.assertIn("proposed", out.lower())
        m = self.child._build_manifest(
            self._repl(), self.root, "s", True, None, ""
        )
        self.assertIn("the user prefers JSON", m["suggested_memories"])

    def test_it_never_writes_memory_itself(self):
        # Propose-only: no page appears anywhere under home.
        from yvsai import paths

        self.suggest.SuggestMemory().run(text="do not save me")
        hits = [
            p
            for p in paths.home().rglob("*.md")
            if "do not save me" in p.read_text(errors="replace")
        ]
        self.assertEqual(hits, [])

    def test_a_blank_suggestion_is_refused(self):
        self.assertIn("error", self.suggest.SuggestMemory().run(text="  "))

    def test_duplicates_are_not_piled_up(self):
        self.suggest.SuggestMemory().run(text="same thing")
        self.suggest.SuggestMemory().run(text="same thing")
        st = self.a.read_status(self.root.id)
        self.assertEqual(st.get("suggested_memories"), ["same thing"])


if __name__ == "__main__":
    unittest.main()
