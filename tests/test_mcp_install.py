"""Installing a recipe: the card, the download, a first start, the save."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.mcp import config as mcp_config  # noqa: E402
from yvsai.mcp import install as I  # noqa: E402
from yvsai.mcp.manager import Manager  # noqa: E402
from yvsai.mcp.recipe import Need, Recipe  # noqa: E402

FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")


def _restore(prev):
    if prev is None:
        os.environ.pop("YVSAI_HOME", None)
    else:
        os.environ["YVSAI_HOME"] = prev


def _fake(mode: str = "modern", **kw) -> Recipe:
    return Recipe(
        name="fake",
        kind="stdio",
        command=sys.executable,
        args=[FAKE, mode],
        source="command",
        **kw,
    )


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
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(_restore, os.environ.get("YVSAI_HOME"))
        os.environ["YVSAI_HOME"] = tmp.name
        self.mgr = Manager()
        self.addCleanup(self.mgr.shutdown)
        self.stored: dict[str, str] = {}
        self.ran: list[list[str]] = []
        # The keyring, in memory: install() puts a secret there and the
        # first start reads it back through the same store.
        from yvsai.backend import providers as prov

        self.addCleanup(setattr, prov, "secrets", prov.secrets)
        prov.secrets = _Keys(self.stored)

    def install(self, r, given=None, rc=0, out=""):
        def runner(argv, env, timeout):
            self.ran.append(argv)
            return rc, out

        return I.install(r, given or {}, self.mgr, runner=runner)

    def on_disk(self) -> dict:
        path = mcp_config.config_file()
        if not path.exists():
            return {}
        return json.loads(path.read_text())["mcpServers"]


class AnInstallIsAHandshake(_Home):
    def test_a_server_that_answers_is_saved_with_its_tools(self):
        got = self.install(_fake())
        self.assertTrue(got.ok, got.message)
        self.assertIn("fake", self.on_disk())
        self.assertGreater(got.tools, 0)
        self.assertIn("fake", got.message)

    def test_one_that_does_not_start_leaves_nothing(self):
        got = self.install(_fake("die"))
        self.assertFalse(got.ok)
        self.assertNotIn("fake", self.on_disk())
        self.assertNotIn("fake", self.mgr.servers)
        self.assertIn("fake", got.message)

    def test_a_name_another_terminal_set_up_is_refused(self):
        path = mcp_config.config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"mcpServers": {"fake": {"command": "x"}}}))
        got = self.install(_fake())
        self.assertFalse(got.ok)
        self.assertIn("already", got.message)
        self.assertEqual(self.on_disk()["fake"], {"command": "x"})
        self.assertEqual(self.ran, [])


class TheDownloadComesFirst(_Home):
    def test_npx_downloads_through_npm_exec(self):
        r = Recipe(
            name="c7",
            kind="stdio",
            command="npx",
            args=["-y", "@upstash/context7-mcp@4.9.1"],
        )
        self.assertEqual(
            I.warm_argv(r),
            [
                "npm",
                "exec",
                "--yes",
                "--package=@upstash/context7-mcp@4.9.1",
                "--",
                "true",
            ],
        )

    def test_an_npx_named_by_its_path_uses_the_npm_beside_it(self):
        r = Recipe(
            name="c7",
            kind="stdio",
            command="/opt/node/bin/npx",
            args=["-y", "a@1.0.0"],
        )
        self.assertEqual(I.warm_argv(r)[0], "/opt/node/bin/npm")

    def test_uvx_builds_its_environment(self):
        r = Recipe(
            name="f",
            kind="stdio",
            command="uvx",
            args=["--from", "mcp-server-fetch==2025.4.7", "mcp-server-fetch"],
        )
        self.assertEqual(
            I.warm_argv(r),
            [
                "uvx",
                "--from",
                "mcp-server-fetch==2025.4.7",
                "python",
                "-c",
                "pass",
            ],
        )

    def test_docker_pulls(self):
        r = Recipe(
            name="g",
            kind="stdio",
            command="docker",
            args=["run", "-i", "--rm", "ghcr.io/x/y:1.0"],
            image="ghcr.io/x/y:1.0",
        )
        self.assertEqual(I.warm_argv(r), ["docker", "pull", "ghcr.io/x/y:1.0"])

    def test_a_command_of_the_person_s_own_downloads_nothing(self):
        self.assertIsNone(I.warm_argv(_fake()))

    def test_a_failed_download_starts_nothing(self):
        r = _fake()
        r.command, r.args = "npx", ["-y", "nope@1.0.0"]
        got = self.install(r, rc=1, out="npm error 404 nope@1.0.0")
        self.assertFalse(got.ok)
        self.assertIn("404", got.message)
        self.assertNotIn("fake", self.mgr.servers)
        self.assertEqual(self.on_disk(), {})


class TheSecretsGoToTheStore(_Home):
    def test_a_given_secret_is_stored_and_referenced(self):
        r = _fake(needs=[Need(name="API_KEY", secret=True)])
        got = self.install(r, {"API_KEY": "s3cret"})
        self.assertTrue(got.ok, got.message)
        self.assertEqual(self.stored, {"mcp.fake.API_KEY": "s3cret"})
        self.assertEqual(
            self.on_disk()["fake"]["env"],
            {"API_KEY": "${secret:mcp.fake.API_KEY}"},
        )
        self.assertNotIn("s3cret", mcp_config.config_file().read_text())


class TheStopKeyReachesTheDownload(unittest.TestCase):
    def test_abort_ends_a_running_download(self):
        out = {}

        def go():
            out["got"] = I.run_warm(["sleep", "30"], {}, 60)

        th = threading.Thread(target=go)
        th.start()
        time.sleep(0.3)
        I.abort()
        th.join(5)
        self.assertFalse(th.is_alive())
        rc, text = out["got"]
        self.assertNotEqual(rc, 0)
        self.assertIn("stopped", text)


class TheCardSaysWhatRuns(unittest.TestCase):
    def test_a_package_server(self):
        r = Recipe(
            name="context7",
            kind="stdio",
            command="npx",
            args=["-y", "@upstash/context7-mcp@4.9.1"],
            version="4.9.1",
            source="registry",
            record="io.github.upstash/context7",
            publisher="io.github.upstash",
            repository="https://github.com/upstash/context7",
            needs=[Need(name="CONTEXT7_API_KEY", secret=True)],
            optional=[Need(name="DEBUG")],
            notes=["left out the record's launcher argument `--x`"],
        )
        card = I.card(r)
        lines = card.splitlines()
        self.assertEqual(
            lines[0], "context7 → npx -y @upstash/context7-mcp@4.9.1"
        )
        self.assertIn("io.github.upstash/context7", card)
        self.assertIn("https://github.com/upstash/context7", card)
        self.assertIn("unfenced", card)
        self.assertIn("npm exec", card)
        self.assertIn("CONTEXT7_API_KEY (secret)", card)
        self.assertIn("DEBUG", card)
        self.assertIn("`--x`", card)
        # The registry checked a namespace, not this program.
        self.assertNotIn("verified", card)

    def test_a_remote_server(self):
        r = Recipe(
            name="ex",
            kind="http",
            url="https://mcp.example.com/mcp",
            source="url",
        )
        card = I.card(r)
        self.assertEqual(
            card.splitlines()[0], "ex → https://mcp.example.com/mcp"
        )
        self.assertIn("mcp.example.com", card)
        self.assertNotIn("unfenced", card)

    def test_a_docker_server_names_what_passes_in(self):
        r = Recipe(
            name="gh",
            kind="stdio",
            command="docker",
            args=["run", "-i", "--rm", "ghcr.io/x/y:1.0"],
            image="ghcr.io/x/y:1.0",
            passes=["GH_TOKEN"],
            needs=[Need(name="GH_TOKEN", secret=True)],
        )
        self.assertIn("GH_TOKEN", I.card(r))
        self.assertIn("docker pull", I.card(r))


class AMissingLauncherSaysWhereItComesFrom(unittest.TestCase):
    def test_each_launcher_names_its_fix(self):
        for cmd, word in (
            ("npx", "Node.js"),
            ("uvx", "uv"),
            ("docker", "docker"),
        ):
            with self.subTest(cmd=cmd):
                said = mcp_config.launcher_problem(cmd, which=lambda _: None)
                self.assertIn(f"{cmd} is not on PATH", said)
                self.assertIn(word, said)

    def test_present_is_nothing(self):
        self.assertEqual(
            mcp_config.launcher_problem(
                "npx", which=lambda c: "/usr/bin/" + c
            ),
            "",
        )

    def test_a_server_s_own_problem_says_it_too(self):
        spec = mcp_config.ServerSpec(name="x", command="uvx-not-here-anywhere")
        self.assertIn("not on PATH", spec.problem())
        spec = mcp_config.ServerSpec(name="x", command="npx")
        import shutil

        if not shutil.which("npx"):
            self.assertIn("Node.js", spec.problem())


class TheNodeLauncherIsAHelperTheMachineNeeds(unittest.TestCase):
    def test_it_is_in_the_table(self):
        from yvsai.core import deps

        (need,) = [n for n in deps.NEEDS if n.key == "node"]
        self.assertEqual(need.probes, ("npx",))
        self.assertIn("nodejs", need.packages)
        self.assertIn("npx", need.why)


class TheDefaultsArePinned(unittest.TestCase):
    def test_every_npx_default_names_one_version(self):
        import re

        for name, body in mcp_config.DEFAULTS.items():
            with self.subTest(server=name):
                pkg = [a for a in body["args"] if not a.startswith("-")][0]
                self.assertRegex(pkg, r"^@?[^@]+@\d+\.\d+\.\d+$")
                self.assertFalse(re.search(r"@latest$", pkg))


if __name__ == "__main__":
    unittest.main()
