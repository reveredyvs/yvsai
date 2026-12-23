from __future__ import annotations

import io
import json
import re
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools.registry import Tool as _Tool  # noqa: E402

_ANSI = re.compile(r"\x1b\[[0-9;]*m")

CONTAINERS = ("<system_note", "<untrusted_data", "</system_note")


def _sse(chunks: list[dict]) -> bytes:
    body = b""
    for c in chunks:
        body += b"data: " + json.dumps(c).encode() + b"\n\n"
    return body + b"data: [DONE]\n\n"


def _usage(completion, reasoning=0, prompt=9, cached=0) -> dict:
    u = {"prompt_tokens": prompt, "completion_tokens": completion}
    if reasoning:
        u["completion_tokens_details"] = {"reasoning_tokens": reasoning}
    if cached:
        u["prompt_tokens_details"] = {"cached_tokens": cached}
    return u


def _end(finish: str, usage: dict) -> dict:
    return {
        "choices": [{"delta": {}, "finish_reason": finish, "index": 0}],
        "usage": usage,
    }


def _thinks(text: str) -> list[dict]:
    return [{"choices": [{"delta": {"reasoning_content": text}, "index": 0}]}]


def _says(text: str) -> list[dict]:
    return [
        {"choices": [{"delta": {"content": text}, "index": 0}]},
        _end("stop", _usage(3)),
    ]


def _call(args: str, finish: str = "tool_calls", usage=None) -> list[dict]:
    return [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "c_1",
                                "function": {
                                    "name": "echo_part",
                                    "arguments": args,
                                },
                            }
                        ]
                    },
                    "index": 0,
                }
            ]
        },
        _end(finish, usage or _usage(12)),
    ]


# The ticket's reply: some thought, then the limit, and nothing else.
def CUT(reasoning=4784, completion=32000):
    return _thinks("Planning the whole file in one call.\n") + [
        _end("length", _usage(completion, reasoning))
    ]


CUT_BARE = [_end("length", _usage(150))]

# A genuine thought-only reply: it thought, stopped of its own accord.
THOUGHT = _thinks("Weighing it up.\n") + [_end("stop", _usage(40, 30))]

ANSWER = _says("four")
CALL = _call('{"expression": "part one"}')
# A call the stream cut mid-arguments, which other providers deliver.
TRUNCATED = _call(
    '{"expression": "part o', finish="length", usage=_usage(2000)
)


# The re-ask refused outright: a 400 is final, so nothing waits on it.
REFUSED = "refused"


def _route(msgs: list[dict]) -> str:
    last = msgs[-1] if msgs else {}
    text = json.dumps(last)
    if 'kind=\\"cut_empty\\"' in text:
        return "cut_empty"
    if 'kind=\\"thought_only\\"' in text:
        return "thought_only"
    if last.get("role") == "tool":
        return "tool"
    return "first"


def _stub(script: dict, seen: list):
    class _H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                body = {}
            msgs = body.get("messages") or []
            route = _route(msgs)
            seen.append((route, body))
            chunks = script.get(route, ANSWER)
            if chunks == REFUSED:
                body = b'{"error": {"message": "bad request"}}'
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(_sse(chunks))

        def log_message(self, *a):
            """Silence."""

    return _H


class _Echo(_Tool):
    """A tool with no side effects, so a call the retry makes can be seen to
    run."""

    name = "echo_part"
    description = "Echo a part back. For tests."
    read_only = True
    parameters = {
        "type": "object",
        "properties": {"expression": {"type": "string", "description": "x"}},
        "required": ["expression"],
    }
    ran: list = []

    def run(self, expression: str = "") -> str:
        _Echo.ran.append(expression)
        return f"ok: {expression}"


