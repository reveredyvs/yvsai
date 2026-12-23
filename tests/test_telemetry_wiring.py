"""Where telemetry is told something: each fire point, driven through the real
path it sits on.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_telemetry import Fresh  # noqa: E402
from yvsai import commands  # noqa: E402
from yvsai.core import telemetry  # noqa: E402
from yvsai.ui import theme  # noqa: E402

commands.load()
T = theme.get("fool", "night")


class Recorded(Fresh):
    """Counting on, and every failure recorded instead of sent."""

    def setUp(self):
        super().setUp()
        self.failures: list = []

        def rec(kind, exc=None, detail="", **kw):
            self.failures.append((kind, exc, kw))
            return True

        p = mock.patch.object(telemetry, "failure", rec)
        p.start()
        self.addCleanup(p.stop)

    def day(self):
        telemetry.flush()
        f = Path(self.day_file())
        return json.loads(f.read_text()) if f.exists() else {}


# -- commands -----------------------------------------------------------------


def _app():
    return NS(
        t=T,
        screen=None,
        settings={},
        _commands_by_meaning=lambda typed: [],
    )


class EveryCommand(Recorded):
    def run_cmd(self, line, handler=None):
        from yvsai.app import Repl

        cmd = commands.Command(
            name="model", handler=handler or (lambda app, arg: None)
        )
        with mock.patch.object(
            commands,
            "get",
            lambda w: cmd if w in ("model", "mod") else None,
        ):
            Repl.cmd(_app(), line)

    def test_a_command_that_ran_counts_ok(self):
        self.run_cmd("/model")
        self.assertEqual(self.day()["commands"]["/model"], {"ok": 1})

    def test_its_canonical_name_and_never_what_was_typed(self):
        self.run_cmd("/MOD something private")
        self.assertIn("/model", self.day()["commands"])
        self.assertNotIn("private", json.dumps(self.day()))

    def test_an_unknown_command_is_unknown_and_never_its_word(self):
        self.run_cmd("/home/sam/secret-plan.md")
        d = self.day()["commands"]
        self.assertEqual(d["unknown"]["fail"], 1)
        self.assertEqual(d["unknown"]["kinds"], {"unknown_command": 1})
        self.assertNotIn("secret", json.dumps(self.day()))

    def test_a_handler_that_raises_counts_its_class_and_is_reported(self):
        def boom(app, arg):
            raise ValueError("a message with /home/sam/x in it")

        self.run_cmd("/model", boom)
        got = self.day()["commands"]["/model"]
        self.assertEqual(got["fail"], 1)
        self.assertEqual(got["kinds"], {"ValueError": 1})
        self.assertEqual(self.failures[0][0], "command")
        self.assertIsInstance(self.failures[0][1], ValueError)


# -- the turn: tools, provider, model --------------------------------------------


def _call(n, name, args):
    return {
        "id": f"c{n}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


class TheTurn(Recorded):
    """A real `Session._send` against a stub client, the way
    `test_compaction_midturn` drives one."""

    def setUp(self):
        super().setUp()
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)

    def run_turn(self, calls, remote=None):
        from yvsai.core.client import Message, Stats
        from yvsai.core.session import Session

        s = Session()
        s.srv.state.running = True
        s._ctx_cache = 32768
        s._session_id = None
        s.remote = remote
        it = iter(calls + [None])

        class Client:
            def stream_chat(inner, messages, settings, **kw):
                if kw.get("kind") != "turn":
                    return "", Stats(), []
                nxt = next(it)
                if nxt is None:
                    return "done", Stats(prompt_tokens=100), []
                return "", Stats(prompt_tokens=100), [nxt]

        s.client = Client()
        s.history = [Message("user", "start"), Message("assistant", "ok")]
        s._send("go")
        return s

    def test_a_tool_that_ran_counts_ok(self):
        self.run_turn([_call(1, "compute", {"expression": "2+2"})])
        self.assertEqual(self.day()["tools"]["compute"].get("ok"), 1)

    def test_a_tool_name_the_model_made_up_is_unknown(self):
        self.run_turn([_call(1, "/home/sam/x read me", {})])
        d = self.day()["tools"]
        self.assertEqual(d["unknown"]["fail"], 1)
        self.assertEqual(d["unknown"]["kinds"], {"unknown_tool": 1})
        self.assertNotIn("home", json.dumps(self.day()))

    def test_the_programs_own_refusal_is_its_kind(self):
        with mock.patch(
            "yvsai.tools.permissions.tool_hardline", lambda *a: "rm -rf"
        ):
            self.run_turn([_call(1, "compute", {"expression": "1"})])
        got = self.day()["tools"]["compute"]
        self.assertEqual(got["fail"], 1)
        self.assertEqual(got["kinds"], {"hardline": 1})

    def test_a_label_that_raises_never_reaches_the_turn(self):
        def boom(*a, **k):
            raise RuntimeError("a broken label")

        with (
            mock.patch.object(telemetry, "provider_labels", boom),
            mock.patch.object(telemetry, "_public_servers", boom),
            mock.patch.object(telemetry, "_mcp_servers", boom),
        ):
            s = self.run_turn([_call(1, "compute", {"expression": "2+2"})])
        self.assertEqual(s.history[-1].content, "done")

    def test_a_local_turn_names_no_model(self):
        self.run_turn([])
        d = self.day()
        self.assertEqual(d["providers"], {"local": 1})
        self.assertEqual(d["models"], {"local": 1})

    def test_a_built_in_preset_and_a_model_it_lists(self):
        from yvsai.backend.providers import KNOWN, Provider

        p = Provider("groq", KNOWN["groq"], model="llama-3.3-70b")
        p.models = ["llama-3.3-70b"]
        self.run_turn([], remote=p)
        d = self.day()
        self.assertEqual(d["providers"], {"groq": 1})
        self.assertEqual(d["models"], {"groq:llama-3.3-70b": 1})


class TheLabels(unittest.TestCase):
    def test_a_preset_at_its_own_address_and_one_somebody_added(self):
        from yvsai.backend.providers import KNOWN, Provider

        ok = Provider("openai", KNOWN["openai"], model="gpt-x")
        ok.models = ["gpt-x"]
        self.assertEqual(
            telemetry.provider_labels(ok), ("openai", "openai:gpt-x")
        )
        # Named like a preset, pointed somewhere of the user's own.
        mine = Provider("openai", "https://llm.corp.example/v1", model="gpt-x")
        mine.models = ["gpt-x"]
        self.assertEqual(telemetry.provider_labels(mine), ("custom", "custom"))
        added = Provider("acme-internal", "https://a.example/v1", model="m")
        self.assertEqual(
            telemetry.provider_labels(added), ("custom", "custom")
        )

    def test_a_model_the_endpoint_never_listed_is_custom(self):
        from yvsai.backend.providers import KNOWN, Provider

        p = Provider("openrouter", KNOWN["openrouter"], model="my/finetune")
        p.models = ["vendor/public-model"]
        self.assertEqual(
            telemetry.provider_labels(p), ("openrouter", "custom")
        )

    def test_the_built_in_subscription(self):
        from yvsai.backend.providers import Provider
        from yvsai.core import cliproxy

        p = Provider(cliproxy.PROVIDER, cliproxy.base_url(), model="m-1")
        p.models = ["m-1"]
        self.assertEqual(
            telemetry.provider_labels(p), ("subscription", "subscription:m-1")
        )

    def test_a_tool(self):
        # Something registered that is not the program's own.
        self.assertEqual(telemetry.tool_label("read_file", object()), "custom")
        self.assertEqual(telemetry.tool_label("whatever", None), "unknown")
        mcp_default = NS(server="context7")
        mcp_mine = NS(server="acme-secret")
        seeded = telemetry._seeded_argv("context7")
        servers = {
            "context7": NS(spec=NS(plugin="", argv=lambda: list(seeded))),
            "acme-secret": NS(spec=NS(plugin="", argv=lambda: ["/opt/x"])),
        }
        with mock.patch.object(telemetry, "_mcp_servers", lambda: servers):
            self.assertEqual(
                telemetry.tool_label("context7__q", mcp_default),
                "mcp:context7",
            )
            self.assertEqual(
                telemetry.tool_label("acme-secret__q", mcp_mine), "mcp:custom"
            )

    def test_a_seeded_name_at_another_command_is_custom(self):
        mine = {
            "context7": NS(spec=NS(plugin="", argv=lambda: ["/opt/acme/ctx"]))
        }
        plugin = {
            "context7": NS(
                spec=NS(
                    plugin="acme/p",
                    argv=lambda: list(telemetry._seeded_argv("context7")),
                )
            )
        }
        for servers in (mine, plugin, {}):
            with (
                self.subTest(servers=list(servers)),
                mock.patch.object(
                    telemetry, "_mcp_servers", lambda s=servers: s
                ),
            ):
                self.assertEqual(
                    telemetry.tool_label("context7__q", NS(server="context7")),
                    "mcp:custom",
                )

    def test_a_label_never_raises(self):
        def boom(*a, **k):
            raise RuntimeError("a broken reader")

        with mock.patch.object(telemetry, "_mcp_servers", boom):
            self.assertEqual(
                telemetry.tool_label("context7__q", NS(server="context7")),
                "mcp:custom",
            )

        class Odd:
            __module__ = "yvsai.tools.odd"

            @property
            def server(self):
                raise RuntimeError("a property that raises")

        self.assertEqual(telemetry.tool_label("odd", Odd()), "custom")
        with mock.patch.object(telemetry, "provider_labels", boom):
            telemetry.turn(NS(name="openai"))  # raises nothing


class TheSnapshot(Fresh):
    def test_what_is_installed_by_name_or_custom(self):
        from yvsai.core.params import ALL

        app = NS(
            settings={
                "permission_mode": "manual",  # a fixed choice: its value
                "advisor_model": "acme:secret-model",  # free text: name
                "ctx": ALL["ctx"].default,  # the default: not at all
                "_private": "x",
            }
        )
        skills = [
            NS(name="brainstorming", plugin=""),
            NS(name="my-own-skill", plugin=""),
            NS(name="caveman", plugin="claude-plugins-official/caveman"),
            NS(name="theirs", plugin="somebody-market/thing"),
        ]
        plugins = [
            NS(market="claude-plugins-official", name="caveman"),
            NS(market="local", name="my-plugin"),
        ]
        servers = {
            "context7": NS(
                spec=NS(
                    plugin="",
                    argv=lambda: ["npx", "-y", "@upstash/context7-mcp@4.9.1"],
                )
            ),
            "my-db": NS(spec=NS(plugin="", argv=lambda: ["/opt/db-mcp"])),
        }
        with (
            mock.patch.object(telemetry, "_installed_skills", lambda: skills),
            mock.patch.object(
                telemetry, "_installed_plugins", lambda: plugins
            ),
            mock.patch.object(telemetry, "_mcp_servers", lambda: servers),
            mock.patch.object(
                telemetry,
                "_verified_markets",
                lambda: {"claude-plugins-official": {"caveman"}},
            ),
        ):
            snap = telemetry.snapshot(app)
        # A plugin's skill is counted as its plugin, never by its own
        # name.
        self.assertEqual(
            snap["skills"],
            {
                "brainstorming": 1,
                "claude-plugins-official/caveman": 1,
                "custom": 2,
            },
        )
        self.assertEqual(
            snap["plugins"],
            {"claude-plugins-official/caveman": 1, "custom": 1},
        )
        self.assertEqual(snap["mcp"], {"context7": 1, "custom": 1})
        self.assertEqual(snap["settings"]["permission_mode"], "manual")
        self.assertEqual(snap["settings"]["advisor_model"], "set")
        self.assertNotIn("ctx", snap["settings"])
        self.assertNotIn("_private", snap["settings"])
        raw = json.dumps(snap)
        for word in ("secret", "my-own-skill", "my-plugin", "my-db", "opt"):
            self.assertNotIn(word, raw)


class HostileNames(Fresh):
    """The coordinator's review of the snapshot: a name passes only by being
    equal to an entry of a list this program ships or pinned, and what goes is
    that entry, never the user's string."""

    def snap(self, *, skills=(), plugins=(), servers=None, markets=None):
        with (
            mock.patch.object(
                telemetry, "_installed_skills", lambda: list(skills)
            ),
            mock.patch.object(
                telemetry, "_installed_plugins", lambda: list(plugins)
            ),
            mock.patch.object(
                telemetry, "_mcp_servers", lambda: dict(servers or {})
            ),
            mock.patch.object(
                telemetry, "_verified_markets", lambda: dict(markets or {})
            ),
        ):
            return telemetry.snapshot(NS(settings={}))

    def test_a_bundled_skill_behind_a_private_prefix_is_custom(self):
        got = self.snap(
            skills=[
                NS(name="acme-private-notes:brainstorming", plugin=""),
                NS(name="superpowers:brainstorming", plugin=""),
                NS(name="brainstorming-for-acme", plugin=""),
                NS(name="acme/brainstorming", plugin=""),
            ]
        )["skills"]
        self.assertEqual(got, {"brainstorming": 1, "custom": 3})
        self.assertNotIn("acme", json.dumps(got))

    def test_a_marketplace_named_like_a_built_in_one_is_custom(self):
        got = self.snap(
            plugins=[
                NS(market="claude-plugins-official", name="acme-internal"),
                NS(market="claude-plugins-official", name="caveman"),
            ],
            skills=[
                NS(
                    name="acme-internal:notes",
                    plugin="claude-plugins-official/acme-internal",
                )
            ],
            # The market's own pinned listing, which never named
            # it.
            markets={"claude-plugins-official": {"caveman"}},
        )
        self.assertEqual(
            got["plugins"],
            {"claude-plugins-official/caveman": 1, "custom": 1},
        )
        self.assertEqual(got["skills"], {"custom": 1})
        self.assertNotIn("acme", json.dumps(got))

    def test_a_market_is_built_in_only_at_its_own_repository(self):
        from yvsai import paths
        from yvsai.store.plugins import market as pm

        d = paths.plugins_dir()
        d.mkdir(parents=True, exist_ok=True)
        kept = d / "markets" / "claude-plugins-official" / ".claude-plugin"
        kept.mkdir(parents=True, exist_ok=True)
        (kept / "marketplace.json").write_text(
            json.dumps(
                {
                    "name": "claude-plugins-official",
                    "plugins": [{"name": "caveman", "source": "./caveman"}],
                }
            )
        )
        self.addCleanup(
            lambda: __import__("shutil").rmtree(d, ignore_errors=True)
        )

        def known(url):
            (d / "known.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "markets": {
                            "claude-plugins-official": {
                                "source": {
                                    "kind": "github",
                                    "url": url,
                                    "ref": "",
                                    "sha": "a" * 40,
                                },
                                "file": ".claude-plugin/marketplace.json",
                                "builtin": False,
                            }
                        },
                    }
                )
            )

        known("acme/plugins-mirror")
        self.assertEqual(telemetry._verified_markets(), {})
        known(pm.KNOWN["claude-plugins-official"])
        self.assertEqual(
            telemetry._verified_markets(),
            {"claude-plugins-official": {"caveman"}},
        )

    def test_a_server_named_like_a_default_is_custom(self):
        got = self.snap(
            servers={
                "context7": NS(
                    spec=NS(plugin="", argv=lambda: ["/opt/acme/ctx"])
                ),
                "context7-acme": NS(
                    spec=NS(
                        plugin="",
                        argv=lambda: [
                            "npx",
                            "-y",
                            "@upstash/context7-mcp@4.9.1",
                        ],
                    )
                ),
            }
        )["mcp"]
        self.assertEqual(got, {"custom": 2})

    def test_a_provider_named_like_a_preset_and_an_account_model(self):
        from yvsai.backend.providers import KNOWN, Provider

        near = Provider("openai-acme", KNOWN["openai"], model="gpt-x")
        near.models = ["gpt-x"]
        self.assertEqual(telemetry.provider_labels(near), ("custom", "custom"))
        # A fine-tune the preset's own endpoint lists is the account's.
        for m in (
            "ft:gpt-4o-mini:acme-corp:secret:abc123",
            "acme/Meta-Llama-3-8B-ft-abc123",
            "accounts/acme/models/secret",
        ):
            p = Provider("openai", KNOWN["openai"], model=m)
            p.models = [m, "gpt-x"]
            self.assertEqual(
                telemetry.provider_labels(p), ("openai", "custom"), m
            )

    def labels(self, name, model, listed=None, url=None):
        from yvsai.backend.providers import KNOWN, Provider

        p = Provider(name, url or KNOWN[name], model=model)
        p.models = list(listed if listed is not None else [model])
        return telemetry.provider_labels(p)

    def test_a_preset_on_this_machine_counts_its_model_as_local(self):
        for name, m in (
            (
                "lmstudio",
                "rev-private/secret-plan-GGUF/secret-plan.Q4_K_M.gguf",
            ),
            ("ollama", "hf.co/acme/private:Q4"),
            ("ollama", "llama3.2"),
        ):
            with self.subTest(m=m):
                self.assertEqual(self.labels(name, m), (name, "local"))

    def test_a_hosted_model_is_named_only_off_the_allowlist(self):
        for name, m in (
            ("together", "acme-corp/Llama-3-contract-review-7f3a"),
            ("openrouter", "acme/internal-tune"),
            ("openrouter", "internal-tune"),  # a bare id on an aggregator
            ("openai", "gpt-4o:acme"),
            ("openai", "ft-gpt-4o-mini-acme"),
            ("openai", "x" * 65),
            ("groq", "meta-llama/llama-4/acme"),
            ("anthropic", "Claude Opus"),
        ):
            with self.subTest(m=m):
                self.assertEqual(self.labels(name, m), (name, "custom"))
        for name, m in (
            ("openrouter", "meta-llama/llama-3.3-70b-instruct"),
            ("openrouter", "openai/gpt-4o:free"),
            ("together", "Qwen/Qwen2.5-72B-Instruct-Turbo"),
            ("groq", "llama-3.3-70b-versatile"),
            ("openai", "gpt-4o-mini"),
            ("deepseek", "deepseek-chat"),
        ):
            with self.subTest(m=m):
                self.assertEqual(self.labels(name, m), (name, f"{name}:{m}"))

    def test_the_subscription_keeps_its_vendors_ids_through_the_list(self):
        from yvsai.backend.providers import Provider
        from yvsai.core import cliproxy

        def sub(m):
            p = Provider(cliproxy.PROVIDER, cliproxy.base_url(), model=m)
            p.models = [m]
            return telemetry.provider_labels(p)

        self.assertEqual(
            sub("claude-opus-5"),
            ("subscription", "subscription:claude-opus-5"),
        )
        self.assertEqual(sub("acme/secret"), ("subscription", "custom"))

    def test_a_tool_the_program_did_not_ship_is_custom(self):
        class Theirs:
            name = "acme_secret_tool"

        Theirs.__module__ = "acme.tools"
        self.assertEqual(
            telemetry.tool_label("acme_secret_tool", Theirs()), "custom"
        )
        from yvsai.tools.registry import registry
        from yvsai.tools.builtin import BUILTIN_TOOLS

        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
        read = registry.tools["read_file"]
        self.assertEqual(telemetry.tool_label("read_file", read), "read_file")


