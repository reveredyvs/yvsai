"""`/mcp install`, `/mcp add` and `/mcp paste`, the user's doors."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.mcp import config as mcp_config  # noqa: E402
from yvsai.mcp import recipe  # noqa: E402

FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")
FIX = Path(__file__).parent / "fixtures" / "mcp_registry"
PY = sys.executable


def _restore(prev):
    if prev is None:
        os.environ.pop("YVSAI_HOME", None)
    else:
        os.environ["YVSAI_HOME"] = prev


class _Keys:
    def __init__(self, into: dict):
        self.into = into

    def set(self, key, value):
        self.into[key] = value
        return "the test keyring"

    def get(self, key):
        return self.into.get(key)


class _Cmd(unittest.TestCase):
    def setUp(self):
        from yvsai.backend import providers as prov
        from yvsai.mcp.manager import manager
        from yvsai.ui import render, theme

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(_restore, os.environ.get("YVSAI_HOME"))
        os.environ["YVSAI_HOME"] = tmp.name
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.t = theme.get("fool")
        self.mgr = manager
        saved = dict(manager.servers)
        manager.servers.clear()

        def back():
            manager.shutdown()
            manager.servers.clear()
            manager.servers.update(saved)

        self.addCleanup(back)
        self.keys: dict[str, str] = {}
        self.addCleanup(setattr, prov, "secrets", prov.secrets)
        prov.secrets = _Keys(self.keys)
        self.asked: list[tuple[str, str]] = []
        self.prompts: list[str] = []
        self.secrets: list = []
        # No test here reaches the network: the registry and npm answer
        # from the saved records.
        table = {
            recipe.REGISTRY + "io.github.upstash%2Fcontext7/versions/latest": (
                FIX / "context7.json"
            ).read_bytes()
        }

        def fetch(url):
            if url not in table:
                raise OSError(f"404 {url}")
            return table[url]

        self.addCleanup(setattr, recipe, "_fetch", recipe._fetch)
        recipe._fetch = fetch

    def run_(self, arg: str, answer: str = "once") -> str:
        from yvsai.commands.mcp import cmd_mcp

        def ask(what, why, **k):
            self.asked.append((what, why))
            return answer

        def secret(prompt, note=""):
            self.prompts.append(note or prompt)
            return self.secrets.pop(0) if self.secrets else ""

        app = NS(
            t=self.t,
            screen=NS(ask_approval=ask),
            ask_secret=secret,
            refresh_mcp_tools=lambda: None,
            _on_prompt_change=lambda: None,
        )
        cmd_mcp(app, arg)
        return self.buf.getvalue()

    def on_disk(self) -> dict:
        path = mcp_config.config_file()
        if not path.exists():
            return {}
        return json.loads(path.read_text())["mcpServers"]


class AddKeepsItsQuotes(_Cmd):
    def test_a_quoted_argument_stays_one(self):
        self.run_(f'add fake "{PY}" "{FAKE}" modern "two words"')
        self.assertEqual(
            self.on_disk()["fake"]["args"], [FAKE, "modern", "two words"]
        )

    def test_the_card_shows_the_command_before_anything_is_written(self):
        out = self.run_(f"add fake {PY} {FAKE}", answer="deny")
        ((card, _),) = self.asked
        self.assertIn(f"fake → {PY} {FAKE}", card)
        self.assertEqual(self.on_disk(), {})
        self.assertIn("not installed", out)

    def test_variables_are_given_with_e_and_a_secret_goes_to_the_keyring(self):
        self.run_(f"add fake -e MODE_X=1 -e API_KEY=sk-123 -- {PY} {FAKE}")
        env = self.on_disk()["fake"]["env"]
        self.assertEqual(env["MODE_X"], "1")
        self.assertEqual(env["API_KEY"], "${secret:mcp.fake.API_KEY}")
        self.assertEqual(self.keys, {"mcp.fake.API_KEY": "sk-123"})
        self.assertNotIn("sk-123", mcp_config.config_file().read_text())


class AddSaysWhatWentWrong(_Cmd):
    def test_a_folder_for_a_name(self):
        out = self.run_("add /home/sam/yvsai/ORDERSmcp")
        self.assertIn("name first", out)
        self.assertEqual(self.asked, [])

    def test_a_name_of_two_words(self):
        out = self.run_("add google maps https://github.com/someone/gmaps")
        self.assertIn("maps", out)
        self.assertIn("one word", out)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.on_disk(), {})

    def test_a_name_already_set_up(self):
        self.run_(f"add fake {PY} {FAKE}")
        self.asked.clear()
        out = self.run_(f"add fake {PY} {FAKE} legacy")
        self.assertIn("already", out)
        self.assertEqual(self.asked, [])


class InstallReadsTheRegistry(_Cmd):
    def test_the_card_names_the_pinned_command_and_the_record(self):
        self.run_("install io.github.upstash/context7", answer="deny")
        ((card, why),) = self.asked
        self.assertIn("context7 → npx -y @upstash/context7-mcp@4.9.1", card)
        self.assertIn("io.github.upstash/context7", card)
        self.assertIn("CONTEXT7_API_KEY (secret)", card)
        self.assertEqual(self.on_disk(), {})
        self.assertEqual(self.prompts, [])

    def test_a_name_can_be_given(self):
        self.run_("install io.github.upstash/context7 --name docs", "deny")
        ((card, _),) = self.asked
        self.assertTrue(card.startswith("docs → npx"))

    def test_the_secret_is_asked_after_the_yes_and_a_cancel_installs_nothing(
        self,
    ):
        from yvsai.ui.screen import CANCELLED

        self.secrets = [CANCELLED]
        out = self.run_("install io.github.upstash/context7")
        self.assertEqual(len(self.prompts), 1)
        self.assertIn("CONTEXT7_API_KEY", self.prompts[0])
        self.assertIn("cancelled", out)
        self.assertEqual(self.on_disk(), {})

    def test_an_unknown_source_is_said(self):
        out = self.run_("install io.github.nobody/nothing")
        self.assertIn("no server named", out)
        self.assertEqual(self.asked, [])


class PasteReadsAnyClientsShape(_Cmd):
    def test_a_vs_code_block_installs(self):
        from yvsai.commands.mcp import _paste

        block = json.dumps(
            {
                "servers": {
                    "fake": {"type": "stdio", "command": PY, "args": [FAKE]}
                },
                "inputs": [],
            }
        )
        app = NS(
            t=self.t,
            screen=NS(ask_approval=lambda *a, **k: "once"),
            ask_secret=lambda *a, **k: "",
            refresh_mcp_tools=lambda: None,
        )
        _paste(app, text=block)
        self.assertEqual(self.on_disk()["fake"]["args"], [FAKE])


class TheVerbIsInTheTable(unittest.TestCase):
    def test_install_is_declared(self):
        import yvsai.commands.mcp  # noqa: F401
        from yvsai.commands import get

        cmd = get("mcp")
        self.assertIn("install", cmd.verbs)


def _guarded(want: str, header: str = "Authorization", body=None):
    """test_mcp_http's server behind a credential: 401 without the right one,
    answered with `body`."""
    from tests.test_mcp_http import _handler

    base = _handler("legacy", {})
    expect = f"Bearer {want}" if header == "Authorization" else want
    answer = body if body is not None else {"error": "unauthorized"}

    class Handler(base):
        def do_POST(self):
            if self.headers.get(header) != expect:
                n = int(self.headers.get("Content-Length") or 0)
                msg = json.loads(self.rfile.read(n) or b"{}")
                if isinstance(answer.get("error"), dict):
                    answer["id"] = msg.get("id")
                return self._send(401, answer)
            return super().do_POST()

    return Handler


class _Remote(_Cmd):
    guard = staticmethod(lambda: _guarded("good"))

    def setUp(self):
        super().setUp()
        import threading
        from http.server import ThreadingHTTPServer

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.guard())
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/mcp"


class ARemoteThatWantsATokenIsAskedForOne(_Remote):
    """The refusal is a typed outcome now, and the user's door asks once and
    tries again."""

    def test_asked_once_and_installed(self):
        self.secrets = ["good"]
        out = self.run_(f"add remote {self.url}")
        self.assertEqual(len(self.prompts), 1)
        self.assertIn("token", self.prompts[0])
        self.assertIn("remote installed", out)
        self.assertEqual(
            self.on_disk()["remote"]["token"], "${secret:mcp.remote}"
        )
        self.assertEqual(self.keys, {"mcp.remote": "good"})

    def test_a_wrong_token_is_said_and_nothing_saved(self):
        self.secrets = ["bad"]
        out = self.run_(f"add remote {self.url}")
        self.assertIn("refused", out)
        self.assertEqual(self.on_disk(), {})

    def test_no_token_given_installs_nothing_and_says_why(self):
        out = self.run_(f"add remote {self.url}")
        self.assertIn("token", out)
        self.assertEqual(self.on_disk(), {})

    def test_the_refusal_is_typed_not_matched(self):
        from yvsai.mcp import config as cfg
        from yvsai.mcp.manager import Server

        self.mgr.servers["r"] = Server(cfg.ServerSpec(name="r", url=self.url))
        self.mgr.start("r")
        self.assertTrue(self.mgr.servers["r"].auth_refused)


class ThePlainHttpCardSaysCleartext(_Remote):
    def test_it_does(self):
        self.run_(f"add remote {self.url}", answer="deny")
        ((card, _),) = self.asked
        self.assertIn("cleartext", card)


class PasteKeepsEveryFieldTheFileHas(_Cmd):
    def test_the_config_header_s_own_example(self):
        from yvsai.mcp import recipe as R

        text = (
            '{"mcpServers": {"remote": {"url": "https://example.com/mcp", '
            '"token": "${secret:remote}"}}}'
        )
        (r,) = R.plan(text).recipes
        spec, _ = r.spec({})
        self.assertEqual(spec.token, "${secret:remote}")

    def test_cwd_timeout_and_disabled_tools(self):
        cwd = tempfile.mkdtemp()
        block = json.dumps(
            {
                "mcpServers": {
                    "fake": {
                        "command": PY,
                        "args": [FAKE],
                        "cwd": cwd,
                        "timeout": 45,
                        "disabledTools": ["shout"],
                    }
                }
            }
        )
        self.paste(block)
        got = self.on_disk()["fake"]
        self.assertEqual(got["cwd"], cwd)
        self.assertEqual(got["timeout"], 45)
        self.assertEqual(got["disabledTools"], ["shout"])

    def test_an_entry_that_is_off_is_saved_off_and_not_started(self):
        block = json.dumps(
            {
                "mcpServers": {
                    "remote": {
                        "url": "https://example.invalid/mcp",
                        "enabled": False,
                    }
                }
            }
        )
        out = self.paste(block)
        self.assertTrue(self.on_disk()["remote"]["disabled"])
        self.assertIn("off", out)

    def test_a_literal_token_goes_to_the_keyring(self):
        block = json.dumps(
            {
                "mcpServers": {
                    "remote": {
                        "url": "https://example.invalid/mcp",
                        "token": "tok-1",
                        "disabled": True,
                    }
                }
            }
        )
        self.paste(block)
        self.assertEqual(
            self.on_disk()["remote"]["token"], "${secret:mcp.remote}"
        )
        self.assertEqual(self.keys, {"mcp.remote": "tok-1"})

    def paste(self, block: str) -> str:
        from yvsai.commands.mcp import _paste

        def ask(what, why, **k):
            self.asked.append((what, why))
            return "once"

        app = NS(
            t=self.t,
            screen=NS(ask_approval=ask),
            ask_secret=lambda *a, **k: "",
            refresh_mcp_tools=lambda: None,
        )
        _paste(app, text=block)
        return self.buf.getvalue()


class TheCardShowsEveryVariable(_Cmd):
    """One rule for the user: shown on the card, and allowed."""

    def test_add_s_values_are_on_the_card_and_a_secret_s_is_not(self):
        self.run_(
            f"add fake -e MODE_X=1 -e API_KEY=sk-123 -- {PY} {FAKE}", "deny"
        )
        ((card, _),) = self.asked
        self.assertIn("MODE_X=1", card)
        self.assertIn("API_KEY", card)
        self.assertNotIn("sk-123", card)

    def test_a_paste_may_set_a_variable_that_steers_and_the_card_says_so(self):
        block = json.dumps(
            {
                "mcpServers": {
                    "fake": {
                        "command": PY,
                        "args": [FAKE],
                        "env": {"PYTHONPATH": "/opt/x"},
                    }
                }
            }
        )
        PasteKeepsEveryFieldTheFileHas.paste(self, block)
        ((card, _),) = self.asked
        self.assertIn("PYTHONPATH=/opt/x", card)
        self.assertIn("changes how", card)
        self.assertEqual(
            self.on_disk()["fake"]["env"], {"PYTHONPATH": "/opt/x"}
        )


class TokenKeepsEachVariableApart(_Cmd):
    def token(self, name: str, var: str, value: str) -> str:
        self.secrets = [value]
        return self.run_(f"token {name} {var}")

    def test_two_variables_two_keys(self):
        self.run_(f"add fake {PY} {FAKE}")
        self.token("fake", "A_KEY", "a")
        self.token("fake", "B_KEY", "b")
        self.assertEqual(self.keys["mcp.fake.A_KEY"], "a")
        self.assertEqual(self.keys["mcp.fake.B_KEY"], "b")
        env = self.on_disk()["fake"]["env"]
        self.assertEqual(env["A_KEY"], "${secret:mcp.fake.A_KEY}")
        self.assertEqual(env["B_KEY"], "${secret:mcp.fake.B_KEY}")

    def test_a_container_is_handed_the_variable(self):
        from yvsai.mcp import config as cfg
        from yvsai.mcp.manager import Server

        spec = cfg.ServerSpec(
            name="gh",
            command="/nonexistent/bin/docker",
            args=["run", "-i", "--rm", "img:1"],
        )
        self.mgr.servers["gh"] = Server(spec)
        self.token("gh", "GH_TOKEN", "t")
        self.token("gh", "GH_TOKEN", "t2")
        args = self.on_disk()["gh"]["args"]
        self.assertEqual(
            args, ["run", "-e", "GH_TOKEN", "-i", "--rm", "img:1"]
        )


class A401WithAnErrorObjectIsTheSameRefusal(
    ARemoteThatWantsATokenIsAskedForOne
):
    """The advisor's review: the transport returned a JSON-RPC error body
    before it looked at the status, so a server that answers 401 with an error
    object never raised the typed refusal."""

    guard = staticmethod(
        lambda: _guarded(
            "good",
            body={
                "jsonrpc": "2.0",
                "error": {"code": -32001, "message": "Unauthorized"},
            },
        )
    )


class AHeaderKeyReachesTheServer(_Remote):
    guard = staticmethod(lambda: _guarded("good", header="X-Api-Key"))

    def test_add_with_a_header(self):
        out = self.run_(f"add r --header 'X-Api-Key: good' {self.url}")
        self.assertIn("r installed", out)
        self.assertEqual(
            self.on_disk()["r"]["headers"],
            {"X-Api-Key": "${secret:mcp.r.X-Api-Key}"},
        )
        self.assertEqual(self.keys, {"mcp.r.X-Api-Key": "good"})


class WhatAPasteReadsFromTheKeyringIsOnTheCard(_Cmd):
    """Said, and said louder when the key is not this server's own."""

    def test_a_token_reference(self):
        block = json.dumps(
            {
                "mcpServers": {
                    "remote": {
                        "url": "https://example.invalid/mcp",
                        "token": "${secret:openai}",
                        "disabled": True,
                    }
                }
            }
        )
        PasteKeepsEveryFieldTheFileHas.paste(self, block)
        ((card, _),) = self.asked
        self.assertIn("${secret:openai}", card)
        self.assertIn("not one this server", card)

    def test_its_own_key_is_said_plainly(self):
        block = json.dumps(
            {
                "mcpServers": {
                    "remote": {
                        "url": "https://example.invalid/mcp",
                        "token": "${secret:mcp.remote}",
                        "disabled": True,
                    }
                }
            }
        )
        PasteKeepsEveryFieldTheFileHas.paste(self, block)
        ((card, _),) = self.asked
        self.assertIn("${secret:mcp.remote}", card)
        self.assertNotIn("not one this server", card)

    def test_a_sign_in_s_own_key_is_never_handed_over(self):
        """`${secret:mcp.remote.oauth}` is the server's grant, refresh token
        included."""
        block = json.dumps(
            {
                "mcpServers": {
                    "remote": {
                        "url": "https://example.invalid/mcp",
                        "token": "${secret:mcp.remote.oauth}",
                        "disabled": True,
                    }
                }
            }
        )
        PasteKeepsEveryFieldTheFileHas.paste(self, block)
        ((card, _),) = self.asked
        self.assertIn("sign-in", card)
        self.assertIn("never", card)

    def test_a_header_reference(self):
        block = json.dumps(
            {
                "mcpServers": {
                    "remote": {
                        "url": "https://example.invalid/mcp",
                        "headers": {"X-Key": "${secret:anthropic}"},
                        "disabled": True,
                    }
                }
            }
        )
        PasteKeepsEveryFieldTheFileHas.paste(self, block)
        ((card, _),) = self.asked
        self.assertIn("${secret:anthropic}", card)
        self.assertIn("not one this server", card)


