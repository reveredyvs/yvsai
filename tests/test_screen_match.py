"""A window on the screen and the list of what is in it are matched on what
both sides know, and the title is the least of it.
"""

from __future__ import annotations

import os
import time
import unittest
from unittest import mock

from tests import test_screen_act as acting
from tests import test_screen_tools as looking
from tests import test_screen_tree as stage
from yvsai.core.screen import tree, x11
from yvsai.tools import screen as screen_tool
from yvsai.tools.permissions import DENIAL_MESSAGE

ME = os.getpid()  # a stand-in application is a connection of this process


def dialog(app="mail", title="Warning", button="Send", size=(300, 200)):
    objects = stage.good_tree(app, title, button)
    objects["/w"]["extents"] = (0, 0, *size)
    return objects


class APointInADialogTitledOtherwise(stage._Stranger):
    def at(self, *place, x=20, y=20):
        t = self.stage.connect(place=lambda: list(place))
        return t.at(x, y)

    def test_the_program_and_the_size_find_it(self):
        self.stage.app(dialog())
        hit = self.at(("Confirm", 0, 0, 300, 200, ME))
        self.assertIsNotNone(hit, "a dialog read as a window with no list")
        self.assertEqual((hit.role, hit.name), ("push button", "Send"))

    def test_another_programs_window_of_that_size_is_not_it(self):
        """The control: a size is not an identity."""
        self.stage.app(dialog())
        self.assertIsNone(self.at(("Confirm", 0, 0, 300, 200, 1)))

    def test_a_window_that_names_no_process_needs_the_title(self):
        self.stage.app(dialog())
        self.assertIsNone(self.at(("Confirm", 0, 0, 300, 200, None)))
        hit = self.at(("Warning", 0, 0, 300, 200, None))
        self.assertEqual(hit.name, "Send")

    def test_two_of_one_size_are_told_apart_by_the_title(self):
        """One program, two windows, one size: the title is what is left, and
        each window answers with its own button."""
        objects = dialog(title="Keep", button="Keep it")
        objects[stage.ROOT_PATH]["children"].append("/v")
        objects["/v"] = stage.obj(
            "frame", "Bin", ["/v/b"], (0, 0, 300, 200), stage.ROOT_PATH
        )
        objects["/v/b"] = stage.obj(
            "push button", "Delete", [], (10, 10, 80, 30), "/v"
        )
        self.stage.app(objects)
        self.assertEqual(self.at(("Bin", 0, 0, 300, 200, ME)).name, "Delete")
        self.assertEqual(self.at(("Keep", 0, 0, 300, 200, ME)).name, "Keep it")


class AWalkOfADialogTitledOtherwise(stage._Stranger):
    def test_asked_for_by_program_and_size_it_is_listed(self):
        self.stage.app(dialog())
        t = self.stage.connect()
        snap = t.look(window="Confirm", like=(ME, (300, 200)))
        names = [(n.role, n.name) for n in snap.nodes.values()]
        self.assertIn(("push button", "Send"), names, names)

    def test_asked_for_by_the_title_alone_it_is_not(self):
        """The control, and what the model's own `window=` still means."""
        self.stage.app(dialog())
        t = self.stage.connect()
        self.assertEqual(t.look(window="Confirm").nodes, {})

    def test_another_size_or_another_program_is_not_it(self):
        self.stage.app(dialog())
        t = self.stage.connect()
        for like in ((ME, (300, 201)), (1, (300, 200))):
            with self.subTest(like=like):
                snap = t.look(window="Confirm", like=like)
                self.assertEqual(snap.nodes, {})

    def test_a_look_says_whose_each_window_is_and_how_large(self):
        self.stage.app(dialog())
        snap = self.stage.connect().look()
        self.assertEqual(snap.tops, (("Warning", ME, (300, 200)),))


