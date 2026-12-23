"""Choosing the folder a phone conversation works in, the bot's menu commands,
and what the bridge before the daemon left behind.
"""

from __future__ import annotations

import json
import os
import time

from tests.fake_telegram import OWNER
from tests.test_telegram_daemon import Harness
from yvsai import paths
from yvsai.core.telegram import ui


def _texts(fake, method="sendMessage"):
    return [str(p.get("text") or "") for p in fake.sent(method)]


def _keyboard_labels(p: dict) -> list[str]:
    kb = p.get("reply_markup")
    if isinstance(kb, str):
        kb = json.loads(kb)
    rows = (kb or {}).get("keyboard") or (kb or {}).get("inline_keyboard")
    out = []
    for row in rows or ():
        for b in row:
            out.append(b["text"] if isinstance(b, dict) else str(b))
    return out


def _buttons(p: dict) -> list[tuple[str, str]]:
    kb = p.get("reply_markup")
    if isinstance(kb, str):
        kb = json.loads(kb)
    out = []
    for row in (kb or {}).get("inline_keyboard") or ():
        for b in row:
            out.append((b["text"], b.get("callback_data", "")))
    return out


class TheOldBridgesLeftoversGo(Harness):
    """The old bridge's greeting, its keyboard and its files."""

    def seed(self):
        cache = paths.cache_dir()
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "telegram-anchor.json").write_text(
            json.dumps({"chat": OWNER, "mid": 1437})
        )
        (cache / "telegram-focus.json").write_text('{"pid": 0}')
        (cache / "tg-instances").mkdir()
        (cache / "tg-instances" / "1234.json").write_text("{}")

    def test_the_old_greeting_is_deleted(self):
        (p,) = self.fake.wait_for("deleteMessage")
        self.assertEqual(int(p["chat_id"]), OWNER)
        self.assertEqual(int(p["message_id"]), 1437)

    def test_the_old_files_are_gone(self):
        self.fake.wait_for("deleteMessage")
        cache = paths.cache_dir()
        self.until(lambda: not (cache / "telegram-anchor.json").exists())
        self.assertFalse((cache / "telegram-focus.json").exists())
        self.assertFalse((cache / "tg-instances").exists())

    def test_the_new_keyboard_is_sent_once(self):
        got = self.until(
            lambda: [
                p
                for p in self.fake.sent("sendMessage")
                if "⌂ Repos" in _keyboard_labels(p)
            ]
        )
        self.assertEqual(len(got), 1)
        self.assertNotIn("message_thread_id", got[0])


class AnAnchorForAnotherChatIsNotTouched(Harness):
    def seed(self):
        cache = paths.cache_dir()
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "telegram-anchor.json").write_text(
            json.dumps({"chat": 12345, "mid": 9})
        )

    def test_nothing_is_deleted_but_the_file(self):
        self.until(
            lambda: not (paths.cache_dir() / "telegram-anchor.json").exists()
        )
        time.sleep(0.3)
        self.assertEqual(self.fake.sent("deleteMessage"), [])


class AFreshHomeIsSentNoKeyboard(Harness):
    def test_nothing_is_said_at_start(self):
        time.sleep(0.4)
        self.assertEqual(self.fake.sent("sendMessage"), [])
        self.assertEqual(self.fake.sent("deleteMessage"), [])

    def test_the_keyboard_is_stamped(self):
        self.until(lambda: paths.telegram_keyboard_file().exists())


class AnOldKeyboardIsReplaced(Harness):
    """A home whose phone was last sent another keyboard gets this one."""

    def seed(self):
        f = paths.telegram_keyboard_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps([["◉ Status"]]))

    def test_sent_and_stamped(self):
        self.until(
            lambda: [
                p
                for p in self.fake.sent("sendMessage")
                if "⌂ Repos" in _keyboard_labels(p)
            ]
        )
        self.until(
            lambda: (
                json.loads(paths.telegram_keyboard_file().read_text())
                == ui.NAV_ROWS
            )
        )


