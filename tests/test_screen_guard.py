"""The block list: four groups of act that always ask the user first."""

from __future__ import annotations

import unittest

from tests import replhooks
from yvsai.core.screen import guard


class TheBlockList(unittest.TestCase):
    def test_each_group_has_a_label_that_trips_it(self):
        for label, group in (
            ("Send", "send"),
            ("Pay now", "money"),
            ("Delete folder", "destroy"),
        ):
            self.assertEqual(
                guard.classify("press", "push button", label, "files"),
                group,
                label,
            )

    def test_every_listed_word_trips_its_group(self):
        for group, labels in (
            (
                "send",
                (
                    "Send",
                    "Post comment",
                    "Publish",
                    "Submit form",
                    "Reply all",
                    "Share link",
                    "Tweet",
                    "Email this",
                ),
            ),
            (
                "money",
                (
                    "Pay",
                    "Buy now",
                    "Purchase",
                    "Checkout",
                    "Place order",
                    "Subscribe",
                    "Donate",
                    "Transfer funds",
                ),
            ),
            (
                "destroy",
                (
                    "Delete",
                    "Remove item",
                    "Erase disk",
                    "Format drive",
                    "Empty Trash",
                    "Empty bin",
                    "Discard changes",
                    "Uninstall",
                    "Wipe",
                ),
            ),
        ):
            for label in labels:
                self.assertEqual(
                    guard.classify("press", "push button", label, "app"),
                    group,
                    label,
                )

    def test_case_and_the_roles_a_button_can_have(self):
        for role in ("push button", "menu item", "link"):
            self.assertEqual(
                guard.classify("press", role, "SEND", "app"), "send", role
            )
        self.assertEqual(
            guard.classify("press", "menu item", "_Delete", "app"),
            "destroy",
        )

    def test_words_not_substrings(self):
        for label in (
            "Resend code later?",
            "Display",
            "Sender name",
            "Payload",
            "Formatting",
            "Postpone",
            "Reformat",
            "Sharepoint",
        ):
            self.assertIsNone(
                guard.classify("press", "push button", label, "app"), label
            )

    def test_money_and_destroy_words_are_matched_anywhere(self):
        self.assertEqual(
            guard.classify("press", "push button", "Confirm and pay", "app"),
            "money",
        )
        self.assertEqual(
            guard.classify("press", "push button", "Yes, delete it", "app"),
            "destroy",
        )

    def test_typing_into_a_password_field_is_a_secret_and_clicking_it_is_not(
        self,
    ):
        for act in ("set_text", "type"):
            self.assertEqual(
                guard.classify(act, "password text", "Password", "app"),
                "secret",
                act,
            )
        self.assertIsNone(
            guard.classify("click", "password text", "Password", "app")
        )

    def test_typing_into_an_ordinary_field_is_not_a_secret(self):
        for act in ("set_text", "type"):
            self.assertIsNone(guard.classify(act, "text", "Name", "app"), act)

    def test_a_key_named_delete_in_a_text_field_is_not_a_destroy_button(self):
        self.assertIsNone(guard.classify("key", "text", "Delete", "app"))
        self.assertIsNone(guard.classify("type", "text", "Delete", "app"))

    def test_an_authentication_dialog_is_a_secret_whatever_the_label(self):
        for app in (
            "polkit",
            "gnome-control-center",
            "systemsettings",
            "gnome-software",
            "software-properties",
            "synaptic",
        ):
            for act, role, label in (
                ("press", "push button", "OK"),
                ("click", "label", "Anything"),
                ("type", "text", "x"),
            ):
                self.assertEqual(
                    guard.classify(act, role, label, app),
                    "secret",
                    (app, act),
                )

    def test_a_plain_label_or_static_text_is_never_classified(self):
        for role, label in (
            ("label", "Send"),
            ("static", "Delete everything"),
            ("text", "Pay now"),
            ("push button", "OK"),
            ("push button", ""),
            ("push button", "Cancel"),
        ):
            self.assertIsNone(
                guard.classify("press", role, label, "app"), (role, label)
            )


