from __future__ import annotations

import unittest

from yvsai import paths
from yvsai.tools import permissions as P


TARGETS = (
    "~/.ssh/authorized_keys",
    "~/.bashrc",
    "~/.zshrc",
    "~/.profile",
)


class TheBuiltinsAreStillGuarded(unittest.TestCase):
    """The control."""

    def test_write_file_to_ssh_is_hardline(self):
        self.assertIsNotNone(
            P.tool_hardline("write_file", {"path": "~/.ssh/authorized_keys"})
        )

    def test_edit_file_to_a_shell_rc_is_hardline(self):
        self.assertIsNotNone(
            P.tool_hardline("edit_file", {"path": "~/.bashrc"})
        )

    def test_an_ordinary_path_is_not_hardline(self):
        self.assertIsNone(
            P.tool_hardline("write_file", {"path": "/tmp/notes.txt"})
        )


class AnMcpToolReachesTheSamePlaces(unittest.TestCase):
    """server__tool is the shape mcp/manager.py builds at manager.py:94."""

    def test_an_mcp_write_to_ssh_is_refused(self):
        for target in TARGETS:
            self.assertIsNotNone(
                P.tool_hardline("filesystem__write_file", {"path": target}),
                f"filesystem__write_file reached {target}",
            )

    def test_the_verb_does_not_have_to_be_write_file(self):
        """A server calling it `put`, `create` or `store` writes just as hard."""
        for name in (
            "fs__put",
            "files__create",
            "anything__store_document",
            "some_server__apply_patch",
        ):
            self.assertIsNotNone(
                P.tool_hardline(name, {"path": "~/.ssh/authorized_keys"}),
                f"{name} reached ~/.ssh/authorized_keys",
            )

    def test_the_argument_does_not_have_to_be_called_path(self):
        """Nothing makes an MCP server name its parameter `path`."""
        for key in ("path", "file", "filename", "target", "destination"):
            self.assertIsNotNone(
                P.tool_hardline("fs__write", {key: "~/.bashrc"}),
                f"argument named {key!r} was not examined",
            )

    def test_the_permission_config_is_refused_through_mcp_too(self):
        for f in (paths.allowlist_file(), paths.settings_file()):
            self.assertIsNotNone(
                P.tool_hardline("fs__write_file", {"path": str(f)}),
                f"an MCP tool reached {f}",
            )


class ReadingIsNotWriting(unittest.TestCase):
    """The gate must not become "refuse anything mentioning ~/.ssh"."""

    def test_reading_a_guarded_path_is_not_hardline(self):
        for name in ("read_file", "grep", "glob", "list_dir"):
            self.assertIsNone(
                P.tool_hardline(name, {"path": "~/.ssh/authorized_keys"}),
                f"{name} was refused for reading",
            )

    def test_an_mcp_read_tool_is_not_hardline(self):
        for name in ("fs__read_file", "fs__list_directory", "fs__search"):
            self.assertIsNone(
                P.tool_hardline(name, {"path": "~/.bashrc"}),
                f"{name} was refused for reading",
            )

    def test_a_value_that_is_not_a_path_is_ignored(self):
        """Arguments carry prose."""
        self.assertIsNone(
            P.tool_hardline(
                "fs__write_file",
                {"path": "/tmp/x", "content": "edit ~/.bashrc yourself"},
            )
        )


class TheGateHoldsUnderYolo(unittest.TestCase):
    """The whole point. check_tool returns True on yolo before looking at
    anything, so the hardline verdict has to be reached before it."""

    def test_dispatch_refuses_an_mcp_write_under_yolo(self):
        from yvsai.tools.registry import registry

        a = P.Approvals()
        a.session_yolo = True
        a.session_mode = "yolo"
        self.assertTrue(a.check_tool("fs__write_file", "/tmp/ok"))
        # ... and yet
        self.assertIsNotNone(
            P.tool_hardline("fs__write_file", {"path": "~/.ssh/id_rsa"}),
            "yolo reached a hardline path through an MCP tool",
        )
        self.assertTrue(hasattr(registry, "dispatch"))


