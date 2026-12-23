"""The daemon's transport to the Bot API (`core/telegram/api.py`)."""

from __future__ import annotations

import os
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import fake_telegram as ft
from yvsai.core.telegram import api


def _api(test: unittest.TestCase):
    root, fake = ft.FakeTelegram().start()
    test.addCleanup(fake.stop)
    client = api.TelegramAPI(ft.TOKEN, root=root)
    test.addCleanup(client.close)
    return client, fake


class TypedResults(unittest.TestCase):
    """The old client turned every failure into `None`, so a revoked token, a
    second poller and a dead network were one value, and the caller could not
    back off from one and warn about another."""

    def test_ok(self):
        client, _fake = _api(self)
        r = client.get_me()
        self.assertTrue(r.ok)
        self.assertEqual(r.kind, "")
        self.assertEqual(r.value["username"], ft.BOT["username"])

    def test_a_flood_wait_says_how_long(self):
        client, fake = _api(self)
        fake.script("sendMessage", ft.error(429, retry_after=3))
        r = client.send_message(ft.OWNER, "hi")
        self.assertFalse(r.ok)
        self.assertEqual(r.kind, "retry_after")
        self.assertEqual(r.retry_after, 3)

    def test_conflict_unauthorized_and_bad_request(self):
        client, fake = _api(self)
        fake.script("getUpdates", 409)
        fake.script("getMe", 401)
        fake.script(
            "sendMessage",
            ft.error(400, "Bad Request: message thread not found"),
        )
        self.assertEqual(client.get_updates(0, timeout=0).kind, "conflict")
        self.assertEqual(client.get_me().kind, "unauthorized")
        r = client.send_message(ft.OWNER, "hi", message_thread_id=9)
        self.assertEqual(r.kind, "bad_request")
        self.assertIn("message thread not found", r.description)

    def test_a_dropped_connection_is_network(self):
        client, fake = _api(self)
        fake.script("getMe", "drop")
        r = client.get_me()
        self.assertIsNotNone(r)
        self.assertFalse(r.ok)
        self.assertEqual(r.kind, "network")

    def test_a_server_error_is_network(self):
        client, fake = _api(self)
        fake.script("getMe", 502)
        self.assertEqual(client.get_me().kind, "network")

    def test_nothing_is_none(self):
        client, fake = _api(self)
        for answer in ("drop", 401, 409, 429, 400, 500):
            fake.script("getMe", answer)
            self.assertIsNotNone(client.get_me())

    def test_nothing_listens(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        client = api.TelegramAPI(ft.TOKEN, root=f"http://127.0.0.1:{port}")
        self.addCleanup(client.close)
        r = client.get_me()
        self.assertEqual(r.kind, "network")


class OneConnectionIsKept(unittest.TestCase):
    def test_two_calls_one_accept(self):
        client, fake = _api(self)
        self.assertTrue(client.get_me().ok)
        self.assertTrue(client.send_message(ft.OWNER, "hi").ok)
        self.assertEqual(fake.accepts, 1)

    def test_a_dropped_connection_is_opened_again(self):
        client, fake = _api(self)
        fake.script("getMe", "drop")
        self.assertEqual(client.get_me().kind, "network")
        self.assertTrue(client.get_me().ok)
        self.assertEqual(fake.accepts, 2)

    def test_an_idle_connection_is_not_trusted(self):
        client, fake = _api(self)
        client.get_me()
        with mock.patch.object(api, "KEEP_IDLE", -1.0):
            self.assertTrue(client.get_me().ok)
        self.assertEqual(fake.accepts, 2)

    def test_a_request_that_never_left_goes_once_more(self):
        client, fake = _api(self)
        client.get_me()
        client._local.kept.conn.sock.close()
        self.assertTrue(client.send_message(ft.OWNER, "hi").ok)
        self.assertEqual(len(fake.sent("sendMessage")), 1)
        self.assertEqual(fake.accepts, 2)

    def test_each_thread_has_its_own(self):
        import threading

        client, fake = _api(self)
        client.get_me()
        t = threading.Thread(target=client.get_me)
        t.start()
        t.join()
        self.assertEqual(fake.accepts, 2)


class AStallIsCut(unittest.TestCase):
    def test_a_stall_is_network_within_the_read_timeout(self):
        client, fake = _api(self)
        fake.script("getMe", "stall")
        t0 = time.monotonic()
        r = client.call("getMe", {}, timeout=1.0)
        self.assertEqual(r.kind, "network")
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_the_long_poll_reads_ten_seconds_past_its_timeout(self):
        self.assertEqual(api.POLL_READ_EXTRA, 10)
        client, fake = _api(self)
        fake.text("hi")
        r = client.get_updates(0, timeout=50)
        self.assertTrue(r.ok)
        self.assertEqual(fake.sent("getUpdates")[0]["timeout"], 50)

    def test_abort_wakes_a_long_poll(self):
        import threading

        client, _fake = _api(self)
        got = []
        t = threading.Thread(
            target=lambda: got.append(client.get_updates(0, timeout=30))
        )
        t0 = time.monotonic()
        t.start()
        time.sleep(0.3)
        client.abort()
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(got[0].kind, "network")


class IPv4First(unittest.TestCase):
    V6 = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 443, 0, 0))
    V4 = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.2.3.4", 443))

    def _resolve(self, env: dict):
        with (
            mock.patch.object(
                api.socket, "getaddrinfo", return_value=[self.V6, self.V4]
            ),
            mock.patch.dict(os.environ, env, clear=False),
        ):
            return api.resolve_v4_first("api.telegram.org", 443)

    def test_v4_comes_first(self):
        os.environ.pop("YVSAI_TELEGRAM_V6", None)
        got = self._resolve({})
        self.assertEqual(
            [a[0] for a in got], [socket.AF_INET, socket.AF_INET6]
        )

    def test_the_flag_puts_v6_first(self):
        got = self._resolve({"YVSAI_TELEGRAM_V6": "1"})
        self.assertEqual(
            [a[0] for a in got], [socket.AF_INET6, socket.AF_INET]
        )

    def test_the_root_override_is_for_tests(self):
        with mock.patch.dict(
            os.environ, {"YVSAI_TELEGRAM_ROOT": "http://127.0.0.1:9"}
        ):
            self.assertEqual(api.default_root(), "http://127.0.0.1:9")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("YVSAI_TELEGRAM_ROOT", None)
            self.assertEqual(api.default_root(), "https://api.telegram.org")


