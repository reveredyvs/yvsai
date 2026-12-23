"""What the harness says to a model that is working."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.harness import progress_note
from yvsai.core.harness import set_goal_note
from yvsai.core.harness import learning_note
from yvsai.core.harness import no_goal_done_note
from yvsai.core.harness import no_action_note
from yvsai.core.harness import promises_action
from yvsai.core.harness import verify_after_edit_note
from yvsai.core.harness import commit_without_test_note
from yvsai.core.harness import wrote_code, is_test_cmd, is_commit_cmd
from yvsai.core.harness import research_more_note


class WorkingIsNotFailing(unittest.TestCase):
    def test_it_is_quiet_early_on(self):
        for r in range(1, 8):
            with self.subTest(r=r):
                self.assertEqual(progress_note(r, "do the thing"), "")

    def test_it_speaks_up_eventually(self):
        self.assertNotEqual(progress_note(8, "do the thing"), "")

    def test_but_not_on_every_round_after_that(self):
        said = [bool(progress_note(r, "x")) for r in range(8, 24)]
        self.assertLessEqual(
            sum(said), 3, "it is talking on nearly every round again"
        )

    def test_it_restates_the_request(self):
        # The part worth keeping: this is what stops a small model
        # drifting.
        self.assertIn(
            "rename the columns", progress_note(8, "rename the columns")
        )

    def test_it_does_not_tell_a_working_model_to_stop(self):
        said = progress_note(8, "x").lower()
        self.assertNotIn("answer now", said)
        self.assertNotIn("have not answered", said)

    def test_a_long_request_is_trimmed(self):
        self.assertLess(len(progress_note(8, "y" * 900)), 400)

    def test_no_goal_is_silent_here_never_the_empty_string_goal(self):
        self.assertEqual(progress_note(8, ""), "")
        self.assertEqual(progress_note(40, ""), "")


class SetAGoalWhenBlind(unittest.TestCase):
    """No goal, deep in tool calls: ask for one."""

    def test_it_is_quiet_early_on(self):
        for r in range(1, 8):
            with self.subTest(r=r):
                self.assertEqual(set_goal_note(r), "")

    def test_it_speaks_up_past_the_threshold(self):
        self.assertNotEqual(set_goal_note(8), "")
        self.assertNotEqual(set_goal_note(40), "")

    def test_it_names_the_goal_tool_and_asks_for_it_now(self):
        said = set_goal_note(8).lower()
        self.assertIn("with goal", said)
        self.assertIn("no goal", said)
        self.assertIn("now", said)
        self.assertNotIn("ignore this", said)

    def test_it_asks_without_raising_its_voice(self):
        said = set_goal_note(8).lower()
        self.assertNotIn("you must", said)
        self.assertNotIn("if this is a real task", said)

    def test_zero_is_off(self):
        self.assertEqual(set_goal_note(40, 0), "")


class LearningIsSparse(unittest.TestCase):
    """The learning nudge is rarer than the progress one, and only fires when
    the model is several tools deep in real work."""

    def test_it_is_quiet_early_on(self):
        for r in range(1, 15):
            with self.subTest(r=r):
                self.assertEqual(learning_note(r), "")

    def test_it_speaks_up_eventually(self):
        self.assertNotEqual(learning_note(15), "")

    def test_but_not_on_every_round_after_that(self):
        said = [bool(learning_note(r)) for r in range(15, 45)]
        self.assertLessEqual(sum(said), 3, "it is nagging every few rounds")

    def test_it_asks_for_the_thing_its_why_and_how_to_apply(self):
        said = learning_note(15).lower()
        self.assertIn("memory", said)
        self.assertIn("why", said)
        self.assertIn("how to apply", said)
        self.assertNotIn("the shape of it", said)

    def test_it_offers_no_exit(self):
        self.assertNotIn("skip", learning_note(15).lower())


class TheMomentsAreObserved(unittest.TestCase):
    def test_the_advisor_after_the_third_failure(self):
        from yvsai.core.harness import ADVISOR_FAILS, advisor_note

        self.assertEqual(advisor_note(ADVISOR_FAILS - 1, False), "")
        note = advisor_note(ADVISOR_FAILS, False)
        self.assertIn(f"{ADVISOR_FAILS} calls have failed", note)
        self.assertEqual(advisor_note(ADVISOR_FAILS, True), "")

    def test_the_advisor_before_a_turn_that_changed_files_ends(self):
        from yvsai.core.harness import ADVISOR_FILES, advisor_end_note

        self.assertEqual(advisor_end_note(ADVISOR_FILES - 1, False), "")
        self.assertIn("3 files", advisor_end_note(3, False))
        self.assertEqual(advisor_end_note(9, True), "")

    def test_a_subagent_after_a_lot_of_reading(self):
        from yvsai.core.harness import SPAWN_READS, subagent_note

        self.assertEqual(subagent_note(SPAWN_READS - 1, False, True), "")
        self.assertIn(
            "subagent_spawn", subagent_note(SPAWN_READS, False, True)
        )
        self.assertEqual(subagent_note(SPAWN_READS, True, True), "")
        self.assertEqual(subagent_note(SPAWN_READS, False, False), "")

    def test_an_edit_with_nothing_read_first(self):
        from yvsai.core.harness import orient_note

        self.assertTrue(orient_note(["bash", "edit_file"]))
        self.assertEqual(orient_note(["read_file", "edit_file"]), "")
        self.assertEqual(orient_note(["grep", "bash", "write_file"]), "")
        self.assertEqual(orient_note(["bash", "read_file"]), "")
        # A read AFTER the edit does not make it oriented.
        self.assertTrue(orient_note(["edit_file", "read_file"]))
        self.assertEqual(orient_note([]), "")

    def test_each_names_its_tool_and_the_act_at_its_moment(self):
        from yvsai.core.harness import advisor_note, subagent_note

        a, s = advisor_note(3, False), subagent_note(15, False, True)
        self.assertIn("call advisor now", a.lower())
        self.assertIn("subagent_spawn", s)
        for note in (a, s):
            self.assertNotIn("only if you need it", note.lower())

    def test_the_end_of_turn_gate_asks_the_advisor_after_verify(self):
        from yvsai.core.harness import TurnEnd, turn_end_nudge

        t = TurnEnd(files_changed=4, advisor_on=True, turn_tools=("bash",))
        got = turn_end_nudge(t, enabled={})
        self.assertEqual(got.kind, "advisor")
        off = TurnEnd(files_changed=4, advisor_on=False)
        self.assertIsNone(turn_end_nudge(off, enabled={}))
        asked = TurnEnd(
            files_changed=4, advisor_on=True, turn_tools=("advisor",)
        )
        self.assertIsNone(turn_end_nudge(asked, enabled={}))

    def test_harness_says_orient_and_that_it_is_watched(self):
        from yvsai.core.params import HARNESS

        self.assertIn("project instructions", HARNESS)
        self.assertIn(
            "an edit made before any read-tool call is pointed out", HARNESS
        )

    def test_the_cadences_are_retired(self):
        from yvsai.core.params import ALL
        from yvsai.store.settings import REMOVED

        for name in ("advisor_every", "subagent_every"):
            with self.subTest(name=name):
                self.assertNotIn(name, ALL)
                self.assertIn(name, REMOVED)


class ANudgeIsAddressedToTheModel(unittest.TestCase):
    def src(self) -> str:
        """The CODE of _send, with comments stripped."""
        import inspect

        from yvsai import app

        out = []
        for line in inspect.getsource(app.Repl._send).splitlines():
            bare = line.strip()
            if bare.startswith("#"):
                continue
            out.append(line)
        return "\n".join(out)

    def test_no_nudge_is_spliced_into_a_tool_result(self):
        self.assertNotIn("msgs[-1].content +=", self.src())

    def test_the_nudge_goes_out_as_its_own_user_message(self):
        self.assertIn('Message("user", nudge)', self.src())

    def test_and_it_is_ephemeral_so_it_cannot_accumulate(self):
        """`msgs + [...]`, never `msgs.append(...)`: the list is what the next
        round builds on, so a nudge put INTO it is sent again every round
        after."""
        src = self.src()
        self.assertIn('msgs + [Message("user", nudge)]', src)
        self.assertNotIn('msgs.append(Message("user", nudge))', src)

    def test_it_is_never_remembered(self):
        """The other half of ephemeral."""
        src = self.src()
        self.assertNotIn('_remember_turn(Message("user", nudge))', src)

    def test_the_notes_themselves_are_unchanged(self):
        """Placement moved; wording did not."""
        from yvsai.core.harness import (
            advisor_note,
            learning_note,
            subagent_note,
        )

        for note in (
            advisor_note(3, False),
            subagent_note(15, False, True),
            learning_note(15),
        ):
            with self.subTest(note=note[:30]):
                self.assertTrue(note.strip().startswith("<system_note_"))


class NoGoalDoneCompletion(unittest.TestCase):
    """The seam the whole completion stack misses."""

    def test_it_fires_on_done_with_no_goal_and_an_edit(self):
        n = no_goal_done_note("all done", has_goal=False, wrote=True)
        self.assertTrue(n.startswith("<system_note_"))
        self.assertIn("no goal here to measure", n.lower())

    def test_it_is_silent_when_a_goal_exists(self):
        # finished_note handles the with-goal case; this must not
        # double-fire.
        self.assertEqual(
            no_goal_done_note("all done", has_goal=True, wrote=True), ""
        )

    def test_it_is_silent_without_an_edit(self):
        # No goal + "done" + nothing changed is an ordinary short
        # answer, not a claim about work
        self.assertEqual(
            no_goal_done_note("all done", has_goal=False, wrote=False), ""
        )

    def test_it_is_silent_when_the_reply_does_not_claim_done(self):
        self.assertEqual(
            no_goal_done_note("here's the plan", has_goal=False, wrote=True),
            "",
        )

    def test_it_waits_for_a_few_tool_calls(self):
        from yvsai.core.harness import NOGOAL_MIN_CALLS

        self.assertEqual(NOGOAL_MIN_CALLS, 3)
        for n in range(NOGOAL_MIN_CALLS):
            with self.subTest(calls=n):
                self.assertEqual(
                    no_goal_done_note(
                        "all done", has_goal=False, wrote=True, calls=n
                    ),
                    "",
                )
        self.assertTrue(
            no_goal_done_note(
                "all done", has_goal=False, wrote=True, calls=NOGOAL_MIN_CALLS
            )
        )

    def test_the_turn_loop_passes_its_own_call_tally(self):
        """`_fog_calls` in the renderer is a display counter; the gate reads
        the session's tally so a headless child is gated the same way."""
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        self.assertIn("calls=turn_calls", src)


