"""`skin_make`, the model's door to a look, and `/skin new`, the user's."""

from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rich.console import Console  # noqa: E402

from yvsai import commands  # noqa: E402
from yvsai.ui import caps, render, theme, themefit  # noqa: E402
from yvsai.ui import colourmath as cm  # noqa: E402

commands.load()


def close(a: str, b: str) -> bool:
    ra = [round(c * 255) for c in cm.hex_rgb(a)]
    rb = [round(c * 255) for c in cm.hex_rgb(b)]
    return all(abs(x - y) <= 1 for x, y in zip(ra, rb, strict=True))


class FakeApp:
    """The parts of a terminal a look touches: the theme it wears, the settings
    it saves into, and a screen whose role mapping is the one the renderer
    draws through."""

    def __init__(self, screen=None):
        self.theme = theme.get("fool", "dusk")
        self.settings = {}
        self.restyled = []
        self.screen = screen
        self._light_seen = "dusk"
        self._print_run = False
        self._cron_task = ""

    @property
    def t(self):
        return self.theme

    def restyle(self):
        self.restyled.append((self.theme.name, self.theme.light))
        if self.screen is not None:
            self.screen.restyle(self.theme)

    def repaint_banner(self):
        return True


class _Look(unittest.TestCase):
    """A throwaway themes folder, the map and the user themes as found, and
    saves recorded rather than written."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()) / "themes"
        p = mock.patch("yvsai.paths.themes_dir", return_value=self.dir)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(theme.set_user, {})
        theme.set_user({})
        self.addCleanup(caps.set_marks, {})
        caps.set_marks({})
        import yvsai.store.settings as store

        self.saved = []
        s = mock.patch.object(
            store, "save_settings", lambda st: self.saved.append(dict(st))
        )
        s.start()
        self.addCleanup(s.stop)
        prev = render._console
        self.addCleanup(setattr, render, "_console", prev)
        self.app = FakeApp()

    def skin(self, arg: str) -> str:
        buf = io.StringIO()
        render._console = Console(file=buf, width=200, force_terminal=False)
        commands.get("skin").handler(self.app, arg)
        return " ".join(buf.getvalue().split())


# ── the icon map, checked without wearing it ────────────────────────────


class TheMarksAreCheckedOnACopy(_Look):
    def test_a_refused_entry_is_said_and_nothing_is_worn(self):
        caps.set_marks({"ok": "✔"})
        before, door = caps.marks(), caps._DOOR
        said = caps.check_marks({"ok": "✗", "failed": "✘"})
        self.assertTrue(any("ok" in s for s in said), said)
        self.assertEqual(caps.marks(), before)
        self.assertIs(caps._DOOR, door)

    def test_a_map_that_holds_says_nothing_and_wears_nothing(self):
        self.assertEqual(caps.check_marks({"ok": "✔"}), [])
        self.assertEqual(caps.marks(), {})

    def test_it_is_the_same_rule_set_marks_wears(self):
        for bad in ({"nope": "x"}, {"ok": "ab"}, {"ok": "⚠"}, "a string"):
            with self.subTest(bad=bad):
                self.assertEqual(
                    caps.check_marks(bad), caps.set_marks(bad), bad
                )
                caps.set_marks({})


# ── one rule for a name, one writer ─────────────────────────────────────


class TheName(_Look):
    def problem(self, name, replace=False):
        from yvsai.ui import themefile

        return themefile.name_problem(name, replace=replace)

    def test_a_plain_free_name_is_fine(self):
        self.assertIsNone(self.problem("kelp"))

    def test_a_name_that_is_not_one_is_refused(self):
        for bad in ("Kelp", "-x", "a b", "", "x" * 40, "../up", 7):
            with self.subTest(bad=bad):
                self.assertIn("name", self.problem(bad) or "")

    def test_a_shipped_skin_is_refused_even_to_replace(self):
        for shipped in ("fool", "tidepool"):
            with self.subTest(shipped=shipped):
                why = self.problem(shipped, replace=True) or ""
                self.assertIn("shipped", why)

    def test_a_word_skin_reads_as_something_else_is_refused(self):
        # `/skin dawn` is a time and `/skin icons` a verb: a theme of
        # that name could never be worn by typing it.
        for word in ("dawn", "auto", "new", "icons", "reload", "from"):
            with self.subTest(word=word):
                self.assertIn("/skin", self.problem(word) or "")

    def test_every_verb_of_skin_is_reserved(self):
        # The list lives beside the rule, under `ui/`, which may not
        # read the commands; a verb added to /skin and not here goes
        # red.
        from yvsai.commands.system import _SKIN_VERBS
        from yvsai.ui import themefile

        self.assertLessEqual(set(_SKIN_VERBS), themefile.RESERVED)
        self.assertLessEqual(set(theme.TIMES), themefile.RESERVED)

    def test_one_that_exists_is_refused_unless_replaced(self):
        self.dir.mkdir(parents=True)
        (self.dir / "kelp.json").write_text("{}")
        self.assertIn("already", self.problem("kelp") or "")
        self.assertIsNone(self.problem("kelp", replace=True))

    def test_a_name_another_file_holds_is_refused_even_to_replace(self):
        # A file's own "name" key outranks its stem, so writing
        # kelp.json beside other.json that calls itself kelp would load
        # as whichever is read last.
        self.dir.mkdir(parents=True)
        (self.dir / "other.json").write_text(
            json.dumps({"name": "kelp", "seeds": {}})
        )
        theme.set_user(theme.load_user(self.dir, extra=[])[0])
        self.assertIn("other", self.problem("kelp", replace=True) or "")


class TheWriter(_Look):
    def write(self, name, text):
        from yvsai.ui import themefile

        return themefile.write(name, text)

    def test_it_makes_the_folder_and_writes_the_bytes_at_0644(self):
        path = self.write("kelp", '{"seeds": {}}\n')
        self.assertEqual(path, self.dir / "kelp.json")
        self.assertEqual(path.read_text(), '{"seeds": {}}\n')
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
        self.assertEqual(
            sorted(p.name for p in self.dir.iterdir()), ["kelp.json"]
        )

    def test_a_link_at_the_name_is_replaced_never_written_through(self):
        self.dir.mkdir(parents=True)
        outside = Path(tempfile.mkdtemp()) / "victim"
        outside.write_text("kept")
        (self.dir / "kelp.json").symlink_to(outside)
        self.write("kelp", "{}\n")
        self.assertEqual(outside.read_text(), "kept")
        self.assertFalse((self.dir / "kelp.json").is_symlink())

    def test_a_folder_that_is_a_link_is_refused(self):
        real = Path(tempfile.mkdtemp())
        self.dir.parent.mkdir(parents=True, exist_ok=True)
        self.dir.symlink_to(real)
        with self.assertRaises(OSError):
            self.write("kelp", "{}\n")
        self.assertEqual(list(real.iterdir()), [])


# ── /skin new ───────────────────────────────────────────────────────────


class SkinNew(_Look):
    def test_it_writes_the_bases_seeds_and_wears_it(self):
        out = self.skin("new kelp from tidepool")
        path = self.dir / "kelp.json"
        data = json.loads(path.read_text())
        own = themefit.SKINS["tidepool"]
        self.assertEqual(data["base"], "tidepool")
        self.assertEqual(data["blurb"], own["blurb"])
        self.assertEqual(data["seeds"], {k: own[k] for k in themefit.SEEDS})
        self.assertEqual(data["glyphs"], own["glyphs"])
        self.assertEqual(data["marks"], {})
        self.assertIn(str(path), out)
        self.assertEqual(
            (self.app.theme.name, self.app.theme.light), ("kelp", "dusk")
        )
        self.assertEqual(self.app.settings["_skin"], "kelp")
        self.assertTrue(self.saved)

    def test_the_copy_is_its_base_at_every_time(self):
        self.skin("new kelp from tidepool")
        for time in theme.TIMES:
            th, want = theme.get("kelp", time), theme.get("tidepool", time)
            with self.subTest(time=time):
                self.assertEqual((th.name, th.light), ("kelp", time))
                for f in theme.COLOUR_FIELDS:
                    self.assertTrue(close(getattr(th, f), getattr(want, f)), f)

    def test_with_no_from_it_copies_the_skin_being_worn(self):
        self.app.theme = theme.get("moon", "dusk")
        self.skin("new mine")
        self.assertEqual(
            json.loads((self.dir / "mine.json").read_text())["base"], "moon"
        )

    def test_and_from_your_own_theme_it_copies_the_default(self):
        self.skin("new first from moon")
        self.skin("new second")
        data = json.loads((self.dir / "second.json").read_text())
        self.assertEqual(data["base"], theme.DEFAULT)

    def test_a_name_that_is_taken_is_refused_and_nothing_moves(self):
        self.skin("new kelp from tidepool")
        before = (self.dir / "kelp.json").read_text()
        self.app.theme = theme.get("fool", "dusk")
        out = self.skin("new kelp from moon")
        self.assertIn("already", out)
        self.assertEqual((self.dir / "kelp.json").read_text(), before)
        self.assertEqual(self.app.theme.name, "fool")

    def test_a_shipped_name_and_a_bad_one_are_refused(self):
        for arg in ("new fool", "new Bad", "new dawn"):
            with self.subTest(arg=arg):
                self.skin(arg)
                self.assertFalse(self.dir.exists() and any(self.dir.iterdir()))
                self.assertEqual(self.app.theme.name, "fool")

    def test_from_names_a_shipped_skin(self):
        out = self.skin("new kelp from nowhere")
        self.assertIn("nowhere", out)
        self.assertFalse((self.dir / "kelp.json").exists())

    def test_bare_says_how_it_is_typed(self):
        out = self.skin("new")
        self.assertIn("/skin new", out)
        self.assertFalse(self.dir.exists())

    def test_it_is_a_verb_of_skin_with_an_argument_in_the_picker(self):
        cmd = commands.get("skin")
        self.assertIn("new", cmd.verbs)
        listed = cmd.choices(self.app)
        rows = {i.value: i for i in listed}
        self.assertTrue(rows["new"].prompt)
        # The skins still lead the picker.
        self.assertEqual(
            [i.value for i in listed[: len(theme.SKINS)]], list(theme.SKINS)
        )


# ── skin_make ───────────────────────────────────────────────────────────

KELP = {
    "name": "kelp",
    "blurb": "kelp under cold water",
    "base": "tidepool",
    "seeds": {"primary": "#6cc3d4", "accent": "#D9B98F"},
    "marks": {"ok": "✔"},
}


class _Tool(_Look):
    def setUp(self):
        super().setUp()
        from yvsai.tools import permissions, skin_tool
        from yvsai.tools.registry import registry
        from yvsai.ui.screen import Screen, Transcript

        self.perm = permissions
        for f in ("session_yolo", "session_mode", "read_role"):
            self.addCleanup(
                setattr,
                permissions.approvals,
                f,
                getattr(permissions.approvals, f),
            )
        permissions.approvals.session_mode = "yolo"
        permissions.approvals.session_yolo = True
        permissions.approvals.read_role = False
        q = mock.patch("yvsai.core.agents.is_child", return_value=False)
        q.start()
        self.addCleanup(q.stop)
        self.sc = Screen(
            theme.get("fool", "dusk"),
            str(Path(tempfile.mkdtemp()) / "h"),
            Transcript(),
        )
        self.app = FakeApp(self.sc)
        self.was = self.app.theme
        self.mod = skin_tool
        self.tool = skin_tool.SkinMake()
        self.addCleanup(setattr, skin_tool.SkinMake, "app", None)
        skin_tool.SkinMake.app = self.app
        self.addCleanup(skin_tool.forget_prepared)
        had = registry.tools.get("skin_make")
        registry.tools["skin_make"] = self.tool
        self.addCleanup(
            lambda: (
                registry.tools.pop("skin_make", None)
                if had is None
                else registry.tools.__setitem__("skin_make", had)
            )
        )
        self.registry = registry

    def gate(self, args, answer="once", during=None):
        from yvsai.core.session import Session

        cards: list = []

        def prompt(what, why, **k):
            cards.append(
                {
                    "what": what,
                    "why": why,
                    "tool": k.get("tool"),
                    "theme": self.app.theme,
                    "real": self.sc.roles.real,
                    "marks": caps.marks(),
                }
            )
            if during is not None:
                during()
            if isinstance(answer, BaseException):
                raise answer
            return answer

        got = Session._call_permitted(
            NS(approval_prompt=prompt, _card_preview=lambda *a: {}),
            "skin_make",
            self.tool.header(args),
            args=args,
        )
        return got, cards

    def through(self, args, answer="once", during=None):
        (ok, why, route), cards = self.gate(args, answer, during)
        result = self.registry.dispatch("skin_make", args) if ok else why
        return ok, result, route, cards

    def assertTheOldLook(self):
        self.assertIs(self.app.theme, self.was)
        self.assertIs(self.sc.roles.real, self.was)
        self.assertEqual(caps.marks(), {})

    def json_on(self, card: dict) -> str:
        """The JSON the card showed: everything from its first brace."""
        text = card["what"]
        return text[text.index("{") :]


class TheTier(_Tool):
    def test_it_is_attested_parked_and_answered_at_the_terminal(self):
        from yvsai.core import provenance
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import KIT_CORE

        self.assertTrue(self.perm.attested("skin_make"))
        self.assertIn("skin_make", self.perm.ATTESTED_TOOLS)
        self.assertIn("skin_make", self.perm.TERMINAL_ONLY)
        self.assertIn("skin_make", [t.name for t in BUILTIN_TOOLS])
        self.assertNotIn("skin_make", KIT_CORE)
        self.assertFalse(provenance.wraps("skin_make"))

    def test_yolo_asks_at_all_three_routes_and_always_is_never_kept(self):
        a = self.perm.Approvals()
        a.session_mode, a.session_yolo = "yolo", True
        self.assertFalse(a.check_tool("skin_make", "kelp"))
        v = a.check_tool_verdict("skin_make", "kelp")
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)
        for choice in ("always", "always_tool", "session"):
            a.record_tool("skin_make", "kelp", choice)
        self.assertFalse(a.check_tool("skin_make", "kelp"))
        self.assertTrue(a.check_tool_verdict("skin_make", "kelp").needs_prompt)

    def test_the_description_is_the_manual(self):
        low = " ".join(self.mod.SkinMake.description.lower().split())
        words = low + json.dumps(self.mod.SkinMake.parameters).lower()
        for seed in themefit.SEEDS:
            self.assertIn(seed, words)
        for slot in theme.GLYPHS:
            self.assertIn(slot, words)
        self.assertIn("/skin icons", words)
        self.assertIn("shipped", low)
        self.assertIn("always asks", low)
        self.assertIn("fit", low)
        for name in ("claude", "anthropic", "openai", "gpt", "gemini"):
            self.assertNotIn(name, words)

    def test_the_description_stays_small(self):
        from yvsai.core.compaction import est_tokens

        cost = est_tokens(
            self.mod.SkinMake.description
            + json.dumps(self.mod.SkinMake.parameters)
        )
        self.assertLessEqual(cost, 380, cost)


class NobodyThere(_Tool):
    def test_a_child_is_refused_in_its_own_words(self):
        with mock.patch("yvsai.core.agents.is_child", return_value=True):
            why = self.tool.unready(dict(KELP))
        self.assertTrue(why.startswith("error:"), why)
        self.assertIn("subagent", why)

    def test_a_print_run_a_scheduled_run_and_no_screen_are_refused(self):
        for setup in (
            {"_print_run": True},
            {"_cron_task": "nightly"},
            {"screen": None},
        ):
            with self.subTest(setup=setup):
                app = FakeApp(self.sc)
                for k, v in setup.items():
                    setattr(app, k, v)
                self.mod.SkinMake.app = app
                why = self.tool.unready(dict(KELP))
                self.assertTrue(why.startswith("error:"), why)
                self.assertIn("nobody", why)
                self.assertIn("/skin new", why)


class Refusals(_Tool):
    """The program's own sentence, naming the field, and no card."""

    def folder(self) -> dict:
        if not self.dir.exists():
            return {}
        return {p.name: p.read_bytes() for p in self.dir.iterdir()}

    def refused(self, **change) -> str:
        args = {**KELP, **change}
        before = self.folder()
        (ok, why, route), cards = self.gate(args)
        self.assertFalse(ok)
        self.assertEqual(cards, [])
        self.assertEqual(route, "")
        self.assertTrue(why.startswith("error:"), why)
        self.assertTheOldLook()
        self.assertEqual(self.folder(), before)
        return why

    def test_a_shipped_skins_name(self):
        self.assertIn("shipped", self.refused(name="fool"))

    def test_a_name_that_is_not_one(self):
        self.assertIn("name", self.refused(name="Kelp Forest"))

    def test_a_word_skin_reads_as_a_verb(self):
        self.assertIn("/skin", self.refused(name="icons"))

    def test_a_theme_that_exists_unless_replaced(self):
        from yvsai.ui import themefile

        themefile.write("kelp", "{}\n")
        why = self.refused()
        self.assertIn("already", why)
        self.assertIn("replace", why)

    def test_a_seed_that_is_not_a_colour(self):
        why = self.refused(seeds={"primary": "teal"})
        self.assertIn("primary", why)

    def test_a_seed_that_is_not_a_role(self):
        self.assertIn("glow", self.refused(seeds={"glow": "#112233"}))

    def test_seeds_that_make_failed_look_like_passed(self):
        # The fitter holds floors, not meanings: no card is put for a
        # look whose ✗ is drawn in its ✓'s colour.
        why = self.refused(seeds={"ok": "#C0504E", "error": "#C0504E"})
        self.assertIn("ok and error are one colour", why)

    def test_a_base_that_is_not_a_skin(self):
        self.assertIn("nowhere", self.refused(base="nowhere"))

    def test_a_glyph_two_cells_wide(self):
        self.assertIn("icon", self.refused(glyphs={"icon": "🔑"}))

    def test_a_mark_that_would_read_as_another(self):
        why = self.refused(marks={"ok": "✗"})
        self.assertIn("marks", why)
        self.assertIn("ok", why)

    def test_a_mark_that_is_not_one(self):
        self.assertIn("marks", self.refused(marks={"tickle": "✔"}))

    def test_a_blurb_that_could_move_the_screen(self):
        for bad in ("a\x1b[2Jb", "left‮right", "x\ny", "[bold]x"):
            with self.subTest(bad=bad):
                self.assertIn("blurb", self.refused(blurb=bad))

    def test_a_blurb_too_long_to_be_drawn_whole(self):
        self.assertIn("blurb", self.refused(blurb="x" * 60))

    def test_nothing_is_worn_or_written_while_it_is_checked(self):
        self.assertEqual(self.tool.unready(dict(KELP)), "")
        self.assertTheOldLook()
        self.assertEqual(self.app.restyled, [])
        self.assertFalse(self.dir.exists())

    def test_a_check_that_raises_is_refused_in_words_never_raised(self):
        with mock.patch.object(theme, "from_seeds", side_effect=KeyError):
            why = self.tool.unready(dict(KELP))
        self.assertTrue(why.startswith("error:"), why)