class KeysIntoADialogTitledOtherwise(acting._Faked):
    """The walk that judges where keys go asks for the window that HAS the
    keyboard, which X names by its own title."""

    def setUp(self):
        super().setUp()
        # X calls it "Confirm"; every element says it is in "rig".
        self.d.wins[0] = acting.win(11, title="Confirm")
        self.d.focus_xid = 11
        send = self.t.now["e1"]
        self.t.now["e1"] = acting.nd(
            1,
            name="Send",
            box=send.box,
            states=("showing", "is default"),
        )
        self.t.focus("e3")

    def test_return_asks_about_the_default_button(self):
        acting.mode("yolo")
        self.hook.answer = "deny"
        out = self.act.run(act="key", key="Return")
        self.assertEqual(out, DENIAL_MESSAGE)
        ((card, _),) = self.hook.asked
        self.assertIn("sends something", card)
        self.assertEqual(self.d.changes(), [])

    def test_text_with_no_newline_is_typed_unasked(self):
        acting.mode("yolo")
        out = self.act.run(act="type", text="abc")
        self.assertIn("typed", out)
        self.assertEqual(self.hook.asked, [])


class TheListingOfADialogTitledOtherwise(looking._Faked):
    def look_at(self, *windows, tops):
        snap = looking.snapshot(looking.node(1, window="Warning"))
        snap = tree.Snapshot(
            nodes=snap.nodes,
            windows=snap.windows,
            left_out=0,
            tops=tuple(tops),
        )
        display = looking.FakeDisplay()
        display.windows = lambda: list(windows)
        self.use(
            looking.FakeScreen(
                display=display, the_tree=looking.FakeTree(snap)
            )
        )
        return self.look.run()

    def test_it_is_not_called_a_window_with_no_structure(self):
        out = self.look_at(
            x11.Window(1, "Confirm", 5, 5, 300, 200, 40),
            tops=[("Warning", 40, (300, 200))],
        )
        self.assertIn('window "Warning"', out)
        self.assertNotIn("no structure", out)

    def test_a_bare_window_beside_it_still_is(self):
        """The control: another program's window that no list matches."""
        out = self.look_at(
            x11.Window(1, "Confirm", 5, 5, 300, 200, 40),
            x11.Window(2, "xcalc", 400, 5, 300, 200, 41),
            tops=[("Warning", 40, (300, 200))],
        )
        self.assertIn('exposes no structure: "xcalc"', out)
        self.assertNotIn('"Confirm"', out.split("exposes no structure")[1])

    def test_a_popup_of_a_listed_program_is_not_one_either(self):
        """A menu's popup is an X window of its own and no top-level of the
        tree: its items are listed under the window that owns it, so "exposes
        no structure … ask for a picture" was false of it too."""
        out = self.look_at(
            x11.Window(1, "Warning", 5, 5, 300, 200, 40),
            x11.Window(2, "prog", 5, 30, 136, 81, 40),
            tops=[("Warning", 40, (300, 200))],
        )
        self.assertNotIn("no structure", out)
        self.assertIn("popup", out)
        self.assertIn('"prog"', out)


# -- a popup: an X window of a listed program that is none of its windows ----

MENU, ITEM = 33, 35  # AT-SPI's numbers for `menu` and `menu item`


def menu_app(screen_dead=False):
    """A window with a menu open over it, as GTK 3 reports one: the popup is an
    X window with no top-level in the tree; its items are children of the
    `menu` in the bar."""
    o = stage.good_tree("prog", "Main", "Under")
    o["/w"]["children"] = ["/w/bar", "/w/b", "/w/c"]
    o["/w/b"]["extents"] = (10, 45, 60, 10)
    o["/w/c"] = stage.obj(
        "push button", "Beside", [], (200, 100, 50, 20), "/w"
    )
    o["/w/bar"] = stage.obj(
        "frame", "File", ["/w/bar/new", "/w/bar/send"], (0, 0, 40, 20), "/w"
    )
    o["/w/bar/new"] = stage.obj("frame", "New", [], (0, 0, 100, 20), "/w/bar")
    o["/w/bar/send"] = stage.obj(
        "frame", "Send report", [], (0, 20, 100, 20), "/w/bar"
    )
    o["/w/bar"]["role"] = MENU
    o["/w/bar/new"]["role"] = o["/w/bar/send"]["role"] = ITEM
    screen = {
        "/w": (0, 0, 300, 200),
        "/w/b": (10, 45, 60, 10),
        "/w/c": (200, 100, 50, 20),
        "/w/bar": (0, 0, 40, 20),
        "/w/bar/new": (0, 20, 100, 20),
        "/w/bar/send": (0, 40, 100, 20),
    }

    def wrong(path, member, msg):
        if path not in screen:
            return None
        if member == "GetExtents" and msg.body[0] == 0:
            x, y, w, h = screen[path]
            return ("(iiii)", ((0, 0, w, h) if screen_dead else (x, y, w, h),))
        if member == "GetAccessibleAtPoint":
            px, py, kind = msg.body
            sender = stage._field(msg, "destination")
            for kid in o[path]["children"]:
                x, y, w, h = screen[kid] if kind == 0 else o[kid]["extents"]
                if x <= px < x + w and y <= py < y + h:
                    return ("(so)", ((sender, kid),))
            return ("(so)", (("", stage._NULL),))
        return None

    return o, wrong