class SaidItButDidntDoIt(unittest.TestCase):
    """B2: a reply that promises an action and makes no tool call."""

    def test_it_fires_on_a_promise_with_no_call(self):
        n = no_action_note("I'll run the tests now.", made_calls=False)
        self.assertTrue(n.startswith("<system_note_"))
        self.assertIn("no tool call went out", n.lower())

    def test_it_is_silent_if_the_turn_actually_acted(self):
        self.assertEqual(
            no_action_note("I'll run the tests.", made_calls=True), ""
        )

    def test_it_is_silent_on_a_plain_answer(self):
        self.assertEqual(
            no_action_note("The file has 40 lines.", made_calls=False), ""
        )

    def test_it_does_not_fire_on_sign_off_prose(self):
        # A hand-off or an offer is promise-shaped but not an action to
        # take.
        for s in (
            "Let me know if you'd like me to run it.",
            "I'll leave that to you.",
            "Let me explain what the function does.",
            "I'll be happy to help with anything else.",
        ):
            self.assertEqual(
                no_action_note(s, made_calls=False), "", f"fired on: {s}"
            )

    def test_promises_action_matches_future_action_verbs(self):
        for s in (
            "I'll check the config",
            "let me run the build",
            "I'm going to write the file",
            "next I'll add a test",
            "Let me read the function first.",
        ):
            self.assertTrue(promises_action(s), f"missed: {s}")


