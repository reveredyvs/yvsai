"""A plugin's `userConfig`, every type, and `/plugin config`'s dialog."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from tests.test_plugin_command import _Cmd


class TheValues(unittest.TestCase):
    def setUp(self):
        from yvsai.store.plugins import userconfig

        self.U = userconfig
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "f.txt").write_text("x")

    def test_a_string_is_itself_and_a_blank_one_is_unset(self):
        self.assertEqual(self.U.coerce({"type": "string"}, " eu "), "eu")
        self.assertEqual(self.U.coerce({"type": "string"}, ""), "")

    def test_a_required_one_refuses_blank(self):
        with self.assertRaises(ValueError):
            self.U.coerce({"type": "string", "required": True}, " ")

    def test_options_are_a_fixed_list(self):
        spec = {"type": "string", "options": ["neutral", "warm"]}
        self.assertEqual(self.U.coerce(spec, "warm"), "warm")
        with self.assertRaises(ValueError) as e:
            self.U.coerce(spec, "cold")
        self.assertIn("neutral", str(e.exception))

    def test_multiple_is_a_list(self):
        spec = {"type": "string", "multiple": True}
        self.assertEqual(self.U.coerce(spec, "a, b ,c"), ["a", "b", "c"])

    def test_a_number_holds_its_bounds(self):
        spec = {"type": "number", "min": 1, "max": 10}
        self.assertEqual(self.U.coerce(spec, "5"), "5")
        self.assertEqual(self.U.coerce(spec, "2.5"), "2.5")
        for bad in ("0", "11", "five", "nan", "inf"):
            with self.assertRaises(ValueError, msg=bad):
                self.U.coerce(spec, bad)

    def test_a_boolean_takes_the_usual_words(self):
        spec = {"type": "boolean"}
        for word in ("true", "on", "yes", "1"):
            self.assertEqual(self.U.coerce(spec, word), "true")
        for word in ("false", "off", "no", "0"):
            self.assertEqual(self.U.coerce(spec, word), "false")
        with self.assertRaises(ValueError):
            self.U.coerce(spec, "maybe")

    def test_a_directory_must_be_one_and_is_kept_absolute(self):
        spec = {"type": "directory"}
        self.assertEqual(self.U.coerce(spec, str(self.dir)), str(self.dir))
        with self.assertRaises(ValueError):
            self.U.coerce(spec, str(self.dir / "f.txt"))
        with self.assertRaises(ValueError):
            self.U.coerce(spec, str(self.dir / "nowhere"))

    def test_a_file_must_be_one(self):
        spec = {"type": "file"}
        got = self.U.coerce(spec, str(self.dir / "f.txt"))
        self.assertEqual(got, str(self.dir / "f.txt"))
        with self.assertRaises(ValueError):
            self.U.coerce(spec, str(self.dir))

    def test_a_control_character_is_refused(self):
        with self.assertRaises(ValueError):
            self.U.coerce({"type": "string"}, "a\x1b[31mb")


class TheDeclaration(unittest.TestCase):
    def read(self, cfg):
        from tests.pluginrig import build
        from yvsai.store.plugins import manifest

        root = build(
            Path(tempfile.mkdtemp()) / "p",
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "version": "1",
                    "userConfig": cfg,
                },
                "skills/a/SKILL.md": "---\nname: a\ndescription: d\n---\nb\n",
            },
        )
        return manifest.read_plugin(root, name_hint="p")

    def test_every_type_reads(self):
        cfg = {
            k: {"type": k, "title": k, "description": "d"}
            for k in ("string", "number", "boolean", "directory", "file")
        }
        plan = self.read(cfg)
        self.assertEqual(plan.problems, [])
        self.assertEqual(set(plan.user_config), set(cfg))

    def test_an_unknown_type_is_a_problem(self):
        self.assertTrue(self.read({"k": {"type": "colour"}}).problems)

    def test_options_must_be_short_plain_labels(self):
        self.assertTrue(
            self.read({"k": {"type": "string", "options": [1, 2]}}).problems
        )
        self.assertTrue(
            self.read(
                {"k": {"type": "string", "options": ["x" * 65]}}
            ).problems
        )

    def test_a_default_outside_its_options_is_a_problem(self):
        cfg = {"k": {"type": "string", "options": ["a"], "default": "b"}}
        self.assertTrue(self.read(cfg).problems)

    def test_no_type_is_a_string_as_before(self):
        plan = self.read({"k": {"title": "K"}})
        self.assertEqual(plan.problems, [])


CONFIGURED = {
    ".claude-plugin/plugin.json": {
        "name": "p",
        "version": "1.0.0",
        "userConfig": {
            "API_KEY": {"type": "string", "sensitive": True, "title": "Key"},
            "REGION": {
                "type": "string",
                "title": "Region",
                "options": ["eu", "us"],
                "default": "eu",
            },
            "DEBUG": {"type": "boolean", "title": "Debug"},
            "LIMIT": {"type": "number", "min": 1, "max": 9, "title": "Limit"},
            "TAGS": {"type": "string", "multiple": True, "title": "Tags"},
            "WORK": {"type": "directory", "title": "Work folder"},
        },
    },
    "skills/a/SKILL.md": "---\nname: a\ndescription: d\n---\nb\n",
}


class TheCommand(_Cmd):
    def setUp(self):
        super().setUp()
        src = self.plugin(dict(CONFIGURED))
        app = self.app(answers=[(["fenced"], "")] + [([], "")] * 6)
        self.typed(app, f"/plugin install {src}")
        self.inst = self.store.load()["local/p"]

    def test_one_value_is_set_checked_and_kept(self):
        out = self.typed(self.app(), "/plugin config p LIMIT 4")
        self.assertIn("LIMIT", out)
        self.assertEqual(self.install.config_of(self.inst)["LIMIT"], "4")

    def test_a_value_its_type_refuses_keeps_nothing_and_says_why(self):
        out = self.typed(self.app(), "/plugin config p LIMIT 40")
        self.assertIn("9", out)
        self.assertNotIn("LIMIT", self.install.config_of(self.inst))

    def test_a_list_is_kept_and_read_back(self):
        self.typed(self.app(), "/plugin config p TAGS a, b")
        self.assertEqual(self.install.config_of(self.inst)["TAGS"], "a, b")

    def test_a_sensitive_one_is_asked_masked_never_taken_off_the_line(self):
        out = self.typed(self.app(), "/plugin config p API_KEY sk-on-the-line")
        self.assertNotIn(
            "sk-on-the-line", str(self.install.config_of(self.inst))
        )
        self.assertIn("hidden", out)
        self.typed(self.app(secrets=["sk-masked"]), "/plugin config p API_KEY")
        self.assertEqual(
            self.install.config_of(self.inst)["API_KEY"], "sk-masked"
        )

    def test_a_default_is_what_the_plugin_reads_until_one_is_set(self):
        from yvsai.store.plugins import fence

        plan = (
            self.store.plan_of(self.inst)
            if hasattr(self.store, "plan_of")
            else None
        )
        from yvsai.store.plugins import manifest

        plan = plan or manifest.read_plugin(self.inst.path, name_hint="p")
        self.assertEqual(
            fence.substitute("${user_config.REGION}", self.inst, plan), "eu"
        )

    def test_a_key_it_does_not_declare_is_refused(self):
        out = self.typed(self.app(), "/plugin config p NOPE 1")
        self.assertIn("NOPE", out)
        self.assertNotIn("NOPE", self.install.config_of(self.inst))


class TheDialog(_Cmd):
    """Bare `/plugin config <name>` opens a dialog where a screen has one: a
    row a key, each with its type's control; every change is the line a user
    would type."""

    def setUp(self):
        super().setUp()
        src = self.plugin(dict(CONFIGURED))
        app = self.app(answers=[(["fenced"], "")] + [([], "")] * 6)
        self.typed(app, f"/plugin install {src}")

    def spec(self):
        from yvsai.commands import plugin as P

        inst = self.store.load()["local/p"]
        return P._config_spec(self.app(), inst)

    def rows(self):
        return {r.key: r for _, rows in self.spec().tabs for r in rows}

    def test_each_type_has_its_control(self):
        from yvsai.ui import dialog as D

        rows = self.rows()
        self.assertEqual(rows["DEBUG"].kind, D.TOGGLE)
        self.assertEqual(rows["REGION"].kind, D.CHOICE)
        self.assertEqual(list(rows["REGION"].values), ["eu", "us"])
        self.assertEqual(rows["LIMIT"].kind, D.NUMBER)
        self.assertEqual(rows["TAGS"].kind, D.TEXT)
        self.assertEqual(rows["WORK"].kind, D.TEXT)
        self.assertEqual(rows["API_KEY"].kind, D.ACTION)

    def test_a_change_is_the_line_a_person_would_type(self):
        rows = self.rows()
        self.assertEqual(rows["LIMIT"].line(3), "/plugin config p LIMIT 3")
        self.assertEqual(
            rows["DEBUG"].line(True), "/plugin config p DEBUG true"
        )
        # Never the secret: the row runs the command that asks for it.
        self.assertEqual(
            rows["API_KEY"].line(None), "/plugin config p API_KEY"
        )

    def test_a_write_in_is_checked_by_its_type(self):
        rows = self.rows()
        with self.assertRaises(ValueError):
            rows["LIMIT"].check("40")
        with self.assertRaises(ValueError):
            rows["WORK"].check(os.devnull + "/nowhere")

    def test_the_default_is_marked_and_a_secret_is_never_shown(self):
        rows = self.rows()
        self.assertEqual(rows["REGION"].default, "eu")
        self.typed(self.app(secrets=["sk-zz"]), "/plugin config p API_KEY")
        shown = self.rows()["API_KEY"].shown(self.rows()["API_KEY"].value())
        self.assertNotIn("sk-zz", shown)
        self.assertIn("set", shown)

    def test_bare_opens_the_dialog_where_there_is_one(self):
        opened = []
        app = self.app()
        app.screen.dialog = type(
            "D", (), {"open": lambda s, spec: opened.append(spec)}
        )()
        self.typed(app, "/plugin config p")
        self.assertEqual(len(opened), 1)
        self.assertEqual(self.questions, [])