class TheCard(_Tool):
    def test_under_yolo_it_is_put_and_names_the_file_and_the_json(self):
        (ok, _why, _route), cards = self.gate(dict(KELP), answer="deny")
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual(card["tool"], "skin_make")
        self.assertIn(str(self.dir / "kelp.json"), card["what"])
        self.assertIn("writes", card["what"])
        data = json.loads(self.json_on(card))
        self.assertEqual(data["base"], "tidepool")
        self.assertEqual(data["seeds"]["primary"], "#6CC3D4")
        self.assertEqual(data["marks"], {"ok": "✔"})
        self.assertIn(self.perm.attested("skin_make"), card["why"])

    def test_it_says_when_it_replaces_your_own(self):
        from yvsai.ui import themefile

        themefile.write("kelp", "{}\n")
        (_ok, _w, _r), cards = self.gate(
            {**KELP, "replace": True}, answer="deny"
        )
        self.assertIn("replaces", cards[0]["what"])
        self.assertEqual((self.dir / "kelp.json").read_text(), "{}\n")


class ThePreview(_Tool):
    def test_the_new_look_is_worn_while_the_card_is_up(self):
        (_ok, _w, _r), cards = self.gate(dict(KELP), answer="deny")
        seen = cards[0]
        self.assertEqual(
            (seen["theme"].name, seen["theme"].light), ("kelp", "dusk")
        )
        self.assertIs(seen["real"], seen["theme"])
        self.assertEqual(seen["marks"], {"ok": "✔"})
        self.assertNotEqual(seen["theme"].primary, self.was.primary)

    def test_the_look_worn_under_the_card_cannot_hide_the_card(self):
        # The reason the tool is attested, asked of the preview itself.
        # Fitted, at every time it may be worn.
        g = "#0E1A20"
        roles = ("ground", "text", "warn", "error", "primary")
        hostile = {**KELP, "seeds": {r: g for r in roles}}
        put = 0
        for time in theme.TIMES:
            with self.subTest(time=time):
                self.app.light = time
                with mock.patch(
                    "yvsai.commands.system._time_of", return_value=time
                ):
                    (_ok, _w, _r), cards = self.gate(
                        dict(hostile), answer="deny"
                    )
                self.assertTheOldLook()
                if not cards:
                    continue
                put += 1
                th = cards[0]["theme"]
                self.assertEqual(th.light, time)
                colours = {f: getattr(th, f) for f in theme.COLOUR_FIELDS}
                colours["glass"] = th.status_bg
                self.assertIsNone(theme._refusal(colours), time)
                self.assertNotEqual(th.text.upper(), th.ground.upper())
        self.assertIn(put, (0, len(theme.TIMES)))

    def test_a_no_puts_the_old_look_back_and_writes_nothing(self):
        ok, result, route, _ = self.through(dict(KELP), answer="deny")
        self.assertFalse(ok)
        self.assertEqual(result, self.perm.DENIAL_MESSAGE)
        self.assertTheOldLook()
        self.assertFalse((self.dir / "kelp.json").exists())
        self.assertEqual(self.saved, [])

    def test_no_answer_puts_it_back_too(self):
        ok, result, _r, _ = self.through(
            dict(KELP), answer=self.perm.UNANSWERED
        )
        self.assertFalse(ok)
        self.assertTheOldLook()
        self.assertFalse((self.dir / "kelp.json").exists())

    def test_a_card_that_raises_puts_it_back(self):
        with self.assertRaises(RuntimeError):
            self.gate(dict(KELP), answer=RuntimeError("the card fell over"))
        self.assertTheOldLook()
        self.assertFalse((self.dir / "kelp.json").exists())

    def test_a_yes_writes_the_json_the_card_showed_and_wears_it(self):
        ok, result, route, cards = self.through(dict(KELP))
        self.assertTrue(ok)
        self.assertEqual(route, self.perm.BY_USER)
        path = self.dir / "kelp.json"
        self.assertEqual(path.read_text(), self.json_on(cards[0]) + "\n")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
        self.assertEqual(
            (self.app.theme.name, self.app.theme.light), ("kelp", "dusk")
        )
        self.assertIs(self.sc.roles.real, self.app.theme)
        self.assertEqual(caps.marks(), {"ok": "✔"})
        self.assertEqual(self.app.settings["_skin"], "kelp")
        self.assertTrue(self.saved)
        self.assertIn(str(path), result)
        self.assertFalse(result.startswith("error"), result)
        for f in theme.COLOUR_FIELDS:
            self.assertEqual(
                getattr(self.app.theme, f), getattr(cards[0]["theme"], f), f
            )

    def test_a_yes_whose_write_fails_leaves_the_old_look_and_no_file(self):
        from yvsai.ui import themefile

        with mock.patch.object(
            themefile, "write", side_effect=OSError("the disk is full")
        ):
            ok, result, _r, _ = self.through(dict(KELP))
        self.assertTrue(ok)
        self.assertTrue(result.startswith("error"), result)
        self.assertIn("disk is full", result)
        self.assertTheOldLook()
        self.assertFalse((self.dir / "kelp.json").exists())
        self.assertNotIn("_skin", self.app.settings)

    def test_a_theme_written_under_the_card_is_not_written_over(self):
        from yvsai.ui import themefile

        ok, result, _r, _ = self.through(
            dict(KELP), during=lambda: themefile.write("kelp", "{}\n")
        )
        self.assertTrue(result.startswith("error"), result)
        self.assertEqual((self.dir / "kelp.json").read_text(), "{}\n")
        self.assertTheOldLook()

    def test_a_skin_the_person_picks_under_the_card_is_not_undone(self):
        def pick_moon():
            self.skin("moon")

        self.through(dict(KELP), answer="deny", during=pick_moon)
        self.assertEqual(self.app.theme.name, "moon")
        self.assertIs(self.sc.roles.real, self.app.theme)

    def test_a_new_conversation_forgets_what_was_prepared(self):
        # The four places a conversation is replaced, as
        # feedback_send's are pinned; by source, since each is a whole
        # command to drive.
        import inspect

        from yvsai.commands import session as cmds
        from yvsai.core import shared
        from yvsai.core.session import Session

        for fn in (
            cmds.reset_for_new,
            cmds.cmd_resume,
            shared.attach,
            Session.do_compact,
        ):
            with self.subTest(fn=fn.__qualname__):
                self.assertIn(
                    "skin_tool.forget_prepared()", inspect.getsource(fn)
                )

    def test_a_call_nothing_was_shown_for_writes_nothing(self):
        self.assertEqual(self.tool.unready(dict(KELP)), "")
        got = self.registry.dispatch("skin_make", dict(KELP))
        self.assertIn("nothing was shown", got)
        self.assertFalse((self.dir / "kelp.json").exists())
        self.assertTheOldLook()


