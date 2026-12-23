"""How many tokens a reply may have, and what happens when it runs out."""

from __future__ import annotations

import unittest

from yvsai.core.client import ChatClient, Message
from yvsai.core.harness import (
    cut_reply_note,
    no_answer_next_step,
    truncation_note,
)
from yvsai.core.params import ALL


class TheCapIsNotOurs(unittest.TestCase):
    def _body(self, settings=None):
        c = ChatClient("http://x/v1")
        return c.chat_body(
            [Message("user", "hi")], {"_model_id": "m", **(settings or {})}
        )

    def test_no_cap_is_sent_by_default(self):
        """Whatever a provider or llama-server allows is the number that
        matches the model."""
        self.assertNotIn("max_tokens", self._body())

    def test_the_default_says_so(self):
        self.assertEqual(ALL["max_tokens"].default, -1)

    def test_a_cap_you_set_is_sent(self):
        self.assertEqual(self._body({"max_tokens": 4096})["max_tokens"], 4096)

    def test_minus_one_is_omitted_not_sent(self):
        """-1 meant unlimited, and llama.cpp reads it that way."""
        self.assertNotIn("max_tokens", self._body({"max_tokens": -1}))


class WhatTheCacheKnOWSAboutTheWindow(unittest.TestCase):
    """A declared window can be wrong; a cache that stops filling cannot."""

    def over(self, **kw):
        from yvsai.core.harness import over_window

        args = {
            "prompt": 32980,
            "cached": 32768,
            "seen_max": 32768,
            "pinned": 2,
        }
        args.update(kw)
        return over_window(**args)

    def test_a_prompt_past_the_high_water_mark_is_over(self):
        self.assertTrue(self.over())

    def test_a_prompt_inside_it_is_not(self):
        self.assertFalse(self.over(prompt=20000, cached=19000))

    def test_a_partial_cache_hit_is_not_evidence(self):
        """The first row above. cached 24064 of a 32950 prompt is an ordinary
        partial hit."""
        self.assertFalse(
            self.over(prompt=32950, cached=24064, seen_max=24064, pinned=1)
        )

    def test_the_first_time_at_a_ceiling_is_a_warming_cache(self):
        """Row two: the mark has just moved to 32768 and been seen once."""
        self.assertFalse(self.over(prompt=32980, pinned=1))

    def test_the_second_time_is_the_ceiling(self):
        self.assertTrue(self.over(prompt=33010, pinned=2))

    def test_nothing_seen_yet_is_never_evidence(self):
        self.assertFalse(self.over(cached=0, seen_max=0))

    def test_it_needs_the_cache_to_have_stopped_growing(self):
        # cached below the mark means this request simply missed; only
        # a cache sitting AT its high-water mark says it cannot go
        # further.
        self.assertFalse(self.over(prompt=40000, cached=10000, seen_max=32768))


class AbsenceOfAFieldIsNotAbsenceOfReasoning(unittest.TestCase):
    """All seven `cut` events in one 8-hour window hit the same sentence."""

    def test_it_never_claims_reasoning_did_not_happen(self):
        said = cut_reply_note(
            "stop", "", ctx_pct=20, reasoning_tokens=0, completion_tokens=400
        )
        self.assertNotIn("reasoning did not consume", said.lower())

    def test_a_spent_completion_with_no_text_says_where_it_went(self):
        # 400 output tokens and not one character of reply.
        said = cut_reply_note(
            "stop", "", ctx_pct=20, reasoning_tokens=0, completion_tokens=400
        )
        self.assertIn("400", said)

    def test_a_reported_reasoning_burn_still_names_it(self):
        said = cut_reply_note(
            "stop",
            "",
            ctx_pct=20,
            reasoning_tokens=8000,
            completion_tokens=8192,
        )
        self.assertIn("reasoning", said.lower())

    def test_one_token_is_a_stop_token_not_a_thought(self):
        """`completion: 1` with no text appeared in 5 of the 7."""
        said = cut_reply_note(
            "stop", "", ctx_pct=20, reasoning_tokens=0, completion_tokens=1
        )
        self.assertIn("stop token", said.lower())
        self.assertNotIn("reasoning", said.lower())


