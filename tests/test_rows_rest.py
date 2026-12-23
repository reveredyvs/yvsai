"""Every tool row the agents and files passes do not own reads as words."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from rowsheet import RAW, Band, head_of, memory, registered  # noqa: E402


# A todo list that saves nowhere: one built with no home writes the shared test
# home's `todo.json`, which a later test's session reads.
def _nowhere():
    return ("", 0)


class _Rows(unittest.TestCase):
    cols = 100

    def setUp(self):
        self.band = Band(self.cols)
        self.addCleanup(self.band.close)

    def draw(self, tool, args, result, ok=True):
        """One call on a row of its own, and that row: a batch is ended first,
        so two calls in one test are two heads, not a batch."""
        self.band.render.end_batch()
        before = len(self.band.rows())
        self.band.call(tool, args, result, ok=ok)
        return self.band.rows()[before]

    def assertWords(self, row):
        for pat in RAW:
            self.assertIsNone(pat.search(row), f"{pat.pattern!r} in {row!r}")
        self.assertNotIn(" done", row.rstrip()[-6:])


# -------------------------------------------------------------------------- A
# second opinion, the roster


class TheAdvisor(_Rows):
    def tool(self):
        from yvsai.tools.advisor import AdvisorTool

        return AdvisorTool()

    VERDICT = (
        "- The retry loop never resets the backoff after a success.\n"
        "- A 429 is retried without reading Retry-After.\n"
        "Otherwise sound."
    )

    def test_a_critique_names_what_it_is_of(self):
        row = self.draw(
            self.tool(),
            {"mode": "critic", "focus": "the retry logic in client.py"},
            self.VERDICT,
        )
        self.assertEqual(
            self.band.arg(row, "Advisor"),
            "critique · the retry logic in client.py",
        )

    def test_the_result_is_the_count_without_the_mode_again(self):
        row = self.draw(self.tool(), {"mode": "critic"}, self.VERDICT)
        self.assertEqual(self.band.result(row), "2 concerns")
        self.assertEqual(self.band.arg(row, "Advisor"), "critique")

    def test_advice_is_advice(self):
        row = self.draw(self.tool(), {"mode": "advise"}, "Keep going.")
        self.assertEqual(self.band.arg(row, "Advisor"), "advice")
        self.assertEqual(self.band.result(row), "2 words")


class TheRoster(_Rows):
    def tool(self):
        from yvsai.tools.roster_tool import AgentsHere

        return AgentsHere()

    MANY = (
        "3 in /home/sam/yvsai:\n"
        "  alpha-polaris (you) · 12m · working\n"
        "  bravo-vega · 3m — fixing the band [goal] · idle · last edit 2m "
        "ago: src/yvsai/ui/fog.py\n"
        "  code-sweep · alpha-polaris's agent · 1m · working"
    )

    def test_it_counts_the_others_in_words(self):
        row = self.draw(self.tool(), {}, self.MANY)
        self.assertEqual(self.band.result(row), "2 others here")
        self.assertEqual(self.band.arg(row, "Agents"), "this directory")

    def test_alone_says_so(self):
        row = self.draw(
            self.tool(),
            {},
            "only this session (alpha-polaris) is working in /x",
        )
        self.assertEqual(self.band.result(row), "only you")

    def test_the_fold_lists_them_without_the_kind_tags(self):
        self.draw(self.tool(), {}, self.MANY)
        body = "\n".join(self.band.opened())
        self.assertIn("bravo-vega", body)
        self.assertIn("code-sweep", body)
        self.assertNotIn("[goal]", body)

    def test_junk_arguments_do_not_reach_the_row(self):
        row = self.draw(self.tool(), {"x": 1}, self.MANY)
        self.assertWords(row)


class APeerMessage(_Rows):
    ARGS = {
        "to": "bravo-vega",
        "did": "I moved Row.prose into fog._parts",
        "text": (
            "Stay off src/yvsai/ui/fog.py for ten minutes, I'm rewriting "
            "_parts and it will conflict."
        ),
    }

    def tool(self):
        from yvsai.tools.roster_tool import PeerMessage

        return PeerMessage()

    def test_the_row_names_who_and_says_what_not_key_value(self):
        row = self.draw(
            self.tool(),
            self.ARGS,
            "delivered to bravo-vega — it reads it when its next turn starts",
        )
        self.assertWords(row)
        self.assertTrue(
            self.band.arg(row, "Peer").startswith("bravo-vega · Stay off"),
            row,
        )

    def test_the_result_says_what_became_of_it(self):
        row = self.draw(
            self.tool(),
            self.ARGS,
            "delivered to bravo-vega — it reads it when its next turn starts",
        )
        self.assertEqual(self.band.result(row), "delivered")

    def test_a_woken_peer_is_said(self):
        row = self.draw(
            self.tool(),
            self.ARGS,
            "delivered to bravo-vega — it was idle and has been woken to read it",
        )
        self.assertEqual(self.band.result(row), "delivered, woke it")

    def test_a_peer_that_has_not_started_is_said(self):
        row = self.draw(
            self.tool(),
            self.ARGS,
            "sent to bravo-vega, not read yet: that session has not started "
            "— nobody has typed in it — so it is not woken.",
        )
        self.assertEqual(self.band.result(row), "not started yet")

    def test_the_fold_carries_the_message_and_what_led_to_it(self):
        self.draw(
            self.tool(),
            self.ARGS,
            "delivered to bravo-vega — it reads it when its next turn starts",
        )
        body = "\n".join(self.band.opened())
        self.assertIn("it will conflict.", body)
        self.assertIn("I moved Row.prose into fog._parts", body)


class TheAsk(_Rows):
    def tool(self):
        from yvsai.tools.ask import AskUser

        return AskUser()

    def reply(self, qs, answers):
        from yvsai.core.ask import format_answers, normalise_all

        return format_answers(normalise_all({"questions": qs}), answers)

    def qs(self, *topics):
        return [
            {
                "header": t,
                "question": f"Which {t.lower()}?",
                "options": [{"label": "a"}, {"label": "b"}],
            }
            for t in topics
        ]

    def test_topics_are_a_list_joined_with_commas(self):
        qs = self.qs("Storage", "Surfaces", "Name")
        row = self.draw(
            self.tool(),
            {"questions": qs},
            self.reply(qs, [(["a"], ""), (["b"], ""), (["a"], "")]),
        )
        self.assertEqual(self.band.arg(row, "Ask"), "Storage, Surfaces, Name")
        self.assertEqual(self.band.result(row), "3 answered")

    def test_past_three_topics_are_counted(self):
        qs = self.qs("Storage", "Surfaces", "Name", "Colour")
        row = self.draw(
            self.tool(),
            {"questions": qs},
            self.reply(qs, [(["a"], "")] * 4),
        )
        self.assertEqual(
            self.band.arg(row, "Ask"), "Storage, Surfaces, Name +1"
        )

    def test_a_long_written_answer_is_cut_on_a_word(self):
        from yvsai.core.ask import Question, format_answer

        q = Question(question="Where should it live?", header="", options=[])
        said = "in the state home, beside the settings, never in the repo"
        row = self.draw(
            self.tool(),
            {"question": "Where should it live?"},
            format_answer(q, [], said),
        )
        res = self.band.result(row)
        self.assertTrue(res.endswith("…"), res)
        self.assertTrue(said.startswith(res[:-1].rstrip(" ,")), res)


class APhoneMessage(_Rows):
    def tool(self):
        from yvsai.tools.remote_message import RemoteMessage

        return RemoteMessage()

    def test_the_verb_is_a_whole_word(self):
        row = self.draw(self.tool(), {"text": "The build is green."}, "sent")
        self.assertIn(" Phone ", row)
        self.assertNotIn("Telegra ", row)

    def test_the_result_says_sent_or_what_came_back(self):
        row = self.draw(self.tool(), {"text": "Build is green."}, "sent")
        self.assertEqual(self.band.result(row), "sent")
        row = self.draw(
            self.tool(), {"text": "Ship it?", "wait": True}, "Their reply: go"
        )
        self.assertEqual(self.band.result(row), "replied")

    def test_the_old_key_is_kept_for_whoever_read_it(self):
        v = self.tool().view({"text": "x"}, "sent")
        self.assertEqual(v["text"], "sent")


# --------------------------------------------------------------------------
# Plans, specs, the scratchpad


class TheDocuments(_Rows):
    def spec(self):
        from yvsai.tools.plan import SpecWrite

        return SpecWrite()

    def plan(self):
        from yvsai.tools.plan import PlanWrite

        return PlanWrite()

    def test_the_spec_row_names_its_title_not_a_markdown_heading(self):
        row = self.draw(
            self.spec(),
            {"text": "# Readable rows\n\nEvery tool row reads as words.\n"},
            "spec written, 1,204 characters. /spec shows it. Call "
            "ask_for_approval when it is done.",
        )
        self.assertEqual(self.band.arg(row, "Spec"), "Readable rows")
        self.assertEqual(self.band.result(row), "written · 1,204 chars")

    def test_an_appended_slice_says_appended(self):
        row = self.draw(
            self.plan(),
            {"text": "## Step 3\n\nThe sheet.", "append": True},
            "plan written, 3,404 characters. /plan shows it. Call "
            "ask_for_approval when it is done.",
        )
        self.assertEqual(self.band.arg(row, "Plan"), "Step 3")
        self.assertEqual(self.band.result(row), "appended · 3,404 chars")

    def test_asking_for_approval_says_what_is_on_screen(self):
        from yvsai.tools.plan import STOP_AND_WAIT, AskForApproval

        row = self.draw(
            AskForApproval(),
            {"summary": "Tool rows say what happened in words"},
            STOP_AND_WAIT["spec"],
        )
        self.assertWords(row)
        self.assertIn(" Review ", row)
        self.assertEqual(self.band.result(row), "spec on screen")
        row = self.draw(
            AskForApproval(), {"summary": "How"}, STOP_AND_WAIT["plan"]
        )
        self.assertEqual(self.band.result(row), "plan on screen")


class TheScratchpad(_Rows):
    def test_each_operation_names_itself_in_a_batch(self):
        from yvsai.tools.scratch import ScratchClear, ScratchRead, ScratchWrite

        note = "fog._parts middle-elides every tool argument"
        self.band.call(
            ScratchWrite(),
            {"text": note},
            "noted — scratchpad is now 45 chars",
        )
        self.band.call(ScratchRead(), {}, note + "\n")
        self.band.call(ScratchClear(), {}, "scratchpad cleared")
        body = self.band.opened()
        joined = "\n".join(body)
        self.assertIn("noted · 45 chars", joined)
        self.assertIn("read · 45 chars", joined)
        self.assertIn("cleared", joined)
        for r in body:
            self.assertWords(r)

    def test_the_note_is_the_argument(self):
        from yvsai.tools.scratch import ScratchWrite

        row = self.draw(
            ScratchWrite(),
            {"text": "Row.prose is never set for tool rows"},
            "noted — scratchpad is now 37 chars",
        )
        self.assertEqual(
            self.band.arg(row, "Scratch"),
            "Row.prose is never set for tool rows",
        )

    def test_an_empty_pad_reads_empty(self):
        from yvsai.tools.scratch import ScratchRead

        row = self.draw(ScratchRead(), {}, "scratchpad is empty")
        self.assertEqual(self.band.result(row), "empty")


class TheTodoList(_Rows):
    ITEMS = [
        {"text": "Survey every tool row", "state": "done"},
        {"text": "Write the failing tests", "state": "doing"},
        {"text": "Give each tool a header", "state": "pending"},
        {"text": "Draw the before/after sheet", "state": "pending"},
    ]

    def setUp(self):
        super().setUp()
        from yvsai.core.todo import Todo
        from yvsai.tools.todo import TodoTool

        self.tool = TodoTool(Todo(home=_nowhere))

    def write(self, items):
        args = {} if items is None else {"items": items}
        result = self.tool.run(**args)
        return self.draw(self.tool, args, result)

    def test_the_argument_is_the_step_being_worked_on_never_a_repr(self):
        row = self.write(self.ITEMS)
        self.assertWords(row)
        self.assertEqual(self.band.arg(row, "Todo"), "Write the failing tests")

    def test_the_result_is_how_much_is_left(self):
        row = self.write(self.ITEMS)
        self.assertEqual(self.band.result(row), "3 of 4 left")

    def test_a_rewrite_that_changed_nothing_says_nothing(self):
        # The common case, and `test_todo_strip` already holds that a
        # line for it is noise: the column stays empty, never `done`.
        self.write(self.ITEMS)
        row = self.write(self.ITEMS)
        self.assertEqual(self.band.result(row), "")

    def test_all_done(self):
        row = self.write([dict(i, state="done") for i in self.ITEMS])
        self.assertEqual(self.band.result(row), "all 4 done")

    def test_cleared(self):
        self.write(self.ITEMS)
        row = self.write([])
        self.assertEqual(self.band.result(row), "cleared")

    def test_reading_it_back(self):
        self.write(self.ITEMS)
        row = self.write(None)
        self.assertEqual(self.band.arg(row, "Todo"), "the list")
        self.assertEqual(self.band.result(row), "3 of 4 left")

    def test_the_fold_is_the_list_with_its_marks(self):
        self.write(self.ITEMS)
        body = "\n".join(self.band.opened())
        # The marks the strip above the composer draws, so the two
        # lists read alike; each a different shape, so NO_COLOR keeps
        # them apart.
        self.assertIn("▪ Survey every tool row", body)
        self.assertIn("▸ Write the failing tests", body)
        self.assertIn("▫ Give each tool a header", body)

    def test_items_that_are_not_a_list_do_not_reach_the_row(self):
        self.assertEqual(
            head_of(self.tool, {"items": "do a thing"}), "the list"
        )


class TheGoal(_Rows):
    def tool(self):
        from yvsai.tools.goal import GoalTool

        return GoalTool()

    def head(self, args):
        return head_of(self.tool(), args)

    def test_a_goal_is_cut_at_its_tail_on_a_word(self):
        from yvsai.ui import fog

        head = self.head(
            {
                "goal": "Every tool row reads as words: no reprs, no "
                "key=value dumps, and no done where an outcome exists"
            }
        )
        self.assertIsInstance(head, fog.Prose)

    def test_a_plan_update_names_its_fields_not_their_values(self):
        head = self.head({"route": "survey, test, fix", "proof": "the sheet"})
        self.assertEqual(head, "plan: proof, route")

    def test_reading_and_finishing_say_so_in_words(self):
        self.assertEqual(self.head({}), "the current goal")
        self.assertEqual(self.head({"done": True}), "mark it done")

    def test_a_plan_update_says_updated_not_the_goal_again(self):
        tool = self.tool()
        tool._summary = ""
        v = tool.view(
            {"route": "survey, test, fix"},
            "plan updated (route) for 'x'. The user can see it with /goal.",
        )
        self.assertEqual(v["summary"], "plan updated")


class Memory(_Rows):
    WRITE = {
        "name": "fog-rows-prose",
        "kind": "project",
        "tier": "durable",
        "description": "Tool rows crop text arguments at the tail on a word",
        "body": "fog._parts middle-elides every argument.\n\nNot a sentence.",
    }

    def setUp(self):
        super().setUp()
        self.mem, self.tools, gone = memory()
        self.addCleanup(gone)

    def run_(self, name, args):
        tool = self.tools[name]
        return self.draw(tool, args, tool.run(**args))

    def test_a_write_names_the_page_and_what_it_is_about(self):
        row = self.run_("memory_write", self.WRITE)
        self.assertWords(row)
        self.assertEqual(
            self.band.arg(row, "Memory"),
            "fog-rows-prose · Tool rows crop text arguments at the tail…",
        )
        self.assertEqual(self.band.result(row), "saved · this project")

    def test_a_second_write_to_the_same_name_is_an_update(self):
        self.run_("memory_write", self.WRITE)
        row = self.run_(
            "memory_write",
            dict(self.WRITE, body="Rewritten.\n\nWith a second paragraph."),
        )
        self.assertEqual(self.band.result(row), "updated · this project")

    def test_a_page_about_the_person_says_every_project(self):
        row = self.run_(
            "memory_write",
            dict(self.WRITE, name="who", kind="user", description="sam"),
        )
        self.assertEqual(self.band.result(row), "saved · every project")

    def test_the_short_form_is_the_word_alone(self):
        tool = self.tools["memory_write"]
        view = tool.view(self.WRITE, tool.run(**self.WRITE))
        self.assertEqual(view["short"], "saved")
        # Widest first, for a column that takes the widest whole form.
        self.assertEqual(view["forms"], ["saved · this project", "saved"])

    def test_the_write_fold_says_where_it_went_in_words(self):
        self.run_("memory_write", self.WRITE)
        body = "\n".join(self.band.opened())
        self.assertIn("this project", body)
        self.assertNotIn("[", body)

    def test_search_drops_the_limit_and_lists_its_hits(self):
        self.run_("memory_write", self.WRITE)
        row = self.run_(
            "memory_search", {"query": "fog rows prose", "limit": 5}
        )
        self.assertEqual(self.band.arg(row, "Memory"), "fog rows prose")
        self.assertEqual(self.band.result(row), "1 match")
        self.assertIn("fog-rows-prose", "\n".join(self.band.opened()))

    def test_the_list_says_which_pages_and_folds_them(self):
        self.run_("memory_write", self.WRITE)
        row = self.run_("memory_list", {})
        self.assertEqual(self.band.arg(row, "Memory"), "every page")
        self.assertEqual(self.band.result(row), "1 page")
        self.assertIn("fog-rows-prose", "\n".join(self.band.opened()))
        row = self.run_("memory_list", {"kind": "user"})
        self.assertEqual(self.band.arg(row, "Memory"), "user pages")
        self.assertEqual(self.band.result(row), "no user pages")

    def test_pin_feedback_and_forget_each_say_their_own_word(self):
        self.run_("memory_write", self.WRITE)
        row = self.run_("memory_pin", {"name": "fog-rows-prose", "on": True})
        self.assertWords(row)
        self.assertEqual(self.band.arg(row, "Memory"), "fog-rows-prose")
        self.assertEqual(self.band.result(row), "pinned")
        row = self.run_("memory_pin", {"name": "fog-rows-prose", "on": False})
        self.assertEqual(self.band.result(row), "unpinned")
        row = self.run_(
            "memory_feedback", {"name": "fog-rows-prose", "verdict": "stale"}
        )
        self.assertWords(row)
        self.assertEqual(self.band.result(row), "marked stale")
        row = self.run_("memory_forget", {"name": "fog-rows-prose"})
        self.assertEqual(self.band.result(row), "deleted")

    def test_a_read_says_its_size(self):
        self.run_("memory_write", self.WRITE)
        row = self.run_("memory_read", {"name": "fog-rows-prose"})
        self.assertEqual(self.band.arg(row, "Memory"), "fog-rows-prose")
        self.assertRegex(self.band.result(row), r"^\d+ B$")


class OneRowForAWrite(_Rows):
    """Driven through the real doors: the tool, `Session._page_written` as the
    tool's hook, the Repl's queue and `_flush_lessons`."""

    WRITE = Memory.WRITE

    def setUp(self):
        super().setUp()
        from yvsai.app import Repl
        from yvsai.core.session import Session
        from yvsai.tools.pages_tools import PageWrite

        self.mem, self.tools, gone = memory()
        self.addCleanup(gone)

        band = self.band

        class Here:
            t = band.t
            _page_written = Session._page_written
            _flush_lessons = Session._flush_lessons
            _announce_page_write = Repl._announce_page_write

        self.s = Here()
        self.s.pages_mem = self.mem
        self.s._pending_lessons = []
        self.s._memory_seen = set()
        self.s._retrieval_shown = set()
        for attr in ("on_write", "stage", "pending"):
            self.addCleanup(setattr, PageWrite, attr, vars(PageWrite)[attr])
        PageWrite.on_write = self.s._page_written
        PageWrite.stage = False
        PageWrite.pending = []

    def turn(self, args):
        """One call and the queue flushed after it, as the loop does."""
        tool = self.tools["memory_write"]
        self.draw(tool, args, tool.run(**args))
        self.s._flush_lessons()
        return [r for r in self.band.rows() if "Memory" in r]

    def test_a_write_is_one_row(self):
        rows = self.turn(self.WRITE)
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("⧫", rows[0])
        self.assertIn("saved · this project", rows[0])

    def test_the_write_is_still_marked_seen(self):
        # The hook's other half holds.
        self.turn(self.WRITE)
        self.assertIn("fog-rows-prose@1", self.s._memory_seen)
        self.assertIn("fog-rows-prose", self.s._retrieval_shown)

    def test_a_held_write_still_says_how_to_approve_it(self):
        from yvsai.tools.pages_tools import PageWrite

        PageWrite.stage = True
        rows = self.turn(self.WRITE)
        self.assertEqual(len(rows), 2, rows)
        self.assertIn("/memory approve", rows[1])

    def _run_of(self, own_row: bool) -> list[str]:
        """A search, a write, a search: one verb three times, the shape of
        looking for a page before saving one."""
        from yvsai.core.session import Session

        search, write = self.tools["memory_search"], self.tools["memory_write"]
        hunt = {"query": "fog rows prose", "limit": 5}
        self.band.render.end_batch()
        for tool, args in (
            (search, hunt),
            (write, self.WRITE),
            (search, hunt),
        ):
            with registered(tool):
                if own_row:
                    Session._own_row(self.s, tool.name)
                self.band.call(tool, args, tool.run(**args))
        return [r for r in self.band.rows() if "Memory" in r]

    def test_a_write_is_never_folded_into_a_run_of_its_verb(self):
        rows = self._run_of(own_row=True)
        self.assertEqual(len(rows), 3, rows)
        self.assertIn("saved · this project", rows[1])
        self.assertFalse(any("calls" in r for r in rows), rows)

    def test_the_run_folds_without_it(self):
        # The control: the same three calls with nothing asked do
        # batch, so the test above is reading the band's own decision.
        rows = self._run_of(own_row=False)
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("3 calls", rows[0])

    def test_a_write_with_no_row_of_its_own_keeps_its_notice(self):
        self.s._page_written("feedback: x", False, slug="", say=True)
        self.s._flush_lessons()
        rows = [r for r in self.band.rows() if "Memory" in r]
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("feedback: x", rows[0])


class ASuggestion(_Rows):
    def test_the_result_does_not_restate_the_suggestion(self):
        from yvsai.tools.suggest import SuggestMemory

        text = "The admin wants rows that read as words"
        row = self.draw(
            SuggestMemory(),
            {"text": text},
            "proposed — it will ride back in your report for the agent that "
            "started you to decide on. You did not save it; it did not save.",
        )
        self.assertEqual(self.band.arg(row, "Suggest"), text)
        self.assertEqual(self.band.result(row), "proposed")
        row = self.draw(
            SuggestMemory(),
            {"text": text},
            "already proposed — nothing added.",
        )
        self.assertEqual(self.band.result(row), "already proposed")


class Recall(_Rows):
    def tool(self):
        from yvsai.tools.recall import SessionSearch

        return SessionSearch()

    def test_the_header_says_session_and_message_in_words(self):
        t = self.tool()
        self.assertEqual(
            t.row({"session_id": 524, "around": 37}),
            "session #524 · message 37",
        )
        self.assertEqual(t.row({"session_id": 524}), "session #524")
        self.assertEqual(
            t.row({"session_id": 524, "query": "backoff"}),
            '"backoff" in session #524',
        )
        self.assertEqual(t.row({"query": "retry logic"}), "retry logic")
        self.assertEqual(t.row({}), "recent sessions")

    def test_reading_round_a_message_says_message_not_m37(self):
        row = self.draw(
            self.tool(),
            {"session_id": 524, "around": 37},
            "m36 you: why\nm37 assistant: because\nm38 you: ok",
        )
        self.assertEqual(self.band.result(row), "message 37 and around")
        self.assertNotIn("m37", row)


# --------------------------------------------------------------------------
# Scheduling and jobs


class Scheduling(_Rows):
    CREATED = (
        "scheduled nightly-review: 0 3 * * *. Next fires: 2026-11-29 03:00, "
        "2026-11-30 03:00, 2026-12-01 03:00. Runs while yvsai is open; "
        "install_timer makes it run when yvsai is closed."
    )

    def test_the_verb_is_a_whole_word(self):
        from yvsai.tools.cron import CronList

        row = self.draw(CronList(), {}, "no scheduled tasks in this project")
        self.assertIn(" Cron ", row)
        self.assertNotIn("Schedul ", row)
        self.assertEqual(self.band.result(row), "no tasks")

    def test_a_new_task_says_when_it_next_fires(self):
        from yvsai.tools.cron import CronCreate

        args = {
            "name": "nightly-review",
            "schedule": "0 3 * * *",
            "brief": "Review yesterday's commits.",
        }
        row = self.draw(CronCreate(), args, self.CREATED)
        self.assertEqual(self.band.result(row), "next 2026-11-29 03:00")
        body = "\n".join(self.band.opened())
        self.assertIn("2026-11-30 03:00", body)

    def test_the_gated_headers_are_unchanged(self):
        # The approval card's subject and the stored grant's key.
        from yvsai.tools.cron import CronCreate, CronDelete

        args = {"name": "n", "schedule": "0 3 * * *", "brief": "b"}
        self.assertEqual(CronCreate().header(args), "n · 0 3 * * * · b")
        self.assertEqual(CronDelete().header({"name": "n"}), "n")

    def test_a_listing_counts_its_tasks(self):
        from yvsai.tools.cron import CronList

        listing = (
            "nightly-review  0 3 * * *  [on]  next 2026-11-29 03:00  last: "
            "never run\n    yours · expires in 7d\n"
            "weekly-deps  0 9 * * 1  [paused]  next —  last: ok\n"
            "    yours"
        )
        row = self.draw(CronList(), {}, listing)
        self.assertEqual(self.band.result(row), "2 tasks")

    def test_a_delete_says_deleted_or_that_there_was_none(self):
        from yvsai.tools.cron import CronDelete

        row = self.draw(
            CronDelete(), {"name": "nightly-review"}, "deleted nightly-review"
        )
        self.assertEqual(self.band.result(row), "deleted")
        row = self.draw(
            CronDelete(),
            {"name": "nightly-review"},
            "no task 'nightly-review'",
        )
        self.assertEqual(self.band.result(row), "no such task")

    def test_a_timer_says_installed_and_names_its_files_behind_the_fold(self):
        from yvsai.tools.cron import InstallTimer

        done = (
            "wrote /u/.config/systemd/user/yvsai-cron-n.timer, "
            "/u/.config/systemd/user/yvsai-cron-n.service and turned it on."
        )
        row = self.draw(InstallTimer(), {"name": "nightly-review"}, done)
        self.assertEqual(self.band.result(row), "installed")
        body = "\n".join(self.band.opened())
        self.assertIn("yvsai-cron-n.service", body)
        half = "wrote /u/a.timer, /u/a.service, but systemctl is not here"
        row = self.draw(InstallTimer(), {"name": "nightly-review"}, half)
        self.assertEqual(self.band.result(row), "written, not on")


class Jobs(_Rows):
    def test_the_header_names_the_job(self):
        from yvsai.tools.job_tools import JobKill, JobStatus

        self.assertEqual(JobStatus().row({}), "every job")
        self.assertEqual(JobStatus().row({"id": 4}), "job 4")
        self.assertEqual(JobStatus().row({"id": "4"}), "job 4")
        self.assertEqual(JobKill().row({"id": 4}), "job 4")

    def test_one_job_says_its_state(self):
        from yvsai.tools.job_tools import JobStatus

        row = self.draw(
            JobStatus(),
            {"id": 4},
            "job 4 · running after 3m12s · make check\n  Ran 812 tests",
        )
        self.assertEqual(self.band.result(row), "running 3m12s")


class Sudo(_Rows):
    def test_queued_and_not_run_in_one_short_field(self):
        from yvsai.tools.sudo_tool import SudoRequest

        row = self.draw(
            SudoRequest(),
            {"command": "apt install -y nginx", "why": "the proxy needs it"},
            "[Queued as #1: sudo -k -A apt install -y nginx. Nothing has run; "
            "the user decides.]",
        )
        self.assertEqual(self.band.result(row), "queued #1 · not run")
        self.assertIn("the proxy needs it", "\n".join(self.band.opened()))


class Skills(_Rows):
    def test_a_draft_names_what_it_is_and_says_it_is_not_live(self):
        from yvsai.tools.skill_tools import SkillDraft

        row = self.draw(
            SkillDraft(),
            {
                "name": "release-notes",
                "description": "Write release notes from the git log",
                "body": "Read git log since the last tag.",
            },
            "[Drafted 'release-notes' at /h/skills/.drafts/release-notes. Not "
            "active until the user runs /skills accept release-notes.]",
        )
        self.assertEqual(
            self.band.arg(row, "Draft"),
            "release-notes · Write release notes from the git log",
        )
        self.assertEqual(self.band.result(row), "drafted, not live")
        self.assertIn(
            "/skills accept release-notes", "\n".join(self.band.opened())
        )

    def test_a_loaded_skill_has_no_bare_fold_row_under_it(self):
        from yvsai.tools.skill_tools import SkillLoad

        body = "# Brainstorming\n\nAsk one question at a time.\n" * 20
        self.draw(SkillLoad(), {"name": "brainstorming"}, body)
        rows = self.band.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertNotRegex(rows[0], r"┆ \d+ lines")

    def test_an_install_says_what_it_installed(self):
        from yvsai.tools.skill_tools import SkillInstall

        row = self.draw(
            SkillInstall(),
            {"source": "anthropics/skills/document-skills/docx"},
            "installed docx at /h/skills/docx (14 files; scripts: a.py).\n"
            'skill_load("docx") loads it now; the Skills list in your prompt '
            "shows it from the next turn.",
        )
        self.assertEqual(self.band.result(row), "installed docx")


class Servers(_Rows):
    def test_an_install_says_installed_and_its_tool_count(self):
        from yvsai.tools.mcp_tools import McpInstall

        row = self.draw(
            McpInstall(),
            {"source": "io.github.upstash/context7", "name": "context7"},
            "context7 installed · Context7 · 2 tools.\nIts tools: a, b.",
        )
        self.assertEqual(self.band.result(row), "installed · 2 tools")

    def test_a_sign_in_has_a_whole_verb_and_says_signed_in(self):
        from yvsai.tools.mcp_tools import McpLogin

        row = self.draw(
            McpLogin(),
            {"server": "notion"},
            "Signed in to notion; the token is in the keyring and is renewed "
            "by itself. Its tools: a, b, c.",
        )
        self.assertIn(" Sign in ", row)
        self.assertEqual(self.band.result(row), "signed in · 3 tools")


class TheScreen(_Rows):
    def look(self):
        from yvsai.tools.screen import ScreenLook

        t = ScreenLook()
        t._shown = {"elements": 37, "windows": 2}
        return t

    def test_a_look_never_draws_true(self):
        t = self.look()
        self.assertEqual(t.row({}), "the screen")
        self.assertEqual(t.row({"picture": True}), "the screen · picture")
        self.assertEqual(
            t.row({"window": "notes - gedit", "find": "save"}),
            'notes - gedit · "save"',
        )
        self.assertEqual(
            t.row({"find": "save", "page": 2}),
            'the screen · "save" · page 2',
        )

    def test_an_act_says_what_happened_not_the_argument_again(self):
        from yvsai.tools.screen import ScreenAct

        t = ScreenAct()
        t._shown = {"act": "press", "label": "Save", "app": "gedit"}
        v = t.view({"act": "press", "element": "e12"}, "pressed Save")
        self.assertEqual(v["summary"], "pressed")
        t._shown = {"act": "type", "label": "Name", "app": "gedit"}
        v = t.view({"act": "type", "element": "e7"}, "typed 5 characters")
        self.assertEqual(v["summary"], "typed")

    def test_ending_a_program_names_the_pid(self):
        from yvsai.tools.screen import ScreenOpen

        self.assertEqual(ScreenOpen().row({"end": 4321}), "end pid 4321")


# --------------------------------------------------------------------------
# The table


def _cases():
    """(tool, args, result) for one call of every tool, its result in the shape
    `run()` writes."""
    from yvsai.core.todo import Todo
    from yvsai.tools.advisor import AdvisorTool
    from yvsai.tools.cron import CronCreate, CronDelete, CronList, InstallTimer
    from yvsai.tools.job_tools import JobKill, JobStatus
    from yvsai.tools.mcp_tools import McpInstall, McpLogin
    from yvsai.tools.plan import STOP_AND_WAIT, AskForApproval, SpecWrite
    from yvsai.tools.remote_message import RemoteMessage
    from yvsai.tools.roster_tool import AgentsHere, PeerMessage
    from yvsai.tools.scratch import ScratchClear, ScratchRead, ScratchWrite
    from yvsai.tools.skill_tools import SkillDraft, SkillList
    from yvsai.tools.sudo_tool import SudoRequest
    from yvsai.tools.suggest import SuggestMemory
    from yvsai.tools.todo import TodoTool

    todo = TodoTool(Todo(home=_nowhere))
    items = TheTodoList.ITEMS
    return [
        (AdvisorTool(), {"mode": "critic"}, TheAdvisor.VERDICT),
        (AgentsHere(), {}, TheRoster.MANY),
        (
            PeerMessage(),
            APeerMessage.ARGS,
            "delivered to bravo-vega — it reads it when its next turn starts",
        ),
        (
            SpecWrite(),
            {"text": "# Readable rows\n"},
            "spec written, 1,204 characters. /spec shows it.",
        ),
        (AskForApproval(), {"summary": "Rows"}, STOP_AND_WAIT["spec"]),
        (
            ScratchWrite(),
            {"text": "a note"},
            "noted — scratchpad is now 7 chars",
        ),
        (ScratchRead(), {}, "a note\n"),
        (ScratchClear(), {}, "scratchpad cleared"),
        (todo, {"items": items}, todo.run(items=items)),
        (SuggestMemory(), {"text": "rows read as words"}, "proposed — x"),
        (CronList(), {}, "no scheduled tasks in this project"),
        (
            CronCreate(),
            {"name": "n", "schedule": "0 3 * * *", "brief": "b"},
            Scheduling.CREATED,
        ),
        (CronDelete(), {"name": "n"}, "deleted n"),
        (JobStatus(), {}, "job 4 · running after 3m12s · make check"),
        (JobKill(), {"id": 4}, "job 4 stopped. Its log stays on disk."),
        (
            SudoRequest(),
            {"command": "apt install -y nginx", "why": "proxy"},
            "[Queued as #1: sudo -k -A apt install -y nginx. Nothing has run.]",
        ),
        (SkillList(), {}, "- brainstorming: ideas\n- tdd: tests first"),
        (
            SkillDraft(),
            {"name": "notes", "description": "Notes", "body": "b"},
            "[Drafted 'notes' at /h. Not active until /skills accept notes.]",
        ),
        (McpLogin(), {"server": "notion"}, "Signed in to notion; ok."),
        (RemoteMessage(), {"text": "Green."}, "sent"),
        # The other shapes each result can take, for the narrow field.
        (
            PeerMessage(),
            APeerMessage.ARGS,
            "sent to bravo-vega, not read yet: that session has not started",
        ),
        (
            PeerMessage(),
            APeerMessage.ARGS,
            "delivered to bravo-vega — it was idle and has been woken",
        ),
        (SuggestMemory(), {"text": "x"}, "already proposed — nothing added."),
        (CronDelete(), {"name": "n"}, "no task 'n'"),
        (
            InstallTimer(),
            {"name": "n"},
            "wrote /u/a.timer, /u/a.service, but no",
        ),
        (InstallTimer(), {"name": "n"}, "wrote /u/a.timer and turned it on."),
        (
            McpInstall(),
            {"source": "s", "name": "n"},
            "n installed · N · 2 tools.\nIts tools: a, b.",
        ),
        (McpInstall(), {"source": "s", "name": "n"}, "n not installed: no."),
        (
            McpInstall(),
            {"source": "s", "name": "n"},
            "n refused: it signs in, and is saved as one that does.",
        ),
        (JobStatus(), {"id": 4}, "job 4 · exited after 41s, exit 0 · make"),
        (
            AgentsHere(),
            {},
            "only this session (alpha-polaris) is working in /x",
        ),
        (ScratchRead(), {}, "scratchpad is empty"),
        (AskForApproval(), {"summary": "Rows"}, STOP_AND_WAIT["plan"]),
    ]


def _more_cases():
    """The tools whose result depends on state the call left set up here, one
    tool object per case so nothing carries between them."""
    from yvsai.tools.ask import AskUser
    from yvsai.tools.goal import GoalTool
    from yvsai.tools.recall import SessionSearch
    from yvsai.tools.screen import ScreenAct, ScreenLook
    from yvsai.tools.skill_tools import SkillInstall, SkillLoad

    look = ScreenLook()
    look._shown = {"elements": 137, "windows": 12}
    act = ScreenAct()
    act._shown = {"act": "double-click", "label": "Send", "app": "gedit"}
    asked = {"question": "Where should the cache live?"}
    return [
        (
            AskUser(),
            asked,
            "the user was asked: Where should the cache live?\nthey "
            "answered in their own words: in the state home, beside the "
            "settings, never in the repository",
        ),
        (GoalTool(), {"route": "a, b"}, "plan updated (route) for 'x'."),
        (
            SessionSearch(),
            {"session_id": 524},
            "#524 x · 12 requests\nm0 you: a\nm4 you: b\nm9 you: c",
        ),
        (
            SessionSearch(),
            {"session_id": 524, "around": 137},
            "#524 · m134–m140\nm137 you: a",
        ),
        (
            SessionSearch(),
            {"session_id": 524, "query": "backoff"},
            "#524 x · 3 matching\nm4 you: a\nm9 tool bash: b\nm12 you: c",
        ),
        (SkillLoad(), {"name": "brainstorming"}, "# B\n\nAsk one.\n" * 80),
        (
            SkillInstall(),
            {"source": "anthropics/skills"},
            "installed document-skills-docx at /h/s/docx (14 files).\n"
            "installed pdf at /h/s/pdf (3 files).",
        ),
        (look, {"window": "notes - gedit", "find": "save"}, "37 elements"),
        (act, {"act": "click", "count": 2, "element": "e4"}, "clicked Send"),
    ]


def _memory_cases(tools):
    """Every memory tool, run for real on a store of its own."""
    w = dict(Memory.WRITE)
    return [
        (tools["memory_write"], w),
        (tools["memory_search"], {"query": "fog rows", "limit": 5}),
        (tools["memory_search"], {"query": "the"}),
        (tools["memory_list"], {}),
        (tools["memory_list"], {"kind": "reference"}),
        (tools["memory_read"], {"name": w["name"]}),
        (tools["memory_pin"], {"name": w["name"], "on": True}),
        (tools["memory_feedback"], {"name": w["name"], "verdict": "stale"}),
        (tools["memory_forget"], {"name": w["name"]}),
        (tools["memory_search"], {"query": "fog rows"}),
    ]


class EveryRowAtEveryWidth(unittest.TestCase):
    def check(self, band, cols):
        head = band.opened()[0]
        self.assertLessEqual(len(head), cols, head)
        for pat in RAW:
            self.assertIsNone(pat.search(head), f"{pat.pattern!r} in {head!r}")
        res = band.result(head)
        self.assertNotIn("…", res, head)
        self.assertNotEqual(res, "done", head)

    def test_the_stateful_ones_too(self):
        for cols in (60, 80, 100, 120):
            for tool, args, result in _more_cases():
                with self.subTest(tool=tool.name, cols=cols, args=args):
                    band = Band(cols)
                    try:
                        band.call(tool, args, result)
                        self.check(band, cols)
                    finally:
                        band.close()

    def test_and_the_memory_tools_on_a_real_store(self):
        for cols in (60, 80, 100, 120):
            _mem, tools, gone = memory()
            self.addCleanup(gone)
            for tool, args in _memory_cases(tools):
                with self.subTest(tool=tool.name, cols=cols, args=args):
                    band = Band(cols)
                    try:
                        band.call(tool, args, tool.run(**args))
                        self.check(band, cols)
                    finally:
                        band.close()

    def test_no_raw_value_and_no_elided_result(self):
        for cols in (60, 80, 100, 120):
            for tool, args, result in _cases():
                with self.subTest(tool=tool.name, cols=cols):
                    band = Band(cols)
                    try:
                        band.call(tool, args, result)
                        rows = band.opened()
                    finally:
                        band.close()
                    head = rows[0]
                    self.assertLessEqual(len(head), cols, head)
                    for pat in RAW:
                        self.assertIsNone(
                            pat.search(head), f"{pat.pattern!r} in {head!r}"
                        )
                    res = band.result(head)
                    self.assertNotIn("…", res, head)
                    self.assertNotEqual(res, "done", head)


class WhatTheArgumentsCarryIsEscaped(_Rows):
    """The folds carry argument text now and so do the headers, as `Prose`."""

    HOSTILE = "stay off [/] fog.py \x1b]0;owned\x07 \x1b[2J now [bold]x"

    def raw(self) -> str:
        for b in list(self.band.tr.blocks.values()):
            if b.collapsed:
                self.band.tr.toggle(b)
        return self.band.tr._compose()

    def test_a_peer_message(self):
        from yvsai.tools.roster_tool import PeerMessage

        args = {"to": "bravo-vega", "did": self.HOSTILE, "text": self.HOSTILE}
        self.draw(PeerMessage(), args, "delivered to bravo-vega — next turn")
        out = self.raw()
        self.assertIn("stay off [/] fog.py", out)
        self.assertNotIn("\x1b]0;owned", out)
        self.assertNotIn("\x1b[2J", out)

    def test_a_memory_write(self):
        _mem, tools, gone = memory()
        self.addCleanup(gone)
        args = dict(Memory.WRITE, description=self.HOSTILE)
        tool = tools["memory_write"]
        self.draw(tool, args, tool.run(**args))
        out = self.raw()
        self.assertIn("[/]", out)
        self.assertNotIn("\x1b]0;owned", out)
        self.assertNotIn("\x1b[2J", out)


class TheApprovalKeysStayAsTheyWere(unittest.TestCase):
    """`header()` is the approval key: `session._target` stores an "always"
    under it and the card shows it."""

    KEYS = [
        (
            "advisor",
            "AdvisorTool",
            {"mode": "critic", "focus": "retry logic"},
            "critic: retry logic",
        ),
        ("advisor", "AdvisorTool", {}, "advise"),
        (
            "ask",
            "AskUser",
            {
                "questions": [
                    {"header": "Storage", "question": "q?"},
                    {"header": "Access", "question": "q?"},
                ]
            },
            "Storage · Access",
        ),
        (
            "ask",
            "AskUser",
            {"question": "where should it live?"},
            "where should it live?",
        ),
        (
            "remote_message",
            "RemoteMessage",
            {
                "text": "The build is green and the branch is merged into main, nothing else is left to do now"
            },
            "The build is green and the branch is merged into main, no…",
        ),
        (
            "goal",
            "GoalTool",
            {"goal": "Every tool row reads as words"},
            "Every tool row reads as words",
        ),
        ("goal", "GoalTool", {"done": True}, "done"),
        (
            "recall",
            "SessionSearch",
            {"session_id": 524, "around": 37},
            "#524 m37",
        ),
        (
            "recall",
            "SessionSearch",
            {"session_id": 524, "query": "backoff"},
            "backoff in #524",
        ),
        ("recall", "SessionSearch", {"session_id": 524}, "#524 outline"),
        ("recall", "SessionSearch", {}, "recent sessions"),
        ("job_tools", "JobStatus", {}, "all"),
        ("job_tools", "JobStatus", {"id": 4}, "4"),
        ("job_tools", "JobKill", {"id": 4}, "4"),
        ("skill_tools", "SkillList", {}, ""),
        ("skill_tools", "SkillLoad", {"name": "pdf"}, "pdf"),
        (
            "skill_tools",
            "SkillDraft",
            {"name": "notes", "description": "d"},
            "notes",
        ),
        (
            "skill_tools",
            "SkillInstall",
            {"source": "anthropics/skills/pdf"},
            "anthropics/skills/pdf",
        ),
        (
            "pages_tools",
            "PageRead",
            {"name": "fog-rows-prose"},
            "fog-rows-prose",
        ),
        (
            "cron",
            "CronCreate",
            {"name": "n", "schedule": "0 3 * * *", "brief": "b"},
            "n · 0 3 * * * · b",
        ),
        ("cron", "CronDelete", {"name": "n"}, "n"),
        ("cron", "InstallTimer", {"name": "n"}, "n"),
        (
            "sudo_tool",
            "SudoRequest",
            {"command": "apt install x", "why": "w"},
            "apt install x",
        ),
        (
            "mcp_tools",
            "McpInstall",
            {"source": "npm:@x/y", "name": "y"},
            "npm:@x/y",
        ),
        ("mcp_tools", "McpLogin", {"server": "notes"}, "notes"),
        (
            "screen",
            "ScreenLook",
            {"window": "notes - gedit", "find": "save"},
            "notes - gedit",
        ),
        (
            "screen",
            "ScreenOpen",
            {"command": "gedit notes.txt"},
            "gedit notes.txt",
        ),
        ("screen", "ScreenOpen", {"end": 4321}, ""),
        (
            "screen",
            "ScreenAct",
            {"act": "click", "element": "e2", "button": "right"},
            "click e2",
        ),
        ("screen", "ScreenAct", {"act": "type", "text": "hello"}, "type"),
    ]

    NONE = [
        ("roster_tool", "AgentsHere"),
        ("roster_tool", "PeerMessage"),
        ("plan", "SpecWrite"),
        ("plan", "PlanWrite"),
        ("plan", "AskForApproval"),
        ("scratch", "ScratchWrite"),
        ("scratch", "ScratchRead"),
        ("scratch", "ScratchClear"),
        ("suggest", "SuggestMemory"),
        ("todo", "TodoTool"),
        ("cron", "CronList"),
        ("pages_tools", "PageWrite"),
        ("pages_tools", "PageSearch"),
        ("pages_tools", "PageList"),
        ("pages_tools", "PagePin"),
        ("pages_tools", "PageForget"),
        ("pages_tools", "PageFeedback"),
    ]

    def _class(self, mod, name):
        import importlib

        return getattr(importlib.import_module(f"yvsai.tools.{mod}"), name)

    def test_every_header_answers_as_on_main(self):
        for mod, name, args, key in self.KEYS:
            cls = self._class(mod, name)
            tool = cls(None) if mod == "pages_tools" else cls()
            with self.subTest(tool=name, args=args):
                self.assertEqual(tool.header(args), key)

    def test_a_tool_that_had_no_header_has_none_of_its_own(self):
        from yvsai.tools.registry import Tool

        for mod, name in self.NONE:
            cls = self._class(mod, name)
            own = [
                k.__name__
                for k in cls.__mro__
                if k not in (Tool, object) and "header" in vars(k)
            ]
            with self.subTest(tool=name):
                self.assertEqual(own, [])

    def test_an_act_is_keyed_as_on_main_with_a_look_in_hand(self):
        # `screen_act`'s key reads the last look, and its row reads the
        # same look and says more (`right-click`, where a drag lets go)
        from types import SimpleNamespace as NS

        import yvsai.tools.screen as scr

        was = scr._last_look
        scr._last_look = (
            "k",
            {"e2": NS(name="Cancel", role="push button", app="rig")},
        )
        try:
            act = scr.ScreenAct()
            for args, key in (
                (
                    {"act": "click", "element": "e2", "button": "right"},
                    "click Cancel · rig",
                ),
                (
                    {"act": "drag", "element": "e2", "to_x": 250, "to_y": 180},
                    "drag Cancel · rig",
                ),
                ({"act": "key", "key": "Return"}, "key Return"),
                ({"act": "click", "x": 10, "y": 20}, "click (10, 20)"),
            ):
                with self.subTest(args=args):
                    self.assertEqual(act.header(args), key)
            right = {"act": "click", "element": "e2", "button": "right"}
            self.assertTrue(act.row(right).startswith("right-click Cancel"))
        finally:
            scr._last_look = was

    def test_the_row_is_where_the_words_went(self):
        cls = self._class("job_tools", "JobStatus")
        self.assertEqual(cls().header({}), "all")
        self.assertEqual(cls().row({}), "every job")
        cls = self._class("pages_tools", "PageList")
        self.assertEqual(cls(None).row({}), "every page")


if __name__ == "__main__":
    unittest.main()
