"""The three readers of an injection agree about what one is."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

PREFIX = "[System:"


def _sandbox_note() -> str:
    """The denial note, which only exists while the fence is on."""
    from yvsai.core import recovery, sandbox

    was = sandbox.mode
    try:
        sandbox.configure("workspace", "")
        return recovery.sandbox_hint("Permission denied")
    finally:
        sandbox.configure(was, sandbox.extra_roots)


def every_note() -> dict[str, str]:
    """Every string this program injects into the conversation."""
    import os
    import tempfile

    os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())
    from yvsai import app
    from yvsai.core import ask, harness, loop, projectdoc
    from yvsai.core.todo import Todo, todo_note
    from yvsai.store import goals

    todo = Todo()
    todo.write([{"text": "fix the ramp", "state": "doing"}])
    return {
        "progress_note": app.progress_note(8, "fix the fog rule"),
        "interject_note": app.interject_note("do the other one first"),
        "shell_note": app.shell_note("ls -la", "", "a\nb", True),
        "job_notice": app.job_notice(
            job_id=4,
            command="make check",
            exit=0,
            elapsed=192.0,
            log="/l",
            output="out",
        ),
        # A watch on a running job that fired (`job_watch`): history
        # holds it as it holds the finish, so the same three readers
        # meet it.
        "watch_notice": harness.watch_notice(
            job_id=4,
            command="make check",
            reason='a line matched "ready"',
            lines=["ready"],
            skipped=0,
            ended="",
            log="/l",
        ),
        # An end-of-turn note as the next message carries it
        # (`Session._hold_nudge`): the tail, never history, but a note
        # literal all the same.
        "held": harness.held_note(harness.repeated_note(2, "x")),
        "command_note": app.command_note("/model 0", "✓ ready"),
        # The overflow-card provider switch, the one route with no
        # command echo. All three readers meet it here.
        "provider_switched": harness.provider_switched_note(),
        # A subdirectory instructions file the model reached. Built
        # from a path so all three readers meet the real shape.
        "nested_doc": projectdoc.nested_note(
            [Path("packages/x/AGENTS.md")], Path(".")
        ),
        "todo_note": todo_note(todo, 5),
        # The other thing the todo says, at the one moment the
        # conversation is taken away. It enters history, so all three
        # readers meet it.
        "todo_carry": todo.carry_note(),
        "ask_invited": ask.ask_note(),
        "goal_open": goals.open_goal_note("fix the ask modal"),
        "goal_finished": goals.finished_note("fix the ask modal"),
        # The other four end-of-turn nudges.
        "no_goal_done": harness.NO_GOAL_DONE_NOTE,
        "verify_after_edit": harness.VERIFY_AFTER_EDIT_NOTE,
        "commit_without_test": harness.COMMIT_WITHOUT_TEST_NOTE,
        "commit_over_red": harness.COMMIT_OVER_RED_NOTE,
        "research_more": harness.RESEARCH_MORE_NOTE,
        # And what replaces any of them on the second turn running.
        "repeated": harness.repeated_note(3, "the edit was not checked"),
        # The loop, where the harness speaks on EVERY turn.
        "loop_start": loop.start_note("fix the ask modal"),
        "loop_start_on_open_goal": loop.start_note(
            "fix the ask modal", "an older aim"
        ),
        "loop_goal_needed": loop.goal_needed_note(3, "fix the ask modal"),
        "loop_start_checked": loop.start_note(
            "fix the ask modal", checked=True
        ),
        "loop_advance_checked": loop.advance_note(
            3, "fix the ask modal", ["read it"], checked=True
        ),
        "loop_advance": loop.advance_note(3, "fix the ask modal", ["read it"]),
        "loop_drift": loop.drift_note("fix the ask modal", "editing docs"),
        "loop_resume": loop.resume_note("fix it", "no test", 30),
        "loop_reachable": loop.reachable_note(),
        "loop_wrapup": loop.wrapup_note("1h 5m"),
        "sandbox_denied": _sandbox_note(),
        "advisor_note": app.advisor_note(3, False),
        "advisor_end_note": app.advisor_end_note(3, False),
        "subagent_note": app.subagent_note(15, False, True),
        "orient_note": app.orient_note(["edit_file"]),
    }


class TheReadersAgree(unittest.TestCase):
    """Three readers had their own list of shapes."""

    def setUp(self):
        self.notes = every_note()

    def test_none_is_replayed_as_something_you_said(self):
        from yvsai.ui.render import strip_program_notes

        for name, text in self.notes.items():
            if name in ("interject_note", "shell_note"):
                continue  # these wrap YOUR words; tested in test_replay_notes
            with self.subTest(note=name):
                self.assertEqual(strip_program_notes(text), "")

    def test_none_becomes_a_conversation_title(self):
        from yvsai.store.settings import title_from_text

        for name, text in self.notes.items():
            if name in ("interject_note", "shell_note"):
                continue
            with self.subTest(note=name):
                self.assertEqual(title_from_text(text), "")

    def test_the_envelope_around_your_words_is_not_your_words(self):
        from yvsai.core import clock, provenance
        from yvsai.store.settings import title_from_text
        from yvsai.ui.render import strip_program_notes

        said = "fix the grep tool"
        content = clock.stamp_user(provenance.user_message(said))
        self.assertEqual(title_from_text(content), said)
        self.assertEqual(strip_program_notes(content), said)

    def test_your_own_words_are_untouched_by_both(self):
        from yvsai.store.settings import title_from_text
        from yvsai.ui.render import strip_program_notes

        said = "fix the fog rule, it runs off the edge"
        self.assertEqual(strip_program_notes(said), said)
        self.assertEqual(title_from_text(said), said)


if __name__ == "__main__":
    unittest.main()
