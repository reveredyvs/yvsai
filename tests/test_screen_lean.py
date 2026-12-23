"""A look asks an element only for what its line could use."""

from __future__ import annotations

import unittest

from tests import test_screen_tree as stage
from yvsai.core.screen import tree

PANEL = tree._ROLES.index("panel")
HIDDEN = (0, 0)


class WhatALookAsks(stage._Stranger):
    def setUp(self):
        super().setUp()
        o = stage.good_tree("lean", "Win", "OK")
        o["/w"]["children"] = ["/w/b", "/w/p", "/w/h"]
        o["/w/p"] = stage.obj("push button", "", ["/w/p/in"], parent="/w")
        o["/w/p"]["role"] = PANEL
        o["/w/p/in"] = stage.obj(
            "push button", "Inside", [], (5, 50, 60, 20), "/w/p"
        )
        o["/w/h"] = stage.obj("push button", "Hidden", ["/w/h/k"], parent="/w")
        o["/w/h/k"] = stage.obj("label", "Under hidden", [], parent="/w/h")
        self.asked: list[tuple[str, str]] = []

        def wrong(path, member, msg):
            what = msg.body[1] if member == "Get" else member
            self.asked.append((path, what))
            if path == "/w/h" and member == "GetState":
                return ("au", (list(HIDDEN),))
            return None

        self.stage.app(o, wrong)
        self.t = self.stage.connect()

    def of(self, path: str) -> list[str]:
        return [what for p, what in self.asked if p == path]

    def test_a_panel_is_asked_its_role_state_and_children_only(self):
        self.t.look()
        self.assertEqual(
            sorted(self.of("/w/p")), ["GetChildren", "GetRole", "GetState"]
        )

    def test_a_hidden_element_is_not_asked_its_name_or_its_box(self):
        self.t.look()
        self.assertEqual(
            sorted(self.of("/w/h")), ["GetChildren", "GetRole", "GetState"]
        )

    def test_what_can_be_listed_is_asked_everything(self):
        """The control: nothing a line shows is skipped."""
        self.t.look()
        for path in ("/w/b", "/w/p/in"):
            with self.subTest(path):
                self.assertEqual(
                    sorted(self.of(path)),
                    [
                        "GetChildren",
                        "GetExtents",
                        "GetRole",
                        "GetState",
                        "Name",
                    ],
                )

    def test_the_listing_is_what_it_was(self):
        snap = self.t.look()
        got = [(n.role, n.name, n.box) for n in snap.nodes.values()]
        self.assertEqual(
            got,
            [
                ("frame", "Win", (0, 0, 300, 200)),
                ("push button", "OK", (10, 10, 80, 30)),
                ("push button", "Inside", (5, 50, 60, 20)),
                ("label", "Under hidden", (0, 0, 10, 10)),
            ],
        )


def setUpModule():  # noqa: N802
    stage.setUpModule()


if __name__ == "__main__":
    unittest.main()
