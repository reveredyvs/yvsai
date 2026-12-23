"""The phone daemon (`core/telegram/daemon.py` and `routing.py`): one real
`Daemon` a test, on the fake Bot API over real HTTP, with real socket clients
speaking `proto`.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import unittest.mock
from unittest import mock

from tests.fake_telegram import OWNER, TOKEN, FakeTelegram, error
from yvsai import paths
from yvsai.core.telegram import format, proto, topics
from yvsai.core.telegram import queue as inbox
from yvsai.core.telegram.api import TelegramAPI


class FakeProc:
    """A launched session: alive until the test ends it."""

    _pids = iter(range(70000, 80000))

    def __init__(self):
        self.pid = next(self._pids)
        self.ended = threading.Event()

    def wait(self, timeout=None):
        if not self.ended.wait(timeout):
            raise TimeoutError
        return 0

    def end(self):
        self.ended.set()


class Conn:
    """A client of the daemon, as a terminal or a session would be."""

    def __init__(self, role="terminal", conv=None, launch=None, key=None):
        self.sock = proto.connect(5.0)
        self.reader = proto.Reader()
        self.got: list[dict] = []
        msg = proto.hello(role, conv, launch)
        if key is not None:
            msg["key"] = key
        try:
            self.sock.sendall(proto.encode(msg))
        except (BrokenPipeError, ConnectionResetError):
            # A peer refused before its hello is read can be closed
            # before the hello is even written; the refusal is
            # still there to read.
            pass

    def send(self, t, **fields):
        self.sock.sendall(proto.encode({"t": t, **fields}))

    def _pull(self, timeout):
        self.sock.settimeout(timeout)
        try:
            data = self.sock.recv(65536)
        except TimeoutError:
            return True
        except ConnectionResetError:
            return False
        if not data:
            return False
        self.got.extend(self.reader.feed(data))
        return True

    def expect(self, t, timeout=5.0, **match):
        end = time.monotonic() + timeout
        while True:
            for i, m in enumerate(self.got):
                if m.get("t") == t and all(
                    m.get(k) == v for k, v in match.items()
                ):
                    return self.got.pop(i)
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError(f"no {t} {match}; got {self.got}")
            if not self._pull(min(left, 0.2)) and not self.got:
                raise AssertionError(f"closed before {t}; got {self.got}")

    def nothing(self, t, wait=0.4):
        end = time.monotonic() + wait
        while time.monotonic() < end:
            if not self._pull(0.1):
                break
        return [m for m in self.got if m.get("t") == t]

    def closed(self, timeout=3.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if not self._pull(0.2):
                return True
        return False

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Harness(unittest.TestCase):
    owner = OWNER
    peer_uid = None
    sleep = None
    config: dict = {}

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tgd")
        self._old = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.home
        self.addCleanup(self._restore)
        from yvsai.store import telegram as store

        cfg = store.load()
        cfg.update({"token": TOKEN, "owner_chat_id": self.owner})
        store.save(cfg)
        if self.config:
            # `home` and `rich` are not the store's keys yet, and
            # its save drops what it does not know: written as the
            # file would be.
            from yvsai.store import config_io

            raw = config_io.load(store.config_file())
            config_io.save(store.config_file(), {**raw, **self.config})
        self.folder = os.path.join(self.home, "proj")
        os.makedirs(self.folder)
        self.fake = FakeTelegram()
        root, _ = self.fake.start()
        self.root = root
        self.addCleanup(self.fake.stop)
        self.launches: list[tuple[str, str, str, FakeProc]] = []
        self.launched = threading.Condition()
        self.seed()
        from yvsai.core.telegram.daemon import Daemon

        kw = {}
        if self.peer_uid is not None:
            kw["peer_uid"] = self.peer_uid
        if self.sleep is not None:
            kw["sleep"] = self.sleep
        self.api = TelegramAPI(TOKEN, root=root)
        self.d = Daemon(self.api, launcher=self._launch, **kw)
        self.d.start()
        self.addCleanup(self._stop)
        self.conns: list[Conn] = []
        self.ready()

    def seed(self):
        """Topics written before the daemon starts."""

    def ready(self):
        self.fake.wait_for("setMyCommands")
        self.fake.wait_for("getUpdates")

    def _stop(self):
        for c in self.conns:
            c.close()
        with self.launched:
            for *_x, p in self.launches:
                p.end()
        self.d.stop()

    def _restore(self):
        if self._old is not None:
            os.environ["YVSAI_HOME"] = self._old
        shutil.rmtree(self.home, ignore_errors=True)

    def _launch(self, uuid, folder, token):
        p = FakeProc()
        with self.launched:
            self.launches.append((uuid, folder, token, p))
            self.launched.notify_all()
        return p

    def wait_launches(self, n, timeout=5.0):
        end = time.monotonic() + timeout
        with self.launched:
            while len(self.launches) < n:
                left = end - time.monotonic()
                if left <= 0:
                    raise AssertionError(
                        f"{len(self.launches)} launches, wanted {n}"
                    )
                self.launched.wait(left)
            return list(self.launches)

    def conn(self, *a, **kw) -> Conn:
        c = Conn(*a, **kw)
        self.conns.append(c)
        return c

    def terminal(self, uuid="u1", title="fix", **conv) -> Conn:
        c = self.conn(
            "terminal",
            {"uuid": uuid, "folder": self.folder, "title": title, **conv},
        )
        c.expect("welcome")
        return c

    def topic(self, uuid, thread, **kw):
        """A topic in the map: written to the file before the daemon starts,
        through the daemon's own map once it runs (it holds the map in memory
        and would not see the file move)."""
        if getattr(self, "d", None) is not None:
            m = self.d.topics
        else:
            m = topics.Map(paths.telegram_topics_file())
        t = topics.Topic(
            thread=thread,
            uuid=uuid,
            folder=kw.pop("folder", self.folder),
            title=kw.pop("title", "fix"),
            **kw,
        )
        m.add(t)
        return t

    def until(self, check, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            got = check()
            if got:
                return got
            time.sleep(0.02)
        raise AssertionError("never happened")

    def sends(self):
        """Every call that puts something in the chat."""
        names = (
            "sendMessage",
            "sendRichMessage",
            "sendDocument",
            "sendPhoto",
            "sendMessageDraft",
            "createForumTopic",
        )
        with self.fake._lock:
            return [(m, p) for m, p in self.fake.calls if m in names]


def _rich(p: dict) -> str:
    return (p.get("rich_message") or {}).get("markdown", "")


class AHelloWithoutTheKeyIsRefused(Harness):
    def test_a_wrong_key(self):
        c = self.conn("terminal", None, key="0" * 64)
        got = c.expect("refused")
        self.assertIn("key", got["why"])
        self.assertTrue(c.closed())

    def test_no_key_at_all(self):
        c = self.conn("terminal", None, key="")
        c.expect("refused")
        self.assertTrue(c.closed())

    def test_the_right_key_is_welcomed(self):
        c = self.conn("terminal", None)
        got = c.expect("welcome")
        self.assertEqual(got["v"], proto.PROTO)

    def test_anything_before_the_hello_is_refused(self):
        c = Conn.__new__(Conn)
        c.sock = proto.connect(5.0)
        c.reader, c.got = proto.Reader(), []
        self.conns.append(c)
        c.send("status", id="s1")
        c.expect("refused")
        self.assertTrue(c.closed())

    def test_the_key_and_socket_are_owner_only(self):
        self.assertEqual(
            os.stat(paths.telegram_socket()).st_mode & 0o777, 0o600
        )
        self.assertEqual(
            os.stat(paths.telegram_socket_key()).st_mode & 0o777, 0o600
        )


class AnotherUidIsRefused(Harness):
    @staticmethod
    def peer_uid(_sock):
        return os.getuid() + 1

    def test_refused_before_the_hello_is_read(self):
        c = self.conn("terminal", None)
        got = c.expect("refused")
        self.assertIn("own user", got["why"])
        self.assertTrue(c.closed())


class AMessageReachesItsOwner(Harness):
    def seed(self):
        self.topic("u1", 500)

    def test_phone_message_and_touched(self):
        c = self.terminal()
        self.fake.text("hello there", thread=500)
        got = c.expect("phone_message", text="hello there")
        self.assertIsInstance(got["mid"], int)
        self.assertGreater(got["sent_at"], 0)
        self.assertNotIn("late", got)
        self.until(lambda: self.d.topics.by_uuid("u1").touched)
        # Picked up: a reaction on the message, and one typing action.
        self.fake.wait_for("setMessageReaction")
        self.fake.wait_for("sendChatAction")
        self.assertEqual(self.launches, [])

    def test_a_late_message_says_so(self):
        c = self.terminal()
        self.fake.text("from the train", thread=500, date=time.time() - 600)
        got = c.expect("phone_message", text="from the train")
        self.assertTrue(got["late"])

    def test_an_update_is_handled_once(self):
        c = self.terminal()
        u = self.fake.text("once", thread=500)
        c.expect("phone_message", text="once")
        self.fake.push_update(u)
        self.assertEqual(c.nothing("phone_message", wait=0.6), [])

    def test_a_sticker_is_nothing(self):
        c = self.terminal()
        msg = self.fake._message(OWNER, 500, None)
        msg["sticker"] = {"file_id": "s"}
        self.fake.push_update({"message": msg})
        self.assertEqual(c.nothing("phone_message", wait=0.6), [])

    def test_a_stranger_is_ignored(self):
        c = self.terminal()
        self.fake.text("hi", thread=500, chat=999)
        self.assertEqual(c.nothing("phone_message", wait=0.6), [])

    def test_a_nav_label_asks_its_owner_for_the_page(self):
        c = self.terminal()
        self.fake.text("◉ Status", thread=500)
        c.expect("want_page", name="status")
        c.send("page", name="status", snap={"model": "m-1"})
        sent = self.fake.wait_for("sendMessage")
        self.assertIn("m-1", sent[-1]["text"])
        self.assertEqual(sent[-1]["message_thread_id"], 500)

    def test_a_wait_takes_the_next_text(self):
        self.d.topics.update(500, touched=True)
        c = self.terminal()
        c.send("say", id="q1", text="which branch?", wait=True)
        c.expect("said", id="q1", ok=True)
        self.fake.text("main", thread=500)
        got = c.expect("reply", id="q1")
        self.assertEqual(got["text"], "main")
        self.assertEqual(c.nothing("phone_message"), [])


class AWaitEndsWithItsCall(Harness):
    """A `say` with `wait` keeps a slot for the next message in its thread."""

    def seed(self):
        self.topic("u1", 500, touched=True)

    def _wait(self, c, id_="q1"):
        c.send("say", id=id_, text="which branch?", wait=True)
        c.expect("said", id=id_, ok=True)

    def _photo(self, caption):
        self.fake.files["files/ph1"] = b"png"
        msg = self.fake._message(OWNER, 500, None)
        msg["photo"] = [
            {"file_id": "ph1", "file_unique_id": "uph1", "file_size": 3}
        ]
        msg["caption"] = caption
        return self.fake.push_update({"message": msg})

    def test_a_closed_wait_takes_nothing(self):
        c = self.terminal()
        self._wait(c)
        c.send("say_close", id="q1")
        self.until(lambda: not self.d._waits)
        self.fake.text("main", thread=500)
        c.expect("phone_message", text="main")
        self.assertEqual(c.nothing("reply"), [])

    def test_a_close_before_the_send_landed_still_ends_it(self):
        gate = threading.Event()
        self.fake.script("sendRichMessage", lambda p: (gate.wait(5), None)[1])
        c = self.terminal()
        c.send("say", id="q1", text="which branch?", wait=True)
        self.fake.wait_for("sendRichMessage")
        c.send("say_close", id="q1")
        time.sleep(0.3)
        gate.set()
        c.expect("said", id="q1", ok=True)
        self.fake.text("main", thread=500)
        c.expect("phone_message", text="main")
        self.assertEqual(c.nothing("reply"), [])

    def test_a_close_names_its_own_wait_only(self):
        c = self.terminal()
        self._wait(c)
        c.send("say_close", id="someone-else")
        self.fake.text("main", thread=500)
        self.assertEqual(c.expect("reply", id="q1")["text"], "main")

    def test_a_stop_is_never_a_reply(self):
        c = self.terminal()
        self._wait(c)
        c.send("turn", phase="start", turn=1, from_phone=True)
        self.fake.text("/stop", thread=500)
        c.expect("stop")
        self.assertEqual(c.nothing("reply"), [])

    def test_an_open_question_takes_its_answer_first(self):
        c = self.terminal()
        self._wait(c)
        c.send(
            "card",
            id="k1",
            kind="question",
            questions=[{"question": "Name it", "kind": "text"}],
        )
        c.expect("said", id="k1", ok=True)
        self.fake.text("sparrow", thread=500)
        got = c.expect("answer", id="k1")
        self.assertEqual(got["choice"], [{"labels": [], "note": "sparrow"}])
        self.assertEqual(c.nothing("reply"), [])

    def test_a_page_label_is_a_page(self):
        c = self.terminal()
        self._wait(c)
        self.fake.text("◉ Status", thread=500)
        c.expect("want_page", name="status")
        self.assertEqual(c.nothing("reply"), [])

    def test_a_photo_arrives_with_its_file(self):
        c = self.terminal()
        self._wait(c)
        self._photo("this one")
        got = c.expect("phone_message", text="this one")
        self.assertEqual(len(got["media"]), 1)
        self.assertEqual(c.nothing("reply"), [])

    def test_released_it_takes_nothing(self):
        c = self.terminal()
        self._wait(c)
        c.send("release")
        b = self.terminal("u1", title="other")
        self.fake.text("main", thread=500)
        b.expect("phone_message", text="main")
        self.assertEqual(c.nothing("reply"), [])

    def test_moved_to_another_conversation_it_takes_nothing(self):
        c = self.terminal()
        self._wait(c)
        c.send("conv", conv={"uuid": "u9"})
        c.expect("lease", uuid="u9")
        self.fake.text("main", thread=500)
        self.wait_launches(1)
        self.assertEqual(c.nothing("reply"), [])


class APhotoReachesTheSession(Harness):
    def seed(self):
        self.topic("u1", 500, touched=True)

    def _photo(self, file_id, data, caption=""):
        self.fake.files[f"files/{file_id}"] = data
        msg = self.fake._message(OWNER, 500, None)
        msg["photo"] = [
            {
                "file_id": file_id,
                "file_unique_id": "u" + file_id,
                "width": 9,
                "height": 9,
                "file_size": len(data),
            }
        ]
        if caption:
            msg["caption"] = caption
        return self.fake.push_update({"message": msg})

    def test_downloaded_and_named(self):
        c = self.terminal()
        self._photo("ph7", b"\x89PNG-bytes", caption="look at this")
        got = c.expect("phone_message", text="look at this")
        (media,) = got["media"]
        self.assertEqual(media["type"], "photo")
        with open(media["path"], "rb") as f:
            self.assertEqual(f.read(), b"\x89PNG-bytes")
        self.assertTrue(media["path"].startswith(self.home))
        self.assertIn("telegram-media", media["path"])

    def test_a_photo_with_no_caption_still_arrives(self):
        c = self.terminal()
        self._photo("ph8", b"x")
        got = c.expect("phone_message", text="")
        self.assertEqual(len(got["media"]), 1)

    def test_a_file_that_cannot_be_fetched_is_said(self):
        c = self.terminal()
        msg = self.fake._message(OWNER, 500, None)
        msg["document"] = {"file_id": "gone", "file_name": "a.pdf"}
        msg["caption"] = "the pdf"
        self.fake.push_update({"message": msg})
        got = c.expect("phone_message", text="the pdf")
        self.assertNotIn("media", got)
        self.assertEqual(got["media_lost"], "document")


class NoOwnerStartsAHeadlessSession(Harness):
    def seed(self):
        self.topic("u2", 501, title="audit")

    def test_launched_then_handed_the_message(self):
        self.fake.text("carry on", thread=501)
        ((uuid, folder, token, _p),) = self.wait_launches(1)
        self.assertEqual((uuid, folder), ("u2", self.folder))
        s = self.conn("headless", {"uuid": "u2"}, launch=token)
        self.assertTrue(s.expect("welcome")["lease"])
        got = s.expect("phone_message", text="carry on")
        self.assertIn("mid", got)

    def test_a_second_message_before_the_hello_waits_too(self):
        self.fake.text("one", thread=501)
        self.fake.text("two", thread=501)
        ((_u, _f, token, _p),) = self.wait_launches(1)
        time.sleep(0.3)
        self.assertEqual(len(self.launches), 1)
        s = self.conn("headless", {"uuid": "u2"}, launch=token)
        s.expect("phone_message", text="one")
        s.expect("phone_message", text="two")

    def test_a_wrong_launch_token_gets_nothing(self):
        self.fake.text("secret plan", thread=501)
        self.wait_launches(1)
        s = self.conn("headless", {"uuid": "u2"}, launch="nope")
        self.assertFalse(s.expect("welcome")["lease"])
        self.assertEqual(s.nothing("phone_message"), [])


class TwoAtOnce(Harness):
    def seed(self):
        for i, uuid in enumerate(("a", "b", "c")):
            self.topic(uuid, 600 + i, title=f"conv {uuid}")

    def test_the_third_waits_for_a_place(self):
        for i in range(3):
            self.fake.text(f"go {i}", thread=600 + i)
        got = self.wait_launches(2)
        time.sleep(0.4)
        self.assertEqual(len(self.launches), 2)
        waiting = self.until(
            lambda: [
                p
                for p in self.fake.sent("sendMessage")
                if p.get("message_thread_id") == 602
                and "waiting" in p.get("text", "")
            ]
        )
        self.assertTrue(waiting[0]["text"].startswith("waiting: "))
        self.assertIn("conv a", waiting[0]["text"])
        self.assertIn("are running", waiting[0]["text"])
        got[0][3].end()
        third = self.wait_launches(3)[2]
        self.assertEqual(third[0], "c")

    def test_an_idle_session_is_asked_to_make_room(self):
        self.fake.text("go 0", thread=600)
        self.fake.text("go 1", thread=601)
        two = self.wait_launches(2)
        sessions = {}
        for uuid, _f, token, _p in two:
            s = self.conn("headless", {"uuid": uuid}, launch=token)
            s.expect("welcome")
            got = s.expect("phone_message")
            s.send("took", update=got["update"])
            sessions[uuid] = s
        # a is answering; b has finished its turn and sits idle.
        sessions["a"].send("turn", phase="start", turn=1, from_phone=True)
        time.sleep(0.2)
        self.fake.text("go 2", thread=602)
        sessions["b"].expect("yield")
        self.assertEqual(sessions["a"].nothing("yield"), [])

    def test_a_session_holding_a_message_is_not_asked_to_make_room(self):
        self.fake.text("go 0", thread=600)
        self.fake.text("go 1", thread=601)
        two = self.wait_launches(2)
        sessions = {}
        for uuid, _f, token, _p in two:
            s = self.conn("headless", {"uuid": uuid}, launch=token)
            s.expect("welcome")
            got = s.expect("phone_message")
            sessions[uuid] = (s, got["update"])
        a, _ = sessions["a"]
        b, held = sessions["b"]
        a.send("turn", phase="start", turn=1, from_phone=True)
        b.send("held", update=held)
        time.sleep(0.2)
        self.fake.text("go 2", thread=602)
        self.assertEqual(b.nothing("yield", wait=0.6), [])


class AMessageIsDoneOnceItIsTaken(Harness):
    def seed(self):
        self.topic("u1", 500)

    def test_the_entry_stays_queued_until_the_session_says_it_took_it(self):
        t = self.terminal()
        self.fake.text("keep me", thread=500)
        got = t.expect("phone_message", text="keep me")
        time.sleep(0.3)
        self.assertEqual(
            [u["update_id"] for u in inbox.pending()], [got["update"]]
        )
        t.send("took", update=got["update"])
        self.until(lambda: inbox.pending() == [])

    def test_a_took_from_another_connection_does_nothing(self):
        t = self.terminal()
        other = self.terminal(uuid="u9", title="other")
        self.fake.text("mine", thread=500)
        got = t.expect("phone_message", text="mine")
        other.send("took", update=got["update"])
        time.sleep(0.3)
        self.assertEqual(len(inbox.pending()), 1)
        t.send("took", update=got["update"])
        self.until(lambda: inbox.pending() == [])

    def test_the_same_message_is_not_handed_twice_while_it_waits(self):
        t = self.terminal()
        self.fake.text("once", thread=500)
        t.expect("phone_message", text="once")
        # Another update wakes the router: the first, still untaken, is
        # not routed again.
        self.fake.text("twice", thread=500)
        t.expect("phone_message", text="twice")
        self.assertEqual(t.nothing("phone_message", wait=0.5), [])


class AnOwnerThatClosesFirst(Harness):
    """A conversation's owner that goes before it took its message: the message
    goes to a session started for it, not nowhere."""

    def seed(self):
        self.topic("u1", 500)

    def _session_gets(self, n, text):
        token = self.wait_launches(n)[n - 1][2]
        s = self.conn("headless", {"uuid": "u1"}, launch=token)
        self.assertTrue(s.expect("welcome")["lease"])
        return s.expect("phone_message", text=text)

    def test_a_message_its_terminal_never_took_goes_to_a_session(self):
        t = self.terminal()
        self.fake.text("nobody read this", thread=500)
        t.expect("phone_message", text="nobody read this")
        t.close()
        self._session_gets(1, "nobody read this")

    def test_an_owner_closing_as_it_is_handed_the_message_loses_none(self):
        t = self.terminal()
        owner = self.until(lambda: self.d.owner_of("u1"))
        real = self.d.send

        def closing_first(c, msg):
            # The owner's socket goes in the instant between the
            # router finding it and the message being queued for
            # it.
            if c is owner and msg.get("t") == "phone_message":
                self.d._close(c)
            return real(c, msg)

        self.d.send = closing_first
        self.fake.text("in the gap", thread=500)
        self._session_gets(1, "in the gap")
        self.assertEqual(t.nothing("phone_message"), [])


class ASessionThatCannotStart(Harness):
    """A session that could not be started, or ended before its hello: the user
    is told in the topic, and the message is kept for the conversation's next
    session."""

    def seed(self):
        self.topic("u2", 501, title="audit")

    def _launch(self, uuid, folder, token):
        if getattr(self, "refuse", False):
            raise OSError("no such program")
        return super()._launch(uuid, folder, token)

    def told(self):
        return self.until(
            lambda: [
                p["text"]
                for p in self.fake.sent("sendMessage")
                if p.get("message_thread_id") == 501
                and "kept" in p.get("text", "")
            ]
        )

    def test_a_launch_that_fails_is_said_and_the_message_kept(self):
        self.refuse = True
        self.fake.text("the first plan", thread=501)
        (line,) = self.told()
        self.assertNotIn("first plan", line)
        self.assertEqual(len(inbox.pending()), 1)
        self.refuse = False
        self.fake.text("the second plan", thread=501)
        ((_u, _f, token, _p),) = self.wait_launches(1)
        s = self.conn("headless", {"uuid": "u2"}, launch=token)
        s.expect("welcome")
        first = s.expect("phone_message")
        second = s.expect("phone_message")
        self.assertEqual(
            (first["text"], second["text"]),
            ("the first plan", "the second plan"),
        )

    def test_a_session_that_ends_before_its_hello_keeps_the_message(self):
        self.fake.text("the first plan", thread=501)
        ((_u, _f, _token, proc),) = self.wait_launches(1)
        proc.end()
        (line,) = self.told()
        self.assertNotIn("first plan", line)
        self.fake.text("the second plan", thread=501)
        token = self.wait_launches(2)[1][2]
        s = self.conn("headless", {"uuid": "u2"}, launch=token)
        s.expect("welcome")
        self.assertEqual(s.expect("phone_message")["text"], "the first plan")
        self.assertEqual(s.expect("phone_message")["text"], "the second plan")


class ASessionThatEndsWithoutTakingIt(Harness):
    def seed(self):
        self.topic("u2", 501, title="audit")

    def session(self, n):
        token = self.wait_launches(n)[n - 1][2]
        s = self.conn("headless", {"uuid": "u2"}, launch=token)
        s.expect("welcome")
        return s

    def kept_lines(self):
        return [
            p["text"]
            for p in self.fake.sent("sendMessage")
            if p.get("message_thread_id") == 501
            and "kept" in p.get("text", "")
        ]

    def test_a_message_it_never_ran_goes_to_a_new_session(self):
        self.fake.text("late arrival", thread=501)
        s1 = self.session(1)
        s1.expect("phone_message", text="late arrival")
        s1.close()
        s2 = self.session(2)
        got = s2.expect("phone_message", text="late arrival")
        s2.send("took", update=got["update"])
        self.until(lambda: inbox.pending() == [])

    def test_a_second_session_that_does_not_run_it_is_the_last(self):
        self.fake.text("late arrival", thread=501)
        s1 = self.session(1)
        s1.expect("phone_message", text="late arrival")
        s1.close()
        s2 = self.session(2)
        s2.expect("phone_message", text="late arrival")
        s2.close()
        self.until(self.kept_lines)
        time.sleep(0.3)
        self.assertEqual(len(self.launches), 2)
        self.assertEqual(len(inbox.pending()), 1)

    def test_a_held_message_is_kept_and_said_once_at_its_idle_end(self):
        self.fake.text("held one", thread=501)
        s1 = self.session(1)
        got = s1.expect("phone_message", text="held one")
        s1.send("held", update=got["update"])
        time.sleep(0.2)
        s1.close()
        (line,) = self.until(self.kept_lines)
        self.assertNotIn("held one", line)
        time.sleep(0.3)
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(len(self.kept_lines()), 1)
        self.fake.text("next", thread=501)
        s2 = self.session(2)
        self.assertEqual(s2.expect("phone_message")["text"], "held one")
        self.assertEqual(s2.expect("phone_message")["text"], "next")

    def test_a_held_message_goes_to_the_terminal_the_session_yields_to(self):
        self.fake.text("held one", thread=501)
        s = self.session(1)
        got = s.expect("phone_message", text="held one")
        s.send("held", update=got["update"])
        t = self.conn("terminal", {"uuid": "u2"})
        t.expect("welcome")
        t.expect("lease", uuid="u2", ok=False, waiting=True)
        s.expect("yield")
        s.close()
        t.expect("lease", uuid="u2", ok=True)
        t.expect("phone_message", text="held one")
        self.assertEqual(self.kept_lines(), [])

    def test_a_held_message_outlives_the_bridge_going_off(self):
        self.fake.text("held one", thread=501)
        s = self.session(1)
        got = s.expect("phone_message", text="held one")
        s.send("held", update=got["update"])
        time.sleep(0.2)
        off = threading.Thread(target=self.d.shutdown, daemon=True)
        off.start()
        s.expect("bridge_off")
        s.close()
        self.launches[0][3].end()
        off.join(15)
        self.assertTrue(self.d.stopped.is_set())
        self.assertEqual(
            [u["update_id"] for u in inbox.pending()], [got["update"]]
        )
        self.assertEqual(self.kept_lines(), [])
        from yvsai.core.telegram.daemon import Daemon

        d2 = Daemon(TelegramAPI(TOKEN, root=self.root), launcher=self._launch)
        d2.start()
        self.addCleanup(d2.stop)
        token = self.wait_launches(2)[1][2]
        s2 = self.conn("headless", {"uuid": "u2"}, launch=token)
        s2.expect("welcome")
        again = s2.expect("phone_message", text="held one")
        self.assertEqual(again["update"], got["update"])
        made = [m for m, _p in self.sends() if m == "createForumTopic"]
        self.assertEqual(made, [])


class OutsideATopicIsANewConversation(Harness):
    def test_a_topic_and_a_session_in_home(self):
        self.fake.text("start something", thread=None)
        made = self.fake.wait_for("createForumTopic")
        self.assertEqual(made[0]["name"], topics.NEW_NAME)
        ((uuid, folder, token, _p),) = self.wait_launches(1)
        self.assertEqual(folder, paths.home_dir())
        t = self.d.topics.by_uuid(uuid)
        self.assertIsNotNone(t)
        self.assertTrue(t.touched)
        s = self.conn("headless", {"uuid": uuid}, launch=token)
        s.expect("phone_message", text="start something")

    def test_a_topic_the_person_made_is_a_conversation(self):
        msg = self.fake._message(OWNER, 812, None)
        msg["forum_topic_created"] = {"name": "Groceries", "icon_color": 1}
        self.fake.push_update({"message": msg})
        t = self.until(lambda: self.d.topics.by_thread(812))
        self.assertEqual(t.title, "Groceries")
        self.assertTrue(t.uuid)
        self.fake.text("milk", thread=812)
        ((uuid, _f, _t, _p),) = self.wait_launches(1)
        self.assertEqual(uuid, t.uuid)


class AMessageOutsideEveryTopicMakesOneTopic(Harness):
    """The router waits on the lane for the new topic, and gives up at the
    wait's wall: the update is then retried, with a new conversation and a
    second topic, while the first is still made behind it."""

    def test_a_retry_after_the_wall_makes_no_second_topic(self):
        from yvsai.core.telegram import daemon as daemon_mod

        gate = threading.Event()
        self.addCleanup(gate.set)
        self.fake.script(
            "createForumTopic", lambda p: (gate.wait(10), None)[1]
        )
        with mock.patch.object(daemon_mod.Lane.call, "__defaults__", (0.3,)):
            self.fake.text("start something", thread=None)
            self.fake.wait_for("createForumTopic")
            time.sleep(0.6)  # past the wall: the first try has failed
        gate.set()
        self.until(lambda: self.d.topics.all())
        self.d._route_ev.set()  # the retry
        ((uuid, _f, _t, _p),) = self.wait_launches(1)
        time.sleep(0.4)
        self.assertEqual(len(self.fake.sent("createForumTopic")), 1)
        self.assertEqual([t.uuid for t in self.d.topics.all()], [uuid])

    def test_the_same_update_twice_is_one_topic(self):
        from yvsai.core.telegram import routing

        u = self.fake.text("start something", thread=None)
        ((uuid, _f, _t, _p),) = self.wait_launches(1)
        routing.handle(self.d, u)
        time.sleep(0.3)
        self.assertEqual(len(self.fake.sent("createForumTopic")), 1)
        self.assertEqual([t.uuid for t in self.d.topics.all()], [uuid])


class ATapThatFailsIsStillAnswered(Harness):
    def test_answered_and_logged(self):
        """Only three kinds of exception were caught: anything else left the
        tap unanswered, its spinner turning, and the update retried, running
        the tap's handler again each time."""
        from yvsai.core.telegram import routing

        boom = mock.patch.object(
            routing, "_tap", side_effect=RuntimeError("boom")
        )
        with boom as tap, self.assertLogs(routing.log, "ERROR") as logs:
            self.fake.tap("h:watch:500", 3, thread=500)
            acks = self.fake.wait_for("answerCallbackQuery")
        self.assertTrue(acks[0].get("text"))
        self.assertTrue(any("boom" in line for line in logs.output))
        time.sleep(0.3)
        self.d._route_ev.set()
        time.sleep(0.3)
        self.assertEqual(tap.call_count, 1)


