"""The list the model keeps for itself."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.todo import (  # noqa: E402
    MAX_ITEMS,
    Todo,
    todo_note,
)


class TheListIsReplacedWhole(unittest.TestCase):
    def setUp(self):
        self.t = Todo()

    def test_it_starts_empty(self):
        self.assertEqual(self.t.items, [])

    def test_writing_replaces_everything(self):
        self.t.write([{"text": "a"}, {"text": "b"}])
        self.t.write([{"text": "c"}])
        self.assertEqual([i["text"] for i in self.t.items], ["c"])

    def test_state_defaults_to_pending(self):
        self.t.write([{"text": "a"}])
        self.assertEqual(self.t.items[0]["state"], "pending")

    def test_states_are_kept(self):
        self.t.write([{"text": "a", "state": "done"}])
        self.assertEqual(self.t.items[0]["state"], "done")

    def test_an_unknown_state_becomes_pending(self):
        self.t.write([{"text": "a", "state": "banana"}])
        self.assertEqual(self.t.items[0]["state"], "pending")

    def test_empty_text_is_dropped(self):
        self.t.write([{"text": ""}, {"text": "real"}])
        self.assertEqual(len(self.t.items), 1)

    def test_a_plain_string_works_too(self):
        # A small model will pass ["do a thing"] sooner or later.
        self.t.write(["do a thing"])
        self.assertEqual(self.t.items[0]["text"], "do a thing")

    def test_it_is_bounded(self):
        self.t.write([{"text": f"item {i}"} for i in range(200)])
        self.assertLessEqual(len(self.t.items), MAX_ITEMS)

    def test_open_counts_only_the_unfinished(self):
        self.t.write(
            [
                {"text": "a", "state": "done"},
                {"text": "b", "state": "doing"},
                {"text": "c"},
            ]
        )
        self.assertEqual(self.t.open_count(), 2)

    def test_clearing_empties_it(self):
        self.t.write([{"text": "a"}])
        self.t.clear()
        self.assertEqual(self.t.items, [])


class TheModelSeesWhatItWrote(unittest.TestCase):
    def setUp(self):
        self.t = Todo()

    def test_the_result_echoes_the_list(self):
        out = self.t.render()
        self.assertIn("empty", out.lower())

    def test_each_item_is_marked_by_state(self):
        self.t.write(
            [
                {"text": "first", "state": "done"},
                {"text": "second", "state": "doing"},
                {"text": "third"},
            ]
        )
        out = self.t.render()
        for word in ("first", "second", "third"):
            self.assertIn(word, out)
        # Three states, three marks that differ.
        marks = {ln.split(" ", 1)[0] for ln in out.splitlines()[:3]}
        self.assertEqual(len(marks), 3, f"two states look alike: {marks}")

    def test_it_says_how_many_are_left(self):
        self.t.write([{"text": "a"}, {"text": "b", "state": "done"}])
        self.assertIn("1", self.t.render())


class ItRemindsWithoutNagging(unittest.TestCase):
    """The same restraint the progress nudge needed: a message on every round
    is not a reminder, it is noise that reads as an instruction."""

    def setUp(self):
        self.t = Todo()
        self.t.write([{"text": "a"}, {"text": "b"}])

    def test_nothing_is_said_while_it_is_fresh(self):
        self.assertEqual(todo_note(self.t, rounds_since=1), "")

    def test_it_speaks_up_once_it_is_stale(self):
        self.assertNotEqual(todo_note(self.t, rounds_since=5), "")

    def test_it_names_what_is_left(self):
        note = todo_note(self.t, rounds_since=5)
        self.assertIn("a", note)

    def test_an_empty_list_says_nothing_ever(self):
        self.assertEqual(todo_note(Todo(), rounds_since=99), "")

    def test_a_finished_list_says_nothing_either(self):
        self.t.write([{"text": "a", "state": "done"}])
        self.assertEqual(todo_note(self.t, rounds_since=99), "")

    def test_it_is_bracketed_like_every_other_injection(self):
        note = todo_note(self.t, rounds_since=5).strip()
        self.assertTrue(note.startswith("<system_note_"))
        self.assertTrue(note.rstrip().endswith(">"))

    def test_it_does_not_order_the_model_around(self):
        # "you must" reads as a rule. The list is the model's own plan.
        note = todo_note(self.t, rounds_since=5).lower()
        self.assertNotIn("must", note)


class ItBacksOffInsteadOfRepeating(unittest.TestCase):
    """Stale is a THRESHOLD, and every neighbour here is a cadence."""

    def setUp(self):
        self.t = Todo()
        self.t.write([{"text": "a"}, {"text": "b"}])

    def fired(self, upto=21, stale_after=5):
        return [
            n
            for n in range(1, upto)
            if todo_note(self.t, rounds_since=n, stale_after=stale_after)
        ]

    def test_it_never_speaks_on_two_rounds_running(self):
        rounds = self.fired()
        self.assertFalse(
            any(b - a == 1 for a, b in zip(rounds, rounds[1:], strict=False)),
            f"consecutive rounds: {rounds}",
        )

    def test_it_speaks_on_the_round_it_goes_stale(self):
        self.assertIn(5, self.fired())

    def test_and_then_at_the_same_interval(self):
        self.assertEqual(self.fired(), [5, 10, 15, 20])

    def test_a_different_interval_moves_with_it(self):
        self.assertEqual(self.fired(stale_after=7), [7, 14])

    def test_zero_is_still_off_rather_than_every_round(self):
        self.assertEqual(self.fired(stale_after=0), [])


if __name__ == "__main__":
    unittest.main()


class AskingWithoutWritingWorks(unittest.TestCase):
    """`todo()` with no arguments was documented as reading the list and was
    unreachable: `items` was in the schema's required list, so the registry
    refused the call before run() ever saw it."""

    def setUp(self):
        from yvsai.core.todo import Todo
        from yvsai.tools.registry import Registry
        from yvsai.tools.todo import TodoTool

        self.todo = Todo()
        self.reg = Registry()
        self.reg.add_tool(TodoTool(self.todo))
        self.reg.tools_enabled = True

    def test_a_bare_call_reads_the_list(self):
        self.todo.write([{"text": "still to do"}])
        out = self.reg.dispatch("todo", {})
        self.assertIn("still to do", out)

    def test_it_is_not_a_shape_error(self):
        out = self.reg.dispatch("todo", {})
        self.assertNotIn("error", out.lower())

    def test_reading_does_not_clear_it(self):
        self.todo.write([{"text": "keep me"}])
        self.reg.dispatch("todo", {})
        self.assertEqual(len(self.todo.items), 1)

    def test_writing_through_the_registry_still_works(self):
        out = self.reg.dispatch("todo", {"items": [{"text": "fresh"}]})
        self.assertIn("fresh", out)

    def test_an_empty_array_clears_it(self):
        self.todo.write([{"text": "old"}])
        self.reg.dispatch("todo", {"items": []})
        self.assertEqual(self.todo.items, [])


class ItSurfacesWhatYouAreDoing(unittest.TestCase):
    """The reminder shows the first few open items, but the one that matters is
    the one in progress."""

    def test_the_doing_item_appears_even_when_it_is_past_the_third(self):
        t = Todo()
        t.write(
            [
                {"text": "one"},
                {"text": "two"},
                {"text": "three"},
                {"text": "the-active-one", "state": "doing"},
                {"text": "five"},
            ]
        )
        note = todo_note(t, rounds_since=5)
        self.assertIn("the-active-one", note)


class ItGivesTheTwoMoves(unittest.TestCase):
    """Beyond naming what is left, the note offers the model its two actual
    moves the goal-note shape."""

    def test_it_offers_mark_done_or_carry_on(self):
        # The two moves, not the two words.
        t = Todo()
        t.write([{"text": "a", "state": "doing"}])
        note = todo_note(t, rounds_since=5).lower()
        self.assertIn("mark", note)
        self.assertIn("done", note)
        self.assertIn("carry on", note)

    def test_it_says_done_means_seen(self):
        t = Todo()
        t.write([{"text": "a", "state": "doing"}])
        note = todo_note(t, rounds_since=5).lower()
        self.assertIn("seen", note)

    def test_it_says_a_parent_cannot_outrun_its_steps(self):
        """A parent marked done over an open child is the claim this list
        exists to make checkable, and the one a model makes when it is tidying
        rather than finishing."""
        t = Todo()
        t.write(
            [
                {
                    "text": "parent",
                    "steps": [
                        {"text": "one", "state": "done"},
                        {"text": "two", "state": "doing"},
                    ],
                }
            ]
        )
        note = todo_note(t, rounds_since=5).lower()
        self.assertIn("follows its steps", note)

    def test_a_nested_item_is_named_by_its_leaf(self):
        # open_items() spells a child "parent
        t = Todo()
        t.write(
            [
                {
                    "text": "parent",
                    "steps": [{"text": "the-active-step", "state": "doing"}],
                }
            ]
        )
        self.assertIn("the-active-step", todo_note(t, rounds_since=5))

    def test_it_calls_it_a_todo_list_not_a_plan(self):
        t = Todo()
        t.write([{"text": "a"}])
        note = todo_note(t, rounds_since=5).lower()
        self.assertIn("todo", note)
        self.assertNotIn("plan", note)


class SubStepsAreVisibleEverywhere(unittest.TestCase):
    """The model said: "todos are flat: each item is just text + a state."""

    def nested(self) -> Todo:
        t = Todo()
        t.write(
            [
                {
                    "text": "parent",
                    "steps": [
                        {"text": "first step", "state": "done"},
                        {"text": "second step", "state": "doing"},
                    ],
                },
                {"text": "another"},
            ]
        )
        return t

    def test_the_schema_offers_them(self):
        from yvsai.tools.todo import TodoTool

        props = TodoTool(Todo()).parameters["properties"]
        item = props["items"]["items"]["properties"]
        self.assertIn("steps", item)

    def test_the_schema_says_a_parent_cannot_outrun_them(self):
        from yvsai.tools.todo import TodoTool

        props = TodoTool(Todo()).parameters["properties"]
        state = props["items"]["items"]["properties"]["state"]
        self.assertIn("follows its steps", state["description"])

    def test_the_echo_shows_them(self):
        out = self.nested().render()
        self.assertIn("first step", out)
        self.assertIn("second step", out)

    def test_they_are_indented_under_their_parent(self):
        rows = self.nested().render().splitlines()
        self.assertFalse(rows[0].startswith(" "))
        self.assertTrue(rows[1].startswith("  "))

    def test_the_tally_counts_leaves_not_rows(self):
        """A parent with steps is not itself a unit of work."""
        # Two steps plus one flat item is three units, not two rows;
        # one step doing and one item pending is two of them left.
        out = self.nested().render()
        self.assertIn("(2 left of 3)", out)

    def test_a_flat_list_is_counted_as_before(self):
        # The control. The leaf rule must not change the ordinary case.
        t = Todo()
        t.write([{"text": "a"}, {"text": "b", "state": "done"}])
        self.assertIn("(1 left of 2)", t.render())


