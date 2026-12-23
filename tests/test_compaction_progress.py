"""Compaction shows the progress it can measure, on every backend."""

from __future__ import annotations

import http.server
import json
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import compaction as comp  # noqa: E402
from yvsai.core.client import Message  # noqa: E402
from yvsai.ui import render  # noqa: E402

BUDGET = comp.SUMMARY_BUDGET


class _Op(unittest.TestCase):
    """A compaction in progress, driven through render's own hooks."""

    def setUp(self):
        render.compacting_begin(turns=40, before=90_000, budget=BUDGET)
        self.addCleanup(render.compacting_end)

    def progress(self, now=None):
        return render.compacting_progress(now)


class BeforeAnyCallNothingIsClaimed(_Op):
    def test_no_call_yet_is_zero_and_zero(self):
        self.assertEqual(self.progress(), (0.0, 0.0))

    def test_a_call_with_no_signal_is_still_zero(self):
        # Hosted, no estimate: the head pulses, as before.
        render.compacting_call_begin(1, 1, now=100.0)
        self.assertEqual(self.progress(now=130.0), (0.0, 0.0))


class ThePromptHalfIsMeasuredWhereTheServerReportsIt(_Op):
    def test_llama_prompt_progress_fills_the_first_half(self):
        render.compacting_call_begin(1, 1, now=0.0)
        render.compacting_prompt(4_000, 8_000)
        solid, hatched = self.progress(now=5.0)
        self.assertAlmostEqual(solid, 0.25)
        self.assertEqual(hatched, 0.0)

    def test_the_prompt_alone_never_passes_the_half(self):
        render.compacting_call_begin(1, 1, now=0.0)
        render.compacting_prompt(9_000, 8_000)
        solid, _ = self.progress(now=5.0)
        self.assertAlmostEqual(solid, 0.5)


class TheHostedWaitIsAnEstimateAndLooksLikeOne(_Op):
    def test_it_advances_on_the_clock_hatched(self):
        render.compacting_call_begin(1, 1, now=0.0, expect_ttft=10.0)
        solid, hatched = self.progress(now=4.0)
        self.assertEqual(solid, 0.0)
        self.assertAlmostEqual(hatched, 0.5 * 0.4)

    def test_it_stops_short_of_the_half(self):
        render.compacting_call_begin(1, 1, now=0.0, expect_ttft=10.0)
        _, hatched = self.progress(now=60.0)
        self.assertLess(hatched, 0.5)
        self.assertAlmostEqual(hatched, 0.5 * 0.9)

    def test_the_first_token_makes_it_exact(self):
        render.compacting_call_begin(1, 1, now=0.0, expect_ttft=10.0)
        render.compacting_token()
        solid, hatched = self.progress(now=4.0)
        self.assertEqual(hatched, 0.0)
        self.assertGreaterEqual(solid, 0.5)

    def test_a_reported_prompt_beats_the_estimate(self):
        render.compacting_call_begin(1, 1, now=0.0, expect_ttft=10.0)
        render.compacting_prompt(2_000, 8_000)
        solid, hatched = self.progress(now=4.0)
        self.assertEqual(hatched, 0.0)
        self.assertAlmostEqual(solid, 0.5 * 0.25)


