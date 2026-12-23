"""`/screen`, its two cards, and the refusal every screen tool asks first."""

from __future__ import annotations

import inspect
import os
import re
import shutil
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import replhooks
from tests import screenrig
from tests.test_screen_act import keep_approvals, restore_hooks, standard
from yvsai import commands
from yvsai.commands import screen as screen_cmd
from yvsai.core import backend, trace
from yvsai.core.screen import consent, guard, private
from yvsai.core.session import Session
from yvsai.tools import permissions
from yvsai.tools.screen import SCREEN_TOOLS, _ScreenTool
from yvsai.ui import theme

SRC = Path(__file__).resolve().parents[1] / "src" / "yvsai"

FENCE_REFUSAL = (
    "BLOCKED: the private screen is not fully fenced on this machine. Ask "
    "the user to type /screen private on — they are shown what that means "
    "and say yes or no."
)
SHARE_REFUSAL = (
    "BLOCKED: this screen is not fenced, so what is on it could be the "
    "user's own files, and it would go to a hosted model. Ask the user to "
    "type /screen private on."
)
VENDORS = (
    "claude",
    "anthropic",
    "openai",
    "gpt",
    "gemini",
    "google",
    "llama",
    "qwen",
    "mistral",
    "deepseek",
)


def keep_agreements(test: unittest.TestCase) -> None:
    """`consent` is process-wide: start with nothing agreed, and put back what
    was there."""
    test.addCleanup(setattr, consent, "carded", consent.carded)
    test.addCleanup(setattr, consent, "shared", consent.shared)
    consent.carded = ""
    consent.shared = False


def stand_in(test, state="", alive=False, ending=False):
    """The process's one screen, as `refusal` and the view read it."""
    s = SimpleNamespace(
        alive=alive,
        ending=ending,
        state=state,
        number=7,
        started_once=alive,
        display=None,
        stopped=0,
    )

    def stop():
        s.stopped += 1
        s.alive = False

    s.stop = stop
    p = mock.patch.object(private, "_current", s)
    p.start()
    test.addCleanup(p.stop)
    return s


def forced(test, state):
    cm = screenrig.force(state)
    cm.__enter__()
    test.addCleanup(cm.__exit__, None, None, None)


def carded(test, state="no_namespace"):
    """A machine in `state` whose card was answered yes earlier in the session."""
    forced(test, state)
    consent.carded = state


class Cards:
    """`Screen.ask_approval`, answering from a list and keeping each ask."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked: list[tuple[str, str]] = []

        self.panels: list[tuple[str, str, bool]] = []
        self._aside = None

    def ask_approval(self, what, why):
        self.asked.append((what, why))
        return self.answers.pop(0) if self.answers else "deny"

    def show_aside(self, title, text, rows=0, wrap=True):
        self.panels.append((title, text, wrap))
        self._aside = object()


def app(*answers, remote=None, screen=True, screened=False):
    """What `/screen` reads off the app: a theme, a screen to put cards on, the
    hosted endpoint, the conversation's mark, and the real `_share_card`."""
    a = SimpleNamespace(
        t=theme.get(theme.DEFAULT),
        screen=Cards(*answers) if screen else None,
        remote=SimpleNamespace(name=remote) if remote else None,
        _screened=screened,
    )
    a._share_card = types.MethodType(Session._share_card, a)
    return a


def run(a, arg: str) -> list[str]:
    """What the command said stripped, blanks dropped."""
    out = commands.capture(screen_cmd.cmd_screen, a, arg)
    for _title, text, _wrap in getattr(a.screen, "panels", []):
        out += text.split("\n")
    return [ln.strip() for ln in out if ln.strip()]


def panel(state, remote=None) -> list[str]:
    """The bare view with no screen running, the machine in `state`."""
    with screenrig.force(state):
        with mock.patch.object(
            private,
            "_current",
            SimpleNamespace(alive=False, ending=False, state=""),
        ):
            return run(app(remote=remote), "")


class Traced:
    """Collect `trace.event("screen_switch", …)` rows."""

    def __init__(self, test):
        self.rows: list[dict] = []
        real = trace.event

        def event(kind, **fields):
            if kind == "screen_switch":
                self.rows.append(fields)
            else:
                real(kind, **fields)

        p = mock.patch.object(trace, "event", event)
        p.start()
        test.addCleanup(p.stop)


# -- the refusal --------------------------------------------------------------


