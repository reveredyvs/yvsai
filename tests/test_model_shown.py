from __future__ import annotations

import unittest
from types import SimpleNamespace as NS
from unittest import mock

from yvsai.backend.providers import Provider


def _app():
    local = NS(name="Qwen3-8B-UD-Q4_K_M.gguf")
    remote = Provider(
        name="subscription",
        base_url="http://127.0.0.1:8327/v1",
        model="claude-sonnet-5-5",
        kind="subscription",
        info={"claude-sonnet-5-5": {"owner": "anthropic"}},
    )
    return NS(
        model=local,
        remote=remote,
        settings={},
        pages_mem=None,
        registry=None,
        mcp=None,
        skills=None,
    )


class TheHostedModelIsNamedFirst(unittest.TestCase):
    def test_the_rule_under_the_composer(self):
        from yvsai.ui import status

        self.assertIn("claude-sonnet-5-5", status.slate_label(_app()))
        self.assertNotIn("Qwen", status.slate_label(_app()))

    def test_the_box(self):
        from yvsai.ui import banner

        f = banner._facts(_app())
        self.assertEqual(f["model"], "claude-sonnet-5-5")
        self.assertNotEqual(f["via"], "local")

    def test_a_local_model_alone_is_still_named(self):
        from yvsai.ui import status

        app = _app()
        app.remote = None
        self.assertIn("Qwen3-8B", status.slate_label(app))


class TheBoxFollowsASwitch(unittest.TestCase):
    def app(self):
        from yvsai.ui import banner

        app = _app()
        app._banner_facts = banner._facts(app)
        app._banner_flow = object()
        return app

    def test_a_new_model_redraws_the_box(self):
        from yvsai.ui import banner

        app = self.app()
        app.remote = Provider(
            name="subscription",
            base_url="http://127.0.0.1:8327/v1",
            model="claude-opus-5-5",
            kind="subscription",
        )
        with mock.patch.object(banner, "repaint", return_value=True) as r:
            self.assertTrue(banner.model_moved(app))
        r.assert_called_once()
        self.assertEqual(app._banner_facts["model"], "claude-opus-5-5")

    def test_nothing_moved_draws_nothing(self):
        from yvsai.ui import banner

        app = self.app()
        with mock.patch.object(banner, "repaint") as r:
            self.assertFalse(banner.model_moved(app))
        r.assert_not_called()

    def test_no_box_painted_draws_nothing(self):
        from yvsai.ui import banner

        app = _app()
        with mock.patch.object(banner, "repaint") as r:
            self.assertFalse(banner.model_moved(app))
        r.assert_not_called()

    def test_every_command_asks_it(self):
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl._run_command)
        self.assertIn("banner.model_moved(self)", src)
        self.assertIn("invalidate()", src)


if __name__ == "__main__":
    unittest.main()