class ThoughtOnlyIsAnObservation(unittest.TestCase):
    def only(self, **kw):
        from yvsai.core.harness import is_thought_only

        args = {
            "reasoning_tokens": 0,
            "completion_tokens": 400,
            "text": "",
            "calls": [],
        }
        args.update(kw)
        return is_thought_only(**args)

    def test_reported_reasoning_still_counts(self):
        self.assertTrue(self.only(reasoning_tokens=300))

    def test_an_unreported_burn_counts_too(self):
        # The whole point: same turn, provider that does not break it
        # out.
        self.assertTrue(self.only(reasoning_tokens=0, completion_tokens=400))

    def test_a_stop_token_alone_does_not(self):
        # Retrying with think:off cannot help a model that emitted one
        # token, and calling it thought-only spends a request saying
        # so.
        self.assertFalse(self.only(completion_tokens=1))
        self.assertFalse(self.only(completion_tokens=0))

    def test_text_or_a_call_is_never_thought_only(self):
        self.assertFalse(self.only(text="an answer"))
        self.assertFalse(self.only(calls=[{"id": "1"}]))


class TheRetryMustNotMakeItWorse(unittest.TestCase):
    """At a full window, re-asking is the one move that cannot work."""

    def test_the_traced_sequence_fires_on_the_third(self):
        from yvsai.core.harness import over_window

        # (prompt, cached) exactly as traced, fed through the same
        # high-water bookkeeping the Repl keeps.
        rows = [(32950, 24064), (32980, 32768), (33010, 32768)]
        seen_max, pinned, verdicts = 0, 0, []
        for prompt, cached in rows:
            if cached > seen_max:
                seen_max, pinned = cached, 1
            elif cached and cached == seen_max:
                pinned += 1
            verdicts.append(over_window(prompt, cached, seen_max, pinned))
        self.assertEqual(verdicts, [False, False, True])

    def test_an_ordinary_growing_session_never_fires(self):
        """The control, and the one that matters: a cache that keeps growing is
        a window with room, however big the prompt gets."""
        from yvsai.core.harness import over_window

        seen_max, pinned = 0, 0
        for i in range(1, 40):
            prompt, cached = i * 1000, i * 900
            if cached > seen_max:
                seen_max, pinned = cached, 1
            elif cached and cached == seen_max:
                pinned += 1
            with self.subTest(prompt=prompt):
                self.assertFalse(over_window(prompt, cached, seen_max, pinned))


if __name__ == "__main__":
    unittest.main()


class WhyTheReplyStopped(unittest.TestCase):
    """finish_reason, which appeared nowhere in the source at all."""

    def _stream(self, chunks):
        import http.server
        import json as _json
        import threading

        from yvsai.core.client import ChatClient, Message

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                self.rfile.read(n)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for c in chunks:
                    self.wfile.write(
                        b"data: " + _json.dumps(c).encode() + b"\n\n"
                    )
                self.wfile.write(b"data: [DONE]\n\n")

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.handle_request, daemon=True).start()
        self.addCleanup(srv.server_close)
        c = ChatClient(f"http://127.0.0.1:{srv.server_port}/v1")
        return c.stream_chat([Message("user", "hi")], {"_model_id": "m"})

    def test_a_normal_finish_is_recorded(self):
        _text, stats, _calls = self._stream(
            [
                {"choices": [{"delta": {"content": "hi"}, "index": 0}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]
        )
        self.assertEqual(stats.finish, "stop")

    def test_hitting_the_limit_is_recorded(self):
        """The shape from the trace: a tool call opened, the stream cut off
        before any arguments arrived."""
        _text, stats, calls = self._stream(
            [
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "c1",
                                        "function": {
                                            "name": "write_file",
                                            "arguments": "",
                                        },
                                    }
                                ]
                            },
                            "index": 0,
                        }
                    ]
                },
                {"choices": [{"delta": {}, "finish_reason": "length"}]},
            ]
        )
        self.assertEqual(stats.finish, "length")
        self.assertEqual(calls[0]["function"]["arguments"], "")

    def test_a_provider_that_sends_none_is_not_a_failure(self):
        _text, stats, _calls = self._stream(
            [{"choices": [{"delta": {"content": "hi"}, "index": 0}]}]
        )
        self.assertEqual(stats.finish, "")


