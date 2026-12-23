"""`ground auto`: the skin worn on the terminal's own background."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from yvsai import paths
from yvsai.ui import termfit, theme, themefit

from . import sandbox_home


class _Home(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.home.mkdir()
        sandbox_home(self, self.home)
        self.addCleanup(theme.set_user, {})


class OnTheTerminal(_Home):
    def test_a_shipped_skin_fitted_to_the_reported_colour(self):
        th, why = theme.on_terminal("fool", "#300A24")
        self.assertIsNone(why)
        self.assertTrue(th.terminal_ground)
        self.assertEqual(th.ground, "#300A24")
        self.assertEqual((th.name, th.light), ("fool", "night"))
        self.assertEqual(th.icon, theme.get("fool").icon)

    def test_at_the_colours_time(self):
        th, _ = theme.on_terminal("ledger", "#FDF6E3")
        self.assertEqual(th.light, "day")
        self.assertEqual(th.ground, "#FDF6E3")

    def test_a_grey_holds_nothing_and_says_why(self):
        th, why = theme.on_terminal("fool", "#808080")
        self.assertIsNone(th)
        self.assertIn("text", why)

    def test_a_shipped_theme_is_never_marked(self):
        for t in theme.all_themes():
            self.assertFalse(t.terminal_ground)

    def test_a_seed_file_is_fitted_on_the_terminal_too(self):
        folder = self.home / "themes"
        folder.mkdir()
        (folder / "slate.json").write_text(
            json.dumps({"base": "moon", "seeds": {"accent": "#7FB2FF"}})
        )
        mine, problems = theme.load_user(folder)
        self.assertEqual(problems, [])
        theme.set_user(mine)
        th, why = theme.on_terminal("slate", "#000000")
        self.assertIsNone(why)
        self.assertTrue(th.terminal_ground)
        self.assertEqual(th.ground, "#000000")
        self.assertEqual(th.name, "slate")
        # Its own accent's hue, not moon's.
        mine_h = themefit.cm.to_oklch(th.accent)[2]
        want_h = themefit.cm.to_oklch("#7FB2FF")[2]
        self.assertLess(abs(mine_h - want_h), 0.15)

    def test_a_theme_of_one_time_has_no_recipe_and_is_painted(self):
        folder = self.home / "themes"
        folder.mkdir()
        (folder / "plain.json").write_text(
            json.dumps({"base": "fool", "colors": {"accent": "#C080FF"}})
        )
        mine, _ = theme.load_user(folder)
        theme.set_user(mine)
        th, why = theme.on_terminal("plain", "#300A24")
        self.assertIsNone(th)
        self.assertIn("one time", why)

    def test_an_unknown_name_is_not_fitted(self):
        th, why = theme.on_terminal("nosuch", "#300A24")
        self.assertIsNone(th)


class TheCache(_Home):
    def test_it_lives_in_the_home(self):
        self.assertEqual(paths.theme_fit_file().parent, paths.cache_dir())
        self.assertTrue(str(paths.theme_fit_file()).startswith(str(self.home)))

    def test_a_second_fit_reads_the_file(self):
        first, _ = termfit.fit("fool", "#300A24")
        self.assertTrue(paths.theme_fit_file().exists())
        with mock.patch.object(
            themefit, "palette", side_effect=AssertionError("refitted")
        ):
            again, why = termfit.fit("fool", "#300A24")
        self.assertIsNone(why)
        self.assertEqual(again, first)

    def test_a_refusal_is_kept_too(self):
        termfit.fit("fool", "#808080")
        with mock.patch.object(
            themefit, "palette", side_effect=AssertionError("refitted")
        ):
            roles, why = termfit.fit("fool", "#808080")
        self.assertIsNone(roles)
        self.assertTrue(why)

    def test_an_entry_that_does_not_hold_is_not_believed(self):
        termfit.fit("fool", "#300A24")
        f = paths.theme_fit_file()
        data = json.loads(f.read_text())
        ((key, entry),) = data["entries"].items()
        entry["roles"]["text"] = entry["roles"]["ground"]
        f.write_text(json.dumps(data))
        roles, why = termfit.fit("fool", "#300A24")
        self.assertIsNone(why)
        self.assertIsNone(themefit.shortfall(roles, "night"))
        self.assertNotEqual(roles["text"], roles["ground"])
        # And rewritten, so the next start reads the fit.
        again = json.loads(f.read_text())["entries"][key]["roles"]
        self.assertEqual(again["text"], roles["text"])

    def test_a_colour_that_is_not_a_colour_is_not_believed(self):
        termfit.fit("fool", "#300A24")
        f = paths.theme_fit_file()
        data = json.loads(f.read_text())
        ((_, entry),) = data["entries"].items()
        entry["roles"]["accent"] = "red; bold"
        f.write_text(json.dumps(data))
        roles, _ = termfit.fit("fool", "#300A24")
        self.assertRegex(roles["accent"], r"^#[0-9A-Fa-f]{6}$")

    def test_another_grounds_fit_in_the_entry_is_not_believed(self):
        # Black's fit holds every floor on black, so only the ground's
        # own check can tell it is not aubergine's.
        black, _ = termfit.fit("fool", "#000000")
        termfit.fit("fool", "#300A24")
        f = paths.theme_fit_file()
        data = json.loads(f.read_text())
        mine = termfit.key("fool", None, None, "#300A24")
        data["entries"][mine]["roles"] = black
        f.write_text(json.dumps(data))
        roles, _ = termfit.fit("fool", "#300A24")
        self.assertEqual(roles["ground"], "#300A24")

    def test_a_file_that_does_not_parse_is_read_as_none_and_rewritten(self):
        f = paths.theme_fit_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("{not json")
        roles, why = termfit.fit("fool", "#300A24")
        self.assertIsNone(why)
        self.assertIn("entries", json.loads(f.read_text()))

    def test_the_key_moves_with_everything_the_fit_reads(self):
        k = termfit.key("fool", None, None, "#300A24")
        self.assertNotEqual(k, termfit.key("moon", None, None, "#300A24"))
        self.assertNotEqual(k, termfit.key("fool", None, None, "#000000"))
        seeds = dict(themefit.SKINS["fool"], accent="#7FB2FF")
        self.assertNotEqual(k, termfit.key("fool", seeds, None, "#300A24"))
        self.assertNotEqual(
            k, termfit.key("fool", None, {"warn": "ok"}, "#300A24")
        )
        with mock.patch.object(termfit, "FIT_SOURCES", "0" * 64):
            self.assertNotEqual(k, termfit.key("fool", None, None, "#300A24"))
        with mock.patch("yvsai.__version__", "9.9.9"):
            self.assertNotEqual(k, termfit.key("fool", None, None, "#300A24"))
        # And the case of the colour is not a second key.
        self.assertEqual(k, termfit.key("fool", None, None, "#300a24"))

    def test_the_file_is_bounded(self):
        with mock.patch.object(termfit, "MAX_ENTRIES", 3):
            for g in ("#000000", "#010101", "#020202", "#030303", "#040404"):
                termfit.fit("fool", g)
        data = json.loads(paths.theme_fit_file().read_text())
        self.assertEqual(len(data["entries"]), 3)
        newest = termfit.key("fool", None, None, "#040404")
        self.assertIn(newest, data["entries"])


def _counting():
    """`themefit.palette`, counting its calls: a fit read back calls it none."""
    calls = []
    real = themefit.palette

    def fake(*a, **kw):
        calls.append(a)
        return real(*a, **kw)

    return calls, mock.patch.object(themefit, "palette", fake)


class NothingIsWrittenThroughALink(_Home):
    """The commit security review of termfit."""

    def setUp(self):
        super().setUp()
        self.victim = self.home / "victim"
        self.victim.write_text("keep me\n")
        self.folder = paths.theme_fit_file().parent

    def test_a_link_at_the_old_temporary_name_is_not_written_through(self):
        import os

        self.folder.mkdir(parents=True, exist_ok=True)
        f = paths.theme_fit_file()
        os.symlink(self.victim, f.with_name(f"{f.name}.{os.getpid()}.tmp"))
        roles, why = termfit.fit("fool", "#300A24")
        self.assertIsNone(why)
        self.assertEqual(self.victim.read_text(), "keep me\n")
        self.assertIn("entries", json.loads(f.read_text()))

    def test_a_link_at_the_cache_is_replaced_and_not_followed(self):
        import os

        self.folder.mkdir(parents=True, exist_ok=True)
        f = paths.theme_fit_file()
        os.symlink(self.victim, f)
        termfit.fit("fool", "#300A24")
        self.assertEqual(self.victim.read_text(), "keep me\n")
        self.assertFalse(f.is_symlink())

    def test_nothing_is_left_behind_when_the_rename_fails(self):
        import os

        with mock.patch.object(os, "replace", side_effect=OSError("no")):
            roles, why = termfit.fit("fool", "#300A24")
        self.assertIsNone(why)
        self.assertEqual(list(self.folder.iterdir()), [])

    def _linked(self) -> Path:
        import os

        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        self.folder.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(elsewhere, self.folder)
        return elsewhere

    def test_a_linked_folder_is_not_written_into(self):
        elsewhere = self._linked()
        roles, why = termfit.fit("fool", "#300A24")
        self.assertIsNone(why)
        self.assertIsNotNone(roles)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_a_linked_folder_is_not_read(self):
        elsewhere = self._linked()
        roles = themefit.palette("fool", "night", ground="#300A24")
        k = termfit.key("fool", None, None, "#300A24")
        (elsewhere / "theme-fit.json").write_text(
            json.dumps({"format": 1, "entries": {k: {"roles": roles}}})
        )
        calls, patched = _counting()
        with patched:
            termfit.fit("fool", "#300A24")
        self.assertEqual(len(calls), 1)

    def test_a_folder_that_is_not_this_users_is_not_used(self):
        import os

        termfit.fit("fool", "#300A24")
        before = paths.theme_fit_file().read_bytes()
        calls, patched = _counting()
        with (
            mock.patch.object(os, "getuid", return_value=os.getuid() + 1),
            patched,
        ):
            termfit.fit("fool", "#000000")
        self.assertEqual(len(calls), 1, "read from a folder not ours")
        self.assertEqual(paths.theme_fit_file().read_bytes(), before)

    def test_a_fifo_at_the_cache_does_not_hold_the_start(self):
        import os
        import threading

        self.folder.mkdir(parents=True, exist_ok=True)
        os.mkfifo(paths.theme_fit_file())
        done = []
        t = threading.Thread(
            target=lambda: done.append(termfit.fit("fool", "#300A24")),
            daemon=True,
        )
        t.start()
        t.join(5)
        held = t.is_alive()
        if held:
            # Let the reader go, so the thread ends with the test.
            fd = os.open(paths.theme_fit_file(), os.O_WRONLY | os.O_NONBLOCK)
            os.close(fd)
            t.join(2)
        self.assertFalse(held, "a FIFO in the cache's place held the fit")
        self.assertIsNone(done[0][1])

    def test_a_fifo_is_not_read_as_the_cache(self):
        # A FIFO with somebody writing a fit into it is not a file this
        # program wrote, whatever it carries.
        import os

        self.folder.mkdir(parents=True, exist_ok=True)
        f = paths.theme_fit_file()
        os.mkfifo(f)
        roles = themefit.palette("fool", "night", ground="#300A24")
        k = termfit.key("fool", None, None, "#300A24")
        r = os.open(f, os.O_RDONLY | os.O_NONBLOCK)
        w = os.open(f, os.O_WRONLY)
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        os.write(
            w,
            json.dumps(
                {"format": 1, "entries": {k: {"roles": roles}}}
            ).encode(),
        )
        calls, patched = _counting()
        with patched:
            termfit.fit("fool", "#300A24")
        self.assertEqual(len(calls), 1)

    def test_written_through_a_random_name_made_with_o_excl(self):
        src = Path(termfit.__file__).read_text()
        self.assertIn("tempfile.mkstemp(", src)
        self.assertNotIn("getpid", src)
        self.assertIn("os.replace(", src)


class NoCacheFileCanFailTheFit(_Home):
    """The cache is read at every start under the default, so nothing in it may
    raise out of boot: what cannot be read, believed or written is a miss, and
    the skin is fitted afresh (the advisor's review)."""

    def plant(self, text: str) -> None:
        f = paths.theme_fit_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)

    def test_json_nested_past_the_parsers_depth_is_a_miss(self):
        self.plant("[" * 100_000)
        roles, why = termfit.fit("fool", "#300A24")
        self.assertIsNone(why)
        self.assertIsNotNone(roles)

    def test_a_file_past_its_size_is_not_read(self):
        # Padded with what JSON ignores, so a cut read would still
        # parse: the size is the refusal, not the parser.
        roles = themefit.palette("fool", "night", ground="#300A24")
        k = termfit.key("fool", None, None, "#300A24")
        body = json.dumps({"format": 1, "entries": {k: {"roles": roles}}})
        self.plant(body + " " * termfit.MAX_BYTES)
        calls, patched = _counting()
        with patched:
            termfit.fit("fool", "#300A24")
        self.assertEqual(len(calls), 1)

    def test_an_entry_whose_time_is_not_a_number_is_trimmed_all_the_same(
        self,
    ):
        entries = {
            f"k{i}": {"refused": "grey", "at": bad}
            for i, bad in enumerate([None, "soon", [1], {"a": 1}] * 20)
        }
        self.plant(json.dumps({"format": 1, "entries": entries}))
        roles, why = termfit.fit("fool", "#300A24")
        self.assertIsNone(why)
        data = json.loads(paths.theme_fit_file().read_text())
        self.assertLessEqual(len(data["entries"]), termfit.MAX_ENTRIES)
        self.assertIn(
            termfit.key("fool", None, None, "#300A24"), data["entries"]
        )

    def test_a_check_that_raises_is_a_miss(self):
        termfit.fit("fool", "#300A24")
        calls, patched = _counting()
        with (
            patched,
            mock.patch.object(theme, "_refusal", side_effect=RuntimeError),
        ):
            roles, why = termfit.fit("fool", "#300A24")
        self.assertIsNone(why)
        self.assertEqual(len(calls), 1)

    def test_a_write_that_raises_still_fits(self):
        with mock.patch.object(
            termfit.tempfile, "mkstemp", side_effect=RuntimeError
        ):
            roles, why = termfit.fit("fool", "#300A24")
        self.assertIsNone(why)
        self.assertIsNotNone(roles)


