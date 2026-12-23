"""Rendering text nobody on our side wrote."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path


def _restore_home(prev) -> None:
    import os

    if prev is None:
        os.environ.pop("YVSAI_HOME", None)
    else:
        os.environ["YVSAI_HOME"] = prev


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import render as R  # noqa: E402
from yvsai.ui import theme  # noqa: E402

T = theme.get(theme.DEFAULT)

# Text that has appeared in real tool output and broken something.
HOSTILE = [
    "src/ui.py:42:  c.print(f'[{t.muted}]x[/]')",
    "see [the docs](https://x.dev) for more",
    "[red] alert: disk full",  # restyled the transcript
    "[EARLIER CONVERSATION — REFERENCE ONLY]",  # the compaction preamble
    "array[0] = value[1]",
    "[[nested]] and [/unclosed",
]


def captured(fn) -> str:
    """Run a renderer and return everything it wrote."""
    buf = io.StringIO()
    R.set_sink(buf)
    R.set_width_hook(lambda: 100)
    try:
        fn()
    finally:
        R.set_sink(None)
        R.set_width_hook(None)
    return buf.getvalue()


class MarkupInjection(unittest.TestCase):
    def test_tool_output_never_crashes_the_turn(self):
        for text in HOSTILE:
            with self.subTest(text=text):
                captured(
                    lambda: R.tool_block("Search", "p", f"1 match\n{text}", T)
                )

    def test_tool_arguments_never_crash_the_turn(self):
        for text in HOSTILE:
            with self.subTest(text=text):
                captured(lambda: R.tool_block("Search", text, "ok", T))

    def test_user_message_never_crashes_the_turn(self):
        for text in HOSTILE:
            with self.subTest(text=text):
                captured(lambda: R.user_line(text, T))

    def test_notes_never_crash(self):
        for fn in (R.error, R.ok, R.info, R.warn):
            for text in HOSTILE:
                with self.subTest(fn=fn.__name__, text=text):
                    captured(lambda: fn(text, T))

    def test_link_label_survives(self):
        out = captured(
            lambda: R.tool_block(
                "Search",
                "p",
                "1 match\nsee [the docs](https://x.dev) for more",
                T,
            )
        )
        self.assertIn("the docs", out)
        self.assertIn("[the docs]", out)

    def test_colour_words_do_not_restyle(self):
        out = captured(
            lambda: R.tool_block("S", "p", "1\n[red] alert: disk full", T)
        )
        self.assertIn("[red]", out)
        self.assertIn("alert: disk full", out)

    def test_usage_text_with_brackets_prints_literally(self):
        out = captured(
            lambda: R.error("usage: /mcp token <name> [env-var]", T)
        )
        self.assertIn("[env-var]", out)


class Replay(unittest.TestCase):
    """Resuming a conversation redraws it through the live renderers."""

    def setUp(self):
        import os
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        _prev_home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        # restore, never pop: the suite's sandbox lives in this
        # variable and deleting it sends every test after this one to
        # the real ~/.yvsai
        self.addCleanup(_restore_home, _prev_home)

    def _msgs(self):
        from yvsai.core.client import Message
        from yvsai.core.compaction import SUMMARY_END, SUMMARY_PREAMBLE

        return [
            Message("user", "an ancient question"),
            Message("assistant", "an ancient answer"),
            Message(
                "user",
                f"{SUMMARY_PREAMBLE}\nWe looked at DNS.\n"
                f"A grep hit contained [/] verbatim.\n\n{SUMMARY_END}",
            ),
            Message("user", "dont guess but find"),
            Message(
                "assistant",
                "Checking **the DNS** now.",
                tool_calls=[
                    {
                        "id": "c1",
                        "function": {
                            "name": "bash",
                            "arguments": '{"command": "dig example.test NS"}',
                        },
                    }
                ],
            ),
            Message(
                "tool",
                "ns1.example.test.\nns2.example.test.",
                tool_call_id="c1",
            ),
            Message("user", "and the mail record?"),
            Message("assistant", "It returns NOT FOUND."),
        ]

    def _replay(self, turns=3) -> str:
        import yvsai.app as app_mod

        class Stub:
            t = T
            _replay = app_mod.Repl._replay

        msgs = self._msgs()
        return captured(lambda: Stub()._replay(msgs, turns))

    def test_summary_body_is_not_dumped(self):
        """The whole complaint: resume showed the compacted blob, not the chat."""
        out = self._replay()
        self.assertNotIn("We looked at DNS", out)
        self.assertIn("compacted", out)

    def test_summary_preamble_does_not_break_styling(self):
        out = self._replay()
        self.assertNotIn("EARLIER CONVERSATION", out)

    def test_the_conversation_itself_is_shown(self):
        out = self._replay()
        self.assertIn("dont guess but find", out)
        self.assertIn("and the mail record?", out)
        self.assertIn("NOT FOUND", out)

    def test_tool_calls_fold_with_their_results(self):
        out = self._replay()
        self.assertIn("dig example.test NS", out)
        self.assertIn("ns1.example.test.", out)

    def test_nothing_is_cut_mid_word(self):
        out = self._replay()
        self.assertNotIn("an ancient questio\n", out)
        for line in out.splitlines():
            self.assertFalse(line.rstrip().endswith("guess but fin"), line)

    def test_turn_limit_trims_from_the_front(self):
        # What it announces, not the words it announces it in.
        out = self._replay(turns=1)
        self.assertIn("and the mail record?", out)
        self.assertNotIn("an ancient question", out)
        self.assertIn("earlier message", out)
        self.assertNotIn("above", out)

    def test_summary_is_not_counted_as_a_turn(self):
        out = self._replay(turns=2)
        self.assertIn("dont guess but find", out)


class MultipartContent(unittest.TestCase):
    def test_text_parts_are_joined(self):
        from yvsai.app import _plain

        self.assertEqual(
            _plain(
                [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]
            ),
            "a\nb",
        )

    def test_images_are_named_not_dumped(self):
        from yvsai.app import _plain

        got = _plain(
            [{"type": "image_url", "image_url": {"url": "data:" + "A" * 9000}}]
        )
        self.assertEqual(got, "(image)")

    def test_plain_string_passes_through(self):
        from yvsai.app import _plain

        self.assertEqual(_plain("hello"), "hello")
        self.assertEqual(_plain(None), "")


if __name__ == "__main__":
    unittest.main()
