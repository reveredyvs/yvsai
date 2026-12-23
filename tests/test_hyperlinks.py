"""A URL in an answer is a terminal hyperlink, one cell at a time."""

from __future__ import annotations

import os
import re
import select
import sys
import time
import unittest
from pathlib import Path

from tests import SLACK
from tests.test_code_blocks import _Answer
from yvsai.ui import links, render

OPEN = re.compile(r"\x1b\]8;id=[^;]*;([^\x1b]*)\x1b\\")
CLOSE = "\x1b]8;;\x1b\\"


def plain(line: str) -> str:
    return links.strip(re.sub(r"\x1b\[[0-9;]*m", "", line))


class _Recorder:
    def __init__(self):
        self.out: list[tuple[str, str]] = []

    def write(self, data):
        self.out.append(("w", data))

    def write_raw(self, data):
        self.out.append(("r", data))

    def flush(self):
        self.out.append(("f", ""))

    def get_size(self):
        return (24, 80)


class TheAddress(unittest.TestCase):
    def test_only_http_and_https(self):
        self.assertEqual(links.ok("https://e.com/a"), "https://e.com/a")
        self.assertEqual(links.ok("http://e.com"), "http://e.com")
        for bad in (
            "javascript:alert(1)",
            "file:///etc/passwd",
            "data:text/html,x",
            "ftp://e.com",
            "https://",
        ):
            self.assertIsNone(links.ok(bad), bad)

    def test_nothing_a_terminal_would_read_as_a_command(self):
        for bad in (
            "https://e.com/\x1b]52;c;x\x07",
            "https://e.com/\x07",
            "https://e.com/\x02",
            "https://e.com/a b",
            "https://e.com/" + "a" * 3000,
        ):
            self.assertIsNone(links.ok(bad), repr(bad))

    def test_an_address_the_wire_cannot_spell_is_no_link(self):
        """`wire_url` reads the port of a host that is not ASCII outside its
        own `try`, so these raised out of the stream writer."""
        for bad in ("https://例え.jp:99999/x", "https://ä:abc/"):
            self.assertIsNone(links.ok(bad), bad)

    def test_a_run_of_closing_brackets_is_read_once(self):
        import time

        word = "https://e.com/a" + ")" * 60000
        t0 = time.thread_time()
        got = links.span(word)
        self.assertLess(time.thread_time() - t0, 0.2 * SLACK)
        self.assertEqual(got[:2], (0, len("https://e.com/a")))
        self.assertEqual(
            links.span("(https://e.com/a_(b))."),
            (1, len("(https://e.com/a_(b)"), "https://e.com/a_(b)"),
        )

    def test_a_non_ascii_address_goes_on_the_wire_encoded(self):
        self.assertEqual(
            links.ok("https://ja.wikipedia.org/wiki/執事"),
            "https://ja.wikipedia.org/wiki/%E5%9F%B7%E4%BA%8B",
        )


class TheProxy(unittest.TestCase):
    def setUp(self):
        self.rec = _Recorder()
        self.out = links.guard(self.rec)

    def test_a_token_opens_one_glyph_and_closes(self):
        text = links.mark("ab", "https://e.com/x")
        tokens = re.findall(r"\x01([^\x02]*)\x02", text)
        self.out.write_raw(tokens[0])
        self.out.write("a")
        self.out.write_raw(tokens[1])
        self.out.write("b")
        seq = "".join(d for _k, d in self.rec.out)
        self.assertEqual(
            [m.group(1) for m in OPEN.finditer(seq)], ["https://e.com/x"] * 2
        )
        self.assertEqual(seq.count(CLOSE), 2)
        # open, glyph, close: never two glyphs inside one link.
        for chunk in seq.split(CLOSE)[:-1]:
            self.assertEqual(len(OPEN.sub("", chunk)), 1, repr(chunk))

    def test_any_other_zero_width_escape_is_dropped(self):
        for bad in ("\x1b]52;c;aGk=\x07", "\x1b]0;title\x07", "garbage", ""):
            self.out.write_raw(bad)
        self.out.write("x")
        self.assertEqual(self.rec.out, [("w", "x")])

    def test_an_evicted_token_links_nothing(self):
        text = links.mark("a", "https://e.com/old")
        (tok,) = re.findall(r"\x01([^\x02]*)\x02", text)
        for i in range(links.LIMIT + 1):
            links.mark("b", f"https://e.com/{i}")
        self.out.write_raw(tok)
        self.out.write("a")
        self.assertEqual(self.rec.out, [("w", "a")])

    def test_a_flush_closes_a_link_left_open(self):
        (tok,) = re.findall(
            r"\x01([^\x02]*)\x02", links.mark("a", "https://e.com")
        )
        self.out.write_raw(tok)
        self.out.flush()
        self.assertIn(("r", CLOSE), self.rec.out)

    def test_everything_else_is_the_inner_outputs(self):
        self.assertEqual(self.out.get_size(), (24, 80))