class ALimitYouHitInSilenceIsALie(unittest.TestCase):
    """Two silent coercions, one rule."""

    def setUp(self):
        from yvsai.core.todo import MAX_ITEMS, Todo

        self.max = MAX_ITEMS
        self.todo = Todo()

    def test_the_extra_items_are_still_dropped(self):
        self.todo.write([f"step {i}" for i in range(self.max + 5)])
        self.assertEqual(len(self.todo.items), self.max)

    def test_but_the_render_says_how_many_went(self):
        """Named, not implied."""
        self.todo.write([f"step {i}" for i in range(self.max + 5)])
        out = self.todo.render().lower()
        self.assertIn("dropped", out)
        self.assertIn(f"{self.max}", out)
        self.assertIn("5 ", out.split("dropped")[0][-40:] + " ")

    def test_a_list_that_fits_says_nothing_about_limits(self):
        """The control."""
        self.todo.write(["one", "two"])
        out = self.todo.render()
        self.assertNotIn("dropped", out.lower())

    def test_and_the_next_write_forgets_the_last_ones_overflow(self):
        """Per write, not sticky: a short list after a long one is not still
        overflowing."""
        self.todo.write([f"step {i}" for i in range(self.max + 5)])
        self.todo.write(["one"])
        self.assertNotIn("dropped", self.todo.render().lower())
