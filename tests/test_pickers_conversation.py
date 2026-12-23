"""The conversation's own commands on the picker kit."""

from __future__ import annotations

import io
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from tests.dialog_rig import Rig, press
from yvsai import commands, paths
from yvsai.commands import session as S
from yvsai.store import settings as store
from yvsai.store.db import Database
from yvsai.ui import render, theme
from yvsai.ui.render import visible_len

commands.load()

ESCAPE = "\x1b[31m"


def run(name: str, app, arg: str = ""):
    return commands.get(name).handler(app, arg)


class _Db:
    """A throwaway database in place of the program's, as
    `tests.test_resume_pick` builds it."""

    def use_db(self):
        import yvsai.store.db as dbm

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(Path(tmp.name) / "t.db")
        old = dbm._db
        dbm._db = self.db
        self.addCleanup(lambda: setattr(dbm, "_db", old))

    def conversation(
        self, title: str, said: list[tuple[str, str]], model="m", uuid=""
    ) -> int:
        sid = self.db.new_session(model, {}, uuid=uuid)
        self.db.set_title(sid, title)
        for i, (role, text) in enumerate(said):
            self.db.add_message(sid, i, role, text)
        return sid


class _Printed:
    """What a bare form printed where no dialog could open."""

    def capture(self):
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)

    def printed(self) -> str:
        import re

        return re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", self.out.getvalue())


class _Picker(Rig, _Db):
    def app(self, **kw):
        base = dict(
            t=theme.get("fool", "night"),
            screen=self.sc,
            settings={},
            _session_id=None,
            history=[],
            remote=None,
        )
        base.update(kw)
        return NS(**base)

    def fits(self, cols: int, rows: int, opener) -> None:
        """Every row within the screen, and never "Window too small"."""
        self.cols, self.rows = cols, rows
        opener()
        grid = self.grid()
        text = "\n".join(grid)
        self.assertNotIn("too small", text)
        for r in grid:
            self.assertLessEqual(visible_len(r), cols, repr(r))
        self.sc.dialog.close()


# -- /resume ------------------------------------------------------------


