"""Plan mode, and the one thing every shipping version of it gets wrong."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools import permissions as P  # noqa: E402
from yvsai.core import harness  # noqa: E402


def _real_tools() -> dict:
    """Every registered Tool class, by name."""
    import importlib
    import inspect
    import pkgutil

    import yvsai.tools as T
    from yvsai.tools.registry import Tool

    out: dict = {}
    for m in pkgutil.iter_modules(T.__path__):
        try:
            mod = importlib.import_module(f"yvsai.tools.{m.name}")
        except Exception:  # noqa: BLE001
            continue
        for _, c in inspect.getmembers(mod, inspect.isclass):
            if (
                issubclass(c, Tool)
                and c is not Tool
                and getattr(c, "name", "")
            ):
                out[c.name] = c
    return out


class _Tool:
    """Enough of a Tool for the gate, which asks two things of one."""

    def __init__(self, name, dangerous=False):
        self.name = name
        self.dangerous = dangerous


class ModeSetUp(unittest.TestCase):
    def setUp(self):
        self.was = P.approvals.session_mode
        self.was_yolo = P.approvals.session_yolo
        self.was_ro = P.approvals.trust_read_only
        self.addCleanup(self.restore)
        P.approvals.session_mode = "plan"
        P.approvals.session_yolo = False
        P.approvals.trust_read_only = False

    def restore(self):
        P.approvals.session_mode = self.was
        P.approvals.session_yolo = self.was_yolo
        P.approvals.trust_read_only = self.was_ro


class TheModeItself(ModeSetUp):
    def test_it_is_one_of_the_modes(self):
        self.assertIn("plan", P.MODES)

    def test_shift_tab_cycles_toward_stricter(self):
        # yolo → manual → plan → yolo. Every press is a step toward
        # less being done unasked; only the wrap is a jump.
        self.assertEqual(P.next_mode("yolo"), "manual")
        self.assertEqual(P.next_mode("manual"), "plan")
        self.assertEqual(P.next_mode("plan"), "yolo")

    def test_a_typo_does_not_cycle_from_nowhere(self):
        self.assertIn(P.next_mode("planning"), P.MODES)

    def test_it_announces_itself_at_boot(self):
        self.assertTrue(P.mode_note("plan"))
        self.assertIn("Plan", P.mode_note("plan"))

    def test_manual_still_says_nothing(self):
        # The control. Absence is the signal: a line printed on every
        # start is one people stop reading, and then the line that
        # matters is invisible too.
        self.assertEqual(P.mode_note("manual"), "")


class TheGateAtTheDoor(ModeSetUp):
    def refuse(self, name, dangerous=True):
        return P.plan_refusal(name, _Tool(name, dangerous))

    def test_a_write_tool_is_refused(self):
        for n in ("write_file", "edit_file"):
            with self.subTest(tool=n):
                self.assertTrue(self.refuse(n))

    def test_an_mcp_tool_that_acts_is_refused_too(self):
        self.assertTrue(self.refuse("filesystem__write_file"))

    def test_a_reading_tool_is_not(self):
        for n in ("read_file", "grep", "glob", "todo"):
            with self.subTest(tool=n):
                self.assertIsNone(self.refuse(n, dangerous=False))

    def test_research_still_runs(self):
        # copilot-cli#1820: "/plan mode strips tool set to 4 tools,
        # breaking read-only workflows".
        for n in ("fetch", "web_search"):
            with self.subTest(tool=n):
                self.assertIsNone(self.refuse(n))

    def test_bash_reaches_its_own_gate(self):
        # Refusing it at the door would decide the question one layer
        # ahead of the only thing that can answer it. The tool is not
        # the unit.
        self.assertIsNone(self.refuse("bash"))

    def test_the_plan_tools_are_the_hole_and_they_are_allowed(self):
        for n in ("spec_write", "plan_write", "ask_for_approval"):
            with self.subTest(tool=n):
                self.assertIsNone(self.refuse(n, dangerous=False))

    def test_it_is_inert_in_every_other_mode(self):
        for m in ("manual", "yolo"):
            P.approvals.session_mode = m
            with self.subTest(mode=m):
                self.assertIsNone(self.refuse("write_file"))

    def test_the_refusal_is_blocked_shaped(self):
        self.assertTrue(self.refuse("write_file").startswith("BLOCKED"))

    def test_the_refusal_states_its_remedy(self):
        self.assertIn("spec_write", self.refuse("write_file"))


class BashIsDecidedPerCommand(ModeSetUp):
    def verdict(self, cmd):
        v = P.approvals.check(cmd)
        if v.allowed:
            return "run"
        return "ask" if v.needs_prompt else "refuse"

    def test_reads_run(self):
        for c in (
            "git log --oneline",
            "ls -la",
            "grep -rn foo src/",
            "cat README.md",
            "find . -name '*.py'",
        ):
            with self.subTest(cmd=c):
                self.assertEqual(self.verdict(c), "run")

    def test_reads_run_even_with_the_safelist_switched_off(self):
        # trust_read_only answers "can this command matter on my
        # machine", which is fair when the answer decides between
        # running and asking.
        self.assertFalse(P.approvals.trust_read_only)
        self.assertEqual(self.verdict("ls -la"), "run")

    def test_writes_are_refused_and_not_prompted(self):
        # Prompting would be the wrong shape twice
        for c in ("git commit -m x", "rm -rf build", "echo hi > f", "make"):
            with self.subTest(cmd=c):
                self.assertEqual(self.verdict(c), "refuse")

    def test_the_two_holes_that_were_closed_first_stay_closed(self):
        self.assertEqual(self.verdict("sort -o out.txt in.txt"), "refuse")
        self.assertEqual(self.verdict("env sed -i s/a/b/ f.py"), "refuse")

    def test_hardline_still_decides_first(self):
        # A hardline command is refused as hardline, not as "you are
        # planning"
        v = P.approvals.check("shred secrets.txt")
        self.assertFalse(v.allowed)
        self.assertIn("hardline", v.reason.lower())

    def test_yolo_cannot_be_hiding_underneath(self):
        # The plan branch sits ahead of the bypasses. A mode /yolo can
        # switch off is not a mode.
        P.approvals.session_yolo = True
        self.addCleanup(setattr, P.approvals, "session_yolo", False)
        self.assertEqual(self.verdict("rm -rf build"), "refuse")

    def test_manual_is_unaffected(self):
        # The control. Every assertion above would also pass against a
        # mode that refused everything always.
        P.approvals.session_mode = "manual"
        self.assertEqual(self.verdict("git commit -m x"), "ask")


class SpecThenPlan(unittest.TestCase):
    """The one thing that still writes, why it cannot write anywhere, and why
    it cannot write the PLAN first."""

    def setUp(self):
        from yvsai.tools import plan

        self.p = plan
        self.clean()
        self.addCleanup(self.clean)
        self.sw, self.pw, self.ask = (
            plan.SpecWrite(),
            plan.PlanWrite(),
            plan.AskForApproval(),
        )
        self.shown = []
        self.ask.show_hook = lambda k, b, s: self.shown.append((k, b))

    def clean(self):
        for f in (self.p.spec_path(), self.p.plan_path(), self.p._marker()):
            try:
                f.unlink()
            except OSError:
                pass

    def yes(self):
        """Approving is the USER's act now, and happens outside any turn."""
        self.p.approve()

    # -- the destination that does not exist ------------------------------

    def test_no_tool_takes_a_destination(self):
        # The security property, and the reason these are tools rather
        # than an allowlisted path.
        for tl in (self.sw, self.pw, self.ask):
            props = tl.parameters["properties"]
            with self.subTest(tool=tl.name):
                for k in ("path", "file", "dest", "destination", "filename"):
                    self.assertNotIn(k, props)

    def test_neither_lands_in_the_working_directory(self):
        import os

        from yvsai import paths

        for got in (str(self.p.spec_path()), str(self.p.plan_path())):
            with self.subTest(path=got):
                self.assertTrue(got.startswith(str(paths.home())), got)
                self.assertFalse(got.startswith(os.getcwd()), got)

    def test_they_answer_without_a_session(self):
        # session_dir() RAISES without one, and a writer that raises in
        # plan mode leaves the model no way to record anything
        self.assertTrue(str(self.p.spec_path()).endswith("spec.md"))

    # -- the gate ---------------------------------------------------------

    def test_the_plan_is_locked_until_the_spec_is_approved(self):
        self.assertTrue(self.pw.run(text="1. edit x").startswith("BLOCKED"))

    def test_the_lock_names_the_way_out(self):
        # Anything the harness injects is text the model may act on,
        # and a refusal that does not say what to do instead is a turn
        # spent guessing.
        self.assertIn("spec_write", self.pw.run(text="x"))

    def test_the_spec_is_writable_from_the_start(self):
        self.assertFalse(self.sw.run(text="# Spec").startswith("BLOCKED"))

    def test_approving_the_spec_unlocks_the_plan(self):
        self.sw.run(text="# Spec")
        self.yes()
        self.ask.run(summary="the spec")
        self.assertEqual(self.p.stage(), "plan")
        self.assertFalse(self.pw.run(text="1. edit x").startswith("BLOCKED"))

    def test_not_approving_leaves_it_locked(self):
        # Showing is not approving. The turn ends with the document on
        # screen and the stage untouched.
        self.sw.run(text="# Spec")
        self.ask.run(summary="the spec")
        self.assertEqual(self.p.stage(), "spec")
        self.assertTrue(self.pw.run(text="x").startswith("BLOCKED"))

    def test_showing_it_tells_the_model_to_stop(self):
        self.sw.run(text="# Spec")
        out = self.ask.run(summary="the spec")
        self.assertIn("STOP HERE", out)
        self.assertIn("Do not ask anything", out)

    def test_it_raises_no_prompt_at_all(self):
        for attr in ("approval_hook", "ask_hook"):
            self.assertFalse(hasattr(type(self.ask), attr), attr)

    def test_rejecting_keeps_the_document(self):
        # /reject un-approves; it does not wipe.
        self.sw.run(text="# Spec\n\nfindings")
        self.p.approve()
        self.p.reset()
        self.assertEqual(self.p.stage(), "spec")
        self.assertIn("findings", self.p.read_spec())

    # -- the panel --------------------------------------------------------

    def test_the_document_reaches_the_panel(self):
        # And the panel is left alone with it
        self.sw.run(text="# Spec\n\nbody")
        self.ask.run(summary="x")
        self.assertEqual(self.shown[0][0], "spec")
        self.assertIn("body", self.shown[0][1])

    def test_the_plan_is_what_is_shown_once_the_spec_is_approved(self):
        self.sw.run(text="# Spec")
        self.yes()
        self.ask.run(summary="x")
        self.pw.run(text="# Plan\n\nsteps")
        self.ask.run(summary="x")
        self.assertEqual(self.shown[-1][0], "plan")
        self.assertIn("steps", self.shown[-1][1])

    def test_it_survives_having_no_panel(self):
        # A child agent and every test have no terminal.
        self.sw.run(text="# Spec")
        self.ask.show_hook = None
        self.assertFalse(self.ask.run(summary="x").startswith("error"))

    # -- writing ----------------------------------------------------------

    def test_writing_and_appending(self):
        self.sw.run(text="# Spec\n1. one")
        self.sw.run(text="2. two", append=True)
        self.assertIn("1. one", self.p.read_spec())
        self.assertIn("2. two", self.p.read_spec())

    def test_without_append_it_replaces(self):
        self.sw.run(text="old")
        self.sw.run(text="new")
        self.assertNotIn("old", self.p.read_spec())

    def test_it_refuses_to_grow_without_bound(self):
        self.sw.run(text="x" * (self.p.MAX_DOC - 10))
        got = self.sw.run(text="y" * 100, append=True)
        self.assertTrue(got.startswith("error"))

    def test_asking_with_nothing_written_is_an_error(self):
        self.assertTrue(self.ask.run(summary="go").startswith("error"))

    # -- the mode ---------------------------------------------------------

    def test_approval_never_changes_the_mode(self):
        # anthropics/claude-code#60329: exit and approve are the same
        # act. Leaving is a user's act; this is the model knocking.
        was = P.approvals.session_mode
        P.approvals.session_mode = "plan"
        self.addCleanup(setattr, P.approvals, "session_mode", was)
        self.sw.run(text="# Spec")
        self.yes()
        self.ask.run(summary="x")
        self.pw.run(text="# Plan")
        self.ask.run(summary="x")
        self.assertEqual(P.approvals.session_mode, "plan")

    def test_the_approved_plan_says_nothing_ran(self):
        self.sw.run(text="# Spec")
        self.yes()
        self.ask.run(summary="x")
        self.pw.run(text="# Plan")
        self.assertIn("Nothing has run", self.ask.run(summary="x"))


