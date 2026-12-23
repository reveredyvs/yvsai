"""A tool with no words of its own still draws a row of words."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yvsai.core import session as S  # noqa: E402
from yvsai.tools.registry import Tool, registry  # noqa: E402

# What a row of words may not hold: a repr's brackets and quotes, JSON's
# braces, a key=value dump, a Python constant.
NOT_WORDS = ("[", "]", "'", "{", "}", "=", "True", "False", "None")


def _mcp(name: str, schema: dict):
    from yvsai.mcp.manager import MCPTool, Manager

    return MCPTool(
        "fake",
        {"name": name, "description": "x", "inputSchema": schema},
        Manager(),
    )


BROWSER = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "element": {"type": "string"},
        "ref": {"type": "string"},
        "double": {"type": "boolean"},
        "fields": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
            },
        },
        "options": {"type": "object"},
        "timeout": {"type": "integer"},
        "anything": {},
        "either": {"anyOf": [{"type": "string"}, {"type": "number"}]},
    },
    "required": ["ref", "element"],
}


class TheFallbackReadsAsWords(unittest.TestCase):
    def test_a_list_is_joined_and_counted_past_three(self):
        self.assertEqual(
            S._short_args({"names": ["a", "b", "c", "d", "e"]}), "a, b, c +2"
        )

    def test_a_list_of_three_is_said_whole(self):
        self.assertEqual(S._short_args({"names": ["a", "b", "c"]}), "a, b, c")

    def test_a_dict_is_said_as_pairs(self):
        self.assertEqual(
            S._short_args({"where": {"city": "Paris", "zip": 75001}}),
            "city: Paris, zip: 75001",
        )

    def test_never_a_key_value_dump(self):
        row = S._short_args({"name": "gold-price", "type": "researcher"})
        self.assertEqual(row, "gold-price · researcher")

    def test_the_first_required_parameter_leads(self):
        """The required ones first, each group in the order the schema declares
        them, whatever order the model wrote them in."""
        args = {"timeout": 5, "ref": "e12", "title": "Page", "element": "OK"}
        self.assertEqual(
            S._short_args(args, schema=BROWSER), "OK · e12 · Page"
        )

    def test_a_number_is_named(self):
        """A bare `5` says nothing; `timeout 5` does."""
        self.assertEqual(S._short_args({"timeout": 5}), "timeout 5")

    def test_a_flag_is_its_name_and_false_is_nothing(self):
        self.assertEqual(
            S._short_args({"q": "x", "include_hidden": True}),
            "x · include hidden",
        )
        self.assertEqual(S._short_args({"q": "x", "deep": False}), "x")

    def test_nothing_absent_is_said(self):
        self.assertEqual(S._short_args({"q": "x", "page": None}), "x")

    def test_a_list_of_objects_is_counted(self):
        self.assertEqual(
            S._short_args({"fields": [{"a": 1}, {"a": 2}]}), "2 fields"
        )

    def test_the_first_line_of_a_command(self):
        """`test_band_inputs` pins this for the old fallback; it holds."""
        self.assertEqual(
            S._short_args({"command": "\n\nls -la\npwd"}), "ls -la"
        )


class AnMcpRowIsTheFallback(unittest.TestCase):
    """`MCPTool.header` is the approval key and stays one; the row is the
    fallback, read with the tool's own schema."""

    def setUp(self):
        self.tool = _mcp("browser_click", BROWSER)
        registry.add_tool(self.tool)
        self.addCleanup(registry.tools.pop, self.tool.name, None)
        self.args = {
            "element": "Submit button",
            "ref": "e12",
            "options": {"button": "left"},
        }

    def test_the_row_reads_as_words(self):
        row = S._header(self.tool.name, self.args)
        self.assertEqual(row, "Submit button · e12")

    def test_a_result_with_nothing_to_say_is_left_empty(self):
        """A tool that describes no result has nothing for the column, and the
        row said `done`, a word about nothing."""
        import re

        from yvsai.ui import render, theme
        from yvsai.ui.screen import Transcript

        tr = Transcript()
        saved = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: 100)
        render.set_transcript(tr)
        render.set_sink(tr)
        render.end_batch()

        def put_back():
            render.set_width_hook(saved[0])
            render.set_transcript(saved[1])
            render.set_sink(saved[2])
            render.end_batch()

        self.addCleanup(put_back)
        t = theme.get("fool")
        head = S._header(self.tool.name, self.args)
        for ok, denied in ((True, False), (False, False), (False, True)):
            render.end_batch()
            render.tool_start("Browser", head, t)
            render.tool_block(
                "Browser",
                head,
                "clicked",
                t,
                ok=ok,
                denied=denied,
                header_printed=True,
            )
        plain = re.sub(r"\x1b\[[0-9;]*m", "", tr._compose())
        rows = [r.rstrip() for r in plain.splitlines() if " Browser " in r]
        self.assertEqual(len(rows), 3, rows)
        ran, failed, refused = rows
        self.assertTrue(ran.endswith("Submit button · e12"), ran)
        self.assertIn("⧫ Browser", ran)
        self.assertTrue(failed.endswith("failed"), failed)
        self.assertTrue(refused.endswith("denied"), refused)

    def test_the_key_is_what_it_was(self):
        self.assertEqual(S._target(self.tool.name, self.args), "Submit button")
        self.assertEqual(
            S._target(self.tool.name, {"n": 3, "deep": True}),
            '{"deep": true, "n": 3}',
        )
        self.assertEqual(S._target(self.tool.name, {}), "(no arguments)")


