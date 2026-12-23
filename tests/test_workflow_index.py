from __future__ import annotations

import io
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from tests.pluginrig import Rig

SCRIPT = """export const meta = {
  name: 'release-audit',
  description: 'Audit every route',
}
return 1
"""

MINE = """export const meta = {name: 'tidy', description: 'Tidy the imports'}
return 1
"""


class _Home(Rig):
    def setUp(self):
        super().setUp()
        from yvsai.core import workflow_sources as ws

        self.ws = ws
        mine = self.paths.user_workflows_dir()
        mine.mkdir(parents=True, exist_ok=True)
        self.mine = mine
        patch = mock.patch.object(ws, "index", ws.Index())
        patch.start()
        self.addCleanup(patch.stop)

    def write_mine(self, name="tidy.js", text=MINE):
        (self.mine / name).write_text(text)


class TheTypedName(_Home):
    def test_a_shipped_workflow_is_typed_by_its_name(self):
        src = self.ws.typed("review-changes", self.scope, self.work)
        self.assertEqual((src.name, src.kind), ("review-changes", "shipped"))

    def test_the_persons_file_stands_in_for_a_shipped_one(self):
        self.write_mine("mine.js", MINE.replace("tidy", "map"))
        src = self.ws.typed("map", self.scope, self.work)
        self.assertEqual(src.kind, "person")

    def test_a_plugins_full_and_short_names_still_work(self):
        self.install(extra={"workflows/audit.js": SCRIPT})
        full = self.ws.typed("p:release-audit", self.scope, self.work)
        short = self.ws.typed("release-audit", self.scope, self.work)
        self.assertEqual(full.name, "p:release-audit")
        self.assertEqual(short.name, "p:release-audit")

    def test_a_word_that_cannot_be_a_name_is_none(self):
        for word in ("", " ", "a b", "x/y", "nothing-here"):
            with self.subTest(word=word):
                self.assertIsNone(self.ws.typed(word, self.scope, self.work))

    def test_the_repl_routes_every_kind_and_a_builtin_keeps_its_word(self):
        from yvsai.app import Repl

        self.install(extra={"workflows/audit.js": SCRIPT})
        self.write_mine()

        def route(text):
            with mock.patch("os.getcwd", lambda: str(self.work)):
                return Repl._typed_workflow(object(), text)

        self.assertEqual(route("/review-changes main"), "review-changes")
        self.assertEqual(route("/tidy"), "tidy")
        self.assertEqual(route("/p:release-audit src"), "p:release-audit")
        self.assertEqual(route("/release-audit"), "p:release-audit")
        self.assertIsNone(route("/model"))
        self.assertIsNone(route("/nothing"))


class TheIndex(_Home):
    def test_it_holds_every_source_by_name_kind_and_description(self):
        self.install(extra={"workflows/audit.js": SCRIPT})
        self.write_mine()
        self.ws.index.refresh(self.scope, self.work)
        got = {e.name: e for e in self.ws.index.entries}
        for name in ("review-changes", "deep-research", "fix-tests", "map"):
            self.assertEqual(got[name].kind, "shipped")
        self.assertEqual(got["tidy"].kind, "person")
        self.assertEqual(got["tidy"].description, "Tidy the imports")
        self.assertEqual(got["p:release-audit"].kind, "plugin")

    def test_reading_it_reads_no_disk(self):
        self.ws.index.refresh(self.scope, self.work)
        with mock.patch.object(
            self.ws, "available", side_effect=AssertionError("read")
        ):
            self.assertTrue(self.ws.index.entries)
            self.assertTrue(self.ws.index.typed_names())

    def test_the_typed_names_are_the_shortest_that_reach_each(self):
        self.install(extra={"workflows/audit.js": SCRIPT})
        self.ws.index.refresh(self.scope, self.work)
        names = dict(self.ws.index.typed_names())
        self.assertEqual(names["p:release-audit"], "release-audit")
        self.assertEqual(names["map"], "map")

    def test_a_short_name_two_plugins_share_keeps_its_full_names(self):
        self.install(extra={"workflows/audit.js": SCRIPT})
        self.install(extra={"workflows/audit.js": SCRIPT}, name="q")
        self.ws.index.refresh(self.scope, self.work)
        names = dict(self.ws.index.typed_names())
        self.assertEqual(names["p:release-audit"], "p:release-audit")
        self.assertEqual(names["q:release-audit"], "q:release-audit")


class ThePalette(_Home):
    def setUp(self):
        super().setUp()
        from yvsai import commands

        commands.load()

    def rows(self, text="/"):
        from yvsai.ui import palette

        return {r.label: r for r in palette.rows_for(None, text)}

    def test_each_workflow_is_offered_by_its_name_after_the_commands(self):
        from yvsai import commands
        from yvsai.ui import palette

        self.write_mine()
        self.ws.index.refresh(self.scope, self.work)
        rows = palette.rows_for(None, "/")
        labels = [r.label for r in rows]
        for name in ("/review-changes", "/map", "/tidy"):
            self.assertIn(name, labels)
        tidy = rows[labels.index("/tidy")]
        self.assertEqual(tidy.hint, "Tidy the imports")
        self.assertTrue(tidy.panel)
        last = max(
            labels.index(f"/{c.name}")
            for c in commands.all_commands()
            if f"/{c.name}" in labels
        )
        self.assertGreater(labels.index("/tidy"), last)
        self.assertEqual(tidy.group, palette.WORKFLOWS)

    def test_typing_narrows_to_the_workflow(self):
        self.ws.index.refresh(self.scope, self.work)
        self.assertIn("/review-changes", self.rows("/review"))

    def test_a_name_a_command_holds_is_not_offered_twice(self):
        self.write_mine("model.js", MINE.replace("tidy", "model"))
        self.ws.index.refresh(self.scope, self.work)
        rows = [r for r in self.rows().values() if r.label == "/model"]
        self.assertEqual(len(rows), 1)

    def test_a_list_drawn_per_keystroke_never_reads_a_script(self):
        from yvsai.ui import palette

        self.ws.index.refresh(self.scope, self.work)
        with mock.patch.object(
            self.ws, "available", side_effect=AssertionError("read")
        ):
            palette.rows_for(None, "/")
            palette.rows_for(None, "/rev")


