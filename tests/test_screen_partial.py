"""Keys into a window too large to walk."""

from __future__ import annotations

import unittest
from dataclasses import replace

from tests import replhooks
from tests import screenrig
from tests import test_screen_act as acting
from tests.test_screen_act import mode
from yvsai.core.screen import tree
from yvsai.tools.permissions import BY_YOLO, DENIAL_MESSAGE


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


class _Cut(acting._Faked):
    """The standard window holding the keyboard, and every walk of it cut at
    the limit."""

    def setUp(self):
        super().setUp()
        self.d.focus_xid = 11
        self.how = {"cut": True}
        # The two fields say what a field says.
        for k in ("e3", "e4"):
            n = self.t.now[k]
            self.t.now[k] = replace(
                n, states=frozenset({*n.states, "editable"})
            )
        real = self.t.look

        def look(window="", cap=tree.CAP, like=None):
            return replace(real(window, cap, like), **self.how)

        self.t.look = look

    def holds(self, *ids) -> None:
        for k, n in list(self.t.now.items()):
            states = set(n.states) - {"focused"}
            if k in ids:
                states.add("focused")
            self.t.now[k] = replace(n, states=frozenset(states))

    def sent(self) -> list:
        return [c for c in self.d.calls if c[0] in ("type_text", "key")]


class TextGoesIntoTheFieldTheProgramNames(_Cut):
    def test_typing_runs_with_no_card(self):
        mode("yolo")
        self.holds("e3")
        out = self.act.run(act="type", text="hello world")
        self.assertIn("typed 11 characters", out)
        self.assertEqual(self.hook.asked, [])
        self.assertEqual(self.sent(), [("type_text", "hello world")])

    def test_the_keys_that_move_run_too(self):
        mode("yolo")
        self.holds("e3")
        for key in ("Tab", "BackSpace", "shift+Tab", "Down"):
            with self.subTest(key):
                out = self.act.run(act="key", key=key)
                self.assertIn(f"pressed {key}", out)
        self.assertEqual(self.hook.asked, [])

    def test_with_no_field_named_keys_are_refused_as_they_were(self):
        mode("yolo")
        self.holds()
        for kw in ({"act": "type", "text": "abc"}, {"act": "key", "key": "a"}):
            with self.subTest(kw):
                out = self.act.run(**kw)
                self.assertTrue(out.startswith("BLOCKED:"), out)
                self.assertIn("more elements than this program reads", out)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.hook.asked, [])

    def test_two_that_claim_the_keyboard_are_not_one_field(self):
        mode("yolo")
        self.holds("e2", "e3")
        out = self.act.run(act="type", text="abc")
        self.assertTrue(out.startswith("BLOCKED:"), out)
        self.assertEqual(self.sent(), [])

    def test_a_password_field_still_stops_for_the_user(self):
        mode("yolo")
        self.hook.answer = "deny"
        self.holds("e4")
        out = self.act.run(act="type", text="hunter2")
        self.assertEqual(out, DENIAL_MESSAGE)
        ((card, _),) = self.hook.asked
        self.assertIn("password", card)
        self.assertNotIn("hunter2", card)
        self.assertEqual(self.sent(), [])

    def test_a_button_that_sends_still_stops(self):
        """Space on a focused Send button: the block list reads the element the
        program named, as in any window."""
        mode("yolo")
        self.hook.answer = "deny"
        self.holds("e1")
        out = self.act.run(act="key", key="space")
        self.assertEqual(out, DENIAL_MESSAGE)
        self.assertIn("sends something", self.hook.asked[0][0])
        self.assertEqual(self.sent(), [])


class OnlyAFieldTakesTextUnasked(_Cut):
    """ "The field the program says has the keyboard": a field."""

    def test_text_at_something_that_is_not_a_field_asks(self):
        mode("yolo")
        self.hook.answer = "deny"
        self.holds("e2")
        for kw in (
            {"act": "type", "text": "abc"},
            {"act": "key", "key": "a"},
            {"act": "key", "key": "Tab"},
        ):
            with self.subTest(kw):
                self.hook.asked.clear()
                out = self.act.run(**kw)
                self.assertEqual(out, DENIAL_MESSAGE)
                self.assertIn("more elements", self.hook.asked[0][0])
        self.assertEqual(self.sent(), [])

    def test_approved_it_goes_and_the_answer_is_not_kept(self):
        mode("yolo")
        self.hook.answer = "always"
        self.holds("e2")
        for n in (1, 2):
            self.assertIn("pressed Tab", self.act.run(act="key", key="Tab"))
            self.assertEqual(len(self.hook.asked), n)

    def test_text_aimed_at_something_that_is_not_a_field_asks(self):
        mode("yolo")
        self.hook.answer = "deny"
        self.holds()
        out = self.act.run(act="type", element="e2", text="abc")
        self.assertEqual(out, DENIAL_MESSAGE)
        self.assertEqual(self.d.changes(), [])
        # Nothing has the keyboard yet: the card says what WOULD take
        # the keys, never that the element says it has them.
        card = self.hook.asked[0][0]
        self.assertIn(
            'what would take the keys there is push button "Cancel"', card
        )
        self.assertNotIn("says it has the keyboard", card)

    def test_the_probe_promises_that_card(self):
        mode("yolo")
        self.holds("e2")
        self.assertEqual(
            self.act.permit_probe({"act": "type", "text": "abc"}), ("", True)
        )


