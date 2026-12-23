"""/new starts a conversation, and should look like it."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class Fresh(unittest.TestCase):
    def _app(self):
        from yvsai.ui.screen import Transcript

        class Stub:
            history = ["a", "b"]
            transcript = Transcript()
            screen = None
            settings = {}
            model = None
            _session_id = 41
            _ctx_warned = True
            _last_prompt_tokens = 999
            _last_tool = "bash"
            t = None

        s = Stub()
        s.transcript.write("previous conversation\n")
        return s

    def _run(self, app):
        from yvsai.commands.session import reset_for_new

        reset_for_new(app)

    def test_the_history_goes(self):
        app = self._app()
        self._run(app)
        self.assertEqual(app.history, [])

    def test_the_screen_goes(self):
        """ "new conversation" printed above the old one is a claim the terminal
        contradicts."""
        app = self._app()
        self._run(app)
        self.assertEqual(app.transcript.lines, [])

    def test_a_new_database_session_is_started(self):
        app = self._app()
        self._run(app)
        self.assertIsNone(app._session_id)

    def test_the_context_warning_is_armed_again(self):
        app = self._app()
        self._run(app)
        self.assertFalse(app._ctx_warned)

    def test_the_measured_size_is_forgotten(self):
        app = self._app()
        self._run(app)
        self.assertEqual(app._last_prompt_tokens, 0)

    def test_the_last_tool_is_forgotten(self):
        """There is no call to be about any more."""
        app = self._app()
        self._run(app)
        self.assertEqual(app._last_tool, "")


if __name__ == "__main__":
    unittest.main()


class ItLooksLikeAFreshStart(unittest.TestCase):
    """ "/new" should leave the terminal in the state opening the program does."""

    def _app(self):
        from yvsai.ui.screen import Transcript

        class Stub:
            history = []
            transcript = Transcript()
            screen = None
            settings = {}
            model = None
            _session_id = 7
            _ctx_warned = False
            _last_prompt_tokens = 0
            _last_tool = ""
            t = None
            painted = 0

            def paint_banner(self):
                self.painted += 1

        return Stub()

    def test_it_paints_the_banner(self):
        import yvsai.commands.session as sess

        app = self._app()
        for fn in ("info", "ok"):
            orig = getattr(sess.render, fn)
            setattr(sess.render, fn, lambda *a, **k: None)
            self.addCleanup(setattr, sess.render, fn, orig)
        sess.cmd_new(app)
        self.assertEqual(app.painted, 1)

    def test_the_save_confirmation_outlives_the_clear(self):
        import yvsai.commands.session as sess

        app = self._app()
        app.history = ["a"]
        order = []
        orig_autosave = sess.store.autosave
        sess.store.autosave = lambda *a, **k: "conv-1"
        self.addCleanup(setattr, sess.store, "autosave", orig_autosave)
        orig_title = sess.store.title_of
        sess.store.title_of = lambda *a, **k: ""
        self.addCleanup(setattr, sess.store, "title_of", orig_title)
        app.paint_banner = lambda: order.append("banner")
        orig_ok = sess.render.ok
        sess.render.ok = lambda msg, t=None: order.append(f"ok:{msg}")
        self.addCleanup(setattr, sess.render, "ok", orig_ok)
        sess.cmd_new(app)
        self.assertEqual(order, ["banner", "ok:saved as conv-1"])