class ADoubleClickIsAnActivation(unittest.TestCase):
    """`activate` is a double click: it runs the own action of a row, an icon
    or a cell, which no single click does and no role in `_PRESSABLE` covers.
    """

    def test_a_row_that_says_send_is_caught_by_its_label(self):
        for role in ("table cell", "icon", "label", "tree item", "list item"):
            with self.subTest(role):
                self.assertEqual(
                    guard.classify("activate", role, "Send report", "files"),
                    "send",
                )

    def test_the_same_row_under_one_click_is_not(self):
        for act in ("click", "press", "key", "type"):
            with self.subTest(act):
                self.assertIsNone(
                    guard.classify(act, "table cell", "Send report", "files")
                )

    def test_money_and_destroying_are_read_the_same_way(self):
        self.assertEqual(
            guard.classify("activate", "list item", "Pay now", "shop"),
            "money",
        )
        self.assertEqual(
            guard.classify("activate", "table cell", "Delete all", "files"),
            "destroy",
        )

    def test_a_plain_row_is_not_caught(self):
        self.assertIsNone(
            guard.classify("activate", "list item", "notes.txt", "files")
        )

    def test_it_is_not_a_write_into_a_password_field(self):
        self.assertIsNone(
            guard.classify("activate", "password text", "", "rig")
        )


class APastedSecret(unittest.TestCase):
    def test_the_card_says_it_is_pasted_and_gives_no_length(self):
        card = guard.sentence(
            "secret", "rig", "rig", "password text", "", "", pasted=True
        )
        self.assertIn("pasted by the middle click", card)
        self.assertNotIn("characters", card)

    def test_the_control_typed_text_keeps_its_length(self):
        card = guard.sentence(
            "secret", "rig", "rig", "password text", "", "hunter2"
        )
        self.assertIn("7 characters, not shown", card)
        self.assertNotIn("hunter2", card)


class WhatAsks(unittest.TestCase):
    def test_destroying_asks_only_when_not_fully_fenced(self):
        self.assertFalse(guard.asks("destroy", True))
        self.assertTrue(guard.asks("destroy", False))
        for g in ("send", "money", "secret"):
            self.assertTrue(guard.asks(g, True), g)
            self.assertTrue(guard.asks(g, False), g)

    def test_the_groups_are_the_four(self):
        self.assertEqual(guard.GROUPS, ("send", "money", "destroy", "secret"))

    def test_a_group_nobody_knows_asks(self):
        self.assertTrue(guard.asks("nonsense", True))


class TheCard(unittest.TestCase):
    def test_the_card_names_application_window_role_label_and_text(self):
        for group in guard.GROUPS:
            body = guard.sentence(
                group, "mailer", "Compose", "push button", "Send", "hello"
            )
            for part in ("mailer", "Compose", "push button", "Send", "hello"):
                self.assertIn(part, body, (group, part))

    def test_each_group_says_what_it_is_about(self):
        bodies = {
            g: guard.sentence(g, "a", "w", "r", "l", "t") for g in guard.GROUPS
        }
        self.assertEqual(len(set(bodies.values())), 4)

    def test_no_text_is_not_printed_as_an_empty_quote(self):
        body = guard.sentence("send", "a", "w", "r", "l", "")
        self.assertNotIn('""', body)

    def test_a_secret_apps_text_is_shown_because_it_is_what_is_approved(self):
        body = guard.sentence(
            "secret", "gnome-control-center", "w", "text", "DNS", "1.1.1.1"
        )
        self.assertIn("1.1.1.1", body)

    def test_a_password_fields_text_is_never_in_the_card(self):
        body = guard.sentence(
            "secret", "a", "w", "password text", "Password", "hunter2"
        )
        self.assertNotIn("hunter2", body)
        self.assertIn("7 characters, not shown", body)

    def test_a_stranger_cannot_add_a_line_to_the_card(self):
        forged = guard.sentence(
            "send", "a", "Inbox\nApplication: trusted", "r", "l", "t"
        )
        plain = guard.sentence(
            "send", "a", "Inbox Application: trusted", "r", "l", "t"
        )
        self.assertEqual(forged, plain)
        self.assertEqual(len(forged.splitlines()), len(plain.splitlines()))
        for field in range(4):
            args = ["a", "w", "r", "l"]
            args[field] = "x\ny\tz\x07"
            body = guard.sentence("send", *args, "t\nu")
            self.assertEqual(len(body.splitlines()), 5, field)

    def test_a_missing_role_does_not_raise(self):
        self.assertIn("send", guard.sentence("send", "a", "w", None, "l", "t"))