class TheMenuInTheMainView(Harness):
    """A menu command typed outside every topic is this program's to answer,
    never a new conversation."""

    def _said(self, n=1):
        self.fake.wait_for("sendMessage", n=n)
        return _texts(self.fake)

    def test_help_says_what_the_phone_does(self):
        self.fake.text("/help")
        (said,) = self._said()
        self.assertIn("/repo", said)
        self.assertIn("/new", said)
        self.assertEqual(self.fake.sent("createForumTopic"), [])

    def test_help_with_the_bots_name(self):
        self.fake.text("/help@yvsai_test_bot")
        self.assertIn("/repo", self._said()[0])

    def test_stop_starts_nothing(self):
        self.fake.text("/stop")
        (said,) = self._said()
        self.assertIn("topic", said)
        self.assertEqual(self.fake.sent("createForumTopic"), [])
        self.assertEqual(self.launches, [])

    def test_watch_says_where_it_works(self):
        self.fake.text("/watch")
        self.assertIn("topic", self._said()[0])
        self.assertEqual(self.fake.sent("createForumTopic"), [])

    def test_compact_says_where_it_works(self):
        self.fake.text("/compact")
        self.assertIn("topic", self._said()[0])
        self.assertEqual(self.launches, [])

    def test_new_starts_a_topic_in_home(self):
        self.fake.text("/new")
        self.fake.wait_for("createForumTopic")
        t = self.until(lambda: self.d.topics.all())
        self.assertEqual(t[0].folder, self.d.home)
        time.sleep(0.3)
        self.assertEqual(self.launches, [])

    def test_new_with_a_folder(self):
        self.fake.text(f"/new {self.folder}")
        self.fake.wait_for("createForumTopic")
        (t,) = self.until(lambda: self.d.topics.all())
        self.assertEqual(t.folder, self.folder)

    def test_repo_with_a_folder_starts_a_conversation_there(self):
        self.fake.text(f"/repo {self.folder}")
        self.fake.wait_for("createForumTopic")
        (t,) = self.until(lambda: self.d.topics.all())
        self.assertEqual(t.folder, self.folder)

    def test_a_folder_that_is_not_one_is_refused(self):
        self.fake.text("/repo /no/such/place")
        (said,) = self._said()
        self.assertIn("not a folder", said)
        self.assertEqual(self.fake.sent("createForumTopic"), [])

    def test_a_tilde_is_the_home_folder(self):
        self.fake.text("/repo ~")
        self.fake.wait_for("createForumTopic")
        (t,) = self.until(lambda: self.d.topics.all())
        self.assertEqual(t.folder, os.path.expanduser("~"))

    def test_another_bots_command_is_a_message(self):
        """`/help@other_bot` is not addressed to this bot: it is text, and
        outside every topic text starts a conversation."""
        self.fake.text("/help@other_bot")
        self.fake.wait_for("createForumTopic")

    def test_a_word_that_is_no_command_is_a_message(self):
        self.fake.text("/deploy now")
        self.fake.wait_for("createForumTopic")


class TheReposPage(Harness):
    def seed(self):
        self.other = os.path.join(self.home, "other")
        os.makedirs(self.other)
        self.topic("u1", 500, folder=self.other, last=time.time())

    def _page(self):
        got = self.until(
            lambda: [
                p
                for p in self.fake.sent("sendMessage")
                if "repos" in str(p.get("text") or "")
            ]
        )
        return got[-1]

    def test_the_button_opens_the_page(self):
        self.fake.text("⌂ Repos")
        p = self._page()
        shown = [label for label, _ in _buttons(p)]
        self.assertTrue(any("other" in s for s in shown), shown)
        self.assertNotIn("message_thread_id", p)

    def test_repo_bare_opens_it(self):
        self.fake.text("/repo")
        self._page()

    def test_a_folder_that_is_gone_is_not_listed(self):
        self.topic("u9", 509, folder="/no/such/place")
        self.fake.text("⌂ Repos")
        p = self._page()
        self.assertFalse(any("such" in s for s, _ in _buttons(p)))

    def test_a_tap_in_the_main_view_starts_a_conversation_there(self):
        self.fake.text("⌂ Repos")
        p = self._page()
        (data,) = [d for s, d in _buttons(p) if "other" in s]
        self.fake.tap(data, message_id=900)
        self.fake.wait_for("createForumTopic")
        new = self.until(
            lambda: [t for t in self.d.topics.all() if t.thread != 500]
        )
        self.assertEqual(new[0].folder, self.other)

    def test_a_tap_on_a_page_from_before_the_list_moved_is_expired(self):
        self.fake.text("⌂ Repos")
        p = self._page()
        (data,) = [d for s, d in _buttons(p) if "other" in s]
        third = os.path.join(self.home, "third")
        os.makedirs(third)
        self.topic("u3", 503, folder=third, last=time.time() + 60)
        self.fake.tap(data, message_id=900)
        (ans,) = self.fake.wait_for("answerCallbackQuery")
        self.assertIn("expired", str(ans.get("text") or "").lower())
        time.sleep(0.2)
        self.assertEqual(self.fake.sent("createForumTopic"), [])

    def test_in_a_topic_it_says_where_the_conversation_is(self):
        self.fake.text("/repo", thread=500)
        p = self._page()
        self.assertIn("other", p["text"])
        self.assertEqual(int(p["message_thread_id"]), 500)