class AnEntryIsHeldToEveryFloor(_Home):
    """The cache is trusted colour, and the key does not make it so: anything
    that can compute the key can write a palette that hides the approval card's
    warning or its highlighted answer."""

    def plant(self, change) -> str:
        termfit.fit("fool", "#300A24")
        f = paths.theme_fit_file()
        data = json.loads(f.read_text())
        k = termfit.key("fool", None, None, "#300A24")
        change(data["entries"][k]["roles"])
        f.write_text(json.dumps(data))
        return k

    def test_a_theme_files_floors_hold_whatever_shortfall_says(self):
        def hide(roles):
            roles["warn"] = roles["glass"]

        self.plant(hide)
        calls, patched = _counting()
        with (
            patched,
            mock.patch.object(themefit, "shortfall", return_value=None),
        ):
            roles, _ = termfit.fit("fool", "#300A24")
        self.assertEqual(len(calls), 1)
        self.assertNotEqual(roles["warn"], roles["glass"])

    def test_an_entry_missing_a_role_is_fitted_again(self):
        # A missing role is not a floor anybody checks: the Theme would
        # take its field's default, a colour fitted to another ground.
        self.plant(lambda roles: roles.pop("rim"))
        calls, patched = _counting()
        with patched:
            roles, _ = termfit.fit("fool", "#300A24")
        self.assertEqual(len(calls), 1)
        self.assertIn("rim", roles)

    def test_an_entry_with_a_role_no_fit_has_is_fitted_again(self):
        self.plant(lambda roles: roles.update(extra="#FFFFFF"))
        calls, patched = _counting()
        with patched:
            roles, _ = termfit.fit("fool", "#300A24")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("extra", roles)

    def test_an_entry_as_written_is_believed(self):
        # The control: every check above passes what the fit wrote.
        self.plant(lambda roles: None)
        calls, patched = _counting()
        with patched:
            termfit.fit("fool", "#300A24")
        self.assertEqual(calls, [])


