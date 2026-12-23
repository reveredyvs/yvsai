"""The fourteen tools that described nothing."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def summary(view) -> str:
    return "" if not view else str(view.get("summary", ""))


def body(view) -> str:
    return (
        "" if not view else " ".join(str(x) for x in (view.get("items") or []))
    )


class ASpawnIsASeat(unittest.TestCase):
    def view(self, result: str):
        from yvsai.tools.agent import AgentSpawn

        return AgentSpawn().view({"goal": "audit the glyphs"}, result)

    def test_it_says_only_the_name_was_taken(self):
        # The real sentence, taken from the tool rather than
        # remembered.
        v = self.view(
            "[agent 'glyph-audit' (4f9c1a) started on: audit the glyphs. It "
            "runs in the background — do not wait for it.]"
        )
        self.assertEqual(summary(v), "started as glyph-audit")
        self.assertNotIn("4f9c1a", summary(v) + body(v))
        from yvsai.ui import fog, render

        drawn = render._summary_for(v, 60)
        self.assertIn("glyph-audit", drawn)
        self.assertLessEqual(render.visible_len(drawn), fog.fields(60)[1])

    def test_the_tagged_wording_parses(self):
        # The current shape: [System: …] rather than a bare bracket,
        # and a longer instruction paragraph behind it.
        v = self.view(
            "[System: agent 'glyph-audit' (4f9c1a) started on: audit the "
            "glyphs. Its report is delivered to you as a message when it "
            "finishes, so do not poll for it, and do not do the work you "
            "just delegated. Anything else, or end your turn.]"
        )
        self.assertEqual(summary(v), "started as glyph-audit")

    def test_the_older_wording_still_parses(self):
        v = self.view("[agent 4f9c1a started on: audit the glyphs.]")
        self.assertIn("4f9c1a", summary(v))

    def test_the_instruction_paragraph_does_not_reach_the_screen(self):
        v = self.view(
            "[agent 4f9c1a started on: x. It runs in the background]"
        )
        self.assertNotIn("do not wait", summary(v) + body(v))
        self.assertNotIn("background", summary(v) + body(v))

    def test_a_spawn_that_failed_describes_nothing(self):
        self.assertIsNone(self.view("error: could not start agent 4f9c1a"))


class AMessageAndAKill(unittest.TestCase):
    DELIVERED = (
        "[delivered to 4f9c1a]",
        "[System: delivered to 4f9c1a. It arrives before that agent's "
        "next step; its reply, if any, comes to you as a message.]",
    )
    KILLED = (
        "[agent 4f9c1a stopped]",
        "[System: agent '4f9c1a' (4f9c1a) stopped. Its result file and "
        "whatever it wrote are still on disk; no report will arrive.]",
    )

    def test_a_delivered_message_carries_what_was_said(self):
        from yvsai.tools.agent import AgentMessage

        for result in self.DELIVERED:
            with self.subTest(result=result[:30]):
                v = AgentMessage().view(
                    {"agent_id": "4f9c1a", "text": "also check palette.py"},
                    result,
                )
                self.assertIn("delivered", summary(v))
                self.assertIn("palette.py", body(v))

    def test_a_kill_says_the_result_survives(self):
        from yvsai.tools.agent import AgentKill

        for result in self.KILLED:
            with self.subTest(result=result[:30]):
                v = AgentKill().view({"agent_id": "4f9c1a"}, result)
                self.assertIn("stopped", summary(v))
                self.assertIn("result", body(v).lower())
                self.assertNotIn("findings", body(v).lower())


class JobsReadAsJobs(unittest.TestCase):
    def test_the_list_counts_them_and_leads_with_the_command(self):
        from yvsai.tools.job_tools import JobStatus

        out = (
            "job 4 · running after 3m12s · make check\n"
            "job 5 · exited after 41s, exit 0 · npm run build"
        )
        v = JobStatus().view({}, out)
        self.assertIn("2 jobs", summary(v))
        first = (v.get("items") or [""])[0]
        self.assertLess(
            first.index("make check"),
            first.index("running"),
            "the number and the state come before the command",
        )

    def test_no_jobs_says_so_rather_than_counting_to_zero(self):
        from yvsai.tools.job_tools import JobStatus

        self.assertIn(
            "no", summary(JobStatus().view({}, "no background jobs"))
        )

    def test_a_killed_job_keeps_a_pointer_to_its_log(self):
        from yvsai.tools.job_tools import JobKill

        v = JobKill().view({"id": 4}, "[job 4 stopped]")
        self.assertIn("stopped", summary(v))

    def test_a_job_that_had_already_finished_says_that_instead(self):
        from yvsai.tools.job_tools import JobKill

        v = JobKill().view({"id": 5}, "[job 5 was already exited]")
        self.assertIn("already", summary(v))


class SkillsSayTheyAreInEffect(unittest.TestCase):
    """The repo's own words."""

    def test_a_loaded_skill_is_in_effect(self):
        from yvsai.tools.skill_tools import SkillLoad

        v = SkillLoad().view(
            {"name": "systematic-debugging"},
            "# Systematic Debugging\n\nFind root cause before fixes.\n",
        )
        self.assertIn("in effect", summary(v))

    def test_the_list_counts_and_names(self):
        from yvsai.tools.skill_tools import SkillList

        out = "- a: does a\n- b: does b\n- c: does c"
        v = SkillList().view({}, out)
        self.assertIn("3 skills", summary(v))
        self.assertIn("a", body(v))

    def test_a_draft_says_it_is_not_live_yet(self):
        from yvsai.tools.skill_tools import SkillDraft

        v = SkillDraft().view({"name": "fog-rule"}, "drafted fog-rule")
        self.assertIn("not live", summary(v).lower())
        self.assertIn("/skills accept fog-rule", body(v))


