"""The nav model and the page renderers."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _snap(**over):
    base = {
        "model": "some-model",
        "context_pct": 42,
        "loop": None,
        "jobs": {"running": 0, "total": 0},
        "agents": {"count": 0},
        "mode": "message",
        "busy": False,
    }
    base.update(over)
    return base


class Nav(unittest.TestCase):
    def _u(self):
        from yvsai.core.telegram import ui as tgui

        return tgui

    def test_a_nav_label_maps_to_its_page(self):
        u = self._u()
        self.assertEqual(u.page_for("◉ Status"), "status")
        self.assertEqual(u.page_for("⟳ Loop"), "loop")

    def test_ordinary_text_is_not_navigation(self):
        u = self._u()
        self.assertIsNone(u.page_for("what's 2+2"))
        self.assertIsNone(u.page_for(""))

    def test_the_nav_keyboard_is_a_persistent_reply_keyboard(self):
        u = self._u()
        kb = u.nav_keyboard()
        self.assertTrue(kb.get("is_persistent"))
        labels = {b["text"] for row in kb["keyboard"] for b in row}
        self.assertIn("◉ Status", labels)
        self.assertIn("⏻ Bridge", labels)


class Pages(unittest.TestCase):
    def _u(self):
        from yvsai.core.telegram import ui as tgui

        return tgui

    def test_status_shows_the_live_state(self):
        u = self._u()
        text, _kb = u.render(
            "status",
            _snap(
                model="deepseek",
                context_pct=42,
                loop={"active": True, "goal": "fix the flake", "turn": 14},
                jobs={"running": 2, "total": 5},
            ),
        )
        self.assertIn("deepseek", text)
        self.assertIn("42", text)
        self.assertIn("14", text)  # loop turn
        self.assertIn("fix the flake", text)

    def test_status_escapes_a_hostile_goal(self):
        u = self._u()
        text, _ = u.render(
            "status", _snap(loop={"active": True, "goal": "<b>x", "turn": 1})
        )
        self.assertNotIn("<b>x", text)
        self.assertIn("&lt;b&gt;x", text)

    def test_loop_page_offers_stop_when_running(self):
        u = self._u()
        text, kb = u.render(
            "loop", _snap(loop={"active": True, "goal": "g", "turn": 3})
        )
        datas = [
            b["callback_data"] for row in kb["inline_keyboard"] for b in row
        ]
        self.assertTrue(any("stop" in d for d in datas))

    def test_an_unknown_page_says_so_without_crashing(self):
        u = self._u()
        text, _ = u.render("nowhere", _snap())
        self.assertTrue(text)  # a placeholder, not an exception

    def test_a_saved_page_says_it_is_the_saved_state(self):
        u = self._u()
        live_text, _ = u.render("status", _snap())
        saved_text, _ = u.render("status", _snap(), saved=True)
        self.assertNotIn("saved", live_text)
        self.assertIn("saved state", saved_text)


if __name__ == "__main__":
    unittest.main()


class MorePages(unittest.TestCase):
    def _u(self):
        from yvsai.core.telegram import ui as tgui

        return tgui

    def test_jobs_lists_and_marks_done(self):
        u = self._u()
        text, _ = u.render(
            "jobs",
            _snap(
                jobs_list=[
                    {"cmd": "make test", "done": True, "exit": 0},
                    {"cmd": "npm build", "done": False, "exit": None},
                ]
            ),
        )
        self.assertIn("make test", text)
        self.assertIn("exit 0", text)
        self.assertIn("npm build", text)

    def test_agents_lists_children(self):
        u = self._u()
        text, _ = u.render(
            "agents",
            _snap(agents_list=[{"goal": "sweep the tests", "state": "run"}]),
        )
        self.assertIn("sweep the tests", text)

    def test_model_offers_used_models_by_index(self):
        u = self._u()
        text, kb = u.render(
            "model",
            _snap(model="groq:a", used_models=["groq:a", "fw:b"]),
        )
        datas = [
            b["callback_data"] for row in kb["inline_keyboard"] for b in row
        ]
        key = u.models_key(["groq:a", "fw:b"])
        self.assertIn(f"act:model:0:{key}", datas)
        self.assertIn(f"act:model:1:{key}", datas)
        self.assertNotEqual(key, u.models_key(["fw:b", "groq:a"]))

    def test_mode_page_toggles_watch(self):
        u = self._u()
        _t, kb = u.render("mode", _snap(watch=False))
        datas = [
            b["callback_data"] for row in kb["inline_keyboard"] for b in row
        ]
        self.assertIn("act:watch:on", datas)
        text, kb = u.render("mode", _snap(watch=True))
        datas = [
            b["callback_data"] for row in kb["inline_keyboard"] for b in row
        ]
        self.assertIn("act:watch:off", datas)
        self.assertIn("watch", text)
        self.assertNotIn("coming", text.lower())  # no longer a stub

    def test_bridge_offers_turn_off(self):
        u = self._u()
        _text, kb = u.render("bridge", _snap())
        datas = [
            b["callback_data"] for row in kb["inline_keyboard"] for b in row
        ]
        self.assertIn("act:bridgeoff", datas)

    def test_no_conversations_open(self):
        u = self._u()
        text, kb = u.render("terminals", _snap())
        self.assertIsNone(kb)
        self.assertIn("none open", text)


class TerminalsLinks(unittest.TestCase):
    def _u(self):
        from yvsai.core.telegram import ui as tgui

        return tgui

    def _snap(self):
        return _snap(
            bot="yvsai_test_bot",
            conversations=[
                {
                    "uuid": "u-1",
                    "title": "fix the <parser>",
                    "folder": "/home/x/proj",
                    "running": True,
                    "thread": 101,
                },
                {
                    "uuid": "u-2",
                    "title": "",
                    "folder": "/home/x/other",
                    "running": False,
                    "thread": None,
                },
            ],
        )

    def test_a_conversation_with_a_topic_is_a_link(self):
        text, _kb = self._u().render("terminals", self._snap())
        self.assertIn('<a href="https://t.me/yvsai_test_bot/101">', text)
        self.assertIn("fix the &lt;parser&gt;", text)
        self.assertIn("running", text)

    def test_one_with_no_topic_is_a_button_that_makes_one(self):
        text, kb = self._u().render("terminals", self._snap())
        self.assertIn("other", text)
        self.assertIn("idle", text)
        datas = [
            b["callback_data"] for row in kb["inline_keyboard"] for b in row
        ]
        self.assertEqual(datas, ["t:open:u-2"])

    def test_focus_taps_are_gone(self):
        text, kb = self._u().render("terminals", self._snap())
        datas = [
            b["callback_data"] for row in kb["inline_keyboard"] for b in row
        ]
        self.assertFalse(any("focus" in d for d in datas))
