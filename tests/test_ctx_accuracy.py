"""The context bar anchors on what the provider counted."""

from __future__ import annotations

import unittest

from yvsai.core import compaction as comp
from yvsai.core.client import Message


def _msgs(n: int, size: int = 400) -> list[Message]:
    return [Message("user", "x" * size) for _ in range(n)]


class AnchoredCount(unittest.TestCase):
    def test_with_no_measurement_it_is_the_plain_estimate(self):
        h = _msgs(10)
        self.assertEqual(
            comp.anchored_tokens(0, 0, h), comp.messages_tokens(h)
        )

    def test_a_measurement_covering_the_whole_history_is_used_as_is(self):
        h = _msgs(10)
        self.assertEqual(comp.anchored_tokens(50_000, len(h), h), 50_000)

    def test_messages_since_the_measurement_are_added(self):
        h = _msgs(12)
        tail = comp.messages_tokens(h[10:])
        self.assertEqual(comp.anchored_tokens(50_000, 10, h), 50_000 + tail)

    def test_the_anchor_beats_an_estimate_that_is_far_too_low(self):
        """The whole point."""
        h = _msgs(10, size=40)
        self.assertLess(comp.messages_tokens(h), 1_000)
        self.assertGreater(comp.anchored_tokens(900_000, 10, h), 899_000)

    def test_a_shorter_history_than_the_anchor_falls_back(self):
        """Compaction rewrites the list, so the watermark can point past the
        end."""
        h = _msgs(3)
        self.assertEqual(
            comp.anchored_tokens(900_000, 99, h), comp.messages_tokens(h)
        )

    def test_a_negative_or_absurd_anchor_is_ignored(self):
        h = _msgs(5)
        for bad in (-1, -900_000):
            self.assertEqual(
                comp.anchored_tokens(bad, 2, h), comp.messages_tokens(h)
            )


class TheEstimatorIsHonestAboutCode(unittest.TestCase):
    def test_the_ratio_is_not_the_prose_figure(self):
        """Whatever the constant is, it must not be the one that failed."""
        self.assertLess(comp.CHARS_PER_TOKEN, 4.0)

    def test_it_is_not_so_low_that_prose_reads_as_full(self):
        """Overcounting by half would fire compaction on a conversation with
        room to spare, which is its own bug."""
        self.assertGreaterEqual(comp.CHARS_PER_TOKEN, 2.5)

    def test_a_thousand_characters_of_code_estimate_higher_than_before(self):
        code = "const x = {a: 1, b: [2, 3]};\n" * 40
        self.assertGreater(comp.est_tokens(code), len(code) / 4)

    def test_empty_text_is_still_zero(self):
        self.assertEqual(comp.est_tokens(""), 0)

    def test_a_short_string_still_costs_at_least_one(self):
        """Ceiling division, so a run of tiny messages does not total zero."""
        self.assertGreaterEqual(comp.est_tokens("x"), 1)


class ToolSchemasAreCounted(unittest.TestCase):
    def test_schemas_add_to_the_prefix(self):
        schemas = [
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "d" * 300,
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ]
        self.assertGreater(comp.schema_tokens(schemas), 50)

    def test_no_tools_costs_nothing(self):
        self.assertEqual(comp.schema_tokens([]), 0)
        self.assertEqual(comp.schema_tokens(None), 0)


class TheReportSpeaksTheProvidersNumbers(unittest.TestCase):
    """calibrate_report re-denominates the compaction line in the count the bar
    shows."""

    def test_before_becomes_the_measured_count(self):
        st = {"before": 579075, "after": 136979, "saved_pct": 76}
        comp.calibrate_report(st, 814780)
        self.assertEqual(st["before"], 814780)

    def test_after_is_scaled_by_the_same_factor(self):
        st = {"before": 579075, "after": 136979, "saved_pct": 76}
        comp.calibrate_report(st, 814780)
        # 136979 * (814780/579075) ~= 192,735
        self.assertAlmostEqual(st["after"], 192735, delta=50)

    def test_saved_pct_is_scale_invariant_and_untouched(self):
        st = {"before": 579075, "after": 136979, "saved_pct": 76}
        comp.calibrate_report(st, 814780)
        self.assertEqual(st["saved_pct"], 76)
        # And the ratio the new numbers imply is the same 76%.
        implied = round(100 * (st["before"] - st["after"]) / st["before"])
        self.assertEqual(implied, 76)

    def test_no_provider_count_leaves_the_estimate_alone(self):
        st = {"before": 579075, "after": 136979, "saved_pct": 76}
        comp.calibrate_report(st, 0)  # a proxy that reports no usage
        self.assertEqual(st["before"], 579075)
        self.assertEqual(st["after"], 136979)

    def test_a_zero_estimate_cannot_divide_by_zero(self):
        st = {"before": 0, "after": 0, "saved_pct": 0}
        comp.calibrate_report(st, 814780)  # must not raise
        self.assertEqual(st["before"], 0)


