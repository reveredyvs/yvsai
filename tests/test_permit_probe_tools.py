from __future__ import annotations

import socket
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import replhooks
from yvsai.core import agents, fetching, searching  # noqa: E402
from yvsai.tools import permissions as P  # noqa: E402
from yvsai.tools.agent import AgentMessage  # noqa: E402
from yvsai.tools.builtin import Command  # noqa: E402
from yvsai.tools.fetch import Fetch  # noqa: E402
from yvsai.tools.search import WebSearch  # noqa: E402

PUBLIC = "http://93.184.216.34/page"
PUBLIC_HOST = "93.184.216.34"
LOOPBACK = "http://127.0.0.1:8080/admin"
PAGE = b"<html><body><article><p>hello there</p></article></body></html>"


class _Hook:
    def __init__(self, answer="once"):
        self.answer = answer
        self.asked = []

    def __call__(self, target, what="", **kw):
        self.asked.append(target)
        return self.answer


class _Gate(unittest.TestCase):
    """Every test starts in manual mode with no grant stored."""

    tool_cls = None

    def setUp(self):
        a = P.approvals
        was = (
            a.session_mode,
            a.session_yolo,
            set(a._tool_session),
            set(a._tool_permanent),
        )

        def restore():
            a.session_mode, a.session_yolo = was[0], was[1]
            a._tool_session.clear()
            a._tool_session.update(was[2])
            a._tool_permanent.clear()
            a._tool_permanent.update(was[3])

        self.addCleanup(restore)
        self.mode("manual")
        a._tool_session.clear()
        a._tool_permanent.clear()
        # Saving an "always" grant writes the allowlist; these tests
        # store grants to read the route back, not to exercise the
        # file.
        self.enterContext(mock.patch.object(a, "_save", lambda: None))
        self.tool = self.tool_cls()
        self.hook = _Hook()
        self.tool.approval_hook = self.hook

    def mode(self, name):
        P.approvals.session_mode = name
        P.approvals.session_yolo = name == "yolo"

    def probe(self, **args):
        probe = getattr(self.tool, "permit_probe", None)
        self.assertIsNotNone(probe, f"{self.tool.name} answers no probe")
        return probe(args)

    def assertParity(self, **args):
        """The probe promises a prompt exactly when run() puts one, and what
        the loop would conclude from the pair is true."""
        route, asked = self.probe(**args)
        before = len(self.hook.asked)
        result = self.tool.run(**args)
        put = len(self.hook.asked) > before
        self.assertEqual(asked, put, f"probe said {asked}, run asked {put}")
        if asked and not P.is_refusal(result):
            # This is the loop's inference. It must be a fact.
            self.assertTrue(P.approved(self.hook.answer), result)
        if route:
            self.assertFalse(put, "a route was named and a prompt was put")
        return route, asked, result


class _FetchGate(_Gate):
    tool_cls = Fetch

    def setUp(self):
        super().setUp()
        self.hops = None

        def transport(url, on_hop=None, **kw):
            # What `fetching.fetch` does with the gate: ask it
            # about every hop before the request for that hop goes
            # out.
            for hop in self.hops or [url]:
                if on_hop is not None and not on_hop(hop):
                    raise PermissionError(hop)
            return PAGE, "text/html", (self.hops or [url])[-1], 200

        self.enterContext(mock.patch.object(fetching, "fetch", transport))

    def unresolvable(self):
        def fail(host, port, *a, **k):
            raise socket.gaierror("Name or service not known")

        self.enterContext(mock.patch.object(fetching, "_resolve_within", fail))


class FetchReportsTheRoute(_FetchGate):
    def test_yolo_runs_it_unreviewed(self):
        self.mode("yolo")
        self.assertEqual(self.probe(url=PUBLIC), (P.BY_YOLO, False))

    def test_manual_will_ask(self):
        self.assertEqual(self.probe(url=PUBLIC), ("", True))

    def test_a_host_allowed_for_the_session_says_so(self):
        P.approvals.record_tool("fetch", PUBLIC_HOST, "session")
        self.assertEqual(self.probe(url=PUBLIC), (P.BY_SESSION, False))

    def test_a_host_allowed_for_good_says_it_was_saved(self):
        P.approvals.record_tool("fetch", PUBLIC_HOST, "always")
        self.assertEqual(self.probe(url=PUBLIC), (P.BY_ALWAYS, False))

    def test_plan_mode_reads_a_public_page_freely(self):
        self.mode("plan")
        self.assertEqual(self.probe(url=PUBLIC), (P.BY_PLAN_READ, False))

    def test_plan_mode_still_asks_about_a_private_address(self):
        # The free read is for a public page. A loopback address is
        # where an SSRF-shaped URL wants to land in an unattended
        # session.
        self.mode("plan")
        self.assertEqual(self.probe(url=LOOPBACK), ("", True))

    def test_the_host_asked_about_is_the_one_fetched(self):
        P.approvals.record_tool(
            "fetch", "raw.githubusercontent.com", "session"
        )
        got = self.probe(url="https://github.com/o/r/blob/main/README.md")
        self.assertEqual(got, (P.BY_SESSION, False))

    def test_it_permits_nothing(self):
        # The control, and the reason a probe may exist beside a gate.
        before = P.approvals.check_tool("fetch", PUBLIC_HOST)
        self.probe(url=PUBLIC)
        self.assertEqual(P.approvals.check_tool("fetch", PUBLIC_HOST), before)
        self.assertEqual(self.hook.asked, [], "the probe put a prompt")

    def test_a_standing_route_costs_no_lookup(self):
        # Yolo answers before anything is looked at.
        self.mode("yolo")
        looked = []

        def spy(host, port, *a, **k):
            looked.append(host)
            raise socket.gaierror("not here")

        with mock.patch.object(fetching, "_resolve_within", spy):
            self.probe(url="http://example.test/a")
        self.assertEqual(looked, [])


