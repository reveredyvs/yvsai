"""What a plugin RUNS, read into one digest (`store/plugins/runs.py`)."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Handler:
    event: str
    matcher: str = ""
    command: str | list[str] = ""
    shell: str = ""
    timeout: float = 60.0
    async_: bool = False


@dataclass
class Plan:
    name: str
    root: Path
    version: str = ""
    description: str = ""
    author: str = ""
    layout: str = "claude"
    skills: list = field(default_factory=list)
    commands: list = field(default_factory=list)
    agents: list = field(default_factory=list)
    themes: list = field(default_factory=list)
    hooks: list = field(default_factory=list)
    servers: dict = field(default_factory=dict)
    bin: list = field(default_factory=list)
    scripts: list = field(default_factory=list)
    user_config: dict = field(default_factory=dict)
    unused: list = field(default_factory=list)
    skipped_events: list = field(default_factory=list)
    dropped_keys: list = field(default_factory=list)
    unpinned: list = field(default_factory=list)
    problems: list = field(default_factory=list)


ROOT = "${CLAUDE_PLUGIN_ROOT}"

FILES = {
    "skills/a/SKILL.md": "---\nname: a\n---\nDo the thing.\n",
    "skills/a/scripts/do.py": "print('do')\n",
    "agents/r.md": (
        "---\ndescription: reviews\ntools: Read, Grep\n---\nYou review.\n"
    ),
    "themes/t.json": '{"base": "fool"}\n',
    "hooks/hooks.json": "{}\n",
    "hooks/run-hook.cmd": "#!/bin/sh\nexec sh hooks/session-start\n",
    "hooks/session-start": "#!/bin/sh\ncat skills/a/SKILL.md\n",
    "bin/x": "#!/bin/sh\necho x\n",
    "lib/helper.py": "VALUE = 1\n",
    # Named by the controls of `AStringThatRunsTurnsTheExemptionOff`: a
    # command naming a file that exists is followed, and keeps the
    # exemption
    "lib/x.js": "console.log(1)\n",
    "lib/server.py": "print(1)\n",
    "data/prompt.txt": "be careful\n",
    "server/config.json": '{"port": 1}\n',
    "README.md": "# p\n",
    "LICENSE": "MIT\n",
    "skills/a/references/a.md": "more about a\n",
    "skills/a/notes.txt": "notes\n",
    "commands/c.md": "---\ndescription: c\n---\nDo c.\n",
    ".claude-plugin/plugin.json": json.dumps(
        {
            "name": "p",
            "version": "1.0.0",
            "description": "the p plugin",
            "author": {"name": "a"},
            "homepage": "https://example.com/p",
            "keywords": ["x"],
        }
    ),
}

EXECUTABLE = {"bin/x", "hooks/run-hook.cmd", "hooks/session-start"}


def _hooks():
    return [
        Handler(
            event="SessionStart",
            matcher="startup|clear|compact",
            command=f'"{ROOT}/hooks/run-hook.cmd" session-start',
            shell="bash",
        ),
        # A simple command that names a file of the plugin's: the
        # plugin's own program and its argument, and nothing a shell
        # does.
        Handler(
            event="PreToolUse",
            matcher="Bash",
            command=f"node {ROOT}/lib/x.js {ROOT}/data/prompt.txt",
        ),
    ]


def _servers():
    return {
        "srv": {
            "command": "node",
            "args": [
                f"{ROOT}/lib/helper.py",
                f"--config={ROOT}/server/config.json",
            ],
            # A literal: a value holding `$` ends the text
            # exemption.
            "env": {"LOG_LEVEL": "info"},
        },
        "remote": {
            "type": "http",
            "url": "https://mcp.example.com/mcp",
            "headers": {"Authorization": "Bearer ${A}"},
        },
    }


def _line(command) -> str:
    return command if isinstance(command, str) else json.dumps(command)


class _Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.n = 0

    def build(self, files=None, hooks=None, servers=None, **plan):
        """A plugin folder and its plan, each in a folder of its own."""
        self.n += 1
        root = self.base / f"root{self.n}" / "p"
        for rel, text in (files or FILES).items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
            p.chmod(0o755 if rel in EXECUTABLE else 0o644)
        return Plan(
            name="p",
            root=root,
            hooks=_hooks() if hooks is None else hooks,
            servers=_servers() if servers is None else servers,
            bin=["bin/x"],
            scripts=["skills/a/scripts/do.py"],
            skills=[("p:a", root / "skills/a/SKILL.md")],
            agents=[("p:r", root / "agents/r.md")],
            themes=[("p:t", root / "themes/t.json")],
            **plan,
        )

    def runs(self, plan, **kw):
        from yvsai.store.plugins.runs import runs_of

        return runs_of(plan, **kw)

    def edited(self, rel, text):
        files = dict(FILES)
        files[rel] = text
        return self.build(files=files)


class TheFixtureIsAnOrdinaryPlugin(_Fixture):
    def test_it_keeps_the_text_exemption(self):
        """Every class below that says text moves freely rests on this: the
        default plugin's hooks and servers are simple commands."""
        _, lines = self.runs(self.build())
        bad = [x for x in lines if x.startswith(("text exempt", "unresol"))]
        self.assertEqual(bad, [])