class _Turn(unittest.TestCase):
    def setUp(self):
        from yvsai.core import apierr
        from yvsai.tools.registry import registry

        apierr.note_answered()
        self.addCleanup(apierr.note_answered)
        had = dict(registry.tools)
        was_on = registry.tools_enabled
        registry.tools_enabled = True
        registry.add_tool(_Echo())
        _Echo.ran = []

        def restore():
            registry.tools.clear()
            registry.tools.update(had)
            registry.tools_enabled = was_on

        self.addCleanup(restore)

    def run_turn(self, script: dict, settings=None, before=None):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.ui import render

        seen: list = []
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _stub(script, seen))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        buf = io.StringIO()
        prev = render._sink
        render.set_sink(buf)
        self.addCleanup(render.set_sink, prev)

        s = Session()
        s.settings.update(settings or {})
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        if before:
            before(s)
        s._send("write the report")
        self.session, self.seen = s, seen
        # Wrapped at the sink's width, so a phrase is read with its
        # breaks folded back into spaces.
        self.screen = " ".join(_ANSI.sub("", buf.getvalue()).split())
        return s

    def turns(self) -> list[str]:
        """The routes of the requests the turn made, in order."""
        return [r for r, b in self.seen if b.get("messages")]

    def last_user(self, i: int) -> str:
        msgs = [b for _r, b in self.seen if b.get("messages")][i]["messages"]
        users = [m for m in msgs if m.get("role") == "user"]
        return json.dumps(users[-1]) if users else ""

    def no_container_on_screen(self):
        for c in CONTAINERS:
            self.assertNotIn(c, self.screen)


class ACutReplyIsAskedOnceForParts(_Turn):
    def test_the_retry_carries_the_cut_note_not_the_thought_note(self):
        self.run_turn({"first": CUT(), "cut_empty": ANSWER})
        self.assertEqual(self.turns(), ["first", "cut_empty"])
        retry = self.last_user(1)
        self.assertIn('kind=\\"cut_empty\\"', retry)
        self.assertNotIn('kind=\\"thought_only\\"', retry)

    def test_the_note_says_what_was_observed(self):
        self.run_turn({"first": CUT(), "cut_empty": ANSWER})
        retry = self.last_user(1)
        self.assertIn("32,000", retry)
        self.assertIn("append", retry)
        self.assertNotIn("no budget is spent", retry)

    def test_an_answer_after_the_retry_is_shown_with_no_warning(self):
        s = self.run_turn({"first": CUT(), "cut_empty": ANSWER})
        self.assertIn("four", self.screen)
        self.assertNotIn("output limit", self.screen)
        self.no_container_on_screen()
        answers = [m.content for m in s.history if m.role == "assistant"]
        self.assertEqual(answers, ["four"])

    def test_nothing_is_said_while_it_retries_even_with_no_reasoning(self):
        """`_turn` went quiet only when reasoning was spent, so this printed
        the cut note on the first attempt."""
        self.run_turn({"first": CUT_BARE, "cut_empty": ANSWER})
        self.assertEqual(self.turns(), ["first", "cut_empty"])
        self.assertNotIn("output limit", self.screen)
        self.assertIn("four", self.screen)

    def test_cut_twice_is_a_plain_warning_that_names_the_setting(self):
        self.run_turn({"first": CUT(), "cut_empty": CUT()})
        self.assertEqual(self.turns(), ["first", "cut_empty"])
        self.no_container_on_screen()
        self.assertIn("/set max_tokens 64000", self.screen)
        self.assertIn("twice", self.screen)
        self.assertIn("nothing ran", self.screen)

    def test_cut_twice_with_a_cap_set_names_a_higher_one(self):
        self.run_turn(
            {
                "first": CUT(completion=16000),
                "cut_empty": CUT(completion=16000),
            },
            settings={"max_tokens": 16000},
        )
        self.assertIn("/set max_tokens 32000", self.screen)
        self.no_container_on_screen()

    def test_a_call_the_retry_makes_is_run(self):
        s = self.run_turn({"first": CUT(), "cut_empty": CALL, "tool": ANSWER})
        self.assertEqual(_Echo.ran, ["part one"])
        self.assertEqual(self.turns(), ["first", "cut_empty", "tool"])
        self.assertIn("four", self.screen)
        self.no_container_on_screen()
        # The note the call answered is in the history the next round
        # is built from, so the model reads why it wrote in parts.
        notes = [
            m
            for m in s.history
            if m.role == "user" and 'kind="cut_empty"' in str(m.content)
        ]
        self.assertEqual(len(notes), 1)

    def test_a_round_cut_mid_turn_is_asked_once_too(self):
        self.run_turn({"first": CALL, "tool": CUT(), "cut_empty": ANSWER})
        self.assertEqual(self.turns(), ["first", "tool", "cut_empty"])
        self.assertEqual(_Echo.ran, ["part one"])
        self.assertIn("four", self.screen)
        self.assertNotIn("output limit", self.screen)

    def test_a_re_ask_that_raises_says_so_once_and_ends(self):
        s = self.run_turn({"first": CUT(), "cut_empty": REFUSED})
        self.assertEqual(self.turns(), ["first", "cut_empty"])
        self.no_container_on_screen()
        self.assertIn("400", self.screen)
        self.assertNotIn("output limit", self.screen)
        self.assertFalse(
            any('kind="cut_empty"' in str(m.content) for m in s.history)
        )

    def test_a_failed_retry_leaves_no_note_in_history(self):
        s = self.run_turn({"first": CUT(), "cut_empty": CUT()})
        self.assertFalse(
            any('kind="cut_empty"' in str(m.content) for m in s.history)
        )