class FetchNeverPromisesAPromptThatIsNotComing(_FetchGate):
    """The returns that come before the prompt, each mirrored."""

    def test_a_scheme_it_will_not_fetch(self):
        # Refused and not approvable, under every mode.
        for mode in ("manual", "yolo", "plan"):
            self.mode(mode)
            with self.subTest(mode=mode):
                self.assertEqual(
                    self.probe(url="file:///etc/passwd"), ("", False)
                )

    def test_no_url_at_all(self):
        self.assertEqual(self.probe(url=""), ("", False))
        self.assertEqual(self.probe(), ("", False))

    def test_a_url_with_no_host(self):
        self.assertEqual(self.probe(url="http:///nowhere"), ("", False))

    def test_a_name_that_does_not_resolve(self):
        self.unresolvable()
        self.assertEqual(self.probe(url="http://nowhere.test/"), ("", False))

    def test_nobody_to_ask(self):
        # A headless process refuses instead of asking. "A prompt is
        # coming" there is false, and the loop would read the refusal
        # that follows as an approval.
        self.tool.approval_hook = None
        self.assertEqual(self.probe(url=PUBLIC), ("", False))


class FetchProbeAndGateAgree(_FetchGate):
    def test_in_every_mode_and_for_every_early_return(self):
        cases = [
            ("manual", PUBLIC, True),
            ("manual", LOOPBACK, True),
            ("manual", "file:///etc/passwd", True),
            ("manual", "http:///nowhere", True),
            ("manual", "", True),
            ("manual", PUBLIC, False),
            ("yolo", PUBLIC, True),
            ("yolo", LOOPBACK, True),
            ("yolo", "ftp://93.184.216.34/x", True),
            ("plan", PUBLIC, True),
            ("plan", LOOPBACK, True),
            ("plan", LOOPBACK, False),
        ]
        for mode, url, has_hook in cases:
            self.mode(mode)
            self.hook = _Hook()
            self.tool.approval_hook = self.hook if has_hook else None
            with self.subTest(mode=mode, url=url, hook=has_hook):
                self.assertParity(url=url)

    def test_when_the_person_says_no(self):
        self.hook.answer = "deny"
        _route, asked, result = self.assertParity(url=PUBLIC)
        self.assertTrue(asked)
        self.assertTrue(P.is_refusal(result), result)

    def test_when_the_name_does_not_resolve(self):
        self.unresolvable()
        _route, asked, result = self.assertParity(url="http://nowhere.test/")
        self.assertFalse(asked)
        self.assertTrue(result.startswith("BLOCKED"), result)

    def test_with_a_grant_stored(self):
        P.approvals.record_tool("fetch", PUBLIC_HOST, "session")
        route, _asked, _result = self.assertParity(url=PUBLIC)
        self.assertEqual(route, P.BY_SESSION)

    def test_the_gate_really_asks_in_manual(self):
        self.tool.run(url=PUBLIC)
        self.assertEqual(self.hook.asked, [PUBLIC])


class _SearchGate(_Gate):
    tool_cls = WebSearch

    def setUp(self):
        super().setUp()
        self.enterContext(
            mock.patch.object(
                searching, "search", lambda q, want=10, **k: ([], "")
            )
        )


class WebSearchReportsTheRoute(_SearchGate):
    def test_yolo_runs_it_unreviewed(self):
        self.mode("yolo")
        self.assertEqual(self.probe(query="python gil"), (P.BY_YOLO, False))

    def test_manual_will_ask(self):
        self.assertEqual(self.probe(query="python gil"), ("", True))

    def test_plan_mode_searches_freely(self):
        self.mode("plan")
        self.assertEqual(
            self.probe(query="python gil"), (P.BY_PLAN_READ, False)
        )

    def test_an_empty_query_is_an_error_not_a_prompt(self):
        for q in ("", "   "):
            with self.subTest(q=q):
                self.assertEqual(self.probe(query=q), ("", False))
        self.assertEqual(self.probe(), ("", False))

    def test_nobody_to_ask(self):
        self.tool.approval_hook = None
        self.assertEqual(self.probe(query="python gil"), ("", False))

    def test_it_permits_nothing(self):
        self.probe(query="python gil")
        self.assertFalse(P.approvals.check_tool("web_search", "python gil"))
        self.assertEqual(self.hook.asked, [])


