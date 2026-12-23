"""The switches and the lists of what runs unasked, on the picker kit."""

from __future__ import annotations

import io
import time
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
from unittest import mock

from tests.dialog_rig import Rig, press, wait_for
from yvsai import commands
from yvsai.tools import permissions
from yvsai.ui import dialog as D
from yvsai.ui import render, theme

commands.load()


def run(name: str, app, arg: str = ""):
    return commands.get(name).handler(app, arg)


class _On(Rig):
    def app(self, **kw):
        base = dict(
            settings={"think": "none", "max_tokens": -1},
            t=theme.get("fool", "night"),
            screen=self.sc,
            remote=None,
        )
        base.update(kw)
        return NS(**base)

    def text(self) -> str:
        return "\n".join(self.grid())

    def keys(self) -> list[str]:
        return [r.key for r in self.sc.dialog.rows()]

    def labels(self) -> list[str]:
        return [r.label for r in self.sc.dialog.rows()]

    def mode(self, m: str) -> None:
        a = permissions.approvals
        was = a.session_mode
        self.addCleanup(setattr, a, "session_mode", was)
        a.session_mode = m


class _Printed:
    """Collects what a bare form prints with no screen to open on."""

    def capture(self):
        out = io.StringIO()
        prev = render._sink
        render.set_sink(out)
        self.addCleanup(render.set_sink, prev)
        return out

    def phone(self, **kw):
        """The phone: a screen with a dialog, and `_no_dialog` set."""
        opened: list = []
        base = dict(
            settings={},
            t=theme.get("fool", "night"),
            _no_dialog=True,
            screen=NS(
                dialog=NS(open=opened.append),
                show_aside=lambda *a, **k: None,
                close_aside=lambda *a: None,
            ),
        )
        base.update(kw)
        return NS(**base), opened

    def child(self, **kw):
        """A child or `-p`: no screen at all."""
        base = dict(settings={}, t=theme.get("fool", "night"))
        base.update(kw)
        return NS(**base)


# -- /mode -------------------------------------------------------------


class TheMode(_On):
    def test_rows_in_words_the_one_in_force_ticked(self):
        self.mode("yolo")
        run("mode", self.app())
        # In the order Shift+Tab walks them.
        self.assertEqual(self.labels(), ["Yolo", "Manual", "Plan"])
        self.assertEqual(self.sc.dialog.current().key, "yolo")
        rows = self.grid()
        self.row_with(rows, "Permission mode")
        self.assertIn("✓", self.row_with(rows, "❯ Yolo"))
        self.assertIn("nothing asks", self.row_with(rows, "❯ Yolo"))
        self.assertIn("every write asks", self.row_with(rows, "Manual"))
        # Three modes draw no search box: there is nothing to search.
        self.assertNotIn("⌕", "\n".join(rows))

    def test_a_pick_asks_first_then_sends_and_closes(self):
        self.mode("yolo")
        run("mode", self.app())
        press(self.sc, "down", "enter")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        self.assertEqual(self.sent, [])
        self.assertIn("yolo → manual", self.sc._ask[0].question)
        self.sc._resolve_ask([([D.CHANGE], "")])
        self.assertTrue(wait_for(lambda: self.sent))
        self.assertEqual(self.sent, ["/mode manual"])
        self.assertTrue(wait_for(lambda: not self.sc.dialog.is_open))

    def test_the_mode_in_force_sends_nothing(self):
        self.mode("plan")
        run("mode", self.app())
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertIsNone(self.sc._ask)

    def test_its_sentence_under_the_list(self):
        self.mode("yolo")
        run("mode", self.app())
        self.row_with(self.grid(), "Nothing asks: every command runs")


class TheModeWithNoScreen(_Printed, _On):
    def test_the_phone_prints_the_mode(self):
        self.mode("plan")
        out = self.capture()
        app, opened = self.phone()
        run("mode", app)
        self.assertEqual(opened, [])
        self.assertIn("Plan", out.getvalue())
        self.assertIn("manual | plan | yolo", out.getvalue())

    def test_a_child_prints_the_mode(self):
        self.mode("manual")
        out = self.capture()
        run("mode", self.child())
        self.assertIn("Manual", out.getvalue())

    def test_the_typed_form_still_switches(self):
        self.mode("manual")
        with mock.patch("yvsai.commands.tools.apply_mode") as am:
            run("mode", self.child(), "plan")
        am.assert_called_once()
        self.assertEqual(am.call_args.args[1], "plan")


# -- /tools ------------------------------------------------------------