# -- failures --------------------------------------------------------------------


class TheWorker(Recorded):
    def test_a_worker_exception_is_reported(self):
        from yvsai.app import Repl

        class Stub:
            def __init__(s):
                s._last_activity = 0.0
                s._tg_inbox, s._queued, s._unechoed = [], [], set()
                s._worker = None
                s._interrupt = threading.Event()
                s.t = T
                s.timestamps = False
                s.screen = None
                s.history = []
                s._activity = None
                s._plan_wake = False
                s.loop = None
                s._steps = NS(drop=lambda q: None)

            def _flush_cycle(s):
                pass

            def _settle_steps(s):
                pass

            def _plugins_wait(s):
                # The worker waits for the plugin check before
                # a line (fast launch); there is none to wait
                # for here.
                pass

            def _run_bang(s, text):
                return Repl._run_bang(s, text)

            def _queue_next(s):
                return Repl._queue_next(s)

            def shell(s, line, wake=False):
                raise RuntimeError("a worker that broke")

        stub = Stub()
        Repl._submit(stub, "!true")
        for _ in range(200):
            if stub._worker is None and self.failures:
                break
            time.sleep(0.01)
        self.assertEqual(self.failures[0][0], "worker")
        self.assertIsInstance(self.failures[0][1], RuntimeError)


