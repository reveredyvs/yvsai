"""Keys with no element go to the window that takes them, and are judged there."""

from __future__ import annotations

import unittest

from tests import replhooks
from tests import test_screen_act as acting
from tests.test_screen_act import mode, nd, win
from yvsai.core.screen import x11
from yvsai.tools.permissions import DENIAL_MESSAGE
from yvsai.tools.screen import ScreenOpen


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


class NobodyHoldsTheKeyboard(acting._Faked):
    def test_the_top_window_is_given_it_and_the_keys_go_there(self):
        mode("yolo")
        out = self.act.run(act="type", text="abc")
        self.assertEqual(
            [c for c in self.d.calls if c[0] in ("focus", "type_text")],
            [("focus", 11), ("type_text", "abc")],
        )
        self.assertIn('typed 3 characters into window "rig"', out)

    def test_a_popup_is_never_given_it(self):
        mode("yolo")
        self.d.wins.append(
            x11.Window(12, "menu", 0, 0, 80, 120, 7, popup=True)
        )
        self.act.run(act="type", text="abc")
        self.assertIn(("focus", 11), self.d.calls)
        self.assertNotIn(("focus", 12), self.d.calls)

    def test_with_no_window_at_all_typing_is_refused(self):
        mode("yolo")
        self.d.wins.clear()
        out = self.act.run(act="type", text="abc")
        self.assertTrue(out.startswith("BLOCKED:"), out)
        self.assertIn("no window has the keyboard", out)
        self.assertEqual(self.d.changes(), [])

    def test_the_probe_reads_and_hands_nothing_over(self):
        mode("yolo")
        d = self.act.decide({"act": "type", "text": "abc"})
        self.assertFalse(d.refuse, d.refuse)
        self.assertEqual(self.d.changes(), [])
        route, asked = self.act.permit_probe({"act": "type", "text": "abc"})
        self.assertTrue(route)
        self.assertFalse(asked)
        self.assertEqual(self.d.changes(), [])

    def test_what_takes_it_is_judged_before_a_key_is_sent(self):
        """The field that takes the keyboard says so only once its window has
        it: it is read after the hand-over, and a password field stops for its
        card."""
        mode("yolo")
        self.hook.answer = "deny"
        real = self.d.focus

        def focus(xid):
            real(xid)
            self.t.now["e4"] = nd(
                4,
                role="password text",
                name="",
                states=("showing", "focused"),
            )

        self.d.focus = focus
        out = self.act.run(act="type", text="hunter2")
        self.assertEqual(out, DENIAL_MESSAGE)
        ((card, _),) = self.hook.asked
        self.assertIn("password", card)
        self.assertNotIn("hunter2", card)
        self.assertFalse([c for c in self.d.calls if c[0] == "type_text"])

    def test_a_window_that_will_not_take_it_is_not_typed_into(self):
        mode("yolo")

        def focus(xid):
            raise ValueError(f"window {xid} could not be given the keyboard")

        self.d.focus = focus
        out = self.act.run(act="type", text="abc")
        self.assertTrue(out.startswith("BLOCKED:"), out)
        self.assertFalse([c for c in self.d.calls if c[0] == "type_text"])

    def test_a_window_that_holds_it_keeps_it(self):
        mode("yolo")
        self.d.wins.append(win(15, "later", pid=9))
        self.d.focus_xid = 11
        out = self.act.run(act="type", text="abc")
        self.assertNotIn(("focus", 15), self.d.calls)
        self.assertIn('into window "rig"', out)