POPUP = ("prog", 0, 20, 100, 40, ME)
MAIN = ("Main", 0, 0, 300, 200, ME)


class APopupOfAListedProgram(stage._Stranger):
    """A point in a popup is never "nothing there": the program has a list, and
    the popup's items are in it."""

    def tree(self, *place, **kw):
        o, wrong = menu_app(**kw)
        self.stage.app(o, wrong)
        t = self.stage.connect(place=lambda: list(place or (POPUP, MAIN)))
        return t, {n.name: n for n in t.look().nodes.values()}

    def test_a_bare_point_in_it_cannot_be_judged(self):
        t, _ = self.tree()
        with self.assertRaises(tree.Unplaced):
            t.at(50, 50)

    def test_which_is_a_refusal_wherever_silence_is(self):
        """Every caller that refuses on `NoAnswer` refuses on this."""
        self.assertTrue(issubclass(tree.Unplaced, tree.NoAnswer))

    def test_beside_one_of_its_items_the_point_is_read(self):
        t, n = self.tree()
        hit = t.at(50, 50, near=n["Send report"])
        self.assertEqual((hit.role, hit.name), ("menu item", "Send report"))

    def test_what_is_there_is_named_and_not_what_was_hoped(self):
        t, n = self.tree()
        self.assertEqual(t.at(50, 30, near=n["Send report"]).name, "New")

    def test_an_element_beneath_the_popup_is_not_in_it(self):
        """`Under` lies wholly inside the popup's rectangle and its own parent
        would name it at the point: it is a button of the window BELOW, where a
        click cannot reach."""
        t, n = self.tree()
        with self.assertRaises(tree.Unplaced):
            t.at(40, 50, near=n["Under"])

    def test_a_toolkit_that_does_not_say_where_cannot_be_judged(self):
        t, n = self.tree(screen_dead=True)
        with self.assertRaises(tree.Unplaced):
            t.at(50, 50, near=n["Send report"])

    def test_a_window_of_a_program_with_no_list_is_still_nothing(self):
        t, _ = self.tree(("xcalc", 0, 20, 100, 40, 1), MAIN)
        self.assertIsNone(t.at(50, 50))

    def test_the_window_below_is_read_as_it_always_was(self):
        t, n = self.tree()
        self.assertEqual(t.at(210, 110).name, "Beside")

    def test_an_element_says_where_it_is_on_the_screen(self):
        t, n = self.tree()
        self.assertEqual(t.spot(n["Send report"]), (0, 40, 100, 20))

    def test_and_says_nothing_where_the_toolkit_does_not(self):
        t, n = self.tree(screen_dead=True)
        self.assertIsNone(t.spot(n["Send report"]))