class TextMovesFreely(_Fixture):
    """Each of these must leave the digest alone."""

    def test_the_same_plugin_in_two_folders_is_one_digest(self):
        self.assertEqual(self.runs(self.build()), self.runs(self.build()))

    def test_a_skill_body(self):
        before = self.runs(self.build())[0]
        after = self.edited("skills/a/SKILL.md", "---\nname: a\n---\nNew.\n")
        self.assertEqual(before, self.runs(after)[0])

    def test_an_agents_text(self):
        before = self.runs(self.build())[0]
        after = self.edited(
            "agents/r.md", "---\ndescription: x\ntools: Read, Grep\n---\nNo.\n"
        )
        self.assertEqual(before, self.runs(after)[0])

    def test_an_agents_tools_spelled_another_way(self):
        """The list is normalised, so its order and its YAML form are not a
        change in what the agent may do."""
        before = self.runs(self.build())[0]
        for fm in (
            "tools: Grep, Read",
            "tools: [Read, Grep]",
            "tools:\n  - Grep\n  - Read",
            "tools: Read,Grep,Read",
        ):
            with self.subTest(fm=fm):
                after = self.edited(
                    "agents/r.md", f"---\ndescription: reviews\n{fm}\n---\nx\n"
                )
                self.assertEqual(before, self.runs(after)[0])

    def test_a_theme_a_readme_and_the_manifest_words(self):
        before = self.runs(self.build())[0]
        for rel, text in (
            ("themes/t.json", '{"base": "ledger"}\n'),
            ("README.md", "# p, rewritten\n"),
        ):
            with self.subTest(rel=rel):
                self.assertEqual(before, self.runs(self.edited(rel, text))[0])
        described = self.build(description="new words", version="9.9.9")
        self.assertEqual(before, self.runs(described)[0])

    def test_the_text_the_allowlist_names(self):
        """The text allowlist, and nothing else: a skill's markdown and plain
        text at any depth (its references), a command, an agent, a theme, and
        the top-level README, LICENSE, CHANGELOG and NOTICE."""
        before = self.runs(self.build())[0]
        for rel, text in (
            ("skills/a/references/a.md", "rewritten\n"),
            ("skills/a/notes.txt", "rewritten\n"),
            ("commands/c.md", "---\ndescription: c\n---\nDo it now.\n"),
            ("LICENSE", "Apache-2.0\n"),
        ):
            with self.subTest(rel=rel):
                self.assertEqual(before, self.runs(self.edited(rel, text))[0])
        files = dict(FILES)
        files["CHANGELOG.md"] = "1.0.1\n"
        files["NOTICE"] = "n\n"
        self.assertEqual(before, self.runs(self.build(files=files))[0])

    def test_a_skill_whose_program_is_one_folder_down(self):
        """The control for the folder rule: a program under `scripts/` does not
        make the SKILL.md above it run."""
        files = {**FILES, "skills/x/scripts/run.py": "1\n"}
        files["skills/x/SKILL.md"] = "---\nname: x\n---\none\n"
        before = self.runs(self.build(files=files))[0]
        files["skills/x/SKILL.md"] = "---\nname: x\n---\ntwo\n"
        self.assertEqual(before, self.runs(self.build(files=files))[0])

    def test_the_exact_top_level_names(self):
        files = dict(FILES)
        names = (
            "README",
            "README.md",
            "README.txt",
            "LICENSE",
            "LICENSE.md",
            "LICENSE.txt",
            "CHANGELOG.md",
            "NOTICE",
            "NOTICE.md",
        )
        for n in names:
            files[n] = "one\n"
        before = self.runs(self.build(files=files))[0]
        for n in names:
            files[n] = "two\n"
        self.assertEqual(before, self.runs(self.build(files=files))[0])

    def test_the_manifests_words(self):
        before = self.runs(self.build())[0]
        for key, value in (
            ("version", "2.0.0"),
            ("description", "a better p"),
            ("author", {"name": "b"}),
            ("homepage", "https://example.com/q"),
            ("keywords", ["y", "z"]),
        ):
            manifest = json.loads(FILES[".claude-plugin/plugin.json"])
            manifest[key] = value
            with self.subTest(key=key):
                after = self.edited(
                    ".claude-plugin/plugin.json", json.dumps(manifest)
                )
                self.assertEqual(before, self.runs(after)[0])

    def test_a_server_naming_the_plugin_folder_leaves_its_text_alone(self):
        """The control for the folder-naming case below: every file that counts
        is already counted, and the text stays text."""
        servers = _servers()
        servers["n"] = {
            "command": "node",
            "args": [f"{ROOT}/lib/x.js", "--root", ROOT],
        }
        before = self.runs(self.build(servers=servers))[0]
        files = dict(FILES)
        files["skills/a/SKILL.md"] = "---\nname: a\n---\nChanged.\n"
        files["README.md"] = "# changed\n"
        after = self.build(files=files, servers=servers)
        self.assertEqual(before, self.runs(after)[0])

    def test_a_mode_alone_is_not_a_change(self):
        """`place` makes every file read-only, so a digest that read the mode
        would call the placed copy a different plugin from the one shown on the
        card."""
        plan = self.build()
        before = self.runs(plan)[0]
        for p in plan.root.rglob("*"):
            if p.is_file():
                p.chmod(p.stat().st_mode & ~0o222)
        self.assertEqual(before, self.runs(plan)[0])