class HomeFromTheConfig(Harness):
    @property
    def config(self):
        return {"home": self._home_folder}

    def setUp(self):
        self._home_folder = tempfile.mkdtemp(prefix="tghome")
        self.addCleanup(shutil.rmtree, self._home_folder, True)
        super().setUp()

    def test_a_new_conversation_starts_there(self):
        self.fake.text("hi", thread=None)
        ((_u, folder, _t, _p),) = self.wait_launches(1)
        self.assertEqual(folder, self._home_folder)


class ACardsAnswerGoesToItsAsker(Harness):
    def seed(self):
        self.topic("u1", 500, touched=True)
        self.topic("u2", 501, touched=True)

    def _card(self, c, id_, command):
        c.send(
            "card",
            id=id_,
            kind="approval",
            command=command,
            description="Run this command?",
            asker="fix",
            buttons=["once", "session", "deny"],
            idle=600,
        )
        c.expect("said", id=id_, ok=True)

    def test_only_the_asker_hears(self):
        a = self.terminal("u1")
        b = self.terminal("u2", title="other")
        self._card(a, "c1", "rm -rf build/")
        self._card(b, "c2", "make test")
        cards = self.fake.wait_for("sendRichMessage", 2)
        mine = next(p for p in cards if "rm -rf" in _rich(p))
        data = mine["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.assertTrue(data.startswith("a:") and data.endswith(":once"))
        mid = self._mid(mine)
        self.fake.tap(data, mid, thread=500)
        got = a.expect("answer", id="c1")
        self.assertEqual(got["choice"], "once")
        self.assertEqual(b.nothing("answer"), [])
        self.fake.wait_for("answerCallbackQuery")
        a.send("card_close", id="c1", choice="once", by="phone")
        edits = self.fake.wait_for("editMessageText")
        self.assertEqual(edits[-1]["message_id"], mid)
        self.assertIn("Allowed once", edits[-1]["text"])
        self.assertIn("from the phone", edits[-1]["text"])
        self.assertNotIn("reply_markup", edits[-1])
        self.fake.tap(data, mid, thread=500)
        acks = self.fake.wait_for("answerCallbackQuery", 2)
        self.assertIn("expired", acks[-1].get("text", ""))
        self.assertEqual(a.nothing("answer"), [])

    def _tapped(self, a, choice="once"):
        self._card(a, "c1", "ls")
        sent = self.fake.wait_for("sendRichMessage")[-1]
        mid = self._mid(sent)
        data = next(
            b["callback_data"]
            for row in sent["reply_markup"]["inline_keyboard"]
            for b in row
            if b["callback_data"].endswith(":" + choice)
        )
        self.fake.tap(data, mid, thread=500)
        a.expect("answer", id="c1", choice=choice)
        self.fake.wait_for("answerCallbackQuery")
        return mid, data

    def _records(self, mid):
        return [
            p["text"]
            for p in self.fake.sent("editMessageText")
            if p.get("message_id") == mid
        ]

    def _held(self):
        """Every card's send reaches Telegram, and its reply waits for the
        event this returns. What Telegram replied is in `self.replies`."""
        go = threading.Event()
        self.addCleanup(go.set)
        self.replies = []
        real = self.d.api.send_rich_message

        def send(*a, **k):
            r = real(*a, **k)
            self.replies.append(r)
            go.wait(10)
            return r

        p = mock.patch.object(self.d.api, "send_rich_message", send)
        p.start()
        self.addCleanup(p.stop)
        return go

    def _ask(self, a) -> tuple[int, str]:
        """A card sent and on the phone: its message and its first button."""
        a.send(
            "card",
            id="c1",
            kind="approval",
            command="ls",
            description="Run this command?",
            asker="fix",
            buttons=["once", "session", "deny"],
            idle=600,
        )
        sent = self.fake.wait_for("sendRichMessage")[-1]
        data = sent["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        # Telegram's own number for it: the daemon has not been told yet.
        self.until(lambda: self.replies)
        return self.replies[-1].value["message_id"], data

    def test_a_tap_before_the_sends_own_reply_is_heard(self):
        """The card was kept only once Telegram's reply to its send was back,
        so a tap ahead of that reply was told the card had expired."""
        a = self.terminal("u1")
        go = self._held()
        mid, data = self._ask(a)
        self.fake.tap(data, mid, thread=500)
        a.expect("answer", id="c1", choice="once")
        go.set()

    def test_a_card_closed_before_the_sends_own_reply_loses_its_buttons(self):
        a = self.terminal("u1")
        go = self._held()
        mid, _data = self._ask(a)
        a.send("card_close", id="c1", choice="deny", by="terminal")
        time.sleep(0.3)
        go.set()
        rec = self.until(lambda: self._records(mid))
        self.assertIn("Denied at the terminal", rec[0])

    def test_a_card_that_could_not_be_sent_is_not_kept(self):
        from yvsai.core.telegram.api import Result

        a = self.terminal("u1")
        with mock.patch.object(
            self.d.api,
            "send_rich_message",
            lambda *a, **k: Result(ok=False, kind="bad_request"),
        ):
            a.send(
                "card",
                id="c1",
                kind="approval",
                command="ls",
                buttons=["once", "session", "deny"],
                idle=600,
            )
            a.expect("said", id="c1", ok=False)
        self.assertEqual(self.d._cards, {})

    def test_a_tap_alone_records_no_yes(self):
        """A terminal that answered first, or Esc vetoing the tap, then found
        no card to close and the phone kept a yes nobody gave."""
        a = self.terminal("u1")
        mid, _data = self._tapped(a)
        time.sleep(0.4)
        self.assertEqual(self._records(mid), [])

    def test_a_tap_the_terminal_beat_says_the_terminal(self):
        a = self.terminal("u1")
        mid, _data = self._tapped(a)
        a.send("card_close", id="c1", choice="deny", by="terminal")
        rec = self.until(lambda: self._records(mid))
        self.assertEqual(len(rec), 1)
        self.assertIn("Denied at the terminal", rec[0])
        self.assertNotIn("Allowed", rec[0])

    def test_a_tap_esc_vetoed_is_not_answered(self):
        a = self.terminal("u1")
        mid, _data = self._tapped(a)
        a.send("card_close", id="c1", choice=None, by="none")
        rec = self.until(lambda: self._records(mid))
        self.assertTrue(rec[0].startswith("Not answered"), rec)

    def test_a_tapped_card_is_not_answered_twice(self):
        a = self.terminal("u1")
        mid, data = self._tapped(a)
        self.fake.tap(data.rsplit(":", 1)[0] + ":deny", mid, thread=500)
        acks = self.fake.wait_for("answerCallbackQuery", 2)
        self.assertIn("expired", acks[-1].get("text", ""))
        self.assertEqual(a.nothing("answer"), [])

    def test_closed_at_the_terminal(self):
        a = self.terminal("u1")
        self._card(a, "c1", "ls")
        sent = self.fake.wait_for("sendRichMessage")
        mid = self._mid(sent[-1])
        a.send("card_close", id="c1", choice="deny", by="terminal")
        edits = self.fake.wait_for("editMessageText")
        self.assertEqual(edits[-1]["message_id"], mid)
        self.assertIn("Denied at the terminal", edits[-1]["text"])

    def test_a_question_is_answered_from_its_buttons(self):
        a = self.terminal("u1")
        a.send(
            "card",
            id="q1",
            kind="question",
            questions=[{"question": "Which?", "options": ["red", "blue"]}],
        )
        a.expect("said", id="q1", ok=True)
        sent = self.fake.wait_for("sendMessage")[-1]
        self.assertEqual(sent["parse_mode"], "HTML")
        rows = sent["reply_markup"]["inline_keyboard"]
        blue = rows[1][0]["callback_data"]
        self.fake.tap(blue, self._mid(sent), thread=500)
        got = a.expect("answer", id="q1")
        self.assertEqual(got["choice"], [{"labels": ["blue"], "note": ""}])

    def test_a_text_question_takes_the_next_message(self):
        a = self.terminal("u1")
        a.send(
            "card",
            id="q2",
            kind="question",
            questions=[{"question": "Name it", "kind": "text"}],
        )
        a.expect("said", id="q2", ok=True)
        self.fake.wait_for("sendMessage")
        self.fake.text("sparrow", thread=500)
        got = a.expect("answer", id="q2")
        self.assertEqual(got["choice"], [{"labels": [], "note": "sparrow"}])
        self.assertEqual(a.nothing("phone_message"), [])

    def _mid(self, params):
        """The message id the daemon kept for the card sent with `params`, read
        off its card: so before the card is closed."""
        thread = params.get("message_thread_id")

        def kept():
            for card in list(self.d._cards.values()):
                if card.thread == thread and card.mid:
                    return card.mid
            return None

        return self.until(kept)


class AStaleButtonExpires(Harness):
    def test_a_token_nobody_knows(self):
        self.fake.tap("a:deadbeef:once", 77, thread=500)
        acks = self.fake.wait_for("answerCallbackQuery")
        self.assertEqual(acks[0]["text"], "this card has expired")


class NotReachableIsSaid(Harness):
    def seed(self):
        self.topic("u1", 500)

    def test_an_untouched_topic(self):
        c = self.terminal()
        time.sleep(0.2)
        before = len(self.sends())
        c.send("say", id="s1", text="done")
        got = c.expect("said", id="s1")
        self.assertFalse(got["ok"])
        self.assertEqual(got["why"], "not reachable")
        c.send("card", id="c1", kind="approval", command="ls", idle=600)
        self.assertFalse(c.expect("said", id="c1")["ok"])
        time.sleep(0.3)
        self.assertEqual(len(self.sends()), before)

    def test_away_is_reachable(self):
        c = self.terminal()
        c.send("say", id="s2", text="done", away=True)
        self.assertTrue(c.expect("said", id="s2")["ok"])

    def test_no_topic_at_all_is_made_on_the_first_reachable_send(self):
        c = self.terminal("u9")
        c.send("say", id="s3", text="hello", away=True)
        self.assertTrue(c.expect("said", id="s3")["ok"])
        self.assertIsNotNone(self.d.topics.by_uuid("u9"))


class ACardWhileTypingIsSilent(Harness):
    def seed(self):
        self.topic("u1", 500, touched=True)

    def test_idle_decides_the_sound(self):
        c = self.terminal()
        c.send("card", id="c1", kind="approval", command="ls", idle=5)
        c.expect("said", id="c1", ok=True)
        c.send("card", id="c2", kind="approval", command="ls", idle=600)
        c.expect("said", id="c2", ok=True)
        cards = [
            p
            for p in self.fake.sent("sendRichMessage")
            if "asked by" in _rich(p)
        ]
        self.assertEqual(len(cards), 2)
        self.assertTrue(cards[0].get("disable_notification"))
        self.assertNotIn("disable_notification", cards[1])


class TheLiveLineAndFooter(Harness):
    def seed(self):
        self.topic("u1", 500, touched=True)

    def test_drafts_at_a_second_then_the_answer(self):
        stamps: list[tuple[float, dict]] = []

        def draft(params):
            stamps.append((time.monotonic(), params))
            return {"ok": True, "result": True}

        self.fake.script("sendMessageDraft", *([draft] * 50))
        c = self.terminal()
        c.send("turn", phase="start", turn=1, from_phone=True)
        for i, doing in enumerate(
            ("Reading the parser", "Running the suite", "Fixing it")
        ):
            c.send(
                "progress",
                turn=1,
                ev="call",
                doing=doing,
                kind="read" if i == 0 else "command",
                tool="read_file" if i == 0 else "bash",
            )
            c.send("progress", turn=1, ev="land", ok=True)
            time.sleep(0.9)
        self.until(lambda: len(stamps) >= 3)
        c.send("turn", phase="end", turn=1, fallback="All fixed.")
        final = self.until(
            lambda: [
                p
                for p in self.fake.sent("sendRichMessage")
                if "All fixed." in _rich(p)
            ]
        )
        body = _rich(final[0])
        self.assertIn("read 1 file", body)
        self.assertIn("ran 2 commands", body)
        self.assertTrue(body.rstrip().endswith("_"))
        gaps = [b[0] - a[0] for a, b in zip(stamps, stamps[1:], strict=False)]
        self.assertTrue(all(g >= 0.9 for g in gaps), gaps)
        self.assertTrue(all(p["can_stop"] for _t, p in stamps))
        self.assertTrue(all(p["message_thread_id"] == 500 for _t, p in stamps))
        n = len(stamps)
        time.sleep(1.5)
        self.assertEqual(len(stamps), n)

    def test_no_turn_no_pacer_traffic(self):
        self.terminal()
        time.sleep(1.2)
        self.assertEqual(self.fake.sent("sendMessageDraft"), [])

    def test_an_unwatched_terminal_turn_is_not_live(self):
        self.topic("u3", 503)
        c = self.terminal("u3")
        c.send("turn", phase="start", turn=1, from_phone=False)
        c.send("progress", turn=1, ev="call", doing="x", kind="read")
        time.sleep(1.3)
        self.assertEqual(self.fake.sent("sendMessageDraft"), [])

    def test_an_empty_answer_still_sends_its_footer(self):
        c = self.terminal()
        c.send("turn", phase="start", turn=2, from_phone=True)
        c.send("turn", phase="end", turn=2, fallback="")
        got = self.until(
            lambda: [
                p
                for p in self.fake.sent("sendRichMessage")
                if _rich(p).startswith("_")
            ]
        )
        self.assertTrue(got)


class StopMapsToTheTurn(Harness):
    def seed(self):
        self.topic("u1", 500, touched=True)

    def test_the_stop_button_stops_the_owner(self):
        c = self.terminal()
        c.send("turn", phase="start", turn=1, from_phone=True)
        c.send("progress", turn=1, ev="call", doing="Working", kind="read")
        draft = self.fake.wait_for("sendMessageDraft")[0]["draft_id"]
        self.fake.stopped(draft, thread=500)
        c.expect("stop")

    def test_the_header_stop(self):
        c = self.terminal()
        c.send("turn", phase="start", turn=1, from_phone=True)
        self.fake.tap("h:stop:500", 3, thread=500)
        c.expect("stop")

    def test_a_draft_nobody_runs_stops_nothing(self):
        c = self.terminal()
        self.fake.stopped(12345, thread=500)
        self.assertEqual(c.nothing("stop"), [])

    def test_a_typed_stop_stops_the_owner_as_the_button_does(self):
        c = self.terminal()
        c.send("turn", phase="start", turn=1, from_phone=True)
        self.fake.text("/stop", thread=500)
        c.expect("stop")
        self.assertEqual(c.nothing("phone_message"), [])

    def test_a_typed_stop_with_the_bots_name(self):
        c = self.terminal()
        c.send("turn", phase="start", turn=1, from_phone=True)
        self.fake.text("/stop@yvsai_test_bot", thread=500)
        c.expect("stop")
        self.assertEqual(c.nothing("phone_message"), [])


class RichFallsBackToHTML(Harness):
    def seed(self):
        self.topic("u1", 500, touched=True)

    def test_a_400_goes_down_a_rung(self):
        self.fake.script(
            "sendRichMessage",
            error(400, "Bad Request: can't parse the rich message"),
        )
        c = self.terminal()
        c.send("say", id="s1", text="**bold** and `code`")
        self.assertTrue(c.expect("said", id="s1")["ok"])
        sent = self.fake.wait_for("sendMessage")[-1]
        self.assertEqual(sent["parse_mode"], "HTML")
        self.assertIn("<b>bold</b>", sent["text"])
        self.assertEqual(sent["message_thread_id"], 500)

    def test_html_refused_too_is_plain(self):
        self.fake.script(
            "sendRichMessage", error(400, "Bad Request: no rich here")
        )
        self.fake.script(
            "sendMessage", error(400, "Bad Request: can't parse entities")
        )
        c = self.terminal()
        c.send("say", id="s1", text="**bold**")
        self.assertTrue(c.expect("said", id="s1")["ok"])
        sent = self.fake.wait_for("sendMessage", 2)[-1]
        self.assertNotIn("parse_mode", sent)
        self.assertIn("bold", sent["text"])

    def test_a_missing_method_lowers_the_rung_for_good(self):
        self.fake.script(
            "sendRichMessage", error(404, "Not Found: method not found")
        )
        c = self.terminal()
        c.send("say", id="s1", text="one")
        c.expect("said", id="s1", ok=True)
        self.assertEqual(self.d.rung, "html")


class ARungDownSendsOnlyWhatWasNotSent(Harness):
    def seed(self):
        self.topic("u1", 500, touched=True)

    def test_the_html_rung_takes_up_at_the_refused_part(self):
        first, second = "alpha " * 5300, "bravo " * 300
        self.fake.script(
            "sendRichMessage",
            None,
            error(400, "Bad Request: can't parse the rich message"),
        )
        c = self.terminal()
        c.send("say", id="s1", text=f"{first}\n\n{second}")
        self.assertTrue(c.expect("said", id="s1")["ok"])
        rich = self.fake.sent("sendRichMessage")
        self.assertEqual(len(rich), 2)
        self.assertIn("alpha", _rich(rich[0]))
        html = self.fake.sent("sendMessage")
        self.assertEqual(len(html), 1, [p["text"][:20] for p in html])
        self.assertNotIn("alpha", html[0]["text"])
        self.assertTrue(html[0]["text"].startswith("(2/2) bravo"))
        self.assertEqual(html[0]["parse_mode"], "HTML")
        self.assertEqual(self.fake.sent("sendDocument"), [])

    def test_a_refused_footer_alone_is_sent_alone(self):
        # Rich carries the answer whole; the footer is a message of its
        # own only where it does not fit beside it, and then is all
        # that is left to send.
        answer = "x" * (32768 - 10)
        self.fake.script(
            "sendRichMessage",
            None,
            error(400, "Bad Request: can't parse the rich message"),
        )
        r = self.d.call(
            lambda: self.d.text_out(500, answer, footer="1m 2s · ran 3")
        )
        self.assertTrue(r.ok)
        self.assertEqual(len(self.fake.sent("sendRichMessage")), 2)
        html = self.fake.sent("sendMessage")
        self.assertEqual([p["text"] for p in html], ["<i>1m 2s · ran 3</i>"])

    def test_the_whole_still_goes_once_its_note_was_delivered(self):
        answer = "word " * 30000
        self.fake.script(
            "sendRichMessage",
            None,
            error(400, "Bad Request: can't parse the rich message"),
        )
        r = self.d.call(
            lambda: self.d.text_out(500, answer, footer="1m 2s · ran 3")
        )
        self.assertTrue(r.ok)
        rich = self.fake.sent("sendRichMessage")
        self.assertIn(format.FILE_NOTE, _rich(rich[0]))
        html = self.fake.sent("sendMessage")
        self.assertEqual([p["text"] for p in html], ["<i>1m 2s · ran 3</i>"])
        self.assertEqual(len(self.fake.sent("sendDocument")), 1)


class HTMLFromTheConfig(Harness):
    config = {"rich": False}

    def seed(self):
        self.topic("u1", 500, touched=True)

    def test_starts_at_html(self):
        c = self.terminal()
        c.send("say", id="s1", text="hi")
        c.expect("said", id="s1", ok=True)
        self.assertEqual(self.fake.sent("sendRichMessage"), [])
        self.assertEqual(
            self.fake.sent("sendMessage")[-1]["parse_mode"], "HTML"
        )


class ADeletedTopicIsMadeAgain(Harness):
    def seed(self):
        self.topic("u1", 500, touched=True)

    def test_dropped_and_made_new(self):
        self.fake.script(
            "sendRichMessage",
            error(400, "Bad Request: message thread not found"),
        )
        c = self.terminal()
        c.send("say", id="s1", text="still here?")
        self.assertTrue(c.expect("said", id="s1")["ok"])
        made = self.fake.wait_for("createForumTopic")
        self.assertIn("fix", made[0]["name"])
        t = self.d.topics.by_uuid("u1")
        self.assertNotEqual(t.thread, 500)
        self.assertIsNone(self.d.topics.by_thread(500))
        last = [
            p
            for p in self.fake.sent("sendRichMessage")
            if "still here?" in _rich(p)
        ][-1]
        self.assertEqual(last["message_thread_id"], t.thread)


class OneOwnerAConversation(Harness):
    def seed(self):
        self.topic("u3", 503)

    def test_a_second_terminal_is_refused(self):
        a = self.conn("terminal", {"uuid": "u1"})
        self.assertTrue(a.expect("welcome")["lease"])
        b = self.conn("terminal", {"uuid": "u1"})
        self.assertFalse(b.expect("welcome")["lease"])
        b.send("claim", conv={"uuid": "u1"})
        self.assertFalse(b.expect("lease", uuid="u1")["ok"])
        a.close()
        self.until(lambda: self.d.owner_of("u1") is None)
        b.send("claim", conv={"uuid": "u1"})
        self.assertTrue(b.expect("lease", uuid="u1")["ok"])

    def test_a_terminal_takes_it_from_a_headless_session(self):
        self.fake.text("go", thread=503)
        ((_u, _f, token, _p),) = self.wait_launches(1)
        s = self.conn("headless", {"uuid": "u3"}, launch=token)
        self.assertTrue(s.expect("welcome")["lease"])
        t = self.conn("terminal", {"uuid": "u3"})
        self.assertFalse(t.expect("welcome")["lease"])
        t.expect("lease", uuid="u3", ok=False, waiting=True)
        s.expect("yield")
        s.close()
        t.expect("lease", uuid="u3", ok=True)
        self.fake.text("now you", thread=503)
        t.expect("phone_message", text="now you")

    def test_a_conv_change_moves_the_lease(self):
        a = self.conn("terminal", {"uuid": "u1"})
        a.expect("welcome")
        a.send("conv", conv={"uuid": "u2", "title": "new"})
        a.expect("lease", uuid="u2", ok=True)
        self.assertIsNone(self.d.owner_of("u1"))


class AClientThatDoesNotRead(Harness):
    """What the daemon held for a client grew without bound: a terminal that
    stopped reading its socket kept every message queued in the one process
    every terminal shares."""

    def _flood(self, c, total):
        msg = {"t": "pad", "text": "x" * 60000}
        for _ in range(total // 60000 + 1):
            self.d.send(c, msg)

    def test_past_the_cap_it_is_dropped_and_its_lease_freed(self):
        from yvsai.core.telegram import daemon

        a = self.conn("terminal", {"uuid": "u1"})
        self.assertTrue(a.expect("welcome")["lease"])
        b = self.conn("terminal", {"uuid": "u1"})
        self.assertFalse(b.expect("welcome")["lease"])
        held = self.d.owner_of("u1")
        with unittest.mock.patch.object(daemon, "OUT_MAX", 1 << 16):
            # a reads nothing: the kernel's buffer fills, then the
            # queue.
            self._flood(held, 4 << 20)
            self.until(lambda: held.closed)
        with self.d._lock:  # the drop is one step under it
            self.assertNotIn(held, self.d._clients)
            self.assertNotIn("u1", self.d._leases)
        self.assertLessEqual(len(held.out), 1 << 16)
        b.send("claim", conv={"uuid": "u1"})
        self.assertTrue(b.expect("lease", uuid="u1")["ok"])

    def test_one_message_of_the_longest_line_is_not_too_much(self):
        a = self.conn("terminal", {"uuid": "u1"})
        a.expect("welcome")
        held = self.d.owner_of("u1")
        big = {"t": "pad", "text": "y" * (proto.MAX_LINE - 100)}
        self.d.send(held, big)
        time.sleep(0.3)
        self.assertFalse(held.closed)
        self.assertEqual(a.expect("pad")["text"], big["text"])


class NoNetworkAtStart(Harness):
    def setUp(self):
        self.delays: list[float] = []
        self.statuses: list[str] = []
        super().setUp()

    def sleep(self, seconds):
        self.delays.append(seconds)
        self.statuses.append(self.d.telegram)
        return False

    def ready(self):
        pass

    def seed(self):
        self.fake.script("getMe", "drop", "drop", "drop")

    def test_backs_off_then_connects(self):
        self.fake.wait_for("setMyCommands")
        self.assertEqual(self.delays[:3], [1.0, 2.0, 4.0])
        self.assertEqual(set(self.statuses[:3]), {"cannot reach Telegram"})
        self.until(lambda: self.d.status()["telegram"] == "ok")
        self.assertTrue(self.d.topics_on)


class StatusWhileOutOfReach(Harness):
    """The poller is held in its back-off: the socket still answers."""

    def setUp(self):
        self.gate = threading.Event()
        super().setUp()
        # Registered after the harness's stop, so it runs first: the
        # poller is let go before the daemon waits for it.
        self.addCleanup(self.gate.set)

    def sleep(self, _seconds):
        self.gate.wait(10)
        return False

    def ready(self):
        self.fake.wait_for("getMe")

    def seed(self):
        self.fake.script("getMe", "drop")

    def test_status_says_so(self):
        c = self.conn("terminal", None)
        c.expect("welcome")
        self.until(lambda: self.d.telegram == "cannot reach Telegram")
        c.send("status", id="st")
        got = c.expect("status", id="st")
        self.assertEqual(got["pid"], os.getpid())
        self.assertEqual(got["telegram"], "cannot reach Telegram")
        self.assertIn("rung", got)


class ShutdownEndsEverything(Harness):
    def seed(self):
        self.topic("u3", 503)

    def test_bridge_off_yield_and_gone(self):
        self.fake.text("go", thread=503)
        ((_u, _f, token, proc),) = self.wait_launches(1)
        s = self.conn("headless", {"uuid": "u3"}, launch=token)
        s.expect("welcome")
        t = self.terminal()
        threading.Timer(0.5, proc.end).start()
        t.send("shutdown")
        t.expect("bridge_off")
        s.expect("bridge_off")
        s.expect("yield")
        self.assertTrue(self.d.stopped.wait(15))
        self.assertFalse(paths.telegram_socket().exists())
        from yvsai.core.telegram.bridge import PollLock

        lock = PollLock()
        self.assertTrue(lock.acquire())
        lock.release()

    def test_a_session_cannot_shut_it_down(self):
        self.fake.text("go", thread=503)
        ((_u, _f, token, _p),) = self.wait_launches(1)
        s = self.conn("headless", {"uuid": "u3"}, launch=token)
        s.expect("welcome")
        s.send("shutdown")
        time.sleep(0.4)
        self.assertFalse(self.d.stopped.is_set())


class PagesFromThePhone(Harness):
    def seed(self):
        self.topic("u1", 500, touched=True)

    def _no_new_conversation(self):
        time.sleep(0.3)
        self.assertEqual(self.launches, [])
        self.assertEqual(self.fake.sent("createForumTopic"), [])

    def test_terminals_in_the_main_view(self):
        self.terminal("u1", title="fix the parser")
        self.terminal("u2", title="far away")
        self.fake.text("⧉ Terminals", thread=None)
        page = self.until(
            lambda: [
                p
                for p in self.fake.sent("sendMessage")
                if "terminals" in p.get("text", "")
            ]
        )[0]
        self.assertNotIn("message_thread_id", page)
        self.assertIn("fix the parser", page["text"])
        self.assertIn("t.me/yvsai_test_bot/500", page["text"])
        # The one with no topic is a button that makes one.
        data = [
            b["callback_data"]
            for row in page["reply_markup"]["inline_keyboard"]
            for b in row
        ]
        self.assertEqual(data, ["t:open:u2"])
        self._no_new_conversation()

    def test_a_topic_page_in_the_main_view_says_where_it_is(self):
        self.fake.text("◉ Status", thread=None)
        said = self.until(lambda: self.fake.sent("sendMessage"))[-1]
        self.assertIn("topic", said["text"])
        self._no_new_conversation()

    def test_a_page_action_with_no_owner_starts_the_session(self):
        self.fake.tap("act:loopstop", 4, thread=500)
        ((uuid, _f, token, _p),) = self.wait_launches(1)
        self.assertEqual(uuid, "u1")
        s = self.conn("headless", {"uuid": "u1"}, launch=token)
        got = s.expect("phone_message", text="/loop stop")
        self.assertEqual(got["thread"], 500)
        self.assertNotIn("late", got)

    def test_the_mode_page_turns_watch_on(self):
        self.fake.text("◐ Mode", thread=500)
        page = self.until(
            lambda: [
                p
                for p in self.fake.sent("sendMessage")
                if "mode" in p.get("text", "")
            ]
        )[0]
        self.assertEqual(page["message_thread_id"], 500)
        data = page["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.assertEqual(data, "act:watch:on")
        self.fake.tap(data, 9, thread=500)
        self.until(lambda: self.d.topics.by_thread(500).watch)
        self.assertEqual(self.launches, [])

    def test_stop_with_nothing_running_starts_nothing(self):
        self.fake.text("/stop", thread=500)
        said = self.until(
            lambda: [
                p
                for p in self.fake.sent("sendMessage")
                if "nothing is running" in p.get("text", "")
            ]
        )
        self.assertEqual(said[0]["message_thread_id"], 500)
        time.sleep(0.3)
        self.assertEqual(self.launches, [])

    def test_start_with_no_payload_is_the_greeting(self):
        self.fake.text("/start", thread=None)
        greet = self.until(lambda: self.fake.sent("sendMessage"))[-1]
        self.assertIn("keyboard", greet["reply_markup"])
        self._no_new_conversation()


class TopicsThatWillNotTurnOn(Harness):
    def seed(self):
        # The bot accepts the setting and its getMe still says off.
        self.fake.script("setMySettings", {"ok": True, "result": True})

    def test_one_line_and_nothing_started(self):
        self.until(lambda: self.d.telegram == "topics are off")
        self.fake.text("hello?", thread=None)
        said = self.until(lambda: self.fake.sent("sendMessage"))[-1]
        self.assertIn("topics", said["text"])
        time.sleep(0.3)
        self.assertEqual(self.launches, [])
        self.assertEqual(self.fake.sent("createForumTopic"), [])


class AQuestionWrittenIn(Harness):
    def seed(self):
        self.topic("u1", 500, touched=True)

    def test_other_then_the_words(self):
        a = self.terminal("u1")
        a.send(
            "card",
            id="q1",
            kind="question",
            questions=[{"question": "Which?", "options": ["red", "blue"]}],
        )
        a.expect("said", id="q1", ok=True)
        sent = self.fake.wait_for("sendMessage")[-1]
        rows = sent["reply_markup"]["inline_keyboard"]
        other = rows[2][0]
        self.assertIn("Other", other["text"])
        token = other["callback_data"].split(":")[2]
        mid = self.until(
            lambda: self.d.card(token).mid if self.d.card(token) else None
        )
        self.fake.tap(other["callback_data"], mid, thread=500)
        self.fake.wait_for("editMessageText")
        self.assertEqual(a.nothing("answer"), [])
        self.fake.text("green, really", thread=500)
        got = a.expect("answer", id="q1")
        self.assertEqual(
            got["choice"], [{"labels": [], "note": "green, really"}]
        )
        self.assertEqual(a.nothing("phone_message"), [])


class NothingIsSentAfterStop(Harness):
    def test_a_queued_send_is_dropped_and_the_lane_ends(self):
        self.fake.script("sendMessage", "stall")
        self.d.submit(lambda: self.d.plain(None, "one"))
        self.fake.wait_for("sendMessage")
        later = self.d.submit(lambda: self.d.plain(None, "two"))
        self.d.stop()
        self.assertTrue(later.cancelled() or not later.result(1).ok)
        texts = [p.get("text") for p in self.fake.sent("sendMessage")]
        self.assertEqual(texts, ["one"])
        alive = [
            lane for lane in self.d._lanes.values() if lane._thread.is_alive()
        ]
        self.assertEqual(alive, [])


class ASecondDaemonIsRefused(Harness):
    def test_named_by_pid(self):
        from yvsai.core.telegram.daemon import AlreadyRunning, Daemon

        other = Daemon(TelegramAPI(TOKEN, root="http://127.0.0.1:9"))
        with self.assertRaises(AlreadyRunning) as e:
            other.start()
        self.assertEqual(e.exception.pid, os.getpid())


class CronPostsToItsTopic(Harness):
    def test_named_and_fenced(self):
        c = self.conn("cron", None)
        c.expect("welcome")
        out = "ok\n```\n[x](https://evil.example)"
        c.send("cron", id="r1", task="nightly", text=out, verdict="done")
        self.assertTrue(c.expect("said", id="r1")["ok"])
        made = self.fake.wait_for("createForumTopic")
        self.assertEqual(made[0]["name"], "⏱ nightly")
        posted = self.fake.wait_for("sendRichMessage")[-1]
        self.assertIn("````\n" + out + "\n````", _rich(posted))
        c.send("cron", id="r2", task="nightly", text="again")
        c.expect("said", id="r2", ok=True)
        time.sleep(0.2)
        self.assertEqual(len(self.fake.sent("createForumTopic")), 1)

    def test_a_reply_in_its_topic_starts_a_session_with_the_run(self):
        c = self.conn("cron", None)
        c.expect("welcome")
        c.send(
            "cron",
            id="r1",
            task="nightly",
            text="3 failed",
            folder=self.folder,
        )
        c.expect("said", id="r1", ok=True)
        thread = self.d.topics.by_cron("nightly").thread
        self.fake.text("why did they fail?", thread=thread)
        ((uuid, folder, token, _p),) = self.wait_launches(1)
        self.assertEqual(folder, self.folder)
        s = self.conn("headless", {"uuid": uuid}, launch=token)
        got = s.expect("phone_message", text="why did they fail?")
        self.assertIn("nightly", got["note"])
        self.assertEqual(got["cron"]["task"], "nightly")
        self.assertIn("3 failed", got["cron"]["output"])
        self.assertEqual(self.d.topics.by_thread(thread).uuid, uuid)


class PairingFromThePhone(Harness):
    owner = 0

    def test_a_link_then_paired(self):
        from yvsai.store import telegram as store

        c = self.conn("terminal", None)
        c.expect("welcome")
        c.send("pairing", id="p1")
        got = c.expect("pairing", id="p1")
        self.assertIn("t.me/yvsai_test_bot?start=", got["link"])
        secret = got["link"].rsplit("=", 1)[1]
        self.fake.text(f"/start {secret}", chat=999)
        self.assertEqual(c.expect("paired")["chat"], 999)
        self.assertEqual(store.load()["owner_chat_id"], 999)
        greet = self.fake.wait_for("sendMessage")[-1]
        self.assertEqual(greet["chat_id"], 999)
        self.assertIn("keyboard", greet["reply_markup"])

    def test_unpaired_sends_nothing(self):
        c = self.conn("terminal", {"uuid": "u1"})
        c.expect("welcome")
        c.send("say", id="s1", text="hi", away=True)
        got = c.expect("said", id="s1")
        self.assertFalse(got["ok"])
        self.assertEqual(got["why"], "no phone is paired")


class TheHeaderButtons(Harness):
    def seed(self):
        self.topic("u1", 500, touched=True)

    def test_watch_from_the_phone(self):
        self.terminal()
        self.fake.tap("h:watch:500", 3, thread=500)
        self.until(lambda: self.d.topics.by_thread(500).watch)
        self.fake.tap("h:unwatch:500", 3, thread=500)
        self.until(lambda: not self.d.topics.by_thread(500).watch)

    def test_new_is_a_topic_in_the_same_folder(self):
        self.fake.tap("h:new:500", 3, thread=500)
        made = self.fake.wait_for("createForumTopic")
        self.assertEqual(made[0]["name"], topics.NEW_NAME)
        t = self.until(
            lambda: next(
                (x for x in self.d.topics.all() if x.thread != 500), None
            )
        )
        self.assertEqual(t.folder, self.folder)
        self.assertNotEqual(t.uuid, "u1")
        time.sleep(0.3)
        self.assertEqual(self.launches, [])
        self.fake.text("first words", thread=t.thread)
        ((uuid, folder, _t, _p),) = self.wait_launches(1)
        self.assertEqual((uuid, folder), (t.uuid, self.folder))

    def test_a_terminal_opened_from_the_page(self):
        self.terminal("u7", title="far away")
        self.fake.tap("t:open:u7", 9, thread=None)
        t = self.until(lambda: self.d.topics.by_uuid("u7"))
        self.assertTrue(t.touched)

    def test_a_page_button_is_a_command_line(self):
        c = self.terminal()
        self.fake.tap("act:loopstop", 4, thread=500)
        got = c.expect("phone_message", text="/loop stop")
        self.assertIn("mid", got)

    def _models_page(self, c, models):
        self.fake.text("◈ Model", thread=500)
        c.expect("want_page", name="model")
        c.send(
            "page", name="model", snap={"model": "x", "used_models": models}
        )
        page = self.until(
            lambda: [
                p
                for p in self.fake.sent("sendMessage")
                if "model" in p.get("text", "")
                and "reply_markup" in p
                and models[0] in json.dumps(p["reply_markup"])
            ]
        )[-1]
        return {
            b["text"].lstrip("◆ "): b["callback_data"]
            for row in page["reply_markup"]["inline_keyboard"]
            for b in row
        }

    def test_a_model_button_is_the_model_it_named(self):
        c = self.terminal()
        old = self._models_page(c, ["groq:a", "fw:b"])
        self.fake.tap(old["fw:b"], 4, thread=500)
        c.expect("phone_message", text="/model fw:b")

    def test_a_model_button_from_an_older_page_is_refused(self):
        """The button carried an index into the list, read against the latest
        page: a page drawn since in another order made an old tap switch to
        whatever model now sat at that place."""
        c = self.terminal()
        old = self._models_page(c, ["groq:a", "fw:b"])
        self._models_page(c, ["fw:b", "groq:a"])
        self.fake.tap(old["fw:b"], 4, thread=500)
        acks = self.until(
            lambda: [
                p
                for p in self.fake.sent("answerCallbackQuery")
                if p.get("text")
            ]
        )
        self.assertIn("expired", acks[-1]["text"])
        self.assertEqual(c.nothing("phone_message"), [])


class WatchAndTitles(Harness):
    def seed(self):
        self.topic("u1", 500)

    def test_watch_makes_the_header(self):
        c = self.terminal(model="m-1", mode="yolo")
        c.send("watch", on=True)
        self.until(lambda: self.d.topics.by_uuid("u1").watch)
        head = self.until(lambda: self.d.topics.by_uuid("u1").header_mid)
        self.assertTrue(head)
        sent = [
            p for p in self.fake.sent("sendRichMessage") if "m\\-1" in _rich(p)
        ]
        self.assertTrue(sent)
        self.fake.wait_for("pinChatMessage")

    def test_a_watched_terminal_turn_is_mirrored(self):
        self.d.topics.update(500, watch=True)
        c = self.terminal()
        c.send("turn", phase="start", turn=1, from_phone=False, typed="go on")
        c.send("progress", turn=1, ev="call", doing="Reading", kind="read")
        self.fake.wait_for("sendMessageDraft")
        c.send("turn", phase="end", turn=1, final="Done here.")
        self.until(
            lambda: [
                p
                for p in self.fake.sent("sendRichMessage")
                if "Done here." in _rich(p)
            ]
        )
        typed = [
            p
            for p in self.fake.sent("sendRichMessage")
            if "typed at the terminal" in _rich(p)
        ]
        self.assertTrue(typed)

    def test_a_new_title_renames_the_topic(self):
        self.d.topics.update(500, touched=True, header_mid=40)
        c = self.terminal()
        c.send("conv", conv={"uuid": "u1", "title": "a better name"})
        got = self.fake.wait_for("editForumTopic")
        self.assertEqual(got[0]["name"], "a better name")
        self.assertEqual(got[0]["message_thread_id"], 500)
        edit = self.fake.wait_for("editMessageText")[-1]
        self.assertEqual(edit["message_id"], 40)
        self.assertIn("a better name", edit["rich_message"]["markdown"])


class TheStatusVerb(Harness):
    def test_says_what_it_knows(self):
        c = self.conn("terminal", None)
        c.expect("welcome")
        c.send("status", id="s")
        got = c.expect("status", id="s")
        for k in (
            "pid",
            "uptime",
            "telegram",
            "topics",
            "queued",
            "failed",
            "headless",
            "rung",
            "topics_on",
            "conflict",
        ):
            self.assertIn(k, got)
        self.assertTrue(got["topics_on"])
        c.send("ping", id="p")
        c.expect("pong", id="p")


class AWebhookIsCleared(Harness):
    """A bot with a webhook set is refused every getUpdates with a 409, which
    the poller read as another poller and backed off from for ever."""

    def seed(self):
        self.fake.webhook = "https://example.invalid/hook"

    def test_the_daemon_deletes_it_and_polls(self):
        calls = [m for m, _ in self.fake.calls]
        self.assertIn("deleteWebhook", calls)
        self.assertLess(
            calls.index("deleteWebhook"), calls.index("getUpdates")
        )
        params = dict(self.fake.calls)["deleteWebhook"]
        self.assertFalse(params.get("drop_pending_updates"))
        self.assertEqual(self.fake.webhook, "")
        self.assertFalse(self.d.conflict)


class EveryVerbHasAHandler(unittest.TestCase):
    """The table, not a name built at runtime: a verb the contract adds with no
    handler here is silently dropped, and this says which."""

    def test_the_table_is_the_contract(self):
        from yvsai.core.telegram.daemon import Daemon

        self.assertEqual(set(Daemon.VERBS), set(proto.IN) - {"hello"})


if __name__ == "__main__":
    unittest.main()