class TheTools(_On):
    def setUp(self):
        super().setUp()
        from yvsai.tools.registry import registry

        self.reg = registry
        was = registry.tools_enabled
        self.addCleanup(setattr, registry, "tools_enabled", was)
        registry.tools_enabled = True

    def test_a_switch_in_words(self):
        run("tools", self.app())
        rows = self.grid()
        self.row_with(rows, "┌╴Tools╶")
        line = self.row_with(rows, "❯ Tool calls")
        self.assertIn("● on", line)
        self.row_with(rows, "Off withholds every tool from the model")

    def test_the_count_says_loaded_and_on_request(self):
        """One number read two ways: the banner counts what is loaded at boot
        (37), the first request parks more, and a sum of loaded and parked (65)
        agreed with neither."""
        parked = {f"p{i}": object() for i in range(3)}
        with mock.patch.object(self.reg, "parked", parked):
            run("tools", self.app())
            rows = self.grid()
        n = len(self.reg.tools)
        self.row_with(rows, f"╴{n} loaded · 3 on request╶")

    def test_none_parked_says_loaded_alone(self):
        with mock.patch.object(self.reg, "parked", {}):
            run("tools", self.app())
            rows = self.grid()
        self.row_with(rows, f"╴{len(self.reg.tools)} loaded╶")

    def test_space_flips_it_with_the_typed_line(self):
        run("tools", self.app())
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/tools off"])
        self.assertTrue(self.sc.dialog.is_open)


class TheToolsWithNoScreen(_Printed, _On):
    def test_bare_prints_the_state(self):
        out = self.capture()
        app, opened = self.phone()
        run("tools", app)
        self.assertEqual(opened, [])
        self.assertIn("registered", out.getvalue())


# -- /advisor ----------------------------------------------------------


class TheAdvisor(_On):
    def open(self, pairs=(), **settings):
        st = {"advisor_enabled": False, **settings}
        with mock.patch(
            "yvsai.commands.advisor._provider_models", lambda _a: list(pairs)
        ):
            run("advisor", self.app(settings=st))

    def test_rows_in_words_their_keys_kept(self):
        self.open()
        self.assertEqual(self.keys(), ["advisor", "model", "advisor_effort"])
        self.assertEqual(self.labels(), ["Advisor", "Model", "Effort"])
        rows = self.grid()
        self.row_with(rows, "┌╴Advisor╶")
        self.assertIn("○ off", self.row_with(rows, "❯ Advisor"))
        # The worker's own model in words, never the word "default".
        self.assertIn("the worker's own", self.row_with(rows, "  Model"))

    def test_a_row_says_a_few_words_and_its_sentence_once(self):
        self.open()
        rows = self.grid()
        self.assertIn("reviews the work", self.row_with(rows, "  Model"))
        self.assertIn("how hard it thinks", self.row_with(rows, "  Effort"))
        cut = [r for r in rows if "…│" in r.replace(" ", "") and "⌕" not in r]
        self.assertFalse(cut)

    def test_the_switch_and_the_model_send_the_typed_lines(self):
        self.open(["p:a", "p:b"])
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/advisor on"])
        press(self.sc, "down", "right")
        self.assertEqual(self.sent[-1], "/advisor model p:a")

    def test_effort_defaults_to_the_settings_own_default(self):
        from yvsai.core.params import ALL

        self.open()
        effort = self.sc.dialog.rows()[2]
        self.assertEqual(effort.default, ALL["advisor_effort"].default)
        self.assertEqual(effort.value(), ALL["advisor_effort"].default)
        press(self.sc, "down", "down", "right")
        self.assertEqual(self.sent, ["/set advisor_effort xhigh"])


class TheAdvisorWithNoScreen(_Printed, _On):
    def test_bare_prints_the_status(self):
        out = self.capture()
        app, opened = self.phone(settings={"advisor_enabled": True})
        run("advisor", app)
        self.assertEqual(opened, [])
        self.assertIn("advisor: on", out.getvalue())


# -- /auto-learn -------------------------------------------------------


class TheAutoLearn(_On):
    def setUp(self):
        super().setUp()
        from yvsai.store import lessons

        was = lessons.store.mode
        self.addCleanup(setattr, lessons.store, "mode", was)
        lessons.store.mode = "on"

    def test_rows_in_words(self):
        run("auto-learn", self.app())
        self.assertEqual(self.labels(), ["On", "Ask first", "Off"])
        rows = self.grid()
        self.row_with(rows, "┌╴Auto-learn╶")
        self.assertIn("✓", self.row_with(rows, "❯ On"))
        self.row_with(rows, "You always see a line when something is")

    def test_a_pick_sends_the_typed_line_and_closes(self):
        run("auto-learn", self.app())
        press(self.sc, "ask", "enter")
        self.assertEqual(self.sent, ["/auto-learn ask"])
        self.assertFalse(self.sc.dialog.is_open)


