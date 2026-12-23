from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import harness, loop, provenance  # noqa: E402
from yvsai.core.todo import STALE_AFTER, Todo, todo_note  # noqa: E402


class TheGoalNudge(unittest.TestCase):
    def test_without_a_measure_the_count_rule_stands(self):
        self.assertEqual(harness.progress_note(7, "ship it", 8), "")
        self.assertNotEqual(harness.progress_note(8, "ship it", 8), "")

    def test_a_mismatch_fires_off_the_count(self):
        note = harness.progress_note(5, "ship it", 8, mismatch=True)
        self.assertIn("ship it", provenance.unharness(note))
        self.assertIn("drifted", provenance.unharness(note))

    def test_the_cadence_stands_under_a_match(self):
        self.assertNotEqual(
            harness.progress_note(8, "ship it", 8, mismatch=False), ""
        )

    def test_a_match_between_counts_is_quiet(self):
        self.assertEqual(
            harness.progress_note(5, "ship it", 8, mismatch=False), ""
        )

    def test_a_mismatch_needs_a_round_or_two_first(self):
        # Round one has done nothing yet to drift with.
        self.assertEqual(
            harness.progress_note(1, "ship it", 8, mismatch=True), ""
        )

    def test_the_measure_is_a_floor_on_cosine(self):
        self.assertTrue(harness.goal_mismatch(0.10))
        self.assertFalse(harness.goal_mismatch(0.40))
        self.assertIsNone(harness.goal_mismatch(None))


class TheDriftNoteOffersToSettleTheGoal(unittest.TestCase):
    def note(self):
        return provenance.unharness(
            harness.progress_note(5, "write AGENTS.md", 8, mismatch=True)
        )

    def test_a_goal_that_is_finished_or_not_this_work_is_settled(self):
        low = self.note().lower()
        self.assertIn("mark it done with its evidence", low)
        self.assertIn("set the goal for this work over it", low)
        self.assertIn("otherwise come back to it", low)

    def test_and_no_detour_is_argued_for(self):
        self.assertNotIn("detour", self.note().lower())

    def test_the_measure_reads_the_work_not_its_bookkeeping(self):
        from yvsai.core.client import Message
        from yvsai.core.session import Session

        def call(name, args):
            return Message(
                "assistant",
                "",
                tool_calls=[
                    {
                        "id": "c",
                        "type": "function",
                        "function": {"name": name, "arguments": args},
                    }
                ],
            )

        books = [
            call("todo", '{"items": [{"text": "merge logic.tmp"}]}'),
            Message("tool", "ok", tool_call_id="c", name="todo"),
            call("goal", '{"done": true, "evidence": "x"}'),
            Message("tool", "ok", tool_call_id="c", name="goal"),
        ]
        self.assertEqual(Session._recent_work(books), "")
        work = [
            call("edit_file", '{"path": "snake/game.js"}'),
            Message("tool", "ok", tool_call_id="c", name="edit_file"),
            call("todo", '{"items": []}'),
            Message("tool", "ok", tool_call_id="c", name="todo"),
        ]
        got = Session._recent_work(work)
        self.assertIn("snake/game.js", got)
        self.assertNotIn("todo", got)


class TheTodoNudge(unittest.TestCase):
    def setUp(self):
        self.todo = Todo(tempfile.mkdtemp() + "/todo.json")
        self.todo.write([{"text": "wire the proxy", "status": "doing"}])

    def test_without_a_measure_the_count_rule_stands(self):
        self.assertEqual(todo_note(self.todo, STALE_AFTER - 1), "")
        self.assertNotEqual(todo_note(self.todo, STALE_AFTER), "")

    def test_a_mismatch_fires_before_the_count(self):
        self.assertNotEqual(todo_note(self.todo, 2, mismatch=True), "")

    def test_the_cadence_stands_under_a_match(self):
        self.assertNotEqual(
            todo_note(self.todo, STALE_AFTER, mismatch=False), ""
        )

    def test_a_match_between_counts_is_quiet(self):
        self.assertEqual(todo_note(self.todo, 2, mismatch=False), "")
        self.assertEqual(
            todo_note(self.todo, STALE_AFTER - 1, mismatch=False), ""
        )


class TheLoopDrift(unittest.TestCase):
    def test_the_note_cites_the_number_when_measured(self):
        plain = provenance.unharness(loop.drift_note("g", "wandered"))
        self.assertNotIn("0.", plain)
        cited = provenance.unharness(
            loop.drift_note("g", "wandered", measure=0.12)
        )
        self.assertIn("0.12", cited)

    def test_a_low_measure_pulls_the_check_forward(self):
        self.assertTrue(loop.drift_is_low(0.10))
        self.assertFalse(loop.drift_is_low(0.30))
        self.assertFalse(loop.drift_is_low(None))


class TheMeasure(unittest.TestCase):
    def test_drift_is_the_cosine_of_two_texts_and_none_when_off(self):
        from pathlib import Path

        from tests.test_embedder import fake_launch_factory
        from yvsai.backend import embedder as E
        from yvsai.core import embeddings as S

        launch = fake_launch_factory()
        emb = E.Embedder(launch=launch, installed=lambda: True)
        self.addCleanup(emb.stop)
        svc = S.Embeddings.open(
            None,
            {"embeddings": True},
            Path(tempfile.mkdtemp()) / "index.db",
            embedder=emb,
            installed=lambda: True,
            binary=lambda: Path("/bin/true"),
        )
        self.addCleanup(svc.close)
        self.assertIsNone(svc.drift("the cached price", "cached price again"))
        svc.turn_vector("warm up")
        near = svc.drift("the cached price", "cached price again")
        far = svc.drift("the cached price", "the proxy port")
        self.assertGreater(near, far)
        off = S.Embeddings.open(
            None, {"embeddings": False}, Path(tempfile.mkdtemp()) / "i.db"
        )
        self.assertIsNone(off.drift("a", "b"))

    def test_the_turn_loop_hands_the_nudges_a_measure(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        self.assertIn("mismatch=", src)
        self.assertIn("_work_mismatch(", src)


if __name__ == "__main__":
    unittest.main()