class TheRefusal(unittest.TestCase):
    def setUp(self):
        keep_agreements(self)
        stand_in(self)

    def test_a_fenced_screen_needs_nothing(self):
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        forced(self, "fenced")
        self.assertIsNone(consent.refusal(False))
        self.assertIsNone(consent.refusal(True))

    def test_the_sandbox_setting_is_no_part_of_the_question(self):
        """The screen is fenced whatever the setting says now, so off asks what
        the machine's own state asks."""
        from yvsai.core import sandbox

        for state in screenrig.buildable():
            with self.subTest(state), screenrig.force(state):
                consent.carded, consent.shared = "", False
                want = (consent.refusal(False), consent.refusal(True))
                sandbox.configure("off", "", "deny")
                self.assertEqual(consent.judged(), (state, False))
                self.assertEqual(
                    (consent.refusal(False), consent.refusal(True)), want
                )

    def test_unsealed_and_no_namespace_need_their_card(self):
        for state in ("unsealed", "no_namespace"):
            with self.subTest(state), screenrig.force(state):
                consent.carded, consent.shared = "", False
                self.assertEqual(consent.refusal(False), FENCE_REFUSAL)
                self.assertEqual(consent.refusal(True), FENCE_REFUSAL)
                consent.carded = state
                self.assertIsNone(consent.refusal(False))
                self.assertEqual(consent.refusal(True), SHARE_REFUSAL)
                consent.shared = True
                self.assertIsNone(consent.refusal(True))

    def test_the_opt_in_alone_does_not_answer_the_card(self):
        forced(self, "unsealed")
        consent.shared = True
        self.assertEqual(consent.refusal(False), FENCE_REFUSAL)

    def test_each_refusal_names_the_command_and_no_model(self):
        for text in (FENCE_REFUSAL, SHARE_REFUSAL):
            self.assertTrue(text.startswith("BLOCKED:"))
            self.assertIn("/screen private on", text)
            for word in VENDORS:
                self.assertNotIn(word, text.lower())


class TheRunningScreenIsJudged(unittest.TestCase):
    def setUp(self):
        keep_agreements(self)
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")

    def test_built_unsealed_then_the_setting_fenced_is_still_unsealed(self):
        stand_in(self, "unsealed", alive=True)
        forced(self, "fenced")
        self.assertEqual(consent.refusal(False), FENCE_REFUSAL)
        consent.carded = "unsealed"
        self.assertIsNone(consent.refusal(False))
        self.assertEqual(consent.refusal(True), SHARE_REFUSAL)
        self.assertTrue(consent.protected())
        self.assertTrue(guard.asks("destroy", private.fully_fenced()))

    def test_built_fenced_then_the_fence_lost_is_still_fenced(self):
        stand_in(self, "fenced", alive=True)
        forced(self, "no_namespace")
        self.assertIsNone(consent.refusal(True))
        self.assertFalse(consent.protected())
        self.assertFalse(guard.asks("destroy", private.fully_fenced()))

    def test_a_screen_being_ended_is_judged_by_what_it_was_built_as(self):
        stand_in(self, "no_namespace", alive=False, ending=True)
        forced(self, "fenced")
        self.assertEqual(consent.refusal(False), FENCE_REFUSAL)

    def test_once_it_has_ended_today_is_judged(self):
        stand_in(self, "no_namespace", alive=False, ending=False)
        forced(self, "fenced")
        self.assertIsNone(consent.refusal(True))