class SudoSaysNothingRan(unittest.TestCase):
    def test_the_queue_position_and_that_nothing_happened(self):
        from yvsai.tools.sudo_tool import SudoRequest

        v = SudoRequest().view(
            {"command": "apt install -y ripgrep", "why": "the sweep"},
            "[Queued as #1: sudo -k -A apt install -y ripgrep. Nothing has "
            "run; the user decides.]",
        )
        self.assertIn("#1", summary(v))
        self.assertIn("not run", summary(v).lower())


class RecallCountsWhatItFound(unittest.TestCase):
    def test_sessions(self):
        from yvsai.tools.recall import SessionSearch

        out = (
            "#182  2026-08-20 11:04  glyph audit\n"
            "#177  2026-08-14 09:31  status bar\n"
            "session_search(query=…, session_id=N) to search inside one"
        )
        self.assertIn("2 sessions", summary(SessionSearch().view({}, out)))

    def test_exchanges_inside_one(self):
        from yvsai.tools.recall import SessionSearch

        out = (
            "#182 glyph audit · 40 messages · 3 matching\n"
            "began m0 you: the start\n"
            "m4 you: …a…\nm9 tool bash: …b…\nm12 assistant: …c…\n"
            "ended m39 assistant: done"
        )
        v = SessionSearch().view({"query": "x", "session_id": 182}, out)
        self.assertIn("3 exchanges", summary(v))

    def test_nothing_found_is_not_zero_of_something(self):
        from yvsai.tools.recall import SessionSearch

        v = SessionSearch().view({}, "no past conversation mentions 'zzz'")
        self.assertIn("nothing", summary(v).lower())


class AnMcpToolCannotDescribeItself(unittest.TestCase):
    def test_a_result_reports_its_size(self):
        from yvsai.tools.registry import mcp_view

        v = mcp_view("x" * 1800)
        self.assertIn("kB", summary(v))

    def test_a_small_result_still_reports_something(self):
        from yvsai.tools.registry import mcp_view

        self.assertTrue(summary(mcp_view("ok")))

    def test_an_error_shows_the_servers_own_message(self):
        from yvsai.tools.registry import mcp_view

        v = mcp_view('error: relation "users" does not exist')
        self.assertIn("users", summary(v))


if __name__ == "__main__":
    unittest.main()