class WebSearchProbeAndGateAgree(_SearchGate):
    def test_in_every_mode_and_for_every_early_return(self):
        for mode in ("manual", "yolo", "plan"):
            for q in ("python gil", "", "   "):
                for has_hook in (True, False):
                    self.mode(mode)
                    self.hook = _Hook()
                    self.tool.approval_hook = self.hook if has_hook else None
                    with self.subTest(mode=mode, q=q, hook=has_hook):
                        self.assertParity(query=q)

    def test_when_the_person_says_no(self):
        self.hook.answer = "deny"
        _route, asked, result = self.assertParity(query="python gil")
        self.assertTrue(asked)
        self.assertTrue(P.is_refusal(result), result)

    def test_the_gate_really_asks_in_manual(self):
        self.tool.run(query="python gil")
        self.assertEqual(self.hook.asked, ["python gil"])


class _MessageGate(_Gate):
    tool_cls = AgentMessage

    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, agents, "_self", agents._self)
        self.me(parent="p1")
        # Past the prompt the tool reads a status file and writes an
        # inbox. Neither is the gate, and neither is wanted on disk
        # here.
        self.enterContext(
            mock.patch.object(agents, "read_status", lambda i: {})
        )
        self.enterContext(
            mock.patch.object(agents, "send_any", lambda *a, **k: None)
        )
        self.enterContext(
            mock.patch.object(agents, "resolve", lambda t, roster: t)
        )
        self.enterContext(mock.patch.object(agents, "roster", lambda: []))

    def me(self, parent):
        import types

        agents._self = (
            None
            if parent is ...
            else types.SimpleNamespace(id="a1", name="worker", parent=parent)
        )


class MessageReportsTheRoute(_MessageGate):
    def test_an_agents_own_message_is_not_gated(self):
        # Nothing to permit, so nothing ungated gains a word.
        self.assertEqual(self.probe(to="parent", text="done"), ("", False))
        got = self.probe(to="parent", text="done", kind="agent")
        self.assertEqual(got, ("", False))

    def test_speaking_as_the_user_always_asks(self):
        got = self.probe(to="parent", text="stop now", kind="user")
        self.assertEqual(got, ("", True))

    def test_yolo_does_not_reach_it(self):
        # The one message that must never go out on a model's own
        # say-so. A probe answering BY_YOLO here would describe a
        # bypass the tool does not have.
        self.mode("yolo")
        got = self.probe(to="parent", text="stop now", kind="user")
        self.assertEqual(got, ("", True))

    def test_nobody_to_ask(self):
        self.tool.approval_hook = None
        got = self.probe(to="parent", text="stop now", kind="user")
        self.assertEqual(got, ("", False))

    def test_the_errors_that_come_before_the_prompt(self):
        self.assertEqual(
            self.probe(to="parent", text="", kind="user"), ("", False)
        )
        self.assertEqual(
            self.probe(to="", text="stop", kind="user"), ("", False)
        )
        self.me(parent=None)
        self.assertEqual(
            self.probe(to="parent", text="stop", kind="user"), ("", False)
        )
        self.me(parent=...)
        self.assertEqual(
            self.probe(to="b2", text="stop", kind="user"), ("", False)
        )


class MessageProbeAndGateAgree(_MessageGate):
    def test_in_every_mode_and_for_every_early_return(self):
        calls = [
            {"to": "parent", "text": "done"},
            {"to": "parent", "text": "stop now", "kind": "user"},
            {"to": "parent", "text": "stop now", "kind": "USER"},
            {"to": "b2", "text": "stop now", "kind": "user"},
            {"to": "parent", "text": "", "kind": "user"},
            {"to": " ", "text": "stop", "kind": "user"},
        ]
        for mode in ("manual", "yolo"):
            for parent in ("p1", None, ...):
                for has_hook in (True, False):
                    for args in calls:
                        self.mode(mode)
                        self.me(parent)
                        self.hook = _Hook()
                        self.tool.approval_hook = (
                            self.hook if has_hook else None
                        )
                        with self.subTest(
                            mode=mode, parent=parent, hook=has_hook, **args
                        ):
                            self.assertParity(**args)

    def test_when_the_person_says_no(self):
        self.hook.answer = "deny"
        _route, asked, result = self.assertParity(
            to="parent", text="stop now", kind="user"
        )
        self.assertTrue(asked)
        self.assertTrue(P.is_refusal(result), result)

    def test_the_gate_really_asks(self):
        self.tool.run(to="parent", text="stop now", kind="user")
        self.assertEqual(len(self.hook.asked), 1)