class VerifyAfterEdit(unittest.TestCase):
    """B3: edited code and nothing this program can read checked it."""

    def test_it_fires_on_a_code_edit_with_no_shell(self):
        n = verify_after_edit_note(wrote_code_file=True, tools=[])
        self.assertTrue(n.startswith("<system_note_"))
        self.assertIn("no command ran", n.lower())

    def test_it_is_silent_if_any_shell_ran(self):
        self.assertEqual(
            verify_after_edit_note(wrote_code_file=True, tools=["bash"]), ""
        )

    def test_it_is_silent_when_no_code_was_edited(self):
        self.assertEqual(
            verify_after_edit_note(wrote_code_file=False, tools=[]), ""
        )

    def test_wrote_code_ignores_prose_and_data(self):
        self.assertTrue(wrote_code(["/x/app.py"]))
        self.assertTrue(wrote_code(["/x/main.rs", "/x/README.md"]))
        self.assertFalse(wrote_code(["/x/README.md", "/x/notes.txt"]))
        self.assertFalse(wrote_code([]))


class TheVerifyNudgeNamesTheCheck(unittest.TestCase):
    """ "Run the test" is advice; `make test` is an instruction."""

    def note(self, checks=""):
        return verify_after_edit_note(
            wrote_code_file=True, tools=[], checks=checks
        )

    def test_a_named_check_is_quoted_rather_than_described(self):
        self.assertIn("make test", self.note("make test"))

    def test_the_ledger_answers_when_no_goal_did(self):
        """A session that has run its suite has said what settles a change
        here, whether or not anyone wrote a goal."""
        import os
        import tempfile

        os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())
        os.environ["YVSAI_SESSION"] = "verify-note-test"
        import importlib

        from yvsai import paths
        from yvsai.store import verification

        importlib.reload(paths)
        importlib.reload(verification)
        self.addCleanup(os.environ.pop, "YVSAI_SESSION", None)
        verification.record("make test", 0)
        self.assertIn("make test", self.note())

    def test_a_check_that_failed_does_not_get_quoted(self):
        import os
        import tempfile

        os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())
        os.environ["YVSAI_SESSION"] = "verify-note-red"
        import importlib

        from yvsai import paths
        from yvsai.store import verification

        importlib.reload(paths)
        importlib.reload(verification)
        self.addCleanup(os.environ.pop, "YVSAI_SESSION", None)
        verification.record("pytest -q", 1)
        self.assertNotIn("pytest", self.note())

    def test_with_nothing_known_it_asks_for_the_label_instead(self):
        n = self.note().lower()
        self.assertNotIn("make test", n)
        self.assertIn("green", n)

    def test_and_it_still_says_what_it_always_said(self):
        """The control."""
        for n in (self.note(), self.note("make test")):
            with self.subTest(note=n[:40]):
                self.assertTrue(n.startswith("<system_note_"))
                self.assertIn("no command ran", n.lower())

    def test_the_guards_are_untouched(self):
        self.assertEqual(
            verify_after_edit_note(True, tools=["bash"], checks="make test"),
            "",
        )
        self.assertEqual(
            verify_after_edit_note(False, tools=[], checks="x"), ""
        )


