"""`light auto`: the time of day follows the terminal's own background."""

from __future__ import annotations

import os
import threading
import time
import unittest

from yvsai.core import params
from yvsai.ui import termbg


class TheParse(unittest.TestCase):
    def test_four_digit_channels_ended_by_st(self):
        self.assertEqual(
            termbg.parse(b"\x1b]11;rgb:ffff/8080/0000\x1b\\"), (255, 128, 0)
        )

    def test_two_digit_channels_ended_by_bel(self):
        self.assertEqual(
            termbg.parse(b"\x1b]11;rgb:12/34/56\x07"), (18, 52, 86)
        )

    def test_one_and_three_digit_channels_are_scaled(self):
        self.assertEqual(
            termbg.parse(b"\x1b]11;rgb:f/fff/0\x07"), (255, 255, 0)
        )

    def test_junk_around_the_reply(self):
        got = termbg.parse(b"x\x1b[?62;c\x1b]11;rgb:0000/0000/0000\x07zz")
        self.assertEqual(got, (0, 0, 0))

    def test_no_reply(self):
        for data in (b"", b"\x1b[?62;22c", b"\x1b]11;rgb:zz/00/00\x07"):
            with self.subTest(data=data):
                self.assertIsNone(termbg.parse(data))


class TheLight(unittest.TestCase):
    def test_the_four_times(self):
        cases = {
            (0, 0, 0): "night",
            (0x2B, 0x2F, 0x42): "dusk",
            (0xD9, 0xCB, 0xA8): "dawn",
            (255, 255, 255): "day",
        }
        for rgb, want in cases.items():
            with self.subTest(rgb=rgb):
                self.assertEqual(termbg.light_for(rgb), want)

    def test_colorfgbg_names_the_background_last(self):
        self.assertEqual(termbg.from_colorfgbg("15;0"), "night")
        self.assertEqual(termbg.from_colorfgbg("0;15"), "day")
        self.assertEqual(termbg.from_colorfgbg("0;default;7"), "day")
        for v in (None, "", "garbage", "0;default"):
            with self.subTest(v=v):
                self.assertIsNone(termbg.from_colorfgbg(v))

    def test_a_named_time_is_taken_as_it_is(self):
        self.assertEqual(termbg.resolve("dusk", {}, None), "dusk")

    def test_auto_with_nothing_to_ask_is_colorfgbg_then_night(self):
        self.assertEqual(
            termbg.resolve("auto", {"COLORFGBG": "0;15"}, None), "day"
        )
        self.assertEqual(termbg.resolve("auto", {}, None), "night")


class _Pty(unittest.TestCase):
    def pty(self):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        return master, slave

    def answering(self, reply: bytes) -> int:
        master, slave = self.pty()

        def terminal():
            seen = b""
            while b"\x1b[c" not in seen:
                seen += os.read(master, 64)
            os.write(master, reply)

        threading.Thread(target=terminal, daemon=True).start()
        return slave


class TheQuery(_Pty):
    def test_a_terminal_that_answers(self):
        master, slave = self.pty()

        def terminal():
            seen = b""
            while b"\x1b[c" not in seen:
                seen += os.read(master, 64)
            os.write(master, b"\x1b]11;rgb:ffff/ffff/ffff\x1b\\\x1b[?62;22c")

        threading.Thread(target=terminal, daemon=True).start()
        # A wall far past any reply: the read ends on DA1, not on time.
        self.assertEqual(termbg.resolve("auto", {}, slave, timeout=5.0), "day")

    def test_a_terminal_that_answers_only_the_attributes(self):
        master, slave = self.pty()

        def terminal():
            seen = b""
            while b"\x1b[c" not in seen:
                seen += os.read(master, 64)
            os.write(master, b"\x1b[?62;22c")

        threading.Thread(target=terminal, daemon=True).start()
        t0 = time.monotonic()
        self.assertEqual(
            termbg.resolve("auto", {}, slave, timeout=5.0), "night"
        )
        self.assertLess(time.monotonic() - t0, 2.5)

    def test_a_terminal_that_never_answers(self):
        _master, slave = self.pty()
        t0 = time.monotonic()
        self.assertEqual(termbg.resolve("auto", {}, slave), "night")
        self.assertLess(time.monotonic() - t0, 1.5)


class TheColour(_Pty):
    def test_the_reported_colour_as_hex(self):
        slave = self.answering(b"\x1b]11;rgb:3030/0a0a/2424\x07\x1b[?62c")
        self.assertEqual(termbg.ask(slave, timeout=5.0), "#300A24")

    def test_no_colour_from_a_terminal_that_gives_only_its_attributes(self):
        slave = self.answering(b"\x1b[?62;22c")
        self.assertIsNone(termbg.ask(slave, timeout=5.0))

    def test_no_colour_from_silence(self):
        _master, slave = self.pty()
        self.assertIsNone(termbg.ask(slave))

    def test_no_colour_from_a_dead_descriptor(self):
        self.assertIsNone(termbg.ask(987654))

    def test_resolve_reads_the_colour_already_asked(self):
        self.assertEqual(
            termbg.resolve("auto", {}, None, reported="#FFFFFF"), "day"
        )
        self.assertEqual(
            termbg.resolve("auto", {}, None, reported="#300A24"), "night"
        )

    def test_with_no_colour_it_is_colorfgbg_then_night(self):
        env = {"COLORFGBG": "0;15"}
        self.assertEqual(
            termbg.resolve("auto", env, None, reported=None), "day"
        )
        self.assertEqual(
            termbg.resolve("auto", {}, None, reported=None), "night"
        )

    def test_a_named_time_is_still_taken_as_it_is(self):
        self.assertEqual(
            termbg.resolve("dusk", {}, None, reported="#FFFFFF"), "dusk"
        )


class TheSettings(unittest.TestCase):
    def test_declared_with_their_defaults_and_choices(self):
        cases = {
            "light": ("auto", ("auto", "night", "dusk", "dawn", "day")),
            "ground": ("auto", ("auto", "paint", "clear")),
            "motion": ("on", ("on", "off")),
        }
        for name, (default, choices) in cases.items():
            with self.subTest(name=name):
                p = params.ALL[name]
                self.assertEqual(p.default, default)
                self.assertEqual(tuple(p.choices), choices)
                self.assertEqual(p.coerce(choices[-1]), choices[-1])
                with self.assertRaises(ValueError):
                    p.coerce("sideways")


if __name__ == "__main__":
    unittest.main()