class ReadsRunWithoutAsking(ModeSetUp):
    """Being let through the door is not the same as running."""

    def test_the_matrix(self):
        a = P.approvals
        want = {
            # mode: (web_search, view_media, fetch on a public
            # host)
            "yolo": (True, True, True),
            "manual": (False, False, False),
            "plan": (True, True, True),
        }
        for mode, (ws, vm, fp) in want.items():
            a.session_mode = mode
            a.session_yolo = mode == "yolo"
            with self.subTest(mode=mode):
                self.assertEqual(a.check_tool("web_search", "q"), ws)
                self.assertEqual(a.check_tool("view_media", "x"), vm)
                got = a.check_tool("fetch", "h") or a.plan_reads_freely(
                    "fetch_public"
                )
                self.assertEqual(got, fp)

    def test_a_private_address_still_asks_in_plan_mode(self):
        # fetch decides this one itself, because only it holds the
        # resolved address.
        import inspect

        from yvsai.tools import fetch as F

        src = inspect.getsource(F)
        self.assertIn("not v.reason and approvals.plan_reads_freely", src)
        self.assertNotIn("fetch", P.PLAN_READS)

    def test_manual_is_unchanged(self):
        # The control. Everyone not using plan mode sees what they saw.
        P.approvals.session_mode = "manual"
        self.assertFalse(P.approvals.check_tool("web_search", "q"))

    def test_it_is_an_allowance_and_never_a_gate(self):
        self.assertFalse(P.approvals.plan_reads_freely("write_file"))
        self.assertFalse(P.approvals.plan_reads_freely("bash"))