class _Turn(unittest.TestCase):
    """One real turn of the loop against a stub that asks for `calls`."""

    def run_turn(self, calls, mode="yolo", extra=()):
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools.registry import registry
        from yvsai.ui import render

        had = dict(registry.tools)
        was_on = registry.tools_enabled
        registry.tools_enabled = True
        for tool in extra:
            registry.add_tool(tool)

        def restore():
            registry.tools.clear()
            registry.tools.update(had)
            registry.tools_enabled = was_on

        self.addCleanup(restore)

        def sse(chunks):
            body = b""
            for c in chunks:
                body += b"data: " + json.dumps(c).encode() + b"\n\n"
            return body + b"data: [DONE]\n\n"

        def reply(delta, finish, n):
            return sse(
                [
                    {"choices": [{"delta": delta, "index": 0}]},
                    {
                        "choices": [
                            {"delta": {}, "finish_reason": finish, "index": 0}
                        ],
                        "usage": {"prompt_tokens": 9, "completion_tokens": n},
                    },
                ]
            )

        asked_for = [
            {
                "index": i,
                "id": f"c_{i}",
                # A string goes out as written: the arguments a
                # model mangled are a string no JSON round trip
                # produces.
                "function": {
                    "name": name,
                    "arguments": args
                    if isinstance(args, str)
                    else json.dumps(args),
                },
            }
            for i, (name, args) in enumerate(calls)
        ]

        class _H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                raw = self.rfile.read(
                    int(self.headers.get("Content-Length", 0))
                )
                try:
                    msgs = json.loads(raw or b"{}").get("messages") or []
                except ValueError:
                    msgs = []
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if any(m.get("role") == "tool" for m in msgs):
                    self.wfile.write(reply({"content": "done"}, "stop", 1))
                else:
                    self.wfile.write(
                        reply({"tool_calls": asked_for}, "tool_calls", 4)
                    )

            def log_message(self, *a):
                """Silence."""

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        prev_sink = render._sink
        render.set_sink(None)
        self.addCleanup(render.set_sink, prev_sink)

        a = P.approvals
        was = (a.session_mode, a.session_yolo, set(a._tool_session))

        def unmode():
            a.session_mode, a.session_yolo = was[0], was[1]
            a._tool_session.clear()
            a._tool_session.update(was[2])

        self.addCleanup(unmode)
        a.session_mode = mode
        a.session_yolo = mode == "yolo"

        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        self.session = s
        s._send("do it")
        return [m for m in s.history if getattr(m, "role", "") == "tool"]

    def assertNoRoute(self, content):
        for phrase in P._PERMIT_PHRASE.values():
            self.assertNotIn(phrase, content)


HARDLINE = ("write_file", {"path": "~/.ssh/authorized_keys", "content": "x"})


class TheRouteReachesTheModel(_Turn):
    """The probe is a description until the loop puts it on the result."""

    def fetching(self, hops=None):
        def transport(url, on_hop=None, **kw):
            for hop in hops or [url]:
                if on_hop is not None and not on_hop(hop):
                    raise PermissionError(hop)
            return PAGE, "text/html", (hops or [url])[-1], 200

        self.enterContext(mock.patch.object(fetching, "fetch", transport))

    def test_a_fetch_under_yolo_says_nobody_reviewed_it(self):
        self.fetching()
        tools = self.run_turn([("fetch", {"url": PUBLIC})], extra=[Fetch()])
        self.assertEqual(len(tools), 1)
        self.assertIn("hello there", tools[0].content)
        self.assertIn(P.permit_phrase(P.BY_YOLO), tools[0].content)

    def test_a_search_the_person_approved_says_so(self):
        self.enterContext(
            mock.patch.object(
                searching, "search", lambda q, want=10, **k: ([], "")
            )
        )
        tool = WebSearch()
        tool.approval_hook = _Hook("once")
        tools = self.run_turn(
            [("web_search", {"query": "python gil"})],
            mode="manual",
            extra=[tool],
        )
        self.assertEqual(tool.approval_hook.asked, ["python gil"])
        self.assertIn(P.permit_phrase(P.BY_USER), tools[0].content)

    def test_a_search_the_person_refused_claims_no_approval(self):
        tool = WebSearch()
        tool.approval_hook = _Hook("deny")
        tools = self.run_turn(
            [("web_search", {"query": "python gil"})],
            mode="manual",
            extra=[tool],
        )
        self.assertEqual(tool.approval_hook.asked, ["python gil"])
        self.assertNoRoute(tools[0].content)

    def test_a_redirect_the_person_refused_carries_no_route(self):
        other = "http://198.51.100.7/elsewhere"
        self.fetching(hops=[PUBLIC, other])
        tool = Fetch()
        tool.approval_hook = _Hook("deny")
        key = P.approvals.tool_key("fetch", PUBLIC_HOST)
        P.approvals._tool_session.add(key)
        self.addCleanup(P.approvals._tool_session.discard, key)
        tools = self.run_turn(
            [("fetch", {"url": PUBLIC})], mode="manual", extra=[tool]
        )
        self.assertEqual(tool.approval_hook.asked, [other])
        self.assertIn("denied", tools[0].content)
        self.assertNoRoute(tools[0].content)


# Asks in manual mode, and under yolo as well: it hands the work to another
# process, which `delegates_out` puts ahead of the bypass.
ASKS_UNDER_YOLO = "docker run --rm alpine true"
ASKS_IN_MANUAL = "rm -rf ./permit-probe-nothing-here"