class CommitWithoutTest(unittest.TestCase):
    """B5: edited code, committed it, and ran no test."""

    def test_it_fires_on_edit_commit_no_test(self):
        n = commit_without_test_note(
            ['git commit -m "x"'], wrote_code_file=True
        )
        self.assertTrue(n.startswith("<system_note_"))
        self.assertIn("reads as a test or build", n.lower())

    def test_it_is_silent_if_a_test_ran_this_turn(self):
        self.assertEqual(
            commit_without_test_note(
                ["pytest -q", 'git commit -m "x"'], wrote_code_file=True
            ),
            "",
        )

    def test_it_is_silent_without_a_commit(self):
        self.assertEqual(
            commit_without_test_note(["ls -la"], wrote_code_file=True), ""
        )

    def test_it_is_silent_when_no_code_was_edited(self):
        # committing a docs-only change is not the mistake this
        # catches.
        self.assertEqual(
            commit_without_test_note(
                ['git commit -m "docs"'], wrote_code_file=False
            ),
            "",
        )

    def test_a_test_that_FAILED_does_not_count_as_having_tested(self):
        """`is_test_cmd` reads the command line, so it says a test was TYPED."""
        import os
        import tempfile

        from yvsai import paths
        from yvsai.store import verification

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        prev, prev_s = (
            os.environ.get("YVSAI_HOME"),
            os.environ.get("YVSAI_SESSION"),
        )
        os.environ["YVSAI_HOME"] = tmp.name
        os.environ["YVSAI_SESSION"] = "b5"

        def restore():
            for k, v in (("YVSAI_HOME", prev), ("YVSAI_SESSION", prev_s)):
                if v:
                    os.environ[k] = v
                else:
                    os.environ.pop(k, None)

        self.addCleanup(restore)
        import importlib

        importlib.reload(paths)
        importlib.reload(verification)

        verification.record("make test", 1)
        n = commit_without_test_note(
            ["make test", 'git commit -m "x"'], wrote_code_file=True
        )
        self.assertTrue(n.startswith("<system_note_"), n)

        verification.record("make test", 0)
        self.assertEqual(
            commit_without_test_note(
                ["make test", 'git commit -m "x"'], wrote_code_file=True
            ),
            "",
        )

    def test_with_no_ledger_the_old_string_match_still_decides(self):
        """Fail open on absence."""
        self.assertEqual(
            commit_without_test_note(
                ["pytest -q", 'git commit -m "x"'], wrote_code_file=True
            ),
            "",
        )

    def test_the_classifiers(self):
        self.assertTrue(is_commit_cmd("git commit -m 'x'"))
        self.assertTrue(is_commit_cmd("git push origin main"))
        self.assertTrue(is_commit_cmd('cd x && git commit -m "y"'))
        self.assertTrue(is_commit_cmd("ruff check; git push"))
        self.assertFalse(is_commit_cmd("git status"))
        # Command position, not anywhere: git commit as a grep/echo
        # ARGUMENT or inside a quote must NOT fire
        self.assertFalse(is_commit_cmd('grep -r "git commit" .'))
        self.assertFalse(is_commit_cmd('echo "git commit" >> notes.md'))
        self.assertTrue(is_test_cmd("pytest tests/"))
        self.assertTrue(is_test_cmd("cargo test"))
        self.assertTrue(is_test_cmd("make check"))
        self.assertFalse(is_test_cmd("cat file.py"))


