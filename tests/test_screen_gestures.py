"""Clicks that are not one left click, a drag, and a press's state."""

from __future__ import annotations

import dataclasses
import unittest
from unittest import mock

from tests import replhooks
from tests import screenrig
from tests.test_screen_act import (
    _Faked,
    _Live,
    _gtk3,
    mode,
    nd,
    win,
    work_dir,
)
from yvsai.core.screen import tree
from yvsai.tools import screen as screen_tool
from yvsai.tools.permissions import approvals
from yvsai.tools.screen import ScreenAct


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


# e2 is "Cancel", box (0, 40, 100, 30) in the one window at the origin of the
# stand-in screen: its centre.
CANCEL = (50, 55)
SEND = (50, 15)


class ClicksWithAButtonAndACount(_Faked):
    def click(self, **kw):
        return self.act.run(act="click", **kw)

    def clicks(self):
        return [c for c in self.d.calls if c[0] == "click"]

    def test_the_schema_names_both(self):
        props = ScreenAct().schema()["function"]["parameters"]["properties"]
        self.assertEqual(props["button"]["enum"], ["left", "right", "middle"])
        self.assertTrue(props["button"]["description"].strip())
        self.assertTrue(props["count"]["description"].strip())

    def test_the_control_a_plain_click_is_what_it_was(self):
        mode("yolo")
        out = self.click(element="e2")
        self.assertEqual(self.clicks(), [("click", *CANCEL)])
        self.assertTrue(out.startswith("clicked "), out)

    def test_a_right_click_on_an_element_presses_button_three(self):
        mode("yolo")
        out = self.click(element="e2", button="right")
        self.assertEqual(self.clicks(), [("click", *CANCEL, 3, 1)])
        self.assertTrue(out.startswith("right-clicked "), out)

    def test_a_middle_click_presses_button_two(self):
        mode("yolo")
        out = self.click(element="e2", button="middle")
        self.assertEqual(self.clicks(), [("click", *CANCEL, 2, 1)])
        self.assertTrue(out.startswith("middle-clicked "), out)

    def test_a_double_click_presses_twice(self):
        mode("yolo")
        out = self.click(element="e2", count=2)
        self.assertEqual(self.clicks(), [("click", *CANCEL, 1, 2)])
        self.assertTrue(out.startswith("double-clicked "), out)

    def test_at_a_point_too(self):
        mode("yolo")
        out = self.click(x=200, y=150, button="right")
        self.assertEqual(self.clicks(), [("click", 200, 150, 3, 1)])
        self.assertTrue(out.startswith("right-clicked at (200, 150)"), out)

    def test_the_row_says_which(self):
        mode("yolo")
        args = {"act": "click", "element": "e2", "button": "right"}
        view = self.act.view(args, self.act.run(**args))
        self.assertEqual(view["summary"], "right-clicked", view)
        self.assertTrue(self.act.row(args).startswith("right-click "))

    def test_a_button_nobody_has_is_refused_before_anything_is_read(self):
        for bad in ("side", "3", 3, "", ["right"]):
            with self.subTest(bad=bad):
                out = self.click(element="e2", button=bad)
                self.assertTrue(out.startswith("error: button is "), out)
        self.assertEqual(self.d.calls, [])
        self.assertEqual(self.t.walks, [])

    def test_a_count_that_is_not_one_or_two_is_refused(self):
        for bad in (0, 3, -1, "2", 1.5, True):
            with self.subTest(bad=bad):
                out = self.click(element="e2", count=bad)
                self.assertTrue(out.startswith("error: count is "), out)
        self.assertEqual(self.d.calls, [])

    def test_they_belong_to_click_and_to_nothing_else(self):
        for args in (
            {"act": "scroll", "element": "e2", "amount": 1, "button": "right"},
            {"act": "press", "element": "e2", "count": 2},
            {"act": "type", "element": "e3", "text": "x", "button": "middle"},
        ):
            with self.subTest(args=args):
                out = self.act.run(**args)
                self.assertTrue(out.startswith("error: "), out)
                self.assertIn("only for click", out)
        self.assertEqual(self.d.calls, [])

    def test_a_right_click_on_send_asks_like_any_click_on_it(self):
        """Yolo and a stored grant do not reach a Send button, whichever button
        goes down on it."""
        mode("yolo")
        self.hook.answer = "deny"
        out = self.click(element="e1", button="right")
        self.assertEqual(len(self.hook.asked), 1)
        self.assertEqual(self.clicks(), [])
        self.assertNotIn("clicked", out)

    def test_typing_into_an_element_still_aims_with_one_left_click(self):
        mode("yolo")
        self.act.run(act="type", element="e3", text="hi")
        self.assertEqual([c for c in self.clicks() if len(c) > 3], [])