class AToolkitWhoseWindowBoxesAreWrong(stage._Stranger):
    """Sized by the first, the frame matched no X window, so a point in the
    program's MAIN window read as nothing there."""

    X = ("Player", 340, 190, 600, 420, ME)

    def setUp(self):
        super().setUp()
        o = stage.good_tree("player", "Player", "Play")
        o["/w"]["extents"] = (0, -190, 940, 800)
        o["/w/b"]["extents"] = (3, -187, 372, 796)
        screen = {"/w": (340, 190, 600, 420), "/w/b": (343, 577, 32, 32)}

        def wrong(path, member, msg):
            if path not in screen:
                return None
            if member == "GetExtents" and msg.body[0] == 0:
                return ("(iiii)", (screen[path],))
            if member == "GetAccessibleAtPoint":
                px, py, kind = msg.body
                sender = stage._field(msg, "destination")
                for kid in o[path]["children"]:
                    x, y, w, h = screen[kid] if kind == 0 else (0, 0, 0, 0)
                    if x <= px < x + w and y <= py < y + h:
                        return ("(so)", ((sender, kid),))
                return ("(so)", (("", stage._NULL),))
            return None

        self.stage.app(o, wrong)
        self.t = self.stage.connect(place=lambda: [self.X])

    def test_its_window_is_sized_as_the_screen_shows_it(self):
        snap = self.t.look()
        self.assertEqual(snap.tops, (("Player", ME, (600, 420)),))
        self.assertEqual({n.frame for n in snap.nodes.values()}, {(600, 420)})

    def test_a_point_in_it_is_read_in_screen_coordinates(self):
        hit = self.t.at(350, 590)
        self.assertIsNotNone(hit, "the main window read as nothing there")
        self.assertEqual((hit.role, hit.name), ("push button", "Play"))

    def test_and_a_point_on_nothing_is_nothing(self):
        """The control: it is a window with a list, not a popup."""
        self.assertIsNone(self.t.at(700, 300))


class APressIsTheClickAPersonMakes(acting._Faked):
    """Where the tree says where an element is and names it at that point,
    `press` is one left click there, said as a press."""

    def setUp(self):
        super().setUp()
        acting.mode("yolo")
        # The element's own account of where it is: its window's corner
        # plus its box, as GTK 3 answers.
        self.t.spot = lambda node: node.box

    def clicks(self):
        return [c for c in self.d.calls if c[0] == "click"]

    def test_a_press_clicks_and_says_pressed(self):
        out = self.act.run(act="press", element="e2")
        self.assertEqual(
            out, 'pressed push button "Cancel" in window "rig" (rig)'
        )
        self.assertEqual(self.t.pressed, [], "the action was sent as well")
        self.assertEqual(self.clicks(), [("click", 50, 55)])

    def test_a_tree_that_places_nothing_is_sent_the_action(self):
        """The control, and every stand-in this suite had before."""
        del self.t.spot
        out = self.act.run(act="press", element="e2")
        self.assertIn("pressed push button", out)
        self.assertEqual(self.t.pressed, ["e2"])
        self.assertEqual(self.clicks(), [])

    def test_a_point_that_names_something_else_is_sent_the_action(self):
        self.t.at_answer = self.t.now["e5"]
        out = self.act.run(act="press", element="e2")
        self.assertIn("pressed push button", out)
        self.assertEqual(self.t.pressed, ["e2"])
        self.assertEqual(self.clicks(), [])

    def later(self):
        """The point names the element the first time it is asked, and
        something else every time after: what came over a button between the
        probe and the act."""
        real, calls = self.t.at, []

        def at(x, y, near=None):
            calls.append((x, y))
            return real(x, y) if len(calls) == 1 else self.t.now["e5"]

        self.t.at = at

    def test_a_click_the_run_cannot_check_is_sent_as_the_action(self):
        self.later()
        out = self.act.run(act="press", element="e2")
        self.assertIn("pressed push button", out)
        self.assertEqual(self.t.pressed, ["e2"])
        self.assertEqual(self.clicks(), [])

    def test_and_so_is_one_that_moved_while_its_card_was_up(self):
        self.later()
        self.hook.answer = "once"
        out = self.act.run(act="press", element="e1")
        self.assertIn('pressed push button "Send"', out)
        self.assertEqual(self.t.pressed, ["e1"])
        self.assertEqual(self.clicks(), [])

    def test_it_is_judged_as_a_press_on_the_element(self):
        """Send is on the block list for a press, and the card comes before any
        click."""
        self.hook.answer = "deny"
        out = self.act.run(act="press", element="e1")
        self.assertEqual(out, DENIAL_MESSAGE)
        ((card, _),) = self.hook.asked
        self.assertIn("sends something", card)
        self.assertEqual(self.d.changes(), [])

    def test_two_presses_are_two_clicks_and_never_a_double_click(self):
        """A second press inside the double-click time waits it out: a row
        takes a double click for its own action."""
        p = mock.patch.object(screen_tool, "_DOUBLE_S", 0.3)
        p.start()
        self.addCleanup(p.stop)
        self.act.run(act="press", element="e2")
        first = time.monotonic()
        self.act.run(act="press", element="e2")
        self.assertGreaterEqual(time.monotonic() - first, 0.25)
        # One plain left click each: a double is recorded with its
        # count.
        self.assertEqual(self.clicks(), [("click", 50, 55)] * 2)