class AThoughtOnlyReplyIsUnchanged(_Turn):
    def test_it_keeps_its_own_note(self):
        self.run_turn({"first": THOUGHT, "thought_only": ANSWER})
        self.assertEqual(self.turns(), ["first", "thought_only"])
        self.assertIn('kind=\\"thought_only\\"', self.last_user(1))
        self.assertIn("four", self.screen)

    def test_twice_is_a_plain_warning_not_the_note(self):
        self.run_turn({"first": THOUGHT, "thought_only": THOUGHT})
        self.no_container_on_screen()
        self.assertNotIn("no budget is spent", self.screen)
        self.assertIn("empty reply", self.screen)

    def test_a_call_the_retry_makes_is_run(self):
        self.run_turn({"first": THOUGHT, "thought_only": CALL, "tool": ANSWER})
        self.assertEqual(_Echo.ran, ["part one"])


class ATruncatedCallKeepsItsPath(_Turn):
    def test_a_call_with_part_of_its_arguments_is_not_a_cut_empty(self):
        s = self.run_turn({"first": TRUNCATED, "tool": ANSWER})
        self.assertNotIn("cut_empty", self.turns())
        self.assertEqual(_Echo.ran, [])
        results = [m.content for m in s.history if m.role == "tool"]
        self.assertTrue(results)
        self.assertIn("limit", " ".join(map(str, results)))


class NoBranchPrintsAModelNote(_Turn):
    """Every way a turn ends with no answer, read off the screen."""

    def test_over_the_window(self):
        def pinned(s):
            s._max_cached, s._cache_pinned = 100, 5

        first = _thinks("x\n") + [
            _end("stop", _usage(40, 30, prompt=500, cached=100))
        ]
        self.run_turn({"first": first}, before=pinned)
        self.assertEqual(self.turns(), ["first"])
        self.assertIn("/compact", self.screen)
        self.no_container_on_screen()

    def test_a_run_of_empties_stops_asking(self):
        from yvsai.core import apierr

        def streak(_s):
            for _ in range(apierr.EMPTY_LIMIT - 1):
                apierr.note_empty(1)

        self.run_turn({"first": CUT()}, before=streak)
        self.assertEqual(self.turns(), ["first"])
        self.assertIn("not retrying", self.screen)
        self.no_container_on_screen()

    def test_a_refusal(self):
        first = _thinks("x\n") + [_end("content_filter", _usage(40, 30))]
        self.run_turn({"first": first})
        self.assertEqual(self.turns(), ["first"])
        self.assertIn("content_filter", self.screen)
        self.no_container_on_screen()

    def test_a_stop_token_alone(self):
        self.run_turn({"first": [_end("stop", _usage(1))]})
        self.assertIn("empty reply", self.screen)
        self.no_container_on_screen()

    def test_cut_and_thought_only_twice(self):
        for first, again, route in (
            (CUT(), CUT(), "cut_empty"),
            (CUT_BARE, CUT_BARE, "cut_empty"),
            (THOUGHT, THOUGHT, "thought_only"),
        ):
            with self.subTest(route=route):
                self.run_turn({"first": first, route: again})
                self.no_container_on_screen()
                self.assertTrue(self.screen.strip())