class WhatAClickDoesIsJudged(_Faked):
    """Two clicks do what one left click never did, and the block list judged
    all three as one."""

    def row(self, name: str):
        """A table's cell beside the buttons, in the last look as e6."""
        n = nd(6, role="table cell", name=name, box=(150, 0, 100, 30))
        self.t.now["e6"] = n
        screen_tool._remember(self.d, {**screen_tool._last_look[1], "e6": n})
        return n

    def group(self, **args):
        return self.act.decide({"act": "click", **args}).group

    def test_a_middle_click_on_a_password_field_is_a_secret(self):
        mode("yolo")
        self.assertEqual(self.group(element="e4", button="middle"), "secret")

    def test_and_at_a_point_that_is_on_one(self):
        mode("yolo")
        self.assertEqual(self.group(x=50, y=135, button="middle"), "secret")

    def test_its_card_says_what_is_pasted_and_never_a_length(self):
        mode("yolo")
        d = self.act.decide(
            {"act": "click", "element": "e4", "button": "middle"}
        )
        self.assertIn("pasted by the middle click", d.what)
        self.assertNotIn("0 characters", d.what)

    def test_nothing_is_pasted_until_the_card_is_answered(self):
        mode("yolo")
        self.hook.answer = "deny"
        self.act.run(act="click", element="e4", button="middle")
        self.assertEqual(len(self.hook.asked), 1)
        self.assertEqual([c for c in self.d.calls if c[0] == "click"], [])

    def test_the_control_a_left_or_right_click_there_asks_nobody(self):
        mode("yolo")
        self.assertEqual(self.group(element="e4"), "")
        self.assertEqual(self.group(element="e4", button="right"), "")

    def test_the_control_a_middle_click_on_a_plain_field_asks_nobody(self):
        mode("yolo")
        self.assertEqual(self.group(element="e3", button="middle"), "")

    def test_a_double_click_on_a_row_that_says_send_asks(self):
        mode("yolo")
        self.row("Send report")
        self.assertEqual(self.group(element="e6", count=2), "send")

    def test_and_at_a_point_that_is_on_it(self):
        mode("yolo")
        self.row("Send report")
        self.assertEqual(self.group(x=200, y=15, count=2), "send")

    def test_the_control_one_click_on_that_row_only_selects_it(self):
        mode("yolo")
        self.row("Send report")
        self.assertEqual(self.group(element="e6"), "")
        self.assertEqual(self.group(element="e6", button="right"), "")

    def test_the_control_a_double_click_on_a_plain_row_asks_nobody(self):
        mode("yolo")
        self.row("notes.txt")
        self.assertEqual(self.group(element="e6", count=2), "")

    def test_a_middle_double_click_is_judged_as_both(self):
        mode("yolo")
        self.row("Send report")
        self.assertEqual(
            self.group(element="e6", button="middle", count=2), "send"
        )
        self.assertEqual(
            self.group(element="e4", button="middle", count=2), "secret"
        )

    def test_a_second_click_on_the_same_spot_is_the_double_click_it_makes(
        self,
    ):
        mode("yolo")
        self.row("Send report")
        self.act.run(act="click", element="e6")
        self.assertEqual(self.hook.asked, [])
        self.assertEqual(self.group(element="e6"), "send")
        self.assertEqual(self.group(x=200, y=15), "send")

    def test_the_control_a_second_click_somewhere_else_is_one_click(self):
        mode("yolo")
        self.row("Send report")
        self.act.run(act="click", element="e2")
        self.assertEqual(self.group(element="e6"), "")

    def test_the_control_and_so_is_one_that_comes_later(self):
        mode("yolo")
        self.row("Send report")
        self.act.run(act="click", element="e6")
        clock = screen_tool.time.monotonic() + screen_tool._DOUBLE_S + 0.1
        with mock.patch.object(screen_tool.time, "monotonic", lambda: clock):
            self.assertEqual(self.group(element="e6"), "")

    def test_the_control_a_right_click_starts_no_double_click(self):
        mode("yolo")
        self.row("Send report")
        self.act.run(act="click", element="e6", button="right")
        self.assertEqual(self.group(element="e6"), "")

    def keys(self, el="e6"):
        return self.act.decide({"act": "key", "element": el, "key": "Down"})

    def test_the_click_that_aims_a_key_counts_as_the_first(self):
        mode("yolo")
        self.row("Send report")
        self.act.run(act="key", element="e6", key="Down")
        self.assertIn(("click", 200, 15), self.d.calls)
        self.assertEqual(self.group(element="e6"), "send")

    def test_keys_aimed_at_a_spot_just_clicked_complete_the_double_click(
        self,
    ):
        mode("yolo")
        self.row("Send report")
        self.act.run(act="click", element="e6")
        self.assertEqual(self.keys().group, "send")

    def test_and_typing_aimed_there_does(self):
        mode("yolo")
        self.row("Send report")
        self.act.run(act="click", element="e6")
        d = self.act.decide({"act": "type", "element": "e6", "text": "x"})
        self.assertEqual(d.group, "send")

    def test_the_control_keys_aimed_at_a_spot_nobody_clicked_ask_nobody(self):
        mode("yolo")
        self.row("Send report")
        self.assertEqual(self.keys().group, "")
        self.act.run(act="click", element="e2")
        self.assertEqual(self.keys().group, "")

    def test_the_ordinary_card_says_which_click_it_is(self):
        mode("manual")
        self.act.run(act="click", element="e2", button="right")
        body, head = self.hook.asked[0]
        self.assertIn("Act: right-click on the private screen", body)
        self.assertEqual(head, "screen right-click Cancel · rig")

    def test_the_control_a_plain_clicks_card_reads_as_it_did(self):
        mode("manual")
        self.act.run(act="click", element="e2")
        body, head = self.hook.asked[0]
        self.assertIn("Act: click on the private screen", body)
        self.assertEqual(head, "screen click Cancel · rig")


