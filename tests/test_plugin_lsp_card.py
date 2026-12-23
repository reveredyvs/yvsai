"""A plugin's language servers on its install card."""

from __future__ import annotations

import re
import unittest

from tests.plugin_fixtures import Home
from tests.test_plugin_command import _Cmd


def lsp_plugin(name: str = "p") -> dict:
    return {
        ".claude-plugin/plugin.json": {"name": name, "version": "1.0.0"},
        ".lsp.json": {
            "go": {
                "command": "${CLAUDE_PLUGIN_ROOT}/bin/gopls-wrap",
                "args": ["serve"],
                "env": {"GOFLAGS": "-mod=mod", "TOKEN": "${MY_GO_TOKEN}"},
                "extensionToLanguage": {".go": "go", ".mod": "go.mod"},
            }
        },
        "bin/gopls-wrap": '#!/bin/sh\nexec gopls "$@"\n',
    }


class TheCard(Home):
    def card(self, files):
        p = self.install.prepare(str(self.plugin(files)))
        self.addCleanup(self.install.discard, p)
        from yvsai.store.plugins import card

        return p, card.card(p, True, card.cost(p.plan))

    def test_the_command_the_extensions_and_the_env(self):
        p, text = self.card(lsp_plugin())
        from yvsai import paths

        where = paths.plugins_dir() / "cache" / "local" / "p"
        # A long row wraps on the card; read it back as one.
        joined = re.sub(r"\n\s+(?!env)", "", text)
        self.assertIn(
            f"language server go (.go, .mod): {where}/{p.pinned.sha[:12]}"
            "/bin/gopls-wrap serve",
            joined,
        )
        self.assertIn("env GOFLAGS=-mod=mod", text)
        self.assertIn("runs:", text)
        self.assertNotIn("not used here: .lsp.json", text)

    def test_what_it_reads_from_the_environment(self):
        _, text = self.card(lsp_plugin())
        self.assertIn("MY_GO_TOKEN", text)

    def test_the_fence_hands_it_the_variables_it_names(self):
        from yvsai.store.plugins import fence

        p, _ = self.card(lsp_plugin())
        self.assertIn("MY_GO_TOKEN", fence.named_vars(p.plan))


PRESENT = {
    ".claude-plugin/plugin.json": {"name": "p", "version": "1.0.0"},
    ".lsp.json": {
        "sh": {"command": "sh", "extensionToLanguage": {".sh": "shellscript"}}
    },
}
ABSENT = {
    ".claude-plugin/plugin.json": {"name": "p", "version": "1.0.0"},
    ".lsp.json": {
        "nope": {
            "command": "no-such-language-server-here",
            "extensionToLanguage": {".nope": "nope"},
        }
    },
}


class WhatThePersonIsTold(_Cmd):
    """`/plugin info` and the doctor say which language servers are configured
    and whether the program each names is on PATH: a plugin does not install
    the binary."""

    def info(self, files) -> str:
        self.installed_p(files)
        out = self.typed(self.app(), "/plugin info p")
        # Read as words: the card wraps a long row.
        return " ".join((out + " ".join(t for _, t, _ in self.panels)).split())

    def test_info_names_a_server_and_where_its_program_is(self):
        shown = self.info(PRESENT)
        self.assertIn("language server sh (.sh)", shown)
        self.assertIn("not started", shown)
        self.assertIn("/sh", shown)

    def test_info_says_a_program_that_is_not_on_path(self):
        shown = self.info(ABSENT)
        self.assertIn("no-such-language-server-here is not on PATH", shown)
        self.assertIn("a plugin does not install it", shown)

    def doctor(self, files):
        self.installed_p(files)
        from yvsai.core.doctor import extensions

        return [f for f in extensions.check(True, False) if "lsp" in f.code]

    def test_the_doctor_warns_of_a_missing_program(self):
        (f,) = self.doctor(ABSENT)
        self.assertEqual((f.level, f.code), ("warn", "lsp-missing"))
        self.assertIn("not installed", f.text)
        self.assertIn("no-such-language-server-here", f.detail)
        self.assertNotIn("no-such-language-server-here", f.text)

    def test_the_doctor_says_a_found_one_is_ready(self):
        (f,) = self.doctor(PRESENT)
        self.assertEqual((f.level, f.code), ("ok", "lsp-ok"))


if __name__ == "__main__":
    unittest.main()