class TheOneShotsCannotGoStale(ModeSetUp):
    def setUp(self):
        super().setUp()
        from yvsai import app
        from yvsai.store import settings as st
        from yvsai.tools import plan
        from yvsai.ui import theme

        self.p = plan
        self.app_mod = app
        for f in (plan.spec_path(), plan.plan_path(), plan._marker()):
            try:
                f.unlink()
            except OSError:
                pass
        self.addCleanup(plan.reset)
        self.saved, st.save_settings = st.save_settings, lambda *a, **k: None
        self.addCleanup(setattr, st, "save_settings", self.saved)

        class S:
            t = theme.get(theme.DEFAULT)
            screen = None
            _plan_go = False
            _plan_rejected = None
            _mode_told = "plan"
            _plan_briefed = True
            _mode_told = "plan"
            settings: dict = {}

        self.s = S()

    def note(self):
        return self.app_mod.Repl._plan_note(self.s)

    def test_approving_clears_a_queued_rejection(self):
        import yvsai.commands.tools as CT

        self.p.SpecWrite().run(text="# Spec")
        CT.cmd_reject(self.s, "too wide")
        CT.cmd_approve(self.s)
        self.assertIsNone(self.s._plan_rejected)
        self.assertNotIn("did NOT approve", self.note())

    def test_it_does_not_hold_the_go_note_back_a_turn(self):
        import yvsai.commands.tools as CT

        self.p.SpecWrite().run(text="# Spec")
        self.p.approve()
        self.p.PlanWrite().run(text="# Plan")
        CT.cmd_reject(self.s, "no")
        CT.cmd_approve(self.s)
        self.assertIn("approved the plan", self.note())

    def test_rejecting_an_approved_plan_puts_the_gate_back(self):
        import yvsai.commands.tools as CT

        self.p.SpecWrite().run(text="# Spec")
        self.p.approve()
        self.p.PlanWrite().run(text="# Plan")
        CT.cmd_approve(self.s)
        self.assertEqual(P.approvals.session_mode, "yolo")
        CT.cmd_reject(self.s, "wrong order")
        self.assertEqual(P.approvals.session_mode, "plan")
        self.assertIn("Plan mode is back on", self.note())

    def test_the_note_reads_the_mode_rather_than_assuming_it(self):
        # The mode is a setting a user can move at any time.
        self.assertIn(
            "Plan mode is OFF", self.app_mod.plan_no("plan", "", False)
        )
        self.assertIn("back on", self.app_mod.plan_no("plan", "", True))

    def test_a_note_turn_still_resets_the_brief(self):
        self.s._plan_briefed = True
        self.s._plan_rejected = ("spec", "no")
        P.approvals.session_mode = "manual"
        self.note()  # the rejection turn, which returns early
        self.assertFalse(self.s._plan_briefed)
        P.approvals.session_mode = "plan"
        self.assertIn("TWO ARTIFACTS", self.note())


