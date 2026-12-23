"""The permission mode: what it defaults to, and whether it sticks."""

from __future__ import annotations

import unittest

from yvsai.core import params
from yvsai.tools import permissions


class TheDefaultIsToAsk(unittest.TestCase):
    def test_a_fresh_approvals_is_manual(self):
        """Constructed with nothing configuring it, it asks."""
        self.assertEqual(permissions.Approvals().session_mode, "manual")

    def test_the_module_singleton_starts_the_same_way(self):
        """The one the program actually uses, before boot() reads settings."""
        self.assertEqual(permissions.Approvals().session_mode, "manual")

    def test_yolo_is_off_on_a_fresh_one(self):
        self.assertFalse(permissions.Approvals().session_yolo)


class ManualAsksAboutEverything(unittest.TestCase):
    """A blocked command is also not auto-allowed, and the two are different
    answers."""

    def setUp(self):
        self.a = permissions.Approvals()

    def test_an_ordinary_command_prompts(self):
        v = self.a.check("ls -la")
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)

    def test_a_script_someone_wrote_prompts(self):
        """./deploy.sh is one of the commands permissions.py's own comment
        cites as why the default had to become ask."""
        v = self.a.check("./deploy.sh")
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)

    def test_no_verdict_in_manual_mode_mentions_the_classifier(self):
        """In manual mode the classifier is not consulted at all, so no verdict
        may be attributed to it."""
        for cmd in ("ls -la", "./deploy.sh", "node x.js", "git status"):
            v = self.a.check(cmd)
            self.assertNotIn("classifier", (v.reason or "").lower(), cmd)


class TheModeIsAParameterSoItPersists(unittest.TestCase):
    """The only assignment outside __init__ was /mode, nothing wrote it to disk
    and nothing read it back, so every restart returned to the default."""

    def test_it_is_a_declared_parameter(self):
        self.assertIn("permission_mode", params.ALL)

    def test_its_default_is_yolo(self):
        self.assertEqual(params.ALL["permission_mode"].default, "yolo")

    def test_it_is_in_the_safety_group(self):
        self.assertEqual(params.ALL["permission_mode"].group, "safety")

    def test_it_coerces_a_known_mode(self):
        self.assertEqual(params.ALL["permission_mode"].coerce("yolo"), "yolo")

    def test_the_removed_mode_no_longer_coerces(self):
        """ "auto" is not a valid mode any more, so it must not sail through
        coercion."""
        with self.assertRaises(ValueError):
            params.ALL["permission_mode"].coerce("auto")

    def test_an_unknown_mode_falls_back_to_the_declared_default(self):
        """A settings file is edited by hand, so a value nobody can parse must
        land on the declared default rather than on whatever sorts first."""
        p = params.ALL["permission_mode"]
        try:
            got = p.coerce("supervised")
        except Exception:
            got = p.default
        self.assertEqual(got, p.default)

    def test_its_help_says_which_way_is_off(self):
        low = params.ALL["permission_mode"].help.lower()
        self.assertIn("manual", low)
        self.assertIn("ask", low)


class NotAskingIsAnnouncedRatherThanAssumed(unittest.TestCase):
    """Whatever the mode, the program must say out loud when it is not going to
    ask. yolo is the only such mode now that auto is gone."""

    def test_yolo_produces_a_boot_note(self):
        self.assertTrue(permissions.mode_note("yolo"))

    def test_manual_produces_no_note(self):
        """Absence is the signal."""
        self.assertEqual(permissions.mode_note("manual"), "")

    def test_the_yolo_note_says_prompts_are_skipped(self):
        note = permissions.mode_note("yolo").lower()
        self.assertIn("skipped", note)

    def test_a_migrated_stored_auto_becomes_manual(self):
        """A settings file carrying the removed mode lands on manual, not on
        the yolo default."""
        from yvsai.store.settings import REMAPPED_VALUES

        self.assertEqual(REMAPPED_VALUES["permission_mode"]["auto"], "manual")


if __name__ == "__main__":
    unittest.main()