class BashNeverPromisesAPromptThatIsNotComing(_Gate):
    """The one early return `bash` has before its prompt: nobody to ask."""

    tool_cls = Command

    def test_nobody_to_ask_in_manual_mode(self):
        self.tool.approval_hook = None
        self.assertEqual(self.probe(command=ASKS_IN_MANUAL), ("", False))

    def test_nobody_to_ask_about_a_command_yolo_does_not_cover(self):
        self.mode("yolo")
        self.tool.approval_hook = None
        self.assertEqual(self.probe(command=ASKS_UNDER_YOLO), ("", False))

    def test_with_somebody_to_ask_a_prompt_is_still_promised(self):
        # The control.
        self.hook.answer = "deny"  # asked, and nothing runs
        self.assertEqual(self.probe(command=ASKS_IN_MANUAL), ("", True))
        self.mode("yolo")
        self.assertEqual(self.probe(command=ASKS_UNDER_YOLO), ("", True))

    def test_a_standing_route_is_named_with_nobody_to_ask(self):
        # No prompt is needed, so nobody being there changes nothing:
        # the command runs and the stamp must still say on whose word.
        self.mode("yolo")
        self.tool.approval_hook = None
        self.assertEqual(self.probe(command="true"), (P.BY_YOLO, False))

    def test_the_probe_and_the_gate_agree(self):
        for mode, command in (
            ("manual", ASKS_IN_MANUAL),
            ("yolo", ASKS_UNDER_YOLO),
        ):
            for hook in (None, _Hook("deny")):
                self.mode(mode)
                self.hook = hook or _Hook("deny")
                self.tool.approval_hook = hook
                with self.subTest(mode=mode, somebody=hook is not None):
                    self.assertParity(command=command)


class ABlockedCommandClaimsNoApproval(_Turn):
    def blocked(self, command, mode):
        tool = Command()
        tool.approval_hook = None
        tools = self.run_turn(
            [("bash", {"command": command})], mode=mode, extra=[tool]
        )
        self.assertEqual(len(tools), 1)
        self.assertIn("no interactive session", tools[0].content)
        return tools[0].content

    def test_in_manual_mode(self):
        said = self.blocked(ASKS_IN_MANUAL, "manual")
        self.assertNotIn(P.permit_phrase(P.BY_USER), said)
        self.assertNoRoute(said)

    def test_under_yolo_for_a_command_yolo_does_not_cover(self):
        said = self.blocked(ASKS_UNDER_YOLO, "yolo")
        self.assertNotIn(P.permit_phrase(P.BY_USER), said)
        self.assertNoRoute(said)

    def test_an_approved_command_still_says_the_user_approved_it(self):
        # The control for the two above, through the same loop.
        tool = Command()
        tool.approval_hook = _Hook("once")
        tools = self.run_turn(
            [("bash", {"command": "true"})], mode="manual", extra=[tool]
        )
        self.assertEqual(tool.approval_hook.asked, ["true"])
        self.assertIn(P.permit_phrase(P.BY_USER), tools[0].content)


class _SelfGated:
    """A stand-in for any tool that gates itself and was approved."""

    def make(self):
        from yvsai.tools.registry import Tool

        class _Asked(Tool):
            name = "asked_echo"
            approval_hook = None
            description = "Echo. For tests."
            parameters = {
                "type": "object",
                "properties": {"expression": {"type": "string", "d": "x"}},
                "required": ["expression"],
            }

            def permit_probe(self, args):
                return "", True

            def run(self, expression: str = "") -> str:
                return f"ok: {expression}"

        return _Asked()


class ACallThatNeverRanInheritsNothing(_Turn):
    """Four outcomes are decided without dispatching and each still stamps its
    reply."""

    def test_refused_first_it_still_gets_a_reply(self):
        tools = self.run_turn([HARDLINE])
        self.assertEqual(len(tools), 1, "the turn died before the reply")
        self.assertIn("hardline", tools[0].content)

    def test_after_a_yolo_call_it_does_not_borrow_the_route(self):
        self.enterContext(
            mock.patch.object(
                searching, "search", lambda q, want=10, **k: ([], "")
            )
        )
        tools = self.run_turn(
            [("web_search", {"query": "python gil"}), HARDLINE],
            extra=[WebSearch()],
        )
        self.assertEqual(len(tools), 2)
        self.assertIn(P.permit_phrase(P.BY_YOLO), tools[0].content)
        self.assertIn("hardline", tools[1].content)
        self.assertNoRoute(tools[1].content)

    def test_after_an_approved_call_it_does_not_borrow_the_approval(self):
        tools = self.run_turn(
            [("asked_echo", {"expression": "2+2"}), HARDLINE],
            mode="manual",
            extra=[_SelfGated().make()],
        )
        self.assertEqual(len(tools), 2)
        self.assertIn(P.permit_phrase(P.BY_USER), tools[0].content)
        self.assertIn("hardline", tools[1].content)
        self.assertNoRoute(tools[1].content)

    def test_it_is_not_wrapped_as_the_last_tools_output(self):
        # `_raw` is how much of a result the TOOL wrote, and the
        # envelope goes round exactly that much.
        mcp_write = (
            "filesystem__write_file",
            {"path": "~/.ssh/authorized_keys", "content": "x"},
        )
        tools = self.run_turn(
            [("asked_echo", {"expression": "2+2"}), mcp_write],
            mode="manual",
            extra=[_SelfGated().make()],
        )
        self.assertEqual(len(tools), 2)
        self.assertIn("hardline", tools[1].content)
        self.assertNotIn("untrusted_data", tools[1].content)