# e3 is the plain text field, box (0, 80, 100, 30): its centre.
FIELD = (50, 95)


class ADrag(_Faked):
    """Press at one end, move with the button held, let go at the other."""

    def drag(self, **kw):
        return self.act.run(act="drag", **kw)

    def drags(self):
        return [c for c in self.d.calls if c[0].startswith("drag")]

    def test_the_schema_names_the_act_and_where_it_lets_go(self):
        props = ScreenAct().schema()["function"]["parameters"]["properties"]
        self.assertIn("drag", props["act"]["enum"])
        for name in ("to_element", "to_x", "to_y"):
            with self.subTest(name):
                self.assertTrue(props[name]["description"].strip())

    def test_from_an_element_to_a_point(self):
        mode("yolo")
        out = self.drag(element="e2", to_x=250, to_y=180)
        self.assertEqual(self.drags(), [("drag", *CANCEL, 250, 180)])
        self.assertTrue(
            out.startswith('dragged push button "Cancel" to (250, 180)'), out
        )

    def test_from_a_point_to_an_element(self):
        mode("yolo")
        out = self.drag(x=250, y=180, to_element="e3")
        self.assertEqual(self.drags(), [("drag", 250, 180, *FIELD)])
        self.assertTrue(out.startswith("dragged (250, 180) to text"), out)

    def test_the_row_says_drag(self):
        mode("yolo")
        args = {"act": "drag", "element": "e2", "to_x": 250, "to_y": 180}
        view = self.act.view(args, self.act.run(**args))
        # What and where are the row's; the result says it happened.
        self.assertEqual(view["summary"], "dragged", view)
        self.assertTrue(
            self.act.row(args).startswith("drag Cancel to (250, 180)"),
            self.act.row(args),
        )

    def test_it_needs_one_place_to_let_go(self):
        for more in (
            {},
            {"to_x": 10},
            {"to_y": 10},
            {"to_x": 1.5, "to_y": 2},
            {"to_element": "e3", "to_x": 10, "to_y": 10},
            {"to_element": 3},
        ):
            with self.subTest(more=more):
                out = self.drag(element="e2", **more)
                self.assertTrue(out.startswith("error: drag "), out)
        self.assertEqual(self.d.calls, [])
        self.assertEqual(self.t.walks, [])

    def test_and_one_place_to_pick_up(self):
        out = self.drag(to_x=10, to_y=10)
        self.assertTrue(out.startswith("error: drag needs element"), out)

    def test_a_drop_off_the_screen_is_refused_with_nothing_sent(self):
        mode("yolo")
        out = self.drag(element="e2", to_x=5000, to_y=10)
        self.assertTrue(out.startswith("BLOCKED: (5000, 10) is off"), out)
        self.assertEqual(self.d.changes(), [])

    def test_the_place_to_let_go_belongs_to_drag_alone(self):
        for args in (
            {"act": "click", "element": "e2", "to_x": 1, "to_y": 1},
            {
                "act": "scroll",
                "element": "e2",
                "amount": 1,
                "to_element": "e3",
            },
            {"act": "press", "element": "e2", "to_element": "e3"},
        ):
            with self.subTest(args=args):
                out = self.act.run(**args)
                self.assertTrue(out.startswith("error: "), out)
                self.assertIn("only for drag", out)
        self.assertEqual(self.d.calls, [])

    def test_dropping_on_send_asks_under_yolo(self):
        mode("yolo")
        self.hook.answer = "deny"
        out = self.drag(element="e2", to_element="e1")
        self.assertEqual(len(self.hook.asked), 1)
        self.assertIn("sends something", self.hook.asked[0][0])
        self.assertEqual(self.drags(), [])
        self.assertNotIn("dragged", out)

    def test_and_so_does_a_point_that_is_on_it(self):
        mode("yolo")
        self.hook.answer = "deny"
        self.drag(element="e2", to_x=SEND[0], to_y=SEND[1])
        self.assertEqual(len(self.hook.asked), 1)
        self.assertEqual(self.drags(), [])

    def test_picking_up_on_send_asks_too(self):
        mode("yolo")
        self.hook.answer = "deny"
        self.drag(element="e1", to_x=250, to_y=180)
        self.assertEqual(len(self.hook.asked), 1)
        self.assertEqual(self.drags(), [])

    def test_the_control_a_drag_between_plain_things_asks_nobody_in_yolo(self):
        mode("yolo")
        self.drag(element="e2", to_element="e3")
        self.assertEqual(self.hook.asked, [])
        self.assertEqual(len(self.drags()), 1)

    def test_in_manual_the_card_names_both_ends(self):
        mode("manual")
        self.drag(element="e2", to_element="e3")
        body, head = self.hook.asked[0]
        self.assertIn("Act: drag on the private screen", body)
        self.assertIn('Element: push button "Cancel"', body)
        self.assertIn("Let go on: text", body)
        self.assertEqual(head, "screen drag Cancel · rig")
        self.assertEqual(len(self.drags()), 1)

    def test_a_place_to_let_go_that_changed_since_the_look_is_refused(self):
        mode("yolo")
        self.t.now["e3"] = nd(
            3, role="text", name="other", box=(0, 80, 100, 30)
        )
        out = self.drag(element="e2", to_element="e3")
        self.assertTrue(out.startswith("BLOCKED: e3 changed since"), out)
        self.assertEqual(self.d.changes(), [])

    def test_a_window_that_comes_under_the_drop_puts_it_back(self):
        mode("yolo")
        self.d.on_drag = lambda: self.d.wins.append(
            win(12, title="popup", x=200, y=150, w=100, h=60, pid=9)
        )
        out = self.drag(element="e2", to_x=250, to_y=180)
        self.assertEqual(self.drags(), [("drag-back", *CANCEL, 250, 180)])
        # Not BLOCKED: a press and a release have happened.
        self.assertTrue(out.startswith("error: picked up push button"), out)
        self.assertIn("put back", out)
        self.assertIn("nothing was dropped", out)

    def test_the_drags_own_picture_under_the_pointer_is_not_another_window(
        self,
    ):
        mode("yolo")
        self.d.on_drag = lambda: self.d.wins.append(
            win(12, title="rig", x=250, y=180, w=32, h=32, pid=7)
        )
        out = self.drag(element="e2", to_x=250, to_y=180)
        self.assertEqual(self.drags(), [("drag", *CANCEL, 250, 180)])
        self.assertTrue(out.endswith('in window "rig"'), out)

    def test_the_control_a_window_that_was_there_before_is_not_its_picture(
        self,
    ):
        mode("yolo")
        self.d.wins.insert(
            0, win(12, title="rig", x=200, y=150, w=100, h=60, pid=7)
        )

        def raised():
            w = self.d.wins.pop(0)
            self.d.wins.append(w)

        self.d.on_drag = raised
        self.drag(element="e2", to_x=250, to_y=180)
        self.assertEqual(self.drags(), [("drag-back", *CANCEL, 250, 180)])

    def test_a_window_already_over_the_far_end_stops_it_before_the_press(
        self,
    ):
        """Raising the window a drag starts in can cover where it ends: read
        after the aim, and refused with no button down."""
        mode("yolo")
        self.d.wins.insert(
            0, win(12, title="other", x=400, y=0, w=200, h=200, pid=9)
        )
        far = nd(
            7,
            role="label",
            name="Bin",
            app="other",
            pid=9,
            window="other",
            box=(10, 10, 50, 20),
            frame=(200, 200),
        )
        self.t.now["e7"] = far
        screen_tool._remember(self.d, {**screen_tool._last_look[1], "e7": far})
        # A third window lands on the far end between the judgement and
        # the act.
        real = self.d.raise_window

        def raising(xid):
            real(xid)
            self.d.wins.append(
                win(13, title="late", x=400, y=0, w=200, h=200, pid=5)
            )

        self.d.raise_window = raising
        out = self.drag(element="e2", to_element="e7")
        self.assertTrue(out.startswith("BLOCKED: another window is over e7"))
        self.assertEqual(self.drags(), [])

    def test_dropping_onto_a_password_field_is_a_write_into_it(self):
        """Dragged text dropped on a field goes into it, as a paste does."""
        mode("yolo")
        self.hook.answer = "deny"
        self.drag(element="e2", to_element="e4")
        self.assertEqual(len(self.hook.asked), 1)
        body = self.hook.asked[0][0]
        self.assertIn("whatever the drag carries", body)
        self.assertNotIn("0 characters", body)
        self.assertIn('Drag: from push button "Cancel" to password text', body)
        self.assertEqual(self.drags(), [])

    def test_dropping_on_a_cell_that_says_send_asks_whatever_its_role(self):
        mode("yolo")
        self.hook.answer = "deny"
        cell = nd(
            6, role="table cell", name="Send to all", box=(150, 0, 100, 30)
        )
        self.t.now["e6"] = cell
        screen_tool._remember(
            self.d, {**screen_tool._last_look[1], "e6": cell}
        )
        self.drag(element="e2", to_element="e6")
        self.assertEqual(len(self.hook.asked), 1)
        self.assertEqual(self.drags(), [])

    def test_a_press_on_a_spot_just_clicked_is_the_double_click_it_makes(
        self,
    ):
        mode("yolo")
        cell = nd(
            6, role="table cell", name="Send report", box=(150, 0, 100, 30)
        )
        self.t.now["e6"] = cell
        screen_tool._remember(
            self.d, {**screen_tool._last_look[1], "e6": cell}
        )
        self.act.run(act="click", element="e6")
        d = self.act.decide(
            {"act": "drag", "element": "e6", "to_x": 250, "to_y": 180}
        )
        self.assertEqual(d.group, "send")

    def test_and_a_drag_is_remembered_as_a_press_where_it_began(self):
        mode("yolo")
        cell = nd(
            6, role="table cell", name="Send report", box=(150, 0, 100, 30)
        )
        self.t.now["e6"] = cell
        screen_tool._remember(
            self.d, {**screen_tool._last_look[1], "e6": cell}
        )
        self.drag(element="e6", to_x=250, to_y=180)
        self.assertEqual(len(self.drags()), 1)
        d = self.act.decide({"act": "click", "element": "e6"})
        self.assertEqual(d.group, "send")