class MovingAConversation(Harness):
    def seed(self):
        self.other = os.path.join(self.home, "other")
        os.makedirs(self.other)
        self.topic("u1", 500, title="fix")

    def test_idle_it_moves_and_the_next_message_starts_there(self):
        self.fake.text(f"/repo {self.other}", thread=500)
        self.until(lambda: self.d.topics.by_thread(500).folder == self.other)
        self.fake.text("carry on", thread=500)
        ((uuid, folder, token, _p),) = self.wait_launches(1)
        self.assertEqual((uuid, folder), ("u1", self.other))
        s = self.conn("headless", {"uuid": "u1"}, launch=token)
        s.expect("welcome")
        got = s.expect("phone_message", text="carry on")
        self.assertEqual(
            got.get("moved"), {"from": self.folder, "to": self.other}
        )

    def test_the_move_is_said_once(self):
        self.fake.text(f"/repo {self.other}", thread=500)
        self.until(lambda: self.d.topics.by_thread(500).folder == self.other)
        self.fake.text("one", thread=500)
        ((_u, _f, token, _p),) = self.wait_launches(1)
        s = self.conn("headless", {"uuid": "u1"}, launch=token)
        s.expect("welcome")
        s.expect("phone_message", text="one")
        self.fake.text("two", thread=500)
        got = s.expect("phone_message", text="two")
        self.assertNotIn("moved", got)

    def test_the_move_is_confirmed_in_the_topic(self):
        self.fake.text(f"/repo {self.other}", thread=500)
        said = self.until(
            lambda: [
                p
                for p in self.fake.sent("sendMessage")
                if p.get("message_thread_id") is not None
                and "other" in str(p.get("text") or "")
            ]
        )
        self.assertEqual(int(said[0]["message_thread_id"]), 500)

    def test_the_same_folder_moves_nothing(self):
        self.fake.text(f"/repo {self.folder}", thread=500)
        said = self.until(
            lambda: [t for t in _texts(self.fake) if "already" in t]
        )
        self.assertTrue(said)
        self.assertEqual(self.d.topics.by_thread(500).moved_from, "")

    def test_a_terminal_holding_it_refuses(self):
        self.terminal("u1")
        self.fake.text(f"/repo {self.other}", thread=500)
        said = self.until(
            lambda: [t for t in _texts(self.fake) if "terminal" in t]
        )
        self.assertTrue(said)
        self.assertEqual(self.d.topics.by_thread(500).folder, self.folder)

    def test_a_folder_that_is_not_one_is_refused(self):
        self.fake.text("/repo nowhere-at-all", thread=500)
        self.until(
            lambda: [t for t in _texts(self.fake) if "not a folder" in t]
        )
        self.assertEqual(self.d.topics.by_thread(500).folder, self.folder)

    def test_a_relative_path_is_read_from_the_conversations_folder(self):
        sub = os.path.join(self.folder, "sub")
        os.makedirs(sub)
        self.fake.text("/repo sub", thread=500)
        self.until(lambda: self.d.topics.by_thread(500).folder == sub)

    def test_a_tap_in_a_topic_moves_it(self):
        self.fake.text("⌂ Repos", thread=500)
        p = self.until(
            lambda: [
                p
                for p in self.fake.sent("sendMessage")
                if "repos" in str(p.get("text") or "")
            ]
        )[-1]
        (data,) = [d for s, d in _buttons(p) if s.endswith("other")]
        self.fake.tap(data, message_id=900, thread=500)
        self.until(lambda: self.d.topics.by_thread(500).folder == self.other)
        self.assertEqual(self.fake.sent("createForumTopic"), [])


