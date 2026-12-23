"""Every door a message reaches a model by, and what it carries."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "yvsai"

# What a door's content is.
TURN = "the person's words, in <user_message_…> (or the phone's note)"
NOTE = "a harness note, through provenance.system_note (test_injections_found)"
REPORT = "another agent's or a peer's text, in its own envelope"
TOOL = "a tool result: untrusted_data, or the program's own answer"
SYSTEM = "a system prompt: this program's text, frozen"
COPY = "a stored or in-flight row rebuilt, its content as it was"
REPLY = "a model's own reply, sent back as its assistant turn"
MATERIAL = (
    "a conversation handed to a side reader: the ask a note, each row in "
    "its own container (provenance.row)"
)
BARE = "TO FIX: reaches a model with no envelope"

DOORS = {
    # --- the main turn -------------------------------------------------
    ("core/session.py", "_send", "user"): TURN,
    ("core/session.py", "_send", "assistant"): REPLY,
    ("core/session.py", "_send", "tool"): TOOL,
    ("core/session.py", "_interject", "user"): TURN,
    ("core/session.py", "_with_note", "user"): NOTE,
    ("core/session.py", "splice_tail", "user"): NOTE,
    ("core/session.py", "_reorient", "user"): NOTE,
    ("core/session.py", "_carry_todo", "user"): NOTE,
    # The one re-ask of an empty reply: the cut or thought-only note.
    ("core/session.py", "_reask_empty", "user"): NOTE,
    # A plugin's hooks (core/plugin_hooks.py): what SessionStart and
    # UserPromptSubmit added, ahead of the user's message
    ("core/session.py", "_plugin_context", "user"): NOTE,
    # A skill typed by name: the program's note, the skill's text in the
    # untrusted_data a skill_load result rides (harness.typed_skill_note).
    ("core/session.py", "_typed_skill_context", "user"): NOTE,
    # A skill a plugin agent's type loads ahead of its first request: the
    # typed skill's shape (harness.preloaded_skill_note).
    ("core/child.py", "_preload_skills", "user"): NOTE,
    # A plugin's onboarding skill, after its install, the same note
    ("core/session.py", "_onboard_context", "user"): NOTE,
    ("core/session.py", "_channel_message", "user"): NOTE,
    # The note `/agent <type> <task>` puts ahead of the task
    # (harness.agent_asked_note).
    ("core/session.py", "_agent_ask_context", "user"): NOTE,
    ("core/session.py", "_voice_context", "user"): NOTE,
    ("core/session.py", "_plugin_continue", "user"): NOTE,
    ("core/session.py", "_plugin_continue", "assistant"): REPLY,
    ("core/session.py", "_plugin_compacted", "user"): NOTE,
    # PostToolBatch's context ahead of the next request, and a prompt
    # hook's ask: a note, the plugin's text in its envelope
    # (`plugin_hooks._asked_text`).
    ("core/session.py", "_plugin_batch", "user"): NOTE,
    ("core/session.py", "_hook_model", "user"): NOTE,
    ("core/session.py", "_system_message", "system"): SYSTEM,
    ("app.py", "_apply_move", "user"): NOTE,
    ("app.py", "_record_command", "user"): NOTE,
    ("app.py", "shell", "user"): NOTE,
    # An agent's report in its envelope, and the ask note.
    ("app.py", "send", "user"): REPORT,
    # Off the turn: agent reports, a peer's mail (a note with the message
    # as its sibling), a wake's note.
    ("app.py", "_submit.work", "user"): NOTE,
    ("commands/goal.py", "_start", "user"): NOTE,
    ("core/background.py", "check_jobs", "user"): NOTE,
    ("core/background.py", "tell_watches", "user"): NOTE,
    # A background workflow ended: its note, the result as untrusted_data
    # after it (core/harness.py, `workflow_notice`).
    ("core/background.py", "check_workflows", "user"): NOTE,
    # The security review's wake: its note, the reviewer's words as
    # untrusted_data after it (core/security/deliver.py, `note`).
    ("core/security/deliver.py", "wake", "user"): NOTE,
    ("core/background.py", "check_cron", "user"): NOTE,
    ("core/background.py", "check_unheard", "user"): NOTE,
    ("core/loopdriver.py", "step", "user"): NOTE,
    ("core/loopdriver.py", "drift", "user"): NOTE,
    ("core/loopdriver.py", "pause_tick", "user"): NOTE,
    # --- a child -------------------------------------------------------
    ("core/child.py", "_deliver_inbox", "user"): REPORT,
    # --- rows rebuilt, not written --------------------------------------
    ("core/client.py", "close_tool_tail", "assistant"): COPY,
    ("core/client.py", "repair_history", "?"): COPY,
    ("core/client.py", "repair_history", "tool"): COPY,
    ("core/client.py", "strip_media", "?"): COPY,
    ("core/compaction.py", "_summary_block", "?"): COPY,
    ("core/compaction.py", "externalise", "?"): COPY,
    ("core/compaction.py", "sanitize_tool_pairs", "?"): COPY,
    ("core/shared.py", "_messages", "?"): COPY,
    ("store/settings.py", "_to_messages", "?"): COPY,
    ("core/agent_state.py", "message_from_json", "?"): COPY,
    # Built only to ask `compaction.is_summary`; never sent.
    ("core/dream/read.py", "material", "?"): COPY,
    # --- the loop's checker ---------------------------------------------
    ("core/loopdriver.py", "check", "system"): SYSTEM,
    ("core/loopdriver.py", "check", "assistant"): REPLY,
    ("core/loopdriver.py", "check", "tool"): TOOL,
    # The case or the drift ask, a note with its parts in containers after
    # it, and the two follow-up asks, notes.
    ("core/loopdriver.py", "check", "user"): NOTE,
    # --- the advisor and the critic -------------------------------------
    # The turn's own system message, sent again as the turn sent it.
    ("core/session.py", "_advisor_request", "system"): SYSTEM,
    ("core/session.py", "_advisor", "assistant"): REPLY,
    ("core/session.py", "_advisor", "tool"): TOOL,
    # The ask a note, the role in it, the focus the agent's own envelope
    # beside it.
    ("core/session.py", "_advisor_request", "user"): NOTE,
    # How many messages a cut to the advisor's window left out.
    ("core/advisor.py", "advisor_cut", "user"): NOTE,
    # --- side calls -----------------------------------------------------
    ("app.py", "_qq_messages", "system"): SYSTEM,
    # The contract a note, the question the user's envelope after it.
    ("app.py", "_qq_messages", "user"): NOTE,
    ("app.py", "maybe_title.work", "user"): MATERIAL,
    ("core/session.py", "do_compact.summarize", "user"): MATERIAL,
    ("core/session.py", "do_compact._whole", "user"): NOTE,
    ("core/compaction.py", "summarise_middle", "user"): MATERIAL,
    # The dreamer's two stages: the stage's frozen instructions, and its
    # material
    ("core/dream/run.py", "ask_for.ask", "system"): SYSTEM,
    ("core/dream/run.py", "ask_for.ask", "user"): MATERIAL,
    # The security review: on the session's model, the turn's own system
    # message and the ask, a note with the diff in a data envelope beside
    # it
    ("core/security/review.py", "same_model_request", "system"): SYSTEM,
    ("core/security/review.py", "same_model_request", "user"): NOTE,
    ("core/security/review.py", "diff_only_request", "system"): SYSTEM,
    ("core/security/review.py", "diff_only_request", "user"): NOTE,
}

OTHER = {
    ("core/child.py", "YOUR TASK"): REPORT,
}


def doors() -> set[tuple[str, str, str]]:
    found = set()
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))

        def walk(node, where, rel=rel):
            for child in ast.iter_child_nodes(node):
                here = where
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    # The whole chain: `work` is four doors
                    # in app.py, one of them the titler's
                    here = (
                        child.name
                        if where == "<module>"
                        else f"{where}.{child.name}"
                    )
                if isinstance(child, ast.Call):
                    fn = child.func
                    name = getattr(fn, "id", getattr(fn, "attr", None))
                    if name == "Message":
                        first = child.args[0] if child.args else None
                        role = (
                            first.value
                            if isinstance(first, ast.Constant)
                            else "?"
                        )
                        found.add((rel, here, role))
                walk(child, here)

        walk(tree, "<module>")
    return found


class EveryDoorIsClassified(unittest.TestCase):
    def test_the_doors_are_exactly_the_known_ones(self):
        self.assertEqual(doors(), set(DOORS))

    def test_the_child_brief_is_where_it_was_found(self):
        src = (SRC / "core/child.py").read_text(encoding="utf-8")
        for _rel, marker in OTHER:
            self.assertIn(marker, src)


class TheWorkList(unittest.TestCase):
    LEFT: set = set()

    def test_the_work_list_is_what_is_left(self):
        bare = {k for k, v in {**DOORS, **OTHER}.items() if v == BARE}
        self.assertEqual(bare, self.LEFT)


if __name__ == "__main__":
    unittest.main()
