from __future__ import annotations

import threading
import time
import unittest
from unittest import mock

from tests.fake_daemon import FakeDaemon
from tests.test_telegram_approval import _App, _Case
from yvsai.core import compaction
from yvsai.core.telegram import glue, proto
from yvsai.tools.registry import KIT_CORE, Tool, registry
from yvsai.tools.remote_message import RemoteMessage

NAME = "remote_message_user"


def _said(ok=True, why=None):
    def answer(m):
        if m.get("t") != "say":
            return []
        out = {"t": "said", "id": m["id"], "ok": ok}
        if why:
            out["why"] = why
        return [out]

    return answer


class _Registry(_Case):
    """The registry is the process's; every test leaves it as it found it."""

    def setUp(self):
        super().setUp()
        saved = (
            dict(registry.tools),
            dict(registry.parked),
            set(registry.held),
            set(registry.unparked),
            registry.tools_enabled,
            RemoteMessage.remote_message_hook,
        )

        def restore():
            registry.tools.clear()
            registry.tools.update(saved[0])
            registry.parked.clear()
            registry.parked.update(saved[1])
            registry.held.clear()
            registry.held.update(saved[2])
            registry.unparked.clear()
            registry.unparked.update(saved[3])
            registry.tools_enabled = saved[4]
            RemoteMessage.remote_message_hook = saved[5]

        self.addCleanup(restore)
        registry.tools_enabled = True
        registry.tools.pop(NAME, None)
        registry.parked.pop(NAME, None)
        registry.held.discard(NAME)


class _Extra(Tool):
    name = "zz_some_extra"
    description = "an extra the kit parks"
    parameters = {"type": "object", "properties": {}}

    def run(self, **kw):
        return "ok"


class TheToolIsHeld(_Registry):
    def sent(self) -> list[str]:
        return [s["function"]["name"] for s in registry.tool_schemas() or []]

    def test_a_fresh_request_carries_it_with_nothing_searched(self):
        self.assertNotIn(NAME, KIT_CORE)
        with mock.patch.object(registry, "kit_defer_count", 0):
            registry.add_tool(_Extra())
            self.attached()
            names = self.sent()
        self.assertIn(NAME, names)
        self.assertNotIn(NAME, registry.unparked)
        self.assertIn(NAME, registry.held)

    def test_the_control_an_extra_beside_it_is_parked(self):
        with mock.patch.object(registry, "kit_defer_count", 0):
            registry.add_tool(_Extra())
            self.attached()
            names = self.sent()
        self.assertNotIn("zz_some_extra", names)
        self.assertIn("zz_some_extra", registry.parked)

    def test_no_daemon_offers_no_phone(self):
        app = _App()
        self.assertIsNone(glue.attach(app))
        self.assertNotIn(NAME, registry.tools)
        self.assertIsNone(RemoteMessage.remote_message_hook)

    def test_letting_go_takes_it_away(self):
        app, _ = self.attached()
        self.assertIn(NAME, registry.tools)
        glue.detach(app)
        glue.drop_tool()
        self.assertNotIn(NAME, registry.tools)
        self.assertNotIn(NAME, registry.held)
        self.assertNotIn(NAME, registry.parked)
        self.assertIsNone(RemoteMessage.remote_message_hook)

    def test_attached_mid_turn_it_waits_for_the_turn_to_end(self):
        """A boot's attach that lands while the first turn runs puts it in at
        that turn's end, never between two of its rounds."""
        app = _App()
        release = threading.Event()
        app._worker = threading.Thread(target=release.wait, daemon=True)
        app._worker.start()
        self.addCleanup(release.set)
        fake = FakeDaemon().start()
        self.addCleanup(fake.stop)
        self.assertIsNotNone(glue.attach(app))
        self.addCleanup(lambda: glue.detach(app))
        self.assertNotIn(NAME, registry.tools)
        glue.turn_end(app, 0, False)
        self.assertIn(NAME, registry.tools)
        self.assertIn(NAME, registry.held)

    def test_a_command_on_the_worker_is_an_explicit_edit(self):
        """`/telegram on` runs on the worker; it is the user's edit and the
        tool goes in at once."""
        app = _App()
        app._worker = threading.current_thread()
        fake = FakeDaemon().start()
        self.addCleanup(fake.stop)
        self.assertIsNotNone(glue.attach(app))
        self.addCleanup(lambda: glue.detach(app))
        self.assertIn(NAME, registry.tools)