class Resume(_Picker):
    COLS, ROWS = 100, 34

    def setUp(self):
        super().setUp()
        self.use_db()
        self.ids = {
            "alpha": self.conversation(
                "alpha",
                [
                    ("user", "start the alpha work"),
                    ("assistant", "alpha begun"),
                ],
            ),
            "parser": self.conversation(
                "fix the parser",
                [
                    ("user", "fix the parser so it reads tabs"),
                    ("assistant", "Done — tabs read now."),
                    ("user", "thanks, now the docs"),
                    ("assistant", "The docs say so too."),
                ],
                model="stub:large",
            ),
        }
        p = mock.patch.object(store, "when_label", lambda _m: "2h ago")
        p.start()
        self.addCleanup(p.stop)

    def open(self, **kw):
        app = self.app(**kw)
        run("resume", app)
        return app

    def test_it_opens_titled_with_its_count_and_a_search(self):
        self.open()
        rows = self.grid()
        top = self.row_with(rows, "Conversations")
        self.assertIn("2 conversations", top)
        # Two rows on one tab draw no search box; a longer list does.
        self.assertNotIn("⌕", "\n".join(rows))
        self.assertEqual(
            self.sc.dialog.spec.placeholder, "Search conversations…"
        )

    def test_a_row_is_its_title_then_when_messages_and_where(self):
        self.open()
        rows = self.grid()
        i = next(n for n, r in enumerate(rows) if "fix the parser" in r)
        self.assertIn("2h ago · 4 messages · stub:large", rows[i + 1])
        # A blank line between entries, as the resume list in the
        # design.
        self.assertEqual(rows[i + 2].strip("│ "), "")

    def test_enter_resumes_by_id_and_closes(self):
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sent, [f"/resume #{self.ids['parser']}"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_right_opens_its_page_and_esc_comes_back(self):
        self.open()
        press(self.sc, "down")
        self.row_with(self.grid(), "❯ alpha")
        press(self.sc, "right")
        rows = self.grid()
        self.row_with(rows, "Conversations › alpha")
        self.row_with(rows, "Esc to go back")
        press(self.sc, "escape")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.row_with(self.grid(), "❯ alpha")
        self.assertEqual(self.sent, [])

    def test_the_page_says_its_first_and_last_messages(self):
        self.open()
        press(self.sc, "right")
        rows = self.grid()
        self.assertIn(
            "fix the parser so it reads tabs",
            self.row_with(rows, "First message"),
        )
        self.assertIn(
            "thanks, now the docs", self.row_with(rows, "Last message")
        )
        self.assertIn(
            "The docs say so too.", self.row_with(rows, "Last reply")
        )
        top = self.row_with(rows, "Conversations › fix the parser")
        self.assertIn("4 messages · stub:large", top)

    def test_the_page_names_its_folder(self):
        uid = "f" * 32
        d = paths.sessions_root() / uid
        d.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: d.rmdir() if d.exists() else None)
        self.conversation("with files", [("user", "hello")], uuid=uid)
        self.open()
        press(self.sc, "right")
        self.assertIn(uid[:8], self.row_with(self.grid(), "Folder"))

    def test_the_pages_resume_sends_the_line_and_closes(self):
        self.open()
        press(self.sc, "right")
        self.row_with(self.grid(), "❯ Resume")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [f"/resume #{self.ids['parser']}"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_open_conversation_opens_its_page_rather_than_reloading(self):
        self.open(_session_id=self.ids["parser"])
        self.assertIn("✓", self.row_with(self.grid(), "fix the parser"))
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.row_with(self.grid(), "Conversations › fix the parser")

    def test_the_open_conversation_is_renamed_from_its_page(self):
        self.open(_session_id=self.ids["parser"])
        press(self.sc, "right")
        rows = self.grid()
        self.assertIn("conversation you are in", self.row_with(rows, "Resume"))
        self.sc.dialog._land_on("rename")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.entry.text, "fix the parser")
        self.sc.dialog.entry.text = "the parser, tabs"
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/save the parser, tabs"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_open_one_is_not_resumed_from_its_page(self):
        self.open(_session_id=self.ids["parser"])
        press(self.sc, "right", "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)

    def test_another_is_renamed_only_once_it_is_open(self):
        # `/save <name>` names the conversation that is open
        self.open(_session_id=self.ids["alpha"])
        press(self.sc, "right")
        self.sc.dialog._land_on("rename")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.sc.dialog.page.kind, "detail")
        self.row_with(self.grid(), "resume it first")

    def test_a_title_from_outside_is_one_line_and_never_the_line(self):
        evil = self.conversation(
            f"build; rm -rf ~ {ESCAPE}red\nnext", [("user", "x")]
        )
        self.open()
        rows = self.grid()
        row = self.row_with(rows, "build; rm -rf ~")
        self.assertNotIn("\x1b", row)
        self.assertFalse(
            [r for r in rows if r.lstrip("│ ").startswith("next")]
        )
        press(self.sc, "enter")
        self.assertEqual(self.sent, [f"/resume #{evil}"])

    def test_rows_are_read_once_and_a_page_when_it_opens(self):
        calls = {"sessions": 0, "messages": 0}
        real_sessions = store.sessions
        real_load = self.db.load_messages

        def sessions(*a, **k):
            calls["sessions"] += 1
            return real_sessions(*a, **k)

        def load(*a, **k):
            calls["messages"] += 1
            return real_load(*a, **k)

        with (
            mock.patch.object(store, "sessions", sessions),
            mock.patch.object(self.db, "load_messages", load),
        ):
            self.open()
            for _ in range(3):
                self.grid()
                press(self.sc, "down", "up")
            self.assertEqual(calls, {"sessions": 1, "messages": 0})
            press(self.sc, "right")
            self.grid()
            self.grid()
            self.assertEqual(calls["messages"], 1)

    def test_with_none_saved_it_says_so_once_and_offers_nothing(self):
        with mock.patch.object(store, "sessions", lambda: []):
            self.open()
        rows = self.grid()
        self.assertIn("0 conversations", self.row_with(rows, "Conversations"))
        self.row_with(rows, "Nothing here yet")
        said = [r for r in rows if "saved as it goes" in r]
        self.assertEqual(len(said), 1, "\n".join(rows))
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])

    def test_with_no_screen_it_prints_the_table(self):
        self.capture()
        app = self.app(screen=None)
        S.cmd_resume(app, "")
        self.assertIn("fix the parser", self.printed())

    def test_from_the_phone_it_opens_no_dialog(self):
        app = self.app(_no_dialog=True)
        S.cmd_resume(app, "")
        self.assertFalse(self.sc.dialog.is_open)

    def test_it_fits_at_80_and_120(self):
        for cols in (80, 120):
            with self.subTest(cols=cols):
                self.fits(cols, 30, self.open)
                self.fits(
                    cols, 30, lambda: (self.open(), press(self.sc, "right"))
                )

    def test_it_collapses_at_60_by_14(self):
        self.fits(60, 14, self.open)

    def capture(self):
        _Printed.capture(self)

    def printed(self):
        return _Printed.printed(self)