class ApprovingWakesTheModelAndClosesThePanel(ModeSetUp):
    """The other half of "present and stop"."""

    def setUp(self):
        super().setUp()
        from yvsai import app
        from yvsai.store import settings as st
        from yvsai.tools import plan
        from yvsai.ui import theme

        self.p = plan
        self.app_mod = app
        for f in (plan.spec_path(), plan.plan_path(), plan._marker()):
            try:
                f.unlink()
            except OSError:
                pass
        self.addCleanup(plan.reset)
        self.saved, st.save_settings = st.save_settings, lambda *a, **k: None
        self.addCleanup(setattr, st, "save_settings", self.saved)

        test = self

        class Screen:
            def __init__(self):
                self.closed: list[str] = []

            def close_aside(self, title_prefix=None):
                self.closed.append(title_prefix)

        class S:
            t = theme.get(theme.DEFAULT)
            _plan_go = False
            _plan_rejected = None
            _plan_wake = False
            _mode_told = "plan"
            _plan_briefed = True
            settings: dict = {}

            def __init__(self):
                self.screen = Screen()

        self.s = S()

    def _approve(self, arg=""):
        import yvsai.commands.tools as CT

        CT.cmd_approve(self.s, arg)

    def _reject(self, arg=""):
        import yvsai.commands.tools as CT

        CT.cmd_reject(self.s, arg)

    def test_approving_the_spec_wakes_the_model(self):
        self.p.SpecWrite().run(text="# Spec")
        self._approve()
        self.assertTrue(self.s._plan_wake)

    def test_approving_the_spec_closes_its_panel(self):
        self.p.SpecWrite().run(text="# Spec")
        self._approve()
        self.assertIn("spec", self.s.screen.closed)

    def test_approving_the_plan_wakes_the_model(self):
        self.p.SpecWrite().run(text="# Spec")
        self.p.approve()
        self.p.PlanWrite().run(text="# Plan")
        self._approve()
        self.assertTrue(self.s._plan_wake)

    def test_approving_the_plan_closes_its_panel(self):
        self.p.SpecWrite().run(text="# Spec")
        self.p.approve()
        self.p.PlanWrite().run(text="# Plan")
        self._approve()
        self.assertIn("plan", self.s.screen.closed)

    def test_a_reasoned_rejection_wakes_the_model(self):
        self.p.SpecWrite().run(text="# Spec")
        self._reject("too wide")
        self.assertTrue(self.s._plan_wake)

    def test_a_reasoned_rejection_closes_the_panel(self):
        self.p.SpecWrite().run(text="# Spec")
        self._reject("too wide")
        self.assertIn("spec", self.s.screen.closed)

    def test_a_reasonless_rejection_still_waits(self):
        # There is nothing to revise toward yet
        self.p.SpecWrite().run(text="# Spec")
        self._reject("")
        self.assertFalse(self.s._plan_wake)

    def test_the_wake_note_is_the_go_note_after_a_plan_approval(self):
        # \\x00plan drains _plan_note, so the model hears exactly what
        # the typed turn would have carried. Approving the plan means
        # PLAN_GO.
        self.p.SpecWrite().run(text="# Spec")
        self.p.approve()
        self.p.PlanWrite().run(text="# Plan")
        self._approve()
        self.assertIn(
            "approved the plan", self.app_mod.Repl._plan_note(self.s)
        )


