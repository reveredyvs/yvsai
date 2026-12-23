"""Tool arguments as they arrive, not after they finish."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import client as client_mod  # noqa: E402


def chunks(*deltas) -> list[bytes]:
    """SSE lines the way a provider sends them."""
    out = []
    for d in deltas:
        body = {"choices": [{"delta": d, "index": 0}]}
        out.append(b"data: " + json.dumps(body).encode() + b"\n")
    out.append(b"data: [DONE]\n")
    return out


class TheCallbackFires(unittest.TestCase):
    """Driven through _consume_stream, the real accumulation loop."""

    def collect(self, *deltas):
        seen = []
        calls = client_mod.consume_tool_deltas(
            chunks(*deltas), on_tool_delta=lambda **kw: seen.append(kw)
        )
        return seen, calls

    def test_it_reports_the_name_as_soon_as_it_is_known(self):
        seen, _ = self.collect(
            {"tool_calls": [{"index": 0, "function": {"name": "write_file"}}]},
        )
        self.assertTrue(seen)
        self.assertEqual(seen[0]["name"], "write_file")

    def test_it_reports_how_much_has_arrived(self):
        seen, _ = self.collect(
            {"tool_calls": [{"index": 0, "function": {"name": "write_file"}}]},
            {"tool_calls": [{"index": 0, "function": {"arguments": '{"pa'}}]},
            {
                "tool_calls": [
                    {"index": 0, "function": {"arguments": 'th": 1}'}}
                ]
            },
        )
        self.assertEqual([s["chars"] for s in seen], [0, 4, 11])

    def test_the_count_never_goes_backwards(self):
        # It is a progress reading. One that decreases says the
        # opposite of what it means.
        seen, _ = self.collect(
            {"tool_calls": [{"index": 0, "function": {"name": "x"}}]},
            {"tool_calls": [{"index": 0, "function": {"arguments": "aaa"}}]},
            {"tool_calls": [{"index": 0, "function": {"arguments": "bb"}}]},
        )
        counts = [s["chars"] for s in seen]
        self.assertEqual(counts, sorted(counts))

    def test_parallel_calls_are_reported_separately(self):
        seen, _ = self.collect(
            {"tool_calls": [{"index": 0, "function": {"name": "a"}}]},
            {"tool_calls": [{"index": 1, "function": {"name": "b"}}]},
        )
        self.assertEqual({s["index"] for s in seen}, {0, 1})
        self.assertEqual({s["name"] for s in seen}, {"a", "b"})

    def test_the_assembled_call_is_still_correct(self):
        # The control. A callback that fires perfectly while corrupting
        # the call it is reporting on would pass every test above.
        _, calls = self.collect(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "c1",
                        "function": {"name": "write_file"},
                    }
                ]
            },
            {"tool_calls": [{"index": 0, "function": {"arguments": '{"a":'}}]},
            {"tool_calls": [{"index": 0, "function": {"arguments": "1}"}}]},
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["id"], "c1")
        self.assertEqual(calls[0]["function"]["name"], "write_file")
        self.assertEqual(calls[0]["function"]["arguments"], '{"a":1}')

    def test_no_callback_is_not_an_error(self):
        calls = client_mod.consume_tool_deltas(
            chunks({"tool_calls": [{"index": 0, "function": {"name": "x"}}]})
        )
        self.assertEqual(calls[0]["function"]["name"], "x")

    def test_content_only_streams_report_nothing(self):
        seen, calls = self.collect({"content": "hello"})
        self.assertEqual(seen, [])
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()


class TheSpinnerSaysWhichTool(unittest.TestCase):
    """The callback has to reach the screen, or it is a callback nobody reads."""

    def test_it_names_the_tool_being_written(self):
        from yvsai.core.harness import tool_delta_word

        self.assertEqual(tool_delta_word("write_file", 0), "write_file")

    def test_it_shows_how_much_has_arrived_once_there_is_some(self):
        from yvsai.core.harness import tool_delta_word

        self.assertIn("1.2k", tool_delta_word("write_file", 1234))

    def test_a_small_argument_does_not_get_a_unit(self):
        # "0.0k" is noise. Under a thousand characters the count itself
        # is not interesting; that the name is known already is.
        from yvsai.core.harness import tool_delta_word

        self.assertEqual(tool_delta_word("shell", 40), "shell")

    def test_an_unnamed_call_still_says_something(self):
        # The name can lag the first argument fragment on some
        # providers.
        from yvsai.core.harness import tool_delta_word

        self.assertTrue(tool_delta_word("", 2048).strip())


def _tc(index=0, name=None, args=None):
    fn = {}
    if name is not None:
        fn["name"] = name
    if args is not None:
        fn["arguments"] = args
    return {"tool_calls": [{"index": index, "function": fn}]}


class TheNameIsNotDoubledAcrossDeltas(unittest.TestCase):
    """The name was accumulated with `+=`, and a provider that repeats the full
    name in each delta turned one name into two or three joined together."""

    def name(self, *deltas):
        calls = client_mod.consume_tool_deltas(chunks(*deltas))
        return calls[0]["function"]["name"]

    def test_a_name_sent_once_is_itself(self):
        self.assertEqual(
            self.name(_tc(name="web_search", args="{}")), "web_search"
        )

    def test_the_full_name_repeated_is_not_doubled(self):
        self.assertEqual(
            self.name(
                _tc(name="web_search"), _tc(name="web_search", args="{}")
            ),
            "web_search",
        )

    def test_three_repeats_are_still_one(self):
        self.assertEqual(
            self.name(_tc(name="fetch"), _tc(name="fetch"), _tc(name="fetch")),
            "fetch",
        )

    def test_a_name_streamed_in_fragments_still_joins(self):
        """The other real shape: the name genuinely arrives in pieces that
        concatenate to the whole."""
        self.assertEqual(
            self.name(_tc(name="web_"), _tc(name="search", args="{}")),
            "web_search",
        )

    def test_the_arguments_still_accumulate(self):
        """The control: arguments ARE streamed in fragments and must keep
        joining, whatever happens to the name."""
        calls = client_mod.consume_tool_deltas(
            chunks(
                _tc(name="write_file", args='{"path":'),
                _tc(args='"a.py"}'),
            )
        )
        self.assertEqual(calls[0]["function"]["arguments"], '{"path":"a.py"}')
        self.assertEqual(calls[0]["function"]["name"], "write_file")

    def test_two_distinct_calls_keep_their_own_names(self):
        calls = client_mod.consume_tool_deltas(
            chunks(_tc(index=0, name="grep"), _tc(index=1, name="grep"))
        )
        self.assertEqual(
            [c["function"]["name"] for c in calls], ["grep", "grep"]
        )
