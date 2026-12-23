"""Where a plan's windows are drawn: the field under the composer, the warning
row on the rail, and when the store is read.
"""

from __future__ import annotations

import inspect
import unittest
from unittest import mock

from yvsai.core import planlimits


def fields(**kw):
    from yvsai.core.harness import status_fields

    args = dict(
        model="",
        ctx_label="32k",
        ctx_pct=10,
        temp_c=None,
        jobs=[],
        yolo=False,
        rag=False,
    )
    args.update(kw)
    return status_fields(**args)


def text(out):
    return "".join(t for _c, t in out)


class TheField(unittest.TestCase):
    def test_it_says_both_windows_in_numbers(self):
        out = fields(limits="5h 52% · wk 71%", limits_used=71.0)
        self.assertIn("5h 52% · wk 71%", text(out))

    def test_nothing_when_nothing_is_known(self):
        self.assertNotIn("5h", text(fields(limits="")))

    def test_its_colour_follows_the_fullest_window(self):
        def cls(used):
            out = fields(limits="5h 1%", limits_used=used)
            return next(c for c, t in out if t == "5h 1%")

        self.assertIn("class:status ", cls(40.0) + " ")
        self.assertIn("class:status.warn", cls(85.0))
        self.assertIn("class:status.bad", cls(96.0))

    def test_it_goes_just_after_the_workflow_count(self):
        full = fields(
            limits="5h 52% · wk 71%",
            limits_used=71.0,
            workflows=2,
            background="dreaming",
        )
        width = sum(len(t) for _c, t in full)
        # One field too wide: the workflows go first.
        got = text(
            fields(
                limits="5h 52% · wk 71%",
                limits_used=71.0,
                workflows=2,
                background="dreaming",
                budget=width - 1,
            )
        )
        self.assertNotIn("workflow", got)
        self.assertIn("5h 52%", got)
        # Two: the limits next, the dreamer still there.
        got = text(
            fields(
                limits="5h 52% · wk 71%",
                limits_used=71.0,
                workflows=2,
                background="dreaming",
                budget=width - 20,
            )
        )
        self.assertNotIn("5h 52%", got)
        self.assertIn("dreaming", got)
        # No separator is left with nothing beside it.
        self.assertNotIn("·    ·", got)


class TheToolbar(unittest.TestCase):
    def app(self, model="gpt-5.5", owner="openai"):
        from yvsai.core import cliproxy

        app = mock.MagicMock()
        app.remote = mock.MagicMock()
        app.remote.base_url = cliproxy.base_url()
        app.remote.model = model
        app.remote.info = {model: {"owner": owner}}
        app.effective_ctx.return_value = 32000
        app.settings = {"ctx": 32000}
        app.ctx_pct.return_value = 5
        app.todo.open_count.return_value = 0
        app._background_label = ""
        app._dream_elsewhere = ""
        app._peers_here = False
        app.screen.width.return_value = 200
        return app

    def drawn(self, app, plans):
        from yvsai.ui import status

        store = planlimits.Limits()
        store._plans = {str(i): p for i, p in enumerate(plans)}
        with (
            mock.patch.object(planlimits, "STORE", store),
            mock.patch.object(status.parent, "agents_running", return_value=0),
        ):
            return text(status.toolbar(app))

    def plan(self, provider, used5, usedwk):
        W = planlimits.Window
        return planlimits.Plan(
            provider,
            windows=[
                W(planlimits.FIVE_HOURS, used5, None),
                W(planlimits.WEEK, usedwk, None),
            ],
            observed=1.0,
        )

    def test_the_account_serving_the_model_in_use(self):
        got = self.drawn(
            self.app(),
            [self.plan("codex", 52, 71), self.plan("claude", 18, 39)],
        )
        self.assertIn("5h 52% · wk 71%", got)
        self.assertNotIn("18%", got)

    def test_nothing_on_another_provider(self):
        app = self.app()
        app.remote.base_url = "https://api.example.com/v1"
        self.assertNotIn("5h", self.drawn(app, [self.plan("codex", 52, 71)]))


class TheRows(unittest.TestCase):
    """The warning rows are drawn where the update's are, at a typed line and
    when a turn is over, never between two tokens of an answer."""

    def test_drawn_beside_the_update_rows_and_at_the_turn_s_end(self):
        from yvsai.app import Repl

        send = inspect.getsource(Repl.send)
        self.assertIn("self._drain_limit_rows()", send)
        top, _, rest = send.partition("self._drain_update_rows()")
        self.assertIn("self._drain_limit_rows()", rest.split("\n")[1])
        self.assertIn("finally:", rest)
        tail = rest[rest.index("finally:") :]
        self.assertIn("self._limits_after_turn()", tail)

    def test_a_row_is_a_warning_on_the_rail(self):
        from yvsai.app import Repl

        drawn = []
        app = mock.MagicMock()
        app._limit_rows = [("ChatGPT plan · 5-hour 82% used", "resets 16:20")]
        with mock.patch(
            "yvsai.ui.render.notice_row",
            lambda verb, text, t, tail="", mark="": drawn.append(
                (verb, text, tail, mark)
            ),
        ):
            Repl._drain_limit_rows(app)
        self.assertEqual(
            drawn,
            [
                (
                    "Limit",
                    "ChatGPT plan · 5-hour 82% used",
                    "resets 16:20",
                    "⚠",
                )
            ],
        )
        self.assertEqual(app._limit_rows, [])

    def test_after_a_turn_the_store_is_read_off_the_turn_s_thread(self):
        from yvsai.app import Repl

        app = mock.MagicMock()
        app._limit_rows = []
        app._is_child = False
        seen = {}

        def kick(store=None, then=None, get=None, force=False):
            seen["then"] = then
            return mock.MagicMock()

        with mock.patch.object(planlimits, "kick", kick):
            Repl._limits_after_turn(app)
        self.assertIn("then", seen)
        # What the read found becomes rows for the next boundary.
        with mock.patch.object(
            planlimits.STORE, "warnings", lambda now=None: [("a", "b")]
        ):
            seen["then"]()
        self.assertEqual(app._limit_rows, [("a", "b")])


if __name__ == "__main__":
    unittest.main()