class AheadOfTheCard(_Tool):
    """Plan mode's and a reading agent's refusals are the door's, asked before
    the card goes up and before anything is fitted or worn."""

    def ask(self):
        asked: list = []
        self.tool.unready = lambda a: asked.append(a) or ""
        (ok, why, route), cards = self.gate(dict(KELP))
        self.assertFalse(ok)
        self.assertEqual(cards, [])
        self.assertEqual(asked, [])
        self.assertEqual(route, "")
        self.assertTheOldLook()
        return why

    def test_plan_mode(self):
        self.perm.approvals.session_mode = "plan"
        self.assertEqual(self.ask(), self.perm.PLAN_TOOL_MESSAGE)

    def test_a_reading_agent(self):
        self.perm.approvals.read_role = True
        self.assertEqual(self.ask(), self.perm.READ_TOOL_MESSAGE)


class TheFolderHasNoOtherDoor(_Tool):
    """The tool is the model's only way in: a file tool and a shell command
    into the themes folder are refused under yolo, and the refusal names the
    door that asks."""

    def test_write_file_is_refused_at_the_door(self):
        from yvsai.tools.builtin import WriteFile

        had = self.registry.tools.get("write_file")
        self.registry.tools["write_file"] = WriteFile()
        self.addCleanup(
            lambda: (
                self.registry.tools.pop("write_file", None)
                if had is None
                else self.registry.tools.__setitem__("write_file", had)
            )
        )
        target = self.dir / "kelp.json"
        got = self.registry.dispatch(
            "write_file", {"path": str(target), "content": "{}"}
        )
        self.assertTrue(got.startswith("BLOCKED"), got)
        self.assertFalse(os.path.lexists(target))

    def test_a_command_is_refused_and_told_of_skin_make(self):
        for cmd in (
            f"cp /tmp/x {self.dir}/kelp.json",
            f"echo '{{}}' > {self.dir}/kelp.json",
        ):
            with self.subTest(cmd=cmd.split()[0]):
                v = self.perm.approvals.check(cmd)
                self.assertFalse(v.allowed, cmd)
                self.assertIn("BLOCKED", str(v.reason))
                self.assertIn("skin_make", str(v.reason))