class ActsInAPopup(acting._Faked):
    def setUp(self):
        super().setUp()
        acting.mode("yolo")

    def test_a_bare_point_in_one_is_refused_and_says_what_works(self):
        self.t.at_answer = tree.Unplaced("popup")
        out = self.act.run(act="click", x=50, y=50)
        self.assertTrue(out.startswith("BLOCKED:"), out)
        self.assertIn("in a popup", out)
        self.assertIn("element", out)
        self.assertNotIn("did not answer", out)
        self.assertEqual(self.d.changes(), [])

    def test_an_entry_is_clicked_without_raising_its_popup(self):
        """The popup is the server's to stack and has no keyboard: a raise or a
        focus there closes the menu the click was for."""
        item = acting.nd(
            30, role="menu item", name="Reload", box=(0, 20, 100, 20)
        )
        self.t.now["e30"] = item
        screen_tool._remember(
            self.d, {**screen_tool._last_look[1], "e30": item}
        )
        self.d.wins.append(x11.Window(12, "prog", 0, 60, 100, 60, 7, True))
        self.t.spot = lambda node: (0, 80, 100, 20)
        self.t.at_answer = item
        out = self.act.run(act="click", element="e30")
        self.assertIn('clicked menu item "Reload"', out)
        kinds = [c[0] for c in self.d.calls]
        self.assertNotIn("raise", kinds, self.d.calls)
        self.assertNotIn("focus", kinds, self.d.calls)
        clicks = [c for c in self.d.calls if c[0] == "click"]
        self.assertEqual(clicks, [("click", 50, 90)])

    def test_keys_aimed_at_an_entry_are_refused_with_the_move(self):
        item = acting.nd(
            30, role="menu item", name="Reload", box=(0, 20, 100, 20)
        )
        self.t.now["e30"] = item
        screen_tool._remember(
            self.d, {**screen_tool._last_look[1], "e30": item}
        )
        self.d.wins.append(x11.Window(12, "prog", 0, 60, 100, 60, 7, True))
        self.t.spot = lambda node: (0, 80, 100, 20)
        self.t.at_answer = item
        out = self.act.run(act="key", element="e30", key="Down")
        self.assertIn("in a popup", out)
        self.assertEqual(
            [c for c in self.d.calls if c[0] in ("key", "click")], []
        )


_DIALOG = r"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

GLib.set_prgname("asker")

def say(msg):
    print(msg, flush=True)

win = Gtk.Window(title="Asker")
win.set_default_size(300, 120)

def ask(*_a):
    d = Gtk.MessageDialog(transient_for=win, modal=False,
                          message_type=Gtk.MessageType.WARNING,
                          text="Send it to everyone?")
    d.set_title("Confirm")
    d.add_button("Cancel", Gtk.ResponseType.CANCEL)
    d.add_button("Send", Gtk.ResponseType.OK)
    d.set_default_response(Gtk.ResponseType.OK)
    d.connect("response", lambda dd, r: (say("answered:%d" % int(r)),
                                         dd.destroy()))
    d.show_all()

