"""The models a parent can give a subagent, and the ones it cannot."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

BRIEF = {
    "role": "a careful engineer on this repository",
    "goal": "count the parsers in src/ and name each file",
    "done_when": "every parser is listed with its file",
    "report": "a list of file paths",
}


def _p(name, model="", models=()):
    from yvsai.backend.providers import Provider

    return Provider(
        name=name,
        base_url=f"https://{name}.example/v1",
        model=model,
        models=list(models),
    )


class _Home(unittest.TestCase):
    def setUp(self):
        import importlib

        from yvsai import paths

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        importlib.reload(paths)
        from yvsai.backend import providers as prov
        from yvsai.core import agents

        importlib.reload(agents)
        from yvsai.tools import agent as agent_tools

        importlib.reload(agent_tools)
        self.a = agents
        self.t = agent_tools
        self.prov = prov
        held = (prov.providers.items, prov.providers.active)
        self.addCleanup(
            lambda: (
                setattr(prov.providers, "items", held[0]),
                setattr(prov.providers, "active", held[1]),
            )
        )
        self.addCleanup(agents.set_self, agents.me())
        self.root = agents.create(goal="root", depth=0)
        agents.set_self(self.root)
        self.launched = []
        # Put back: left as the stub, every later module's real child
        # wrote `idle` and never launched (test_worktree_release, run
        # after this one).
        self.addCleanup(setattr, agents, "launch", agents.launch)
        agents.launch = lambda spec: (
            self.launched.append(spec.id)
            or agents.write_status(spec.id, state="idle")
        )

    def use(self, active, *providers):
        self.prov.providers.items = {p.name: p for p in providers}
        self.prov.providers.active = active

    def model_help(self) -> str:
        tool = self.t.AgentSpawn()
        return tool.parameters["properties"]["model"]["description"]


class TheModelParameterListsWhatThereIs(_Home):
    def test_every_listed_model_is_named_the_current_provider_first(self):
        self.use(
            "sub",
            _p("sub", "sonnet-b", ["haiku-a", "opus-c", "sonnet-b"]),
            _p("deep", "chat-x", ["chat-x", "reasoner-y"]),
        )
        said = self.model_help()
        for mid in ("haiku-a", "opus-c", "sonnet-b", "chat-x", "reasoner-y"):
            self.assertIn(mid, said)
        self.assertLess(said.index("sub"), said.index("deep"))
        self.assertLess(said.index("haiku-a"), said.index("chat-x"))

    def test_the_model_you_run_leads_its_line(self):
        self.use("sub", _p("sub", "sonnet-b", ["haiku-a", "sonnet-b"]))
        said = self.model_help()
        self.assertLess(said.index("sonnet-b"), said.index("haiku-a"))

    def test_another_provider_is_written_as_provider_model(self):
        self.use(
            "sub",
            _p("sub", "sonnet-b", ["sonnet-b"]),
            _p("deep", "", ["chat-x"]),
        )
        self.assertIn("deep:chat-x", self.model_help())

    def test_inheriting_is_still_the_advice_and_says_why(self):
        self.use("sub", _p("sub", "sonnet-b", ["sonnet-b"]))
        said = self.model_help().lower()
        self.assertIn("empty", said)
        self.assertIn("usually right", said)
        self.assertIn("runs what you run", said)

    def test_a_long_list_is_capped_with_a_count(self):
        many = [f"m{i:03d}" for i in range(100)]
        self.use("sub", _p("sub", "m050", many))
        said = self.model_help()
        shown = sum(1 for m in many if m in said)
        self.assertLess(shown, 100)
        self.assertIn(f"+{100 - shown} more", said)
        # The one you run is never what the cap cuts.
        self.assertIn("m050", said)

    def test_a_provider_with_neither_a_list_nor_a_model_is_left_out(self):
        self.use(
            "sub",
            _p("sub", "sonnet-b", ["sonnet-b"]),
            _p("hollow", "", []),
            _p("pinned", "only-one", []),
        )
        said = self.model_help()
        self.assertNotIn("hollow", said)
        self.assertIn("pinned:only-one", said)

    def test_on_the_local_server_it_says_so(self):
        self.use(None, _p("deep", "chat-x", ["chat-x"]))
        said = self.model_help()
        self.assertIn("local server", said)
        self.assertIn("deep:chat-x", said)


class TheListFollowsTheProvider(_Home):
    """Built where the tool is made, a cold point, and taken again where the
    type list is (`retype`)."""

    def register(self):
        from yvsai.tools import registry as reg_mod

        tool = self.t.AgentSpawn()
        real = reg_mod.registry.tools.get("subagent_spawn")
        reg_mod.registry.tools["subagent_spawn"] = tool
        self.addCleanup(
            lambda: (
                reg_mod.registry.tools.__setitem__("subagent_spawn", real)
                if real is not None
                else reg_mod.registry.tools.pop("subagent_spawn", None)
            )
        )
        return tool

    def test_a_switch_is_taken_at_the_next_retype(self):
        self.use("sub", _p("sub", "sonnet-b", ["sonnet-b"]))
        tool = self.register()
        self.assertNotIn("chat-x", str(tool.schema()))
        self.use("deep", _p("deep", "chat-x", ["chat-x"]))
        self.assertTrue(self.t.retype())
        self.assertIn("chat-x", str(tool.schema()))

    def test_nothing_moved_moves_nothing(self):
        self.use("sub", _p("sub", "sonnet-b", ["sonnet-b"]))
        self.register()
        self.assertFalse(self.t.retype())

    def test_a_typed_message_asks_for_it(self):
        """Pinned by source, as `livereload`'s wiring is: a model switch or a
        provider refresh is a user's act, and the message after it is the cold
        point that already pays for the new prefix."""
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl.send)
        self.assertTrue(
            "agent_tool.retype()" in src,
            "Repl.send does not take the spawn tool's lists again",
        )


class _Models:
    LISTS: list[str] = []
    ASKED: list[str] = []

    @classmethod
    def serve(cls):
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                cls.ASKED.append(self.path)
                body = json.dumps(
                    {"data": [{"id": m} for m in cls.LISTS]}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd


class ASpawnOnAModelTheEndpointLacks(_Home):
    def setUp(self):
        super().setUp()
        _Models.ASKED.clear()
        self.httpd = _Models.serve()
        self.addCleanup(self.httpd.shutdown)
        port = self.httpd.server_address[1]
        from yvsai.backend.providers import Provider

        self.sub = Provider(
            name="sub",
            base_url=f"http://127.0.0.1:{port}/v1",
            model="sonnet-b",
            models=["haiku-old-20250101", "sonnet-b"],
        )
        self.use("sub", self.sub)

    def test_a_model_it_does_not_serve_never_launches(self):
        _Models.LISTS = ["haiku-old-20250101", "sonnet-b"]
        out = self.t.AgentSpawn().run(**BRIEF, model="haiku-old")
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("haiku-old-20250101", out)
        self.assertEqual(self.launched, [])
        self.assertEqual(self.a.children_of(self.root.id), [])
        self.assertEqual(_Models.ASKED, ["/v1/models"])

    def test_one_it_has_shipped_since_the_list_was_saved_launches(self):
        _Models.LISTS = ["haiku-old-20250101", "haiku-new", "sonnet-b"]
        out = self.t.AgentSpawn().run(**BRIEF, model="haiku-new")
        self.assertTrue(self.launched, out)
        self.assertEqual(
            self.a.read_spec(self.launched[-1]).model, "haiku-new"
        )
        self.assertIn("haiku-new", self.sub.models)

    def test_inheriting_asks_the_endpoint_nothing(self):
        self.t.AgentSpawn().run(**BRIEF)
        self.assertTrue(self.launched)
        self.assertEqual(_Models.ASKED, [])

    def test_a_type_s_model_is_held_to_the_list_too(self):
        """A type of the user's own naming a model the endpoint lacks: refused
        with where the name came from, since the way out is a model passed on
        the call, which outranks the type's."""
        from yvsai import paths
        from yvsai.store import agent_types

        d = paths.agent_types_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / "cheap.md").write_text(
            "---\nname: cheap\ndescription: does small things\n"
            "access: write\nmodel: haiku-old\n---\n\nYou are cheap.\n"
        )
        agent_types.reload()
        self.addCleanup(agent_types.reload)
        _Models.LISTS = ["haiku-old-20250101", "sonnet-b"]
        out = self.t.AgentSpawn().run(**BRIEF, type="cheap")
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("cheap", out)
        self.assertEqual(self.launched, [])

    def test_the_parameter_says_so(self):
        self.assertIn("refused", self.model_help())

    def test_the_terminal_keeps_the_list_it_was_given(self):
        from yvsai import paths

        _Models.LISTS = ["haiku-new", "sonnet-b"]
        self.assertTrue(self.t.refetch_models(self.sub))
        self.assertIn("haiku-new", paths.providers_file().read_text())

    def test_a_child_keeps_it_in_memory_and_writes_no_file(self):
        """A child's copy of the providers file is the one it started with;
        saved, it would write that over the terminal's changes."""
        from yvsai import paths

        kid = self.a.create(goal="kid", parent=self.root.id, depth=1)
        self.a.set_self(kid)
        _Models.LISTS = ["haiku-new", "sonnet-b"]
        self.assertTrue(self.t.refetch_models(self.sub))
        self.assertIn("haiku-new", self.sub.models)
        self.assertFalse(paths.providers_file().exists())


if __name__ == "__main__":
    unittest.main()