class ItsDescriptionNamesNoVendor(unittest.TestCase):
    def test_no_vendor(self):
        self.assertNotIn("telegram", RemoteMessage.description.lower())
        self.assertNotIn("telegram", RemoteMessage.display.lower())

    def test_it_is_short(self):
        self.assertLess(compaction.est_tokens(RemoteMessage.description), 120)

    def test_it_says_markdown_and_where_a_file_goes(self):
        d = RemoteMessage.description
        self.assertIn("Markdown", d)
        self.assertIn("present_file", d)
        self.assertNotIn("<b>", d)

    def test_every_parameter_is_described(self):
        for k, v in RemoteMessage.parameters["properties"].items():
            with self.subTest(k=k):
                self.assertTrue(v.get("description"))


class TheToolAlone(unittest.TestCase):
    def setUp(self):
        was = RemoteMessage.remote_message_hook
        self.addCleanup(setattr, RemoteMessage, "remote_message_hook", was)

    def test_no_phone_says_so_rather_than_raising(self):
        RemoteMessage.remote_message_hook = None
        out = RemoteMessage().run(text="hi")
        self.assertTrue(out.startswith("Not sent"), out)
        self.assertNotIn("telegram", out.lower())

    def test_empty_text_is_refused(self):
        RemoteMessage.remote_message_hook = lambda text, wait: "x"
        self.assertIn("text", RemoteMessage().run(text="  ").lower())

    def test_wait_is_coerced_from_a_string(self):
        got = {}

        def hook(text, wait):
            got["wait"] = wait
            return "Sent to your phone."

        RemoteMessage.remote_message_hook = hook
        RemoteMessage().run(text="which one?", wait="true")
        self.assertIs(got["wait"], True)

    def test_the_row_says_what_became_of_it(self):
        t = RemoteMessage()
        for result, word in (
            ("Sent to your phone.", "sent"),
            ("Their reply: yes", "replied"),
            ("No reply yet — they have not answered.", "no reply"),
            ("Stopped waiting for their reply.", "stopped"),
            ("Not sent: no phone is paired.", "not sent"),
            ("Not confirmed: the phone bridge stopped.", "unconfirmed"),
        ):
            with self.subTest(result=result):
                self.assertEqual(t.view({}, result)["summary"], word)


class _Phone(_Registry):
    def call(self, app, text, wait=False, limit=5.0):
        return glue.remote_message(app, text, wait, limit=limit)


class SendsAndSaysWhatHappened(_Phone):
    def test_a_message_that_went(self):
        app, fake = self.attached()
        fake.answers["say"] = _said(True)
        self.assertEqual(
            self.call(app, "build is green"), "Sent to your phone."
        )
        say = fake.wait_for(lambda m: m["t"] == "say")
        self.assertEqual(say["text"], "build is green")
        self.assertEqual(say["kind"], "message")
        self.assertFalse(say["wait"])
        self.assertIn("away", say)

    def test_the_tool_goes_through_the_glue(self):
        app, fake = self.attached()
        fake.answers["say"] = _said(True)
        out = registry.tools[NAME].run(text="hi")
        self.assertEqual(out, "Sent to your phone.")

    def test_a_refusal_is_said_in_this_programs_words(self):
        app, fake = self.attached()
        fake.answers["say"] = _said(False, "not reachable")
        out = self.call(app, "hi")
        self.assertTrue(out.startswith("Not sent"), out)
        self.assertIn("terminal", out)

    def test_the_services_name_never_reaches_the_model(self):
        app, fake = self.attached()
        fake.answers["say"] = _said(False, "cannot reach Telegram")
        out = self.call(app, "hi")
        self.assertTrue(out.startswith("Not sent"), out)
        self.assertNotIn("telegram", out.lower())

    def test_a_daemon_that_says_nothing_is_not_called_sent(self):
        app, fake = self.attached()
        fake.answers["say"] = lambda m: []
        with mock.patch.object(glue, "SAID_S", 0.3):
            out = self.call(app, "hi")
        self.assertTrue(out.startswith("Not confirmed"), out)

    def test_a_daemon_that_dies_is_not_called_sent(self):
        app, fake = self.attached()

        def die(m):
            threading.Timer(0.05, fake.stop).start()
            return []

        fake.answers["say"] = die
        out = self.call(app, "hi")
        self.assertTrue(out.startswith(("Not confirmed", "Not sent")), out)

    def test_not_sent_and_unconfirmed_answered_nothing(self):
        self.assertFalse(glue._went("Not sent: no phone is paired."))
        self.assertFalse(
            glue._went("Not confirmed: the phone bridge stopped.")
        )
        self.assertTrue(glue._went("Sent to your phone."))
        self.assertTrue(glue._went("Their reply: yes"))