class ADragAndAStoredYes(_Faked):
    """An "always" is for one application."""

    def setUp(self):
        super().setUp()
        self.d.wins.insert(
            0, win(12, title="other", x=400, y=0, w=200, h=200, pid=9)
        )
        self.far = nd(
            7,
            role="label",
            name="Bin",
            app="other",
            pid=9,
            window="other",
            box=(10, 10, 50, 20),
            frame=(200, 200),
        )
        self.t.now["e7"] = self.far
        screen_tool._remember(
            self.d, {**screen_tool._last_look[1], "e7": self.far}
        )

    def test_inside_the_application_the_stored_yes_covers_it(self):
        mode("manual")
        self.hook.answer = "always"
        self.act.run(act="press", element="e2")
        self.act.run(act="drag", element="e2", to_element="e3")
        self.assertEqual(len(self.hook.asked), 1)
        self.assertEqual(len([c for c in self.d.calls if c[0] == "drag"]), 1)

    def test_letting_go_in_another_application_asks_all_the_same(self):
        mode("manual")
        self.hook.answer = "always"
        self.act.run(act="press", element="e2")
        self.act.run(act="drag", element="e2", to_element="e7")
        self.assertEqual(len(self.hook.asked), 2)
        self.assertIn("In application: other", self.hook.asked[1][0])

    def test_and_its_own_yes_is_not_kept(self):
        mode("manual")
        self.hook.answer = "always"
        self.act.run(act="drag", element="e2", to_element="e7")
        self.act.run(act="drag", element="e2", to_element="e7")
        self.assertEqual(len(self.hook.asked), 2)
        self.assertEqual(approvals._tool_permanent, set())

    def test_the_control_yolo_asks_nobody_for_it(self):
        mode("yolo")
        self.act.run(act="drag", element="e2", to_element="e7")
        self.assertEqual(self.hook.asked, [])