class TheWorkerDrainsThePlanWake(unittest.TestCase):
    r"""_plan_wake is the flag; \x00plan is how it reaches the model."""

    def test_the_worker_handles_the_wake_token(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._submit)
        self.assertIn('"\\x00plan"', src)

    def test_the_wake_carries_the_plan_note_as_a_turn(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._submit)
        # The token handler appends the note and takes a turn on it.
        self.assertIn("_plan_note", src)
        self.assertIn("reply_to_history", src)

    def test_the_finally_schedules_it_after_clearing_the_worker(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._submit)
        after = src.split("self._worker = None", 1)[1]
        self.assertIn("_plan_wake", after)


class SwitchingModeIsAnnounced(ModeSetUp):
    """Six things change the mode and none of them happens inside a turn, so
    nothing in the conversation recorded it."""

    def stub(self, told="manual"):
        class R:
            _plan_briefed = False
            _plan_go = False
            _plan_rejected = None
            _mode_told = told

        return R()

    def note(self, r):
        from yvsai import app

        return app.Repl._plan_note(r)

    def test_leaving_plan_mode_says_so(self):
        r = self.stub("plan")
        P.approvals.session_mode = "manual"
        got = self.note(r)
        self.assertIn("left plan mode", got)
        self.assertIn("Nothing was approved", got)

    def test_and_says_when_prompts_are_off_too(self):
        r = self.stub("plan")
        P.approvals.session_mode = "yolo"
        self.assertIn("commands run unasked", self.note(r))

    def test_manual_to_yolo_and_back(self):
        r = self.stub("manual")
        P.approvals.session_mode = "yolo"
        self.assertIn("now yolo", self.note(r))
        P.approvals.session_mode = "manual"
        self.assertIn("now manual", self.note(r))

    def test_it_is_said_once_per_change(self):
        r = self.stub("manual")
        P.approvals.session_mode = "yolo"
        self.assertTrue(self.note(r))
        self.assertEqual(self.note(r), "")

    def test_a_fresh_session_announces_nothing(self):
        # Seeded from the mode itself, so opening a session does not
        # begin by reporting a change nobody made.
        r = self.stub("manual")
        P.approvals.session_mode = "manual"
        self.assertEqual(self.note(r), "")

    def test_entering_plan_mode_is_left_to_the_brief(self):
        # Which says all of this and far more.
        r = self.stub("manual")
        P.approvals.session_mode = "plan"
        got = self.note(r)
        self.assertIn("TWO ARTIFACTS", got)
        self.assertNotIn("permission mode is now", got)

    def test_the_go_note_is_not_doubled_either(self):
        # /approve on a plan leaves plan mode AND queues PLAN_GO, which
        # opens by naming the change itself.
        r = self.stub("plan")
        r._plan_go = True
        P.approvals.session_mode = "manual"
        got = self.note(r)
        self.assertIn("approved the plan and left plan mode", got)
        self.assertNotIn("Nothing was approved", got)

    def test_it_is_read_from_the_mode_not_set_by_the_commands(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._plan_note)
        self.assertIn("permissions.approvals.session_mode", src)