class TheAnswer(_Answer):
    def test_a_url_is_linked_and_measured_as_its_text(self):
        self.say("Read https://example.com/docs/a. Then stop.\n")
        (line,) = [ln for ln in self.tr.lines if "Read" in ln]
        self.assertIn("\x01", line)
        self.assertEqual(
            plain(line).strip(), "Read https://example.com/docs/a. Then stop."
        )
        self.assertEqual(
            render.visible_len(line), render.visible_len(plain(line))
        )
        # The full stop after the address is not part of the link.
        linked = re.findall(r"\x01[^\x02]*\x02(.)", line)
        self.assertEqual("".join(linked), "https://example.com/docs/a")

    def test_a_url_broken_at_the_width_links_every_piece_to_the_whole(self):
        url = "https://example.com/" + "a" * 120
        self.say(f"See {url}\n")
        # Without the soft-wrap marker, the one other zero-width escape
        # a broken row carries.
        lines = [ln.replace(render.SOFT, "") for ln in self.tr.lines]
        pieces = [ln for ln in lines if "\x01" in ln]
        self.assertGreater(len(pieces), 1)
        ids = {
            i for ln in pieces for i in re.findall(r"\x01([^\x02]*)\x02", ln)
        }
        self.assertEqual({links.url_of(i) for i in ids}, {url})
        for ln in self.tr.lines:
            self.assertLessEqual(render.visible_len(ln), render.width())

    def test_an_address_the_wire_cannot_spell_ends_nothing(self):
        """The ValueError went up through `feed` into the client, which reads
        one as the stream ending."""
        self.say("See https://例え.jp:99999/x and the rest.\nNext line.\n")
        text = "\n".join(plain(ln) for ln in self.tr.lines)
        self.assertIn("and the rest.", text)
        self.assertIn("Next line.", text)
        self.assertNotIn("\x01", "\n".join(self.tr.lines))

    def test_not_on_the_screen_nothing_is_marked(self):
        render.set_transcript(None)
        self.say("Read https://example.com/docs/a now.\n")
        self.assertNotIn("\x01", "\n".join(self.tr.lines))

    def test_switched_off_nothing_is_marked(self):
        os.environ["YVSAI_NO_LINKS"] = "1"
        self.addCleanup(os.environ.pop, "YVSAI_NO_LINKS", None)
        self.say("Read https://example.com/docs/a now.\n")
        self.assertNotIn("\x01", "\n".join(self.tr.lines))

    def test_a_scheme_that_is_not_web_is_text(self):
        self.say("Run javascript:alert(1) or file:///etc/passwd now.\n")
        self.assertNotIn("\x01", "\n".join(self.tr.lines))

    def test_the_click_still_finds_it(self):
        from prompt_toolkit.application import create_app_session  # noqa: F401

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen

        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), self.tr
        )
        self.say("Read https://example.com/docs/a now.\n")
        lines = self.tr._compose().split("\n")
        y = next(i for i, ln in enumerate(lines) if "Read" in ln)
        x = plain(lines[y]).index("example")
        self.assertEqual(s._link_at(y, x), "https://example.com/docs/a")


class TheMeasurer(unittest.TestCase):
    def test_an_osc_8_link_is_its_text(self):
        link = "\x1b]8;;https://e.com\x1b\\e.com\x1b]8;;\x1b\\"
        self.assertEqual(render.visible_len(link), 5)

    def test_a_token_is_no_cell(self):
        self.assertEqual(
            render.visible_len(links.mark("abc", "https://e.com")), 3
        )

    def test_a_crop_keeps_whole_tokens(self):
        cut = render._crop_ansi(links.mark("abcdef", "https://e.com"), 3)
        self.assertEqual(plain(cut), "abc")
        self.assertEqual(cut.count("\x01"), cut.count("\x02"))


