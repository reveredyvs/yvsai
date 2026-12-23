"""A listing longer than its cap has a second page."""

from __future__ import annotations

import unittest
from dataclasses import replace
from unittest import mock

from tests import replhooks, screenrig
from tests.test_screen_act import (
    FakeTree,
    _Faked,
    _gtk3,
    _Live,
    mode,
    nd,
    win,
    work_dir,
)
from tests.test_screen_tree import node, snap
from yvsai.core.screen import tree
from yvsai.tools import screen as screen_tool
from yvsai.tools.screen import ScreenLook


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


class OnePageOfWhatALookKeeps(unittest.TestCase):
    def raw(self, n: int) -> list[tree.Node]:
        return [node(i) for i in range(1, n + 1)]

    def test_the_first_page_is_the_first_cap_as_it_always_was(self):
        nodes, left, total = tree.paged(self.raw(450), 200)
        self.assertEqual(list(nodes)[0], "e1")
        self.assertEqual(list(nodes)[-1], "e200")
        self.assertEqual((left, total), (250, 450))

    def test_the_second_goes_on_where_the_first_stopped(self):
        nodes, left, total = tree.paged(self.raw(450), 200, 200)
        self.assertEqual(list(nodes)[0], "e201")
        self.assertEqual(list(nodes)[-1], "e400")
        self.assertEqual(nodes["e201"].name, "b201")
        self.assertEqual(nodes["e201"].id, "e201")
        self.assertEqual((left, total), (50, 450))

    def test_the_last_has_nothing_after_it(self):
        nodes, left, total = tree.paged(self.raw(450), 200, 400)
        self.assertEqual(len(nodes), 50)
        self.assertEqual(list(nodes)[-1], "e450")
        self.assertEqual((left, total), (0, 450))

    def test_past_the_end_is_empty_and_still_knows_the_total(self):
        nodes, left, total = tree.paged(self.raw(450), 200, 600)
        self.assertEqual((nodes, left, total), ({}, 0, 450))

    def test_filler_is_dropped_before_the_pages_are_cut(self):
        """A page is two hundred elements worth a line, not two hundred the
        walk visited: hidden ones do not use up a page."""
        raw = self.raw(300)
        raw[10:10] = [node(900 + i, states=frozenset()) for i in range(50)]
        nodes, left, total = tree.paged(raw, 200, 200)
        self.assertEqual(len(nodes), 100)
        self.assertEqual((left, total), (0, 300))

    def test_prune_is_the_first_page_still(self):
        kept, left = tree.prune(self.raw(450), 200)
        self.assertEqual((len(kept), left), (200, 250))


class TheListingSaysWhereItIs(unittest.TestCase):
    def cut(self, s, **more):
        return replace(s, **more)

    def test_one_window_cut_at_the_cap_names_the_next_page(self):
        s = self.cut(
            snap(node(1, window="many"), node(2, window="many")),
            left_out=301,
            total=303,
        )
        out = tree.render(s, [], [])
        self.assertIn(
            "(301 more elements of this window are not listed — call "
            "again with page=2 for the next 200)",
            out,
        )
        self.assertNotIn("no second page", out)

    def test_the_last_few_are_counted_as_they_are(self):
        s = self.cut(snap(node(1, window="many")), left_out=1, total=2)
        self.assertIn(
            "(1 more element of this window is not listed — call again "
            "with page=2 for the next 1)",
            tree.render(s, [], []),
        )

    def test_several_windows_can_page_or_narrow(self):
        s = self.cut(
            snap(node(1, window="first"), node(2, window="second")),
            left_out=7,
        )
        self.assertIn(
            "(7 more elements not shown — call again with page=2 for the "
            'next 7, or with window="second" to list that window on its '
            "own)",
            tree.render(s, [], []),
        )

    def later(self, n=2, start=200, total=450, left=50):
        nodes = {
            f"e{start + i}": replace(
                node(start + i, window="many"), id=f"e{start + i}"
            )
            for i in range(1, n + 1)
        }
        return tree.Snapshot(
            nodes=nodes,
            windows=["empty", "many"],
            left_out=left,
            start=start,
            total=total,
        )

    def test_a_later_page_opens_by_saying_which_it_is(self):
        out = tree.render(self.later(), [], [])
        self.assertEqual(
            out.splitlines()[0], "page 2: elements 201 to 202 of 450"
        )
        self.assertIn('  e201 push button "b201"', out)
        self.assertIn("call again with page=3 for the next 50", out)

    def test_and_lists_no_window_it_has_nothing_of(self):
        """Every window heads page one."""
        out = tree.render(self.later(), [], [])
        self.assertIn('window "many"', out)
        self.assertNotIn('window "empty"', out)

    def test_the_last_page_names_no_next_one(self):
        out = tree.render(self.later(start=400, left=0), [], [])
        self.assertNotIn("page=", out)

    def test_past_the_end_says_so_and_how_many_there_are(self):
        s = tree.Snapshot(
            nodes={}, windows=["many"], left_out=0, start=600, total=450
        )
        self.assertEqual(
            tree.render(s, [], []),
            "no page 4: this listing has 3 pages (450 elements).",
        )

    def test_one_page_is_said_in_the_singular(self):
        s = tree.Snapshot(
            nodes={}, windows=["w"], left_out=0, start=200, total=3
        )
        self.assertEqual(
            tree.render(s, [], []),
            "no page 2: this listing has 1 page (3 elements).",
        )