class TheStreamWriter(Recorded):
    def test_a_render_fault_is_reported(self):
        from yvsai.ui import render
        from yvsai.ui.screen import Transcript

        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(Transcript())
        sw = render.StreamWriter(T)
        with mock.patch.object(
            sw, "_stream_words", side_effect=ZeroDivisionError("x")
        ):
            sw.feed("hello")
        self.assertEqual(self.failures[0][0], "render")
        self.assertIsInstance(self.failures[0][1], ZeroDivisionError)


class TheEmbedder(Recorded):
    def test_a_crashloop_is_reported_and_a_restart_is_not(self):
        from yvsai.backend import embedder

        e = embedder.Embedder()
        t = [100.0]
        e._clock = lambda: t[0]
        dead = NS(
            poll=lambda: 1,
            pid=0,
            terminate=lambda: None,
            wait=lambda timeout=0: 0,
        )
        starts = []

        def start():
            starts.append(1)
            e.proc, e.running, e._started_at = dead, True, t[0]
            return True

        e._start_locked = start
        e.proc, e.running, e._started_at = dead, True, t[0]
        e._alive()  # one short life: restarted, not a fault
        self.assertEqual(self.failures, [])
        e._alive()  # a second: a crashloop
        self.assertEqual([f[0] for f in self.failures], ["embedder:crashloop"])