class AStoppedCallClaimsNoApprovalItWasNotGiven(_Turn):
    """Esc on an approval card is not a yes."""

    def hook(self, answer):
        case = self

        class _PressesEscape(_Hook):
            def __call__(self, target, what="", **kw):
                super().__call__(target, what)
                case.session._interrupt.set()
                return self.answer

        return _PressesEscape(answer)

    def search(self, answer):
        self.enterContext(
            mock.patch.object(
                searching, "search", lambda q, want=10, **k: ([], "")
            )
        )
        tool = WebSearch()
        tool.approval_hook = self.hook(answer)
        tools = self.run_turn(
            [("web_search", {"query": "python gil"})],
            mode="manual",
            extra=[tool],
        )
        self.assertEqual(tool.approval_hook.asked, ["python gil"])
        self.assertEqual(len(tools), 1)
        return tools[0].content

    def test_escape_on_the_card_is_not_an_approval(self):
        said = self.search(P.UNANSWERED)
        self.assertIn(P.STOP_MESSAGE, said)
        self.assertNoRoute(said)

    def test_approved_and_then_stopped_was_still_approved(self):
        # The control, and the reason the fix is not "a stopped call
        # carries no route".
        said = self.search("once")
        self.assertIn(P.STOP_MESSAGE, said)
        self.assertIn(P.permit_phrase(P.BY_USER), said)


def _racy(answers, seen=None, carries=True, dangerous=False, then=None):
    """A self-gating tool whose probe always promises a prompt, and whose run()
    answers `prompt_answered` from `answers`, one per call."""
    from yvsai.tools.registry import Tool

    queue = list(answers)

    class _Racy(Tool):
        name = "racy"
        approval_hook = None
        description = "Echo. For tests."
        parameters = {
            "type": "object",
            "properties": {"expression": {"type": "string", "d": "x"}},
            "required": ["expression"],
        }
        if carries:
            prompt_answered = None

        def permit_probe(self, args):
            return "", True

        def run(self, expression: str = "") -> str:
            if seen is not None:
                seen.append(getattr(self, "prompt_answered", _ABSENT))
            answer = queue.pop(0) if queue else _UNSET
            if answer is not _UNSET:
                self.prompt_answered = answer
            if then is not None:
                return then()
            return f"ok: {expression}"

    _Racy.dangerous = dangerous
    return _Racy()


_UNSET = object()
_ABSENT = object()


class AToolMayConfirmItsOwnPrompt(_Turn):
    """A probe's promise is approval only if the tool says it kept it."""

    def result_of(self, answers, n=1, seen=None, mode="manual", **kw):
        tool = _racy(answers, seen, **kw)
        tools = self.run_turn(
            [("racy", {"expression": f"call {i}"}) for i in range(n)],
            mode=mode,
            extra=[tool],
        )
        self.assertEqual(len(tools), n)
        return [t.content for t in tools]

    def test_promised_and_not_put_is_never_stamped_approved(self):
        (said,) = self.result_of([False])
        self.assertIn("ok: call 0", said)
        self.assertNotIn(P.permit_phrase(P.BY_USER), said)
        self.assertNoRoute(said)

    def test_promised_and_left_unknown_is_inferred_as_before(self):
        (said,) = self.result_of([None])
        self.assertIn(P.permit_phrase(P.BY_USER), said)

    def test_promised_and_confirmed_is_stamped_approved(self):
        (said,) = self.result_of([True])
        self.assertIn(P.permit_phrase(P.BY_USER), said)

    def test_a_carrying_tool_that_never_reached_run_claims_nothing(self):
        seen = []
        tool = _racy([True], seen)
        tools = self.run_turn([("racy", {})], mode="manual", extra=[tool])
        self.assertEqual(seen, [], "run() was reached")
        self.assertIn("expression", tools[0].content)
        self.assertNoRoute(tools[0].content)
        # The control: the same tool, the argument given, says
        # approved.
        (said,) = self.result_of([True])
        self.assertIn(P.permit_phrase(P.BY_USER), said)

    def test_a_carrying_tool_refused_at_the_plan_door_claims_nothing(self):
        # The door's own refusals return before run() as well; plan
        # mode refuses a tool that acts, and its message is not
        # `is_refusal`'s.
        seen = []
        (said,) = self.result_of(
            [True], seen=seen, mode="plan", dangerous=True
        )
        self.assertEqual(seen, [], "run() was reached")
        self.assertIn(P.PLAN_TOOL_MESSAGE, said)
        self.assertNoRoute(said)

    def test_a_tool_that_does_not_confirm_is_inferred_as_before(self):
        # The control.
        for cls in (Command, Fetch, WebSearch, AgentMessage):
            self.assertFalse(hasattr(cls(), "prompt_answered"), cls)
        tool = Command()
        tool.approval_hook = _Hook("once")
        tools = self.run_turn(
            [("bash", {"command": "true"})], mode="manual", extra=[tool]
        )
        self.assertEqual(tool.approval_hook.asked, ["true"])
        self.assertIn(P.permit_phrase(P.BY_USER), tools[0].content)
        # ...and the loop does not give them one by resetting it.
        self.assertFalse(hasattr(tool, "prompt_answered"))

    def test_absent_and_none_stamp_the_same_bytes(self):
        import re

        def plain(said):
            said = re.sub(r"untrusted_data_[0-9a-f]+", "untrusted_data", said)
            # The note a short or missing `doing` earns carries a
            # nonce of its own (`harness.doing_note`).
            said = re.sub(r"system_note_[0-9a-f]+", "system_note", said)
            return re.sub(r"\n\[[^\]]*·", "\n[·", said)

        (absent,) = self.result_of([_UNSET], carries=False)
        (none,) = self.result_of([None])
        self.assertIn(P.permit_phrase(P.BY_USER), absent)
        self.assertEqual(plain(absent), plain(none))

    def test_one_calls_answer_does_not_reach_the_next(self):
        # Call 1 confirms; call 2 says nothing.
        seen = []
        first, second = self.result_of([True, _UNSET], n=2, seen=seen)
        self.assertIn(P.permit_phrase(P.BY_USER), first)
        self.assertIs(seen[1], False)
        self.assertNoRoute(second)

    def test_the_reset_does_not_overwrite_an_answer(self):
        # The control for the one above: a False on call 1 and a True
        # on call 2 is two answers, and the second is approved.
        first, second = self.result_of([False, True], n=2)
        self.assertNoRoute(first)
        self.assertIn(P.permit_phrase(P.BY_USER), second)

    def test_escape_on_the_tools_own_card_claims_nothing(self):
        # The tool puts its card, Esc leaves it unanswered and stops
        # the turn. Both inputs say no.
        case = self

        def escape():
            case.session._interrupt.set()
            return P.refusal_message(P.UNANSWERED)

        (said,) = self.result_of([False], then=escape)
        self.assertIn(P.STOP_MESSAGE, said)
        self.assertNoRoute(said)

    def test_confirmed_and_then_stopped_was_still_approved(self):
        case = self

        def stop():
            case.session._interrupt.set()
            return "ok: x"

        (said,) = self.result_of([True], then=stop)
        self.assertIn(P.STOP_MESSAGE, said)
        self.assertIn(P.permit_phrase(P.BY_USER), said)