class ATruncatedCallIsNotAMalformedOne(unittest.TestCase):
    """The message that turned a token limit into twelve wasted turns."""

    def _note(self, *a):
        from yvsai.core.harness import truncation_note

        return truncation_note(*a)

    def test_it_names_the_limit_not_the_formatting(self):
        note = self._note("length", "write_file", {})
        self.assertIn("token limit", note)
        self.assertNotIn("top level", note)

    def test_it_says_how_to_get_the_file_written(self):
        """Guidance has to name a mechanism that exists, or it is the same dead
        end in a friendlier voice."""
        note = self._note("length", "write_file", {})
        self.assertIn("append", note)

    def test_a_call_that_arrived_intact_is_left_alone(self):
        """Truncation after a complete call is not that call's problem."""
        self.assertEqual(
            self._note("length", "write_file", {"path": "a", "content": "b"}),
            "",
        )

    def test_a_normal_finish_is_not_a_truncation(self):
        self.assertEqual(self._note("stop", "write_file", {}), "")
        self.assertEqual(self._note("", "write_file", {}), "")

    def test_a_filtered_reply_says_who_stopped_it(self):
        note = self._note("content_filter", "bash", {})
        self.assertIn("provider", note.lower())
        self.assertNotIn("token limit", note)


class TruncationOutranksTheRepeatGuard(unittest.TestCase):
    """Two cut-off calls are not a loop, they are the same non-event twice."""

    def _kind(self, *a):
        from yvsai.core.harness import call_outcome

        return call_outcome(*a)[0]

    def test_a_repeated_truncation_is_still_a_truncation(self):
        self.assertEqual(self._kind("length", "write_file", {}, 0), "cut")
        self.assertEqual(self._kind("length", "write_file", {}, 1), "cut")
        self.assertEqual(self._kind("length", "write_file", {}, 5), "cut")

    def test_a_real_repeat_is_still_a_repeat(self):
        args = {"path": "a", "content": "b"}
        self.assertEqual(self._kind("stop", "write_file", args, 1), "repeat")

    def test_an_ordinary_call_runs(self):
        args = {"path": "a", "content": "b"}
        self.assertEqual(self._kind("stop", "write_file", args, 0), "run")

    def test_a_truncation_is_not_counted_as_a_repeat(self):
        """Counting it would put the call one step from being blocked for a
        loop it is not in."""
        from yvsai.core.harness import call_outcome

        self.assertFalse(call_outcome("length", "write_file", {}, 0)[2])
        self.assertTrue(
            call_outcome("stop", "write_file", {"path": "a"}, 0)[2]
        )


class ATruncatedAnswerIsNotASilentOne(unittest.TestCase):
    """The other half of finish_reason, and the one that got away."""

    def test_hitting_the_cap_says_so(self):
        said = cut_reply_note("length", "")
        self.assertIn("token", said.lower())

    def test_it_names_the_way_out(self):
        # A diagnosis you cannot act on is half a diagnosis.
        self.assertIn("max_tokens", cut_reply_note("length", ""))

    def test_a_filtered_reply_names_the_provider_not_the_cap(self):
        said = cut_reply_note("content_filter", "")
        self.assertIn("provider", said.lower())
        self.assertNotIn("max_tokens", said)

    def test_a_reply_that_finished_says_nothing(self):
        self.assertEqual(cut_reply_note("stop", "an answer"), "")
        self.assertEqual(cut_reply_note("", "an answer"), "")

    def test_an_empty_reply_that_finished_is_not_silent(self):
        self.assertNotEqual(cut_reply_note("stop", ""), "")

    def test_a_partial_answer_is_still_flagged(self):
        self.assertNotEqual(cut_reply_note("length", "half an ans"), "")