class APressSaysWhatItLeft(_Faked):
    """`pressed check box "Remember me"` is true of a box that is now ticked
    and of one that is now cleared, and the model's next move differs: it
    looked again to find out, every time."""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(screen_tool, "_STATE_WAIT", 0.05)
        p.start()
        self.addCleanup(p.stop)

    def box(self, role="check box", on=False, word="checked", flips=True):
        states = ("showing", word) if on else ("showing",)
        n = nd(6, role=role, name="Remember me", states=states)
        self.t.now["e6"] = n
        screen_tool._remember(self.d, {**screen_tool._last_look[1], "e6": n})
        # The stand-in's own press, however often a test calls this.
        real = type(self.t).press.__get__(self.t)

        def press(node):
            if flips:
                was = self.t.now["e6"]
                new = set(was.states) ^ {word}
                self.t.now["e6"] = dataclasses.replace(
                    was, states=frozenset(new)
                )
            return real(node)

        self.t.press = press

    def press(self):
        mode("yolo")
        return self.act.run(act="press", element="e6")

    def test_a_box_that_was_clear_is_now_checked(self):
        self.box()
        out = self.press()
        self.assertTrue(out.startswith('pressed check box "Remember me"'), out)
        self.assertTrue(out.endswith(" — now checked"), out)

    def test_a_box_that_was_checked_is_now_not(self):
        self.box(on=True)
        self.assertTrue(self.press().endswith(" — now not checked"))

    def test_a_radio_button_and_a_menus_check_item_say_it_too(self):
        for role in ("radio button", "check menu item", "radio menu item"):
            with self.subTest(role):
                self.box(role=role)
                self.assertTrue(self.press().endswith(" — now checked"))

    def test_a_toggle_is_on_or_off(self):
        self.box(role="toggle button", word="pressed")
        self.assertTrue(self.press().endswith(" — now on"))
        self.box(role="toggle button", on=True, word="checked")
        self.assertTrue(self.press().endswith(" — now off"))

    def test_a_state_that_did_not_move_is_said_as_that(self):
        self.box(flips=False)
        out = self.press()
        self.assertIn("pressed check box", out)
        self.assertTrue(
            out.endswith(
                " — it still reads not checked, so the press may not "
                "have taken; look before pressing again"
            ),
            out,
        )

    def test_an_element_gone_after_the_press_says_nothing_more(self):
        """A menu's check item closes with its menu."""
        self.box(role="check menu item")
        real = self.t.press

        def press(node):
            out = real(node)
            self.t.now["e6"] = None
            return out

        self.t.press = press
        out = self.press()
        self.assertTrue(out.startswith("pressed check menu item"), out)
        self.assertNotIn(" — ", out.split(")")[-1])

    def test_one_that_does_not_answer_says_nothing_more(self):
        self.box()
        real = self.t.press

        def press(node):
            out = real(node)
            self.t.now["e6"] = tree.NoAnswer("slow")
            return out

        self.t.press = press
        out = self.press()
        self.assertTrue(out.startswith("pressed check box"), out)
        self.assertNotIn("now", out)

    def test_the_control_a_plain_button_reads_as_it_did(self):
        mode("yolo")
        self.assertEqual(
            self.act.run(act="press", element="e2"),
            'pressed push button "Cancel" in window "rig" (rig)',
        )

    def test_a_press_that_failed_says_nothing_about_a_state(self):
        self.box(flips=False)
        self.t.press_answer = False
        out = self.press()
        self.assertTrue(out.startswith("error: press did nothing"), out)