b = Gtk.Button(label="Ask")
b.connect("clicked", ask)
win.add(b)
win.connect("destroy", Gtk.main_quit)
win.show_all()
Gtk.main()
"""


class ARealDialogTitledOtherwise(acting._Live):
    """GTK 3's own message dialog on a fenced screen: X titles it "Confirm" and
    the tree calls it `alert "Warning"`."""

    def setUp(self):
        super().setUp()
        if not acting._gtk3():
            self.skipTest("the system python has no GTK 3 through gi")
        self.start()
        w = acting.work_dir()
        (w / "asker.py").write_text(_DIALOG)
        self.pid = self.s.spawn(
            ["/usr/bin/python3", "-I", "asker.py"], cwd=str(w)
        )
        ids = self.looked("Asker", 'push button "Ask"')
        acting.mode("yolo")
        out = self.act.run(act="click", element=ids['push button "Ask"'])
        self.assertIn("clicked", out)
        self.assertTrue(
            acting.screenrig.wait_for(
                lambda: acting.screenrig.by_title(self.s.display, "Confirm"),
                15,
            ),
            "the dialog was never mapped",
        )

    def dialog(self):
        return acting.screenrig.by_title(self.s.display, "Confirm")

    def test_the_two_names_are_what_this_is_about(self):
        """The premise, read off the screen: without it every test here passes
        on a toolkit that titles both alike."""
        out = self.look_until(lambda o: '"Send"' in o)
        self.assertTrue(out, "the dialog's buttons were never listed")
        self.assertIn('window "Warning"', out)
        self.assertNotIn('window "Confirm"', out)

    def test_the_look_does_not_call_it_structureless(self):
        out = self.look_until(lambda o: '"Send"' in o)
        self.assertTrue(out, "the dialog's buttons were never listed")
        self.assertNotIn("no structure", out)

    def test_return_into_it_asks_about_send(self):
        w = self.dialog()
        # On the message, which takes no keyboard of its own: the click
        # gives the WINDOW the keyboard, and its default button is
        # Send.
        out = self.act.run(act="click", x=w.x + w.w // 2, y=w.y + 20)
        self.assertIn('in window "Confirm"', out)
        self.hook.answer = "deny"
        out = self.act.run(act="key", key="Return")
        self.assertEqual(out, DENIAL_MESSAGE)
        ((card, _),) = self.hook.asked
        self.assertIn("sends something", card)
        self.assertNotIn("answered:", self.log(self.pid))

    def test_its_listed_button_can_be_clicked(self):
        ids = self.looked("Warning", 'push button "Cancel"')
        out = self.act.run(act="click", element=ids['push button "Cancel"'])
        self.assertIn('clicked push button "Cancel"', out)
        self.assertTrue(
            acting.screenrig.wait_for(
                lambda: "answered:" in self.log(self.pid), 10
            ),
            self.log(self.pid),
        )
        self.assertNotIn("answered:-5", self.log(self.pid))


_EDITOR = r"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

GLib.set_prgname("editor")

def say(msg):
    print(msg, flush=True)

win = Gtk.Window(title="Editor")
win.set_default_size(320, 160)

def modal(word):
    # The handler does not return until the dialog is answered: a nested
    # main loop, which is what "Save As..." is in most GTK 3 programs.
    d = Gtk.MessageDialog(transient_for=win, modal=True,
                          message_type=Gtk.MessageType.QUESTION,
                          buttons=Gtk.ButtonsType.OK, text=word + " where?")
    d.set_title(word)
    say("asking:" + word)
    r = d.run()
    d.destroy()
    say("answered:" + word)

box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
bar = Gtk.MenuBar()
top = Gtk.MenuItem(label="File")
menu = Gtk.Menu()
save = Gtk.MenuItem(label="Save As...")
save.connect("activate", lambda *_a: modal("Save"))
send = Gtk.MenuItem(label="Send report")
send.connect("activate", lambda *_a: say("sent"))
menu.append(save)
menu.append(send)
top.set_submenu(menu)
bar.append(top)
box.pack_start(bar, False, False, 0)
b = Gtk.Button(label="Open dialog")
b.connect("clicked", lambda *_a: modal("Open"))
box.pack_start(b, False, False, 0)
win.add(box)
win.connect("destroy", Gtk.main_quit)
win.show_all()
Gtk.main()
"""


