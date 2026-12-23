"""Images: in from you, out from a tool, and back after /resume."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def parts(n_bytes: int = 200_000) -> list[dict]:
    return [
        {"type": "text", "text": "look at this"},
        {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64," + "A" * n_bytes},
        },
    ]


def MK(n: int) -> str:
    from yvsai.core import imaging

    return imaging.marker(n)


class ItSurvivesResume(unittest.TestCase):
    def setUp(self):
        import os

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name

        def restore():
            if self.prev is None:
                os.environ.pop("YVSAI_HOME", None)
            else:
                os.environ["YVSAI_HOME"] = self.prev

        self.addCleanup(restore)

    def saved_and_loaded(self, content):
        from yvsai.store.db import db

        d = db()
        sid = d.new_session("t")
        d.add_message(sid, 0, "user", content)
        return d.load_messages(sid)[0]["content"]

    def test_content_parts_come_back_as_parts(self):
        back = self.saved_and_loaded(parts(100))
        self.assertIsInstance(back, list)
        self.assertEqual(back[0]["type"], "text")
        self.assertEqual(back[1]["type"], "image_url")

    def test_plain_text_is_untouched(self):
        # The control, and the case that is 99% of every session: a
        # string goes in and a string comes out, with no JSON round
        # trip.
        back = self.saved_and_loaded("just a message")
        self.assertEqual(back, "just a message")

    def test_a_string_that_looks_like_json_stays_a_string(self):
        # Somebody pastes a JSON array into the composer. Decoding on
        # the way out would silently turn their message into content
        # parts.
        back = self.saved_and_loaded('[{"type": "text", "text": "hi"}]')
        self.assertIsInstance(back, str)

    def test_the_image_costs_what_it_should_after_a_resume(self):
        # The measurement this is all for.
        from yvsai.core.client import Message
        from yvsai.core.compaction import msg_tokens

        back = self.saved_and_loaded(parts())
        self.assertLess(
            msg_tokens(Message("user", back)),
            2000,
            "a resumed image is being measured by its base64 length",
        )

    def test_a_broken_row_does_not_take_the_session_down(self):
        # A half-written row is survivable; a resume that raises is
        # not.
        from yvsai.store.db import db

        d = db()
        sid = d.new_session("t")
        d.add_message(sid, 0, "user", '[{"type": "text", "text": "hi"')
        self.assertIsInstance(d.load_messages(sid)[0]["content"], str)


if __name__ == "__main__":
    unittest.main()


class WhatAModelAccepts(unittest.TestCase):
    """Recorded when the endpoint says so, never guessed."""

    def facts(self, entry):
        from yvsai.backend.providers import model_facts

        return model_facts([{"id": "m", **entry}])["m"]

    def test_openrouter_style_modalities(self):
        got = self.facts(
            {"architecture": {"input_modalities": ["text", "image"]}}
        )
        self.assertIs(got["vision"], True)

    def test_text_only_is_recorded_as_such(self):
        got = self.facts({"architecture": {"input_modalities": ["text"]}})
        self.assertIs(got["vision"], False)

    def test_an_endpoint_that_says_nothing_records_nothing(self):
        # Absent is not False. The same rule the window follows: a
        # caller has to be able to tell "not stated" from "stated as
        # no".
        self.assertNotIn("vision", self.facts({"object": "model"}))

    def test_a_flat_modality_list_works_too(self):
        got = self.facts({"input_modalities": ["text", "image"]})
        self.assertIs(got["vision"], True)


class WhetherItWillTakeAnImage(unittest.TestCase):
    def provider(self, info):
        from yvsai.backend.providers import Provider

        return Provider(
            name="p", base_url="https://x/v1", model="m", info=info
        )

    def test_a_model_recorded_as_seeing(self):
        self.assertIs(self.provider({"m": {"vision": True}}).sees(), True)

    def test_a_model_recorded_as_text_only(self):
        self.assertIs(self.provider({"m": {"vision": False}}).sees(), False)

    def test_a_model_nobody_asked_about(self):
        # None, not False. It is the difference between refusing and
        # not knowing, and `info` exists "for choosing, never for
        # validating".
        self.assertIsNone(self.provider({"m": {"ctx": 8192}}).sees())
        self.assertIsNone(self.provider({}).sees())

    def test_it_answers_about_the_model_you_name(self):
        p = self.provider({"a": {"vision": True}, "b": {"vision": False}})
        self.assertIs(p.sees("a"), True)
        self.assertIs(p.sees("b"), False)


class TheAttachGate(unittest.TestCase):
    """Refuse when the record is sure."""

    def why(self, *, local_mmproj=None, sees=None):
        from yvsai.core.imaging import refuse_reason

        return refuse_reason(local=local_mmproj, sees=sees)

    def test_a_local_model_with_a_projector(self):
        self.assertIsNone(self.why(local_mmproj="/m/mmproj.gguf"))

    def test_a_local_model_without_one(self):
        # "" is a local model with no projector; None is no local model
        # at all.
        why = self.why(local_mmproj="", sees=None)
        self.assertIsNotNone(why)
        self.assertIn("projector", why)

    def test_a_hosted_model_recorded_as_seeing(self):
        self.assertIsNone(self.why(sees=True))

    def test_a_hosted_model_recorded_as_text_only(self):
        why = self.why(sees=False)
        self.assertIsNotNone(why)
        self.assertIn("text", why.lower())

    def test_a_hosted_model_nobody_has_a_record_for(self):
        self.assertIsNone(self.why(sees=None, local_mmproj=None))

    def test_a_projector_beats_a_stale_record(self):
        # A local model with a projector in front of you is a fact; a
        # provider record about some other endpoint is not.
        self.assertIsNone(self.why(local_mmproj="/m/mmproj.gguf", sees=None))


class TheReplAsksAboutTheRightModel(unittest.TestCase):
    """A gate wired to the wrong attribute is a gate nobody notices."""

    def repl(self, remote=None, mmproj=""):
        from yvsai.app import Repl

        r = object.__new__(Repl)
        r.remote = remote
        r.settings = {"mmproj": mmproj}
        return r

    def test_a_local_model_with_a_projector_is_allowed(self):
        self.assertIsNone(self.repl(mmproj="/m/mmproj.gguf").image_refusal())

    def test_a_local_model_without_one_is_refused(self):
        self.assertIn("projector", self.repl().image_refusal())

    def test_a_hosted_model_is_never_asked_about_projectors(self):
        # The bug, stated directly: a hosted endpoint has no mmproj and
        # never will, so asking about one refuses every vision model.
        from yvsai.backend.providers import Provider

        p = Provider(name="p", base_url="https://x/v1", model="m")
        self.assertIsNone(self.repl(remote=p, mmproj="").image_refusal())

    def test_a_hosted_model_recorded_as_text_only_is_refused(self):
        from yvsai.backend.providers import Provider

        p = Provider(
            name="p",
            base_url="https://x/v1",
            model="m",
            info={"m": {"vision": False}},
        )
        self.assertIn("text only", self.repl(remote=p).image_refusal())


class PastingIntoTheComposer(unittest.TestCase):
    """An image lands where the cursor was, and stays there."""

    def setUp(self):
        import os

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name

        def restore():
            if self.prev is None:
                os.environ.pop("YVSAI_HOME", None)
            else:
                os.environ["YVSAI_HOME"] = self.prev

        self.addCleanup(restore)

    def test_a_marker_is_neutral_width_throughout(self):
        import unicodedata

        from yvsai.core.imaging import marker

        for n in (1, 2, 12):
            for ch in marker(n):
                with self.subTest(n=n, ch=ch):
                    self.assertNotEqual(
                        unicodedata.east_asian_width(ch),
                        "A",
                        f"{ch!r} drifts inline, where the cursor is",
                    )

    def test_bytes_are_saved_where_they_can_be_found(self):
        from yvsai.core.imaging import save_bytes

        p = save_bytes(b"\x89PNG\r\n\x1a\nnot really", "png")
        self.assertTrue(p.is_file())
        self.assertIn("images", str(p))
        self.assertTrue(str(p).startswith(self.tmp.name))

    def test_two_pastes_do_not_collide(self):
        from yvsai.core.imaging import save_bytes

        a = save_bytes(b"one", "png")
        b = save_bytes(b"two", "png")
        self.assertNotEqual(a, b)
        self.assertEqual(a.read_bytes(), b"one")


class SplittingWhatYouTyped(unittest.TestCase):
    """The markers say where each image goes."""

    def parts(self, text, paths, attached=()):
        from yvsai.core.imaging import compose

        return compose(
            text, [Path(p) for p in paths], [Path(p) for p in attached]
        )

    def test_an_image_between_two_sentences(self):
        # text, image, WHERE IT IS, text.
        got = self.parts(f"this is wrong {MK(1)} but this is fine", ["/a.png"])
        self.assertEqual(
            [p["type"] for p in got], ["text", "image", "text", "text"]
        )
        self.assertEqual(got[0]["text"].strip(), "this is wrong")
        self.assertEqual(got[1]["path"], Path("/a.png"))
        self.assertIn("/a.png", got[2]["text"])
        self.assertIs(got[2]["stamp"], False)
        self.assertEqual(got[3]["text"].strip(), "but this is fine")

    def test_two_images_keep_their_order(self):
        got = self.parts(f"a {MK(1)} b {MK(2)} c", ["/one.png", "/two.png"])
        images = [p["path"].name for p in got if p["type"] == "image"]
        self.assertEqual(images, ["one.png", "two.png"])

    def test_reordering_the_markers_reorders_the_images(self):
        # The point of putting them in the text: moving one moves the
        # image, because the text is the record of what you meant.
        got = self.parts(f"a {MK(2)} b {MK(1)} c", ["/one.png", "/two.png"])
        images = [p["path"].name for p in got if p["type"] == "image"]
        self.assertEqual(images, ["two.png", "one.png"])

    def test_a_deleted_marker_drops_its_image(self):
        # You backspaced over it. It is not attached any more, and
        # sending it anyway would be sending something you removed.
        got = self.parts(f"a {MK(2)} c", ["/one.png", "/two.png"])
        images = [p["path"].name for p in got if p["type"] == "image"]
        self.assertEqual(images, ["two.png"])

    def test_an_img_attachment_goes_after_the_text(self):
        got = self.parts("look at this", [], attached=["/a.png"])
        self.assertEqual([p["type"] for p in got], ["text", "image"])

    def test_no_images_is_just_text(self):
        from yvsai.core.imaging import compose

        self.assertEqual(compose("plain message", []), [])

    def test_a_marker_alone_needs_no_empty_text_part(self):
        # No EMPTY text part. The path line is not empty and is the
        # point.
        got = self.parts(MK(1), ["/a.png"])
        self.assertEqual([p["type"] for p in got], ["image", "text"])
        self.assertIn("/a.png", got[1]["text"])
        self.assertFalse(
            [p for p in got if p["type"] == "text" and not p["text"].strip()]
        )


class TheBarCountsAnImageAsAnImage(unittest.TestCase):
    """One screenshot read as fifty thousand tokens in the status bar."""

    def pct(self, history, window=100_000):
        from yvsai.app import Repl

        r = object.__new__(Repl)
        r.history = history
        r.effective_ctx = lambda: window
        r._pct_cache = None
        r._prefix_tokens = 0
        # No measurement yet, so ctx_pct falls back to the estimate
        r._last_prompt_tokens = 0
        r._measured_at = 0
        return r.ctx_pct()

    def image(self, kb=150):
        from yvsai.core.client import Message

        return Message(
            "user",
            [
                {"type": "text", "text": "look at this"},
                {
                    "type": "image_url",
                    "image_url": {
                        "url": "data:image/png;base64," + "A" * (kb * 1024)
                    },
                },
            ],
        )

    def test_an_image_does_not_fill_the_window(self):
        self.assertLess(self.pct([self.image()]), 5)

    def test_it_costs_something_though(self):
        # The control. Counting it as nothing would be the same error
        # the other way, and an image is real tokens.
        self.assertGreater(self.pct([self.image()], window=20_000), 0)

    def test_plain_text_is_measured_as_before(self):
        from yvsai.core.client import Message

        msgs = [Message("user", "x" * 40_000)]
        self.assertEqual(self.pct(msgs, window=10_000), 100)

    def test_it_agrees_with_what_compaction_would_say(self):
        # Two counters disagreeing about one conversation is how a bar
        # says 4% while compaction fires.
        from yvsai.core.compaction import messages_tokens

        msgs = [self.image(), self.image(kb=40)]
        self.assertAlmostEqual(
            self.pct(msgs),
            min(100, round(100 * messages_tokens(msgs) / 100_000)),
            delta=1,
        )


class TheBarCostsNothingPerFrame(unittest.TestCase):
    """`toolbar()` runs on every repaint, and it calls ctx_pct()."""

    def repl(self, n=400):
        from yvsai.app import Repl
        from yvsai.core.client import Message

        r = object.__new__(Repl)
        r.history = [Message("user", "x" * 400) for _ in range(n)]
        r.effective_ctx = lambda: 100_000
        r._pct_cache = None
        r._prefix_tokens = 0
        # No measurement, so ctx_pct takes the estimate path
        r._last_prompt_tokens = 0
        r._measured_at = 0
        return r

    def test_repeated_calls_do_not_recount(self):
        seen = []
        r = self.repl()
        real = __import__(
            "yvsai.core.compaction", fromlist=["messages_tokens"]
        ).messages_tokens

        def counted(msgs):
            seen.append(1)
            return real(msgs)

        # anchored_tokens is what ctx_pct calls now; messages_tokens is
        # reached through it.
        import yvsai.core.compaction as comp_mod

        comp_mod.messages_tokens = counted
        try:
            for _ in range(20):
                r.ctx_pct()
        finally:
            comp_mod.messages_tokens = real
        self.assertLessEqual(
            len(seen),
            1,
            f"counted the history {len(seen)} times for 20 frames",
        )

    def test_a_new_message_is_counted(self):
        # The control. A cache that never refreshes is a bar that stops
        # moving, which is worse than one that costs something.
        from yvsai.core.client import Message

        r = self.repl(n=10)
        before = r.ctx_pct()
        r.history.append(Message("user", "y" * 400_000))
        r.invalidate_ctx()
        self.assertGreater(r.ctx_pct(), before)

    def test_the_prefix_counts_too(self):
        # What the number now means: how full the window actually is.
        r = self.repl(n=1)
        bare = r.ctx_pct()
        r._prefix_tokens = 20_000
        r.invalidate_ctx()
        self.assertGreater(r.ctx_pct(), bare)


class TheMarkerDoesNotBreakSql(unittest.TestCase):
    r"""`\x00parts\x00` made every image message report length zero."""

    def setUp(self):
        import os
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name

        def restore():
            if self.prev is None:
                os.environ.pop("YVSAI_HOME", None)
            else:
                os.environ["YVSAI_HOME"] = self.prev

        self.addCleanup(restore)

    def stored(self, content):
        from yvsai.store.db import db

        d = db()
        sid = d.new_session("local", "{}")
        d.add_message(sid, 0, "user", content)
        return d, sid

    def test_sql_can_measure_an_image_message(self):
        d, sid = self.stored(parts(20_000))
        n = (
            d._conn()
            .execute(
                "SELECT LENGTH(content) n FROM messages WHERE session_id=?",
                (sid,),
            )
            .fetchone()["n"]
        )
        self.assertGreater(n, 1000, "SQL sees an image message as empty")

    def test_no_nul_reaches_the_column(self):
        d, sid = self.stored(parts(100))
        raw = (
            d._conn()
            .execute("SELECT content FROM messages WHERE session_id=?", (sid,))
            .fetchone()["content"]
        )
        self.assertNotIn("\x00", raw)

    def test_it_still_comes_back_as_parts(self):
        d, sid = self.stored(parts(100))
        back = d.load_messages(sid)[0]["content"]
        self.assertIsInstance(back, list)
        self.assertEqual(back[1]["type"], "image_url")

    def test_a_json_looking_string_is_still_a_string(self):
        d, sid = self.stored('[{"type": "text", "text": "hi"}]')
        self.assertIsInstance(d.load_messages(sid)[0]["content"], str)


class TheMarkerIsOneToken(unittest.TestCase):
    """`◉1` was a bullet with a number after it, and read as one."""

    def test_it_is_bracketed(self):
        from yvsai.core.imaging import marker

        self.assertTrue(marker(1).startswith("["))
        self.assertTrue(marker(1).endswith("]"))

    def test_it_round_trips(self):
        # Whatever it looks like, compose has to find it again.
        from pathlib import Path as _P

        from yvsai.core.imaging import compose, marker

        got = compose(f"a {marker(1)} b", [_P("/x.png")], [])
        self.assertEqual(
            [p["type"] for p in got][:3], ["text", "image", "text"]
        )

    def test_every_glyph_in_it_is_one_cell(self):
        from rich.cells import cell_len

        from yvsai.core.imaging import marker

        for ch in marker(1):
            self.assertEqual(cell_len(ch), 1, repr(ch))


class TheStampWrapsEverything(unittest.TestCase):
    def built(self, text, paths_):
        from pathlib import Path as _P

        from yvsai.core import clock, provenance
        from yvsai.core.imaging import compose

        stamped = clock.stamp_user(provenance.user_message(text))
        return compose(stamped, [_P(x) for x in paths_], [])

    def texts(self, parts):
        return [p["text"] for p in parts if p["type"] == "text"]

    def test_the_words_appear_once(self):
        got = self.built(
            f"the sigil in {MK(1)} is fine but the bar in {MK(2)} wraps",
            ["/a.png", "/b.png"],
        )
        joined = " ".join(self.texts(got))
        self.assertEqual(joined.count("is fine but the bar in"), 1, joined)
        self.assertEqual(joined.count("wraps"), 1, joined)

    def test_the_envelope_opens_first_and_closes_last(self):
        got = self.built(f"look {MK(1)} closely", ["/a.png"])
        texts = self.texts(got)
        self.assertIn("<user_message_", texts[0])
        self.assertIn("</user_message_", texts[-1])

    def test_the_stamp_is_at_the_front(self):
        got = self.built(f"{MK(1)} what is this", ["/a.png"])
        self.assertRegex(self.texts(got)[0], r"\[\d{4}-\d\d-\d\d ")

    def test_an_image_only_message_still_carries_the_stamp(self):
        got = self.built(MK(1), ["/a.png"])
        self.assertRegex(self.texts(got)[0], r"\[\d{4}-\d\d-\d\d ")
        self.assertIn("</user_message_", self.texts(got)[-1])

    def test_the_image_lands_where_the_marker_was(self):
        # What the marker's position is FOR: "the bar in [⧉ 2]" has to
        # put that picture there, or the model cannot tell which one
        # you mean.
        got = self.built(f"first {MK(1)} second {MK(2)} third", ["/a", "/b"])
        kinds = [p["type"] for p in got]
        self.assertEqual(kinds.count("image"), 2)
        order = [p["path"].name if p["type"] == "image" else "t" for p in got]
        self.assertLess(order.index("a"), order.index("b"))


class AMarkerDeletesWhole(unittest.TestCase):
    """Backspacing through `[⧉ 1]` left `[⧉ 1`, then `[⧉ `."""

    def screen(self):
        import tempfile
        from pathlib import Path as _P

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        return Screen(
            theme.get(theme.DEFAULT),
            str(_P(tempfile.mkdtemp()) / "h"),
            Transcript(),
        )

    def press(self, sc, key, text, pos=None):
        b = sc.input.buffer
        b.text = text
        b.cursor_position = len(text) if pos is None else pos

        class Event:
            current_buffer = b
            arg = 1

        matches = [
            x
            for x in sc.app.key_bindings.bindings
            if tuple(str(k) for k in x.keys) == (str(key),) and x.filter()
        ]
        self.assertTrue(matches, f"nothing bound to {key}")
        matches[-1].handler(Event())
        return b.text

    def keys(self):
        from prompt_toolkit.keys import Keys

        return Keys.ControlH, Keys.Delete

    def test_backspace_takes_the_whole_marker(self):
        bs, _ = self.keys()
        sc = self.screen()
        t = f"look {MK(1)} here"
        self.assertEqual(self.press(sc, bs, t, t.index("]") + 1), "look  here")

    def test_delete_takes_it_forwards(self):
        _, de = self.keys()
        sc = self.screen()
        t = f"look {MK(1)} here"
        self.assertEqual(self.press(sc, de, t, t.index("[")), "look  here")

    def test_ordinary_text_still_goes_one_at_a_time(self):
        # The control. Swallowing a word would be a worse bug than the
        # one being fixed.
        bs, de = self.keys()
        sc = self.screen()
        self.assertEqual(self.press(sc, bs, "hello"), "hell")
        self.assertEqual(self.press(sc, de, "hello", 0), "ello")

    def test_the_cursor_cannot_be_inside_one(self):
        sc = self.screen()
        b = sc.input.buffer
        t = f"ab {MK(1)} cd"
        lo, hi = t.index("["), t.index("]") + 1
        b.text = t
        for p in range(lo + 1, hi):
            b.cursor_position = 0
            b.cursor_position = p
            self.assertIn(b.cursor_position, (lo, hi), f"landed at {p}")

    def test_walking_across_it_skips_it(self):
        sc = self.screen()
        b = sc.input.buffer
        t = f"ab {MK(1)} cd"
        lo, hi = t.index("["), t.index("]") + 1
        b.text = t
        b.cursor_position = 0
        seen = set()
        for _ in range(len(t)):
            b.cursor_position = min(len(t), b.cursor_position + 1)
            seen.add(b.cursor_position)
        self.assertFalse(
            seen & set(range(lo + 1, hi)), f"stopped inside: {sorted(seen)}"
        )
        self.assertIn(lo, seen)
        self.assertIn(hi, seen)

    def test_ordinary_text_is_not_snapped(self):
        # The control. A guard that moved the caret in prose would make
        # the composer unusable and every assertion above would still
        # pass.
        sc = self.screen()
        b = sc.input.buffer
        b.text = "just some words"
        for p in range(len(b.text) + 1):
            b.cursor_position = p
            self.assertEqual(b.cursor_position, p)


class ADeletedMarkerAttachesNothing(unittest.TestCase):
    def send(self, text, pasted):
        """What _send would build, and what it would announce."""
        from pathlib import Path as _P

        from yvsai.core import clock, provenance
        from yvsai.core.imaging import compose

        stamped = clock.stamp_user(provenance.user_message(text))
        ordered = compose(stamped, [_P(x) for x in pasted], [])
        shown = [p["path"].name for p in ordered if p["type"] == "image"]
        return ordered, shown

    def test_no_note_when_the_marker_is_gone(self):
        _ordered, shown = self.send("Hi", ["/a.png"])
        self.assertEqual(shown, [])

    def test_and_no_image_on_the_wire(self):
        ordered, _shown = self.send("Hi", ["/a.png"])
        self.assertFalse([p for p in ordered if p["type"] == "image"])

    def test_a_kept_marker_still_announces(self):
        # The control.
        _ordered, shown = self.send(f"Hi {MK(1)}", ["/a.png"])
        self.assertEqual(shown, ["a.png"])

    def test_the_source_decides_on_the_images(self):
        # Not on whether compose returned anything, which is the bug.
        import inspect

        from yvsai import app as A

        src = inspect.getsource(A.Repl._send)
        i = src.index("ordered = imaging.compose")
        self.assertIn("if shown:", src[i : i + 1400])