class AHostedConversationIsNeverMarkedUnagreed(unittest.TestCase):
    """The last-resort check on a marked hosted conversation runs once per
    turn, and rests on this: no screen tool can mark a conversation mid-turn
    while its model is hosted and nobody agreed to share."""

    ARGS = {
        "screen_act": {"act": "press", "element": "e1"},
        "screen_open": {"command": "true"},
    }

    def setUp(self):
        keep_agreements(self)
        restore_hooks(self)
        keep_approvals(self)
        p = mock.patch.object(backend, "is_local", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.marks: list = []
        _ScreenTool.hosted_hook = staticmethod(lambda: True)
        _ScreenTool.mark_hook = staticmethod(lambda: self.marks.append(1))
        self.s, self.t, self.d = standard(self)
        self.s.state = "unsealed"
        self.s.start = lambda: None
        self.s.spawn = mock.Mock(side_effect=RuntimeError("stand-in"))
        # And the act's stand-in has no exits for a look to read.
        self.s.exited = lambda: []
        consent.carded = "unsealed"

    def test_every_tool_refuses_before_its_mark(self):
        for tool in SCREEN_TOOLS:
            with self.subTest(tool.name):
                out = type(tool)().run(**self.ARGS.get(tool.name, {}))
                self.assertEqual(out, SHARE_REFUSAL)
        self.assertEqual(self.marks, [])
        self.assertEqual(self.t.pressed, [])
        self.assertEqual(self.d.calls, [])

    def test_the_control_with_the_opt_in_each_tool_marks(self):
        consent.shared = True
        for tool in SCREEN_TOOLS:
            with self.subTest(tool.name):
                before = len(self.marks)
                fresh = type(tool)()
                fresh.approval_hook = lambda *a, **k: "once"
                out = fresh.run(**self.ARGS.get(tool.name, {}))
                self.assertNotEqual(out, SHARE_REFUSAL)
                self.assertEqual(len(self.marks), before + 1, out)


# -- the command --------------------------------------------------------------


class TheCommand(unittest.TestCase):
    def setUp(self):
        keep_agreements(self)

    def test_it_is_declared_as_a_live_view_with_its_verbs(self):
        cmd = commands.get("screen")
        self.assertIsNotNone(cmd)
        self.assertEqual(
            list(cmd.verbs), ["private", "watch", "install", "status"]
        )
        self.assertTrue(cmd.view)
        self.assertTrue(cmd.live)
        self.assertEqual(cmd.group, "tools")

    def test_bare_shows_the_state_in_its_own_words(self):
        cases = [
            ("unsealed", "not sealed"),
            ("no_namespace", "not fenced"),
        ]
        if "fenced" in screenrig.buildable():
            cases.append(("fenced", "fenced —"))
        for state, phrase in cases:
            with self.subTest(state):
                self.assertTrue(panel(state)[0].startswith(phrase))

    def test_the_lines_are_the_briefs(self):
        self.assertEqual(
            panel("unsealed")[0],
            "not sealed — fenced for files; a program on it could open "
            "your display",
        )
        if "fenced" in screenrig.buildable():
            self.assertEqual(
                panel("fenced")[:2],
                [
                    "fenced — a program on it cannot open your display",
                    "it can reach this folder, the sandbox's lists and the "
                    "network",
                ],
            )


class TheFencedLineClaimsNoMoreThanTheFence(unittest.TestCase):
    """The fenced line said "files, sockets and your display are closed to it",
    while the working directory is bound into the fence, the read set is
    readable and the network is open."""

    # What the panel leaves a row at 80 columns: `Screen._aside_fragments`
    # insets 3 a side, `show_aside` keeps 4 more for the gutter.
    AT_80 = 80 - 2 * 3 - 4

    def rows(self, setting):
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        with screenrig.force("fenced"):
            from yvsai.core import sandbox

            sandbox.configure(setting, "", "deny")
            self.assertEqual(private.state(), "fenced")  # the control
            with mock.patch.object(
                private,
                "_current",
                SimpleNamespace(alive=False, ending=False, state=""),
            ):
                return run(app(), "")

    def check(self, setting):
        rows = self.rows(setting)
        head, reach = rows[0], rows[1]
        self.assertTrue(head.startswith("fenced — "), head)
        self.assertIn("cannot open your display", head)
        said = " ".join((head, reach))
        for word in ("files", "sockets", "closed"):
            self.assertNotIn(word, said)
        self.assertIn("this folder", reach)
        self.assertIn("network", reach)
        for row in (head, reach):
            self.assertLessEqual(len(row), self.AT_80, row)

    def test_under_workspace(self):
        self.check("workspace")

    def test_under_readonly(self):
        self.check("readonly")

    def test_no_other_state_carries_the_reach_row(self):
        for state in ("unsealed", "no_namespace"):
            with self.subTest(state):
                self.assertNotIn(
                    "it can reach this folder", " ".join(panel(state))
                )

    def test_no_bubblewrap_says_it_is_not_installed_and_how(self):
        with screenrig.path_without("bwrap"):
            line = panel("no_namespace")[0]
        self.assertTrue(
            line.startswith("not fenced — bubblewrap is not installed ("),
            line,
        )
        self.assertIn("bubblewrap", line[len("not fenced — bubblewrap") :])

    def test_bubblewrap_that_cannot_make_a_namespace_is_not_called_missing(
        self,
    ):
        # The card's own distinction (`private._NO_USERNS_CARD`):
        # telling a machine to install what it has is a false sentence.
        screenrig.need("bwrap")
        line = panel("no_namespace")[0]
        self.assertTrue(line.startswith("not fenced — "), line)
        self.assertNotIn("not installed", line)

    def test_only_the_fenced_state_is_called_fenced(self):
        for state in ("unsealed", "no_namespace"):
            for remote in (None, "somewhere"):
                with self.subTest(state, remote=remote):
                    for line in panel(state, remote):
                        self.assertNotRegex(line, r"^fenced\b")

    def test_running_or_not_and_the_display(self):
        stand_in(self, "no_namespace", alive=True)
        with screenrig.force("no_namespace"):
            lines = run(app(), "")
        self.assertIn("running on display :7", lines)
        self.assertIn("not running", panel("no_namespace"))

    def test_a_running_screen_built_unfenced_under_a_fence_says_so(self):
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        stand_in(self, "unsealed", alive=True)
        with screenrig.force("fenced"):
            lines = run(app(), "")
        self.assertTrue(lines[0].startswith("not sealed"), lines)
        self.assertIn(
            "started before this machine could fence it — /screen private "
            "off, and the next one starts fenced.",
            lines,
        )

    def test_a_running_fenced_screen_on_a_machine_since_unfenced_says_so(
        self,
    ):
        stand_in(self, "fenced", alive=True)
        with screenrig.force("no_namespace"):
            lines = run(app(), "")
        self.assertTrue(lines[0].startswith("fenced —"), lines)
        self.assertTrue(
            any("still fenced until it stops" in ln for ln in lines), lines
        )

    def test_the_agreements_are_said_only_where_they_mean_something(self):
        if "fenced" in screenrig.buildable():
            for remote in (None, "somewhere"):
                rows = panel("fenced", remote=remote)
                self.assertFalse(any("agreed" in ln for ln in rows), rows)
        hosted = panel("no_namespace", remote="somewhere")
        self.assertTrue(
            any("not agreed" in ln and "somewhere" in ln for ln in hosted),
            hosted,
        )
        consent.carded = "unsealed"
        consent.shared = True
        agreed = panel("unsealed", remote="somewhere")
        self.assertTrue(any("agreed to the card" in ln for ln in agreed))
        self.assertTrue(
            any(
                ln.startswith("agreed") and "somewhere" in ln for ln in agreed
            ),
            agreed,
        )

    def test_a_fenced_screen_under_a_provider_says_where_its_text_goes(self):
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        line = (
            "what the model reads from it — text and pictures — goes to "
            "somewhere like anything else it reads"
        )
        self.assertIn(line, panel("fenced", remote="somewhere"))
        self.assertNotIn(line, panel("fenced"))

    def test_what_is_missing_is_named_with_its_install_command(self):
        with mock.patch.object(
            private, "missing", return_value=[("Xvfb", "sudo apt install x")]
        ):
            lines = panel("no_namespace")
        self.assertTrue(
            any("Xvfb" in ln and "sudo apt install x" in ln for ln in lines),
            lines,
        )

    def test_each_line_is_one_panel_row_cropped_and_never_wrapped(self):
        """The rows go to the panel whole, with `wrap=False`, so the panel
        crops each in cells."""
        from yvsai.ui import render

        self.addCleanup(render.set_width_hook, render._width_hook)
        long_line = (
            "not sealed — fenced for files; a program on it could open "
            "your display"
        )
        for cols in (60, 80):
            with self.subTest(cols=cols):
                render.set_width_hook(lambda c=cols: c)
                a = app(remote="somewhere")
                with screenrig.force("unsealed"):
                    with mock.patch.object(
                        private,
                        "_current",
                        SimpleNamespace(alive=False, ending=False, state=""),
                    ):
                        printed = commands.capture(
                            screen_cmd.cmd_screen, a, ""
                        )
                self.assertEqual([ln for ln in printed if ln.strip()], [])
                ((title, text, wrap),) = a.screen.panels
                self.assertEqual(title, "screen")
                self.assertFalse(wrap)
                rows = text.split("\n")
                self.assertEqual(rows[0], long_line)
                self.assertIn(
                    "not agreed to send what it shows to somewhere — "
                    "/screen private on asks",
                    rows,
                )

    def test_the_view_means_nothing_in_colour_alone(self):
        for state in ("unsealed", "no_namespace"):
            self.assertIn("not ", panel(state)[0])


class PrivateOn(unittest.TestCase):
    def setUp(self):
        keep_agreements(self)
        self.trace = Traced(self)
        stand_in(self)

    def test_private_on_asks_the_card_and_a_no_is_not_done(self):
        forced(self, "unsealed")
        a = app("deny")
        out = run(a, "private on")
        self.assertEqual(len(a.screen.asked), 1)
        what, why = a.screen.asked[0]
        # The card rides the command slot, which wraps; the description
        # slot is one cropped row (`Screen._approval_fragments`).
        self.assertEqual(why, "run the private screen")
        self.assertEqual(" ".join(what.split()), private.card())
        self.assertFalse(consent.carded)
        self.assertIn("not done", out)
        self.assertEqual(
            self.trace.rows,
            [{"state": "unsealed", "card": "fence", "answer": "denied"}],
        )

    def test_a_yes_is_the_card_for_this_session(self):
        forced(self, "unsealed")
        a = app("once")
        out = run(a, "private on")
        self.assertEqual(consent.carded, "unsealed")
        self.assertFalse(consent.shared)
        self.assertEqual(
            out, ["private screen: not sealed — agreed for this session"]
        )
        self.assertEqual(self.trace.rows[0]["answer"], "approved")

    def test_nobody_answering_is_not_a_no(self):
        forced(self, "no_namespace")
        a = app(permissions.UNANSWERED)
        out = run(a, "private on")
        self.assertFalse(consent.carded)
        self.assertIn("not done", out)
        self.assertEqual(self.trace.rows[0]["answer"], "unanswered")

    def test_private_on_under_a_provider_asks_the_opt_in_as_well(self):
        forced(self, "unsealed")
        a = app("once", "once", remote="somewhere")
        out = run(a, "private on")
        self.assertEqual(len(a.screen.asked), 2)
        self.assertEqual(a.screen.asked[0][1], "run the private screen")
        self.assertIn("somewhere", a.screen.asked[1][0])
        self.assertEqual(consent.carded, "unsealed")
        self.assertTrue(consent.shared)
        self.assertEqual(
            [r["card"] for r in self.trace.rows], ["fence", "share"]
        )
        self.assertTrue(out[-1].startswith("private screen: not sealed"))

    def test_the_opt_in_is_asked_ahead_of_any_look(self):
        """From this command the opt-in comes before the screen is looked at,
        so it is asked as an agreement ahead (`ahead=True`) rather than about a
        look that has not happened."""
        carded(self)
        a = app("once", remote="somewhere")
        real, calls = a._share_card, []

        def spy(*args, **kw):
            calls.append((args, kw))
            return real(*args, **kw)

        a._share_card = spy
        run(a, "private on")
        ((args, kw),) = calls
        self.assertEqual(args, ("somewhere",))
        self.assertIs(kw.get("ahead"), True)
        self.assertNotIn("somewhere", kw.get("then") or "somewhere")

    def spied(self, a):
        real, calls = a._share_card, []

        def spy(*args, **kw):
            calls.append((args, kw))
            return real(*args, **kw)

        a._share_card = spy
        return calls

    def test_a_conversation_that_has_looked_is_asked_the_has_looked_card(
        self,
    ):
        """A marked conversation is asked whether what it HOLDS may go, because
        a yes releases it."""
        carded(self)
        a = app("deny", remote="somewhere", screened=True)
        calls = self.spied(a)
        run(a, "private on")
        ((_args, kw),) = calls
        self.assertIs(kw.get("ahead"), False)

    def test_a_mark_that_cannot_be_read_is_asked_as_looked(self):
        carded(self)
        a = app("deny", remote="somewhere")
        del a._screened
        calls = self.spied(a)
        run(a, "private on")
        ((_args, kw),) = calls
        self.assertIs(kw.get("ahead"), False)

    def test_a_no_at_the_second_card_undoes_the_first(self):
        forced(self, "no_namespace")
        a = app("once", "deny", remote="somewhere")
        out = run(a, "private on")
        self.assertEqual(len(a.screen.asked), 2)
        self.assertFalse(consent.carded)
        self.assertFalse(consent.shared)
        self.assertTrue(any("not done" in ln for ln in out), out)
        self.assertFalse(any(ln.startswith("private screen:") for ln in out))

    def test_a_refused_opt_in_says_nothing_false_and_names_no_provider(self):
        """The receipt reaches the model."""
        carded(self)
        for answer in ("deny", permissions.UNANSWERED):
            with self.subTest(answer):
                a = app(answer, remote="somewhere")
                out = run(a, "private on")
                self.assertEqual(len(a.screen.asked), 1)
                self.assertFalse(consent.shared)
                text = " ".join(out)
                self.assertNotIn("somewhere", text)
                self.assertNotIn("sent", text)
                self.assertEqual(sum("not done" in ln for ln in out), 1, out)
        a = app("once", remote="somewhere")
        self.assertEqual(
            run(a, "private on"),
            ["private screen: not fenced — agreed for this session"],
        )

    def test_in_the_fenced_state_private_on_asks_nothing(self):
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        forced(self, "fenced")
        a = app(remote="somewhere")
        out = run(a, "private on")
        self.assertEqual(a.screen.asked, [])
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("private screen: fenced"), out)
        self.assertFalse(consent.carded)

    def test_with_the_card_agreed_a_local_model_is_asked_nothing(self):
        carded(self)
        a = app()
        out = run(a, "private on")
        self.assertEqual(a.screen.asked, [])
        self.assertTrue(out[0].startswith("private screen: not fenced"), out)

    def test_with_the_card_agreed_a_provider_asks_the_opt_in_only(self):
        carded(self)
        a = app("once", remote="somewhere")
        out = run(a, "private on")
        self.assertEqual(len(a.screen.asked), 1)
        self.assertIn("somewhere", a.screen.asked[0][0])
        self.assertTrue(consent.shared)
        self.assertTrue(out[-1].startswith("private screen: not fenced"))

    def test_with_no_screen_it_is_not_done(self):
        forced(self, "unsealed")
        a = app(screen=False)
        out = run(a, "private on")
        self.assertFalse(consent.carded)
        self.assertTrue(any("not done" in ln for ln in out), out)
        self.assertEqual(self.trace.rows[0]["answer"], "unanswered")

    def test_a_running_screen_is_the_one_asked_about(self):
        """Agreements reset by /new while a screen ran: the card is about THAT
        screen's state, not about what a new one would be."""
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        stand_in(self, "unsealed", alive=True)
        forced(self, "fenced")
        a = app("once")
        run(a, "private on")
        self.assertEqual(len(a.screen.asked), 1)
        why = " ".join(a.screen.asked[0][0].split())
        self.assertIn("already running", why)
        self.assertIn("not sealed from your real display", why)
        self.assertNotIn("because", why)
        self.assertEqual(consent.carded, "unsealed")
        self.assertEqual(self.trace.rows[0]["state"], "unsealed")

    def test_private_on_starts_nothing(self):
        forced(self, "no_namespace")
        with mock.patch.object(private.Private, "start") as start:
            run(app("once"), "private on")
        self.assertEqual(consent.carded, "no_namespace")
        start.assert_not_called()


