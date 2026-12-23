"""A conversation with images, sent to a model that cannot see."""

from __future__ import annotations

import unittest

from yvsai.core.client import ChatClient, Message, strip_images


def img(url="data:image/png;base64,AAAA"):
    return {"type": "image_url", "image_url": {"url": url}}


def txt(s):
    return {"type": "text", "text": s}


class StrippingTheParts(unittest.TestCase):
    def test_an_image_part_is_removed(self):
        out, n = strip_images([Message("user", [txt("look"), img()])])
        self.assertEqual(n, 1)
        kinds = [p["type"] for p in out[0].content]
        self.assertNotIn("image_url", kinds)

    def test_the_text_beside_it_survives(self):
        out, _ = strip_images([Message("user", [txt("look at this"), img()])])
        joined = " ".join(p.get("text", "") for p in out[0].content)
        self.assertIn("look at this", joined)

    def test_a_marker_takes_its_place(self):
        """ "what is wrong with this?" with the picture silently gone is a
        question with no subject, and the model answers it regardless."""
        out, _ = strip_images([Message("user", [txt("look"), img()])])
        joined = " ".join(p.get("text", "") for p in out[0].content)
        self.assertIn("image", joined.lower())
        self.assertIn("omitted", joined.lower())

    def test_several_images_are_all_counted(self):
        out, n = strip_images(
            [Message("user", [txt("a"), img(), img(), img()])]
        )
        self.assertEqual(n, 3)
        self.assertEqual(
            sum(1 for p in out[0].content if p["type"] == "image_url"), 0
        )

    def test_images_across_several_messages_are_counted_together(self):
        out, n = strip_images(
            [
                Message("user", [txt("one"), img()]),
                Message("assistant", "sure"),
                Message("user", [txt("two"), img()]),
            ]
        )
        self.assertEqual(n, 2)
        self.assertEqual(len(out), 3)

    def test_a_message_that_was_only_an_image_still_says_something(self):
        """An image pasted with no caption."""
        out, _ = strip_images([Message("user", [img()])])
        joined = " ".join(p.get("text", "") for p in out[0].content)
        self.assertTrue(joined.strip())

    def test_plain_text_messages_are_untouched(self):
        h = [Message("user", "just words"), Message("assistant", "ok")]
        out, n = strip_images(h)
        self.assertEqual(n, 0)
        self.assertEqual([m.content for m in out], ["just words", "ok"])

    def test_a_conversation_with_no_images_is_returned_as_is(self):
        h = [Message("user", "hello")]
        out, n = strip_images(h)
        self.assertEqual(n, 0)
        self.assertEqual(out, h)

    def test_the_original_history_is_not_touched(self):
        """The whole reason it happens here."""
        h = [Message("user", [txt("look"), img()])]
        strip_images(h)
        self.assertEqual(
            sum(1 for p in h[0].content if p["type"] == "image_url"), 1
        )

    def test_roles_and_tool_ids_survive(self):
        h = [
            Message("assistant", "", tool_calls=[{"id": "c1"}]),
            Message("tool", "result", tool_call_id="c1"),
            Message("user", [txt("and this"), img()]),
        ]
        out, _ = strip_images(h)
        self.assertEqual([m.role for m in out], ["assistant", "tool", "user"])
        self.assertEqual(out[0].tool_calls, [{"id": "c1"}])
        self.assertEqual(out[1].tool_call_id, "c1")


class OnTheWire(unittest.TestCase):
    def body(self, settings=None):
        c = ChatClient("http://x/v1")
        h = [Message("user", [txt("look"), img()])]
        return c.chat_body(h, {"_model_id": "m", **(settings or {})})

    def test_by_default_images_go_out(self):
        """The control."""
        parts = self.body()["messages"][0]["content"]
        self.assertTrue(any(p["type"] == "image_url" for p in parts))

    def test_a_model_known_not_to_see_gets_none(self):
        parts = self.body({"_no_images": True})["messages"][0]["content"]
        self.assertFalse(any(p["type"] == "image_url" for p in parts))

    def test_and_still_gets_the_words(self):
        parts = self.body({"_no_images": True})["messages"][0]["content"]
        joined = " ".join(p.get("text", "") for p in parts)
        self.assertIn("look", joined)

    def test_the_flag_itself_is_not_sent_to_the_provider(self):
        """`_`-prefixed settings are ours."""
        self.assertNotIn("_no_images", self.body({"_no_images": True}))


class OnlyWhenTheEndpointSaidSo(unittest.TestCase):
    """`sees()` has three answers and the middle one is the common one."""

    def prov(self, vision):
        from yvsai.backend.providers import Provider

        p = Provider(name="p", base_url="http://x/v1", model="m")
        if vision is not None:
            p.info = {"m": {"vision": vision}}
        return p

    def flag(self, vision):
        from yvsai.backend.providers import chat_settings

        return chat_settings({}, self.prov(vision)).get("_no_images")

    def test_a_model_stated_as_text_only_strips(self):
        self.assertTrue(self.flag(False))

    def test_a_model_stated_as_seeing_does_not(self):
        self.assertFalse(self.flag(True))

    def test_a_model_nobody_recorded_does_not(self):
        """A week-old list that has not caught up with a model gaining vision
        is not a reason to drop your screenshots."""
        self.assertFalse(self.flag(None))

    def test_no_provider_at_all_does_not(self):
        from yvsai.backend.providers import chat_settings

        self.assertNotIn("_no_images", chat_settings({}, None))