class ANoteIsMintedWhenItIsSaid(unittest.TestCase):
    def test_each_note_is_new_and_says_the_same(self):
        from yvsai.core import harness, provenance

        a = no_answer_next_step("stop", [], "", thought_only=True)[1]
        b = no_answer_next_step("stop", [], "", thought_only=True)[1]
        self.assertNotEqual(a, b)
        self.assertEqual(provenance.unharness(a), provenance.unharness(b))
        c = no_answer_next_step("length", [], "half")[1]
        d = no_answer_next_step("length", [], "half")[1]
        self.assertNotEqual(c, d)
        self.assertEqual(provenance.unharness(c), provenance.unharness(d))
        self.assertFalse(hasattr(harness, "THOUGHT_ONLY_NOTE"))
        self.assertFalse(hasattr(harness, "CONTINUE_NOTE"))


class RunningOutOfTokensIsNotRunningOutOfIdeas(unittest.TestCase):
    """`(calls or not text_out)` treated two unrelated things as one."""

    def test_a_truncated_empty_reply_is_reported_not_escalated(self):
        step, said = no_answer_next_step("length", [], "")
        self.assertEqual(step, "cut_empty")
        self.assertIn("nothing ran", said)
        self.assertIn("append", said)
        self.assertNotIn("do not call", said.lower())

    def test_a_spent_tool_budget_still_asks_without_tools(self):
        step, _ = no_answer_next_step("tool_calls", [{"id": "1"}], "")
        self.assertEqual(step, "done")

    def test_a_thought_only_reply_is_asked_again_with_tools(self):
        # The model spent the turn reasoning and never spoke.
        step, _ = no_answer_next_step("stop", [], "", thought_only=True)
        self.assertEqual(step, "thought_only")

    def test_a_cut_reply_with_reasoning_is_not_thought_only(self):
        step, said = no_answer_next_step("length", [], "", thought_only=True)
        self.assertEqual(step, "cut_empty")
        self.assertNotIn("no budget is spent", said)

    def test_a_thought_only_reply_note_does_not_stop_the_model(self):
        _, said = no_answer_next_step("stop", [], "", thought_only=True)
        self.assertNotIn("withheld", said.lower())
        self.assertNotIn("do not call", said.lower())
        self.assertIn("system", said.lower())

    def test_a_refusal_after_reasoning_is_reported_not_re_asked(self):
        # A provider that refuses mid-reasoning ends the stream with
        # content_filter while reasoning tokens have been spent
        step, said = no_answer_next_step(
            "content_filter", [], "", thought_only=True
        )
        self.assertEqual(step, "cut")
        self.assertIn("content_filter", said.lower())

    def test_an_empty_reply_that_was_not_cut_still_asks(self):
        # An empty reply with no tool calls and no text is the
        # empty-response bug. It is now reported, not left silent, so
        # the user sees why nothing happened.
        step, said = no_answer_next_step("stop", [], "")
        self.assertEqual(step, "cut")
        self.assertNotEqual(said, "")

    def test_a_finished_answer_is_left_alone(self):
        self.assertEqual(
            no_answer_next_step("stop", [], "an answer")[0], "done"
        )

    def test_a_partial_answer_cut_at_the_cap_can_be_continued(self):
        # finish=length WITH text and no call: the reply reached the
        # cap mid-answer.
        step, said = no_answer_next_step("length", [], "half an ans")
        self.assertEqual(step, "continue")
        self.assertTrue(said.strip())

    def test_the_continue_note_delegates_the_judgment(self):
        _, said = no_answer_next_step("length", [], "half an ans")
        low = said.lower()
        self.assertIn("cap", low)
        self.assertIn("if", low)  # conditional, not an order to write more
        self.assertTrue("complete" in low or "finished" in low)

    def test_a_bare_finish_is_not_treated_as_a_cut(self):
        # A provider that sends no finish_reason is indistinguishable
        # from a clean end (client.py documents this).
        self.assertEqual(no_answer_next_step("", [], "an answer")[0], "done")

    def test_a_refusal_outranks_a_continuation(self):
        # Same precedence as thought_only: re-asking into a
        # deterministic refusal loops, so content_filter is decided
        # first.
        step, said = no_answer_next_step("content_filter", [], "half an ans")
        self.assertEqual(step, "cut")
        self.assertIn("content_filter", said.lower())

    def test_a_cut_that_made_a_call_is_left_to_the_loop(self):
        # Text plus a tool call cut at the cap is a working turn
        step, _ = no_answer_next_step("length", [{"id": "1"}], "half")
        self.assertEqual(step, "done")

    def test_the_note_is_not_dressed_up_as_the_user(self):
        # With the cap removed the spent-budget case has no escalation
        # note
        _, said = no_answer_next_step("tool_calls", [{"id": "1"}], "")
        self.assertEqual(
            said,
            "",
            "a spent tool budget used to inject a `[System: …]` note. "
            "Removing the note is the point; reintroducing it must be "
            "deliberate.",
        )

    def test_the_note_does_not_hand_the_model_a_refusal(self):
        _, said = no_answer_next_step("tool_calls", [{"id": "1"}], "")
        self.assertNotIn("do not call any more tools", said.lower())