class ARealMenuAndADialogThatWaits(acting._Live):
    """GTK 3 on a fenced screen: a menu, whose popup is an X window of its own,
    and handlers that run a modal dialog and wait for it."""

    def setUp(self):
        super().setUp()
        if not acting._gtk3():
            self.skipTest("the system python has no GTK 3 through gi")
        self.start()
        w = acting.work_dir()
        (w / "editor.py").write_text(_EDITOR)
        self.pid = self.s.spawn(
            ["/usr/bin/python3", "-I", "editor.py"], cwd=str(w)
        )
        self.found = self.looked("Editor", 'push button "Open dialog"')
        acting.mode("yolo")

    def said(self, word: str) -> bool:
        return bool(
            acting.screenrig.wait_for(lambda: word in self.log(self.pid), 10)
        )

    def still_answers(self) -> str:
        out = self.look_until(lambda o: 'push button "OK"' in o, 10)
        self.assertTrue(out, "the dialog was never listed: " + self.look.run())
        self.assertNotIn("did not answer", out)
        return out

    def open_menu(self) -> dict:
        out = self.act.run(act="click", element=self.found['menu "File"'])
        self.assertIn('clicked menu "File"', out)
        return self.looked("Editor", 'menu item "Send report"')

    def popup(self):
        return acting.screenrig.wait_for(
            lambda: next(
                (w for w in self.s.display.windows() if w.popup), None
            ),
            5,
        )

    def test_a_pressed_button_that_opens_a_dialog_leaves_it_answering(self):
        out = self.act.run(
            act="press", element=self.found['push button "Open dialog"']
        )
        self.assertIn('pressed push button "Open dialog"', out)
        self.assertTrue(self.said("asking:Open"), self.log(self.pid))
        self.still_answers()

    def test_the_dialog_it_opened_can_be_answered(self):
        self.act.run(
            act="press", element=self.found['push button "Open dialog"']
        )
        self.assertTrue(self.said("asking:Open"))
        listing = self.still_answers()
        ok = next(
            line.split()[0]
            for line in listing.splitlines()
            if 'push button "OK"' in line
        )
        out = self.act.run(act="click", element=ok)
        self.assertIn('clicked push button "OK"', out)
        self.assertTrue(self.said("answered:Open"), self.log(self.pid))

    def test_a_menus_entry_can_be_clicked(self):
        ids = self.open_menu()
        out = self.act.run(act="click", element=ids['menu item "Save As..."'])
        self.assertIn('clicked menu item "Save As..."', out)
        self.assertTrue(self.said("asking:Save"), self.log(self.pid))
        self.still_answers()

    def test_a_menus_entry_can_be_pressed_and_it_still_answers(self):
        ids = self.open_menu()
        out = self.act.run(act="press", element=ids['menu item "Save As..."'])
        self.assertIn('pressed menu item "Save As..."', out)
        self.assertTrue(self.said("asking:Save"), self.log(self.pid))
        self.still_answers()

    def test_a_blocked_entry_asks_by_element(self):
        ids = self.open_menu()
        self.hook.answer = "deny"
        out = self.act.run(act="click", element=ids['menu item "Send report"'])
        self.assertEqual(out, DENIAL_MESSAGE)
        ((card, _),) = self.hook.asked
        self.assertIn("sends something", card)
        self.assertNotIn("sent", self.log(self.pid))

    def test_a_bare_point_on_a_blocked_entry_is_refused(self):
        self.open_menu()
        pop = self.popup()
        self.assertIsNotNone(pop, "the menu's popup never mapped")
        # Two entries: the second is the lower half.
        out = self.act.run(
            act="click", x=pop.x + pop.w // 2, y=pop.y + pop.h * 3 // 4
        )
        self.assertTrue(out.startswith("BLOCKED:"), out)
        self.assertIn("in a popup", out)
        self.assertEqual(self.hook.asked, [])
        acting.time.sleep(0.5)
        self.assertNotIn("sent", self.log(self.pid))


class TheToolsAskTheWalkByProgramAndSize(unittest.TestCase):
    def test_the_stand_ins_take_what_the_tool_sends(self):
        """`_walk` sends `like`; a stand-in that does not take it would fail
        every keyboard test with a TypeError that reads as the tool's."""
        for fake in (acting.FakeTree(), looking.FakeTree()):
            with self.subTest(fake=type(fake).__module__):
                fake.look(window="w", cap=5, like=(7, (300, 200)))
        self.assertTrue(hasattr(screen_tool.ScreenAct, "_walk"))


def setUpModule():  # noqa: N802
    acting.setUpModule()


if __name__ == "__main__":
    unittest.main()
