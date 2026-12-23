"""Your own themes, as files in `~/.yvsai/themes/`."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from yvsai import paths
from yvsai.ui import theme


class _Folder(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(theme.set_user, {})

    def write(self, name: str, body) -> Path:
        p = self.dir / f"{name}.json"
        p.write_text(body if isinstance(body, str) else json.dumps(body))
        return p


class AFileThatReads(_Folder):
    def test_a_partial_file_inherits_the_rest_from_its_base(self):
        self.write(
            "my-dusk",
            {"base": "moon", "light": "dusk", "colors": {"accent": "#A78AD5"}},
        )
        themes, problems = theme.load_user(self.dir)
        self.assertEqual(problems, [])
        th = themes["my-dusk"]
        base = theme.get("moon", "dusk")
        self.assertEqual(th.accent, "#A78AD5")
        self.assertEqual(th.text, base.text)
        self.assertEqual(th.ground, base.ground)
        self.assertEqual(th.icon, base.icon)
        self.assertEqual((th.name, th.light), ("my-dusk", "dusk"))

    def test_a_role_the_theme_does_not_draw_yet_is_still_its_to_set(self):
        # `glass` is status_bg's role: setting the role moves the
        # field.
        self.write("g", {"colors": {"glass": "#223344"}})
        themes, _ = theme.load_user(self.dir)
        self.assertEqual(themes["g"].status_bg, "#223344")

    def test_once_set_it_is_found_by_name_at_any_time(self):
        self.write("mine", {"base": "fool", "light": "day"})
        themes, _ = theme.load_user(self.dir)
        theme.set_user(themes)
        self.assertIs(theme.get("mine"), themes["mine"])
        self.assertIs(theme.get("mine", "night"), themes["mine"])
        self.assertIn("mine", theme.user_names())

    def test_the_folder_is_under_the_home(self):
        self.assertEqual(paths.themes_dir(), paths.home() / "themes")

    def test_no_folder_is_no_themes(self):
        self.assertEqual(theme.load_user(self.dir / "absent"), ({}, []))


class AFileThatCannotBeInForce(_Folder):
    def refused(self, name, body, why):
        self.write(name, body)
        themes, problems = theme.load_user(self.dir)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(f"{name}.json", problems[0])
        self.assertIn(why, problems[0])
        return themes, problems

    def test_a_colour_that_is_not_one(self):
        themes, _ = self.refused(
            "bad", {"base": "ledger", "colors": {"accent": "purple"}}, "accent"
        )
        self.assertEqual(themes["bad"].accent, theme.get("ledger").accent)

    def test_text_you_could_not_read(self):
        themes, _ = self.refused(
            "dim",
            {"colors": {"text": "#101010", "ground": "#101010"}},
            "text",
        )
        self.assertEqual(themes["dim"].text, theme.get("fool").text)

    def test_a_card_you_could_not_read(self):
        # The approval card is glass: the command, the warning and the
        # highlighted answer must read on it
        for role in ("text", "warn", "error", "primary"):
            with self.subTest(role=role):
                self.dir = Path(tempfile.mkdtemp())
                base = theme.roles_of("fool", "night")
                self.refused(
                    f"card-{role}",
                    {"colors": {role: base["glass"]}},
                    role,
                )

    def test_failed_in_the_colour_of_passed(self):
        themes, _ = self.refused(
            "same",
            {"colors": {"ok": "#7FD0A0", "error": "#7FD0A0"}},
            "ok and error are one colour",
        )
        self.assertEqual(themes["same"].error, theme.get("fool").error)

    def test_a_role_that_does_not_exist(self):
        self.refused("odd", {"colors": {"sparkle": "#FFFFFF"}}, "sparkle")

    def test_an_unknown_base(self):
        themes, _ = self.refused("nob", {"base": "neon"}, "neon")
        self.assertEqual(themes["nob"].accent, theme.get("fool").accent)

    def test_json_that_does_not_parse(self):
        themes, _ = self.refused("broken", "{ not json", "JSON")
        self.assertIn("broken", themes)

    def test_a_name_that_could_be_a_path(self):
        self.write("x", {"name": "../evil"})
        themes, problems = theme.load_user(self.dir)
        self.assertEqual(themes, {})
        self.assertEqual(len(problems), 1)

    def test_a_shipped_skin_is_not_replaced(self):
        self.write("fool", {"colors": {"accent": "#FF0000"}})
        themes, problems = theme.load_user(self.dir)
        self.assertNotIn("fool", themes)
        self.assertEqual(len(problems), 1)
        self.assertIn("fool", problems[0])


if __name__ == "__main__":
    unittest.main()