class TheModelsNote(unittest.TestCase):
    """The note's words, held to what was observed."""

    def note(self, **kw):
        from yvsai.core.harness import cut_empty_note

        args = {"completion_tokens": 32000, "reasoning_tokens": 4784}
        args.update(kw)
        return cut_empty_note(**args)

    def test_it_is_a_container(self):
        self.assertIn('kind="cut_empty"', self.note())

    def test_it_names_whose_limit(self):
        self.assertIn("the provider's own", self.note(cap=-1))
        self.assertIn("max_tokens set here", self.note(cap=32000))

    def test_a_counted_gap_is_read_as_a_call(self):
        self.assertIn("tool call", self.note(counted=True))
        self.assertIn("does not arrive", self.note(counted=True))

    def test_an_estimated_split_claims_no_call(self):
        """Reasoning estimated from streamed text reads far low when the stream
        carried a summary, so the gap is not evidence of a call."""
        self.assertNotIn("most likely", self.note(counted=False))

    def test_a_reply_that_was_mostly_reasoning_claims_no_call(self):
        self.assertNotIn(
            "most likely",
            self.note(
                completion_tokens=32000, reasoning_tokens=30000, counted=True
            ),
        )

    def test_its_longest_form_fits_the_note_budget(self):
        from yvsai.core import provenance

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_injections_found import LIMIT

        body = provenance.unharness(
            self.note(
                completion_tokens=128000,
                reasoning_tokens=64000,
                cap=128000,
                counted=True,
            )
        )
        self.assertLessEqual(len("[System: " + body + "]"), LIMIT)

    def test_a_cap_the_reply_stopped_below_is_not_the_limit(self):
        """A provider that clamps under the cap set here: the reply met the
        provider's ceiling, so naming the cap would be false."""
        note = self.note(completion_tokens=32000, cap=64000)
        self.assertIn("32,000", note)
        self.assertIn("the provider's own", note)
        self.assertNotIn("64,000", note)

    def test_it_asks_for_parts(self):
        self.assertIn("write_file", self.note())
        self.assertIn("append", self.note())


class TheWarning(unittest.TestCase):
    def warn(self, **kw):
        from yvsai.core.harness import no_answer_warning

        args = {"step": "cut_empty", "finish": "length", "twice": True}
        args.update(kw)
        return no_answer_warning(**args)

    def test_no_cap_names_double_the_providers_limit(self):
        w = self.warn(cap=-1, completion_tokens=32000)
        self.assertIn("/set max_tokens 64000", w)
        self.assertIn("twice", w)

    def test_a_cap_that_was_hit_names_double_it(self):
        w = self.warn(cap=16000, completion_tokens=16000)
        self.assertIn("/set max_tokens 32000", w)

    def test_a_cap_above_the_providers_ceiling_is_not_raised_again(self):
        w = self.warn(cap=64000, completion_tokens=32000)
        self.assertIn("32,000", w)
        self.assertNotIn("/set max_tokens 128000", w)
        self.assertIn("will not", w)

    def test_said_once_where_the_re_ask_never_reached_it(self):
        self.assertNotIn(
            "twice", self.warn(cap=-1, completion_tokens=32000, twice=False)
        )

    def test_it_is_plain_text(self):
        for kw in (
            {"cap": -1, "completion_tokens": 32000},
            {"step": "thought_only", "finish": "stop"},
        ):
            with self.subTest(**kw):
                w = self.warn(**kw)
                for c in CONTAINERS:
                    self.assertNotIn(c, w)


class TheLadder(unittest.TestCase):
    def step(self, finish, text="", calls=(), thought_only=False):
        from yvsai.core.harness import no_answer_next_step

        return no_answer_next_step(
            finish,
            list(calls),
            text,
            thought_only=thought_only,
            reasoning_tokens=4784,
            completion_tokens=32000,
            cap=-1,
        )[0]

    def test_a_cut_with_nothing_is_decided_before_thought_only(self):
        self.assertEqual(self.step("length", thought_only=True), "cut_empty")

    def test_a_cut_with_no_reasoning_too(self):
        self.assertEqual(self.step("length"), "cut_empty")

    def test_a_refusal_still_outranks_both(self):
        self.assertEqual(self.step("content_filter", thought_only=True), "cut")

    def test_a_thought_that_stopped_is_still_thought_only(self):
        self.assertEqual(self.step("stop", thought_only=True), "thought_only")

    def test_a_cut_with_prose_still_continues(self):
        self.assertEqual(self.step("length", text="part one"), "continue")


class TheCutNoteNoLongerSaysTheCapCannotHelp(unittest.TestCase):
    def test_no_cap_set_names_the_setting_that_raises_it(self):
        from yvsai.core.harness import cut_reply_note

        note = cut_reply_note("length", "some text", cap=-1)
        self.assertIn("own output limit", note)
        self.assertNotIn("will not help", note)
        self.assertIn("/set max_tokens", note)
        self.assertNotIn("-1", note)


if __name__ == "__main__":
    unittest.main()