# -- screen_act --------------------------------------------------------------


def _screen(test: unittest.TestCase):
    """The stand-in rig installed as the process's screen, run as local."""
    from tests import test_screen_act as sa
    from yvsai.core import backend
    from yvsai.tools.screen import _ScreenTool

    sa.restore_hooks(test)
    p = mock.patch.object(backend, "is_local", return_value=True)
    p.start()
    test.addCleanup(p.stop)
    _ScreenTool.hosted_hook = staticmethod(lambda: False)
    return sa.standard(test)


class TheScreenProbeKeepsItsPromises(_Gate):
    @property
    def tool_cls(self):
        from yvsai.tools.screen import ScreenAct

        return ScreenAct

    def setUp(self):
        super().setUp()
        self.s, self.t, self.d = _screen(self)
        from yvsai.tools.screen import _ScreenTool

        _ScreenTool.secret_hook = staticmethod(lambda title: "pw")

    def cases(self):
        """Every kind of call: an ordinary one, a group, the password, a point
        with and without structure, and every early return."""
        from tests import test_screen_act as sa

        return [
            ("ordinary press", {"act": "press", "element": "e2"}, None),
            ("send", {"act": "press", "element": "e1"}, None),
            ("delete, fenced", {"act": "press", "element": "e5"}, None),
            ("password", {"act": "ask_password", "element": "e4"}, None),
            ("unknown act", {"act": "drag"}, None),
            ("no element", {"act": "press"}, None),
            ("unknown element", {"act": "press", "element": "e99"}, None),
            ("bad scroll", {"act": "scroll", "element": "e2"}, None),
            (
                "stale",
                {"act": "press", "element": "e2"},
                lambda: self.t.now.__setitem__("e2", None),
            ),
            (
                "silent",
                {"act": "press", "element": "e2"},
                lambda: self.t.now.__setitem__("e2", sa.tree.NoAnswer("x")),
            ),
            (
                "point, no structure",
                {"act": "click", "x": 5, "y": 5},
                lambda: setattr(self.t, "at_answer", None),
            ),
            (
                "point over Send",
                {"act": "click", "x": 5, "y": 5},
                lambda: setattr(self.t, "at_answer", sa.nd(1, name="Send")),
            ),
            (
                "point, silent",
                {"act": "click", "x": 5, "y": 5},
                lambda: setattr(self.t, "at_answer", sa.tree.NoAnswer("x")),
            ),
            ("off the screen", {"act": "click", "x": 9000, "y": 5}, None),
            ("no keyboard", {"act": "type", "text": "hi"}, None),
            (
                "keys to the focused field",
                {"act": "type", "text": "hi"},
                lambda: self.focus(sa.nd(3, role="text", name="")),
            ),
            (
                "Return beside a default Send",
                {"act": "key", "key": "Return"},
                lambda: (
                    self.focus(sa.nd(3, role="text", name="")),
                    self.t.now.__setitem__(
                        "e1",
                        sa.nd(
                            1, name="Send", states=("showing", "is default")
                        ),
                    ),
                ),
            ),
            (
                "Return aimed at a field beside a default Send",
                {"act": "key", "key": "Return", "element": "e3"},
                lambda: self.t.now.__setitem__(
                    "e1",
                    sa.nd(1, name="Send", states=("showing", "is default")),
                ),
            ),
            (
                "Return where nothing claims the keyboard",
                {"act": "key", "key": "Return"},
                lambda: setattr(self.d, "focus_xid", 11),
            ),
            (
                "a walk that saw part of the window",
                {"act": "key", "key": "a"},
                lambda: (
                    setattr(self.d, "focus_xid", 11),
                    setattr(
                        self.t,
                        "look_answer",
                        sa.tree.Snapshot(
                            nodes={}, windows=["rig"], left_out=0, unanswered=1
                        ),
                    ),
                ),
            ),
            ("a tab typed", {"act": "type", "text": "\t"}, None),
            (
                "protected, no mark hook",
                {"act": "press", "element": "e2"},
                self.protect_unmarked,
            ),
            (
                "unplaceable",
                {"act": "click", "element": "e2"},
                lambda: setattr(self.d, "wins", [sa.win(11), sa.win(12)]),
            ),
        ]

    def protect_unmarked(self):
        """A screen that is not fully fenced, its card answered yes through the
        real consent, and nothing to record the mark."""
        from yvsai.core.screen import consent
        from yvsai.tools.screen import _ScreenTool

        self.addCleanup(setattr, consent, "carded", consent.carded)
        consent.carded = "unsealed"
        self.s.state = "unsealed"
        _ScreenTool.mark_hook = None

    def focus(self, node):
        """`node` claims the keyboard in the window that holds it."""
        from tests import test_screen_act as sa

        self.d.focus_xid = 11
        self.t.now[node.id] = sa.nd(
            int(node.id[1:]),
            role=node.role,
            name=node.name,
            box=node.box,
            states=("showing", "focused"),
        )

    def test_parity_mode_by_mode_and_early_return_by_early_return(self):
        from tests import test_screen_act as sa

        for mode in ("yolo", "manual"):
            for hooked in (True, False):
                for label, args, arrange in self.cases():
                    with self.subTest(mode=mode, hooked=hooked, case=label):
                        self.s, self.t, self.d = sa.standard(self)
                        if arrange is not None:
                            arrange()
                        self.mode(mode)
                        self.tool.approval_hook = self.hook if hooked else None
                        _, asked, _ = self.assertParity(**args)
                        if not hooked:
                            self.assertFalse(asked)

    def test_a_route_is_named_where_nothing_asks(self):
        self.mode("yolo")
        self.assertEqual(
            self.probe(act="press", element="e2"), (P.BY_YOLO, False)
        )

    def test_a_stale_element_promises_nothing(self):
        self.t.now["e2"] = None
        for mode in ("yolo", "manual"):
            with self.subTest(mode):
                self.mode(mode)
                self.assertEqual(
                    self.probe(act="press", element="e2"), ("", False)
                )

    def test_a_blocked_group_promises_a_prompt_under_yolo(self):
        self.mode("yolo")
        self.assertEqual(self.probe(act="press", element="e1"), ("", True))
        # And over a stored grant: no route is looked up for a group.
        self.mode("manual")
        P.approvals.record_tool("screen_act", "private:rig", "always")
        self.assertEqual(self.probe(act="press", element="e1"), ("", True))
        # The control: the same grant names its route for Cancel.
        self.assertEqual(
            self.probe(act="press", element="e2"), (P.BY_ALWAYS, False)
        )

    def test_it_permits_nothing(self):
        self.mode("manual")
        self.probe(act="press", element="e2")
        self.probe(act="click", element="e2")
        self.assertEqual(self.hook.asked, [])
        self.assertEqual(self.t.pressed, [])
        self.assertEqual(self.d.changes(), [])