class TheCauseIsSaidWhereItWasChecked(unittest.TestCase):
    def setUp(self):
        keep_agreements(self)
        self.trace = Traced(self)

    def test_the_view_names_the_kernel_under_an_old_abi(self):
        rows = panel("unsealed")
        with screenrig.force("unsealed"):
            today = private.cause_rows(private.causes())
        self.assertEqual(rows[1 : 1 + len(today)], today)
        self.assertIn("abstract-socket scope", rows[1])
        self.assertTrue(rows[1].startswith("because "))

    def test_the_card_before_a_start_names_todays_cause(self):
        stand_in(self)
        forced(self, "unsealed")
        a = app("deny")
        run(a, "private on")
        what = " ".join(a.screen.asked[0][0].split())
        self.assertIn("Not sealed because", what)
        self.assertIn("abstract-socket scope", what)

    def test_a_running_screen_names_its_own_cause_not_todays(self):
        s = stand_in(self, "unsealed", alive=True)
        s.causes = (("display", "/tmp", "/tmp/.X11-unix"),)
        forced(self, "unsealed")  # today's cause would be the kernel
        a = app("deny")
        run(a, "private on")
        what = " ".join(a.screen.asked[0][0].split())
        self.assertIn("/tmp is laid into it", what)
        self.assertNotIn("abstract-socket", what)
        rows = run(app(), "")
        self.assertIn(
            "because /tmp is laid in and reaches /tmp/.X11-unix", rows
        )
        self.assertFalse(any("abstract-socket" in r for r in rows), rows)

    def test_a_running_screen_with_no_causes_names_none(self):
        stand_in(self, "unsealed", alive=True)
        forced(self, "unsealed")
        a = app("deny")
        run(a, "private on")
        what = " ".join(a.screen.asked[0][0].split())
        self.assertNotIn("because", what)
        self.assertEqual(
            what,
            "About the private screen already running: "
            + private._UNSEALED_CARD,
        )
        rows = run(app(), "")
        self.assertFalse(any(r.startswith("because") for r in rows), rows)

    def test_no_other_state_has_a_because_row(self):
        for state in ("fenced", "no_namespace"):
            if state not in screenrig.buildable():
                continue
            with self.subTest(state):
                self.assertFalse(
                    any(r.startswith("because") for r in panel(state))
                )