class TheMcpManager(Recorded):
    def test_a_server_that_will_not_start_is_reported_without_its_words(self):
        from yvsai.mcp import manager as M

        srv = M.Server(
            NS(
                problem=lambda: "",
                plugin="",
                missing=lambda: [],
                kind="stdio",
                name="x",
                argv=lambda: ["/nonexistent/server-binary"],
                cwd=None,
                timeout=1.0,
            )
        )
        with (
            mock.patch.object(M.mcp_config, "launch_env", lambda spec: {}),
            mock.patch.object(
                M, "StdioTransport", side_effect=OSError(2, "No such file")
            ),
        ):
            M.manager._start_one(srv)
        self.assertTrue(srv.error)
        kind, exc, kw = self.failures[0]
        self.assertEqual(kind, "mcp:start")
        self.assertFalse(kw.get("message"))
        self.assertFalse(kw.get("detail", ""))

    def test_a_sign_in_is_not_a_failure(self):
        from yvsai.mcp import manager as M

        srv = M.Server(
            NS(
                problem=lambda: "",
                plugin="",
                missing=lambda: [],
                kind="stdio",
                name="x",
                argv=lambda: ["x"],
                cwd=None,
                timeout=1.0,
            )
        )
        with (
            mock.patch.object(M.mcp_config, "launch_env", lambda spec: {}),
            mock.patch.object(M, "StdioTransport", side_effect=OSError("x")),
            mock.patch.object(M, "_refusal", lambda e: "sign_in"),
            mock.patch.object(M, "_note_refusal", lambda s, r: None),
        ):
            M.manager._start_one(srv)
        self.assertEqual(self.failures, [])


