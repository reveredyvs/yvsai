"""Telling a held space bar from typed spaces."""

from __future__ import annotations

import unittest

from yvsai.ui.ptt import Hold


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t

    def at(self, dt):
        self.t += dt
        return self


def _hold(h, c, *, delay=0.5, rate=0.033, repeats=3):
    """A press, the keyboard's repeat delay, then repeats."""
    got = [h.space()]
    c.at(delay)
    got.append(h.space())
    for _ in range(repeats - 1):
        c.at(rate)
        got.append(h.space())
    return got


class TypedSpaces(unittest.TestCase):
    def test_spaces_between_words_are_typed(self):
        c = Clock()
        h = Hold(now=c)
        for _ in range(5):
            self.assertEqual(h.space(), "type")
            c.at(0.4)
            h.other()
            c.at(0.2)
        self.assertFalse(h.recording)

    def test_two_quick_taps_are_two_spaces(self):
        c = Clock()
        h = Hold(now=c)
        self.assertEqual(h.space(), "type")
        c.at(0.12)
        self.assertEqual(h.space(), "type")
        self.assertFalse(h.recording)


class AHold(unittest.TestCase):
    def test_starts_once_the_repeats_begin(self):
        c = Clock()
        h = Hold(now=c)
        got = _hold(h, c)
        self.assertEqual(got, ["type", "type", "type", "start"])
        self.assertTrue(h.recording)

    def test_takes_back_every_space_it_typed(self):
        c = Clock()
        h = Hold(now=c)
        _hold(h, c)
        self.assertEqual(h.typed_back, 3)

    def test_a_space_typed_before_a_word_is_not_taken(self):
        c = Clock()
        h = Hold(now=c)
        h.space()
        c.at(0.1)
        h.other()  # a letter: that space belongs to the sentence
        c.at(0.3)
        _hold(h, c)
        self.assertEqual(h.typed_back, 3)

    def test_mid_sentence_too(self):
        c = Clock()
        h = Hold(now=c)
        for _ in range(4):
            h.other()
            c.at(0.1)
        got = _hold(h, c)
        self.assertEqual(got[-1], "start")

    def test_repeats_while_recording_are_swallowed(self):
        c = Clock()
        h = Hold(now=c)
        _hold(h, c)
        for _ in range(10):
            c.at(0.033)
            self.assertEqual(h.space(), "swallow")


class LettingGo(unittest.TestCase):
    def test_is_the_repeats_stopping(self):
        c = Clock()
        h = Hold(now=c)
        _hold(h, c)
        c.at(0.1)
        self.assertFalse(h.check())
        c.at(0.3)
        self.assertTrue(h.check())
        self.assertFalse(h.recording)
        self.assertFalse(h.check())

    def test_a_long_hold_is_not_a_release(self):
        c = Clock()
        h = Hold(now=c)
        _hold(h, c)
        for _ in range(100):
            c.at(0.033)
            h.space()
            self.assertFalse(h.check())

    def test_where_releases_are_reported_only_the_release_ends_it(self):
        c = Clock()
        h = Hold(now=c, releases=True)
        _hold(h, c)
        c.at(2.0)
        self.assertFalse(h.check())
        self.assertTrue(h.recording)
        h.release()
        self.assertFalse(h.recording)

    def test_after_a_hold_spaces_type_again(self):
        c = Clock()
        h = Hold(now=c)
        _hold(h, c)
        c.at(0.5)
        h.check()
        c.at(0.5)
        self.assertEqual(h.space(), "type")

    def test_a_cancel_ends_it_without_a_release(self):
        c = Clock()
        h = Hold(now=c)
        _hold(h, c)
        h.reset()
        self.assertFalse(h.recording)
        c.at(1.0)
        self.assertFalse(h.check())


if __name__ == "__main__":
    unittest.main()
