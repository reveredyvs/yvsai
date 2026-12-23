"""A spent plan window, as the user sees it at the end of a real turn."""

from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from yvsai.core import apierr, planlimits

COOLDOWN_RAW = json.dumps(
    {
        "error": {
            "code": "model_cooldown",
            "message": "All credentials for model gpt-5.5 are cooling down "
            "via provider codex",
            "model": "gpt-5.5",
            "reset_time": "3h20m0s",
            "reset_seconds": 12000,
            "provider": "codex",
        }
    }
)
COOLDOWN_MSG = json.loads(COOLDOWN_RAW)["error"]["message"]


class _Turn(unittest.TestCase):
    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()

    def refused(self, verdict, plans=()):
        """A turn whose only request is refused with `verdict`; what the screen
        got and what the trace got."""
        from yvsai.core import trace
        from yvsai.core.session import Session
        from yvsai.ui import render as R

        s = Session()
        s.srv.state.running = True
        s._session_id = None

        class Client:
            def stream_chat(inner, messages, settings, **kw):
                if kw.get("kind") != "turn":
                    return "", None, []
                raise apierr.ApiError(verdict)

        s.client = Client()
        buf = io.StringIO()
        traced = []
        store = planlimits.Limits()
        store._plans = {str(i): p for i, p in enumerate(plans)}
        R.set_sink(buf)
        R.set_width_hook(lambda: 100)
        try:
            with (
                mock.patch.object(
                    trace, "event", lambda k, **f: traced.append((k, f))
                ),
                mock.patch.object(planlimits, "STORE", store),
                mock.patch("time.time", lambda: 1787279282.0),
            ):
                s._send("go")
        finally:
            R.set_sink(None)
        return R.plain_text(buf.getvalue()), traced


class APlansWindowSpent(_Turn):
    def test_three_plain_lines_and_no_body(self):
        v = apierr.from_http(429, COOLDOWN_MSG, None, raw=COOLDOWN_RAW)
        plan = planlimits.Plan(
            "codex",
            windows=[
                planlimits.Window(
                    planlimits.FIVE_HOURS, 100.0, 1787279282.0 + 12000
                )
            ],
            observed=1787279282.0,
        )
        screen, traced = self.refused(v, [plan])
        flat = " ".join(screen.split())
        self.assertIn(
            "✗ Your ChatGPT plan's 5-hour limit is used up. "
            "It resets at 05:48, in 3 h 20 min. "
            "/model to keep going on another model or provider.",
            flat,
        )
        for raw in ("via provider", "model_cooldown", "HTTP 429", "{"):
            self.assertNotIn(raw, screen)
        rows = [f for k, f in traced if k == "plan_limit"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["plan"], "codex")
        self.assertIn("model_cooldown", rows[0]["body"])

    def test_with_nothing_known_of_the_plan(self):
        v = apierr.from_http(429, COOLDOWN_MSG, None, raw=COOLDOWN_RAW)
        screen, _ = self.refused(v)
        self.assertIn("Your ChatGPT plan's usage limit is used up.", screen)


class EveryOtherRefusal(_Turn):
    def test_keeps_its_words(self):
        v = apierr.from_http(429, "all credentials are cooling down")
        screen, traced = self.refused(v)
        flat = " ".join(screen.split())
        self.assertIn("the provider has this model in cooldown", flat)
        self.assertNotIn("plan", flat)
        self.assertFalse([k for k, _f in traced if k == "plan_limit"])


if __name__ == "__main__":
    unittest.main()