class TheSummaryHalfCountsEveryToken(_Op):
    def test_tokens_fill_the_second_half(self):
        render.compacting_call_begin(1, 1, now=0.0)
        for _ in range(BUDGET // 2):
            render.compacting_token()
        solid, _ = self.progress(now=1.0)
        self.assertAlmostEqual(solid, 0.5 + 0.25)

    def test_reasoning_tokens_count_too(self):
        render.compacting_call_begin(1, 1, now=0.0)
        render.compacting_token(BUDGET // 4)
        solid, _ = self.progress(now=1.0)
        self.assertAlmostEqual(solid, 0.5 + 0.125)

    def test_it_never_reaches_the_end(self):
        # A summary that finishes early stops short of its budget; the
        # veil in the transcript is what completes the image.
        render.compacting_call_begin(1, 1, now=0.0)
        render.compacting_token(10 * BUDGET)
        solid, hatched = self.progress(now=1.0)
        self.assertLessEqual(solid + hatched, 0.98)
        self.assertGreater(solid, 0.9)


class TheStagesDivideTheWhole(_Op):
    def test_the_second_of_three_starts_a_third_in(self):
        render.compacting_call_begin(2, 3, now=0.0)
        solid, _ = self.progress(now=0.0)
        self.assertAlmostEqual(solid, 1 / 3)

    def test_a_call_fills_only_its_own_share(self):
        render.compacting_call_begin(2, 3, now=0.0)
        render.compacting_token(BUDGET)
        solid, _ = self.progress(now=0.0)
        # done 1/3, plus this call's whole (0.5 + 0.5·0.98) over 3
        self.assertAlmostEqual(solid, (1 + 0.5 + 0.49) / 3)

    def test_the_label_knows_the_stage(self):
        render.compacting_call_begin(2, 3, now=0.0)
        c = render.compacting()
        self.assertEqual((c["call"], c["calls"]), (2, 3))


class TheFogDrawsTwoTextures(unittest.TestCase):
    def test_measured_is_solid_and_the_estimate_is_hatched(self):
        rule = render.fog_rule(40, 0.25, 0.25, 0)
        self.assertEqual(rule[:20], "▓" * 10 + "▒" * 9 + "░")
        self.assertEqual(rule[20:], "─" * 20)

    def test_solid_alone_ends_in_the_gradient(self):
        rule = render.fog_rule(40, 0.5, 0.0, 0)
        self.assertTrue(rule.startswith("▓"))
        self.assertIn("▒░", rule)
        self.assertEqual(len(rule), 40)

    def test_nothing_known_pulses_in_place(self):
        lens = {
            len(render.fog_rule(40, 0, 0, f).rstrip("─")) for f in range(9)
        }
        self.assertEqual(lens, {1})
        self.assertEqual(
            len({render.fog_rule(40, 0, 0, f)[0] for f in range(3)}), 3
        )

    def test_it_never_fills_the_row(self):
        for solid, hatched in ((0.98, 0.0), (0.5, 0.48), (0.0, 0.45)):
            with self.subTest(solid=solid, hatched=hatched):
                self.assertIn("─", render.fog_rule(40, solid, hatched, 0))


# -- the summariser says which call this is ---------------------------------


class _Recorder:
    def __init__(self):
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return f"SUMMARY-{len(self.prompts)}"


def _history(n_msgs: int, chars: int = 3000) -> list[Message]:
    out = [Message("user", "start"), Message("assistant", "ok")]
    for i in range(n_msgs):
        out.append(Message("assistant", f"turn {i} " + "x" * chars))
        out.append(Message("user", f"reply {i} " + "y" * chars))
    out.append(Message("user", "and now?"))
    out.append(Message("assistant", "here"))
    return out


class TheStagesAreNamedBeforeEachCall(unittest.TestCase):
    def test_one_slice_is_call_one_of_one(self):
        stages = []
        comp.compact(
            _history(6),
            summarize=_Recorder(),
            ctx_limit=32768,
            on_stage=lambda i, n: stages.append((i, n)),
        )
        self.assertEqual(stages, [(1, 1)])

    def test_many_slices_count_the_fold(self):
        stages = []
        rec = _Recorder()
        comp.compact(
            _history(300),
            summarize=rec,
            ctx_limit=32768,
            on_stage=lambda i, n: stages.append((i, n)),
        )
        n = len(rec.prompts)
        self.assertGreater(n, 2)
        self.assertEqual([i for i, _ in stages], list(range(1, n + 1)))
        self.assertEqual({t for _, t in stages}, {n})

    def test_nothing_is_announced_when_nothing_is_called(self):
        stages = []
        comp.compact(
            _history(1),
            summarize=_Recorder(),
            ctx_limit=32768,
            on_stage=lambda i, n: stages.append((i, n)),
        )
        self.assertEqual(stages, [])


# -- the client hands prompt progress and the first token's time up ---------


def _sse(*chunks: dict) -> bytes:
    out = b""
    for c in chunks:
        out += b"data: " + json.dumps(c).encode() + b"\n\n"
    return out + b"data: [DONE]\n\n"


class _Server:
    def __init__(self, body: bytes, delay_first: float = 0.0):
        test_body = body

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                self.rfile.read(n)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(test_body)))
                self.end_headers()
                if delay_first:
                    import time

                    time.sleep(delay_first)
                self.wfile.write(test_body)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(
            target=self.srv.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        ).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.srv.server_port}/v1"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class TheClientReportsPromptProgress(unittest.TestCase):
    def _run(self, body, **kw):
        from yvsai.core.client import ChatClient

        srv = _Server(body, **kw)
        self.addCleanup(srv.close)
        seen = []
        text, stats, _ = ChatClient(srv.url).stream_chat(
            [Message("user", "hi")],
            {"_model_id": "m"},
            on_progress=lambda done, total: seen.append((done, total)),
        )
        return text, stats, seen

    def test_a_prompt_progress_chunk_reaches_the_caller(self):
        body = _sse(
            {
                "choices": [{"index": 0, "delta": {"role": "assistant"}}],
                "prompt_progress": {
                    "total": 8000,
                    "cache": 0,
                    "processed": 2048,
                    "time_ms": 900,
                },
            },
            {
                "choices": [{"index": 0, "delta": {"role": "assistant"}}],
                "prompt_progress": {
                    "total": 8000,
                    "cache": 0,
                    "processed": 8000,
                    "time_ms": 3100,
                },
            },
            {"choices": [{"index": 0, "delta": {"content": "ok"}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        )
        text, _stats, seen = self._run(body)
        self.assertEqual(text, "ok")
        self.assertEqual(seen, [(2048, 8000), (8000, 8000)])

    def test_the_first_tokens_time_is_measured(self):
        body = _sse(
            {"choices": [{"index": 0, "delta": {"reasoning_content": "hm"}}]},
            {"choices": [{"index": 0, "delta": {"content": "ok"}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        )
        _text, stats, _ = self._run(body, delay_first=0.2)
        self.assertGreaterEqual(stats.first_token_s, 0.15)
        self.assertLess(stats.first_token_s, stats.elapsed_s + 0.01)

    def test_no_progress_chunk_means_no_call(self):
        body = _sse(
            {"choices": [{"index": 0, "delta": {"content": "ok"}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        )
        _text, _stats, seen = self._run(body)
        self.assertEqual(seen, [])


class ALocalRequestAsksForPromptProgress(unittest.TestCase):
    def _body(self, **settings):
        from yvsai.core.client import ChatClient

        return ChatClient("http://x/v1").chat_body(
            [Message("user", "hi")], {"think": "off", **settings}
        )

    def test_llama_server_is_asked(self):
        self.assertIs(self._body().get("return_progress"), True)

    def test_a_hosted_provider_is_not(self):
        # Not in the OpenAI shape; a strict host would refuse the
        # field.
        self.assertNotIn(
            "return_progress", self._body(_hosted=True, _model_id="m")
        )


# -- the session estimates the hosted wait from its own turns ---------------


class TheSessionEstimatesTheWait(unittest.TestCase):
    def _session(self):
        from yvsai.core.session import Session

        s = object.__new__(Session)
        s._ttft_rate = 0.0
        return s

    def test_with_no_turn_measured_there_is_no_estimate(self):
        s = self._session()
        self.assertIsNone(s.expect_ttft(32_000))

    def test_a_measured_turn_sets_the_rate(self):
        from yvsai.core.client import Stats

        s = self._session()
        st = Stats()
        st.first_token_s = 2.0
        st.prompt_tokens = 10_000
        s.note_ttft(st)
        # 32,000 chars at CHARS_PER_TOKEN is 10,000 tokens: the same
        # wait.
        chars = int(10_000 * comp.CHARS_PER_TOKEN)
        self.assertAlmostEqual(s.expect_ttft(chars), 2.0, places=2)

    def test_the_rate_is_per_uncached_token(self):
        from yvsai.core.client import Stats

        s = self._session()
        st = Stats()
        st.first_token_s = 2.0
        st.prompt_tokens = 100_000
        st.cached_tokens = 90_000
        s.note_ttft(st)
        chars = int(10_000 * comp.CHARS_PER_TOKEN)
        self.assertAlmostEqual(s.expect_ttft(chars), 2.0, places=2)

    def test_a_fully_cached_turn_teaches_nothing(self):
        from yvsai.core.client import Stats

        s = self._session()
        st = Stats()
        st.first_token_s = 2.0
        st.prompt_tokens = 10_000
        s.note_ttft(st)
        cached = Stats()
        cached.first_token_s = 0.3
        cached.prompt_tokens = 10_000
        cached.cached_tokens = 10_000
        s.note_ttft(cached)
        chars = int(10_000 * comp.CHARS_PER_TOKEN)
        self.assertAlmostEqual(s.expect_ttft(chars), 2.0, places=2)

    def test_the_compaction_call_calibrates_the_next(self):
        # The summary request is the one fully uncached prompt a
        # session sends, so it is the best measurement of the next
        # one's wait.
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session.do_compact)
        self.assertIn("self.note_ttft(", src)

    def test_an_unmeasured_turn_changes_nothing(self):
        from yvsai.core.client import Stats

        s = self._session()
        st = Stats()
        st.first_token_s = 2.0
        st.prompt_tokens = 10_000
        s.note_ttft(st)
        empty = Stats()  # a failed request: no prompt count, no first token
        s.note_ttft(empty)
        self.assertIsNotNone(s.expect_ttft(1000))


if __name__ == "__main__":
    unittest.main()
