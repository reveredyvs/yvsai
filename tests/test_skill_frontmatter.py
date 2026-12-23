from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


class _Skills(unittest.TestCase):
    def setUp(self):
        from yvsai.store import skills

        self.root = Path(tempfile.mkdtemp())
        (self.root / "review").mkdir()
        (self.root / "review" / "SKILL.md").write_text(
            "---\nname: review\ndescription: Review a pull request.\n"
            "argument-hint: [pr-number]\nmodel: opus\n---\nReview it.\n"
        )
        (self.root / "plain").mkdir()
        (self.root / "plain" / "SKILL.md").write_text(
            "---\nname: plain\ndescription: Nothing more.\n---\nDo it.\n"
        )
        self.index = skills.SkillIndex(self.root).refresh(force=True)
        patch = mock.patch.object(skills, "index", self.index)
        patch.start()
        self.addCleanup(patch.stop)


class TheHint(_Skills):
    def test_the_skill_reads_it(self):
        self.assertEqual(
            self.index.find("review").argument_hint, "[pr-number]"
        )
        self.assertEqual(self.index.find("plain").argument_hint, "")

    def test_the_list_shows_it_beside_the_name(self):
        from yvsai.ui import palette

        rows = {r.value: r for r in palette.rows_for(None, "/rev")}
        self.assertIn("review", rows)
        self.assertEqual(rows["review"].label, "/review [pr-number]")
        rows = {r.value: r for r in palette.rows_for(None, "/pla")}
        self.assertEqual(rows["plain"].label, "/plain")

    def test_typed_with_a_space_it_is_the_prompt(self):
        from yvsai.ui import palette

        (row,) = palette.rows_for(None, "/review ")
        self.assertEqual(row.prompt, "[pr-number]")
        self.assertEqual(palette.rows_for(None, "/plain "), [])

    def test_a_hint_holding_a_control_character_is_drawn_flat(self):
        (self.root / "review" / "SKILL.md").write_text(
            "---\nname: review\ndescription: d\n"
            "argument-hint: '[a]\x1b[31mred'\n---\nb\n"
        )
        self.index.refresh(force=True)
        self.assertNotIn("\x1b", self.index.find("review").argument_hint)


class TheModel(_Skills):
    def setUp(self):
        super().setUp()
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def session(self, models):
        from yvsai.backend import providers as prov
        from yvsai.core.client import Stats
        from yvsai.core.session import Session

        s = Session()
        s.settings = {**s.settings, "pages_memory": False, "embeddings": False}
        s.srv.state.running = True
        s._session_id = None
        s.embeddings = None
        s.remote = prov.Provider(
            name="sub",
            base_url="http://127.0.0.1:1/v1",
            model="claude-sonnet-5",
            models=list(models),
        )
        sent = self.sent = []

        class Client:
            def stream_chat(inner, messages, settings, **kw):
                if kw.get("kind") == "turn":
                    sent.append(settings.get("_model_id"))
                return "ok", Stats(), []

        s.client = Client()
        return s

    def test_a_typed_skill_turn_runs_on_its_models_newest(self):
        s = self.session(
            ["claude-sonnet-5", "claude-opus-5", "claude-opus-5-5"]
        )
        s._typed_skill_name = "review"
        s._send("/review 12")
        self.assertEqual(self.sent, ["claude-opus-5-5"])

    def test_the_next_turn_is_back_on_the_sessions_model(self):
        s = self.session(["claude-sonnet-5", "claude-opus-5-5"])
        s._typed_skill_name = "review"
        s._send("/review 12")
        s._send("thanks")
        self.assertEqual(self.sent, ["claude-opus-5-5", "claude-sonnet-5"])
        self.assertEqual(s.remote.model, "claude-sonnet-5")

    def test_a_family_the_provider_lacks_keeps_the_sessions_model(self):
        s = self.session(["claude-sonnet-5"])
        s._typed_skill_name = "review"
        s._send("/review 12")
        self.assertEqual(self.sent, ["claude-sonnet-5"])

    def test_loaded_by_the_model_it_keeps_the_sessions_model(self):
        """Only a turn the user started with `/name` moves."""
        s = self.session(["claude-sonnet-5", "claude-opus-5-5"])
        s._send("please review 12")
        self.assertEqual(self.sent, ["claude-sonnet-5"])
