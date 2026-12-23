"""The model's own way to add an MCP server, and it always asks."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.mcp import config as mcp_config  # noqa: E402
from yvsai.mcp import recipe  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "mcp_registry"
FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")
C7 = "io.github.upstash/context7"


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


class _Home(unittest.TestCase):
    def setUp(self):
        from yvsai.backend import providers as prov
        from yvsai.mcp.manager import manager
        from yvsai.tools import mcp_tools

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(_restore, os.environ.get("YVSAI_HOME"))
        os.environ["YVSAI_HOME"] = tmp.name
        saved = dict(manager.servers)
        manager.servers.clear()

        def back():
            manager.shutdown()
            manager.servers.clear()
            manager.servers.update(saved)

        self.addCleanup(back)
        self.mgr = manager
        self.keys: dict[str, str] = {}
        self.addCleanup(setattr, prov, "secrets", prov.secrets)
        prov.secrets = _Keys(self.keys)
        self.fetched: list[str] = []
        table = {
            recipe.REGISTRY + "io.github.upstash%2Fcontext7/versions/latest": (
                FIX / "context7.json"
            ).read_bytes()
        }

        def fetch(url):
            self.fetched.append(url)
            if url not in table:
                raise OSError(f"404 {url}")
            return table[url]

        self.addCleanup(setattr, recipe, "_fetch", recipe._fetch)
        recipe._fetch = fetch
        self.tool = mcp_tools.McpInstall()
        self.addCleanup(mcp_tools.forget_prepared)
        self.addCleanup(setattr, mcp_tools.McpInstall, "secret_hook", None)
        self.addCleanup(setattr, mcp_tools.McpInstall, "on_install", None)
        self.typed: list[str] = []

    def answer(self, *values):
        from yvsai.tools import mcp_tools

        queue = list(values)

        def hook(label):
            self.typed.append(label)
            return queue.pop(0) if queue else ""

        mcp_tools.McpInstall.secret_hook = staticmethod(hook)

    def as_the_fake(self):
        """Point the planned context7 recipe at the fake server, so a run
        starts something real without npm or the network."""
        from yvsai.mcp import install

        plan = self.tool._plan_for({"source": C7})
        r = plan.recipes[0]
        r.command, r.args = sys.executable, [FAKE, "modern"]
        self.addCleanup(setattr, install, "run_warm", install.run_warm)
        install.run_warm = lambda *a, **k: (0, "")
        return r

    def on_disk(self) -> dict:
        path = mcp_config.config_file()
        if not path.exists():
            return {}
        return json.loads(path.read_text())["mcpServers"]


class ItIsTheAttestedTier(unittest.TestCase):
    def setUp(self):
        from yvsai.tools import permissions as P

        self.P = P
        a = P.approvals
        self.addCleanup(setattr, a, "session_mode", a.session_mode)
        self.addCleanup(setattr, a, "session_yolo", a.session_yolo)
        a.session_mode, a.session_yolo = "yolo", True

    def test_it_asks_under_yolo(self):
        self.assertTrue(self.P.attested("mcp_install"))
        v = self.P.approvals.check_tool_verdict("mcp_install", C7)
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)

    def test_an_always_is_never_kept(self):
        a = self.P.approvals
        a.record_tool("mcp_install", C7, "always_tool")
        a.record_tool("mcp_install", C7, "session")
        self.assertFalse(a.check_tool("mcp_install", C7))

    def test_its_reason_is_its_own(self):
        why = self.P.attested("mcp_install")
        self.assertIn("MCP server", why)
        self.assertIn("unfenced", why)

    def test_it_is_not_a_read(self):
        from yvsai.tools.mcp_tools import McpInstall

        self.assertTrue(McpInstall.dangerous)
        self.assertFalse(hasattr(McpInstall, "approval_hook"))

    def test_it_takes_a_source_and_a_name_and_nothing_else(self):
        from yvsai.tools.mcp_tools import McpInstall

        props = McpInstall.parameters["properties"]
        self.assertEqual(set(props), {"source", "name", "scope"})
        self.assertEqual(props["scope"]["enum"], ["everywhere", "project"])


class TheCardIsTheRecipe(_Home):
    def test_it_names_the_pinned_command_the_record_and_the_key(self):
        card = self.tool.card({"source": C7})
        self.assertTrue(
            card.startswith("context7 → npx -y @upstash/context7-mcp@4.9.1")
        )
        self.assertIn(C7, card)
        self.assertIn("CONTEXT7_API_KEY (secret)", card)

    def test_the_header_reads_nothing_until_a_card_planned(self):
        self.assertEqual(self.tool.header({"source": C7}), C7)
        self.assertEqual(self.fetched, [])
        self.tool.card({"source": C7})
        self.assertIn("context7", self.tool.header({"source": C7}))


class ACallThatCannotInstallIsRefusedBeforeTheCard(_Home):
    def test_a_command_line(self):
        why = self.tool.unready({"source": "npx -y @upstash/context7-mcp"})
        self.assertIn("command line", why)

    def test_a_pasted_block(self):
        why = self.tool.unready({"source": '{"mcpServers": {}}'})
        self.assertIn("paste", why)

    def test_an_unknown_name(self):
        self.assertIn(
            "no server named", self.tool.unready({"source": "io.x.y/z"})
        )

    def test_a_name_already_set_up(self):
        path = mcp_config.config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"mcpServers": {"context7": {"command": "x"}}})
        )
        self.assertIn("already", self.tool.unready({"source": C7}))
        self.assertFalse(self.tool.unready({"source": C7, "name": "docs"}))

    def test_a_source_that_reads_fine_is_ready(self):
        self.assertEqual(self.tool.unready({"source": C7}), "")


class ItInstallsWhatTheCardShowed(_Home):
    def test_the_install_with_the_key_typed_by_the_person(self):
        self.tool.card({"source": C7})
        self.as_the_fake()
        self.answer("k-123")
        out = self.tool.run(source=C7)
        self.assertIn("context7 installed", out)
        self.assertEqual(len(self.typed), 1)
        self.assertIn("CONTEXT7_API_KEY", self.typed[0])
        self.assertEqual(self.keys, {"mcp.context7.CONTEXT7_API_KEY": "k-123"})
        self.assertIn("context7", self.on_disk())
        self.assertNotIn("k-123", out)

    def test_nothing_shown_is_nothing_installed(self):
        out = self.tool.run(source=C7)
        self.assertIn("nothing was shown", out)
        self.assertEqual(self.on_disk(), {})

    def test_escape_on_the_key_installs_nothing(self):
        from yvsai.ui.screen import CANCELLED

        self.tool.card({"source": C7})
        self.as_the_fake()
        self.answer(CANCELLED)
        out = self.tool.run(source=C7)
        self.assertIn("not installed", out)
        self.assertEqual(self.on_disk(), {})

    def test_with_nobody_to_type_a_key_it_says_so_and_installs_without(self):
        self.tool.card({"source": C7})
        self.as_the_fake()
        out = self.tool.run(source=C7)
        self.assertIn("context7 installed", out)
        self.assertIn("/mcp token", out)
        self.assertEqual(self.keys, {})

    def test_the_session_is_told(self):
        from yvsai.tools import mcp_tools

        told = []
        mcp_tools.McpInstall.on_install = told.append
        self.tool.card({"source": C7})
        self.as_the_fake()
        self.answer("")
        self.tool.run(source=C7)
        self.assertEqual(told, ["context7"])


class TheRefusalForTheFileNamesTheDoor(unittest.TestCase):
    def test_a_write_to_mcp_json_names_mcp_install(self):
        from yvsai import paths
        from yvsai.tools import permissions as P

        said = P.writing_here_is_hardline(str(paths.mcp_file()))
        self.assertIn("mcp_install", said)

    def test_a_shell_write_too(self):
        from yvsai import paths
        from yvsai.tools import permissions as P

        v = P.approvals.check(f"echo '{{}}' > {paths.mcp_file()}")
        self.assertFalse(v.allowed)
        self.assertIn("mcp_install", v.reason)

    def test_the_other_config_files_keep_theirs(self):
        from yvsai import paths
        from yvsai.tools import permissions as P

        said = P.writing_here_is_hardline(str(paths.settings_file()))
        self.assertNotIn("mcp_install", said)


class TheModelIsToldWhereTheDoorIs(unittest.TestCase):
    def test_harness_names_it(self):
        from yvsai.core.params import HARNESS

        self.assertIn("mcp_install", HARNESS)

    def test_it_is_a_built_in_tool(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS

        self.assertIn("mcp_install", {t.name for t in BUILTIN_TOOLS})


class ALauncherThatIsNotHereIsSaidBeforeTheCard(_Home):
    def test_unready_names_the_fix(self):
        from yvsai.mcp import config as cfg

        self.addCleanup(setattr, cfg.shutil, "which", cfg.shutil.which)
        real = cfg.shutil.which
        cfg.shutil.which = lambda c, *a, **k: None if c == "npx" else real(c)
        why = self.tool.unready({"source": C7})
        self.assertIn("npx is not on PATH", why)
        self.assertIn("Node.js", why)


class ARemoteThatRefusesTheCredentials(_Home):
    """The tool's half of the typed refusal: with a user at the terminal it
    asks for a token once and tries again; with none, it names the command that
    will."""

    def setUp(self):
        super().setUp()
        import threading
        from http.server import ThreadingHTTPServer

        from tests.test_mcp_command_install import _guarded

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _guarded("good"))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        url = f"http://127.0.0.1:{self.srv.server_address[1]}/mcp"
        plan = recipe.Plan(
            recipes=[
                recipe.Recipe(
                    name="remote", kind="http", url=url, source="url"
                )
            ]
        )
        from yvsai.tools import mcp_tools

        mcp_tools._PREPARED[("https://x/mcp", "")] = (
            __import__("time").monotonic(),
            plan,
        )

    def test_asked_and_installed(self):
        self.answer("good")
        out = self.tool.run(source="https://x/mcp")
        self.assertIn("remote installed", out)
        self.assertIn("token", self.typed[0])
        self.assertEqual(self.keys, {"mcp.remote": "good"})

    def test_with_nobody_there_it_names_the_command(self):
        out = self.tool.run(source="https://x/mcp")
        self.assertIn("not installed", out)
        self.assertIn("/mcp install https://x/mcp", out)
        self.assertEqual(self.on_disk(), {})


if __name__ == "__main__":
    unittest.main()