class TellingTheModel(ModeSetUp):
    def note(self):
        from yvsai import app

        return app.plan_note()

    def test_it_says_the_mode_is_on(self):
        self.assertIn("plan mode", self.note().lower())

    def test_it_names_the_way_out(self):
        # Both halves of it: what to call, and whose decision it is.
        low = self.note().lower()
        self.assertIn("spec_write", low)
        self.assertIn("plan_write", low)
        self.assertIn("ask_for_approval", low)
        self.assertIn("only the user", low)

    def test_it_is_bracketed_harness_text(self):
        # The convention HARNESS names: text in [square brackets] is
        # this program, not the user.
        self.assertTrue(self.note().startswith("<system_note_"))

    def test_nothing_is_added_in_any_other_mode(self):
        for m in ("manual", "yolo"):
            P.approvals.session_mode = m
            with self.subTest(mode=m):
                self.assertEqual(self.note(), "")

    def test_it_sits_outside_the_user_message_envelope(self):
        # What is inside <user_message_> is the user's verbatim words
        # and nothing else.
        from yvsai.core import provenance

        composed = self.note() + provenance.user_message("fix the bug")
        self.assertLess(
            composed.index("<system_note_"), composed.index("<user_message_")
        )

    def test_it_composes_with_the_telegram_note(self):
        from yvsai import app

        composed = self.note() + app.telegram_note("hi")
        self.assertIn("plan mode", composed)
        self.assertIn("phone", composed)
        self.assertNotIn("Telegram", composed)

    def test_the_prefix_never_carries_it(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._system_blocks)
        self.assertNotIn("plan_note", src)

    def test_but_the_appended_turns_do(self):
        # The other half of the same claim. Without this the test above
        # passes for a note that is never injected anywhere at all.
        import inspect

        from yvsai import app

        joined = inspect.getsource(app.Repl.send) + inspect.getsource(
            app.Repl._interject
        )
        self.assertIn("plan_note", joined)

    def test_the_brief_comes_once_and_the_reminder_after(self):
        """The two halves have different lifetimes."""
        from yvsai import app

        class R:
            _plan_briefed = False
            _plan_go = False
            _plan_rejected = None
            _mode_told = "plan"

        r = R()
        first = app.Repl._plan_note(r)
        second = app.Repl._plan_note(r)
        self.assertIn("TWO ARTIFACTS", first)
        self.assertNotIn("TWO ARTIFACTS", second)
        self.assertIn("plan mode is on", second)
        self.assertGreater(len(first), len(second) * 4)

    def test_leaving_and_returning_briefs_you_again(self):
        from yvsai import app

        class R:
            _plan_briefed = False
            _plan_go = False
            _plan_rejected = None
            _mode_told = "plan"

        r = R()
        app.Repl._plan_note(r)
        P.approvals.session_mode = "manual"
        self.assertIn("left plan mode", app.Repl._plan_note(r))
        self.assertEqual(app.Repl._plan_note(r), "")
        P.approvals.session_mode = "plan"
        self.assertIn("TWO ARTIFACTS", app.Repl._plan_note(r))

    def test_the_brief_names_every_tool_it_tells_you_to_use(self):
        # Guidance naming a mechanism that does not exist is the same
        # dead end in a friendlier voice.

        real = _real_tools()
        brief = harness.PLAN_BRIEF
        for name in (
            "read_file",
            "grep",
            "glob",
            "list_dir",
            "view_media",
            "ask_user",
            "web_search",
            "fetch",
            "skill_list",
            "skill_load",
            "subagent_spawn",
            "advisor",
            "spec_write",
            "plan_write",
            "ask_for_approval",
        ):
            with self.subTest(tool=name):
                self.assertIn(name, brief)
                self.assertIn(name, real, f"{name} is not a real tool")
                self.assertIsNone(
                    P.plan_refusal(name, real[name]),
                    f"{name} is in the brief and refused by the gate",
                )

    def test_the_brief_does_not_promise_a_prompt_that_will_not_come(self):

        self.assertIn("without asking", harness.PLAN_BRIEF)
        self.assertTrue(P.approvals.plan_reads_freely("web_search"))
        self.assertTrue(P.approvals.plan_reads_freely("fetch_public"))

    def test_the_stage_rides_the_reminder(self):
        # /approve happens OUTSIDE the model's turn, so nothing else
        # would tell it.
        from yvsai import app
        from yvsai.tools import plan

        for f in (plan.spec_path(), plan._marker()):
            try:
                f.unlink()
            except OSError:
                pass
        self.addCleanup(plan.reset)
        plan.SpecWrite().run(text="# Spec")

        class R:
            _plan_briefed = True
            _plan_go = False
            _plan_rejected = None
            _mode_told = "plan"

        r = R()
        self.assertIn("NOT approved", app.Repl._plan_note(r))
        plan.approve()
        self.assertIn("APPROVED", app.Repl._plan_note(r))

    def test_approving_the_plan_says_go_exactly_once(self):
        # The mode is off by then, so the reminder cannot carry it.
        from yvsai import app

        class R:
            _plan_briefed = True
            _plan_go = True
            _plan_rejected = None
            _mode_told = "plan"

        r = R()
        P.approvals.session_mode = "manual"
        first = app.Repl._plan_note(r)
        self.assertIn("approved the plan", first)
        self.assertEqual(app.Repl._plan_note(r), "")

    def test_turning_it_down_says_so_on_the_next_turn(self):
        """Nothing else would."""
        from yvsai import app

        class R:
            _plan_briefed = True
            _plan_go = False
            _plan_rejected = ("spec", "the scope is too wide")
            _mode_told = "plan"

        r = R()
        first = app.Repl._plan_note(r)
        self.assertIn("did NOT approve the spec", first)
        self.assertIn("the scope is too wide", first)
        self.assertIn("spec_write", first)
        # One shot, like the go note.
        self.assertNotIn("did NOT approve", app.Repl._plan_note(r))

    def test_it_says_revise_rather_than_start_over(self):
        from yvsai import app

        note = app.plan_no("plan", "wrong order")
        self.assertIn("Do not start over", note)
        self.assertIn("keep the rest", note)
        self.assertIn("plan_write", note)

    def test_it_says_not_to_argue(self):
        # A document the user has turned down is not a position to
        # defend
        from yvsai import app

        self.assertIn("do not defend it", app.plan_no("spec"))

    def test_a_rejection_with_no_reason_still_reads(self):
        from yvsai import app

        note = app.plan_no("spec", "")
        self.assertNotIn("They said", note)
        self.assertIn("did NOT approve", note)

    def test_the_goal_is_named_and_the_todos_are_deferred(self):
        from yvsai import app

        brief = harness.PLAN_BRIEF
        self.assertIn("Do NOT set a goal or todos here", brief)
        go = app.PLAN_GO
        self.assertIn("1. GOAL,", go)
        self.assertIn("2. TODOS.", go)

    def test_every_field_the_notes_name_is_in_the_real_schema(self):
        """Written after being caught doing the opposite."""
        from yvsai import app

        real = _real_tools()
        goal_props = set(real["goal"].parameters["properties"])
        todo_item = real["todo"].parameters["properties"]["items"]["items"]
        todo_props = set(todo_item["properties"])
        both = app.PLAN_GO + harness.PLAN_BRIEF
        for field in ("route", "proof", "checks"):
            with self.subTest(field=field):
                self.assertIn(field, goal_props)
                self.assertIn(f"`{field}`", both)
        for field in ("steps", "state"):
            with self.subTest(field=field):
                self.assertIn(field, todo_props)
        self.assertIn("evidence", goal_props)
        self.assertIn("`evidence`", app.PLAN_GO)

    def test_no_goal_until_the_plan_is_agreed(self):
        # The tool settles this, not taste. run() REFUSES an aim
        # without route, proof and checks, and its error says why
        from yvsai import app

        self.assertIn("Do NOT set a goal", harness.PLAN_BRIEF)
        self.assertIn("in one call and all of it", app.PLAN_GO)

    def test_the_todo_contract_is_stated_not_guessed(self):
        from yvsai import app

        self.assertIn("WHOLE list every time", app.PLAN_GO)
        self.assertIn("one item `doing`", app.PLAN_GO)

    def test_the_handover_asks_for_both_in_detail(self):
        from yvsai import app

        go = app.PLAN_GO
        self.assertIn("`proof`", go)
        self.assertIn("in the plan's order", go)
        self.assertIn("marking it `done` only", go)

    def test_the_tools_it_defers_are_real_and_allowed(self):
        # Deferring a tool is still naming one. Both run in plan mode,
        # so "not yet" is a method instruction rather than a
        # description of a gate.
        real = _real_tools()
        for n in ("goal", "todo"):
            with self.subTest(tool=n):
                self.assertIn(n, real)
                self.assertIsNone(P.plan_refusal(n, real[n]))

    def test_the_go_note_says_what_to_do_if_the_plan_was_wrong(self):
        # Approving a plan is agreement about a shape, not a promise
        # the shape survives contact.
        from yvsai import app

        self.assertIn("say so and stop", app.PLAN_GO)

    def test_harness_carries_the_mechanism_and_not_the_state(self):
        from yvsai.core.params import HARNESS

        low = HARNESS.lower()
        self.assertIn("plan_write", low)
        self.assertNotIn("plan mode is on", low)


if __name__ == "__main__":
    unittest.main()