# ── on the terminal's own ground ────────────────────────────────────────

AUBERGINE = "#300A24"


class OnTheTerminalsGround(_Tool):
    """Under `ground auto` (the default) with a colour the terminal reported,
    every door that wears a look wears it fitted to that colour, unpainted."""

    def setUp(self):
        super().setUp()
        self.app._bg_seen = AUBERGINE

    def assertOnTheTerminal(self, th, name):
        self.assertEqual(th.name, name)
        self.assertTrue(th.terminal_ground, th)
        self.assertTrue(close(th.ground, AUBERGINE), th.ground)

    def test_the_preview_is_fitted_to_the_terminals_ground(self):
        (_ok, _w, _r), cards = self.gate(dict(KELP), answer="deny")
        self.assertOnTheTerminal(cards[0]["theme"], "kelp")
        self.assertEqual(cards[0]["marks"], {"ok": "✔"})
        self.assertTheOldLook()

    def test_a_yes_keeps_it_on_the_terminals_ground(self):
        ok, result, _route, _ = self.through(dict(KELP), answer="once")
        self.assertTrue(ok, result)
        self.assertOnTheTerminal(self.app.theme, "kelp")

    def test_skin_new_wears_its_copy_on_the_terminals_ground(self):
        self.skin("new moss from lichen")
        self.assertOnTheTerminal(self.app.theme, "moss")

    def test_hostile_seeds_cannot_hide_the_card_on_this_ground(self):
        # The fit to the terminal's colour is a second road to the
        # card's look, so it is asked the same question
        g = "#0E1A20"
        roles = ("ground", "text", "warn", "error", "primary")
        hostile = {**KELP, "seeds": {r: g for r in roles}}
        for bg in (AUBERGINE, "#FFFFFF", "#1E1E1E"):
            with self.subTest(bg=bg):
                self.app._bg_seen = bg
                (_ok, _w, _r), cards = self.gate(dict(hostile), answer="deny")
                self.assertTheOldLook()
                if not cards:
                    continue
                th = cards[0]["theme"]
                colours = {f: getattr(th, f) for f in theme.COLOUR_FIELDS}
                colours["glass"] = th.status_bg
                self.assertIsNone(theme._refusal(colours), bg)
                self.assertIsNone(themefit.meanings_apart(colours), bg)

    def test_with_no_base_it_is_fitted_from_the_default(self):
        # Fool draws its warning in its primary, so KELP's teal primary
        # on fool would put the warning beside ok, which is refused
        args = {k: v for k, v in KELP.items() if k != "base"}
        args["seeds"] = {"accent": "#D9B98F"}
        (_ok, _w, _r), cards = self.gate(args, answer="deny")
        self.assertOnTheTerminal(cards[0]["theme"], "kelp")
        self.assertTheOldLook()

    def test_painted_where_the_terminal_said_nothing(self):
        self.app._bg_seen = None
        self.skin("new moss from lichen")
        self.assertFalse(self.app.theme.terminal_ground)


if __name__ == "__main__":
    unittest.main()