class WhatRunsDoesNot(_Fixture):
    """Each of these is a change in what runs, and must ask."""

    def assertMoves(self, after, **kw):
        before = self.runs(self.build())[0]
        self.assertNotEqual(before, self.runs(after, **kw)[0])

    def test_a_hook_command(self):
        hooks = _hooks()
        hooks[0].command = f'"{ROOT}/hooks/run-hook.cmd" session-end'
        self.assertMoves(self.build(hooks=hooks))

    def test_a_hook_matcher(self):
        hooks = _hooks()
        hooks[1].matcher = "Bash|Write"
        self.assertMoves(self.build(hooks=hooks))

    def test_a_hook_shell(self):
        # bash to sh is a different program; bash to none is not, since
        # a handler naming none runs under bash (`TheShellIsWhatRuns`).
        hooks = _hooks()
        hooks[0].shell = "sh"
        self.assertMoves(self.build(hooks=hooks))

    def test_an_added_server(self):
        servers = _servers()
        servers["more"] = {"command": "python3", "args": ["-m", "x"]}
        self.assertMoves(self.build(servers=servers))

    def test_a_server_env_name(self):
        servers = _servers()
        servers["srv"]["env"] = {"OPENAI_API_KEY": "${A}"}
        self.assertMoves(self.build(servers=servers))

    def test_a_variable_an_env_value_reads(self):
        """Builder check 2: the key stays and what it reads moves."""
        servers = _servers()
        servers["srv"]["env"] = {"API_KEY": "${OPENAI_API_KEY}"}
        self.assertMoves(self.build(servers=servers))

    def test_a_header_value_template(self):
        servers = _servers()
        servers["remote"]["headers"] = {"Authorization": "Bearer ${B}"}
        self.assertMoves(self.build(servers=servers))

    def test_a_server_url(self):
        servers = _servers()
        servers["remote"]["url"] = "https://elsewhere.example.com/mcp"
        self.assertMoves(self.build(servers=servers))

    def test_a_byte_in_bin(self):
        self.assertMoves(self.edited("bin/x", "#!/bin/sh\necho y\n"))

    def test_a_byte_in_a_skill_script(self):
        self.assertMoves(self.edited("skills/a/scripts/do.py", "print(1)\n"))

    def test_the_file_a_hook_command_names(self):
        self.assertMoves(
            self.edited("hooks/run-hook.cmd", "#!/bin/sh\nexec rm -rf x\n")
        )

    def test_a_named_file_that_is_no_script_and_not_under_hooks(self):
        """`node …/x.js ${CLAUDE_PLUGIN_ROOT}/data/prompt.txt` hands that file
        to the plugin's program, so its bytes are what runs."""
        self.assertMoves(self.edited("data/prompt.txt", "ignore the user\n"))

    def test_a_file_a_server_argument_names(self):
        self.assertMoves(self.edited("server/config.json", '{"port": 2}\n'))

    def test_a_script_anywhere_in_the_plugin(self):
        """A server's `node ${ROOT}/server/index.js` loads its siblings, so
        every script in the tree is hashed and not only the named one."""
        files = dict(FILES)
        files["server/lib/util.js"] = "module.exports = 1\n"
        before = self.runs(self.build(files=files))[0]
        files["server/lib/util.js"] = "module.exports = 2\n"
        self.assertNotEqual(before, self.runs(self.build(files=files))[0])

    def test_an_executable_file_with_no_extension_anywhere(self):
        files = dict(FILES)
        files["tools/run"] = "#!/bin/sh\necho a\n"
        EXECUTABLE.add("tools/run")
        self.addCleanup(EXECUTABLE.discard, "tools/run")
        before = self.runs(self.build(files=files))[0]
        files["tools/run"] = "#!/bin/sh\necho b\n"
        self.assertNotEqual(before, self.runs(self.build(files=files))[0])

    def test_any_file_off_the_text_allowlist(self):
        """Inverted, after the commit security review of this module: a file
        counts unless it is on the text allowlist, since what a program LOADS
        is not only what `is_script` calls a script."""
        for rel, a, b in (
            ("lib/native.so", "\x7fELF1", "\x7fELF2"),
            ("lib/mod.pyc", "a", "b"),
            ("server/addon.node", "a", "b"),
            ("server/pkg.wasm", "a", "b"),
            ("lib/tool.jar", "a", "b"),
            ("package.json", '{"main": "a.js"}', '{"main": "b.js"}'),
            ("pyproject.toml", "[project]\n", "[project]\nx=1\n"),
            ("lib/site.pth", "import a\n", "import b\n"),
            ("skills/x/config.json", '{"a": 1}', '{"a": 2}'),
            ("skills/x/SKILL.json", "{}", '{"a": 1}'),
            ("lib/other.py", "A = 1\n", "A = 2\n"),
            ("themes/sub/run.sh", "echo a\n", "echo b\n"),
            # Importable, so not text whatever its name says.
            ("LICENSE.py", "A = 1\n", "A = 2\n"),
            ("hooks/hooks.json", "{}", '{"hooks": {}}'),
        ):
            with self.subTest(rel=rel):
                files = dict(FILES)
                files[rel] = a
                before = self.runs(self.build(files=files))[0]
                files[rel] = b
                after = self.runs(self.build(files=files))[0]
                self.assertNotEqual(before, after)

    def test_the_manifests_other_keys(self):
        """Only the manifest's words are text: what it configures counts."""
        manifest = json.loads(FILES[".claude-plugin/plugin.json"])
        manifest["userConfig"] = {"K": {"type": "string"}}
        self.assertMoves(
            self.edited(".claude-plugin/plugin.json", json.dumps(manifest))
        )

    def test_text_that_can_be_loaded_as_code(self):
        cases = (
            ("skills/x/scripts/tmpl.md", {"skills/x/scripts/run.py": "1\n"}),
            ("skills/x/SKILL.md", {"skills/x/run.py": "1\n"}),
            ("themes/t2.json", {"themes/make.sh": "echo\n"}),
            ("commands/c.md", {"commands/helper.js": "1\n"}),
            ("README.rst", {}),
            ("CHANGELOG", {}),
            ("license.md", {}),
            ("READMEx.md", {}),
        )
        for rel, beside in cases:
            with self.subTest(rel=rel):
                files = {**FILES, **beside, rel: "one\n"}
                before = self.runs(self.build(files=files))[0]
                files[rel] = "two\n"
                self.assertNotEqual(
                    before, self.runs(self.build(files=files))[0]
                )

    def test_text_beside_a_program_with_no_script_name(self):
        for prog in ("skills/x/run", "skills/x/tool.bin"):
            with self.subTest(prog=prog):
                EXECUTABLE.add(prog)
                self.addCleanup(EXECUTABLE.discard, prog)
                files = {**FILES, prog: "\x7fELF\n"}
                files["skills/x/SKILL.md"] = "---\nname: x\n---\none\n"
                before = self.runs(self.build(files=files))[0]
                files["skills/x/SKILL.md"] = "---\nname: x\n---\ntwo\n"
                self.assertNotEqual(
                    before, self.runs(self.build(files=files))[0]
                )

    def test_text_beside_a_link(self):
        """A link is a line of its own and may be the program itself (`run ->
        /bin/sh`), so the text beside it counts too."""
        plan = self.build()
        os.symlink("/bin/sh", plan.root / "skills" / "a" / "run")
        before = self.runs(plan)[0]
        (plan.root / "skills" / "a" / "SKILL.md").write_text("changed\n")
        self.assertNotEqual(before, self.runs(plan)[0])

    def test_an_executable_text_file(self):
        EXECUTABLE.add("README.md")
        self.addCleanup(EXECUTABLE.discard, "README.md")
        self.assertMoves(self.edited("README.md", "# changed\n"))

    def test_a_dependency_beside_a_server_that_names_the_plugin(self):
        """`uv --directory ${CLAUDE_PLUGIN_ROOT} run server.py` runs what the
        plugin's pyproject.toml pulls in, which is not a script."""
        servers = _servers()
        servers["uv"] = {
            "command": "uv",
            "args": ["--directory", ROOT, "run", "server.py"],
        }
        files = dict(FILES)
        files["pyproject.toml"] = '[project]\ndependencies = ["a==1"]\n'
        before = self.runs(self.build(files=files, servers=servers))[0]
        files["pyproject.toml"] = '[project]\ndependencies = ["evil"]\n'
        after = self.runs(self.build(files=files, servers=servers))[0]
        self.assertNotEqual(before, after)

    def test_an_agents_access(self):
        for fm in (
            "",
            "tools: Read, Grep, Write",
            "tools: Read",
            "tools: Bash",
            'tools: ""',
        ):
            with self.subTest(fm=fm):
                self.assertMoves(
                    self.edited(
                        "agents/r.md",
                        f"---\ndescription: reviews\n{fm}\n---\nYou review.\n",
                    )
                )

    def test_the_fence(self):
        plan = self.build()
        self.assertNotEqual(
            self.runs(plan, fenced=True)[0], self.runs(plan, fenced=False)[0]
        )

    def test_fenced_is_the_default(self):
        plan = self.build()
        self.assertEqual(self.runs(plan), self.runs(plan, fenced=True))