class TheVersionIsTheSource(unittest.TestCase):
    """The compiled build has no source to digest, so the key holds a constant."""

    def test_the_pin_is_the_sources_digest(self):
        h = hashlib.sha256()
        for mod in termfit.SOURCES:
            h.update(Path(mod.__file__).read_bytes())
        self.assertEqual(
            h.hexdigest(),
            termfit.FIT_SOURCES,
            "themefit, colourmath or termbg changed: set termfit."
            "FIT_SOURCES to the digest above",
        )

    def test_it_digests_what_the_fit_reads(self):
        from yvsai.ui import colourmath, termbg

        self.assertEqual(set(termfit.SOURCES), {themefit, colourmath, termbg})


class AtBoot(unittest.TestCase):
    def ask(self, settings, answer="#300A24", tty=True):
        from types import SimpleNamespace

        from yvsai.app import Repl
        from yvsai.ui import termbg

        asked = []

        def fake(fd, timeout=termbg.WAIT_S):
            asked.append(fd)
            return answer

        ns = SimpleNamespace(settings=settings)
        with (
            mock.patch.object(termbg, "ask", fake),
            mock.patch("sys.stdin.isatty", return_value=tty),
            mock.patch("sys.stdout.isatty", return_value=tty),
            mock.patch("sys.stdin.fileno", return_value=0),
        ):
            Repl._ask_terminal(ns)
        return ns, asked

    def test_auto_and_auto_ask_once_and_keep_the_colour(self):
        ns, asked = self.ask({})
        self.assertEqual(asked, [0])
        self.assertEqual(ns._bg_seen, "#300A24")
        self.assertEqual(ns._light_seen, "night")

    def test_ground_auto_asks_even_when_light_names_a_time(self):
        ns, asked = self.ask({"light": "day"})
        self.assertEqual(asked, [0])
        self.assertEqual(ns._bg_seen, "#300A24")
        self.assertEqual(ns._light_seen, "day")

    def test_light_auto_asks_under_paint(self):
        ns, asked = self.ask({"ground": "paint"}, answer="#FFFFFF")
        self.assertEqual(asked, [0])
        self.assertEqual(ns._light_seen, "day")

    def test_nothing_is_asked_where_nothing_needs_it(self):
        ns, asked = self.ask({"ground": "paint", "light": "dusk"})
        self.assertEqual(asked, [])
        self.assertIsNone(ns._bg_seen)
        self.assertEqual(ns._light_seen, "dusk")

    def test_nothing_is_asked_without_a_terminal_on_both_ends(self):
        ns, asked = self.ask({}, tty=False)
        self.assertEqual(asked, [])
        self.assertIsNone(ns._bg_seen)

    def test_the_run_wears_the_door_and_hands_the_screen_the_setting(self):
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl.run)
        self.assertIn("self._ask_terminal()", src)
        self.assertIn("theme_for(", src)
        self.assertIn('ground=self.settings.get("ground", "auto")', src)


class TheFileIsGuarded(unittest.TestCase):
    """The colours draw the approval card: the file is the program's to write,
    as the theme folder is."""

    def test_on_the_protected_list_and_in_the_listing(self):
        from yvsai.tools.permissions import protected_paths

        self.assertIn(str(paths.theme_fit_file()), protected_paths())
        self.assertIn(
            str(paths.theme_fit_file()), {str(p) for _, p in paths.describe()}
        )


if __name__ == "__main__":
    unittest.main()
