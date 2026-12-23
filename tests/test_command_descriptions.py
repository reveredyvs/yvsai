"""Every command summary and every verb hint is a sentence with a noun."""

from __future__ import annotations

import importlib
import os
import pkgutil
import tempfile
import unittest

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

import yvsai.commands as C  # noqa: E402

MIN_SUMMARY = 30
MIN_HINT = 25
MIN_WORDS = 4


def registry():
    for m in pkgutil.iter_modules(C.__path__):
        try:
            importlib.import_module(f"yvsai.commands.{m.name}")
        except Exception:  # noqa: BLE001
            pass
    return C._REGISTRY


class Summaries(unittest.TestCase):
    def test_every_summary_is_a_sentence(self):
        short = [
            f"/{name}: {cmd.summary!r}"
            for name, cmd in sorted(registry().items())
            if len(cmd.summary or "") < MIN_SUMMARY
            or len((cmd.summary or "").split()) < MIN_WORDS
        ]
        self.assertEqual(short, [], "\n".join(short))


class Hints(unittest.TestCase):
    def test_every_verb_hint_is_a_sentence(self):
        short = []
        for name, cmd in sorted(registry().items()):
            for verb, hint in (cmd.verbs or {}).items():
                if (
                    len(hint or "") < MIN_HINT
                    or len((hint or "").split()) < MIN_WORDS
                ):
                    short.append(f"/{name} {verb}: {hint!r}")
        self.assertEqual(short, [], "\n".join(short))


if __name__ == "__main__":
    unittest.main()