class TheCardFitsAtEighty(unittest.TestCase):
    """The card is drawn by `Screen._approval_fragments`, a fixed window that
    crops in cells."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        import tempfile

        from yvsai.ui.screen import Screen, Transcript

        keep_agreements(self)
        Traced(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        self.screen.width = lambda: 80
        self.screen.height = lambda: 40

    def drawn(self, causes, running=False):
        """The card `/screen private on` puts up, drawn at 80."""
        s = stand_in(self, "unsealed" if running else "", alive=running)
        s.causes = causes
        asked = []

        def ask(what, why):
            asked.append((what, why))
            self.screen._appr = {
                "command": what,
                "description": why,
                "asker": None,
            }
            self.screen._appr_index = 0
            return "deny"

        self.screen.ask_approval = ask
        a = app()
        a.screen = self.screen
        commands.capture(screen_cmd.cmd_screen, a, "private on")
        self.assertEqual(len(asked), 1)
        drawn = self.screen._approval_fragments()
        rows = "".join(t for _c, t in drawn).split("\n")
        return asked[0][0], rows

    def check(self, text, rows):
        from yvsai.ui.render import visible_len

        for r in rows:
            self.assertLessEqual(visible_len(r), 80, r)
        body = " ".join(" ".join(r.strip("│ ").split()) for r in rows)
        self.assertNotIn("more line", body)
        for word in text.split():
            self.assertIn(word, body)
        # The whole question, in order, ending where the card ends.
        self.assertIn(text, body)

    def test_each_cause_fits_before_a_start(self):
        if "unsealed" not in screenrig.buildable():
            self.skipTest("this machine cannot build an unsealed screen")
        forced(self, "unsealed")
        text, rows = self.drawn(())
        self.check(" ".join(text.split()), rows)

    def test_a_long_path_cause_fits(self):
        forced(self, "unsealed")
        causes = (
            ("kernel", "", ""),
            ("display", "/tmp/" + "a-long-name/" * 5, "/tmp/.X11-unix"),
            ("session", "/run/user/1000", "/run/user/1000"),
        )
        text, rows = self.drawn(causes, running=True)
        self.check(" ".join(text.split()), rows)

    def test_the_no_namespace_cards_fit_too(self):
        forced(self, "no_namespace")
        with screenrig.path_without("bwrap"):
            text, rows = self.drawn(())
        self.assertIn("not installed", text)
        self.check(" ".join(text.split()), rows)
        if shutil.which("bwrap"):
            text, rows = self.drawn(())
            self.assertIn("namespace", text)
            self.check(" ".join(text.split()), rows)


class TheAgreementIsForItsState(unittest.TestCase):
    """`consent.carded` holds the state whose card got the yes."""

    def setUp(self):
        keep_agreements(self)
        self.trace = Traced(self)

    def test_a_yes_to_unsealed_does_not_cover_no_namespace(self):
        stand_in(self)
        consent.carded = "unsealed"
        with screenrig.force("no_namespace"):
            self.assertEqual(consent.refusal(False), FENCE_REFUSAL)

    def test_a_yes_to_no_namespace_does_not_cover_unsealed(self):
        stand_in(self)
        consent.carded = "no_namespace"
        with screenrig.force("unsealed"):
            self.assertEqual(consent.refusal(False), FENCE_REFUSAL)

    def test_the_same_state_is_covered(self):
        stand_in(self)
        for state in ("unsealed", "no_namespace"):
            with self.subTest(state), screenrig.force(state):
                consent.carded = state
                self.assertIsNone(consent.refusal(False))

    def test_the_running_screens_state_is_the_one_compared(self):
        stand_in(self, "no_namespace", alive=True)
        consent.carded = "unsealed"
        with screenrig.force("unsealed"):
            self.assertEqual(consent.refusal(False), FENCE_REFUSAL)

    def test_a_state_that_changed_while_the_card_was_up_records_nothing(
        self,
    ):
        stand_in(self)
        cm = screenrig.force("unsealed")
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        a = app()
        swapped = []

        def answer(what, why):
            # The machine changes while the user reads the card.
            # `force` puts this variable back when the test ends.
            os.environ["YVSAI_SANDBOX_FORCE_NO_BWRAP"] = "1"
            swapped.append(" ".join(what.split()))
            return "once"

        a.screen.ask_approval = answer
        out = run(a, "private on")
        self.assertEqual(len(swapped), 1)
        self.assertIn("not sealed from your real display", swapped[0])
        self.assertEqual(consent.carded, "")
        self.assertTrue(
            any("changed while the card was up" in ln for ln in out), out
        )
        self.assertFalse(any(ln.startswith("private screen:") for ln in out))

    def test_a_state_that_changed_during_the_second_card_records_neither(
        self,
    ):
        stand_in(self)
        cm = screenrig.force("unsealed")
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        consent.carded = "no_namespace"
        a = app(remote="somewhere")
        asked = []

        def answer(what, why):
            asked.append(what)
            if len(asked) == 2:
                os.environ["YVSAI_SANDBOX_FORCE_NO_BWRAP"] = "1"
            return "once"

        a.screen.ask_approval = answer
        out = run(a, "private on")
        self.assertEqual(len(asked), 2)
        self.assertEqual(consent.carded, "no_namespace")
        self.assertFalse(consent.shared)
        self.assertTrue(any("nothing was agreed" in ln for ln in out), out)
        self.assertFalse(any(ln.startswith("private screen:") for ln in out))

    def test_the_view_prints_only_a_known_state_word(self):
        consent.carded = True
        lines = panel("no_namespace")
        self.assertFalse(any("True" in ln for ln in lines), lines)

    def test_a_no_at_the_second_card_keeps_the_previous_word(self):
        stand_in(self)
        consent.carded = "no_namespace"
        with screenrig.force("unsealed"):
            a = app("once", "deny", remote="somewhere")
            run(a, "private on")
        self.assertEqual(len(a.screen.asked), 2)
        self.assertEqual(consent.carded, "no_namespace")

    def test_the_view_names_the_state_agreed_to_when_it_differs(self):
        consent.carded = "unsealed"
        lines = panel("no_namespace")
        self.assertTrue(
            any(
                "agreed to the card for a not sealed screen" in ln
                for ln in lines
            ),
            lines,
        )
        self.assertFalse(
            any(ln == "agreed to the card for this session" for ln in lines)
        )


class PrivateOff(unittest.TestCase):
    def setUp(self):
        keep_agreements(self)

    def test_private_off_stops_the_screen_and_forgets_the_card(self):
        s = stand_in(self, "unsealed", alive=True)
        consent.carded = "unsealed"
        consent.shared = True
        out = run(app(), "private off")
        self.assertEqual(s.stopped, 1)
        self.assertEqual(consent.carded, "")
        # The conversation still holds what it saw: the opt-in is about
        # the conversation, not the screen.
        self.assertTrue(consent.shared)
        self.assertEqual(out, ["private screen stopped"])

    def test_with_nothing_running_it_says_so(self):
        stand_in(self)
        out = run(app(), "private off")
        self.assertEqual(out, ["no private screen was running"])

    def test_anything_else_after_private_is_an_error(self):
        stand_in(self)
        out = run(app(), "private maybe")
        self.assertTrue(any("on" in ln and "off" in ln for ln in out), out)
        self.assertFalse(consent.carded)


class NoToolCanAnswerTheCard(unittest.TestCase):
    def test_only_the_command_sets_the_card(self):
        """A tripwire, not a proof."""
        forms = (
            r"consent\.carded\s*=(?!=)\s*(?!False\b|\"\"|'')",
            r"setattr\(\s*consent\s*,\s*[\"']carded[\"']\s*,"
            r"\s*(?!False\b|\"\"|'')",
        )
        hits = []
        for path in SRC.rglob("*.py"):
            text = path.read_text()
            rel = str(path.relative_to(SRC))
            if any(re.search(f, text) for f in forms):
                hits.append(rel)
            if rel != "core/screen/consent.py" and re.search(
                r"\bglobal\b[^\n]*\bcarded\b", text
            ):
                hits.append(rel)
        self.assertEqual(hits, ["commands/screen.py"])

    def test_the_judgement_is_one_public_function(self):
        """`consent.judged()` is the one answer to "which state is judged, and
        is it a running screen's"."""
        stand_in(self, "unsealed", alive=True)
        with screenrig.force("no_namespace"):
            self.assertEqual(consent.judged(), ("unsealed", True))
        with (
            mock.patch.object(
                private,
                "_current",
                SimpleNamespace(alive=False, ending=False, state=""),
            ),
            screenrig.force("no_namespace"),
        ):
            self.assertEqual(consent.judged(), ("no_namespace", False))
        self.assertFalse(hasattr(screen_cmd, "_judged"))
        self.assertIn("consent.judged()", inspect.getsource(screen_cmd._view))
        self.assertIn(
            "consent.judged()", inspect.getsource(screen_cmd._private_on)
        )

    def test_screen_is_not_a_quiet_command(self):
        # The receipt is how the model learns the state changed.
        from yvsai.app import Repl

        self.assertNotIn("screen", Repl._QUIET_COMMANDS)


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()