class TheAutoLearnWithNoScreen(_Printed, _On):
    def test_bare_prints_the_mode(self):
        out = self.capture()
        app, opened = self.phone()
        run("auto-learn", app)
        self.assertEqual(opened, [])
        self.assertIn("auto-learn is", out.getvalue())


# -- /sudo -------------------------------------------------------------


def _queue(test, *pairs):
    from yvsai.tools import sudo

    was = list(sudo.pending)
    test.addCleanup(lambda: sudo.pending.__setitem__(slice(None), was))
    sudo.pending[:] = [sudo.Request(c, w) for c, w in pairs]


class TheSudo(_On):
    def setUp(self):
        super().setUp()
        _queue(
            self,
            ("apt update", "refreshes the package lists"),
            ("systemctl restart nginx", "loads the new site config"),
        )

    def test_a_request_a_row_in_words(self):
        run("sudo", self.app())
        rows = self.grid()
        self.row_with(rows, "┌╴Sudo requests╶")
        self.row_with(rows, "2 waiting")
        # Two requests on one tab draw no search box; a longer list
        # does.
        self.assertNotIn("⌕", "\n".join(rows))
        line = self.row_with(rows, "❯ sudo apt update")
        self.assertIn("refreshes the package lists", line)
        self.assertIn("›", line)

    def test_enter_opens_its_page_and_runs_nothing(self):
        run("sudo", self.app())
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)
        self.assertEqual(self.labels(), ["Run…", "Drop", "Back"])
        rows = self.grid()
        self.row_with(rows, "Sudo requests › sudo apt update")
        self.row_with(rows, "refreshes the package lists")
        # What runs, as it would be typed, between the page's rules.
        self.row_with(rows, "!sudo apt update")
        self.row_with(rows, "Esc to go back")

    def test_run_is_the_second_press_and_closes(self):
        run("sudo", self.app())
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/sudo run 1"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_drop_sends_its_number_and_closes(self):
        run("sudo", self.app())
        press(self.sc, "down", "enter", "down", "enter")
        self.assertEqual(self.sent, ["/sudo drop 2"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_back_and_esc_return_to_the_same_row(self):
        run("sudo", self.app())
        press(self.sc, "down", "enter", "down", "down", "enter")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.assertEqual(self.sc.dialog.current().key, "2")
        press(self.sc, "enter", "escape")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.assertEqual(self.sc.dialog.current().key, "2")

    def test_a_request_from_outside_is_one_printable_line(self):
        _queue(self, ("echo hi\x1b]0;x\x07\nrm -rf /", "why\nnot"))
        run("sudo", self.app())
        for ln in self.grid():
            self.assertNotIn("\x1b", ln)
        press(self.sc, "enter", "enter")
        # The line is the request's number, never its text.
        self.assertEqual(self.sent, ["/sudo run 1"])


class TheSudoWithNoScreen(_Printed, _On):
    def test_an_empty_queue_says_so(self):
        _queue(self)
        out = self.capture()
        app, opened = self.phone()
        run("sudo", app)
        self.assertEqual(opened, [])
        self.assertIn("nothing queued", out.getvalue())

    def test_a_child_prints_the_queue(self):
        _queue(self, ("apt update", "refreshes the package lists"))
        out = self.capture()
        run("sudo", self.child())
        self.assertIn("!sudo apt update", out.getvalue())
        self.assertIn("/sudo run <n> runs it", out.getvalue())

    def test_the_typed_forms_still_act(self):
        _queue(
            self,
            ("apt update", "refreshes the package lists"),
            ("whoami", "checks"),
        )
        out = self.capture()
        shell = mock.Mock()
        run("sudo", self.child(shell=shell), "drop 2")
        self.assertIn("dropped: whoami", out.getvalue())
        run("sudo", self.child(shell=shell), "run 1")
        shell.assert_called_once_with("sudo apt update", wake=True)


# -- the lists' data -----------------------------------------------------


def _approvals(test, session=(), always=(), tools=(), saved_tools=(), lit=()):
    """A fresh set of approvals in place of the session's, its saved file the
    throwaway home's."""
    a = permissions.Approvals()
    a._session = set(session)
    a.permanent = set(always)
    a._tool_session = set(tools)
    a._tool_permanent = set(saved_tools)
    a.literal_allow = list(lit)
    p = mock.patch.object(permissions, "approvals", a)
    p.start()
    test.addCleanup(p.stop)
    return a


def _lesson(id, status, lesson, kind="fix", trigger="pip install x"):
    return {
        "id": id,
        "kind": kind,
        "trigger": trigger,
        "lesson": lesson,
        "scope": "",
        "status": status,
        "confirms": 2,
        "regress": 0,
        "sessions": 2,
        "evidence": "2 sessions",
    }


def _lessons_db(test, rows):
    d = mock.Mock()
    d.lessons.return_value = list(rows)
    d.lesson_health.return_value = {
        "total": len(rows),
        "active": 0,
        "quarantined": 0,
        "backfired": 0,
        "backfire_pct": 0,
    }
    d.lesson_set_status.return_value = 1
    d.lesson_delete.return_value = 1
    p = mock.patch("yvsai.commands.learning.db", lambda: d)
    p.start()
    test.addCleanup(p.stop)
    return d


def _jobs(test, *specs):
    """Real `Job`s, each `(id, command, running, exit, here, log lines)`, in
    place of the session's."""
    from yvsai.tools import jobs as J

    folder = Path(tempfile.mkdtemp())
    out, here = [], set()
    now = time.time()
    for jid, cmd, running, code, mine, lines in specs:
        log = folder / f"job-{jid}.log"
        log.write_text("".join(f"{ln}\n" for ln in lines))
        j = J.Job(
            id=jid,
            command=cmd,
            log=log,
            started=now - 65,
            finished=None if running else now - 5,
            exit=code,
        )
        out.append(j)
        if mine:
            here.add(jid)
    for target, value in (
        ("all_jobs", lambda: list(out)),
        ("belongs_here", lambda j: j.id in here),
    ):
        p = mock.patch.object(J, target, value)
        p.start()
        test.addCleanup(p.stop)
    return out


class Fixtures:
    """Something in every list, for the tests that open them all."""

    def fixture_app(self, **kw):
        _queue(self, ("apt update", "refreshes the package lists"))
        _approvals(self, session={"git status"}, always={"make test"})
        _lessons_db(self, [_lesson(3, "awaiting", "use the venv's pip")])
        _jobs(self, (4, "make test", True, None, True, ["ok"]))
        return self.app(_scope="p", **kw)


# -- /perms --------------------------------------------------------------


class ThePerms(_On):
    def setUp(self):
        super().setUp()
        self.a = _approvals(
            self,
            session={"git status"},
            tools={"write_file:notes.md"},
            always={"make test"},
            lit=["ls *"],
        )

    def test_tabs_and_rows_in_words(self):
        run("perms", self.app())
        self.assertEqual(
            [n for n, _r in self.sc.dialog.tabs()],
            ["This session", "Saved", "Allowlist"],
        )
        rows = self.grid()
        self.row_with(rows, "┌╴Approvals╶")
        self.row_with(rows, "4 run unasked")
        self.row_with(rows, "Search approvals…")
        line = self.row_with(rows, "❯ git status")
        self.assertIn("a command", line)
        self.assertIn("›", line)
        self.assertIn(
            "a tool call", self.row_with(rows, "write_file:notes.md")
        )

    def test_enter_opens_its_page_and_sends_nothing(self):
        run("perms", self.app())
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.labels(), ["Forget…", "Back"])
        rows = self.grid()
        self.row_with(rows, "Approvals › git status")
        self.row_with(rows, "this session")
        self.row_with(rows, "Esc to go back")

    def test_forget_sends_the_grant_and_closes(self):
        run("perms", self.app())
        press(self.sc, "enter", "enter")
        self.assertEqual(self.sent, ["/perms forget git status"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_esc_returns_to_the_same_row(self):
        run("perms", self.app())
        press(self.sc, "tab", "enter", "escape")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.assertEqual(self.sc.dialog.current().label, "make test")

    def test_a_tool_grant_says_why_it_cannot_be_forgotten_alone(self):
        run("perms", self.app())
        press(self.sc, "down", "enter")
        self.assertEqual(self.sc.dialog.current().key, "forget")
        self.assertTrue(self.sc.dialog.current().off)
        # Only why it cannot: the real terminal read the reason and
        # then "Forgets it, so the next call like it asks again" after
        # it.
        self.assertNotIn("Forgets it", self.text())
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])

    def test_the_allowlist_file_is_edited_by_hand(self):
        run("perms", self.app())
        press(self.sc, "tab", "tab", "enter")
        self.assertIn("allowlist", self.sc.dialog.current().off)
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])

    def test_a_grant_over_several_lines_sends_nothing_of_itself(self):
        _approvals(self, session={"echo a\necho b"})
        run("perms", self.app())
        press(self.sc, "enter")
        self.assertTrue(self.sc.dialog.current().off)
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])