class _FakeAct(Tool):
    """A gated tool with no header: its key is the old fallback's."""

    name = "fake_act"
    display = "Fake"
    dangerous = True
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "goal": {"type": "string"},
        },
        "required": ["goal"],
    }
    ran: list = []

    def run(self, **kw):
        _FakeAct.ran.append(kw)
        return "ran it"


def _sse(chunks):
    body = b""
    for c in chunks:
        body += b"data: " + json.dumps(c).encode() + b"\n\n"
    return body + b"data: [DONE]\n\n"


class _CallStub(BaseHTTPRequestHandler):
    """`fake_act(name="a", goal="b")`, then a plain answer."""

    calls = 0

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _CallStub.calls += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if _CallStub.calls == 1:
            call = {
                "index": 0,
                "id": "c1",
                "function": {
                    "name": "fake_act",
                    "arguments": json.dumps({"name": "a", "goal": "b"}),
                },
            }
            self.wfile.write(
                _sse(
                    [
                        {
                            "choices": [
                                {"delta": {"tool_calls": [call]}, "index": 0}
                            ]
                        },
                        {
                            "choices": [
                                {
                                    "delta": {},
                                    "finish_reason": "tool_calls",
                                    "index": 0,
                                }
                            ]
                        },
                    ]
                )
            )
            return
        self.wfile.write(
            _sse(
                [
                    {"choices": [{"delta": {"content": "ok"}, "index": 0}]},
                    {
                        "choices": [
                            {"delta": {}, "finish_reason": "stop", "index": 0}
                        ]
                    },
                ]
            )
        )

    def log_message(self, *a):
        """Silence."""


class TheGateKeysOnTheOldString(unittest.TestCase):
    """Through the real gate: a grant stored under the key a call has always
    had still lets that call run, now that its row reads `a · b`."""

    def setUp(self):
        from yvsai.tools import permissions

        _CallStub.calls = 0
        _FakeAct.ran = []
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _CallStub)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        registry.add_tool(_FakeAct())
        self.addCleanup(registry.tools.pop, "fake_act", None)
        ap = permissions.approvals
        mode = ap.session_mode
        ap.session_mode = "manual"
        self.addCleanup(setattr, ap, "session_mode", mode)
        sess = set(ap._tool_session)
        self.addCleanup(
            lambda: (ap._tool_session.clear(), ap._tool_session.update(sess))
        )
        self.ap = ap

    def _send(self):
        import io

        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.ui import render

        render.set_sink(io.StringIO())
        self.addCleanup(render.set_sink, None)
        s = Session()
        s.client = ChatClient(
            f"http://127.0.0.1:{self.srv.server_address[1]}/v1"
        )
        s.srv.state.running = True
        s._send("go")

    def test_the_grant_on_the_old_key_runs_it(self):
        self.assertEqual(
            S._target("fake_act", {"name": "a", "goal": "b"}),
            ("name=a goal=b"),
        )
        self.ap.record_tool("fake_act", "name=a goal=b", "session")
        self._send()
        self.assertEqual(_FakeAct.ran, [{"name": "a", "goal": "b"}])

    def test_a_grant_on_the_row_does_not(self):
        """The control: the readable row is not a key, so a grant under it
        covers nothing and the call is refused unasked."""
        self.ap.record_tool("fake_act", "b · a", "session")
        self._send()
        self.assertEqual(_FakeAct.ran, [])

    def test_whatever_the_row_says_the_old_grant_runs_it(self):
        """A row is free to say anything; the grant is still keyed on main's
        string and still lets the call run."""
        from unittest import mock

        with mock.patch.object(
            _FakeAct, "row", lambda self, a: "anything at all · b"
        ):
            self.assertEqual(
                S._target("fake_act", {"name": "a", "goal": "b"}),
                "name=a goal=b",
            )
            self.ap.record_tool("fake_act", "name=a goal=b", "session")
            self._send()
        self.assertEqual(_FakeAct.ran, [{"name": "a", "goal": "b"}])