class TheSentenceIsRealNotRemembered(unittest.TestCase):
    """The view parses a sentence written three functions away."""

    def test_a_real_spawn_is_summarised_not_dumped(self):
        import tempfile as tf

        from yvsai.core import agents
        from yvsai.tools.agent import AgentSpawn

        with tf.TemporaryDirectory() as d:
            import os

            prev = os.environ.get("YVSAI_HOME")
            os.environ["YVSAI_HOME"] = d
            try:
                root = agents.create(goal="root", depth=0)
                # Put back, not left set. A module global that
                # says which agent this PROCESS is, left set,
                # makes every module after this one look like a
                # subagent.
                self.addCleanup(agents.set_self, agents.me())
                agents.set_self(root)
                spec = agents.create(
                    goal="audit every glyph in theme.py",
                    parent=root.id,
                    depth=1,
                    name=agents.derive_name("audit every glyph", set()),
                )
                sentence = (
                    f"[agent '{spec.name}' ({spec.id}) started on: "
                    f"{spec.goal}. It runs in the background — do not wait "
                    f"for it.]"
                )
                v = AgentSpawn().view({"goal": spec.goal}, sentence)
                self.assertIsNotNone(v, "the real wording did not parse")
                self.assertEqual(v["summary"], "started")
                self.assertTrue(
                    AgentSpawn().row({"goal": spec.goal}).startswith(spec.name)
                )
                self.assertNotIn("do not wait", v["summary"])
            finally:
                if prev is None:
                    os.environ.pop("YVSAI_HOME", None)
                else:
                    os.environ["YVSAI_HOME"] = prev


class AnAnswerIsTheAnswer(unittest.TestCase):
    """ask_user showed the question and cut off the reply."""

    def view(self, result: str):
        from yvsai.tools.ask import AskUser

        return AskUser().view({"question": "where should it live?"}, result)

    def test_it_leads_with_what_they_chose(self):
        v = self.view(
            "[the user was asked: where should it live?]\nThey chose: on disk"
        )
        self.assertIn("on disk", summary(v))
        self.assertNotIn("was asked", summary(v))

    def test_several_choices_all_survive(self):
        v = self.view(
            "[the user was asked: which?]\nThey chose: failures; writes"
        )
        self.assertIn("failures", summary(v))
        self.assertIn("writes", summary(v))

    def test_a_note_is_kept_but_does_not_crowd_the_choice(self):
        v = self.view(
            "[the user was asked: which?]\nThey chose: on disk\n"
            "They added: but keep the index in memory"
        )
        self.assertIn("on disk", summary(v))
        self.assertIn("index in memory", body(v))

    def test_free_text_with_no_choice_is_still_an_answer(self):
        # "They can always write free text instead of choosing", says
        # the tool's own description, so an answer with no label is
        # ordinary.
        v = self.view(
            "[the user was asked: which?]\nThey added: neither, do both"
        )
        self.assertIn("neither, do both", summary(v) + body(v))

    def test_no_answer_says_so_and_is_not_a_choice(self):
        v = self.view(
            "[the user was asked: which?]\nThey gave no answer. Do not treat "
            "that as agreement."
        )
        self.assertIn("no answer", summary(v).lower())

    def test_nobody_to_ask_is_a_third_thing(self):
        v = self.view(
            "[there is no one to ask — this session has no interactive "
            "prompt. Decide it yourself.]"
        )
        self.assertIn("no one to ask", summary(v))

    def test_a_broken_ask_describes_nothing(self):
        self.assertIsNone(self.view("error: could not ask: boom"))


class AConfirmationDoesNotCutAWordInHalf(unittest.TestCase):
    """`goal[:120]` sliced wherever 120 landed."""

    def note(self, goal):
        from yvsai.tools.agent import spawn_note

        return spawn_note("probe", "4f9c1a", goal)

    def test_a_long_goal_ends_on_a_word(self):
        goal = (
            "audit every glyph in the renderer and report which ones "
            "break alignment when the terminal is narrow, using the "
            "write_file tool for the summary"
        )
        head = self.note(goal).split(". Its report")[0]
        self.assertTrue(head.endswith("…"), head)
        self.assertNotIn("write_fi.", head)
        for word in head.split("started on: ")[1].rstrip("…").split():
            self.assertIn(word, goal)

    def test_a_short_goal_is_left_exactly_alone(self):
        note = self.note("audit the glyphs")
        self.assertIn("started on: audit the glyphs.", note)
        self.assertNotIn("…", note)
