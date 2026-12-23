"""A big paste is one token in the composer and the whole text on the wire."""

from __future__ import annotations

import unittest

from yvsai.ui import pastes


def text_of(n: int, width: int = 20) -> str:
    return "\n".join(f"line {i:03d} " + "x" * width for i in range(1, n + 1))


class _Fresh(unittest.TestCase):
    def setUp(self):
        pastes.reset()
        self.addCleanup(pastes.reset)


class WhatIsBig(_Fresh):
    def test_more_than_ten_lines_is_big(self):
        self.assertFalse(pastes.big(text_of(10, 2)))
        self.assertTrue(pastes.big(text_of(11, 2)))

    def test_more_than_a_thousand_characters_is_big(self):
        self.assertFalse(pastes.big("a" * 1000))
        self.assertTrue(pastes.big("a" * 1001))

    def test_a_trailing_line_break_is_not_a_line(self):
        self.assertFalse(pastes.big(text_of(10, 2) + "\n"))


class TheToken(_Fresh):
    def test_it_says_which_paste_and_how_big(self):
        n = pastes.add(text_of(240, 30))
        self.assertEqual(n, 1)
        size = len(text_of(240, 30))
        self.assertEqual(
            pastes.token(n),
            f"[⧉ text 1 · 240 lines · {size / 1000:.1f}k chars]",
        )

    def test_sizes_read_as_people_say_them(self):
        self.assertEqual(pastes.size_words(980), "980 chars")
        self.assertEqual(pastes.size_words(9_840), "9.8k chars")
        self.assertEqual(pastes.size_words(123_400), "123k chars")
        self.assertEqual(pastes.size_words(1_250_000), "1.2M chars")

    def test_one_long_line_says_one_line(self):
        n = pastes.add("y" * 1500)
        self.assertIn("· 1 line ·", pastes.token(n))

    def test_each_paste_has_its_own_number(self):
        a = pastes.add(text_of(20))
        b = pastes.add(text_of(30))
        self.assertEqual((a, b), (1, 2))
        self.assertIn("text 2 · 30 lines", pastes.token(b))

    def test_it_is_not_an_image_token(self):
        from yvsai.core import imaging

        n = pastes.add(text_of(20))
        self.assertIsNone(imaging._MARKER.search(pastes.token(n)))


class OnTheWire(_Fresh):
    def test_a_token_expands_to_the_text_byte_for_byte(self):
        body = text_of(40) + "\n\ttabbed \x1b[31m kept"
        n = pastes.add(body)
        line = f"why does this fail? {pastes.token(n)} only on CI"
        self.assertEqual(
            pastes.expand(line), f"why does this fail? {body} only on CI"
        )

    def test_a_token_nobody_pasted_is_left_as_typed(self):
        typed = "[⧉ text 7 · 12 lines · 1.2k chars]"
        self.assertEqual(pastes.expand(typed), typed)

    def test_collapse_gives_the_token_back(self):
        body = text_of(40)
        n = pastes.add(body)
        self.assertEqual(
            pastes.collapse(f"see {body} please"),
            f"see {pastes.token(n)} please",
        )

    def test_collapse_leaves_small_text_alone(self):
        self.assertEqual(pastes.collapse("short"), "short")


class WhereThePasteSits(_Fresh):
    def test_spans_find_each_paste_in_the_sent_text(self):
        a, b = text_of(30), text_of(50, 5)
        pastes.add(a)
        pastes.add(b)
        sent = f"one {a} two {b} end"
        got = pastes.spans(sent)
        self.assertEqual(
            got,
            [
                (sent.index(a), sent.index(a) + len(a)),
                (sent.index(b), sent.index(b) + len(b)),
            ],
        )

    def test_typed_text_has_no_spans(self):
        self.assertEqual(pastes.spans("just words " * 300), [])

    def test_a_noted_message_is_found_after_a_restart(self):
        # `/resume` in a fresh process: nothing is pasted there, so the
        # spans are read back by the message's own hash.
        body = text_of(60)
        sent = f"look: {body}"
        pastes.add(body)
        pastes.note(sent)
        pastes.reset(forget_disk=False)
        self.assertEqual(pastes.spans(sent), [(sent.index(body), len(sent))])

    def test_the_note_keeps_no_words(self):
        body = text_of(60)
        sent = f"secret words {body}"
        pastes.add(body)
        pastes.note(sent)
        raw = pastes.index_file().read_text()
        self.assertNotIn("secret", raw)
        self.assertNotIn("line 001", raw)


class TheCompactView(_Fresh):
    def test_head_and_tail_with_the_middle_counted(self):
        lines = text_of(240).split("\n")
        head, hidden, tail = pastes.compact(lines)
        self.assertEqual(head, lines[:4])
        self.assertEqual(hidden, lines[4:-2])
        self.assertEqual(tail, lines[-2:])

    def test_a_paste_short_enough_shows_whole(self):
        lines = text_of(7).split("\n")
        self.assertEqual(pastes.compact(lines), (lines, [], []))


if __name__ == "__main__":
    unittest.main()