class TheKeyIsMainsWhateverTheRowSays(unittest.TestCase):
    """The approval key, pinned to the strings main gives for a gated tool with
    no `header()` and for an MCP tool, while `row()` says something else
    entirely."""

    MAIN = [
        ("fake_act", {"name": "a", "goal": "b"}, "name=a goal=b"),
        (
            "fake_act",
            {"goal": "x" * 80, "name": "n"},
            "goal=" + "x" * 55 + "…",
        ),
        (
            "fake__click",
            {
                "element": "Submit button",
                "ref": "e12",
                "options": {"button": "left"},
            },
            "Submit button",
        ),
        ("fake__click", {"n": 3, "deep": True}, '{"deep": true, "n": 3}'),
        ("fake__click", {}, "(no arguments)"),
    ]

    def setUp(self):
        from unittest import mock

        from yvsai.mcp.manager import MCPTool

        registry.add_tool(_FakeAct())
        self.addCleanup(registry.tools.pop, "fake_act", None)
        mcp = _mcp("click", BROWSER)
        registry.add_tool(mcp)
        self.addCleanup(registry.tools.pop, mcp.name, None)
        for cls in (_FakeAct, MCPTool):
            p = mock.patch.object(cls, "row", lambda self, a: "a row · says")
            p.start()
            self.addCleanup(p.stop)

    def test_the_row_is_the_rows(self):
        self.assertEqual(
            S._header("fake_act", {"name": "a", "goal": "b"}), "a row · says"
        )

    def test_the_key_is_mains(self):
        for fn, args, main in self.MAIN:
            with self.subTest(tool=fn, args=args):
                self.assertEqual(S._target(fn, args), main)


class _Worded(Tool):
    """A tool that says its own row, and whose header (its key) says something
    else."""

    name = "worded"
    display = "Worded"
    parameters = {"type": "object", "properties": {"q": {"type": "string"}}}

    def header(self, args):
        return "the key " + str(args.get("q"))

    def row(self, args):
        return "a row of words about " + str(args.get("q"))

    def run(self, **kw):
        return "ok"


class ARowIsWhatIsDrawn(unittest.TestCase):
    """`row()` is what a user sees wherever a call is drawn and `header()` is
    not."""

    def setUp(self):
        registry.add_tool(_Worded())
        self.addCleanup(registry.tools.pop, "worded", None)

    def test_the_band_draws_the_row(self):
        import re

        from yvsai.ui import render, theme
        from yvsai.ui.screen import Transcript

        tr = Transcript()
        saved = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: 100)
        render.set_transcript(tr)
        render.set_sink(tr)
        render.end_batch()

        def put_back():
            render.set_width_hook(saved[0])
            render.set_transcript(saved[1])
            render.set_sink(saved[2])
            render.end_batch()

        self.addCleanup(put_back)
        t = theme.get("fool")
        head = S._header("worded", {"q": "gold"})
        render.tool_start(S._display("worded"), head, t)
        render.tool_block(
            S._display("worded"), head, "ok", t, ok=True, header_printed=True
        )
        plain = re.sub(r"\x1b\[[0-9;]*m", "", tr._compose())
        self.assertIn("⧫ Worded  a row of words about gold", plain)
        self.assertNotIn("the key", plain)
        self.assertEqual(S._target("worded", {"q": "gold"}), "the key gold")

    def test_the_agent_board_draws_the_row(self):
        from yvsai.core import agentboard

        self.assertEqual(
            agentboard.call_head("worded", {"q": "gold"}),
            ("Worded", "a row of words about gold"),
        )

    def test_the_agent_board_never_draws_a_repr(self):
        """A tool it does not hold was its first value as Python wrote it:
        `['a', 'b']`."""
        from yvsai.core import agentboard

        _, head = agentboard.call_head("x__y", {"names": ["a", "b"], "n": 2})
        for bad in NOT_WORDS:
            self.assertNotIn(bad, head)
        self.assertIn("a, b", head)