class ThePermsWithNoScreen(_Printed, _On):
    def test_nothing_approved_says_so(self):
        _approvals(self)
        out = self.capture()
        app, opened = self.phone()
        run("perms", app)
        self.assertEqual(opened, [])
        self.assertIn("nothing approved yet", out.getvalue())

    def test_a_child_prints_the_list(self):
        _approvals(self, session={"git status"})
        out = self.capture()
        run("perms", self.child())
        self.assertIn("· git status", out.getvalue())
        self.assertIn("/perms forget drops every one of them", out.getvalue())

    def test_forget_one_command_and_only_it(self):
        a = _approvals(self, session={"git status", "ls"}, always={"ls"})
        out = self.capture()
        run("perms", self.child(), "forget ls")
        self.assertEqual(a._session, {"git status"})
        self.assertEqual(a.permanent, set())
        self.assertIn("forgot", out.getvalue())

    def test_forget_a_tool_grant_alone_is_refused(self):
        a = _approvals(self, tools={"write_file:notes.md"})
        out = self.capture()
        run("perms", self.child(), "forget write_file:notes.md")
        self.assertEqual(a._tool_session, {"write_file:notes.md"})
        self.assertIn("tool", out.getvalue())

    def test_bare_forget_still_forgets_every_command(self):
        a = _approvals(self, session={"git status"}, always={"make"})
        out = self.capture()
        run("perms", self.child(), "forget")
        self.assertEqual((a._session, a.permanent), (set(), set()))
        self.assertIn("all approvals cleared", out.getvalue())


