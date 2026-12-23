"""A look visits five thousand elements and stops."""

from __future__ import annotations

import time
import unittest
from unittest import mock

from tests import replhooks
from tests import screenrig
from tests import test_screen_act as acting
from yvsai.core.screen import tree
from yvsai.tools.permissions import DENIAL_MESSAGE


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


# 600 rows of ten buttons, each row a box of its own scrolled to its end.
_LONG = r"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk
w = Gtk.Window(title="Long")
w.set_default_size(700, 400)
rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
for r in range(600):
    row = Gtk.Box()
    for c in range(10):
        row.pack_start(Gtk.Button(label=f"r{r}c{c}"), True, True, 0)
    rows.pack_start(row, False, False, 0)
sw = Gtk.ScrolledWindow()
sw.add(rows)
w.add(sw)
w.connect("destroy", Gtk.main_quit)
w.show_all()


def down():
    adj = sw.get_vadjustment()
    adj.set_value(adj.get_upper())
    print("scrolled", flush=True)
    return False


GLib.timeout_add(400, down)
Gtk.main()
"""


_TABLE = r"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
w = Gtk.Window(title="Table")
w.set_default_size(500, 400)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
for name in ("One", "Two", "Three"):
    box.pack_start(Gtk.Button(label=name), False, False, 0)
store = Gtk.ListStore(str, str, str)
for i in range(100000):
    store.append([f"a{i}", f"b{i}", f"c{i}"])
view = Gtk.TreeView(model=store)
for i, title in enumerate(("A", "B", "C")):
    view.append_column(
        Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=i)
    )
sw = Gtk.ScrolledWindow()
sw.add(view)
box.pack_start(sw, True, True, 0)
w.add(box)
w.connect("destroy", Gtk.main_quit)
w.show_all()
print("up", flush=True)
Gtk.main()
"""


class TheProgramIsNotAskedToWalkWhatALookWillNot(acting._Live):
    """The first cut of this asked the window for every showing element below
    it, and the application walked its own tree to answer."""

    def test_a_cut_beside_a_table_leaves_the_program_answering(self):
        if not acting._gtk3():
            self.skipTest("the system python has no GTK 3 through gi")
        s = self.start()
        w = acting.work_dir()
        (w / "table.py").write_text(_TABLE)
        pid = s.spawn(["/usr/bin/python3", "-I", "table.py"], cwd=str(w))
        self.assertTrue(
            screenrig.wait_for(lambda: "up" in s.log(pid).read_text(), 60)
        )
        self.assertTrue(
            screenrig.wait_for(
                lambda: '"Three"' in self.look.run(find="three"), 30
            )
        )
        # The cut lands inside the window, before the table is reached.
        with mock.patch.object(tree, "_BUDGET", 3):
            t0 = time.monotonic()
            out = self.look.run()
            took = time.monotonic() - t0
        self.assertIn("limit of 3 elements", out)
        self.assertLess(took, 3.0, out)
        # What shows is still found, and the table is named, not
        # entered.
        self.assertIn('"Three"', out)
        self.assertIn("too many to list", out)
        t0 = time.monotonic()
        again = self.look.run()
        self.assertLess(time.monotonic() - t0, 3.0, again)
        self.assertNotIn("did not answer", again)
        self.assertNotIn("could not read", again)
        self.assertIn('"Three"', again)


class ALongWindowScrolledToItsEnd(acting._Live):
    def long(self) -> int:
        if not acting._gtk3():
            self.skipTest("the system python has no GTK 3 through gi")
        s = self.start()
        w = acting.work_dir()
        (w / "long.py").write_text(_LONG)
        pid = s.spawn(["/usr/bin/python3", "-I", "long.py"], cwd=str(w))
        self.assertTrue(
            screenrig.wait_for(
                lambda: "scrolled" in s.log(pid).read_text(), 20
            )
        )
        return pid

    def test_what_is_on_the_screen_is_listed(self):
        self.long()
        out = self.look.run()
        self.assertIn('"r599c0"', out)
        self.assertIn('"r599c5"', out)
        self.assertNotIn('"r300c0"', out)
        # Still cut, and it says so: the rows between are unread.
        self.assertIn("limit of 5000 elements", out)
        self.assertIn("showing", out.splitlines()[-1])

    def test_an_element_found_that_way_is_acted_on_like_any_other(self):
        self.long()
        acting.mode("yolo")
        out = self.look.run(find="r599c0")
        eid = next(
            line.split()[0]
            for line in out.splitlines()
            if line.startswith("  e") and '"r599c0"' in line
        )
        out = self.act.run(act="press", element=eid)
        self.assertIn('pressed push button "r599c0"', out)

    def test_keys_into_it_are_still_judged_as_a_window_not_read_whole(self):
        """The control on the guard: the walk is still cut, so what Enter could
        reach is not all read."""
        self.long()
        acting.mode("yolo")
        self.hook.answer = "deny"
        out = self.act.run(act="key", key="Return")
        self.assertTrue(out.startswith("BLOCKED:"), out)
        if self.hook.asked:
            self.assertEqual(out, DENIAL_MESSAGE)
            self.assertIn("more elements", self.hook.asked[-1][0])
        else:
            self.assertIn("more elements than this program reads", out)

    def test_a_program_with_no_such_answer_is_listed_as_it_was(self):
        """What a toolkit without the interface gets, and the control that the
        rows above came from that one call."""
        self.long()
        with mock.patch.object(tree, "_COLLECTION", "org.example.Nothing"):
            out = self.look.run()
        self.assertNotIn('"r599c0"', out)
        self.assertIn('"r0c0"', self.look.run(find="r0c0"))
        self.assertIn("limit of 5000 elements", out)


if __name__ == "__main__":
    unittest.main()