class ThePickUp(_Home):
    """A workflow added while the terminal runs is in the list at the next
    typed message (`core/livereload.check`)."""

    def setUp(self):
        super().setUp()
        from yvsai.core import livereload
        from yvsai.ui import render, theme

        self.lr = livereload
        livereload.reset()
        self.addCleanup(livereload.reset)
        self.app = NS(t=theme.get("fool"))
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        cwd = mock.patch("os.getcwd", lambda: str(self.work))
        cwd.start()
        self.addCleanup(cwd.stop)

    def test_a_new_file_of_the_persons_is_picked_up_and_said(self):
        self.ws.index.refresh()
        self.lr.prime(self.app)
        self.assertNotIn("tidy", [e.name for e in self.ws.index.entries])
        self.write_mine()
        self.assertTrue(self.lr.check(self.app))
        self.assertIn("tidy", [e.name for e in self.ws.index.entries])
        self.assertIn("+1 workflow tidy", self.buf.getvalue())

    def test_a_repositorys_folder_is_watched_too(self):
        self.ws.index.refresh()
        self.lr.prime(self.app)
        repo = self.work / ".yvsai" / "workflows"
        repo.mkdir(parents=True)
        (repo / "ship.js").write_text(MINE.replace("tidy", "ship"))
        self.assertTrue(self.lr.check(self.app))
        self.assertIn("ship", [e.name for e in self.ws.index.entries])

    def test_nothing_moved_reads_nothing(self):
        self.ws.index.refresh()
        self.lr.prime(self.app)
        with mock.patch.object(self.ws.index, "refresh") as again:
            self.assertFalse(self.lr.check(self.app))
        again.assert_not_called()


class TheTypedRun(_Home):
    """`/review-changes main`, typed: through the run registry, with the user's
    budget, and a repository's script asked about first."""

    def drive(self, text, src_name, approve="once", mode="on"):
        from yvsai.app import Repl
        from yvsai.core import workflow
        from yvsai.ui import render, theme

        got = {}

        def drive(full, args, on_event=None, app=None, scope=None, **kw):
            got.update(full=full, args=args, **kw)
            return workflow.Outcome(value="ok", agents=1)

        class App:
            t = theme.get("fool", "night")
            settings = {"workflows": mode}
            asked: list = []

            def _echo_user(self, text):
                return True

            def _send_line(self, text, telegram=False, typed=False):
                got["sent"] = text

            def approval_prompt(self, command, description, **kw):
                self.asked.append(command)
                return approve

            _attach = Repl._attach
            _take_attached = Repl._take_attached
            _workflow_shown = Repl._workflow_shown

        a = App()
        a._attached = {}
        a.asked = []
        warned = []
        with (
            mock.patch.object(workflow, "drive", drive),
            mock.patch.object(render, "notice_row", lambda *x, **k: None),
            mock.patch.object(render, "warn", lambda t, *_: warned.append(t)),
            mock.patch("os.getcwd", lambda: str(self.work)),
        ):
            Repl._run_typed_workflow(a, text, src_name)
        return got, a, warned

    def test_a_shipped_one_runs_with_the_typed_budget(self):
        got, a, _ = self.drive("/map the renderer +200k", "map")
        self.assertEqual(got["full"], "map")
        self.assertEqual(got["budget"], 200_000)
        self.assertEqual(a.asked, [])
        self.assertEqual(got["sent"], "/map the renderer +200k")

    def test_a_repositorys_script_is_shown_first_and_the_yes_kept(self):
        repo = self.work / ".yvsai" / "workflows"
        repo.mkdir(parents=True)
        (repo / "ship.js").write_text(MINE.replace("tidy", "ship"))
        got, a, _ = self.drive("/ship", "ship")
        self.assertEqual(len(a.asked), 1)
        self.assertIn("Tidy the imports", a.asked[0])
        self.assertEqual(got["full"], "ship")
        again, b, _ = self.drive("/ship", "ship")
        self.assertEqual(b.asked, [])

    def test_a_no_to_a_repositorys_script_runs_nothing(self):
        repo = self.work / ".yvsai" / "workflows"
        repo.mkdir(parents=True)
        (repo / "ship.js").write_text(MINE.replace("tidy", "ship"))
        got, _a, warned = self.drive("/ship", "ship", approve="deny")
        self.assertNotIn("full", got)
        self.assertNotIn("sent", got)
        self.assertTrue(warned)

    def test_workflows_off_runs_nothing(self):
        got, _a, warned = self.drive("/map", "map", mode="off")
        self.assertNotIn("full", got)
        self.assertIn("/workflows on", warned[0])


if __name__ == "__main__":
    unittest.main()
