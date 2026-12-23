"""A real language server, where this machine has one."""

from __future__ import annotations

import shutil
import unittest

from tests.test_lsp_servers import Case

SERVERS = (
    ("pyright-langserver", ["--stdio"]),
    ("pylsp", []),
)


def _found():
    for command, args in SERVERS:
        if shutil.which(command):
            return command, args
    return None


@unittest.skipIf(_found() is None, "no Python language server installed")
class ARealServer(Case):
    def test_a_type_error_comes_back_after_the_edit(self):
        command, args = _found()
        self.install(
            extra={
                ".lsp.json": {
                    "python": {
                        "command": command,
                        "args": args,
                        "extensionToLanguage": {".py": "python"},
                        "startupTimeout": 30000,
                    }
                }
            },
            fenced=False,
        )
        p = self.file("import os\nos.nosuchthing(\n")
        got = self.lsp.after_write(str(p), wait=20.0)
        self.assertIsNotNone(got)
        self.assertGreater(got.errors, 0, got.note)
        self.assertIn("a.py:", got.note)