class OnlyTextAndTheKeysThatMoveRunUnasked(_Cut):
    """A key is let through by being on a list, never by being off one."""

    def test_a_key_that_is_neither_asks(self):
        mode("yolo")
        self.hook.answer = "deny"
        self.holds("e3")
        for key in (
            "F5",
            "Escape",
            "Menu",
            "Insert",
            "shift+Insert",
            "shift+F10",
            "XF86Reload",
            "Print",
        ):
            with self.subTest(key):
                self.hook.asked.clear()
                out = self.act.run(act="key", key=key)
                self.assertEqual(out, DENIAL_MESSAGE)
                self.assertEqual(len(self.hook.asked), 1)
                self.assertIn("more elements", self.hook.asked[0][0])
        self.assertEqual(self.sent(), [])

    def test_a_character_and_a_move_do_not(self):
        mode("yolo")
        self.holds("e3")
        for key in (
            "a",
            "shift+a",
            "7",
            "space",
            "Left",
            "shift+Right",
            "Home",
            "End",
            "Page_Down",
            "Delete",
        ):
            with self.subTest(key):
                out = self.act.run(act="key", key=key)
                self.assertIn(f"pressed {key}", out)
        self.assertEqual(self.hook.asked, [])

    def test_the_probe_agrees(self):
        mode("yolo")
        self.holds("e3")
        probe = self.act.permit_probe
        self.assertEqual(probe({"act": "key", "key": "F5"}), ("", True))
        self.assertEqual(
            probe({"act": "key", "key": "Left"}), (BY_YOLO, False)
        )


class EnterAndShortcutsAskEveryTime(_Cut):
    def test_enter_puts_a_card_under_yolo_and_keeps_no_answer(self):
        mode("yolo")
        self.hook.answer = "always"
        self.holds("e3")
        for n in (1, 2):
            out = self.act.run(act="key", key="Return")
            self.assertIn("pressed Return", out)
            self.assertEqual(len(self.hook.asked), n)
        card = self.hook.asked[0][0]
        self.assertIn("more elements than this program reads", card)
        self.assertIn("never kept", card)
        self.assertIn("Return", card)
        self.assertIs(self.act.prompt_answered, True)

    def test_denied_nothing_is_pressed(self):
        mode("yolo")
        self.hook.answer = "deny"
        self.holds("e3")
        out = self.act.run(act="key", key="Return")
        self.assertEqual(out, DENIAL_MESSAGE)
        self.assertEqual(self.sent(), [])

    def test_a_shortcut_asks_whatever_it_holds(self):
        mode("yolo")
        self.hook.answer = "deny"
        self.holds("e3")
        for key in ("ctrl+a", "alt+s", "ctrl+shift+v", "super+l"):
            with self.subTest(key):
                self.hook.asked.clear()
                out = self.act.run(act="key", key=key)
                self.assertEqual(out, DENIAL_MESSAGE)
                self.assertEqual(len(self.hook.asked), 1)
        self.assertEqual(self.sent(), [])

    def test_text_that_ends_its_line_asks(self):
        mode("yolo")
        self.hook.answer = "deny"
        self.holds("e3")
        out = self.act.run(act="type", text="abc\n")
        self.assertEqual(out, DENIAL_MESSAGE)
        self.assertEqual(self.sent(), [])

    def test_with_nobody_to_ask_it_is_refused(self):
        mode("yolo")
        self.act.approval_hook = None
        self.holds("e3")
        out = self.act.run(act="key", key="Return")
        self.assertTrue(out.startswith("BLOCKED:"), out)
        self.assertEqual(self.sent(), [])

    def test_the_probe_promises_that_card_and_no_other(self):
        mode("yolo")
        self.holds("e3")
        probe = self.act.permit_probe
        self.assertEqual(probe({"act": "key", "key": "Return"}), ("", True))
        self.assertEqual(probe({"act": "key", "key": "ctrl+a"}), ("", True))
        self.assertEqual(
            probe({"act": "type", "text": "abc"}), (BY_YOLO, False)
        )
        self.holds()
        self.assertEqual(probe({"act": "type", "text": "abc"}), ("", False))
        self.assertEqual(self.d.changes(), [])


