"""A client id typed, or the file the authorization server handed out."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.mcp import login  # noqa: E402
from yvsai.mcp import oauth  # noqa: E402

ISSUER = "https://accounts.google.com"
REDIRECT = "http://127.0.0.1:47615/callback"
GOOGLE = {
    "installed": {
        "client_id": "123-abc.apps.googleusercontent.com",
        "project_id": "p",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_secret": "GOCSPX-very-secret",
        "redirect_uris": ["http://localhost"],
    }
}


def written(data, name="client_secret_123.json") -> str:
    d = Path(tempfile.mkdtemp())
    p = d / name
    p.write_text(data if isinstance(data, str) else json.dumps(data))
    return str(p)


class ReadingTheFile(unittest.TestCase):
    def test_a_path(self):
        self.assertEqual(
            login.client_file(written(GOOGLE), ISSUER),
            ("123-abc.apps.googleusercontent.com", "GOCSPX-very-secret"),
        )

    def test_the_text_pasted(self):
        self.assertEqual(
            login.client_file(json.dumps(GOOGLE), ISSUER)[0],
            "123-abc.apps.googleusercontent.com",
        )

    def test_a_web_client(self):
        web = {"web": dict(GOOGLE["installed"])}
        self.assertEqual(
            login.client_file(written(web), ISSUER)[1], "GOCSPX-very-secret"
        )

    def test_no_secret_in_it(self):
        plain = {"installed": {"client_id": "abc"}}
        self.assertEqual(
            login.client_file(written(plain), ISSUER), ("abc", "")
        )

    def test_a_plain_id_is_not_a_file(self):
        self.assertIsNone(
            login.client_file("123-abc.apps.googleusercontent.com", ISSUER)
        )

    def test_a_file_for_another_host(self):
        """A file made for one authorization server sent to another would hand
        that server a client it never issued."""
        other = {"installed": dict(GOOGLE["installed"])}
        other["installed"]["auth_uri"] = "https://github.com/login/oauth"
        with self.assertRaises(oauth.SignInError) as e:
            login.client_file(written(other), ISSUER)
        self.assertIn("github.com", str(e.exception))
        self.assertIn("accounts.google.com", str(e.exception))
        self.assertNotIn("GOCSPX", str(e.exception))

    def test_no_client_id(self):
        with self.assertRaises(oauth.SignInError):
            login.client_file(written({"installed": {}}), ISSUER)

    def test_not_json(self):
        with self.assertRaises(oauth.SignInError) as e:
            login.client_file(written("not json at all"), ISSUER)
        self.assertNotIn("not json at all", str(e.exception))

    def test_no_such_file(self):
        with self.assertRaises(oauth.SignInError) as e:
            login.client_file("/nowhere/client_secret_1.json", ISSUER)
        self.assertIn("no file", str(e.exception))

    def test_too_large(self):
        with self.assertRaises(oauth.SignInError):
            login.client_file(written("{" + " " * 200_000 + "}"), ISSUER)

    def test_a_home_path(self):
        p = written(GOOGLE)
        with mock.patch.dict("os.environ", {"HOME": str(Path(p).parent)}):
            got = login.client_file("~/" + Path(p).name, ISSUER)
        self.assertEqual(got[0], "123-abc.apps.googleusercontent.com")


class App:
    """What the prompt needs of the terminal: its theme and the masked prompt,
    scripted."""

    def __init__(self, *answers):
        from yvsai.ui import theme

        self.t = theme.get("fool")
        self.answers = list(answers)
        self.asked = []

    def ask_secret(self, prompt, note=""):
        self.asked.append(note)
        return self.answers.pop(0) if self.answers else ""


class ThePrompt(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render

        self.out = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.out)

    def ask(self, app):
        from yvsai.commands import mcp as cmd

        return cmd._ask_client(app, ISSUER, REDIRECT)

    def test_a_file_asks_once(self):
        app = App(written(GOOGLE))
        self.assertEqual(
            self.ask(app),
            ("123-abc.apps.googleusercontent.com", "GOCSPX-very-secret"),
        )
        self.assertEqual(len(app.asked), 1)
        self.assertIn("JSON", app.asked[0])
        self.assertNotIn("GOCSPX", self.out.getvalue())

    def test_a_plain_id_asks_for_the_secret(self):
        app = App("abc", "shh")
        self.assertEqual(self.ask(app), ("abc", "shh"))
        self.assertEqual(len(app.asked), 2)

    def test_a_bad_file_is_said_and_gives_nothing(self):
        app = App(written("nope"))
        self.assertEqual(self.ask(app), ("", ""))
        self.assertIn("not", self.out.getvalue())

    def test_the_callback_is_printed_whole(self):
        self.ask(App(""))
        self.assertIn(REDIRECT, self.out.getvalue())

    def test_the_models_door_is_the_same_prompt(self):
        """`mcp_login`'s client hook, as the terminal installs it, reads the
        file the same way."""
        from tests import replhooks
        from yvsai.app import Repl
        from yvsai.tools.mcp_tools import McpLogin
        from yvsai.tools.registry import registry

        replhooks.keep(self)
        tools, parked = dict(registry.tools), dict(registry.parked)
        unparked = set(registry.unparked)

        def back():
            registry.tools.clear()
            registry.tools.update(tools)
            registry.parked.clear()
            registry.parked.update(parked)
            registry.unparked.clear()
            registry.unparked.update(unparked)

        self.addCleanup(back)
        repl = Repl()
        repl._register_builtin_tools()
        path = written(GOOGLE)
        with mock.patch.object(repl, "ask_secret", lambda *a: path):
            got = McpLogin.client_hook(ISSUER, REDIRECT)
        self.assertEqual(got[1], "GOCSPX-very-secret")


if __name__ == "__main__":
    unittest.main()