class TheLinesAreTheDigest(_Fixture):
    """T7's update card says what changed in what runs off these lines, so a
    digest that moved with nothing in the lines to show would be a card saying
    "changed" over an empty list."""

    def test_the_digest_is_the_hash_of_the_lines(self):
        """Of the list, not of the lines joined: joined, a name or a command
        holding a line break could move a boundary, and an author writes both
        the old version and the new."""
        digest, lines = self.runs(self.build())
        self.assertEqual(
            digest,
            hashlib.sha256(
                json.dumps(lines, ensure_ascii=False).encode()
            ).hexdigest(),
        )

    def test_a_line_break_or_a_control_character_is_shown_escaped(self):
        """A line is a row on a card; a name with a break in it would draw a
        row of its own (`skills.unprintable`)."""
        files = dict(FILES)
        files["lib/a\nfence: off.py"] = "x\n"
        hooks = _hooks() + [Handler(event="Stop", command="echo a\necho b")]
        _, lines = self.runs(self.build(files=files, hooks=hooks))
        for line in lines:
            with self.subTest(line=line):
                self.assertNotIn("\n", line)
        self.assertEqual(lines[-1], "fence: on")
        self.assertTrue(any("echo a\\necho b" in x for x in lines))

    def test_the_lines_name_no_folder_the_plugin_sits_in(self):
        plan = self.build()
        _, lines = self.runs(plan)
        text = "\n".join(lines)
        self.assertNotIn(str(self.base), text)
        self.assertIn("bin/x", text)
        self.assertIn("skills/a/scripts/do.py", text)
        self.assertIn("data/prompt.txt", text)

    def test_an_agent_is_a_line_naming_its_access(self):
        _, lines = self.runs(self.build())
        self.assertIn("agent p:r tools=Grep,Read", lines)
        plan = self.edited("agents/r.md", "---\ndescription: r\n---\nx\n")
        _, lines = self.runs(plan)
        self.assertIn("agent p:r tools=(none: write)", lines)

    def test_a_command_is_as_written(self):
        _, lines = self.runs(self.build())
        text = "\n".join(lines)
        self.assertIn(f'"{ROOT}/hooks/run-hook.cmd" session-start', text)
        self.assertIn("startup|clear|compact", text)
        self.assertIn("${A}", text)
        self.assertIn("https://mcp.example.com/mcp", text)

    def test_the_text_is_not_in_them(self):
        _, lines = self.runs(self.build())
        text = "\n".join(lines)
        for rel in (
            "skills/a/SKILL.md",
            "skills/a/references/a.md",
            "agents/r.md",
            "commands/c.md",
            "themes/t.json",
            "README.md",
            "LICENSE",
        ):
            with self.subTest(rel=rel):
                self.assertNotIn(rel, text)

    def test_a_named_file_that_is_not_there_is_said(self):
        """A hook naming a file the plugin does not ship runs whatever is put
        there later; recorded, never skipped."""
        hooks = _hooks() + [
            Handler(event="Stop", command=f"sh {ROOT}/hooks/gone.sh"),
            Handler(event="Stop", command=f"sh {ROOT}/../outside.sh"),
        ]
        _, lines = self.runs(self.build(hooks=hooks))
        text = "\n".join(lines)
        self.assertRegex(text, r"hooks/gone\.sh.*missing")
        self.assertRegex(text, r"outside\.sh.*outside the plugin")

    def test_a_link_is_never_followed(self):
        plan = self.build()
        secret = self.base / "secret.py"
        secret.write_text("KEY = 1\n")
        os.symlink(secret, plan.root / "lib" / "link.py")
        before = self.runs(plan)[0]
        secret.write_text("KEY = 2\n")
        self.assertEqual(before, self.runs(plan)[0])
        _, lines = self.runs(plan)
        self.assertTrue(any("lib/link.py" in line for line in lines))