# -- /lessons ------------------------------------------------------------


class TheLessons(_On):
    def setUp(self):
        super().setUp()
        self.d = _lessons_db(
            self,
            [
                _lesson(5, "active", "run make test, never unittest by hand"),
                _lesson(3, "awaiting", "use the venv's pip, not the system's"),
            ],
        )

    def test_a_tab_a_status_and_rows_in_words(self):
        run("lessons", self.app(_scope="p"))
        self.assertEqual(
            [n for n, _r in self.sc.dialog.tabs()], ["Active", "Awaiting"]
        )
        rows = self.grid()
        self.row_with(rows, "┌╴Lessons╶")
        self.row_with(rows, "2 learned")
        self.row_with(rows, "Search lessons…")
        line = self.row_with(rows, "❯ run make test, never unittest by hand")
        self.assertIn("›", line)

    def test_an_active_lesson_offers_forget_and_back(self):
        run("lessons", self.app(_scope="p"))
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.labels(), ["Forget…", "Back"])
        rows = self.grid()
        self.row_with(rows, "Lessons › Lesson 5")
        self.row_with(rows, "pip install x")
        self.row_with(rows, "Esc to go back")

    def test_approve_sends_its_number_and_closes(self):
        run("lessons", self.app(_scope="p"))
        press(self.sc, "tab", "enter")
        self.assertEqual(self.labels(), ["Approve", "Forget…", "Back"])
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/lessons approve 3"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_forget_asks_first_then_sends_and_closes(self):
        run("lessons", self.app(_scope="p"))
        press(self.sc, "enter", "enter")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        self.assertEqual(self.sent, [])
        self.sc._resolve_ask([([D.CHANGE], "")])
        self.assertTrue(wait_for(lambda: self.sent))
        self.assertEqual(self.sent, ["/lessons forget 5"])
        self.assertTrue(wait_for(lambda: not self.sc.dialog.is_open))

    def test_keep_it_sends_nothing(self):
        run("lessons", self.app(_scope="p"))
        press(self.sc, "enter", "enter")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        self.sc._resolve_ask([([D.KEEP], "")])
        self.assertTrue(wait_for(lambda: self.sc._ask is None))
        self.assertEqual(self.sent, [])


