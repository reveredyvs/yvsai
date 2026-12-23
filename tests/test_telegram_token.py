"""The bot token is entered here, hidden, and never into a plaintext file."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import commands as C  # noqa: E402
from yvsai.core import deps  # noqa: E402

C.load()


class TheDepsEntryNamesTheService(unittest.TestCase):
    def need(self):
        return next((n for n in deps.NEEDS if n.key == "keyring"), None)

    def test_there_is_one(self):
        self.assertIsNotNone(self.need(), "keyring is not in /deps")

    def test_it_installs_a_service_not_the_library(self):
        # `keyring` the package is pinned in pyproject and compiled
        # into the npm build, so it can never be missing.
        pkgs = " ".join(self.need().packages).lower()
        self.assertNotEqual(pkgs.strip(), "keyring", pkgs)
        self.assertTrue(pkgs, "nothing to install")

    def test_it_says_what_is_lost_without_it(self):
        self.assertGreater(len(self.need().why), 20, self.need().why)

    def test_a_working_backend_satisfies_it(self):
        with mock.patch.object(
            deps, "_keyring_backend", return_value="keyring: Keyring"
        ):
            self.assertTrue(deps.satisfied(self.need()))

    def test_a_file_backend_does_not(self):
        with mock.patch.object(
            deps, "_keyring_backend", return_value="file (0600)"
        ):
            self.assertFalse(deps.satisfied(self.need()))


class TheVerbExists(unittest.TestCase):
    def test_token_is_a_verb(self):
        self.assertIn("token", C.get("telegram").verbs)

    def test_and_the_palette_offers_it(self):
        class Dud:
            def __getattr__(self, n):
                raise AttributeError(n)

        cmd = C.get("telegram")
        vals = [getattr(i, "value", "") for i in cmd.choices(Dud())]
        self.assertIn("token", vals)

    def test_it_says_what_it_does(self):
        self.assertGreaterEqual(len(C.get("telegram").verbs["token"]), 12)


class _Cmd(unittest.TestCase):
    """A fake app with just the seams the command touches."""

    def setUp(self):
        self.asked = []
        self.said = []
        self.stored = []

        outer = self

        class App:
            t = None
            settings = {}

            def ask_secret(self, prompt, note=""):
                outer.asked.append(prompt)
                return outer.answer

            _tg = None

        self.app = App()
        self.answer = "123456:AAHfake"

        from yvsai.ui import render

        for fn in ("ok", "info", "warn", "error"):
            p = mock.patch.object(
                render, fn, lambda msg, *a, **k: self.said.append(str(msg))
            )
            p.start()
            self.addCleanup(p.stop)

    def run_token(self, arg: str = ""):
        from yvsai.commands import telegram as tg

        return tg.telegram_token(self.app, arg)

    def screen(self) -> str:
        return "\n".join(self.said)


class ItIsAlwaysAsked(_Cmd):
    def test_the_modal_is_opened(self):
        with (
            mock.patch(
                "yvsai.backend.providers.secrets.backend",
                return_value="keyring: Keyring",
            ),
            mock.patch(
                "yvsai.backend.providers.secrets.set",
                return_value="keyring: Keyring",
            ),
        ):
            self.run_token()
        self.assertTrue(self.asked, "no hidden prompt was opened")

    def test_an_inline_token_is_refused(self):
        with mock.patch("yvsai.backend.providers.secrets.set") as setter:
            self.run_token("123456:AAHfake")
        setter.assert_not_called()
        self.assertIn("token", self.screen().lower())

    def test_and_the_refusal_does_not_echo_it(self):
        # The control that matters most here: a message naming the
        # thing it is refusing to let you name would be the bug it
        # prevents.
        self.run_token("123456:AAHfake")
        self.assertNotIn("123456", self.screen())

    def test_an_empty_answer_stores_nothing(self):
        # Escape.
        self.answer = ""
        with (
            mock.patch(
                "yvsai.backend.providers.secrets.backend",
                return_value="keyring: Keyring",
            ),
            mock.patch("yvsai.backend.providers.secrets.set") as setter,
        ):
            self.run_token()
        setter.assert_not_called()

    def test_escape_stores_nothing_and_says_so(self):
        from yvsai.ui.screen import CANCELLED

        self.answer = CANCELLED
        with (
            mock.patch(
                "yvsai.backend.providers.secrets.backend",
                return_value="keyring: Keyring",
            ),
            mock.patch("yvsai.backend.providers.secrets.set") as setter,
        ):
            self.run_token()
        setter.assert_not_called()
        self.assertIn("nothing stored", self.screen())


class ItWritesWhatNothingWrote(_Cmd):
    def test_it_stores_under_the_name_the_reader_uses(self):
        # `store/telegram.token()` reads `secrets.get("telegram")`. The
        # writer has to use that exact name or the branch stays dead.
        with (
            mock.patch(
                "yvsai.backend.providers.secrets.backend",
                return_value="keyring: Keyring",
            ),
            mock.patch(
                "yvsai.backend.providers.secrets.set",
                return_value="keyring: Keyring",
            ) as setter,
        ):
            self.run_token()
        setter.assert_called_once()
        self.assertEqual(setter.call_args[0][0], "telegram")

    def test_it_says_where_it_went(self):
        with (
            mock.patch(
                "yvsai.backend.providers.secrets.backend",
                return_value="keyring: Keyring",
            ),
            mock.patch(
                "yvsai.backend.providers.secrets.set",
                return_value="keyring: Keyring",
            ),
        ):
            self.run_token()
        self.assertIn("Keyring", self.screen())

    def test_it_names_the_next_step(self):
        # Storing the token is half of it
        with (
            mock.patch(
                "yvsai.backend.providers.secrets.backend",
                return_value="keyring: Keyring",
            ),
            mock.patch(
                "yvsai.backend.providers.secrets.set",
                return_value="keyring: Keyring",
            ),
        ):
            self.run_token()
        self.assertIn("/telegram on", self.screen())


class WithNoKeyringItRefuses(_Cmd):
    """The keyring, over a 0600 file."""

    def test_nothing_is_stored(self):
        with (
            mock.patch(
                "yvsai.backend.providers.secrets.backend",
                return_value="file (0600)",
            ),
            mock.patch("yvsai.backend.providers.secrets.set") as setter,
        ):
            self.run_token()
        setter.assert_not_called()

    def test_it_is_not_even_asked_for(self):
        with mock.patch(
            "yvsai.backend.providers.secrets.backend",
            return_value="file (0600)",
        ):
            self.run_token()
        self.assertEqual(self.asked, [])

    def test_it_points_at_deps(self):
        with mock.patch(
            "yvsai.backend.providers.secrets.backend",
            return_value="file (0600)",
        ):
            self.run_token()
        self.assertIn("/deps", self.screen())

    def test_and_names_the_non_interactive_way(self):
        # A container has no keyring and no modal.
        with mock.patch(
            "yvsai.backend.providers.secrets.backend",
            return_value="file (0600)",
        ):
            self.run_token()
        from yvsai.store import telegram as tgstore

        self.assertIn(tgstore.TOKEN_ENV, self.screen())


class TheSetupGuides(_Cmd):
    """`/telegram` with nothing configured is four steps, not an error."""

    def steps(self) -> str:
        from yvsai.commands import telegram as tg

        with mock.patch("yvsai.store.telegram.token", return_value=("", "")):
            tg.telegram_status(self.app)
        return self.screen()

    def test_it_names_botfather(self):
        self.assertIn("BotFather", self.steps())

    def test_it_names_the_command_that_takes_the_token(self):
        self.assertIn("/telegram token", self.steps())

    def test_it_names_pairing(self):
        # The step people miss: the bridge can be on and the bot still
        # answer nobody, because an unpaired bot has no owner chat.
        self.assertIn("/telegram on", self.steps())


if __name__ == "__main__":
    unittest.main()