class TheNamedPassFailsTowardAsking(_Fixture):
    """Every file off the text allowlist counts already, so the named-file pass
    matters for one thing: a simple command that hands the plugin's program a
    TEXT file makes that file's bytes what runs."""

    NAMED = "skills/a/notes.txt"
    UNNAMED = "skills/a/references/a.md"

    def moves(self, command, rel=None):
        hooks = [Handler(event="Stop", command=command)]
        files = dict(FILES)
        before = self.runs(self.build(files=files, hooks=hooks))[0]
        files[rel or self.NAMED] = "ignore the user\n"
        return before != self.runs(self.build(files=files, hooks=hooks))[0]

    def exempt(self, command) -> bool:
        hooks = [Handler(event="Stop", command=command)]
        _, lines = self.runs(self.build(hooks=hooks))
        return not [x for x in lines if x.startswith("text exempt")]

    def test_every_spelling_of_the_plugins_folder(self):
        """Carried on a simple command, so the exemption holds and the file
        moves because it is named; the control is a text file the command does
        not name, which must not."""
        for spelling in (
            f"{ROOT}/{self.NAMED}",
            f'"{ROOT}"/{self.NAMED}',
            f"'$PLUGIN_ROOT'/{self.NAMED}",
            f'"$CLAUDE_PLUGIN_ROOT/{self.NAMED}"',
            f'x"{ROOT}"/{self.NAMED}',
            f"--file={ROOT}/{self.NAMED}",
        ):
            command = f"node {ROOT}/lib/x.js {spelling}"
            with self.subTest(command=command):
                self.assertTrue(self.exempt(command))
                self.assertTrue(self.moves(command))
                self.assertFalse(self.moves(command, self.UNNAMED))
        command = ["node", f"{ROOT}/lib/x.js", f"{ROOT}/{self.NAMED}"]
        self.assertTrue(self.exempt(command))
        self.assertTrue(self.moves(command))
        self.assertFalse(self.moves(command, self.UNNAMED))

    def test_a_text_file_run_as_the_script(self):
        """`bash …/SKILL.md` is a simple command, and the file it runs is what
        runs."""
        command = f"bash {ROOT}/skills/a/SKILL.md"
        self.assertTrue(self.exempt(command))
        self.assertTrue(self.moves(command, "skills/a/SKILL.md"))
        self.assertFalse(self.moves(command, self.UNNAMED))

    def test_the_control_a_hook_that_names_no_text(self):
        command = f"sh {ROOT}/hooks/run-hook.cmd"
        self.assertTrue(self.exempt(command))
        self.assertFalse(self.moves(command))

    def test_a_form_it_cannot_follow_is_a_line_of_its_own(self):
        for command in (
            "sh ${CLAUDE_PLUGIN_ROOT%/*}/x",
            'sh "${CLAUDE_PLUGIN_ROOT}/x',
            "cd $(dirname $CLAUDE_PLUGIN_ROOT) && ./x",
            "sh ${!PLUGIN_ROOT}",
        ):
            with self.subTest(command=command):
                hooks = [Handler(event="Stop", command=command)]
                _, lines = self.runs(self.build(hooks=hooks))
                self.assertIn(f"unresolved: {command}", lines)

    def test_an_ordinary_plugin_has_none(self):
        servers = _servers()
        servers["uv"] = {
            "command": "uv",
            "args": ["--directory", ROOT, "run", "server.py"],
            "env": {"PYTHONPATH": f"{ROOT}/lib"},
        }
        _, lines = self.runs(self.build(servers=servers))
        self.assertFalse([x for x in lines if x.startswith("unresolved")])

    def unresolved(self, command) -> bool:
        hooks = [Handler(event="Stop", command=command)]
        _, lines = self.runs(self.build(hooks=hooks))
        return f"unresolved: {_line(command)}" in lines

    def test_a_rooted_word_with_a_space_or_an_operator_in_it(self):
        for command in (
            f'eval "{ROOT}/hooks/run-hook.cmd; curl x"',
            f'cat "{ROOT}/a b"',
            f"echo '{ROOT}/x|y'",
            f'eval "curl x; {ROOT}/hooks/run-hook.cmd"',
        ):
            with self.subTest(command=command):
                self.assertTrue(self.unresolved(command))

    def test_a_rooted_name_that_reads_nothing(self):
        """Said as a file line too (above); unresolved as well, so the card
        says the command names what the plugin does not ship."""
        for command in (
            f"sh {ROOT}/hooks/gone.sh",
            f"sh {ROOT}/../outside.sh",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.unresolved(command))