class AProxyIsHonoured(unittest.TestCase):
    def test_https_proxy_tunnels(self):
        with mock.patch.dict(
            os.environ, {"HTTPS_PROXY": "http://user:pw@proxy.lan:3128"}
        ):
            os.environ.pop("NO_PROXY", None)
            os.environ.pop("no_proxy", None)
            client = api.TelegramAPI(ft.TOKEN, root="https://api.telegram.org")
            conn = client._open()
        self.assertEqual((conn.host, conn.port), ("proxy.lan", 3128))
        self.assertEqual(conn._tunnel_host, "api.telegram.org")
        self.assertIn("Proxy-Authorization", conn._tunnel_headers)

    def test_a_plain_http_root_ignores_it(self):
        with mock.patch.dict(
            os.environ, {"HTTPS_PROXY": "http://proxy.lan:3128"}
        ):
            client = api.TelegramAPI(ft.TOKEN, root="http://127.0.0.1:9")
            conn = client._open()
        self.assertEqual(conn.host, "127.0.0.1")


class AFileIsUploaded(unittest.TestCase):
    def test_send_document_is_multipart(self):
        client, fake = _api(self)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "answer.md"
            p.write_bytes(b"# hello\n\x00\xffbytes")
            r = client.send_document(
                ft.OWNER,
                p,
                caption="the whole answer",
                message_thread_id=101,
                reply_markup={"inline_keyboard": []},
            )
        self.assertTrue(r.ok)
        method, params, files = fake.files_in[-1]
        self.assertEqual(method, "sendDocument")
        self.assertEqual(files["document"]["filename"], "answer.md")
        self.assertEqual(files["document"]["data"], b"# hello\n\x00\xffbytes")
        self.assertEqual(params["chat_id"], ft.OWNER)
        self.assertEqual(params["message_thread_id"], 101)
        self.assertEqual(params["caption"], "the whole answer")
        self.assertEqual(params["reply_markup"], {"inline_keyboard": []})

    def test_send_photo_takes_bytes(self):
        client, fake = _api(self)
        r = client.send_photo(ft.OWNER, ("shot.png", b"\x89PNG"))
        self.assertTrue(r.ok)
        method, _params, files = fake.files_in[-1]
        self.assertEqual(method, "sendPhoto")
        self.assertEqual(files["photo"]["data"], b"\x89PNG")

    def test_a_missing_file_is_bad_request_and_sends_nothing(self):
        client, fake = _api(self)
        r = client.send_document(ft.OWNER, "/nonexistent/x.md")
        self.assertFalse(r.ok)
        self.assertEqual(r.kind, "bad_request")
        self.assertEqual(fake.sent("sendDocument"), [])

    def test_a_file_is_downloaded(self):
        client, fake = _api(self)
        fake.files["files/abc"] = b"voice-bytes"
        path = client.get_file("abc").value["file_path"]
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / "v.ogg"
            r = client.download_file(path, dest)
            self.assertTrue(r.ok)
            self.assertEqual(dest.read_bytes(), b"voice-bytes")