_CHECKS = r"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

GLib.set_prgname("checks")
win = Gtk.Window(title="checks")
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
win.add(box)
box.add(Gtk.CheckButton(label="Remember me"))
box.add(Gtk.ToggleButton(label="Bold"))
a = Gtk.RadioButton.new_with_label_from_widget(None, "Small")
b = Gtk.RadioButton.new_with_label_from_widget(a, "Large")
box.add(a)
box.add(b)
win.connect("destroy", Gtk.main_quit)
win.show_all()
print("ready", flush=True)
Gtk.main()
"""


class LiveStates(_Live):
    def test_real_boxes_say_what_a_press_left_them(self):
        if not _gtk3():
            self.skipTest("the system python has no GTK 3 through gi")
        s = self.start()
        mode("yolo")
        w = work_dir()
        (w / "checks_gtk3.py").write_text(_CHECKS)
        s.spawn(["/usr/bin/python3", "-I", "checks_gtk3.py"], cwd=str(w))
        ids = self.looked("checks", 'radio button "Large"')
        box = ids['check box "Remember me"']
        out = self.act.run(act="press", element=box)
        self.assertTrue(out.endswith(" — now checked"), out)
        out = self.act.run(act="press", element=box)
        self.assertTrue(out.endswith(" — now not checked"), out)
        out = self.act.run(act="press", element=ids['toggle button "Bold"'])
        self.assertTrue(out.endswith(" — now on"), out)
        out = self.act.run(act="press", element=ids['radio button "Large"'])
        self.assertTrue(out.endswith(" — now checked"), out)
        out = self.act.run(act="press", element=ids['radio button "Large"'])
        self.assertIn("it still reads checked", out)


_EVENTS = r"""
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