_PROBE = r"""
import json, sys
from yvsai.app import Repl
from yvsai.core import session as S
from yvsai.mcp import config as mcp_config
from yvsai.mcp.manager import MCPTool, Server, manager
from yvsai.tools import agent as A
from yvsai.tools.registry import registry

r = Repl()
r._register_builtin_tools()
for tl in A.agent_tools(0):
    registry.add_tool(tl)
schema = json.loads(sys.argv[1])
srv = Server(mcp_config.ServerSpec(name="fake", command="true"))
srv.tools = [
    MCPTool("fake", {"name": n, "inputSchema": schema}, manager)
    for n in ("click", "fill")
]
manager.servers["fake"] = srv
manager.mode = "search"
r.refresh_mcp_tools()
manager.search_tools("", ["fake__click"])

def value(name, spec):
    spec = spec or {}
    if "enum" in spec:
        return spec["enum"][0]
    kind = spec.get("type")
    if kind == "integer":
        return 3
    if kind == "number":
        return 2.5
    if kind == "boolean":
        return True
    if kind == "array":
        item = (spec.get("items") or {}).get("type")
        if item == "object":
            return [{"name": "alpha"}, {"name": "beta"}]
        return ["alpha", "beta", "gamma", "delta"]
    if kind == "object":
        return {"key": "value", "size": 4}
    return "alpha " + name

tools = {**registry.tools, **registry.parked}
for t in manager.all_tools():
    tools.setdefault(t.name, t)
out = []
for name, tool in sorted(tools.items()):
    params = getattr(tool, "parameters", None) or {}
    props = params.get("properties") or {}
    args = {k: value(k, v) for k, v in props.items()}
    try:
        # An MCP tool's row() IS the readable fallback, by contract, and
        # its header() is the key; neither is words of its own.
        said = "" if isinstance(tool, MCPTool) else str(
            tool.row(args) or tool.header(args) or ""
        )
    except Exception:
        said = ""
    out.append(
        {
            "name": name,
            "parked": name in registry.parked,
            "loaded": name in registry.tools,
            "own": said,
            "args": bool(args),
            "row": S._header(name, args),
        }
    )
print(json.dumps(out))
"""


class EveryToolWithNoWordsOfItsOwn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = tempfile.mkdtemp(prefix="yvsai-rows-")
        env = dict(
            os.environ,
            YVSAI_HOME=home,
            HOME=home,
            PYTHONPATH=str(ROOT / "src"),
            YVSAI_LLAMA_SERVER="",
        )
        done = subprocess.run(
            [sys.executable, "-c", _PROBE, json.dumps(BROWSER)],
            capture_output=True,
            text=True,
            env=env,
            cwd=home,
            timeout=120,
        )
        if done.returncode:
            raise AssertionError(done.stderr[-2000:])
        cls.rows = json.loads(done.stdout.strip().splitlines()[-1])

    def test_the_boot_reached_every_kind(self):
        """The control: a guard over a registry that held nothing passes for
        nothing."""
        names = {r["name"] for r in self.rows}
        self.assertIn("subagent_spawn", names)
        self.assertIn("fake__click", names)
        self.assertIn("fake__fill", names)
        self.assertTrue(any(r["parked"] for r in self.rows))
        self.assertTrue(
            any(r["loaded"] and r["name"] == "fake__click" for r in self.rows)
        )
        self.assertFalse(
            any(r["loaded"] for r in self.rows if r["name"] == "fake__fill")
        )

    def test_the_fallback_rows_read_as_words(self):
        fallback = [r for r in self.rows if not r["own"].strip()]
        self.assertTrue(fallback, "no tool fell to the fallback")
        for r in fallback:
            with self.subTest(tool=r["name"]):
                if r["args"]:
                    self.assertTrue(r["row"].strip(), "an empty row")
                for bad in NOT_WORDS:
                    self.assertNotIn(bad, r["row"])

    def test_the_mcp_rows_are_among_them(self):
        rows = {r["name"]: r for r in self.rows}
        for name in ("fake__click", "fake__fill"):
            with self.subTest(tool=name):
                self.assertEqual(rows[name]["own"], "")
                self.assertTrue(
                    rows[name]["row"].startswith("alpha element · alpha ref"),
                    rows[name]["row"],
                )


if __name__ == "__main__":
    unittest.main()