class Paged(FakeTree):
    """The stand-in tree, cut into pages by the real `tree.paged`."""

    def look(self, window: str = "", cap: int = tree.CAP, start: int = 0):
        self.walks.append(window)
        raw = [
            n
            for n in self.now.values()
            if isinstance(n, tree.Node) and (not window or n.window == window)
        ]
        nodes, left, total = tree.paged(raw, cap, start)
        return tree.Snapshot(
            nodes=nodes,
            windows=list(dict.fromkeys(n.window for n in raw)),
            left_out=left,
            start=start,
            total=total,
        )


class TheLookTool(_Faked):
    """450 buttons in one window and three in another."""

    def setUp(self):
        super().setUp()
        t = Paged(
            [nd(i, name=f"b{i}", box=(0, 0, 10, 10)) for i in range(1, 451)]
        )
        for i in (451, 452, 453):
            t.now[f"e{i}"] = nd(i, name=f"o{i}", window="other", pid=9)
        t.display = self.d
        self.d.tree = t
        self.d.wins.append(win(12, title="other", x=400, pid=9))
        self.s._tree = self.t = t
        self.s.exited = list
        self.look = ScreenLook()

    def held(self) -> dict:
        return screen_tool._last_look[1]

    def test_the_schema_names_the_page(self):
        props = ScreenLook().schema()["function"]["parameters"]["properties"]
        self.assertEqual(props["page"]["type"], "integer")
        self.assertIn("page", ScreenLook.description)

    def test_page_one_is_what_a_look_always_was(self):
        out = self.look.run()
        self.assertEqual(out, self.look.run(page=1))
        self.assertIn('  e200 push button "b200"', out)
        self.assertNotIn("e201", out)
        self.assertIn("call again with page=2 for the next 200", out)

    def test_page_two_goes_on_from_two_hundred_and_one(self):
        self.look.run()
        out = self.look.run(page=2)
        self.assertTrue(out.startswith("page 2: elements 201 to 400 of 453"))
        self.assertIn('  e201 push button "b201"', out)
        self.assertNotIn("  e200 ", out)

    def test_an_id_from_page_one_still_works_after_page_two(self):
        mode("yolo")
        self.look.run()
        self.look.run(page=2)
        self.assertIn("e5", self.held())
        self.assertIn("e205", self.held())
        self.assertTrue(
            self.act.run(act="press", element="e5").startswith("pressed"),
        )
        self.assertTrue(
            self.act.run(act="press", element="e205").startswith("pressed"),
        )
        self.assertEqual(self.t.pressed, ["e5", "e205"])

    def test_and_all_three_pages_are_held_at_once(self):
        self.look.run()
        self.look.run(page=2)
        self.look.run(page=3)
        self.assertEqual(len(self.held()), 453)

    def test_looking_at_page_one_again_starts_over(self):
        self.look.run()
        self.look.run(page=2)
        self.look.run()
        self.assertNotIn("e205", self.held())

    def test_a_page_of_another_listing_is_not_added_to_this_one(self):
        """`e201` of the whole screen and `e1` of one window are two
        numberings: held together, an id would mean one of two things."""
        self.look.run(window="other")
        self.assertEqual(sorted(self.held()), ["e1", "e2", "e3"])
        self.look.run(page=2)
        self.assertNotIn("e1", self.held())
        self.assertIn("e201", self.held())

    def test_a_later_page_asked_first_holds_only_itself(self):
        self.look.run(page=2)
        self.assertEqual(len(self.held()), 200)
        self.assertNotIn("e1", self.held())

    def test_past_the_end_says_so(self):
        self.look.run()
        out = self.look.run(page=9)
        self.assertEqual(
            out, "no page 9: this listing has 3 pages (453 elements)."
        )

    def test_and_does_not_forget_what_is_held(self):
        self.look.run()
        self.look.run(page=9)
        self.assertIn("e5", self.held())

    def test_a_page_that_is_not_a_whole_number_from_one_is_refused(self):
        for bad in (0, -1, 1.5, "2", True, [2]):
            with self.subTest(bad=bad):
                out = self.look.run(page=bad)
                self.assertTrue(out.startswith("error: page is"), out)
        self.assertEqual(self.t.walks, [])

    def test_the_windows_with_no_structure_are_said_on_page_one_only(self):
        self.d.wins.append(win(13, title="bare", x=600, pid=3))
        self.assertIn("exposes no structure", self.look.run())
        self.assertNotIn("exposes no structure", self.look.run(page=2))

    def test_a_wait_compares_a_page_with_that_page(self):
        """Page two's listing is not "a change" from page one's."""
        self.look.run()
        self.look.run(page=2)
        with mock.patch.object(screen_tool, "_until", lambda f, s: f()):
            out = self.look.run(page=2, wait=0.1)
        self.assertIn("nothing changed", out)