class SearchedButReadNothing(unittest.TestCase):
    """Research: ran a web_search and fetched nothing."""

    def test_it_fires_when_searched_and_did_not_fetch(self):
        n = research_more_note(searched=True, fetched=False)
        self.assertTrue(n.startswith("<system_note_"))
        self.assertIn("fetch", n.lower())

    def test_it_is_silent_if_it_fetched(self):
        # Already read a source (or attempted one)
        self.assertEqual(research_more_note(searched=True, fetched=True), "")

    def test_it_is_silent_if_it_never_searched(self):
        self.assertEqual(research_more_note(searched=False, fetched=False), "")


if __name__ == "__main__":
    unittest.main()


class TheCadenceIsAModelProperty(unittest.TestCase):
    def test_zero_is_never_and_not_every_round(self):
        """The failure mode to design against: `rounds % 0` raises, and `rounds
        >= 0` is always true, so the obvious implementations turn "off" into
        "always"."""
        for r in range(1, 40):
            self.assertEqual(progress_note(r, "goal", 0), "")
            self.assertEqual(learning_note(r, 0), "")

    def test_a_larger_cadence_speaks_less(self):
        loud = [r for r in range(1, 61) if progress_note(r, "g", 8)]
        quiet = [r for r in range(1, 61) if progress_note(r, "g", 30)]
        self.assertLess(len(quiet), len(loud))
        self.assertEqual(quiet, [30, 60])

    def test_the_default_is_what_it_always_was(self):
        """The control."""
        self.assertTrue(progress_note(8, "g"))
        self.assertFalse(progress_note(7, "g"))
        self.assertTrue(learning_note(15))
        self.assertFalse(learning_note(14))

    def test_the_plan_reminder_can_be_switched_off(self):
        from yvsai.core.todo import Todo, todo_note

        todo = Todo()
        todo.write(["write the parser"])
        # 100, not 99: the note is a cadence now rather than a
        # threshold, so "a round long past stale" is not the same as "a
        # round it speaks on".
        self.assertTrue(todo_note(todo, 100, 5))
        self.assertEqual(todo_note(todo, 100, 0), "")

    def test_every_cadence_is_a_setting_with_a_floor_of_zero(self):
        from yvsai.core.params import ALL

        for name, was in (
            ("progress_every", 8),
            ("goal_every", 12),
            ("learn_every", 15),
            ("todo_stale_after", 5),
        ):
            p = ALL[name]
            self.assertEqual(p.default, was, f"{name} changed value")
            self.assertEqual(p.lo, 0, f"{name} cannot be switched off")
            self.assertIs(p.type, int)