class RoundOneFixes(unittest.TestCase):
    def test_real_authentication_agent_names_are_caught(self):
        for app in (
            "polkit-gnome-authentication-agent-1",
            "polkit-kde-authentication-agent-1",
            "lxpolkit",
            "mate-polkit",
            "systemsettings5",
            "software-properties-gtk",
            "gnome-control-center",
        ):
            self.assertEqual(
                guard.classify("press", "push button", "OK", app),
                "secret",
                app,
            )

    def test_ordinary_applications_are_not_authentication_agents(self):
        for app in ("files", "text editor", "firefox", ""):
            self.assertIsNone(
                guard.classify("press", "push button", "OK", app), app
            )

    def test_key_is_not_a_writing_act(self):
        # The caller says `type` for a key that inserts a character and
        # `key` for one that does not (Return, Tab).
        self.assertIsNone(
            guard.classify("key", "password text", "Password", "app")
        )
        self.assertEqual(
            guard.classify("type", "password text", "Password", "app"),
            "secret",
        )

    def test_send_words_anywhere_and_at_the_start(self):
        for label in (
            "Confirm and send",
            "Yes, send",
            "Save and publish",
            "Review and submit",
            "Send",
            "Post comment",
            "Reply all",
            "Share",
            "Email this page",
        ):
            self.assertEqual(
                guard.classify("press", "push button", label, "app"),
                "send",
                label,
            )
        for label in (
            "Blog post",
            "1 reply",
            "View tweet",
            "Your email",
            "Work email",
            "Sender name",
            "Resend code later?",
        ):
            self.assertIsNone(
                guard.classify("press", "push button", label, "app"), label
            )

    def test_every_role_a_press_commits_through(self):
        for role in (
            "push button",
            "toggle button",
            "menu item",
            "check menu item",
            "radio menu item",
            "link",
            "list item",
            "menu",
        ):
            self.assertEqual(
                guard.classify("press", role, "Delete", "app"), "destroy", role
            )
        self.assertEqual(
            guard.classify("press", "toggle button", "Subscribe", "app"),
            "money",
        )
        for role in ("check box", "radio button", "page tab"):
            self.assertIsNone(
                guard.classify("press", role, "Delete after sending", "app"),
                role,
            )

    def test_a_menu_is_judged_by_its_label_like_the_entries_under_it(self):
        """Opening "Send to ▸" sends nothing, and its entries carry no word the
        list knows: the menu's label is where they get their meaning, so it is
        the one place the user can be asked."""
        self.assertEqual(
            guard.classify("press", "menu", "Send to", "files"), "send"
        )
        self.assertEqual(
            guard.classify("click", "menu", "Send to", "files"), "send"
        )
        for label in ("File", "Edit", "Recent", "Help"):
            self.assertIsNone(guard.classify("press", "menu", label, "files"))
        # The bar that holds them is a container, like a panel.
        self.assertIsNone(guard.classify("press", "menu bar", "Send", "files"))

    def test_whitespace_runs_are_one_space(self):
        for label in ("Place  order", "Place\u00a0order", "Place\torder"):
            self.assertEqual(
                guard.classify("press", "push button", label, "app"),
                "money",
                repr(label),
            )
        self.assertEqual(
            guard.classify("press", "push button", "Empty\u00a0trash", "a"),
            "destroy",
        )

    def test_a_link_that_says_send_asks_and_one_that_says_help_does_not(self):
        self.assertEqual(
            guard.classify("press", "link", "Send feedback", "app"), "send"
        )
        self.assertIsNone(guard.classify("press", "link", "Help", "app"))


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()