class ADialogIsWaiting(acting._Faked):
    """One program, two windows: "rig" holds the keyboard and "Confirm" is
    modal over it, its default button "Send"."""

    def setUp(self):
        super().setUp()
        self.d.wins.append(win(15, "Confirm", w=254, h=122, pid=7))
        self.d.focus_xid = 11
        self.t.now["e20"] = nd(
            20,
            name="Send",
            window="Question",
            frame=(254, 122),
            states=("showing", "is default"),
        )
        self.asked: list[int] = []

        def modals(pid):
            self.asked.append(pid)
            return [("Question", (254, 122))]

        self.t.modals = modals

    def test_return_is_judged_in_the_dialog_that_takes_it(self):
        mode("yolo")
        self.hook.answer = "deny"
        out = self.act.run(act="key", key="Return")
        self.assertEqual(out, DENIAL_MESSAGE)
        ((card, _),) = self.hook.asked
        self.assertIn("sends something", card)
        self.assertIn("Question", card)
        self.assertFalse([c for c in self.d.calls if c[0] == "key"])

    def test_approved_it_is_pressed_in_the_dialog(self):
        """The read after the card finds the dialog as the decision did, by
        process and size: by its title alone it found nothing, and every
        approved key was refused as "changed"."""
        mode("yolo")
        out = self.act.run(act="key", key="Return")
        self.assertEqual(len(self.hook.asked), 1)
        self.assertIn(("key", "Return"), self.d.calls)
        self.assertIn('pressed Return into window "Confirm"', out)

    def test_the_dialog_is_handed_the_keyboard_and_named(self):
        mode("yolo")
        out = self.act.run(act="type", text="abc")
        self.assertIn(("focus", 15), self.d.calls)
        self.assertIn('typed 3 characters into window "Confirm"', out)

    def test_the_probe_judges_the_dialog_and_moves_nothing(self):
        mode("yolo")
        d = self.act.decide({"act": "key", "key": "Return"})
        self.assertEqual(d.group, "send")
        self.assertEqual(self.d.changes(), [])

    def test_keys_aimed_at_an_element_behind_it_are_refused(self):
        mode("yolo")
        out = self.act.run(act="type", element="e3", text="abc")
        self.assertTrue(out.startswith("BLOCKED:"), out)
        self.assertIn('"Question"', out)
        self.assertEqual(self.d.changes(), [])

    def test_keys_aimed_at_an_element_of_the_dialog_are_not(self):
        mode("yolo")
        self.t.now["e21"] = nd(
            21,
            role="text",
            name="",
            window="Question",
            frame=(254, 122),
            box=(10, 60, 100, 30),
        )
        acting.install(self, self.s, *self.t.now.values())
        d = self.act.decide({"act": "type", "element": "e21", "text": "a"})
        self.assertFalse(d.refuse, d.refuse)

    def test_a_dialog_with_the_keyboard_is_typed_into_as_ever(self):
        mode("yolo")
        self.d.focus_xid = 15
        out = self.act.run(act="type", text="abc")
        self.assertNotIn(("focus", 15), self.d.calls)
        self.assertIn('into window "Confirm"', out)

    def test_a_dialog_this_program_cannot_find_refuses_the_keys(self):
        mode("yolo")
        self.d.wins.pop()
        out = self.act.run(act="type", text="abc")
        self.assertTrue(out.startswith("BLOCKED:"), out)
        self.assertFalse([c for c in self.d.calls if c[0] == "type_text"])

    def test_a_program_that_does_not_answer_is_not_no_dialog(self):
        from yvsai.core.screen import tree

        mode("yolo")

        def modals(pid):
            raise tree.NoAnswer("silent")

        self.t.modals = modals
        out = self.act.run(act="type", text="abc")
        self.assertTrue(out.startswith("BLOCKED:"), out)
        self.assertFalse([c for c in self.d.calls if c[0] == "type_text"])

    def test_clicks_and_presses_ask_nothing_about_dialogs(self):
        mode("yolo")
        self.act.run(act="click", element="e2")
        self.act.run(act="set_text", element="e3", text="x")
        self.assertEqual(self.asked, [])