GLib.set_prgname("events")

def say(msg):
    print(msg, flush=True)

KINDS = {
    Gdk.EventType.BUTTON_PRESS: "press",
    Gdk.EventType._2BUTTON_PRESS: "double",
    Gdk.EventType._3BUTTON_PRESS: "triple",
}
win = Gtk.Window(title="events")
win.set_default_size(400, 300)
area = Gtk.DrawingArea()
area.add_events(
    Gdk.EventMask.BUTTON_PRESS_MASK
    | Gdk.EventMask.BUTTON_RELEASE_MASK
    | Gdk.EventMask.BUTTON_MOTION_MASK
)
area.connect(
    "button-press-event",
    lambda w, e: say(f"{KINDS.get(e.type, 'other')} {e.button} at {int(e.x)},{int(e.y)}"),
)
area.connect(
    "button-release-event",
    lambda w, e: say(f"release {e.button} at {int(e.x)},{int(e.y)}"),
)
area.connect(
    "motion-notify-event",
    lambda w, e: say(f"held-motion at {int(e.x)},{int(e.y)}"),
)
win.add(area)
win.connect("destroy", Gtk.main_quit)
win.show_all()
say("ready")
Gtk.main()
"""


class _Events(_Live):
    """A real window that prints every button and held-motion event it is sent,
    at the origin of a real private screen."""

    def events(self) -> int:
        if not _gtk3():
            self.skipTest("the system python has no GTK 3 through gi")
        w = work_dir()
        (w / "events_gtk3.py").write_text(_EVENTS)
        pid = self.s.spawn(
            ["/usr/bin/python3", "-I", "events_gtk3.py"], cwd=str(w)
        )
        self.assertTrue(
            screenrig.wait_for(
                lambda: screenrig.by_title(self.s.display, "events"), 15
            )
        )
        self.assertTrue(
            screenrig.wait_for(lambda: "ready" in self.log(pid), 5)
        )
        return pid

    def said(self, pid, line: str) -> bool:
        return bool(
            screenrig.wait_for(lambda: line in self.log(pid).splitlines(), 5)
        )


class LiveClicks(_Events):
    def test_a_right_click_arrives_as_button_three(self):
        self.start()
        mode("yolo")
        pid = self.events()
        out = self.act.run(act="click", x=120, y=90, button="right")
        self.assertTrue(out.startswith("right-clicked at (120, 90)"), out)
        self.assertTrue(self.said(pid, "press 3 at 120,90"), self.log(pid))
        self.assertTrue(self.said(pid, "release 3 at 120,90"), self.log(pid))

    def test_a_double_click_arrives_as_one(self):
        self.start()
        mode("yolo")
        pid = self.events()
        out = self.act.run(act="click", x=200, y=150, count=2)
        self.assertTrue(out.startswith("double-clicked at (200, 150)"), out)
        self.assertTrue(self.said(pid, "double 1 at 200,150"), self.log(pid))

    def test_the_control_a_plain_click_is_one_left_press(self):
        self.start()
        mode("yolo")
        pid = self.events()
        self.act.run(act="click", x=60, y=40)
        self.assertTrue(self.said(pid, "release 1 at 60,40"), self.log(pid))
        self.assertNotIn("double", self.log(pid))
        self.assertNotIn("press 3", self.log(pid))


class LiveDrag(_Events):
    """A real drag on a real private screen, read off the window that received
    it."""

    def test_it_presses_moves_held_and_lets_go_at_the_end(self):
        self.start()
        mode("yolo")
        pid = self.events()
        out = self.act.run(act="drag", x=60, y=40, to_x=260, to_y=200)
        self.assertTrue(out.startswith("dragged (60, 40) to (260, 200)"), out)
        self.assertTrue(self.said(pid, "press 1 at 60,40"), self.log(pid))
        self.assertTrue(self.said(pid, "release 1 at 260,200"), self.log(pid))
        moves = [
            ln for ln in self.log(pid).splitlines() if ln.startswith("held-")
        ]
        # A path and not one jump: a toolkit starts a drag only past a
        # threshold round the press.
        self.assertGreaterEqual(len(moves), 3, moves)
        self.assertEqual(moves[-1], "held-motion at 260,200")

    def test_a_no_at_the_end_lets_go_where_it_was_picked_up(self):
        s = self.start()
        mode("yolo")
        pid = self.events()
        self.assertFalse(s.display.drag(60, 40, 260, 200, lambda: False))
        self.assertTrue(self.said(pid, "release 1 at 60,40"), self.log(pid))
        self.assertNotIn("release 1 at 260,200", self.log(pid))

    def test_the_button_is_let_go_when_the_last_word_raises(self):
        s = self.start()
        mode("yolo")
        pid = self.events()

        def boom():
            raise RuntimeError("no")

        with self.assertRaises(RuntimeError):
            s.display.drag(60, 40, 260, 200, boom)
        self.assertTrue(self.said(pid, "release 1 at 60,40"), self.log(pid))
        # And the next click is a whole click of its own.
        self.act.run(act="click", x=100, y=100)
        self.assertTrue(self.said(pid, "press 1 at 100,100"), self.log(pid))
        self.assertTrue(self.said(pid, "release 1 at 100,100"), self.log(pid))


_DND = r"""
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

