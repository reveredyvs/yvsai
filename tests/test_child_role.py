from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Home(unittest.TestCase):
    def setUp(self):
        import importlib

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
        self.a = agents
        self.c = child


class TheBriefStatesTheRole(_Home):
    def test_a_reader_is_told_it_may_not_write(self):
        spec = self.a.Spec(
            id="r1", goal="look", parent="p", depth=1, access="read"
        )
        brief = self.c.child_preamble(spec)
        self.assertIn("READ ONLY", brief)
        self.assertIn("refused", brief)
        self.assertIn("what should change and where", brief)
        self.assertNotIn("until a todo is set, any tool that changes", brief)

    def test_a_writer_is_told_its_writes_are_recorded(self):
        spec = self.a.Spec(
            id="w1", goal="fix", parent="p", depth=1, access="write"
        )
        brief = self.c.child_preamble(spec)
        self.assertIn("until a todo is set", brief)
        self.assertIn("recorded and reported", brief)
        self.assertNotIn("READ ONLY", brief)

    def test_the_report_length_is_guidance(self):
        spec = self.a.Spec(id="g1", goal="x", parent="p", depth=1)
        brief = self.c.child_preamble(spec)
        self.assertIn(f"{self.c.REPORT_WORDS} words", brief)
        self.assertIn("result file", brief)

    def test_the_roster_paragraph_carries_the_hub_rule(self):
        root = self.a.create(goal="root", depth=0)
        a = self.a.create(goal="a", name="a", parent=root.id, depth=1)
        b = self.a.create(goal="b", name="b", parent=root.id, depth=1)
        self.a.write_status(b.id, state="working")
        brief = self.c.child_preamble(a)
        self.assertIn("did=", brief)
        self.assertIn("never to them", brief)


class ASpecFromBeforeAccessKeepsItsMeaning(_Home):
    def _legacy(self, role):
        import json

        spec = self.a.create(goal="g", parent="p", depth=1)
        f = self.a.spec_file(spec.id)
        d = json.loads(f.read_text())
        d.pop("access", None)
        d["role"] = role
        f.write_text(json.dumps(d))
        return self.a.read_spec(spec.id)

    def test_role_read_is_access_read(self):
        got = self._legacy("read")
        self.assertEqual((got.access, got.role), ("read", ""))

    def test_role_write_is_access_write(self):
        got = self._legacy("write")
        self.assertEqual((got.access, got.role), ("write", ""))

    def test_a_persona_is_left_as_a_persona(self):
        got = self._legacy("a senior reviewer")
        self.assertEqual(
            (got.access, got.role), ("write", "a senior reviewer")
        )


class TheReaderIsNotPlanGated(_Home):
    """The brief tells a reader to read, search and fetch freely and drops the
    enforcement sentence."""

    def setUp(self):
        super().setUp()
        from yvsai.tools import permissions as perm

        self.perm = perm
        self.addCleanup(setattr, perm.approvals, "read_role", False)

        class R:
            class todo:
                items = []

        self.gate = self.c._make_plan_gate(R())

    def _tool(self, name):
        from yvsai.tools.fetch import Fetch
        from yvsai.tools.search import WebSearch

        return {"fetch": Fetch(), "web_search": WebSearch()}[name]

    def test_a_reader_fetches_and_searches_before_a_plan(self):
        self.perm.approvals.read_role = True
        for name in ("fetch", "web_search"):
            self.assertIsNone(self.gate(name, self._tool(name), {}), name)

    def test_a_writer_is_still_held_to_the_plan(self):
        # The control: the same call under a write child is refused, so
        # the test above passes for the role and not for a dead gate.
        self.perm.approvals.read_role = False
        self.assertEqual(
            self.gate("fetch", self._tool("fetch"), {}),
            self.c.PLAN_FIRST_MESSAGE,
        )


class TheStatusIsDerived(_Home):
    def test_the_five_values(self):
        s = self.c._status
        self.assertEqual(s("text", True, ""), "done")
        self.assertEqual(s("text", False, ""), "partial")
        self.assertEqual(s("text", False, "need x"), "blocked")
        self.assertEqual(s("", True, ""), "failed")
        self.assertEqual(s("text", True, "", reply=True), "reply")


class AnEmptyAnswerSaysWhy(_Home):
    def _repl(self, err=None):
        class R:
            history = []
            _last_api_error = err

            class todo:
                items = []

        return R()

    def test_the_report_names_the_cause_when_the_runtime_has_one(self):
        spec = self.a.create(goal="g", parent=None, depth=0)
        note = self.c._report(
            self._repl(err="HTTP 429 — rate limited"), spec, ""
        )
        self.assertIn("produced no text", note)
        self.assertIn("HTTP 429", note)
        self.assertNotIn("(no answer)", note)

    def test_and_points_at_the_log_when_it_does_not(self):
        spec = self.a.create(goal="g", parent=None, depth=0)
        note = self.c._report(self._repl(), spec, "")
        self.assertIn(str(self.a.log_file(spec.id)), note)


class TheMetaIsObserved(_Home):
    def test_it_reads_the_manifest_and_the_trace(self):
        spec = self.a.create(goal="g", parent=None, depth=0)
        self.a.write_manifest(spec.id, {"files_touched": ["a", "b"]})
        tf = self.a.trace_file(spec.id)
        tf.parent.mkdir(parents=True, exist_ok=True)
        tf.write_text('{"kind": "tool_run"}\n' * 3)
        meta = self.c._meta(spec, "done")
        self.assertEqual(meta["status"], "done")
        self.assertEqual(meta["calls"], 3)
        self.assertEqual(meta["files"], 2)
        self.assertTrue(meta["elapsed"])


class SettingsReadAsBooleans(_Home):
    def test_false_is_false(self):
        from yvsai import paths
        from yvsai.store import config_io

        config_io.save(paths.settings_file(), {"advisor_enabled": False})
        self.assertFalse(self.c._setting_bool("advisor_enabled", True))

    def test_absent_is_the_default(self):
        self.assertTrue(self.c._setting_bool("advisor_enabled", True))


if __name__ == "__main__":
    unittest.main()