_MANY = r"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

GLib.set_prgname("many")

def say(msg):
    print(msg, flush=True)

win = Gtk.Window(title="many")
grid = Gtk.Grid()
win.add(grid)
for i in range(250):
    b = Gtk.Button(label=f"k{i + 1:03d}")
    b.connect("clicked", lambda w: say("pressed " + w.get_label()))
    grid.attach(b, i % 25, i // 25, 1, 1)
win.connect("destroy", Gtk.main_quit)
win.show_all()
say("ready")
Gtk.main()
"""


class OnARealScreen(_Live):
    """One window with 250 buttons."""

    def test_both_pages_list_and_an_id_from_either_presses(self):
        if not _gtk3():
            self.skipTest("the system python has no GTK 3 through gi")
        s = self.start()
        mode("yolo")
        w = work_dir()
        (w / "many_gtk3.py").write_text(_MANY)
        pid = s.spawn(["/usr/bin/python3", "-I", "many_gtk3.py"], cwd=str(w))
        self.assertTrue(
            screenrig.wait_for(
                lambda: screenrig.by_title(s.display, "many"), 15
            )
        )
        first = self.look_until(lambda o: 'push button "k100"' in o)
        self.assertTrue(first, "the first page never filled")
        self.assertIn("call again with page=2", first)
        self.assertNotIn('"k001"', first)
        second = self.look.run(page=2)
        self.assertTrue(second.startswith("page 2: elements 201 to "), second)
        self.assertIn('push button "k001"', second)
        self.assertNotIn("page=3", second)
        one, two = self.ids(first, "many"), self.ids(second, "many")
        self.assertFalse(set(one.values()) & set(two.values()))
        out = self.act.run(act="press", element=one['push button "k240"'])
        self.assertTrue(out.startswith("pressed push button"), out)
        out = self.act.run(act="press", element=two['push button "k001"'])
        self.assertTrue(out.startswith("pressed push button"), out)
        said = screenrig.wait_for(
            lambda: (
                {"pressed k240", "pressed k001"}
                <= set(self.log(pid).splitlines())
            ),
            5,
        )
        self.assertTrue(said, self.log(pid))


if __name__ == "__main__":
    unittest.main()