class TheAdviceMatchesTheSetting(unittest.TestCase):
    def test_our_cap_names_our_setting(self):
        said = cut_reply_note("length", "", cap=1024)
        self.assertIn("1024", said)
        self.assertIn("max_tokens", said)

    def test_no_cap_of_ours_blames_the_provider(self):
        said = cut_reply_note("length", "", cap=-1)
        self.assertIn("provider", said.lower())

    def test_and_does_not_tell_you_to_set_what_is_already_set(self):
        said = cut_reply_note("length", "", cap=-1)
        self.assertNotIn("max_tokens -1", said)

    def test_an_unknown_cap_still_says_something_useful(self):
        self.assertIn("token", cut_reply_note("length", "").lower())


class MinusOneMustMeanMoreNotDefault(unittest.TestCase):
    """-1 omits max_tokens entirely, on hosted and local alike."""

    def _body(self, settings, hosted):
        from yvsai.backend.providers import Provider, chat_settings

        c = ChatClient("http://x/v1")
        remote = (
            Provider(name="h", base_url="http://x/v1", model="m")
            if hosted
            else None
        )
        return c.chat_body(
            [Message("user", "hi")], chat_settings(settings, remote)
        )

    def test_hosted_omits_it_at_minus_one(self):
        body = self._body({"max_tokens": -1}, hosted=True)
        self.assertNotIn("max_tokens", body)

    def test_local_still_omits_it(self):
        body = self._body({"max_tokens": -1}, hosted=False)
        self.assertNotIn("max_tokens", body)

    def test_a_number_you_chose_is_still_yours(self):
        self.assertEqual(
            self._body({"max_tokens": 4096}, hosted=True)["max_tokens"], 4096
        )

    def test_and_on_local_too(self):
        self.assertEqual(
            self._body({"max_tokens": 4096}, hosted=False)["max_tokens"], 4096
        )


class TheToolPathGivesTheSameAdviceAsTheTextPath(unittest.TestCase):
    """cut_reply_note learned about the current cap; truncation_note did not."""

    def test_it_names_a_cap_that_exists(self):
        said = truncation_note("length", "subagent_spawn", {}, cap=2048)
        self.assertIn("2048", said)

    def test_and_blames_the_provider_when_none_is_set(self):
        said = truncation_note("length", "subagent_spawn", {}, cap=-1)
        self.assertIn("provider", said.lower())

    def test_it_does_not_tell_you_to_set_what_is_set(self):
        said = truncation_note("length", "subagent_spawn", {}, cap=-1)
        self.assertNotIn("max_tokens -1", said)

    def test_it_still_says_nothing_ran(self):
        said = truncation_note("length", "subagent_spawn", {}, cap=-1)
        self.assertIn("nothing ran", said.lower())

    def test_the_slicing_hint_survives(self):
        said = truncation_note("length", "write_file", {}, cap=1024)
        self.assertIn("append=true", said)