class AScreenActThatRacedClaimsNoApproval(_Turn):
    """The probe sees Send and promises a card; by the time run() reads the
    screen the button has gone, so it refuses with no card put."""

    def result_of_screen_act(self, vanish: bool) -> str:
        from yvsai.tools.screen import ScreenAct

        s, t, d = _screen(self)
        send = t.now["e1"]
        if vanish:
            # One answer per question: the probe's read finds Send,
            # run()'s finds nothing.
            t.now["e1"] = [send, None]
        tool = ScreenAct()
        tool.approval_hook = _Hook("once")
        tools = self.run_turn(
            [("screen_act", {"act": "press", "element": "e1"})],
            mode="yolo",
            extra=[tool],
        )
        self.assertEqual(len(tools), 1)
        self.hook = tool.approval_hook
        self.pressed = t.pressed
        return tools[0].content

    def test_the_element_vanishes_between_probe_and_run(self):
        said = self.result_of_screen_act(vanish=True)
        self.assertIn("changed since you looked", said)
        self.assertEqual(self.hook.asked, [])
        self.assertNotIn("the user approved this call", said)
        self.assertNoRoute(said)

    def test_the_control_without_the_race_says_approved(self):
        said = self.result_of_screen_act(vanish=False)
        self.assertEqual(len(self.hook.asked), 1)
        self.assertEqual(self.pressed, ["e1"])
        self.assertIn(P.permit_phrase(P.BY_USER), said)


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()
