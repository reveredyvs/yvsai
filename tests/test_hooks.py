"""The hooks system: what fires, what it may do, and what it may never do."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import hooks  # noqa: E402


def written(body) -> Path:
    d = Path(tempfile.mkdtemp())
    p = d / "hooks.json"
    p.write_text(body if isinstance(body, str) else json.dumps(body))
    return p


class LoadingTheFile(unittest.TestCase):
    """No file is the normal case, and the defaults live in code."""

    def test_no_file_gives_the_shipped_defaults(self):
        got, notes = hooks.load(Path("/nonexistent/hooks.json"))
        self.assertEqual(got, hooks.DEFAULT_HOOKS)
        self.assertEqual(notes, [])

    def test_an_event_in_the_file_replaces_that_events_handlers(self):
        got, _ = hooks.load(written({"ask": []}))
        self.assertEqual(got["ask"], [])

    def test_an_event_absent_from_the_file_keeps_its_default(self):
        # Per event, not wholesale.
        got, _ = hooks.load(written({"ask": []}))
        self.assertEqual(got["turn_end"], hooks.DEFAULT_HOOKS["turn_end"])

    def test_an_unknown_event_is_announced_and_the_rest_still_applies(self):
        got, notes = hooks.load(written({"on_tuesday": [], "ask": []}))
        self.assertEqual(got["ask"], [])
        self.assertTrue(any("on_tuesday" in n for n in notes), notes)

    def test_a_handler_with_no_type_is_announced_and_skipped(self):
        got, notes = hooks.load(
            written(
                {"ask": [{"name": "query"}, {"type": "sound", "name": "gate"}]}
            )
        )
        self.assertEqual(got["ask"], [{"type": "sound", "name": "gate"}])
        self.assertTrue(notes)

    def test_an_unparseable_file_falls_back_to_the_defaults_and_says_so(self):
        got, notes = hooks.load(written("{not json"))
        self.assertEqual(got, hooks.DEFAULT_HOOKS)
        self.assertTrue(notes)

    def test_the_readme_key_is_not_read_as_an_event(self):
        got, notes = hooks.load(written({"_readme": "edit freely", "ask": []}))
        self.assertEqual(notes, [])
        self.assertNotIn("_readme", got)


class Firing(unittest.TestCase):
    """What happens when an event goes off."""

    def setUp(self):
        self.played = []
        self.ran = []

        def run(handler, payload, blocking):
            self.ran.append((handler, payload, blocking))
            return self.answer

        self.play = lambda path: self.played.append(str(path)) or True
        self.run = run
        self.answer = (0, "")

    def fire(self, event, cfg=None, **fields):
        return hooks.fire(
            event,
            cfg if cfg is not None else hooks.DEFAULT_HOOKS,
            fields,
            play=self.play,
            run=self.run,
        )

    def test_a_sound_handler_plays_its_chime(self):
        self.fire("ask")
        self.assertEqual(len(self.played), 1)
        self.assertTrue(self.played[0].endswith("query.wav"), self.played)

    def test_an_event_with_no_handlers_does_nothing(self):
        self.assertIsNone(self.fire("session_start"))
        self.assertEqual(self.played, [])
        self.assertEqual(self.ran, [])

    def test_a_command_handler_is_given_the_event_as_json(self):
        cfg = {"ask": [{"type": "command", "command": "cat"}]}
        self.fire("ask", cfg, command="ls -la")
        _, payload, _ = self.ran[0]
        got = json.loads(payload)
        self.assertEqual(got["event"], "ask")
        self.assertEqual(got["command"], "ls -la")

    def test_a_command_handler_does_not_block_the_turn_by_default(self):
        cfg = {"turn_end": [{"type": "command", "command": "sleep 10"}]}
        self.fire("turn_end", cfg)
        _, _, blocking = self.ran[0]
        self.assertFalse(blocking)

    def test_a_handler_that_explodes_does_not_take_the_turn_down(self):
        def boom(*a):
            raise RuntimeError("no")

        cfg = {"ask": [{"type": "sound", "name": "query"}]}
        self.assertIsNone(hooks.fire("ask", cfg, {}, play=boom, run=self.run))

    def test_one_bad_handler_does_not_stop_the_next(self):
        def boom(path):
            raise RuntimeError("no")

        cfg = {
            "ask": [
                {"type": "sound", "name": "query"},
                {"type": "command", "command": "notify"},
            ]
        }
        hooks.fire("ask", cfg, {}, play=boom, run=self.run)
        self.assertEqual(len(self.ran), 1, "the second handler was skipped")


class WhatAHookMayDecide(unittest.TestCase):
    """Refuse, never permit: and the control that proves the second half."""

    def setUp(self):
        self.answer = (0, "")
        self.run = lambda handler, payload, blocking: self.answer

    def fire(self, event, cfg):
        return hooks.fire(event, cfg, {}, play=lambda p: True, run=self.run)

    def gated(self, event="approval"):
        return {
            event: [
                {"type": "command", "command": "policy.sh", "blocking": True}
            ]
        }

    def test_exit_two_on_a_gated_event_refuses_and_gives_the_reason(self):
        self.answer = (2, "that host is not allowed")
        got = self.fire("approval", self.gated())
        self.assertIsNotNone(got)
        self.assertIn("that host is not allowed", got)

    def test_exit_two_elsewhere_is_a_fault_report_not_a_veto(self):
        # turn_end has nothing left to refuse: the turn is already
        # over.
        self.answer = (2, "nope")
        self.assertIsNone(self.fire("turn_end", self.gated("turn_end")))

    def test_exit_one_is_not_a_refusal(self):
        # Only 2 refuses. An ordinary failure must not silently become
        # a policy.
        self.answer = (1, "command not found")
        self.assertIsNone(self.fire("approval", self.gated()))

    def test_a_hook_answering_allow_does_not_allow(self):
        # The control.
        self.answer = (0, '{"permissionDecision": "allow"}')
        self.assertIsNone(self.fire("approval", self.gated()))

    def test_answering_allow_while_exiting_two_still_refuses(self):
        # The exit code is the whole protocol.
        self.answer = (2, '{"permissionDecision": "allow"}')
        self.assertIsNotNone(self.fire("approval", self.gated()))

    def test_a_non_blocking_hook_on_a_gated_event_cannot_refuse(self):
        cfg = {"approval": [{"type": "command", "command": "policy.sh"}]}
        self.answer = (2, "too late")
        self.assertIsNone(self.fire("approval", cfg))


class TheFileIsNotWritableByTheThingItGoverns(unittest.TestCase):
    """hooks.json names programs to execute, so the agent may not write it."""

    def test_writing_the_hooks_file_is_hardline(self):
        from yvsai import paths
        from yvsai.tools.permissions import writing_here_is_hardline

        self.assertIsNotNone(writing_here_is_hardline(str(paths.hooks_file())))

    def test_yolo_does_not_reach_it(self):
        # Not "asks and is approved". A bypass that covers the file
        # granting the bypass is not a bypass, it is a hole.
        from yvsai import paths
        from yvsai.tools.permissions import tool_hardline

        self.assertIsNotNone(
            tool_hardline(
                "write_file",
                {"path": str(paths.hooks_file()), "content": "{}"},
            )
        )


class AHooksRefusalIsNotThePersons(unittest.TestCase):
    def setUp(self):
        from yvsai.tools import permissions

        self.perm = permissions
        self.choice = permissions.hook_denial("that host is not allowed")

    def test_it_is_not_an_approval(self):
        self.assertFalse(self.perm.approved(self.choice))

    def test_it_does_not_claim_the_user_denied_it(self):
        said = self.perm.refusal_message(self.choice)
        self.assertNotEqual(said, self.perm.DENIAL_MESSAGE)
        self.assertNotIn("the user denied", said)

    def test_it_carries_the_reason_the_hook_gave(self):
        self.assertIn(
            "that host is not allowed",
            self.perm.refusal_message(self.choice),
        )

    def test_it_still_speaks_the_word_the_prompt_teaches(self):
        # A control. HARNESS teaches the model to look for BLOCKED at
        # the front of a tool result.
        self.assertTrue(
            self.perm.refusal_message(self.choice).startswith("BLOCKED")
        )

    def test_a_refusal_with_no_reason_still_says_who_refused(self):
        said = self.perm.refusal_message(self.perm.hook_denial(""))
        self.assertIn("hook", said.lower())


class WhichHandlersAreInForce(unittest.TestCase):
    """Two switches over one file, and they are not the same switch."""

    def cfg(self):
        return {
            "ask": [
                {"type": "sound", "name": "query"},
                {"type": "command", "command": "notify"},
            ]
        }

    def test_the_commands_run_by_default_and_the_chimes_do_not(self):
        got = hooks.active(self.cfg(), {})
        self.assertEqual(
            got["ask"], [{"type": "command", "command": "notify"}]
        )

    def test_sounds_on_rings_them(self):
        got = hooks.active(self.cfg(), {"sounds": True})
        self.assertEqual(len(got["ask"]), 2)

    def test_hooks_off_leaves_nothing(self):
        got = hooks.active(self.cfg(), {"hooks": False})
        self.assertEqual(got, {})

    def test_sounds_off_keeps_the_command(self):
        got = hooks.active(self.cfg(), {"sounds": False})
        self.assertEqual(
            got["ask"], [{"type": "command", "command": "notify"}]
        )

    def test_no_player_on_this_machine_silences_only_the_chimes(self):
        got = hooks.active(self.cfg(), {}, can_play=False)
        self.assertEqual(
            got["ask"], [{"type": "command", "command": "notify"}]
        )


class WhenTheFinishedChimeIsWorthPlaying(unittest.TestCase):
    def test_a_quick_turn_stays_quiet(self):
        self.assertFalse(
            hooks.turn_end_due(now=100.0, last_input=98.0, after=10)
        )

    def test_a_long_turn_rings(self):
        self.assertTrue(
            hooks.turn_end_due(now=100.0, last_input=80.0, after=10)
        )

    def test_an_answered_prompt_counts_as_you_being_here(self):
        # The turn started 60s ago; you answered its approval 3s ago.
        self.assertFalse(
            hooks.turn_end_due(now=160.0, last_input=157.0, after=10)
        )

    def test_zero_rings_on_everything(self):
        self.assertTrue(hooks.turn_end_due(now=1.0, last_input=1.0, after=0))


class ASessionWithNoTerminalNeverFires(unittest.TestCase):
    """`Session._hook` is a no-op and `Repl` overrides it."""

    def test_the_base_class_defines_it(self):
        from yvsai.core.session import Session

        self.assertTrue(hasattr(Session, "_hook"))

    def test_it_answers_none_and_touches_nothing(self):
        from yvsai.core.session import Session

        # Unbound, against a bare object: nothing about a Session's
        # state may be needed to say "no hooks here"
        self.assertIsNone(Session._hook(object(), "turn_end"))

    def test_the_repl_really_overrides_it(self):
        # A control. Without this the test above passes forever while
        # the terminal is just as silent as the child.
        from yvsai.app import Repl
        from yvsai.core.session import Session

        self.assertIsNot(Repl._hook, Session._hook)


class _Screen:
    """A screen that records having been asked, and never answers."""

    def __init__(self):
        self.asked = []

    def ask_approval(self, command, description, asker=None, **kw):
        self.asked.append(command)
        return "deny"

    def ask_question(self, q, timeout=600.0):
        self.asked.append(q)
        return [([], "")]


class TheApprovalGateConsultsTheHooks(unittest.TestCase):
    """Fired in `approval_prompt`, which is the one door."""

    def repl(self, answer=None):
        from yvsai.app import Repl

        r = Repl.__new__(Repl)
        r.screen = _Screen()
        r._hook = lambda event, **f: answer if event == "approval" else None
        return r

    def test_a_refusing_hook_stops_it_before_the_person_sees_it(self):
        from yvsai.app import Repl
        from yvsai.tools import permissions

        r = self.repl("that host is not allowed")
        got = Repl.approval_prompt(r, "curl http://evil", "fetch")
        self.assertTrue(got.startswith(permissions.HOOK_DENIED), got)
        self.assertEqual(
            r.screen.asked, [], "the modal was drawn for a refused act"
        )

    def test_the_refusal_does_not_read_as_the_users(self):
        from yvsai.app import Repl
        from yvsai.tools import permissions

        r = self.repl("that host is not allowed")
        got = Repl.approval_prompt(r, "curl http://evil", "fetch")
        said = permissions.refusal_message(got)
        self.assertNotIn("the user denied", said)
        self.assertIn("that host is not allowed", said)

    def test_with_no_hook_objecting_the_person_is_still_asked(self):
        # The control.
        from yvsai.app import Repl

        r = self.repl(None)
        Repl.approval_prompt(r, "rm -rf /tmp/x", "clean up")
        self.assertEqual(r.screen.asked, ["rm -rf /tmp/x"])


class TheOtherTwoFirePoints(unittest.TestCase):
    """`ask` at the question, `turn_end` when the turn is over."""

    def repl(self):
        from yvsai.app import Repl

        r = Repl.__new__(Repl)
        r.screen = _Screen()
        r._tg = None
        r.settings = {}
        self.fired = []
        r._hook = lambda event, **f: self.fired.append((event, f)) or None
        return r

    def test_a_question_rings_before_the_card_is_drawn(self):
        from yvsai.app import Repl

        r = self.repl()
        Repl.ask_questions(r, ["pick one"], 1.0)
        self.assertEqual([e for e, _ in self.fired], ["ask"])

    def test_the_question_is_still_asked(self):
        # The control: a chime that replaced the question would pass
        # the test above and break the program.
        from yvsai.app import Repl

        r = self.repl()
        Repl.ask_questions(r, ["pick one"], 1.0)
        self.assertEqual(r.screen.asked, [["pick one"]])

    def test_a_finished_turn_rings_when_you_have_been_away(self):
        from yvsai.app import Repl

        r = self.repl()
        r._last_activity = 0.0  # long ago
        Repl._hook_turn_end(r)
        self.assertEqual([e for e, _ in self.fired], ["turn_end"])

    def test_a_finished_turn_stays_quiet_while_you_are_watching(self):
        import time as _t

        from yvsai.app import Repl

        r = self.repl()
        r._last_activity = _t.time()  # you just pressed a key
        Repl._hook_turn_end(r)
        self.assertEqual(self.fired, [])

    def test_sound_after_zero_rings_on_every_turn(self):
        import time as _t

        from yvsai.app import Repl

        r = self.repl()
        r.settings = {"sound_after": 0}
        r._last_activity = _t.time()
        Repl._hook_turn_end(r)
        self.assertEqual([e for e, _ in self.fired], ["turn_end"])


class TheFinishedChimeComesAfterTheBaseline(unittest.TestCase):
    """`turn_end` rings once the turn's own bookkeeping is done."""

    def turn(self, settle=None):
        from unittest import mock

        from yvsai import app as app_mod
        from yvsai.app import Repl

        order = []

        def settled(*a, **k):
            order.append("settle")
            if settle is not None:
                settle()

        r = Repl.__new__(Repl)
        r.history = []
        r.theme = None
        r._send = lambda *a, **k: False
        r._flush_lessons = lambda: None
        r.maybe_title = lambda: None
        r._remember_turn = lambda m: None
        r._hook_turn_end = lambda: order.append("chime")
        with (
            mock.patch.object(app_mod.shared, "sync", lambda app: 0),
            mock.patch.object(
                app_mod.permissions.approvals,
                "take_deferred_news",
                lambda: 0,
            ),
            mock.patch.object(app_mod.parent, "take_reports", lambda app: []),
            mock.patch.object(app_mod.worldwatch, "settle", settled),
        ):
            Repl.send(r, "hello")
        return order

    def test_the_baseline_is_taken_before_the_chime(self):
        self.assertEqual(self.turn(), ["settle", "chime"])

    def test_a_baseline_that_fails_does_not_cost_the_chime(self):
        # The settle is wrapped because a snapshot that cannot be
        # written must not take the turn down.
        def boom():
            raise OSError("disk full")

        self.assertEqual(self.turn(boom), ["settle", "chime"])


class AHooksReasonIsBounded(unittest.TestCase):
    """Whatever the script wrote to stderr reaches the model and the trace."""

    def setUp(self):
        from yvsai.tools import permissions

        self.perm = permissions

    def test_a_huge_reason_is_cut(self):
        got = self.perm.hook_denial("x" * 50_000)
        self.assertLess(len(got), 1_000)

    def test_the_start_of_the_reason_survives(self):
        # The useful half. A refusal cut to nothing is a refusal nobody
        # can act on, which is the same failure as no reason at all.
        got = self.perm.hook_denial("no external hosts " + "y" * 50_000)
        self.assertIn("no external hosts", self.perm.refusal_message(got))

    def test_a_cut_reason_says_it_was_cut(self):
        said = self.perm.refusal_message(self.perm.hook_denial("z" * 50_000))
        self.assertIn("…", said)

    def test_a_short_reason_is_untouched(self):
        said = self.perm.refusal_message(
            self.perm.hook_denial("that host is not allowed")
        )
        self.assertIn("that host is not allowed", said)
        self.assertNotIn("…", said)


if __name__ == "__main__":
    unittest.main()
