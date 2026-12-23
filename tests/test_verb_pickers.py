"""Every verb a command declares is a verb the palette offers."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import commands as C  # noqa: E402
from yvsai.ui.palette import Item  # noqa: E402

C.load()


class _Dud:
    """An app with nothing on it."""

    def __getattr__(self, name):
        raise AttributeError(name)


def offered(cmd) -> list[str]:
    """The palette rows for `cmd`, as plain values."""
    if cmd.choices is None:
        return []
    try:
        rows = cmd.choices(_Dud()) or []
    except Exception:  # noqa: BLE001
        # What `Palette.values` does with a picker that raises.
        return []
    return [getattr(i, "value", "") for i in rows]


class EveryDeclaredVerbIsOffered(unittest.TestCase):
    def test_no_command_hides_a_verb(self):
        bad = {}
        for c in C.all_commands():
            if not c.verbs:
                continue
            rows = offered(c)
            missing = [v for v in c.verbs if v not in rows and v not in c.tabs]
            if missing:
                bad[c.name] = missing
        self.assertEqual(
            bad,
            {},
            "declared, dispatchable, and never shown in the palette. If "
            "one of these is deliberate, declare it in `tabs=` with the "
            "reason — an omission nobody can tell from a mistake is how "
            "the twenty above happened.",
        )

    def test_the_ones_that_were_wrong(self):
        # Named, so a refactor that makes the sweep above vacuous still
        # fails here. These carried a second, drifted list.
        for name, verb in (
            ("provider", "refresh"),
            ("mcp", "tools"),
            ("skills", "show-draft"),
            ("memory", "unpin"),
            ("model", "vision"),
        ):
            with self.subTest(cmd=name):
                cmd = C.get(name)
                self.assertIn(verb, list(offered(cmd)) + list(cmd.tabs))


class ADeclaredTabIsARealVerb(unittest.TestCase):
    """`tabs` may only name verbs the command actually has."""

    def test_every_tab_is_declared_as_a_verb(self):
        for c in C.all_commands():
            for t in c.tabs:
                with self.subTest(cmd=c.name, tab=t):
                    self.assertIn(t, c.verbs, "a tab for no such verb")

    def test_some_command_declares_tabs(self):
        # The control: a rule nothing uses is one nothing tests.
        self.assertTrue(any(c.tabs for c in C.all_commands()))

    def test_a_tab_really_is_kept_out(self):
        picks = C.compose_choices(
            {"alpha": "a", "beta": "b"}, None, tabs=("beta",)
        )
        self.assertEqual(
            [getattr(i, "value", "") for i in picks(None)], ["alpha"]
        )

    def test_there_are_some_to_check(self):
        # The control. A sweep over an empty set passes and proves
        # nothing, and `C.load()` failing quietly would do exactly
        # that.
        n = sum(1 for c in C.all_commands() if c.verbs)
        self.assertGreater(n, 20, "the registry did not load")


class TheHandWrittenRowSurvives(unittest.TestCase):
    """A row somebody wrote carries more than the table can."""

    def test_the_prompt_is_kept(self):
        rows = {
            getattr(i, "value", ""): i
            for i in C.get("provider").choices(_Dud())
        }
        self.assertEqual(rows["use"].prompt, "provider name")

    def test_and_the_added_verb_gets_the_tables_hint(self):
        rows = {
            getattr(i, "value", ""): i
            for i in C.get("provider").choices(_Dud())
        }
        self.assertEqual(
            rows["refresh"].hint, C.get("provider").verbs["refresh"]
        )

    def test_nothing_is_listed_twice(self):
        for c in C.all_commands():
            vals = [v for v in offered(c) if v]
            with self.subTest(cmd=c.name):
                self.assertEqual(
                    len(vals), len(set(vals)), f"/{c.name} repeats a row"
                )


class TheAuthorsOrderIsKept(unittest.TestCase):
    """A written row has a position somebody chose."""

    def test_a_written_row_keeps_its_place(self):
        # /loop's own order, which the first version of this reordered.
        vals = [v for v in offered(C.get("loop")) if v]
        self.assertEqual(vals[:2], ["smart :", ":"])

    def test_a_forgotten_verb_is_appended(self):
        picks = C.compose_choices(
            {"alpha": "a", "beta": "b"},
            lambda _app: [Item("beta", hint="written"), Item("value")],
        )
        self.assertEqual(
            [getattr(i, "value", "") for i in picks(_Dud())],
            ["beta", "value", "alpha"],
        )

    def test_a_long_list_places_its_own_verb(self):
        # /model's `vision` is the first row of `_models`, not
        # something the table appends. If somebody deletes it from
        # there the table still supplies it.
        cmd = C.get("model")
        vals = [v for v in offered(cmd) if v]
        self.assertEqual(vals[0], "vision", vals[:4])


class ARuntimeListThatBreaksKeepsTheVerbs(unittest.TestCase):
    """A picker that raises should cost its values, not the command."""

    def test_the_verbs_survive(self):
        def boom(_app):
            raise RuntimeError("no")

        cmd = C.Command(
            name="x",
            summary="x",
            verbs={"alpha": "a", "beta": "b"},
            choices=C.compose_choices({"alpha": "a", "beta": "b"}, boom),
        )
        self.assertEqual(
            [getattr(i, "value", "") for i in cmd.choices(_Dud())],
            ["alpha", "beta"],
        )

    def test_and_a_working_one_is_added(self):
        # The control: the composition really does call the callable.
        def extra(_app):
            return [Item("live-value", hint="from the machine")]

        picks = C.compose_choices({"alpha": "a"}, extra)
        self.assertEqual(
            [getattr(i, "value", "") for i in picks(_Dud())],
            ["live-value", "alpha"],
        )


if __name__ == "__main__":
    unittest.main()