# --- the real program, its bytes teed -------------------------------------

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pty  # noqa: E402

import pty_screen as ps  # noqa: E402

URL = "https://example.com/docs/" + "segment/" * 6 + "end"
ANSWER = (
    f"The page is at {URL} and that is all.\n\n"
    "And again: https://example.org/b\n"
)


def _masked(frame: list[str]) -> list[str]:
    # The CPU temperature's mark (`▵ ▴`) is the machine's, too. A cool
    # machine draws no mark at all, so the mark is a space.
    return [re.sub(r"°C[▴▵]", "°C ", re.sub(r"\d", "0", r)) for r in frame]


class _Tee(ps.Driver):
    def __enter__(self):
        self.raw = bytearray()
        return super().__enter__()

    def _pump(self, secs: float) -> None:
        end = time.time() + secs
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], 0.1)
            if not r:
                continue
            try:
                chunk = os.read(self.fd, 65536)
            except OSError:
                return
            if not chunk:
                return
            self.raw += chunk
            self.stream.feed(chunk)


def _boot(cols: int, env: dict):
    prev = ps.FINAL
    ps.FINAL = ANSWER
    try:
        with _Tee(cols=cols, rows=30, env=env) as d:
            frames = d.run(
                [
                    ("provider", b"/provider use stub\r", 3.0),
                    ("answer", b"do the task\r", 60.0, "Turn"),
                    ("scrolled", b"\x1b[5~", 1.5),
                    ("back", b"\x1b[6~", 1.5),
                    ("panel", b"/help\r", 3.0),
                    ("closed", b"\x1b", 1.5),
                ]
            )
            return frames, bytes(d.raw).decode("utf-8", "replace")
    finally:
        ps.FINAL = prev


@unittest.skipUnless(
    hasattr(pty, "fork") and ps.HAVE_PYTE, "needs a pty and pyte"
)
class OnARealTerminal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runs = {}
        for cols in (60, 80):
            cls.runs[cols] = (
                _boot(cols, {}),
                _boot(cols, {"YVSAI_NO_LINKS": "1"}),
            )

    def test_every_open_holds_one_glyph_and_closes(self):
        for cols, ((_f, raw), _off) in self.runs.items():
            with self.subTest(cols=cols):
                opens = list(OPEN.finditer(raw))
                self.assertTrue(opens, "no link reached the terminal")
                for m in opens:
                    after = raw[m.end() :]
                    i = after.find(CLOSE)
                    self.assertGreaterEqual(i, 0)
                    between = re.sub(
                        r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", after[:i]
                    )
                    self.assertEqual(len(between), 1, repr(after[: i + 8]))
                self.assertEqual(raw.count("\x1b]8;id="), len(opens))
                self.assertGreaterEqual(raw.count(CLOSE), len(opens))

    def test_the_links_are_the_addresses_drawn(self):
        for _cols, ((_f, raw), _off) in self.runs.items():
            got = {m.group(1) for m in OPEN.finditer(raw)}
            self.assertEqual(got, {URL, "https://example.org/b"})

    def test_the_screen_is_the_screen_without_links(self):
        for cols, ((on, _raw), (off, raw_off)) in self.runs.items():
            with self.subTest(cols=cols):
                self.assertNotIn("\x1b]8;", raw_off)
                for name in ("answer", "scrolled", "back", "panel", "closed"):
                    # Digits masked: a clock, a temperature
                    # and a think's seconds differ between
                    # two boots; the layout may not.
                    self.assertEqual(
                        _masked(on[name]), _masked(off[name]), name
                    )


if __name__ == "__main__":
    unittest.main()


class InABufferOfItsOwn(_Answer):
    """A view run through `commands.capture` writes a buffer of its own with
    the transcript still attached: a token there is `^A…^B` in a panel, so
    nothing is marked."""

    def test_nothing_is_marked(self):
        import io

        buf = io.StringIO()
        render.set_sink(buf)
        try:
            self.say("Read https://example.com/docs/a now.\n")
        finally:
            render.set_sink(self.tr)
        self.assertIn("https://example.com/docs/a", buf.getvalue())
        self.assertNotIn("\x01", buf.getvalue())