GLib.set_prgname("dnd")

def say(msg):
    print(msg, flush=True)

win = Gtk.Window(title="dnd")
win.set_default_size(400, 300)
box = Gtk.Fixed()
win.add(box)
src = Gtk.Button(label="Carry")
src.set_size_request(120, 40)
box.put(src, 20, 20)
dst = Gtk.Button(label="Shelf")
dst.set_size_request(160, 80)
box.put(dst, 200, 180)
src.drag_source_set(Gdk.ModifierType.BUTTON1_MASK, [], Gdk.DragAction.COPY)
src.drag_source_add_text_targets()
src.connect(
    "drag-data-get", lambda w, c, data, info, t: data.set_text("cargo", -1)
)
src.connect("clicked", lambda *_: say("clicked Carry"))
dst.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
dst.drag_dest_add_text_targets()
dst.connect(
    "drag-data-received",
    lambda w, c, x, y, data, info, t: say(f"dropped {data.get_text()}"),
)
win.connect("destroy", Gtk.main_quit)
win.show_all()
say("ready")
Gtk.main()
"""


class LiveDrop(_Live):
    """The whole point of a path with pauses: a real toolkit's drag and drop,
    between a real source and a real target, on a real private screen."""

    def dnd(self) -> int:
        if not _gtk3():
            self.skipTest("the system python has no GTK 3 through gi")
        w = work_dir()
        (w / "dnd_gtk3.py").write_text(_DND)
        pid = self.s.spawn(
            ["/usr/bin/python3", "-I", "dnd_gtk3.py"], cwd=str(w)
        )
        self.assertTrue(
            screenrig.wait_for(
                lambda: screenrig.by_title(self.s.display, "dnd"), 15
            )
        )
        self.assertTrue(
            screenrig.wait_for(lambda: "ready" in self.log(pid), 5)
        )
        return pid

    def test_what_is_dragged_from_one_element_arrives_at_the_other(self):
        self.start()
        mode("yolo")
        pid = self.dnd()
        ids = self.looked("dnd", 'push button "Shelf"')
        out = self.act.run(
            act="drag",
            element=ids['push button "Carry"'],
            to_element=ids['push button "Shelf"'],
        )
        self.assertTrue(out.startswith('dragged push button "Carry" to'), out)
        self.assertTrue(
            screenrig.wait_for(
                lambda: "dropped cargo" in self.log(pid).splitlines(), 5
            ),
            self.log(pid),
        )
        self.assertNotIn("clicked Carry", self.log(pid))


if __name__ == "__main__":
    unittest.main()