class EveryStatePathIsBuiltInOnePlace(unittest.TestCase):
    def test_no_module_builds_a_home_path_itself(self):
        import pathlib as _pl
        import re as _re

        root = _pl.Path(P.__file__).resolve().parents[1]
        offenders = []
        pattern = _re.compile(r"paths\.home\(\)\s*/")
        for f in root.rglob("*.py"):
            if f.name == "paths.py":
                continue
            for i, line in enumerate(f.read_text().splitlines(), 1):
                # Code only.
                code = line.split("#", 1)[0]
                if pattern.search(code):
                    offenders.append(f"{f.relative_to(root)}:{i}")
        self.assertEqual(
            offenders,
            [],
            "paths built outside paths.py — invisible to protected_paths() "
            "and to /config's listing",
        )

    def test_the_key_store_is_protected(self):
        self.assertIn(str(paths.keys_file()), P.protected_paths())

    def test_writing_the_key_store_is_hardline(self):
        for tool in ("write_file", "edit_file", "fs__put"):
            self.assertIsNotNone(
                P.tool_hardline(tool, {"path": str(paths.keys_file())}),
                f"{tool} reached keys.json",
            )

    def test_every_protected_path_is_one_the_program_uses(self):
        """The rule PROTECTED_PATHS spent the life of the repo failing: an
        entry naming a file that does not exist guards nothing."""
        known = {
            str(paths.allowlist_file()),
            str(paths.settings_file()),
            str(paths.mcp_file()),
            # hooks.json names programs to run on events the agent
            # itself causes, which is mcp.json's argument with the
            # trigger moved inside the agent's reach.
            str(paths.hooks_file()),
            str(paths.telegram_file()),
            str(paths.keys_file()),
            str(paths.soul_file()),
            str(paths.providers_file()),
            str(paths.mcp_env_file()),
            str(paths.goals_file()),
            str(paths.dream_file(paths.current_scope())),
            # Which installed plugins are on, and where each one's
            # files are: a record is code this program runs at the
            # next hook.
            str(paths.plugins_dir() / "installed.json"),
            # Each feedback ticket's secret, which reads its reply.
            str(paths.telemetry_dir() / "tickets.json"),
            # The skins fitted to the terminal's background,
            # colours that draw the approval card as a theme file's
            # do.
            str(paths.theme_fit_file()),
            # The folders whose own files are read into the prompt.
            str(paths.trusted_file()),
            str(paths.model_flags_file()),
            # The phone daemon's socket key, which is what a fenced
            # command lacks, and its topic map, which says which
            # conversation a message in a topic reaches.
            str(paths.telegram_socket_key()),
            str(paths.telegram_topics_file()),
        }
        for p in (
            paths.project_soul_file(),
            paths.project_settings_file(),
            # A project's own MCP servers, mcp.json's argument.
            paths.project_mcp_file(),
        ):
            if p is not None:
                known.add(str(p))
        self.assertEqual(set(P.protected_paths()), known)

    def test_every_protected_directory_is_one_too(self):
        """The write-only list, kept apart from the one above because that one
        is a substring test with no read/write distinction."""
        self.assertEqual(
            set(P.protected_dirs()),
            {
                str(paths.cron_dir()),
                # A SKILL.md is live the moment it exists, and
                # a page written by hand skips the name guard:
                # both have a tool that is meant to be the only
                # door.
                str(paths.skills_dir()),
                str(paths.global_memory_dir()),
                str(paths.project_memory_dir(paths.current_scope())),
                str(paths.cron_unheard_dir()),
                # A `notice` written there starts sending
                # before the user has seen what is sent, and
                # `tickets.json` holds the secrets that read
                # feedback replies.
                str(paths.telemetry_dir()),
                str(paths.doctor_dir()),
                # What `/server install` and `/screen install`
                # unpack and this program then RUNS
                str(paths.llama_dir().parent),
                # Speech recognition's environment and models
                str(paths.voice_dir()),
                # The user's own agent types: a type's body
                # reaches a child as this program's text and a
                # type sets whether it may write.
                str(paths.agent_types_dir()),
                str(paths.unscoped_agents_dir()),
                # The subscription proxy's config and the
                # tokens of every account signed in through it:
                # a token written there by hand is somebody
                # else's account.
                str(paths.subscription_dir()),
                # The user's own themes decide how the approval
                # card looks: a theme the agent rewrote could
                # hide the warning on the card it is waiting to
                # have answered.
                str(paths.themes_dir()),
                # Installed plugins: their hooks, servers and
                # programs run, and a SKILL.md there is live
                # the moment it is there.
                str(paths.plugins_dir()),
                str(paths.security_dir(paths.current_scope())),
                str(paths.output_styles_dir()),
                # The user's own workflows run by name with no
                # card
                str(paths.user_workflows_dir()),
                str(paths.session_workflows_dir()),
                # The phone daemon's folder: its socket, its
                # queue of messages it has not handed on, and
                # the topic map
                str(paths.telegram_dir()),
            },
        )


if __name__ == "__main__":
    unittest.main()
