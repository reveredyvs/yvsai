"""Project settings and soul layered over the home ones."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from yvsai import paths
from yvsai.store import settings as store
from yvsai.store import soul as soul_mod

from . import sandbox_home


class _Project(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        sandbox_home(self, self.home)
        self.home.mkdir(parents=True)
        self._psc = paths.current_scope()
        self.addCleanup(paths.set_current_scope, self._psc)
        paths.set_current_scope("github.com/you/repo")
        self.proj = paths.project_root_dir()
        self.proj.mkdir(parents=True, exist_ok=True)

    def write_home_settings(self, d):
        from yvsai.store import config_io

        config_io.save(self.home / "settings.json", d)

    def write_project_settings(self, d):
        from yvsai.store import config_io

        config_io.save(self.proj / "settings.json", d)


class SettingsMerge(_Project):
    def test_a_project_value_overrides_home(self):
        self.write_home_settings({"think": "off"})
        self.write_project_settings({"think": "high"})
        self.assertEqual(store.load_settings()["think"], "high")

    def test_a_home_value_survives_where_the_project_is_silent(self):
        self.write_home_settings({"max_tokens": 4096, "think": "off"})
        self.write_project_settings({"think": "high"})
        s = store.load_settings()
        self.assertEqual(s["max_tokens"], 4096)
        self.assertEqual(s["think"], "high")

    def test_with_no_project_settings_it_is_just_home(self):
        self.write_home_settings({"think": "medium"})
        self.assertEqual(store.load_settings()["think"], "medium")

    def test_the_project_value_is_still_coerced(self):
        """A project settings file is edited by hand too, so `"4096"` the
        string has to become the int, same as home."""
        self.write_project_settings({"max_tokens": "4096"})
        self.assertEqual(store.load_settings()["max_tokens"], 4096)

    def test_a_secret_bearing_key_cannot_be_set_from_a_project(self):
        """Whatever a project settings.json says, the paths that resolve a
        secret still point at home."""
        self.write_project_settings({"think": "high"})
        self.assertTrue(str(paths.keys_file()).startswith(str(self.home)))


class SoulMerge(_Project):
    def load(self):
        s = soul_mod.Soul()
        return s.refresh()

    def test_the_home_persona_is_the_base(self):
        (self.home / "soul.md").write_text("You are Iris, terse and dry.")
        self.assertIn("Iris", self.load())

    def test_a_project_soul_is_added_on_top(self):
        (self.home / "soul.md").write_text("You are Iris.")
        (self.proj / "soul.md").write_text("In this repo, prefer Rust.")
        got = self.load()
        self.assertIn("Iris", got)
        self.assertIn("Rust", got)

    def test_the_project_part_comes_after_the_global_one(self):
        (self.home / "soul.md").write_text("GLOBAL")
        (self.proj / "soul.md").write_text("LOCAL")
        got = self.load()
        self.assertLess(got.index("GLOBAL"), got.index("LOCAL"))

    def test_no_project_soul_is_just_the_home_one(self):
        (self.home / "soul.md").write_text("only global")
        self.assertEqual(self.load().strip(), "only global")

    def test_comments_are_stripped_from_the_project_soul_too(self):
        (self.home / "soul.md").write_text("global")
        (self.proj / "soul.md").write_text("<!-- a note -->\nlocal rule")
        got = self.load()
        self.assertNotIn("a note", got)
        self.assertIn("local rule", got)