_FORM = r"""
import sys
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

GLib.set_prgname("form")

def say(msg):
    print(msg, flush=True)

win = Gtk.Window(title="Form")
win.set_default_size(320, 160)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
entry = Gtk.Entry()
entry.connect("changed", lambda e: say("field:" + e.get_text()))
box.pack_start(entry, False, False, 0)

def ask(*_a):
    d = Gtk.MessageDialog(transient_for=win, modal=True,
                          message_type=Gtk.MessageType.QUESTION,
                          text="Send it?")
    d.set_title("Confirm")
    d.add_button("Cancel", Gtk.ResponseType.CANCEL)
    d.add_button("Send", Gtk.ResponseType.OK)
    d.set_default_response(Gtk.ResponseType.OK)
    say("asking")
    r = d.run()
    d.destroy()
    say("answered:%d" % int(r))

b = Gtk.Button(label="Finish")
b.connect("clicked", ask)
box.pack_start(b, False, False, 0)
win.add(box)
win.connect("destroy", Gtk.main_quit)
win.show_all()
Gtk.main()
"""


class ARealWindowWithNoWindowManager(acting._Live):
    """GTK 3 on a fenced screen, which takes no keyboard for itself."""

    def setUp(self):
        super().setUp()
        if not acting._gtk3():
            self.skipTest("the system python has no GTK 3 through gi")
        self.start()
        self.w = acting.work_dir()
        (self.w / "form.py").write_text(_FORM)
        mode("yolo")

    def said(self, pid, word: str) -> bool:
        return bool(
            acting.screenrig.wait_for(lambda: word in self.log(pid), 10)
        )

    def spawn(self) -> int:
        pid = self.s.spawn(
            ["/usr/bin/python3", "-I", "form.py"], cwd=str(self.w)
        )
        self.found = self.looked("Form", 'push button "Finish"')
        return pid

    def test_a_window_nobody_clicked_can_be_typed_into(self):
        pid = self.spawn()
        self.assertIsNone(self.s.display.focused())
        out = self.act.run(act="type", text="abc")
        self.assertIn("typed 3 characters into", out)
        self.assertIn('window "Form"', out)
        self.assertTrue(self.said(pid, "field:abc"), self.log(pid))

    def test_a_window_screen_open_reports_has_the_keyboard(self):
        opener = ScreenOpen()
        opener.approval_hook = self.hook
        out = opener.run(command=f"/usr/bin/python3 -I {self.w / 'form.py'}")
        self.assertIn('window "Form" is up', out)
        f = self.s.display.focused()
        self.assertIsNotNone(f)
        self.assertEqual(f.title, "Form")

    def test_return_behind_a_waiting_dialog_is_judged_in_the_dialog(self):
        pid = self.spawn()
        self.act.run(act="press", element=self.found['push button "Finish"'])
        self.assertTrue(self.said(pid, "asking"), self.log(pid))
        self.assertTrue(
            self.look_until(lambda o: 'push button "Send"' in o, 10)
        )
        # The keyboard is where the press left it: on the window
        # behind.
        self.assertEqual(self.s.display.focused().title, "Form")
        self.hook.answer = "deny"
        out = self.act.run(act="key", key="Return")
        self.assertEqual(out, DENIAL_MESSAGE)
        ((card, _),) = self.hook.asked
        self.assertIn("sends something", card)
        self.assertNotIn("answered", self.log(pid))
        # The control: approved, the same key answers the dialog.
        self.hook.answer = "once"
        out = self.act.run(act="key", key="Return")
        self.assertIn("pressed Return", out)
        self.assertTrue(self.said(pid, "answered:-5"), self.log(pid))

    def test_typing_at_the_field_behind_a_waiting_dialog_is_refused(self):
        pid = self.spawn()
        field = next(k for k in self.found if k.startswith("text"))
        self.act.run(act="press", element=self.found['push button "Finish"'])
        self.assertTrue(self.said(pid, "asking"), self.log(pid))
        self.assertTrue(
            self.look_until(lambda o: 'push button "Send"' in o, 10)
        )
        ids = self.looked("Form", 'push button "Finish"')
        out = self.act.run(act="type", element=ids[field], text="abc")
        self.assertTrue(out.startswith("BLOCKED:"), out)
        self.assertIn("dialog", out)
        self.assertNotIn("field:abc", self.log(pid))


if __name__ == "__main__":
    unittest.main()