# -- /sessions ----------------------------------------------------------


class Sessions(_Picker, _Printed):
    COLS, ROWS = 100, 30

    def setUp(self):
        super().setUp()
        self.use_db()
        root = paths.sessions_root()
        root.mkdir(parents=True, exist_ok=True)
        self.here = "a" * 32
        self.old = "b" * 32
        self.dirs = []
        for uid, age in ((self.here, 60), (self.old, 30 * 86400)):
            d = root / uid
            d.mkdir(exist_ok=True)
            (d / "trace.jsonl").write_text("x" * 2048)
            then = time.time() - age
            os.utime(d, (then, then))
            self.dirs.append(d)
        self.addCleanup(self._tidy)
        self.sid_old = self.conversation(
            "the old one", [("user", "hi")], uuid=self.old
        )
        self.conversation("the one here", [("user", "yo")], uuid=self.here)
        p = mock.patch.object(paths, "current_session", lambda: self.here)
        p.start()
        self.addCleanup(p.stop)

    def _tidy(self):
        import shutil

        for d in self.dirs:
            shutil.rmtree(d, ignore_errors=True)

    def open(self):
        run("sessions", self.app())

    def test_bare_opens_the_folders_newest_first(self):
        self.open()
        rows = self.grid()
        top = self.row_with(rows, "Session folders")
        self.assertIn("2 folders", top)
        here = next(i for i, r in enumerate(rows) if "the one here" in r)
        old = next(i for i, r in enumerate(rows) if "the old one" in r)
        self.assertLess(here, old)
        self.assertIn("✓", rows[here])
        self.assertIn(self.old[:8], rows[old + 1])

    def test_enter_opens_a_folders_page(self):
        self.open()
        self.sc.dialog._land_on(self.old)
        press(self.sc, "enter")
        rows = self.grid()
        self.row_with(rows, "Session folders › the old one")
        self.assertIn("2K", self.row_with(rows, "Size"))
        self.assertIn(self.old[:8], self.row_with(rows, "Folder"))
        said = self.row_with(rows, "Conversation")
        self.assertIn(f"#{self.sid_old} · 1 message", said)
        self.assertEqual(self.sent, [])

    def test_the_clean_row_says_what_it_does_in_a_few_words(self):
        self.open()
        row = self.row_with(self.grid(), "Clean old folders")
        self.assertIn("older than", row)
        self.assertNotIn("this terminal", row)

    def test_its_page_resumes_the_conversation(self):
        self.open()
        self.sc.dialog._land_on(self.old)
        press(self.sc, "enter")
        self.sc.dialog._land_on("resume")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [f"/resume #{self.sid_old}"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_cleaning_asks_for_days_and_sends_the_typed_line(self):
        self.open()
        self.sc.dialog._land_on("clean")
        self.row_with(self.grid(), "❯ Clean old folders")
        press(self.sc, "enter", "x", "enter")
        self.assertEqual(self.sent, [])
        self.row_with(self.grid(), "✗")
        self.sc.dialog.entry.text = ""
        press(self.sc, "30", "enter")
        self.assertEqual(self.sent, ["/sessions clean --days 30"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_clean_verb_still_asks_its_card(self):
        self.assertIn("clean", commands.get("sessions").confirm)

    def test_with_no_screen_it_prints_the_folders(self):
        self.capture()
        run("sessions", self.app(screen=None))
        self.assertIn("the old one", self.printed())

    def test_from_the_phone_it_opens_no_dialog(self):
        run("sessions", self.app(_no_dialog=True))
        self.assertFalse(self.sc.dialog.is_open)

    def test_it_fits(self):
        for cols in (80, 120):
            with self.subTest(cols=cols):
                self.fits(cols, 30, self.open)
        self.fits(60, 14, self.open)


# -- /qq ----------------------------------------------------------------


class SideQuestion(_Picker, _Printed):
    def open(self, **kw):
        asked: list[str] = []
        app = self.app(_qq=asked.append, **kw)
        run("qq", app)
        return asked

    def test_bare_opens_a_question_field(self):
        self.open()
        rows = self.grid()
        self.row_with(rows, "Side question")
        self.row_with(rows, "What do you want to know?")
        press(self.sc, "why is it slow", "enter")
        self.assertEqual(self.sent, ["/qq why is it slow"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_last_answer_is_a_row_under_the_field(self):
        self.open(_qq_last="It is the cache.")
        self.row_with(self.grid(), "Last answer")
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent, ["/qq"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_no_last_answer_no_row(self):
        self.open()
        self.assertFalse([r for r in self.grid() if "Last answer" in r])

    def test_the_rows_own_line_opens_the_answer_not_the_field(self):
        # The row sends bare `/qq` while the field is still up (it
        # closes after it sends): that line is the last answer, never
        # the field again on top of itself.
        asked = self.open(_qq_last="It is the cache.")
        self.sc.dialog.page.sel = 0
        run("qq", self.app(_qq=asked.append))
        self.assertEqual(asked, [""])

    def test_with_no_screen_it_asks_as_before(self):
        asked: list[str] = []
        run("qq", self.app(screen=None, _qq=asked.append))
        self.assertEqual(asked, [""])

    def test_from_the_phone_it_asks_as_before(self):
        asked = self.open(_no_dialog=True)
        self.assertEqual(asked, [""])
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_typed_question_is_asked(self):
        asked: list[str] = []
        run("qq", self.app(_qq=asked.append), "why")
        self.assertEqual(asked, ["why"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_it_fits(self):
        for cols in (80, 120):
            with self.subTest(cols=cols):
                self.fits(cols, 30, lambda: self.open(_qq_last="x"))
        self.fits(60, 14, self.open)


# -- /save --------------------------------------------------------------


class Save(_Picker, _Printed):
    def setUp(self):
        super().setUp()
        self.use_db()
        self.sid = self.conversation("fix the parser", [("user", "hi")])

    def test_bare_opens_a_name_field_holding_the_title(self):
        run("save", self.app(_session_id=self.sid))
        rows = self.grid()
        self.row_with(rows, "Name this conversation")
        self.assertEqual(self.sc.dialog.entry.text, "fix the parser")
        self.sc.dialog.entry.text = "parser, tabs"
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/save parser, tabs"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_a_conversation_with_no_row_starts_empty(self):
        run("save", self.app())
        self.assertEqual(self.sc.dialog.entry.text, "")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])

    def test_with_no_screen_it_says_the_usage(self):
        self.capture()
        run("save", self.app(screen=None))
        self.assertIn("usage: /save <name>", self.printed())

    def test_the_typed_name_still_names_the_row(self):
        self.capture()
        app = self.app(
            screen=None, _session_id=self.sid, _titled=lambda _t: None
        )
        run("save", app, "renamed")
        self.assertEqual(store.title_of(self.sid), "renamed")

    def test_it_fits(self):
        for cols in (80, 120):
            with self.subTest(cols=cols):
                self.fits(cols, 30, lambda: run("save", self.app()))
        self.fits(60, 14, lambda: run("save", self.app()))


# -- /search ------------------------------------------------------------


class Search(_Picker, _Printed):
    def test_bare_opens_a_field_and_sends_the_typed_line(self):
        run("search", self.app())
        rows = self.grid()
        self.row_with(rows, "Search conversations")
        press(self.sc, "rate limits", "enter")
        self.assertEqual(self.sent, ["/search rate limits"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_with_no_screen_it_says_the_usage(self):
        self.capture()
        run("search", self.app(screen=None))
        self.assertIn("usage: /search <text>", self.printed())

    def test_the_typed_search_still_lists_in_a_panel(self):
        self.use_db()
        self.conversation("about rate limits", [("user", "rate limits hit")])
        run("search", self.app(), "rate limits")
        self.assertFalse(self.sc.dialog.is_open)
        self.assertIn("about rate limits", "\n".join(self.sc._aside["lines"]))

    def test_it_fits(self):
        for cols in (80, 120):
            with self.subTest(cols=cols):
                self.fits(cols, 30, lambda: run("search", self.app()))
        self.fits(60, 14, lambda: run("search", self.app()))


# -- /img ---------------------------------------------------------------


class Image(_Picker, _Printed):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "shots").mkdir()
        (self.dir / "a.png").write_bytes(b"\x89PNG")
        (self.dir / "b.jpeg").write_bytes(b"x")
        (self.dir / "notes.txt").write_text("x")
        (self.dir / ".hidden.png").write_bytes(b"x")
        # A drawing as text: its type guesses as an image, and it goes
        # on the wire as one a model's endpoint refuses.
        (self.dir / "c.svg").write_text("<svg/>")

    def app(self, **kw):
        kw.setdefault("image_refusal", lambda: None)
        kw.setdefault("pending_images", [])
        return super().app(**kw)

    def test_bare_opens_a_path_field(self):
        run("img", self.app())
        rows = self.grid()
        self.row_with(rows, "Attach an image")
        self.row_with(rows, "Path to an image…")

    def test_it_completes_folders_and_images_only(self):
        run("img", self.app())
        press(self.sc, f"{self.dir}/")
        rows = self.grid()
        self.assertIn("folder", self.row_with(rows, f"{self.dir}/shots/"))
        self.assertIn("image", self.row_with(rows, f"{self.dir}/a.png"))
        self.row_with(rows, f"{self.dir}/b.jpeg")
        text = "\n".join(rows)
        self.assertNotIn("notes.txt", text)
        self.assertNotIn(".hidden", text)
        self.assertNotIn("c.svg", text)

    def test_tab_takes_a_completion_and_enter_sends_it(self):
        run("img", self.app())
        press(self.sc, f"{self.dir}/a")
        press(self.sc, "tab")
        self.assertEqual(self.sc.dialog.entry.text, f"{self.dir}/a.png")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [f"/img {self.dir}/a.png"])

    def test_a_second_path_completes_after_the_first(self):
        run("img", self.app())
        press(self.sc, f"{self.dir}/a.png {self.dir}/b")
        self.row_with(self.grid(), f"{self.dir}/a.png {self.dir}/b.jpeg")

    def test_a_folder_is_listed_once_while_its_names_are_typed(self):
        # A completion is asked on every key, and a big folder listed
        # on every key is a lag on the screen's own thread.
        many = self.dir / "many"
        many.mkdir()
        for i in range(30):
            (many / f"shot-{i:02}.png").write_bytes(b"x")
        listed = []
        real = os.listdir

        def listdir(p="."):
            listed.append(str(p))
            return real(p)

        run("img", self.app())
        with mock.patch.object(os, "listdir", listdir):
            press(self.sc, f"{many}/", "s", "h", "o", "t", "-", "1")
            rows = self.grid()
        self.row_with(rows, f"{many}/shot-10.png")
        self.assertEqual(listed.count(str(many)), 1)

    def test_a_home_path_keeps_its_tilde(self):
        from yvsai.commands.session import _image_paths

        with mock.patch.dict(os.environ, {"HOME": str(self.dir)}):
            got = dict(_image_paths("~/"))
        self.assertIn("~/a.png", got)
        self.assertIn("~/shots/", got)

    def test_a_model_that_cannot_see_says_so_and_opens_nothing(self):
        self.capture()
        run("img", self.app(image_refusal=lambda: "this model takes text"))
        self.assertFalse(self.sc.dialog.is_open)
        self.assertIn("this model takes text", self.printed())

    def test_with_no_screen_it_says_the_usage(self):
        self.capture()
        run("img", self.app(screen=None))
        self.assertIn("usage: /img", self.printed())

    def test_the_typed_path_still_attaches(self):
        self.capture()
        app = self.app(screen=None)
        run("img", app, str(self.dir / "a.png"))
        self.assertEqual(app.pending_images, [self.dir / "a.png"])

    def test_it_fits(self):
        for cols in (80, 120):
            with self.subTest(cols=cols):
                self.fits(cols, 30, lambda: run("img", self.app()))
        self.fits(60, 14, lambda: run("img", self.app()))


# -- /peers -------------------------------------------------------------


class Peers(_Picker, _Printed):
    COLS, ROWS = 100, 30

    def setUp(self):
        super().setUp()
        from yvsai.core import roster

        now = time.time()
        self.here = [
            roster.Row(
                name="alpha-polaris",
                pid=os.getpid(),
                started=now - 600,
                title="me",
                cwd="/w",
            ),
            roster.Row(
                name="bravo-vega",
                pid=4242,
                started=now - 1800,
                title="editing theme.py",
                goal=f"skins {ESCAPE}and; rm -rf ~",
                busy_since=now - 60,
                cwd="/w",
            ),
            roster.Row(
                name="code-sweep",
                pid=4343,
                kind="agent",
                parent="bravo-vega",
                started=now - 120,
                cwd="/w",
            ),
        ]
        for name, fn in (
            ("live", lambda cwd: self.here),
            ("is_mine", lambda row, me="": row.name == "alpha-polaris"),
            ("last_edit", lambda cwd, row: None),
        ):
            p = mock.patch.object(roster, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def open(self):
        run("peers", self.app())

    def test_bare_lists_the_terminals_here(self):
        self.open()
        rows = self.grid()
        self.assertIn("3 here", self.row_with(rows, "Terminals here"))
        me = self.row_with(rows, "alpha-polaris")
        self.assertIn("✓", me)
        self.assertIn("this terminal", me)
        i = next(n for n, r in enumerate(rows) if "bravo-vega" in r)
        self.assertIn("since", rows[i + 1])
        self.assertIn("working", rows[i + 1])
        self.assertIn("agent of bravo-vega", "\n".join(rows))

    def test_a_goal_from_outside_is_one_printable_line(self):
        self.open()
        row = self.row_with(self.grid(), "bravo-vega")
        self.assertNotIn("\x1b", row)

    def test_enter_opens_its_page_and_sends_nothing(self):
        self.open()
        self.sc.dialog._land_on("bravo-vega")
        press(self.sc, "enter")
        rows = self.grid()
        top = self.row_with(rows, "Terminals here › bravo-vega")
        # Since and the goal are facts on the page; the top rule does
        # not say them a second time.
        self.assertNotIn("since", top)
        self.assertIn("4242", self.row_with(rows, "Process"))
        self.assertIn("skins", self.row_with(rows, "Goal"))
        self.assertIn("editing theme.py", self.row_with(rows, "Title"))
        self.row_with(rows, "peer_message")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.depth(), 1)
        press(self.sc, "enter", "escape", "escape")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.sc.dialog.is_open)

    def test_alone_is_a_receipt(self):
        from yvsai.core import roster

        self.capture()
        with mock.patch.object(roster, "live", lambda cwd: self.here[:1]):
            self.open()
        self.assertFalse(self.sc.dialog.is_open)
        self.assertIn("nobody else", self.printed())

    def test_with_no_screen_it_prints_the_others(self):
        self.capture()
        run("peers", self.app(screen=None))
        out = self.printed()
        self.assertIn("bravo-vega", out)
        self.assertIn("2 other(s)", out)

    def test_from_the_phone_it_opens_no_dialog(self):
        self.capture()
        run("peers", self.app(_no_dialog=True, screen=None))
        self.assertIn("bravo-vega", self.printed())
        run("peers", self.app(_no_dialog=True))
        self.assertFalse(self.sc.dialog.is_open)

    def test_it_fits(self):
        for cols in (80, 120):
            with self.subTest(cols=cols):
                self.fits(cols, 30, self.open)
        self.fits(60, 14, self.open)


# -- one press, and the dialog marks ------------------------------------


class WhatOpensADialog(unittest.TestCase):
    def test_the_conversation_commands_open_one(self):
        for name in (
            "resume",
            "sessions",
            "qq",
            "search",
            "save",
            "img",
            "peers",
        ):
            with self.subTest(name=name):
                self.assertTrue(commands.get(name).dialog)
                self.assertTrue(commands.opens_dialog(f"/{name}"))

    def test_and_their_words_open_none(self):
        for line in (
            "/resume #7",
            "/qq why",
            "/search x",
            "/save x",
            "/img a.png",
            "/sessions clean --days 7",
        ):
            with self.subTest(line=line):
                self.assertFalse(commands.opens_dialog(line))

    def test_these_stay_one_press(self):
        for name in (
            "new",
            "context",
            "scratch",
        ):
            with self.subTest(name=name):
                self.assertFalse(commands.get(name).dialog)


if __name__ == "__main__":
    unittest.main()