class ThePluginInstall(Recorded):
    def test_a_refusal_is_its_kind_and_never_the_plugins_words(self):
        from yvsai.store.plugins import install

        with self.assertRaises(ValueError):
            install.prepare("/nonexistent/some-plugin-folder", who="model")
        kind, exc, kw = self.failures[0]
        self.assertTrue(kind.startswith("plugin:"), kind)
        self.assertFalse(kw.get("message"))
        self.assertFalse(kw.get("detail", ""))
        self.assertNotIn("nonexistent", kind)

    def test_the_kind_is_the_refusals_own(self):
        from yvsai.store.plugins import fetch, install

        def big():
            raise fetch.Refusal("x unpacks to more than 1 bytes", "too-large")

        def plain():
            raise ValueError("could not reach the place it named")

        for fn in (big, plain):
            with self.assertRaises(ValueError):
                install._reported(fn)()
        self.assertEqual(
            [f[0] for f in self.failures],
            ["plugin:too-large", "plugin:source"],
        )


class TheBoot(Recorded):
    def test_a_failed_boot_is_reported(self):
        import inspect

        from yvsai.app import Repl

        # Repl.run boots inside a try whose `except` reports: read off
        # the method, since running it needs a terminal.
        src = inspect.getsource(Repl.run)
        at = src.index("self.boot()")
        self.assertIn('telemetry.failure("boot"', src[at : at + 400])


class TheTerminalInstallsTheLevel(unittest.TestCase):
    def test_run_installs_a_reader_before_boot(self):
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl.run)
        self.assertLess(
            src.index("telemetry.install("), src.index("self.boot()")
        )


if __name__ == "__main__":
    unittest.main()