class TheLessonsWithNoScreen(_Printed, _On):
    def test_nothing_learned_says_so(self):
        _lessons_db(self, [])
        out = self.capture()
        app, opened = self.phone(_scope="p")
        run("lessons", app)
        self.assertEqual(opened, [])
        self.assertIn("nothing learned yet", out.getvalue())

    def test_a_child_prints_the_list(self):
        _lessons_db(self, [_lesson(5, "active", "run make test")])
        out = self.capture()
        run("lessons", self.child(_scope="p"))
        self.assertIn("active — in use", out.getvalue())

    def test_the_typed_forms_still_act(self):
        d = _lessons_db(self, [_lesson(5, "active", "run make test")])
        out = self.capture()
        run("lessons", self.child(_scope="p"), "approve 5")
        d.lesson_set_status.assert_called_once_with(5, "active")
        run("lessons", self.child(_scope="p"), "forget 5")
        d.lesson_delete.assert_called_once_with(5)
        self.assertIn("forgot lesson 5", out.getvalue())


# -- /jobs ---------------------------------------------------------------


class TheJobs(_On):
    def setUp(self):
        super().setUp()
        self.js = _jobs(
            self,
            (2, "pytest -x", False, 1, True, ["E assert 1 == 2", "1 failed"]),
            (4, "make test", True, None, True, ["building", "ran 40 tests"]),
            (1, "npm run dev", False, 0, False, ["ready"]),
        )

    def test_running_first_and_rows_in_words(self):
        run("jobs", self.app())
        self.assertEqual(
            [n for n, _r in self.sc.dialog.tabs()], ["Here", "Earlier"]
        )
        self.assertEqual(self.keys()[:2], ["4", "2"])
        rows = self.grid()
        self.row_with(rows, "┌╴Jobs╶")
        self.row_with(rows, "1 running")
        self.row_with(rows, "Search jobs…")
        line = self.row_with(rows, "❯ make test")
        self.assertIn("running", line)
        self.assertIn("›", line)
        self.assertIn("exit 1", self.row_with(rows, "pytest -x"))

    def test_a_running_job_page(self):
        run("jobs", self.app())
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertEqual(
            self.labels(), ["Kill…", "Output", "Open log", "Back"]
        )
        rows = self.grid()
        self.row_with(rows, "Jobs › Job 4")
        self.row_with(rows, "make test")
        self.row_with(rows, "ran 40 tests")
        self.row_with(rows, "Esc to go back")

    def test_the_log_is_spelled_from_home(self):
        """A log sits deep under the state folder, and its path ran past the
        panel's edge: the home folder is spelled `~`, as a row spells a path,
        so less of it is cut."""
        log = Path(self.js[1].log)
        with mock.patch.dict("os.environ", {"HOME": str(log.parent.parent)}):
            run("jobs", self.app())
            press(self.sc, "enter")
            row = self.row_with(self.grid(), "Log ")
        self.assertIn(f"Log      ~/{log.parent.name}/{log.name}", row)

    def test_kill_sends_the_typed_line_and_closes(self):
        run("jobs", self.app())
        press(self.sc, "enter", "enter")
        self.assertEqual(self.sent, ["/jobs kill 4"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_output_and_the_log(self):
        run("jobs", self.app())
        press(self.sc, "enter", "down", "enter")
        self.assertEqual(self.sent, ["/jobs 4"])
        run("jobs", self.app())
        press(self.sc, "enter", "down", "down", "enter")
        self.assertEqual(self.sent[-1], f"/open {self.js[1].log}")

    def test_an_ended_job_has_nothing_to_kill(self):
        run("jobs", self.app())
        press(self.sc, "down", "enter")
        self.assertEqual(self.labels(), ["Output", "Open log", "Back"])
        self.row_with(self.grid(), "1 failed")

    def test_esc_returns_to_the_same_row(self):
        run("jobs", self.app())
        press(self.sc, "down", "enter", "escape")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.assertEqual(self.sc.dialog.current().key, "2")


class TheJobsWithNoScreen(_Printed, _On):
    def test_no_jobs_says_so(self):
        _jobs(self)
        out = self.capture()
        app, opened = self.phone()
        run("jobs", app)
        self.assertEqual(opened, [])
        self.assertIn("no background jobs", out.getvalue())

    def test_a_child_prints_the_list(self):
        _jobs(self, (4, "make test", True, None, True, ["ok"]))
        out = self.capture()
        run("jobs", self.child())
        self.assertIn("running", out.getvalue())
        self.assertIn("make test", out.getvalue())

    def test_kill_by_number(self):
        from yvsai.tools import jobs as J

        _jobs(self, (4, "make test", True, None, True, ["ok"]))
        out = self.capture()
        with mock.patch.object(J, "kill") as k:
            run("jobs", self.child(), "kill 4")
        k.assert_called_once_with(4)
        self.assertIn("job 4", out.getvalue())

    def test_kill_needs_a_number(self):
        out = self.capture()
        run("jobs", self.child(), "kill")
        self.assertIn("usage: /jobs kill", out.getvalue())


# -- /remember -------------------------------------------------------------


class TheRemember(_On):
    def test_bare_opens_the_field_and_sends_the_words(self):
        run("remember", self.app())
        rows = self.grid()
        self.row_with(rows, "┌╴Remember╶")
        press(self.sc, "I run tests with make test", "enter")
        self.assertEqual(self.sent, ["/remember I run tests with make test"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_nothing_typed_sends_nothing(self):
        run("remember", self.app())
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)


class TheRememberWithNoScreen(_Printed, _On):
    def test_bare_says_how(self):
        out = self.capture()
        app, opened = self.phone()
        run("remember", app)
        self.assertEqual(opened, [])
        self.assertIn("usage: /remember <text>", out.getvalue())

    def test_the_typed_form_writes_a_page(self):
        mem = mock.Mock()
        mem.write.return_value = NS(slug="tests-run")
        out = self.capture()
        run("remember", self.child(pages_mem=mem), "I run make test")
        self.assertEqual(mem.write.call_args.args[2], "I run make test")
        self.assertIn("remembered as tests-run", out.getvalue())


# -- /reject ---------------------------------------------------------------


def _plan(test, spec="the spec", plan="", approved=False):
    for name, value in (
        ("read_spec", lambda: spec),
        ("read_plan", lambda: plan),
        ("spec_approved", lambda: approved),
    ):
        p = mock.patch(f"yvsai.tools.plan.{name}", value)
        p.start()
        test.addCleanup(p.stop)


class TheReject(_On):
    def test_bare_asks_what_is_wrong_with_the_spec(self):
        _plan(self)
        run("reject", self.app())
        rows = self.grid()
        self.row_with(rows, "┌╴Turn down the spec╶")
        press(self.sc, "it is too broad", "enter")
        self.assertEqual(self.sent, ["/reject it is too broad"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_plan_once_the_spec_is_approved(self):
        _plan(self, plan="the plan", approved=True)
        run("reject", self.app())
        self.row_with(self.grid(), "┌╴Turn down the plan╶")

    def test_a_reason_is_required_here(self):
        _plan(self)
        run("reject", self.app())
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)


class TheRejectWithNoScreen(_Printed, _On):
    def test_nothing_to_turn_down(self):
        _plan(self, spec="")
        out = self.capture()
        run("reject", self.app())
        self.assertFalse(self.sc.dialog.is_open)
        self.assertIn("there is nothing to turn down yet", out.getvalue())

    def test_the_phone_turns_it_down_as_before(self):
        _plan(self)
        out = self.capture()
        app, opened = self.phone()
        with (
            mock.patch("yvsai.commands.tools.apply_mode"),
            mock.patch("yvsai.tools.plan.reset"),
        ):
            run("reject", app)
        self.assertEqual(opened, [])
        self.assertIn("Spec turned down", out.getvalue())


# -- /rag ------------------------------------------------------------------


class TheRag(_On):
    def setUp(self):
        super().setUp()
        from yvsai.tools.registry import registry

        self.reg = registry
        for name in ("rag_enabled", "retrievers"):
            self.addCleanup(setattr, registry, name, getattr(registry, name))
        registry.rag_enabled = False
        registry.retrievers = []
        self.root = Path(tempfile.mkdtemp())
        for d in ("docs", "data", ".hidden"):
            (self.root / d).mkdir()
        (self.root / "notes.md").write_text("x")

    def test_bare_opens_the_folder_field(self):
        run("rag", self.app())
        rows = self.grid()
        self.row_with(rows, "┌╴Retrieval╶")
        self.row_with(rows, "Off")

    def test_folders_complete_as_they_are_typed(self):
        run("rag", self.app())
        press(self.sc, f"{self.root}/d")
        text = self.text()
        self.assertIn(f"{self.root}/docs/", text)
        self.assertIn(f"{self.root}/data/", text)
        self.assertNotIn("notes.md", text)
        self.assertNotIn(".hidden", text)

    def test_a_completion_says_nothing_every_row_would_say(self):
        """Every completion is a folder, so a word saying so beside each one is
        a column of the same word."""
        run("rag", self.app())
        press(self.sc, f"{self.root}/d")
        row = self.row_with(self.grid(), f"{self.root}/docs/")
        self.assertNotIn("folder", row.split(f"{self.root}/docs/", 1)[1])

    def test_a_folder_sends_the_typed_line(self):
        run("rag", self.app())
        press(self.sc, f"{self.root}/docs", "enter")
        self.assertEqual(self.sent, [f"/rag {self.root}/docs"])

    def test_a_file_is_not_a_folder(self):
        run("rag", self.app())
        press(self.sc, f"{self.root}/notes.md", "enter")
        self.assertEqual(self.sent, [])
        self.row_with(self.grid(), "not a folder")

    def test_on_offers_off_under_the_field(self):
        self.reg.rag_enabled = True
        self.reg.retrievers = [NS(folder=self.root / "docs")]
        run("rag", self.app())
        self.row_with(self.grid(), str(self.root / "docs"))
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent, ["/rag off"])


class TheRagWithNoScreen(_Printed, _On):
    def test_bare_prints_the_state(self):
        from yvsai.tools.registry import registry

        self.addCleanup(setattr, registry, "rag_enabled", registry.rag_enabled)
        registry.rag_enabled = False
        out = self.capture()
        app, opened = self.phone()
        run("rag", app)
        self.assertEqual(opened, [])
        self.assertIn("rag off — /rag <folder> to index one", out.getvalue())


# -- every dialog: its lines, its frame ------------------------------------

MINE = (
    "mode",
    "tools",
    "advisor",
    "auto-learn",
    "sudo",
    "perms",
    "lessons",
    "jobs",
    "remember",
    "reject",
    "rag",
)


def every_line(rows) -> list[str]:
    """Every line a list of rows can send, down through their pages."""
    out = []
    for r in rows:
        for act in r.acts:
            out.append(act[1]())
        if r.page is not None:
            for _tab, sub in r.page().tabs:
                out += every_line(sub)
        if r.line is None or r.keep is not None:
            continue
        if r.kind == D.TOGGLE:
            vals = [True, False]
        elif r.kind in (D.PICK, D.ACTION):
            vals = [r.key]
        elif r.kind == D.TEXT:
            vals = ["a b"]
        else:
            vals = list(r.values)
        for v in vals:
            line = r.line(v)
            if line:
                out.append(line)
    return out


class EveryDialog(Fixtures, _On):
    def open(self, name):
        _plan(self)
        with mock.patch(
            "yvsai.commands.advisor._provider_models", lambda _a: ["p:a"]
        ):
            run(name, self.fixture_app())
        self.assertTrue(self.sc.dialog.is_open, name)

    def test_every_line_is_a_command_that_opens_nothing(self):
        for name in MINE:
            with self.subTest(command=name):
                self.open(name)
                spec = self.sc.dialog.spec
                lines = []
                for _tab, rows in spec.tabs:
                    lines += every_line(rows)
                if spec.field is not None:
                    lines.append(spec.field.line("a b"))
                self.sc.dialog.close()
                self.assertTrue(lines, name)
                for line in lines:
                    cmd = commands.named(line)
                    self.assertIsNotNone(cmd, line)
                    self.assertFalse(commands.opens_dialog(line), line)
                    arg = line.split(None, 1)[1] if " " in line else ""
                    canon, _a, known = commands.resolve(cmd, arg)
                    self.assertTrue(known, line)
                    if cmd.verbs and not cmd.free:
                        self.assertIsNotNone(canon, line)

    def test_marked_as_dialogs(self):
        for name in MINE:
            self.assertTrue(commands.get(name).dialog, name)

    def check_frame(self, name):
        rows = self.grid()
        text = "\n".join(rows)
        self.assertNotIn("too small", text.lower(), name)
        for r in rows:
            if r.startswith("│"):
                self.assertEqual(r.rstrip()[-1], "│", f"{name}: {r}")

    def test_at_eighty_and_a_hundred_and_twenty(self):
        for cols, rows in ((80, 24), (120, 30)):
            for name in MINE:
                with self.subTest(command=name, cols=cols):
                    self.cols, self.rows = cols, rows
                    self.open(name)
                    self.check_frame(name)
                    if self.sc.dialog.current() is not None and (
                        self.sc.dialog.current().page is not None
                    ):
                        press(self.sc, "enter")
                        self.check_frame(name)
                    self.sc.dialog.close()

    def test_at_sixty_by_fourteen(self):
        self.cols, self.rows = 60, 14
        for name in MINE:
            with self.subTest(command=name):
                self.open(name)
                self.check_frame(name)
                self.sc.dialog.close()