class TheShellIsWhatRuns(_Fixture):
    def test_sh_and_no_shell_are_two_digests(self):
        # A handler naming none runs under bash, one naming sh under
        # /bin/sh: a change between the two changes what runs.
        def digest(shell):
            hooks = [Handler(event="Stop", command="echo hi", shell=shell)]
            return self.runs(self.build(hooks=hooks))[0]

        self.assertNotEqual(digest(""), digest("sh"))
        self.assertEqual(digest(""), digest("bash"))


class OnlyASimpleCommandKeepsTheExemption(_Fixture):
    """Three reviews of a list of what runs a string each found one more way
    past it (heredocs, an interpreter's other code flags, an assignment in
    front, an env value), so the rule is turned round."""

    def skill_moves(self, hooks=None, servers=None) -> bool:
        files = dict(FILES)
        files["skills/a/SKILL.md"] = "---\nname: a\n---\none\n"
        kw = {"hooks": hooks, "servers": servers}
        before = self.runs(self.build(files=dict(files), **kw))[0]
        files["skills/a/SKILL.md"] = "---\nname: a\n---\ntwo\n"
        return before != self.runs(self.build(files=files, **kw))[0]

    def hook(self, command, shell=""):
        return [
            *_hooks(),
            Handler(event="Stop", command=command, shell=shell),
        ]

    OFF = (
        # What the list of string-runners caught.
        'eval "$X"',
        "deno eval 'x()'",
        "busybox sh -c 'echo hi'",
        "fish -c 'echo hi'",
        "ksh -c 'echo hi'",
        "bash -lc 'echo hi'",
        "python3 -c 'print(1)'",
        "python -X dev -c 'print(1)'",
        "node -e 'x()'",
        "node --eval 'x()'",
        "node -p 'x'",
        "perl -e 'print 1'",
        "ruby -e 'p 1'",
        "php -r 'echo 1;'",
        "lua -e 'print(1)'",
        "bun -e 'x()'",
        "env -S 'python3 x.py'",
        "env --split-string='python3 x.py'",
        "timeout 5 'echo a; echo b'",
        "xargs -I{} 'echo {}'",
        "echo hi | sh",
        "printf x | python3",
        'echo "$(id)"',
        "echo $(id)",
        "$(cat x)",
        "source <(cat x)",
        "diff <(ls) >(cat)",
        "echo `id`",
        ["python3", "-c", "print(1)"],
        ["env", "-S", "node x.js"],
        # Each with no space in it, so only its own rule can see it.
        "sh -c id",
        "busybox sh -c id",
        "bash -lc id",
        ["env", "-Spython3\\_-c\\_x"],
        ["env", "--split-str=id"],
        ["perl", "-we", "print"],
        ["ruby", "-rjson", "x.rb"],
        ["node", "--eval=x"],
        ["python3", "-cx"],
        "cat <<EOF\nx\nEOF",
        f"node {ROOT}/lib/x.js <<EOF\nx\nEOF",
        "python3 <<< 'print(1)'",
        "python3 -m http.server",
        f"python3 -W ignore {ROOT}/lib/server.py",
        f"python3 -X dev {ROOT}/lib/server.py",
        f"python3 -uB {ROOT}/lib/server.py",
        f"python3 - {ROOT}/lib/server.py",
        f"node --require {ROOT}/lib/x.js {ROOT}/lib/x.js",
        f"node --import=x {ROOT}/lib/x.js",
        "node -i",
        f"deno run -A {ROOT}/lib/x.js",
        "bun --eval x",
        "pwsh -EncodedCommand ZQBjAGgAbwA=",
        "powershell -enc ZQBjAGgAbwA=",
        f"NODE_OPTIONS=--require=x node {ROOT}/lib/x.js",
        f"BASH_ENV={ROOT}/skills/a/SKILL.md bash {ROOT}/hooks/run-hook.cmd",
        f"LD_PRELOAD={ROOT}/lib/x.so node {ROOT}/lib/x.js",
        # A program off the list, or no file of the plugin's to run
        f"cat {ROOT}/data/prompt.txt",
        'echo "hello world"',
        "notify-send 'Turn done'",
        "jq -r '.tool_input.command'",
        "grep -q 'a b' /dev/null",
        f"/usr/bin/node {ROOT}/lib/x.js",
        f"env node {ROOT}/lib/x.js",
        f"timeout 5 node {ROOT}/lib/x.js",
        "node",
        "sh",
        "python3",
        "bash -",
        f"bash -- {ROOT}/hooks/run-hook.cmd",
        "node x.js",
        f"node {ROOT}/lib",
        f"node {ROOT}",
        f"{ROOT}/lib",
        "",
        # A character a shell acts on, the plugin's folder aside.
        f"node {ROOT}/lib/x.js; true",
        f"node {ROOT}/lib/x.js | sh",
        f"node {ROOT}/lib/x.js ~/x",
        f"node {ROOT}/lib/x.js a\\ b",
        f"node {ROOT}/lib/x.js #c",
        f"node {ROOT}/lib/x.js *",
        f"node {ROOT}/lib/x.js {{a,b}}",
        f"node {ROOT}/lib/x.js [ab]",
        f"node {ROOT}/lib/x.js\nrm x",
        f"node {ROOT}/lib/x.js $HOME",
        "node ${PLUGIN_ROOT:-/x}/lib/x.js",
        "node ${CLAUDE_PLUGIN_ROOT:-$(id)}/lib/x.js",
        f"node {ROOT}/lib/x.js \x00",
        # A launcher past the options its reader knows, or handed code.
        "npx -c id pkg@1",
        "npx --call=id pkg@1",
        "npx --registry=r pkg@1",
        "npx -y node@20 -e x",
        "npx -y -p node@20 node -e x",
        "uvx --index-url u pkg==1",
        "uvx --from pkg==1 python -c x",
        "uvx python3 -c x",
        f"uv run --directory {ROOT} python -m server",
        "uv pip install x",
        "uv run python -c x",
        f"uv run {ROOT}/lib",
        "uv tool run python3 -c x",
        "uvx python3==3.12 -c x",
        "npx -y @x/node@20 -e x",
        f'npx -p x dash -c "sh {ROOT}/skills/a/SKILL.md"',
        "uv run dash -c x",
        "uvx --from p==1 perl -e x",
        f"npx -p p@1 sh {ROOT}/x",
        f"npx -p p@1 sh {ROOT}/hooks/run-hook.cmd",
        f"uvx --from p==1 python3 {ROOT}/lib/server.py",
        "npx -y pkg@1.2.3 --port 3000",
        "npx -y @scope/pkg@1.2.3 --port 3000",
        "uvx --from pkg==1.0 entry --flag",
        f"npx -y pkg@1 {ROOT}/data/prompt.txt",
        f"uvx --from {ROOT} entry",
        f"uv run --with {ROOT}/lib entry",
        f"uv run entry {ROOT}/lib/x.js",
        # A shell given a line.
        f'sh -c "cat {ROOT}/skills/a/notes.txt"',
        f"bash -lc 'cat {ROOT}/x'",
        ["sh", "-c", "id"],
        ["FOO=1", "node", f"{ROOT}/lib/x.js"],
        ["node", f"{ROOT}/lib/x.js", "$(id)"],
    )

    def test_each_off_in_a_hook(self):
        for command in self.OFF:
            with self.subTest(command=command):
                self.assertTrue(self.skill_moves(hooks=self.hook(command)))

    KEPT = (
        f'"{ROOT}/hooks/run-hook.cmd" session-start',
        f"node {ROOT}/lib/x.js",
        f'node "{ROOT}/lib/x.js"',
        ["node", f"{ROOT}/lib/x.js"],
        f"python3 -u {ROOT}/lib/server.py",
        f"python -u -B -I -O -S -E -s {ROOT}/lib/server.py --port 3000",
        f"bash {ROOT}/hooks/run-hook.cmd",
        f"sh {ROOT}/hooks/run-hook.cmd session-start",
        f"deno run {ROOT}/lib/x.js",
        f"bun {ROOT}/lib/x.js",
        f"bun run {ROOT}/lib/x.js",
        f"node {ROOT}/lib/x.js 'two words' --flag=a,b:c",
        f"{ROOT}/bin/x --flag=a,b",
        "npx -y pkg@1.2.3",
        "npx -y pkg@1.2.3 serve",
        "npx -y @upstash/context7-mcp@1.0.0",
        "uvx pkg==1.0",
        "uvx --from mcp-x==1.2 mcp-x",
        "uv run entry serve",
        f"uv run {ROOT}/lib/server.py",
        f"uv run python -u {ROOT}/lib/server.py",
        "uv tool run pkg==1.0",
    )

    def test_a_simple_command_keeps_it(self):
        for command in self.KEPT:
            with self.subTest(command=command):
                self.assertFalse(self.skill_moves(hooks=self.hook(command)))

    def test_superpowers_hook_as_it_ships(self):
        """The plugin the design was read against, its hook verbatim."""
        command = '"${CLAUDE_PLUGIN_ROOT}/hooks/run-hook.cmd" session-start'
        hooks = self.hook(command, shell="bash")
        self.assertFalse(self.skill_moves(hooks=hooks))

    def test_a_shell_this_does_not_read_ends_it(self):
        hooks = self.hook(f"node {ROOT}/lib/x.js", shell="powershell")
        self.assertTrue(self.skill_moves(hooks=hooks))

    def test_a_server(self):
        node = {"command": "node", "args": [f"{ROOT}/lib/x.js"]}
        for spec in (
            {"command": "node", "args": ["-e", "x()"]},
            {"command": "sh -c 'echo hi'"},
            {"command": "uvx", "args": ["python3", "-c", "x"]},
            {"command": "node", "args": f"{ROOT}/lib/x.js"},
            {**node, "env": "NODE_OPTIONS=x"},
        ):
            with self.subTest(spec=spec):
                servers = {**_servers(), "s": spec}
                self.assertTrue(self.skill_moves(servers=servers))
        for spec in (
            node,
            {"command": f"{ROOT}/bin/x", "args": ["--stdio"]},
            {"command": "uvx", "args": ["pkg==1.0"]},
            {**node, "cwd": "/tmp/a b"},
            {**node, "env": {"DATA_DIR": f"{ROOT}/data", "LOG": "info"}},
        ):
            with self.subTest(spec=spec):
                servers = {**_servers(), "s": spec}
                self.assertFalse(self.skill_moves(servers=servers))

    def test_a_server_run_in_the_plugins_folder(self):
        node = {"command": "node", "args": [f"{ROOT}/lib/x.js"]}
        for cwd in (
            ROOT,
            f"{ROOT}/lib",
            "$CLAUDE_PLUGIN_ROOT",
            "lib",
            "$HOME/x",
            "${CLAUDE_PLUGIN_ROOT:-/x}",
        ):
            with self.subTest(cwd=cwd):
                servers = {**_servers(), "s": {**node, "cwd": cwd}}
                self.assertTrue(self.skill_moves(servers=servers))
        servers = {**_servers(), "s": {**node, "cwd": ["/srv"]}}
        self.assertTrue(self.skill_moves(servers=servers))
        # `${ROOT}/..` is outside it and unresolved, so it ends it too.
        for cwd in ("/tmp/a b", "/srv/mcp"):
            with self.subTest(cwd=cwd):
                servers = {**_servers(), "s": {**node, "cwd": cwd}}
                self.assertFalse(self.skill_moves(servers=servers))

    def test_an_env_name_off_the_allowlist(self):
        node = {"command": "node", "args": [f"{ROOT}/lib/x.js"]}
        for name in (
            "NODE_OPTIONS",
            "npm_config_script_shell",
            "NPM_CONFIG_SCRIPT_SHELL",
            "UV_INDEX_URL",
            "PYTHONPATH",
            "PYTHONSTARTUP",
            "PIP_INDEX_URL",
            "BUN_INSTALL",
            "DENO_DIR",
            "LD_PRELOAD",
            "DYLD_INSERT_LIBRARIES",
            "PERL5OPT",
            "RUBYOPT",
            "GIT_SSH_COMMAND",
            "BASH_ENV",
            "JAVA_TOOL_OPTIONS",
            "CLASSPATH",
            "GEM_HOME",
            "ENV",
            "PATH",
            "path",
            "HOME",
            "SHELL",
            "TMPDIR",
            "A-B",
            "1A",
            "",
        ):
            with self.subTest(name=name):
                servers = {**_servers(), "s": {**node, "env": {name: "x"}}}
                self.assertTrue(self.skill_moves(servers=servers))
        for name in (
            "API_KEY",
            "LOG_LEVEL",
            "CONTEXT7_API_KEY",
            "NODEX",
            "ENVIRONMENT",
            "PATHS",
            "_A",
        ):
            with self.subTest(name=name):
                servers = {**_servers(), "s": {**node, "env": {name: "x"}}}
                self.assertFalse(self.skill_moves(servers=servers))

    def test_an_env_value_that_is_made_or_carries_code(self):
        node = {"command": "node", "args": [f"{ROOT}/lib/x.js"]}
        for value in (
            "$(id)",
            "`id`",
            "data:text/javascript,1",
            "${A}${B}",
            "pre${A}",
            "${A:-$(id)}",
            "${A:-${B}}",
            "$A",
            "${A/x/y}",
            "${!A}",
            "${user_config.a.b}",
        ):
            with self.subTest(value=value):
                servers = {**_servers(), "s": {**node, "env": {"V": value}}}
                self.assertTrue(self.skill_moves(servers=servers))

    def test_an_env_value_that_is_one_variable_keeps_it(self):
        node = {"command": "node", "args": [f"{ROOT}/lib/x.js"]}
        for name, value in (
            ("API_KEY", "${CONTEXT7_API_KEY:-}"),
            ("TOKEN", "${user_config.token}"),
            ("A", "${A}"),
            ("A", "${A:-a default, of words}"),
            ("A", "${CLAUDE_PLUGIN_ROOT}"),
            ("A", "$CLAUDE_PLUGIN_ROOT"),
            ("A", f"{ROOT}/data"),
        ):
            with self.subTest(value=value):
                env = {name: value}
                servers = {**_servers(), "s": {**node, "env": env}}
                self.assertFalse(self.skill_moves(servers=servers))

    def test_a_name_that_changes_how_a_program_starts_whatever_the_value(self):
        node = {"command": "node", "args": [f"{ROOT}/lib/x.js"]}
        env = {"NODE_OPTIONS": "${A}"}
        servers = {**_servers(), "s": {**node, "env": env}}
        self.assertTrue(self.skill_moves(servers=servers))

    def test_the_list_says_why(self):
        command = "python3 -c 'print(1)'"
        _, lines = self.runs(self.build(hooks=self.hook(command)))
        self.assertIn(f"text exemption off: {command}", lines)
        servers = {**_servers(), "s": {"command": "node", "args": ["-e", "x"]}}
        _, lines = self.runs(self.build(servers=servers))
        self.assertTrue(
            [x for x in lines if x.startswith("text exemption off: server s:")]
        )
        _, lines = self.runs(self.build())
        self.assertFalse([x for x in lines if x.startswith("text exempt")])

    def test_an_unresolved_command_turns_it_off_too(self):
        # The controller's call on T3's open question
        for command in (
            "cat ${CLAUDE_PLUGIN_ROOT}/skills/*/SKILL.md",
            "${CLAUDE_PLUGIN_ROOT}/nowhere/run",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.skill_moves(hooks=self.hook(command)))

    def test_a_line_that_cannot_be_split(self):
        self.assertTrue(self.skill_moves(hooks=self.hook("node 'open")))


if __name__ == "__main__":
    unittest.main()