class WaitReturnsTheReply(_Phone):
    def test_the_reply_is_the_result(self):
        app, fake = self.attached()
        fake.answers["say"] = lambda m: [
            {"t": "said", "id": m["id"], "ok": True},
            {"t": "reply", "id": m["id"], "text": "the second one"},
        ]
        out = self.call(app, "which one?", wait=True)
        self.assertEqual(out, "Their reply: the second one")
        say = fake.wait_for(lambda m: m["t"] == "say")
        self.assertTrue(say["wait"])

    def test_silence_is_no_reply_and_never_a_denial(self):
        app, fake = self.attached()
        fake.answers["say"] = _said(True)
        out = self.call(app, "still there?", wait=True, limit=0.4)
        self.assertTrue(out.startswith("No reply"), out)
        self.assertNotIn("deni", out.lower())

    def test_esc_stops_the_wait(self):
        app, fake = self.attached()
        fake.answers["say"] = _said(True)
        threading.Timer(0.3, app._interrupt.set).start()
        t0 = time.monotonic()
        out = self.call(app, "which?", wait=True, limit=10.0)
        self.assertLess(time.monotonic() - t0, 3.0)
        self.assertTrue(out.startswith("Stopped"), out)

    def test_the_phones_stop_stops_it_too(self):
        app, fake = self.attached()
        fake.answers["say"] = lambda m: [
            {"t": "said", "id": m["id"], "ok": True},
            {"t": "stop"},
        ]
        out = self.call(app, "which?", wait=True, limit=10.0)
        self.assertTrue(out.startswith("Stopped"), out)

    def test_a_wait_that_runs_out_ends_at_the_daemon(self):
        """The end of the wait is said to it."""
        app, fake = self.attached()
        fake.answers["say"] = _said(True)
        out = self.call(app, "still there?", wait=True, limit=0.2)
        self.assertTrue(out.startswith("No reply"), out)
        say = fake.wait_for(lambda m: m["t"] == "say")
        close = fake.wait_for(lambda m: m["t"] == "say_close")
        self.assertEqual(close["id"], say["id"])
        self.assertIsNone(proto.check(close, proto.IN))

    def test_a_stopped_wait_ends_at_the_daemon(self):
        app, fake = self.attached()
        fake.answers["say"] = _said(True)
        threading.Timer(0.2, app._interrupt.set).start()
        out = self.call(app, "which?", wait=True, limit=10.0)
        self.assertTrue(out.startswith("Stopped"), out)
        say = fake.wait_for(lambda m: m["t"] == "say")
        close = fake.wait_for(lambda m: m["t"] == "say_close")
        self.assertEqual(close["id"], say["id"])

    def test_an_unconfirmed_wait_ends_at_the_daemon_too(self):
        app, fake = self.attached()
        fake.answers["say"] = lambda m: []
        with mock.patch.object(glue, "SAID_S", 0.3):
            out = self.call(app, "which?", wait=True)
        self.assertTrue(out.startswith("Not confirmed"), out)
        close = fake.wait_for(lambda m: m["t"] == "say_close")
        self.assertIsNotNone(close)

    def test_no_wait_no_close(self):
        app, fake = self.attached()
        fake.answers["say"] = _said(True)
        self.call(app, "fyi")
        self.assertIsNone(fake.wait_for(lambda m: m["t"] == "say_close", 0.4))

    def test_a_reply_after_the_wait_is_a_new_message(self):
        """A reply that crossed the wait's end on the way is a message from
        their phone, and a turn: nobody waits for it any more."""
        app, fake = self.attached()
        fake.answers["say"] = _said(True)
        submitted = []
        app._submit = lambda text, **k: submitted.append((text, k))
        self.call(app, "still there?", wait=True, limit=0.2)
        say = fake.wait_for(lambda m: m["t"] == "say")
        fake.push({"t": "reply", "id": say["id"], "text": "yes, sorry"})
        for _ in range(100):
            if submitted:
                break
            time.sleep(0.02)
        self.assertEqual(submitted, [("yes, sorry", {"telegram": True})])


if __name__ == "__main__":
    unittest.main()