class MediaPartsAreNotFree(unittest.TestCase):
    def test_an_audio_part_costs_a_flat_amount(self):
        chars, media = comp._content_chars([{"type": "input_audio"}])
        self.assertEqual(chars, 0)
        self.assertGreater(media, 1000)

    def test_a_video_part_costs_more_than_audio(self):
        _, audio = comp._content_chars([{"type": "input_audio"}])
        _, video = comp._content_chars([{"type": "video_url"}])
        self.assertGreater(video, audio)

    def test_text_beside_media_still_counts_its_characters(self):
        chars, media = comp._content_chars(
            [{"type": "text", "text": "hello"}, {"type": "video_url"}]
        )
        self.assertEqual(chars, 5)
        self.assertGreater(media, 0)


if __name__ == "__main__":
    unittest.main()


class ThePrefixIsCountedOnce(unittest.TestCase):
    """The bar read 19% of 128k for a prompt the provider billed at 8%."""

    def test_a_measured_count_does_not_gain_the_prefix(self):
        h = _msgs(10)
        self.assertEqual(
            comp.anchored_tokens(9_985, len(h), h, prefix=15_370), 9_985
        )

    def test_an_estimate_does_gain_it(self):
        h = _msgs(10)
        self.assertEqual(
            comp.anchored_tokens(0, 0, h, prefix=15_370),
            15_370 + comp.messages_tokens(h),
        )

    def test_a_stale_anchor_falls_back_and_keeps_the_prefix(self):
        # Compaction rewrites the list under the anchor, so `at` runs
        # past the end. That path is an estimate like any other.
        h = _msgs(10)
        self.assertEqual(
            comp.anchored_tokens(9_985, 99, h, prefix=15_370),
            15_370 + comp.messages_tokens(h),
        )

    def test_the_prefix_defaults_to_nothing(self):
        # Callers that ask only about the conversation must not
        # silently acquire a prefix.
        h = _msgs(10)
        self.assertEqual(
            comp.anchored_tokens(0, 0, h), comp.messages_tokens(h)
        )


class TheReportNamesBothDenominators(unittest.TestCase):
    """/context drew rows as shares of one number and a total from another."""

    def test_breakdown_reports_both(self):
        h = _msgs(2)
        b = comp.breakdown(
            system_prompt="x" * 4000,
            memory_block="",
            skills_block="",
            tools=[{"a": "b" * 2000}],
            history=h,
            ctx_limit=131_072,
            measured_used=9_985,
        )
        self.assertEqual(b["used"], 9_985)
        self.assertNotEqual(b["estimated"], b["used"])
        self.assertTrue(b["measured"])

    def test_percent_is_measured_over_limit(self):
        b = comp.breakdown(
            system_prompt="x" * 4000,
            memory_block="",
            skills_block="",
            tools=None,
            history=_msgs(2),
            ctx_limit=131_072,
            measured_used=9_985,
        )
        self.assertEqual(b["percent"], round(100 * 9_985 / 131_072))


class TheBarSurvivesAnotherThreadClearingTheCount(unittest.TestCase):
    """The status line asks `ctx_pct` on the screen's thread every frame, and
    the turn's thread clears the count (`invalidate_ctx`) whenever the
    conversation moves."""

    def session(self):
        from types import SimpleNamespace

        from yvsai.core.session import Session

        s = SimpleNamespace(
            _pct_cache=None,
            _last_prompt_tokens=0,
            _measured_at=0,
            history=[],
            _prefix_tokens=0,
        )

        def window():
            # The turn's thread clears the count between the
            # screen's filling it and dividing by the window.
            Session.invalidate_ctx(s)
            return 1000

        s.effective_ctx = window
        s.ctx_pct = lambda: Session.ctx_pct(s)
        s._ctx_tokens = lambda: Session._ctx_tokens(s)
        return s, Session

    def test_a_clear_while_counting_still_gives_a_number(self):
        from unittest import mock

        s, Session = self.session()
        with mock.patch.object(comp, "anchored_tokens", lambda *a: 500):
            self.assertEqual(Session.ctx_pct(s), 50)

    def test_ctx_used_is_the_count_it_took(self):
        from unittest import mock

        s, Session = self.session()
        with mock.patch.object(comp, "anchored_tokens", lambda *a: 500):
            self.assertEqual(Session.ctx_used(s), 500)