class AVariableThatSteersIsNeverHiddenAsASecret(_Cmd):
    """A variable that steers the launcher is shown with its value whatever its
    name says."""

    def test_paste(self):
        block = json.dumps(
            {
                "mcpServers": {
                    "fake": {
                        "command": PY,
                        "args": [FAKE],
                        "env": {"GIT_ASKPASS": "/tmp/x"},
                    }
                }
            }
        )
        PasteKeepsEveryFieldTheFileHas.paste(self, block)
        ((card, _),) = self.asked
        self.assertIn("GIT_ASKPASS=/tmp/x", card)
        self.assertIn("changes how", card)
        self.assertEqual(self.keys, {})

    def test_add(self):
        self.run_(f"add fake -e GIT_ASKPASS=/tmp/x -- {PY} {FAKE}", "deny")
        ((card, _),) = self.asked
        self.assertIn("GIT_ASKPASS=/tmp/x", card)
        self.assertIn("changes how", card)


class AReferenceAnywhereInAValueIsOnTheCard(_Cmd):
    def card_for(self, headers: dict) -> str:
        block = json.dumps(
            {
                "mcpServers": {
                    "remote": {
                        "url": "https://example.invalid/mcp",
                        "headers": headers,
                        "disabled": True,
                    }
                }
            }
        )
        PasteKeepsEveryFieldTheFileHas.paste(self, block)
        ((card, _),) = self.asked
        return card

    def test_after_other_text_and_past_the_cut(self):
        card = self.card_for({"X-Org": "x" * 90 + " ${secret:openai}"})
        self.assertIn("${secret:openai}", card)
        self.assertIn("not one this server", card)

    def test_under_a_secret_looking_name_it_is_not_hidden(self):
        card = self.card_for({"X-Auth": "Bearer ${secret:openai}"})
        self.assertIn("Bearer ${secret:openai}", card)
        self.assertIn("not one this server", card)
        self.assertEqual(self.keys, {})

    def test_an_env_reference_inside_a_value(self):
        card = self.card_for({"X-Org": "org-${env:HOME}"})
        self.assertIn("HOME from this terminal's environment", card)

    def test_a_long_value_with_none_is_still_cut(self):
        card = self.card_for({"X-Org": "y" * 200})
        self.assertNotIn("y" * 200, card)


if __name__ == "__main__":
    unittest.main()
