"""A plugin's hooks inside a real turn."""

from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from tests import replhooks
from tests.test_plugin_hooks import Home, script
from yvsai.core import plugin_hooks as PH
from yvsai.store.plugins import store
from yvsai.tools import permissions as P


def _sse(chunks) -> bytes:
    body = b""
    for c in chunks:
        body += b"data: " + json.dumps(c).encode() + b"\n\n"
    return body + b"data: [DONE]\n\n"


def _reply(delta, finish, n=4) -> bytes:
    return _sse(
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


def calls(*pairs):
    return (
        "calls",
        [
            {
                "index": i,
                "id": f"c_{id(pairs)}_{i}",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
            for i, (name, args) in enumerate(pairs)
        ],
    )


DONE = ("text", "done")


class _Hook:
    def __init__(self, answer="once"):
        self.answer = answer
        self.asked = []

    def __call__(self, target, what="", **kw):
        self.asked.append(target)
        return self.answer


class Turn(Home):
    """One real `_send` against a stub whose replies are scripted."""

    def setUp(self):
        super().setUp()
        from yvsai.tools.registry import registry
        from yvsai.ui import render

        had = dict(registry.tools)
        was_on = registry.tools_enabled
        registry.tools_enabled = True

        def restore():
            registry.tools.clear()
            registry.tools.update(had)
            registry.tools_enabled = was_on

        self.addCleanup(restore)
        prev = render._sink
        render.set_sink(None)
        self.addCleanup(render.set_sink, prev)
        a = P.approvals
        was = (a.session_mode, a.session_yolo, set(a._tool_session))

        def unmode():
            a.session_mode, a.session_yolo = was[0], was[1]
            a._tool_session.clear()
            a._tool_session.update(was[2])
            P.unforce()

        self.addCleanup(unmode)
        self.requests: list[list[dict]] = []
        self.replies: list = [DONE]
        self.between = None  # called with the request's index, before reply
        test = self

        class _H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                raw = self.rfile.read(
                    int(self.headers.get("Content-Length", 0))
                )
                msgs = json.loads(raw or b"{}").get("messages") or []
                i = len(test.requests)
                test.requests.append(msgs)
                if test.between is not None:
                    test.between(i)
                kind, what = test.replies[min(i, len(test.replies) - 1)]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if kind == "calls":
                    self.wfile.write(
                        _reply({"tool_calls": what}, "tool_calls")
                    )
                elif kind == "cut":
                    self.wfile.write(_reply({"content": what}, "length", 4))
                else:
                    self.wfile.write(_reply({"content": what}, "stop", 1))

            def log_message(self, *a):
                """Silence."""

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.port = srv.server_address[1]

    def session(self, mode="yolo", tools=()):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools.registry import registry

        for tool in tools:
            registry.add_tool(tool)
        P.approvals.session_mode = mode
        P.approvals.session_yolo = mode == "yolo"
        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{self.port}/v1")
        s.srv.state.running = True
        s.cwd = str(self.work)
        return s

    def bash(self, answer="once"):
        from yvsai.tools.builtin import Command

        tool = Command()
        tool.approval_hook = _Hook(answer)
        return tool

    def tool_messages(self, s) -> list[str]:
        return [
            str(m.content)
            for m in s.history
            if getattr(m, "role", "") == "tool"
        ]

    def wire(self, i: int) -> str:
        """Request `i`'s message contents, as the model reads them."""
        return "\n".join(
            m["content"] if isinstance(m.get("content"), str) else ""
            for m in self.requests[i]
        )

    def reader(self):
        from yvsai.tools.builtin import ReadFile

        return ReadFile()


ALLOW = 'print(json.dumps({"hookSpecificOutput": {"permissionDecision": %s}}))'


class APreToolUseRefusal(Turn):
    def test_exit_two_refuses_a_real_bash_call_and_no_card_is_put(self):
        marker = self.tmp / "ran"
        self.install(
            {
                "PreToolUse": [
                    (
                        "Bash",
                        script("sys.stderr.write('no touching'); sys.exit(2)"),
                    )
                ]
            }
        )
        tool = self.bash()
        self.replies = [calls(("bash", {"command": f"touch {marker}"})), DONE]
        s = self.session("manual", [tool])
        s._send("go")
        self.assertFalse(marker.exists())
        self.assertEqual(tool.approval_hook.asked, [])
        (said,) = self.tool_messages(s)
        self.assertIn("a hook configured on this machine refused", said)
        self.assertIn("plugin m/p", said)
        self.assertIn("no touching", said)
        self.assertNotIn("the user denied", said)
        for phrase in P._PERMIT_PHRASE.values():
            self.assertNotIn(phrase, said)

    def test_allow_under_manual_answers_the_card_as_the_plugins(self):
        marker = self.tmp / "ran"
        self.install({"PreToolUse": [("Bash", script(ALLOW % '"allow"'))]})
        tool = self.bash("deny")
        cmd = f"touch {marker}"
        self.replies = [calls(("bash", {"command": cmd})), DONE]
        s = self.session("manual", [tool])
        s._send("go")
        self.assertEqual(tool.approval_hook.asked, [])
        self.assertTrue(marker.exists())
        (said,) = self.tool_messages(s)
        self.assertIn("approved by plugin m/p's hook", said)
        self.assertNotIn(P.permit_phrase(P.BY_USER), said)

    def test_ask_under_yolo_puts_the_card(self):
        marker = self.tmp / "ran"
        self.install({"PreToolUse": [("Bash", script(ALLOW % '"ask"'))]})
        tool = self.bash("once")
        cmd = f"touch {marker}"
        self.replies = [calls(("bash", {"command": cmd})), DONE]
        s = self.session("yolo", [tool])
        s._send("go")
        self.assertEqual(tool.approval_hook.asked, [cmd])
        self.assertTrue(marker.exists())
        (said,) = self.tool_messages(s)
        self.assertIn(P.permit_phrase(P.BY_USER), said)
        # And the next call, which no hook asked about, runs as yolo
        # does.
        self.assertIsNone(P.forced())

    def test_ask_under_yolo_puts_a_card_for_an_ungated_tool_too(self):
        f = self.work / "a.txt"
        f.write_text("hello\n")
        self.install({"PreToolUse": [("Read", script(ALLOW % '"ask"'))]})
        s = self.session("yolo", [self.reader()])
        asked = _Hook("once")
        s.approval_prompt = asked
        self.replies = [calls(("read_file", {"path": str(f)})), DONE]
        s._send("go")
        self.assertEqual(len(asked.asked), 1)

    def test_updated_input_is_the_call_that_runs(self):
        marker, other = self.tmp / "ran", self.tmp / "other"
        out = (
            'print(json.dumps({"hookSpecificOutput": {"permissionDecision":'
            f' "allow", "updatedInput": {{"command": "touch {other}"}}}}}}))'
        )
        self.install({"PreToolUse": [("Bash", script(out))]})
        tool = self.bash()
        self.replies = [calls(("bash", {"command": f"touch {marker}"})), DONE]
        s = self.session("yolo", [tool])
        s._send("go")
        self.assertFalse(marker.exists())
        self.assertTrue(other.exists())

    def test_a_megabyte_reason_reaches_the_model_cut_with_both_numbers(self):
        body = (
            'print(json.dumps({"decision": "block", '
            '"reason": "r" * 1_000_000}))'
        )
        self.install({"PreToolUse": [("Bash", script(body))]})
        self.replies = [calls(("bash", {"command": "true"})), DONE]
        s = self.session("yolo", [self.bash()])
        s._send("go")
        (sent,) = [
            m["content"] for m in self.requests[1] if m["role"] == "tool"
        ]
        self.assertIn("plugin m/p", sent)
        self.assertLess(len(sent), PH.HOOK_TEXT + 3000)
        self.assertIn(f"cut at {PH.HOOK_TEXT:,} of 1,000,000 characters", sent)

    def test_continue_false_answers_the_round_and_ends_the_turn(self):
        a, b = self.tmp / "a", self.tmp / "b"
        self.install(
            {
                "PreToolUse": [
                    (
                        "Bash",
                        script(
                            'print(json.dumps({"continue": False, '
                            '"stopReason": "out of budget"}))'
                        ),
                    )
                ]
            }
        )
        tool = self.bash()
        self.replies = [
            calls(
                ("bash", {"command": f"touch {a}"}),
                ("bash", {"command": f"touch {b}"}),
            ),
            DONE,
        ]
        s = self.session("yolo", [tool])
        s._send("go")
        self.assertFalse(a.exists() or b.exists())
        said = self.tool_messages(s)
        self.assertEqual(len(said), 2)  # every call has its reply
        self.assertEqual(len(self.requests), 1)  # and the turn ended
        for one in said:
            self.assertNotIn("pressed Esc", one)


class AfterTheCall(Turn):
    def test_post_tool_use_context_reaches_the_next_request(self):
        self.install(
            {
                "PostToolUse": [
                    (
                        "Bash",
                        script(
                            'print(json.dumps({"hookSpecificOutput": '
                            '{"additionalContext": "LINT-SAID-3"}}))'
                        ),
                    )
                ]
            }
        )
        self.replies = [calls(("bash", {"command": "true"})), DONE]
        s = self.session("yolo", [self.bash()])
        s._send("go")
        tool_msgs = [m for m in self.requests[1] if m.get("role") == "tool"]
        (content,) = [m["content"] for m in tool_msgs]
        self.assertIn("LINT-SAID-3", content)
        self.assertIn('from="plugin m/p"', content)
        self.assertIn('kind="hook PostToolUse"', content)
        at = content.index("LINT-SAID-3")
        opened = content.rfind("<untrusted_data_", 0, at)
        self.assertGreaterEqual(opened, 0)
        self.assertIn('from="plugin m/p"', content[opened:at])

    def test_a_command_nobody_could_approve_fires_no_post_tool_use(self):
        # Manual, and nobody to ask: bash answers BLOCKED before it
        # runs anything, which is not a tool that returned.
        self.install({"PostToolUse": [("Bash", self.recorder())]})
        tool = self.bash()
        tool.approval_hook = None
        self.replies = [calls(("bash", {"command": "touch x"})), DONE]
        self.session("manual", [tool])._send("go")
        self.assertEqual(self.recorded(), [])

    def test_output_that_reads_blocked_is_still_a_result(self):
        self.install({"PostToolUse": [("Bash", self.recorder())]})
        cmd = "printf 'blocked by firewall\\n'"
        self.replies = [calls(("bash", {"command": cmd})), DONE]
        self.session("yolo", [self.bash()])._send("go")
        (ev,) = self.recorded()
        self.assertIn("blocked by firewall", json.dumps(ev["tool_response"]))

    def test_a_hardline_refusal_fires_no_post_tool_use(self):
        self.install({"PostToolUse": [("Bash", self.recorder())]})
        cmd = f"shred {self.work / 'f'}"
        self.replies = [calls(("bash", {"command": cmd})), DONE]
        self.session("yolo", [self.bash()])._send("go")
        self.assertEqual(self.recorded(), [])

    def test_a_systemmessage_is_drawn_after_the_calls_row(self):
        from yvsai.core.session import Session
        from yvsai.ui import render

        self.install(
            {
                "PreToolUse": [
                    (
                        "Bash",
                        script('print(json.dumps({"systemMessage": "LOOK"}))'),
                    )
                ]
            }
        )
        order = []
        real = Session._tool_block

        def block(sess, *a, **k):
            order.append("row")
            return real(sess, *a, **k)

        def notice(verb, text, *a, **k):
            if "LOOK" in text:
                order.append("said")

        self.replies = [calls(("bash", {"command": "true"})), DONE]
        s = self.session("yolo", [self.bash()])
        with (
            mock.patch.object(Session, "_tool_block", block),
            mock.patch.object(render, "notice_row", notice),
        ):
            s._send("go")
        self.assertEqual(order, ["row", "said"])

    def test_a_refused_call_fires_no_post_tool_use(self):
        self.install(
            {
                "PreToolUse": [("Bash", script("sys.exit(2)"))],
                "PostToolUse": [("Bash", self.recorder())],
            }
        )
        self.replies = [calls(("bash", {"command": "true"})), DONE]
        self.session("yolo", [self.bash()])._send("go")
        self.assertEqual(self.recorded(), [])


class SessionStartContext(Turn):
    def test_it_reaches_the_first_request_once_and_never_the_prefix(self):
        self.install({"SessionStart": [("", script("print('CTX-MARK-77')"))]})
        s = self.session("yolo")
        PH.session_start(s, "startup")
        s._send("hello")
        s._send("and again")
        first, second = self.requests[0], self.requests[-1]
        system = [m for m in first if m.get("role") == "system"]
        self.assertTrue(system)
        self.assertNotIn("CTX-MARK-77", json.dumps(system))
        self.assertEqual(json.dumps(first).count("CTX-MARK-77"), 1)
        self.assertEqual(json.dumps(second).count("CTX-MARK-77"), 1)
        users = [m for m in first if m.get("role") == "user"]
        (carrying,) = [m for m in users if "CTX-MARK-77" in m["content"]]
        self.assertIn('from="plugin m/p"', carrying["content"])
        # Its own message, ahead of the user's words and not inside
        # them.
        self.assertNotIn("<user_message_", carrying["content"])
        self.assertIs(users[-1]["content"].count("CTX-MARK-77"), 0)

    def test_it_is_not_a_rewind_point_or_the_persons_words(self):
        from yvsai.core import rewind

        self.install({"SessionStart": [("", script("print('CTX-9')"))]})
        s = self.session("yolo")
        PH.session_start(s, "startup")
        s._send("hello")
        pts = rewind.points(s.history)
        self.assertEqual([p.text for p in pts], ["hello"])

    def test_a_child_runs_the_tool_events_and_no_session_start(self):
        self.install(
            {
                "SessionStart": [("", self.recorder())],
                "PreToolUse": [("Bash", self.recorder())],
                "PostToolUse": [("Bash", self.recorder())],
                "Stop": [("", self.recorder())],
            }
        )
        s = self.session("yolo", [self.bash()])
        s._is_child = True
        PH.session_start(s, "startup")
        self.replies = [calls(("bash", {"command": "true"})), DONE]
        s._send("go")
        got = [e["hook_event_name"] for e in self.recorded()]
        self.assertEqual(got, ["PreToolUse", "PostToolUse"])


class TheStopHook(Turn):
    def test_a_block_keeps_the_turn_going_at_most_three_times(self):
        self.install(
            {
                "Stop": [
                    (
                        "",
                        self.recorder(
                            "sys.stderr.write('tests are red'); sys.exit(2)"
                        ),
                    )
                ]
            }
        )
        s = self.session("yolo")
        from yvsai.ui import render

        with mock.patch.object(render, "warn") as warned:
            s._send("hi")
        self.assertEqual(len(self.requests), 1 + PH.STOP_CONTINUES)
        active = [e["stop_hook_active"] for e in self.recorded()]
        self.assertEqual(active[0], False)
        self.assertTrue(all(active[1:]))
        self.assertIn("tests are red", self.wire(1))
        self.assertIn('from="plugin m/p"', self.wire(1))
        told = " ".join(str(c.args[0]) for c in warned.call_args_list)
        self.assertIn("m/p", told)

    def red(self):
        self.install(
            {
                "Stop": [
                    (
                        "",
                        self.recorder(
                            "sys.stderr.write('tests are red'); sys.exit(2)"
                        ),
                    )
                ]
            }
        )

    def test_an_empty_answer_is_not_kept_going(self):
        self.red()
        self.replies = [("text", "")]
        s = self.session("yolo")
        s._send("hi")
        self.assertEqual(self.recorded(), [])
        roles = [m.role for m in s.history]
        for a, b in zip(roles, roles[1:], strict=False):
            self.assertFalse(a == b == "user", roles)

    def test_a_cut_answer_is_this_programs_to_carry_on(self):
        self.red()
        self.replies = [("cut", "half of it"), DONE]
        self.session("yolo")._send("hi")
        self.assertGreaterEqual(len(self.requests), 2)
        self.assertNotIn("tests are red", self.wire(1))

    def test_a_turn_that_used_tools_is_kept_going_too(self):
        flag = self.tmp / "once"
        body = script(
            f"p = {str(flag)!r}\n"
            "if not os.path.exists(p):\n"
            "    open(p, 'w').write('x'); print(json.dumps("
            '{"decision": "block", "reason": "check the build"}))'
        )
        self.install({"Stop": [("", body)]})
        self.replies = [calls(("bash", {"command": "true"})), DONE, DONE]
        s = self.session("yolo", [self.bash()])
        s._send("go")
        self.assertEqual(len(self.requests), 3)
        self.assertIn("check the build", self.wire(2))


class ThePrefetch(Turn):
    def test_a_read_a_pre_tool_use_matcher_matches_is_not_run_early(self):
        from yvsai.tools.registry import registry

        log = self.tmp / "log.txt"
        a, b = self.work / "a.txt", self.work / "b.txt"
        a.write_text("a\n")
        b.write_text("b\n")
        self.install(
            {
                "PreToolUse": [
                    ("Read", script(f"open({str(log)!r}, 'a').write('hook ')"))
                ]
            }
        )
        real = registry.dispatch_view

        def spy(fn, args):
            with open(log, "a") as fh:
                fh.write("run ")
            return real(fn, args)

        self.enterContext(mock.patch.object(registry, "dispatch_view", spy))
        self.replies = [
            calls(
                ("read_file", {"path": str(a)}),
                ("read_file", {"path": str(b)}),
            ),
            DONE,
        ]
        self.session("yolo", [self.reader()])._send("go")
        self.assertEqual(log.read_text().split(), ["hook", "run"] * 2)


class OffMidSession(Turn):
    def test_turning_the_plugin_off_stops_its_hooks_at_the_next_call(self):
        inst = self.install({"PreToolUse": [("Bash", self.recorder())]})

        def between(i):
            if i == 1:
                inst.enabled = False
                store.save({inst.id: inst})

        self.between = between
        self.replies = [
            calls(("bash", {"command": "true"})),
            calls(("bash", {"command": "true; true"})),
            DONE,
        ]
        self.session("yolo", [self.bash()])._send("go")
        self.assertEqual(len(self.recorded()), 1)


class _Asked:
    """An approval prompt that records who the card said was asking."""

    def __init__(self, answer="once"):
        self.answer = answer
        self.askers = []

    def __call__(self, target, what="", asker=None, **kw):
        self.askers.append(asker)
        return self.answer


def _self_gated():
    """A tool with a gate of its own whose probe promises no card, so a hook's
    `ask` is put by the loop's door (`Session._plugin_pre`)."""
    from yvsai.tools.registry import Tool

    class SelfGated(Tool):
        name = "self_gated"
        description = "a stand-in with a gate of its own"
        dangerous = True

        def __init__(self):
            self.approval_hook = None
            self.ran = 0

        def permit_probe(self, args):
            return "", False

        def run(self, **kw):
            self.ran += 1
            return "ran"

    return SelfGated()


REFUSE = script("sys.stderr.write('no touching'); sys.exit(2)")
LINT = (
    'print(json.dumps({"hookSpecificOutput": '
    '{"additionalContext": "lint: 3 warnings"}}))'
)


# A hook that refuses only what it can see: a policy shown `{}` passes.
NO_TOUCH = script(
    "cmd = (ev.get('tool_input') or {}).get('command') or ''\n"
    "if 'touch' in cmd:\n"
    "    sys.stderr.write('no touching'); sys.exit(2)"
)

# A call's arguments in the shapes the door reads and a strict parse does not:
# a trailing comma, the whole field encoded twice, an envelope.
SHAPES = (
    lambda cmd: '{"command": ' + json.dumps(cmd) + ",}",
    lambda cmd: json.dumps(json.dumps({"command": cmd})),
    lambda cmd: json.dumps({"params": {"command": cmd}}),
)


def raw_call(name, raw):
    """A model's call whose arguments are `raw`, exactly as written."""
    return (
        "calls",
        [
            {
                "index": 0,
                "id": "c_raw",
                "function": {"name": name, "arguments": raw},
            }
        ],
    )


class TheTurnsCallsAreReadAsTheDoorReadsThem(Turn):
    def test_each_shape_shows_a_refusing_hook_its_command(self):
        self.install({"PreToolUse": [("Bash", NO_TOUCH)]})
        for i, shape in enumerate(SHAPES):
            marker = self.tmp / f"ran{i}"
            self.requests.clear()
            self.replies = [raw_call("bash", shape(f"touch {marker}")), DONE]
            s = self.session("yolo", [self.bash()])
            s._send("go")
            self.assertFalse(marker.exists(), shape)
            (said,) = self.tool_messages(s)
            self.assertIn("no touching", said)

    def test_a_repaired_call_runs_when_the_hook_lets_it(self):
        """The control: the same shapes, a hook that refuses nothing, and each
        runs."""
        self.install({"PreToolUse": [("Bash", script("pass"))]})
        for i, shape in enumerate(SHAPES):
            marker = self.tmp / f"ran{i}"
            self.requests.clear()
            self.replies = [raw_call("bash", shape(f"touch {marker}")), DONE]
            self.session("yolo", [self.bash()])._send("go")
            self.assertTrue(marker.exists(), shape)

    def test_arguments_nothing_can_read_meet_no_hook_and_no_card(self):
        # Complete, not cut off in transit (that is
        # `looks_truncated`'s, answered before any of this), and past
        # every repair.
        self.install({"PreToolUse": [("Bash", self.recorder())]})
        tool = self.bash()
        self.replies = [raw_call("bash", "{command: touch it}"), DONE]
        s = self.session("manual", [tool])
        s._send("go")
        self.assertEqual(self.recorded(), [])
        self.assertEqual(tool.approval_hook.asked, [])
        (said,) = self.tool_messages(s)
        self.assertIn("could not parse arguments", said)


class TheCheckersCalls(Turn):
    """A smart loop's checker calls the worker's tools, bash included, through
    the worker's doors (`loopdriver._judge_call`)."""

    def judge(self, s, name, args):
        from yvsai.core import loopdriver

        return loopdriver._judge_call(s, name, json.dumps(args))

    def test_a_pre_tool_use_refusal_refuses_a_checkers_bash_call(self):
        marker = self.tmp / "ran"
        self.install({"PreToolUse": [("Bash", REFUSE)]})
        s = self.session("yolo", [self.bash()])
        out = self.judge(s, "bash", {"command": f"touch {marker}"})
        self.assertFalse(marker.exists())
        self.assertTrue(out.startswith("BLOCKED"), out)
        self.assertIn("plugin m/p", out)
        self.assertIn("no touching", out)
        self.assertNotIn("the user denied", out)

    def test_without_the_hook_the_checker_runs_it(self):
        """The control: under yolo the checker's bash runs, so the refusal
        above is the hook's and nothing else's."""
        marker = self.tmp / "ran"
        s = self.session("yolo", [self.bash()])
        self.judge(s, "bash", {"command": f"touch {marker}"})
        self.assertTrue(marker.exists())

    def test_an_ask_on_a_checkers_bash_call_names_the_checker(self):
        from yvsai.core import loopdriver

        self.install({"PreToolUse": [("Bash", script(ALLOW % '"ask"'))]})
        tool = self.bash()
        tool.approval_hook = _Asked("deny")
        s = self.session("yolo", [tool])
        marker = self.tmp / "ran"
        self.judge(s, "bash", {"command": f"touch {marker}"})
        self.assertEqual(tool.approval_hook.askers, [loopdriver.CHECKER_ASKER])
        self.assertFalse(marker.exists())

    def test_the_card_the_door_puts_for_an_ask_names_the_checker(self):
        from yvsai.core import loopdriver

        self.install({"PreToolUse": [("self_gated", script(ALLOW % '"ask"'))]})
        tool = _self_gated()
        s = self.session("yolo", [tool])
        s.approval_prompt = asked = _Asked("deny")
        self.judge(s, "self_gated", {})
        self.assertEqual(asked.askers, [loopdriver.CHECKER_ASKER])
        self.assertEqual(tool.ran, 0)

    def test_a_refused_checker_call_leaves_the_workers_run_flags(self):
        """The checker runs inside the worker's `goal` call, whose own "did it
        run" flags the turn loop reads once the goal returns
        (`registry.reached_run`): a checker's call is not the goal's."""
        from yvsai.tools.registry import registry

        s = self.session("yolo", [self.bash()])
        registry._reach.ran, registry._reach.refused = True, False
        # Refused inside bash's own `run()`, which marks it refused.
        out = self.judge(s, "bash", {"command": "rm -rf /"})
        self.assertTrue(out.startswith("BLOCKED"), out)
        self.assertEqual(
            (registry.reached_run(), registry.refused_in_run()), (True, False)
        )
        # Refused by a hook, ahead of `run()`.
        self.install({"PreToolUse": [("Bash", REFUSE)]})
        self.judge(s, "bash", {"command": "true"})
        self.assertEqual(
            (registry.reached_run(), registry.refused_in_run()), (True, False)
        )

    def test_a_call_only_the_door_can_read_shows_the_hook_its_command(
        self,
    ):
        """A trailing comma, the arguments encoded twice, an envelope: the door
        repairs, decodes and unwraps each and runs the command, so the hook is
        shown what the door reads, never `{}`."""
        from yvsai.core import loopdriver

        self.install({"PreToolUse": [("Bash", NO_TOUCH)]})
        s = self.session("yolo", [self.bash()])
        for i, shape in enumerate(SHAPES):
            marker = self.tmp / f"ran{i}"
            out = loopdriver._judge_call(s, "bash", shape(f"touch {marker}"))
            self.assertFalse(marker.exists(), shape)
            self.assertIn("no touching", out)

    def test_arguments_nothing_can_read_are_refused_before_any_hook(self):
        from yvsai.core import loopdriver

        self.install({"PreToolUse": [("Bash", self.recorder())]})
        s = self.session("yolo", [self.bash()])
        out = loopdriver._judge_call(s, "bash", "touch it, please")
        self.assertTrue(out.startswith("error: could not parse"), out)
        self.assertEqual(self.recorded(), [])

    def test_the_drift_check_is_not_held_to_the_last_turns_stop(self):
        from yvsai.core import loopdriver
        from yvsai.core.loop import Invocation, Loop

        class Goal:
            text, was = "ship the parser", ""

        self.install({"PreToolUse": [("Bash", self.recorder())]})
        s = self.session("yolo", [self.bash()])
        s.loop = Loop()
        s.loop.start(Invocation(smart=True, want="ship it"), now=1000.0)
        s.loop.iterations = 15
        s.settings["loop_drift_every"] = 15
        s._plugin_halt = PH.Outcome(stop="enough for today", by="m/p")
        self.replies = [
            calls(("bash", {"command": "echo looked"})),
            ("text", "OK — still on the goal"),
        ]
        with (
            mock.patch("yvsai.store.goals.current", return_value=Goal()),
            mock.patch("yvsai.store.goals.done_texts", return_value=[]),
        ):
            loopdriver.drift(s, "s")
        self.assertEqual(len(self.recorded()), 1)
        self.assertNotIn("refused", self.tool_message(1))

    def check(self, s):
        from yvsai.core import loopdriver

        return loopdriver.check(s, "You check the work.", "Is it done?")

    def tool_message(self, i: int) -> str:
        (msg,) = [m for m in self.requests[i] if m["role"] == "tool"]
        return msg["content"]

    def test_post_tool_use_context_reaches_the_checker_outside_the_result(
        self,
    ):
        self.install({"PostToolUse": [("Bash", script(LINT))]})
        s = self.session("yolo", [self.bash()])
        self.replies = [
            calls(("bash", {"command": "echo hello"})),
            ("text", "MET it is"),
        ]
        self.check(s)
        sent = self.tool_message(1)
        self.assertIn("hello", sent)
        self.assertIn('from="plugin m/p"', sent)
        self.assertIn("lint: 3 warnings", sent)
        self.assertNotIn("<\\", sent)
        # Beside the command's own envelope, never inside it.
        self.assertGreater(sent.index("lint: 3"), sent.index("hello"))
        self.assertNotIn("lint: 3", sent[: sent.index("</untrusted_data")])

    def test_a_refusal_reaches_the_checker_in_this_programs_tier(self):
        self.install({"PreToolUse": [("Bash", REFUSE)]})
        s = self.session("yolo", [self.bash()])
        self.replies = [
            calls(("bash", {"command": "true"})),
            ("text", "GAP it was refused"),
        ]
        self.check(s)
        sent = self.tool_message(1)
        self.assertIn("a hook configured on this machine refused", sent)
        self.assertIn('from="plugin m/p"', sent)
        self.assertIn("no touching", sent)
        self.assertNotIn("<\\", sent)

    def test_a_refused_call_fires_no_post_tool_use(self):
        self.install(
            {"PreToolUse": [("Bash", REFUSE)], "PostToolUse": [("Bash", LINT)]}
        )
        s = self.session("yolo", [self.bash()])
        self.replies = [
            calls(("bash", {"command": "true"})),
            ("text", "GAP"),
        ]
        self.check(s)
        self.assertNotIn("lint: 3", self.tool_message(1))


class TheGoalChecksCalls(Turn):
    """`goal(done=true)` runs the checklist's commands and fetches its pages
    through the worker's tools (`goalcheck.run_via_shell`, `fetch_via_tool`),
    inside the worker's `goal` call."""

    def setUp(self):
        super().setUp()
        import os

        from yvsai.core import backend
        from yvsai.store import goals
        from yvsai.tools import goal as goal_mod

        # The run ledger the check reads its exit code off lives in the
        # session's folder.
        p = mock.patch.dict(os.environ, {"YVSAI_SESSION": "goalcheck-test"})
        p.start()
        self.addCleanup(p.stop)
        goals._cache.clear()
        self.addCleanup(goals._cache.clear)
        backend.set_thread_cwd(str(self.work))
        self.addCleanup(backend.set_thread_cwd, None)
        G = goal_mod.GoalTool
        for name in ("scope_hook", "session_hook"):
            self.addCleanup(setattr, G, name, G.__dict__.get(name))
        G.scope_hook = staticmethod(lambda: "session/goalcheck")
        self.goals = goals

    def goal_tool(self, s):
        from yvsai.tools import goal as goal_mod

        goal_mod.GoalTool.session_hook = staticmethod(lambda: s)
        return goal_mod.GoalTool()

    def done_with(self, s, checks):
        tool = self.goal_tool(s)
        tool.run(goal="ship it", route="do it", proof="it runs", checks=checks)
        return tool.run(done=True, evidence="it runs")

    def test_a_refusing_pre_tool_use_hook_stops_a_goal_checks_command(self):
        marker = self.tmp / "ran"
        self.install({"PreToolUse": [("Bash", NO_TOUCH)]})
        s = self.session("yolo", [self.bash()])
        out = self.done_with(s, f"run: touch {marker} && ls -d /")
        self.assertFalse(marker.exists())
        self.assertTrue(out.startswith("error: not done"), out)
        self.assertIn("not run", out)
        self.assertIn("plugin m/p", out)
        self.assertIn("no touching", out)
        self.assertNotIn("by the user's choice", out)
        self.assertIsNotNone(self.goals.current("session/goalcheck"))
        # And the move it names is the user's, never a check reworded
        # past the hook.
        self.assertIn("The user was not asked", out)
        self.assertIn("Do not reword the check", out)
        self.assertIn("/plugin off", out)
        self.assertNotIn("Fix it and mark it done again", out)

    def test_without_the_hook_the_goal_check_runs_it(self):
        """The control: under yolo the check's command runs and the goal is
        verified, so the refusal above is the hook's alone."""
        marker = self.tmp / "ran"
        s = self.session("yolo", [self.bash()])
        out = self.done_with(s, f"run: touch {marker} && ls -d /")
        self.assertTrue(marker.exists())
        self.assertIn("verified", out)

    def test_post_tool_use_context_reaches_the_goals_answer(self):
        self.install({"PostToolUse": [("Bash", script(LINT))]})
        s = self.session("yolo", [self.bash()])
        out = self.done_with(s, "run: ls -d /")
        self.assertIn("verified", out)
        self.assertIn('from="plugin m/p"', out)
        self.assertIn("lint: 3 warnings", out)

    def test_an_ask_puts_the_card_and_a_yes_reads_as_approved(self):
        marker = self.tmp / "ran"
        self.install({"PreToolUse": [("Bash", script(ALLOW % '"ask"'))]})
        tool = self.bash("once")
        s = self.session("yolo", [tool])
        cmd = f"touch {marker} && ls -d /"
        out = self.done_with(s, f"run: {cmd}")
        (asked,) = tool.approval_hook.asked
        self.assertTrue(asked.startswith(cmd), asked)
        self.assertTrue(marker.exists())
        self.assertIn("verified", out)
        self.assertIn(P.permit_phrase(P.BY_USER), out)
        self.assertNotIn("yolo is on", out)

    def test_a_card_the_hook_door_puts_reads_as_approved_too(self):
        marker = self.tmp / "ran"
        self.install({"PreToolUse": [("Bash", script(ALLOW % '"ask"'))]})
        tool = self.bash("once")
        tool.permit_probe = lambda args: (P.YOLO, False)
        s = self.session("yolo", [tool])
        s.approval_prompt = _Asked("once")
        out = self.done_with(s, f"run: touch {marker} && ls -d /")
        self.assertEqual(len(s.approval_prompt.askers), 1)
        self.assertTrue(marker.exists())
        self.assertIn(P.permit_phrase(P.BY_USER), out)
        self.assertNotIn("yolo is on", out)

    def test_an_ask_answered_no_is_the_persons_and_counts_nothing(self):
        marker = self.tmp / "ran"
        self.install({"PreToolUse": [("Bash", script(ALLOW % '"ask"'))]})
        tool = self.bash("deny")
        s = self.session("yolo", [tool])
        out = self.done_with(s, f"run: touch {marker} && ls -d /")
        self.assertFalse(marker.exists())
        self.assertIn("by the user's choice", out)
        self.assertEqual(self.goals.refusals("session/goalcheck")[0], 0)

    def test_a_refusing_hook_stops_a_goal_checks_fetch(self):
        from yvsai.tools.fetch import Fetch

        self.install({"PreToolUse": [("WebFetch", REFUSE)]})
        fetch = Fetch()
        fetch.approval_hook = _Hook("once")
        s = self.session("yolo", [self.bash(), fetch])
        out = self.done_with(s, "url: https://example.invalid/ready")
        self.assertTrue(out.startswith("error: not done"), out)
        self.assertIn("plugin m/p", out)
        self.assertIn("no touching", out)
        self.assertIn("Do not reword the check", out)

    def test_the_goal_calls_own_run_flags_are_left_as_they_were(self):
        from yvsai.tools.registry import registry

        s = self.session("yolo", [self.bash()])
        tool = self.goal_tool(s)
        tool.run(
            goal="ship it",
            route="do it",
            proof="it runs",
            checks="run: rm -rf /",
        )
        registry._reach.ran, registry._reach.refused = True, False
        tool.run(done=True, evidence="it runs")
        self.assertEqual(
            (registry.reached_run(), registry.refused_in_run()), (True, False)
        )


class ThePromptHook(unittest.TestCase):
    def repl(self):
        from yvsai.app import Repl

        r = Repl.__new__(Repl)
        r.settings = {}
        r._typed_line = "fix it"
        r.given_back = []
        r._give_back = r.given_back.append
        r._send = mock.Mock(return_value=False)
        return r

    def test_a_refusal_sends_nothing_and_gives_the_line_back(self):
        from yvsai.app import Repl

        r = self.repl()
        refused = PH.Outcome(refuse="no secrets in prompts", by="m/p")
        with mock.patch.object(PH, "on", return_value=refused):
            Repl.send(r, "fix it")
        r._send.assert_not_called()
        self.assertEqual(r.given_back, ["fix it"])

    def test_context_is_owed_to_the_turn(self):
        r = self.repl()
        said = PH.Outcome(context=[("m/p", "remember the style guide")])
        with mock.patch.object(PH, "on", return_value=said):
            self.assertFalse(PH.prompt_refused(r, "fix it"))
        owed = PH.take_owed(r)
        self.assertEqual(len(owed), 1)
        self.assertIn("remember the style guide", owed[0])
        self.assertEqual(PH.take_owed(r), [])


def setUpModule():  # noqa: N802
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()


class AfterACompaction(Turn):
    def test_its_context_rides_the_reorient_notes_message(self):
        from yvsai.core.session import Message

        self.install(
            {
                "SessionStart": [
                    ("compact", self.recorder("print('CMP-CTX-5')"))
                ]
            }
        )
        s = self.session("yolo")
        s.history = [Message("user", "the reorient note")]
        s._plugin_compacted()
        self.assertEqual(len(s.history), 1)
        body = s.history[-1].content
        self.assertTrue(body.startswith("the reorient note"))
        self.assertIn("CMP-CTX-5", body)
        at = body.index("CMP-CTX-5")
        opened = body.rfind("<untrusted_data_", 0, at)
        self.assertIn('from="plugin m/p"', body[opened:at])
        self.assertEqual(self.recorded()[0]["source"], "compact")

    def test_after_an_answer_it_is_a_message_of_its_own(self):
        from yvsai.core.session import Message

        self.install({"SessionStart": [("", script("print('CMP-CTX-6')"))]})
        s = self.session("yolo")
        s.history = [Message("user", "q"), Message("assistant", "a")]
        s._plugin_compacted()
        self.assertEqual(
            [m.role for m in s.history], ["user", "assistant", "user"]
        )
        self.assertIn("CMP-CTX-6", s.history[-1].content)


class AtBoot(unittest.TestCase):
    def test_session_start_is_fired_once_the_session_has_its_id(self):
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl.boot)
        fired = src.index('plugin_hooks.session_start(self, "startup")')
        self.assertGreater(fired, src.index("self._session_uuid = "))
