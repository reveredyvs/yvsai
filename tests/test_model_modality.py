from __future__ import annotations

import unittest

from yvsai.backend.providers import Provider
from yvsai.commands.model import model_hint


def prov(**info):
    p = Provider(name="p", base_url="http://x/v1", model="m")
    p.models = sorted(info)
    p.info = dict(info)
    return p


class TheHintSaysWhatItCanSee(unittest.TestCase):
    def test_a_model_that_sees_is_marked(self):
        p = prov(m={"vision": True})
        self.assertIn("vision", model_hint(p, "m"))

    def test_a_model_that_does_not_is_marked_too(self):
        p = prov(m={"vision": False})
        self.assertIn("text only", model_hint(p, "m"))

    def test_a_model_nobody_stated_says_nothing_about_it(self):
        """Absence is the signal, the way a healthy machine gets no mark on the
        status line."""
        p = prov(m={"ctx": 128000})
        hint = model_hint(p, "m")
        self.assertNotIn("vision", hint)
        self.assertNotIn("text only", hint)

    def test_it_sits_beside_the_window_and_the_price(self):
        p = prov(m={"ctx": 128000, "in": 3.0, "out": 15.0, "vision": True})
        hint = model_hint(p, "m")
        self.assertIn("128k", hint)
        self.assertIn("vision", hint)

    def test_the_hint_is_still_one_short_line(self):
        p = prov(m={"ctx": 1000000, "in": 3.0, "out": 15.0, "vision": True})
        self.assertLessEqual(len(model_hint(p, "m")), 48)


class SayingItYourself(unittest.TestCase):
    """For the endpoints that publish nothing."""

    def test_a_model_can_be_declared_as_seeing(self):
        p = prov()
        p.declare_vision("m", True)
        self.assertIs(p.sees("m"), True)

    def test_and_as_not_seeing(self):
        p = prov()
        p.declare_vision("m", False)
        self.assertIs(p.sees("m"), False)

    def test_and_put_back_to_not_stated(self):
        """Undoing a mistake has to reach "nobody said", not "said no"."""
        p = prov(m={"vision": True})
        p.declare_vision("m", None)
        self.assertIsNone(p.sees("m"))

    def test_declaring_does_not_disturb_the_rest_of_the_record(self):
        p = prov(m={"ctx": 128000, "in": 3.0, "out": 15.0})
        p.declare_vision("m", True)
        self.assertEqual(p.info["m"]["ctx"], 128000)

    def test_a_model_with_no_record_at_all_gains_one(self):
        p = prov()
        p.declare_vision("brand-new", True)
        self.assertIs(p.sees("brand-new"), True)


class ARefreshMustNotUndoIt(unittest.TestCase):
    """A fetch overwrites `info` wholesale."""

    def test_a_declared_fact_survives_a_refresh(self):
        from yvsai.backend.providers import providers as reg

        p = prov()
        p.declare_vision("m", True)
        reg.remember_models(p, ["m"], [{"id": "m"}])
        self.assertIs(p.sees("m"), True)

    def test_but_the_endpoint_wins_where_it_states_one(self):
        """A declaration is for the silence, not for arguing with the answer."""
        from yvsai.backend.providers import providers as reg

        p = prov()
        p.declare_vision("m", True)
        reg.remember_models(
            p,
            ["m"],
            [{"id": "m", "architecture": {"input_modalities": ["text"]}}],
        )
        self.assertIs(p.sees("m"), False)


class SayingSoOnTheSwitch(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render as R
        from yvsai.ui import theme
        from yvsai.ui.screen import Transcript

        self.tr = Transcript()
        R.set_sink(self.tr)
        R.set_transcript(self.tr)
        self.addCleanup(R.set_sink, None)
        self.addCleanup(R.set_transcript, None)

        class App:
            t = theme.get("fool")
            history: list = []

        self.app = App()

    def shown(self):
        return "".join(txt for _s, txt in self.tr.formatted())

    def convo_with(self, n):
        from yvsai.core.client import Message

        parts = [{"type": "text", "text": "look"}]
        parts += [
            {"type": "image_url", "image_url": {"url": "x"}} for _ in range(n)
        ]
        return [Message("user", parts)]

    def test_it_names_how_many_will_not_be_sent(self):
        from yvsai.commands.model import say_about_images

        self.app.history = self.convo_with(3)
        say_about_images(self.app, prov(m={"vision": False}))
        self.assertIn("3 image", self.shown())

    def test_it_says_they_are_not_lost(self):
        from yvsai.commands.model import say_about_images

        self.app.history = self.convo_with(1)
        say_about_images(self.app, prov(m={"vision": False}))
        self.assertIn("switch back", self.shown())

    def test_a_model_that_sees_says_nothing(self):
        from yvsai.commands.model import say_about_images

        self.app.history = self.convo_with(3)
        say_about_images(self.app, prov(m={"vision": True}))
        self.assertEqual(self.shown().strip(), "")

    def test_a_conversation_with_no_images_says_nothing(self):
        from yvsai.commands.model import say_about_images

        self.app.history = []
        say_about_images(self.app, prov(m={"vision": False}))
        self.assertEqual(self.shown().strip(), "")

    def test_an_unstated_model_says_nothing(self):
        from yvsai.commands.model import say_about_images

        self.app.history = self.convo_with(2)
        say_about_images(self.app, prov(m={"ctx": 1000}))
        self.assertEqual(self.shown().strip(), "")

    def test_counting_ignores_plain_text_turns(self):
        from yvsai.commands.model import count_images
        from yvsai.core.client import Message

        h = [Message("user", "no pictures here"), Message("assistant", "ok")]
        self.assertEqual(count_images(h), 0)