class KeysAimedAtAnElement(_Cut):
    def clicking_moves_the_keyboard_to(self, eid: str) -> None:
        real = self.d.click

        def click(*a, **kw):
            out = real(*a, **kw)
            self.holds(eid)
            return out

        self.d.click = click

    def test_text_at_a_field_is_typed_once_the_field_says_it_holds_it(self):
        mode("yolo")
        self.holds()
        self.clicking_moves_the_keyboard_to("e3")
        out = self.act.run(act="type", element="e3", text="abc")
        self.assertIn("typed 3 characters into text", out)
        self.assertEqual(self.hook.asked, [])

    def test_a_field_that_never_says_so_is_not_typed_into(self):
        mode("yolo")
        self.holds()
        # The stand-in gives the keyboard to what is clicked; here the
        # click moves nothing.
        self.t.focus_at = lambda x, y: None
        out = self.act.run(act="type", element="e3", text="abc")
        self.assertTrue(out.startswith("error:"), out)
        self.assertEqual(self.sent(), [])

    def test_enter_at_a_field_asks(self):
        mode("yolo")
        self.hook.answer = "deny"
        self.holds("e3")
        out = self.act.run(act="key", element="e3", key="Return")
        self.assertEqual(out, DENIAL_MESSAGE)
        self.assertIn("more elements", self.hook.asked[0][0])
        self.assertEqual(self.d.changes(), [])


class WhatWasNotOpened(_Cut):
    def test_a_walk_that_ran_out_of_time_is_still_a_refusal(self):
        mode("yolo")
        self.how = {"late": 1, "unanswered": 1}
        self.holds("e3")
        out = self.act.run(act="type", text="abc")
        self.assertTrue(out.startswith("BLOCKED:"), out)
        self.assertEqual(self.sent(), [])

    def test_a_program_that_did_not_answer_is_still_a_refusal(self):
        mode("yolo")
        self.how = {"cut": True, "unanswered": 1}
        self.holds("e3")
        out = self.act.run(act="type", text="abc")
        self.assertTrue(out.startswith("BLOCKED:"), out)
        self.assertEqual(self.sent(), [])

    def test_a_window_read_whole_is_judged_as_it_always_was(self):
        """The control: Enter in a plain field of a window walked to its end
        runs under yolo with no card, as before."""
        mode("yolo")
        self.how = {}
        self.holds("e3")
        out = self.act.run(act="key", key="Return")
        self.assertIn("pressed Return", out)
        self.assertEqual(self.hook.asked, [])


class TheModelIsToldHowABrowserListsItsPages(unittest.TestCase):
    """The other half of the decision."""

    def test_the_description_names_the_switch(self):
        from yvsai.core.compaction import est_tokens
        from yvsai.tools.screen import ScreenOpen

        said = [
            x
            for x in ScreenOpen.description.split(". ")
            if "--force-renderer-accessibility" in x
        ]
        self.assertEqual(len(said), 1, ScreenOpen.description)
        self.assertIn("Chromium", said[0])
        self.assertLessEqual(est_tokens(said[0]), 30, est_tokens(said[0]))

    def test_the_command_is_still_passed_as_written(self):
        from yvsai.tools import screen

        self.assertNotIn(
            "force-renderer-accessibility",
            "".join(
                line
                for line in open(screen.__file__, encoding="utf-8")
                if "spawn(" in line or "SHELL" in line
            ),
        )


# 600 rows of ten buttons and one field after them, scrolled to its end: 6,600
# elements, the field among the last.
_FORM = r"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk
w = Gtk.Window(title="Long form")
w.set_default_size(700, 400)
rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
for r in range(600):
    row = Gtk.Box()
    for c in range(10):
        row.pack_start(Gtk.Button(label=f"r{r}c{c}"), True, True, 0)
    rows.pack_start(row, False, False, 0)
entry = Gtk.Entry()
entry.connect("changed", lambda e: print("field:" + e.get_text(), flush=True))
entry.connect("activate", lambda e: print("entered", flush=True))
rows.pack_start(entry, False, False, 0)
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


class ARealWindowPastTheLimit(acting._Live):
    def test_a_field_at_its_end_is_clicked_typed_into_and_enter_asks(self):
        if not acting._gtk3():
            self.skipTest("the system python has no GTK 3 through gi")
        s = self.start()
        acting.mode("yolo")
        w = acting.work_dir()
        (w / "form.py").write_text(_FORM)
        pid = s.spawn(["/usr/bin/python3", "-I", "form.py"], cwd=str(w))
        log = s.log(pid)
        self.assertTrue(
            screenrig.wait_for(lambda: "scrolled" in log.read_text(), 20)
        )
        out = self.look.run(find="text")
        self.assertIn("limit of 5000 elements", out)
        eid = next(
            line.split()[0]
            for line in out.splitlines()
            if line.startswith("  e") and " text" in line
        )
        self.assertIn("clicked text", self.act.run(act="click", element=eid))
        out = self.act.run(act="type", text="abc")
        self.assertIn("typed 3 characters", out)
        self.assertTrue(
            screenrig.wait_for(lambda: "field:abc" in log.read_text(), 5)
        )
        self.hook.answer = "deny"
        out = self.act.run(act="key", key="Return")
        self.assertEqual(out, DENIAL_MESSAGE)
        self.assertIn("more elements", self.hook.asked[-1][0])
        self.assertNotIn("entered", log.read_text())
        self.hook.answer = "once"
        out = self.act.run(act="key", key="Return")
        self.assertIn("pressed Return", out)
        self.assertTrue(
            screenrig.wait_for(lambda: "entered" in log.read_text(), 5)
        )


if __name__ == "__main__":
    unittest.main()