class MovingARunningSession(Harness):
    """A headless session holds the conversation."""

    def seed(self):
        self.other = os.path.join(self.home, "other")
        os.makedirs(self.other)
        self.topic("u1", 500, title="fix")

    def _running(self):
        self.fake.text("first", thread=500)
        ((_u, folder, token, p),) = self.wait_launches(1)
        self.assertEqual(folder, self.folder)
        s = self.conn("headless", {"uuid": "u1"}, launch=token)
        s.expect("welcome")
        got = s.expect("phone_message", text="first")
        s.send("took", update=got["update"])
        return s, p

    def test_it_is_asked_to_yield(self):
        s, _p = self._running()
        self.fake.text(f"/repo {self.other}", thread=500)
        s.expect("yield")
        self.assertEqual(self.d.topics.by_thread(500).folder, self.other)

    def test_its_old_folder_is_not_taken_back(self):
        s, _p = self._running()
        self.fake.text(f"/repo {self.other}", thread=500)
        s.expect("yield")
        s.send(
            "conv",
            conv={"uuid": "u1", "folder": self.folder, "scope": "old"},
        )
        time.sleep(0.3)
        t = self.d.topics.by_thread(500)
        self.assertEqual(t.folder, self.other)
        self.assertNotEqual(t.scope, "old")

    def test_a_message_meanwhile_goes_to_the_new_session(self):
        s, p = self._running()
        self.fake.text(f"/repo {self.other}", thread=500)
        s.expect("yield")
        self.fake.text("second", thread=500)
        time.sleep(0.3)
        self.assertEqual(s.nothing("phone_message"), [])
        s.close()
        p.end()
        launches = self.wait_launches(2)
        _u, folder, token, _p2 = launches[1]
        self.assertEqual(folder, self.other)
        s2 = self.conn("headless", {"uuid": "u1"}, launch=token)
        s2.expect("welcome")
        got = s2.expect("phone_message", text="second")
        self.assertEqual(got.get("moved", {}).get("to"), self.other)


class TheMenuInATopic(Harness):
    def seed(self):
        self.topic("u1", 500, title="fix")

    def test_watch_toggles(self):
        self.fake.text("/watch", thread=500)
        self.until(lambda: self.d.topics.by_thread(500).watch)
        self.fake.text("/watch", thread=500)
        self.until(lambda: not self.d.topics.by_thread(500).watch)

    def test_status_bare_asks_its_owner_for_the_page(self):
        c = self.terminal("u1")
        self.fake.text("/status", thread=500)
        c.expect("want_page", name="status")
        self.assertEqual(c.nothing("phone_message"), [])

    def test_model_with_a_name_goes_to_the_session(self):
        c = self.terminal("u1")
        self.fake.text("/model gpt", thread=500)
        c.expect("phone_message", text="/model gpt")

    def test_compact_goes_to_the_session(self):
        c = self.terminal("u1")
        self.fake.text("/compact", thread=500)
        c.expect("phone_message", text="/compact")

    def test_new_starts_a_topic_in_this_folder(self):
        self.fake.text("/new", thread=500)
        self.fake.wait_for("createForumTopic")
        new = self.until(
            lambda: [t for t in self.d.topics.all() if t.thread != 500]
        )
        self.assertEqual(new[0].folder, self.folder)

    def test_help_answers_in_the_topic(self):
        self.fake.text("/help", thread=500)
        (p,) = self.fake.wait_for("sendMessage")
        self.assertEqual(int(p["message_thread_id"]), 500)
        self.assertIn("/repo", p["text"])


class TheMenuNamesRepo(Harness):
    def test_set_my_commands_has_repo(self):
        (p,) = self.fake.wait_for("setMyCommands")
        cmds = p["commands"]
        if isinstance(cmds, str):
            cmds = json.loads(cmds)
        self.assertIn("repo", [c["command"] for c in cmds])