class TheNamedCalls(unittest.TestCase):
    """Each wrapper sends the method and the params the reference names."""

    def test_shapes(self):
        client, fake = _api(self)
        client.set_my_settings(
            has_topics_enabled=True, allows_users_to_create_topics=False
        )
        self.assertTrue(client.get_me().value["has_topics_enabled"])
        t = client.create_forum_topic(ft.OWNER, "notes").value
        thread = t["message_thread_id"]
        client.edit_forum_topic(ft.OWNER, thread, "notes 2")
        m = client.send_rich_message(
            ft.OWNER, "**hi**", message_thread_id=thread
        ).value
        client.send_message_draft(ft.OWNER, 5, "", message_thread_id=thread)
        client.edit_message_text(ft.OWNER, m["message_id"], "x")
        client.edit_message_reply_markup(ft.OWNER, m["message_id"])
        client.pin_chat_message(ft.OWNER, m["message_id"])
        client.send_chat_action(ft.OWNER, message_thread_id=thread)
        client.set_message_reaction(ft.OWNER, m["message_id"], "👀")
        client.answer_callback_query("cb1", "expired")
        client.set_my_commands([{"command": "start", "description": "pair"}])
        self.assertEqual(
            fake.sent("sendRichMessage")[0]["rich_message"],
            {"markdown": "**hi**"},
        )
        draft = fake.sent("sendMessageDraft")[0]
        self.assertEqual(draft["draft_id"], 5)
        self.assertEqual(draft["text"], "")
        self.assertEqual(
            fake.sent("setMessageReaction")[0]["reaction"],
            [{"type": "emoji", "emoji": "👀"}],
        )
        self.assertEqual(
            fake.sent("editForumTopic")[0],
            {
                "chat_id": ft.OWNER,
                "message_thread_id": thread,
                "name": "notes 2",
            },
        )
        self.assertEqual(
            fake.sent("answerCallbackQuery")[0]["text"], "expired"
        )

    def test_a_rich_edit_replaces_the_text(self):
        # editMessageText takes `rich_message` in place of `text`: a
        # header edited as plain text would lose its bold and draw its
        # escapes.
        client, fake = _api(self)
        client.edit_rich_message(ft.OWNER, 9, "**new**", reply_markup=None)
        sent = fake.sent("editMessageText")[0]
        self.assertEqual(sent["rich_message"], {"markdown": "**new**"})
        self.assertEqual(sent["message_id"], 9)
        self.assertNotIn("text", sent)
        self.assertNotIn("reply_markup", sent)

    def test_none_is_left_out(self):
        client, fake = _api(self)
        client.send_message(ft.OWNER, "hi", message_thread_id=None)
        self.assertNotIn("message_thread_id", fake.sent("sendMessage")[0])

    def test_the_token_is_never_in_a_trace_row(self):
        client, fake = _api(self)
        fake.script("getMe", 401)
        with mock.patch.object(api.trace, "event") as ev:
            client.get_me()
        self.assertTrue(ev.called)
        self.assertNotIn(ft.TOKEN, repr(ev.call_args_list))


if __name__ == "__main__":
    unittest.main()
