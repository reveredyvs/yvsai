"""A call the gateway refused by name gets this program's own answer."""

from __future__ import annotations

import io
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import apierr  # noqa: E402
from yvsai.core.client import Message, Stats  # noqa: E402
from yvsai.tools import registry as R  # noqa: E402
from yvsai.tools.registry import Registry, Tool  # noqa: E402
from yvsai.ui import render  # noqa: E402

ALIAS_ERR = (
    "restore Claude OAuth tool name from streaming response: cannot "
    'restore Claude OAuth MCP tool alias "mcp__select_sight__{name}"'
    ": no unique request-local match"
)


def _fake(name: str) -> Tool:
    return type(
        "T" + name.title().replace("_", ""),
        (Tool,),
        {
            "name": name,
            "description": f"fake {name}",
            "parameters": {"type": "object", "properties": {}},
            "run": lambda self, **kw: "ok",
        },
    )()


class _Client:
    """Fails with the gateway's alias error `fail_times` times, then answers."""

    def __init__(self, name: str, fail_times: int = 1):
        self.name, self.fail_times = name, fail_times
        self.requests: list[list[Message]] = []
        self._live = None

    def stream_chat(self, messages, settings, tools=None, **kw):
        self.requests.append([Message(m.role, m.content) for m in messages])
        if len(self.requests) <= self.fail_times:
            raise apierr.ApiError(
                apierr.from_stream_error(ALIAS_ERR.format(name=self.name)),
                "Loaded",
            )
        return "answer", Stats(), []


class _Turn(unittest.TestCase):
    def setUp(self):
        from yvsai.core.session import Session

        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        # A registry with a big enough kit that the extras park.
        self.reg = Registry()
        for n in sorted(R.KIT_CORE):
            self.reg.add_tool(_fake(n))
        for n in ("scratch_write", "scratch_read", "cron_list"):
            self.reg.add_tool(_fake(n))
        self.reg.tools_enabled = True
        self.reg.park_extras()
        # The turn loop bound the instance at import; patch that name.
        import yvsai.core.session as ses_mod

        self.addCleanup(setattr, ses_mod, "registry", ses_mod.registry)
        ses_mod.registry = self.reg
        self.s = Session()
        self.s._interrupt = threading.Event()

    def run_turn(self, client):
        self.s.client = client
        msgs = [Message("user", "load any tool as test")]
        return self.s._turn(msgs, self.reg.tool_schemas(), show_stats=False)

    def out(self) -> str:
        import re

        return re.sub(r"\x1b\[[0-9;]*m", "", self.buf.getvalue())


class AParkedNameIsAnsweredInTurn(_Turn):
    def test_the_turn_re_asks_with_the_not_loaded_answer(self):
        c = _Client("scratch_write")
        text, _stats, _calls = self.run_turn(c)
        self.assertEqual(text, "answer")
        self.assertEqual(len(c.requests), 2)
        second = c.requests[1]
        self.assertEqual(second[-1].role, "user")
        body = str(second[-1].content)
        self.assertIn("scratch_write", body)
        self.assertIn("tool_search", body)
        self.assertIn("not loaded", body)

    def test_the_note_is_merged_into_the_last_user_message(self):
        """Two user messages in a row is a shape a strict host rejects, so the
        note rides inside the message already there."""
        c = _Client("scratch_write")
        self.run_turn(c)
        roles = [m.role for m in c.requests[1]]
        self.assertEqual(roles, ["user"])
        self.assertIn("load any tool as test", str(c.requests[1][-1].content))

    def test_the_screen_says_what_happened_and_not_switch_provider(self):
        self.run_turn(_Client("scratch_write"))
        low = self.out().lower()
        self.assertNotIn("before it was loaded", low)
        self.assertNotIn("switch provider", low)
        self.assertNotIn("not your call", low)

    def test_once_per_name_then_the_error_is_real(self):
        c = _Client("scratch_write", fail_times=5)
        with self.assertRaises(apierr.ApiError) as cm:
            self.run_turn(c)
        self.assertEqual(len(c.requests), 2)
        text = str(cm.exception).lower()
        self.assertIn("scratch_write", text)
        self.assertIn("tool_search", text)
        self.assertNotIn("switch provider", text)


class AnUnknownNameIsAnsweredToo(_Turn):
    def test_the_model_is_told_there_is_no_such_tool(self):
        c = _Client("skill_lisst")
        text, _s, _c = self.run_turn(c)
        self.assertEqual(text, "answer")
        body = str(c.requests[1][-1].content)
        self.assertIn("no tool named", body)
        self.assertIn("skill_lisst", body)


class ALoadedNameIsTheGatewaysOwnFailure(_Turn):
    def test_the_old_wording_stays(self):
        c = _Client("bash", fail_times=5)
        with self.assertRaises(apierr.ApiError) as cm:
            self.run_turn(c)
        self.assertEqual(len(c.requests), 1)
        self.assertIn("not your call", str(cm.exception).lower())


if __name__ == "__main__":
    unittest.main()
