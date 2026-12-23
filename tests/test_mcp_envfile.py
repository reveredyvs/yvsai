"""One env file for every MCP server, so mcp.json holds no secrets."""

from __future__ import annotations

import os
import unittest
from tempfile import TemporaryDirectory

from yvsai.mcp import config as mcp_config

from . import sandbox_home


class LoadingTheFile(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from pathlib import Path

        self.home = Path(self.tmp.name)
        sandbox_home(self, self.home)

    def write(self, text: str):
        (self.home / "mcp.env").write_text(text)

    def test_key_value_lines_load(self):
        self.write("A=1\nB=two\n")
        self.assertEqual(mcp_config.load_env_file(), {"A": "1", "B": "two"})

    def test_a_json_value_with_equals_survives(self):
        """A cookie jar is JSON and contains '='-laden base64."""
        self.write('IG_COOKIES={"sessionid":"a=b=c","ds":"x"}\n')
        got = mcp_config.load_env_file()
        self.assertEqual(got["IG_COOKIES"], '{"sessionid":"a=b=c","ds":"x"}')

    def test_comments_and_blanks_are_ignored(self):
        self.write("# a note\n\nA=1\n   \n# another\nB=2\n")
        self.assertEqual(mcp_config.load_env_file(), {"A": "1", "B": "2"})

    def test_surrounding_quotes_are_stripped(self):
        self.write("A=\"quoted\"\nB='single'\n")
        self.assertEqual(
            mcp_config.load_env_file(), {"A": "quoted", "B": "single"}
        )

    def test_whitespace_around_the_key_is_trimmed(self):
        self.write("  A =  1\n")
        self.assertEqual(mcp_config.load_env_file(), {"A": "1"})

    def test_a_line_with_no_equals_is_skipped_not_fatal(self):
        self.write("A=1\ngarbage line\nB=2\n")
        self.assertEqual(mcp_config.load_env_file(), {"A": "1", "B": "2"})

    def test_a_missing_file_is_empty_not_an_error(self):
        self.assertEqual(mcp_config.load_env_file(), {})

    def test_an_export_prefix_is_tolerated(self):
        """People paste `export NAME=…` out of habit."""
        self.write("export A=1\n")
        self.assertEqual(mcp_config.load_env_file(), {"A": "1"})


class TheLaunchEnvironment(unittest.TestCase):
    """What a server is actually started with."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from pathlib import Path

        self.home = Path(self.tmp.name)
        sandbox_home(self, self.home)
        (self.home / "mcp.env").write_text("IG_COOKIES=jar\nSHARED=fromfile\n")

    def env_for(self, spec_env: dict) -> dict:
        spec = mcp_config.ServerSpec(name="s", command="x", env=spec_env)
        return mcp_config.launch_env(spec)

    def test_the_file_vars_are_present(self):
        self.assertEqual(self.env_for({})["IG_COOKIES"], "jar")

    def test_every_server_gets_them_without_naming_them(self):
        """The whole point: the config's env block is empty and the cookies
        still arrive."""
        env = self.env_for({})
        self.assertIn("IG_COOKIES", env)
        self.assertIn("SHARED", env)

    def test_a_per_server_value_overrides_the_file(self):
        env = self.env_for({"SHARED": "override"})
        self.assertEqual(env["SHARED"], "override")

    def test_a_secret_reference_in_the_per_server_env_still_resolves(self):
        """The old mechanism keeps working for the one server that needs it."""
        import yvsai.mcp.config as m

        orig = m.resolve
        m.resolve = lambda v: "RESOLVED" if v == "${secret:k}" else v
        self.addCleanup(setattr, m, "resolve", orig)
        env = self.env_for({"TOKEN": "${secret:k}"})
        self.assertEqual(env["TOKEN"], "RESOLVED")

    def test_the_file_does_not_leak_the_process_environment(self):
        """launch_env returns only what the server should get on top of the
        real environment."""
        os.environ["UNRELATED_XYZ"] = "1"
        self.addCleanup(os.environ.pop, "UNRELATED_XYZ", None)
        self.assertNotIn("UNRELATED_XYZ", self.env_for({}))


class TheConfigCarriesNoSecrets(unittest.TestCase):
    """mcp.json names servers; the env file holds the values."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from pathlib import Path

        sandbox_home(self, Path(self.tmp.name))

    def test_a_server_with_no_env_block_round_trips(self):
        spec = mcp_config.ServerSpec(
            name="newsfetch", command="py", args=["-m", "newsfetch"]
        )
        mcp_config.save({"newsfetch": spec})
        loaded, err = mcp_config.load()
        self.assertEqual(err, "")
        self.assertIn("newsfetch", loaded)
        self.assertEqual(loaded["newsfetch"].env, {})
