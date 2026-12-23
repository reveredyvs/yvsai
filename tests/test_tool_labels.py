"""A tool's row label is a word, never a name cut in half."""

from __future__ import annotations

import importlib
import pkgutil
import unittest

from yvsai.ui import fog


class TheFallbackEndsAtAWord(unittest.TestCase):
    def test_an_identifier_reads_as_its_first_word(self):
        self.assertEqual(fog.verb_for("agents_here"), "Agents")
        self.assertEqual(fog.verb_for("peer_message"), "Peer")

    def test_an_mcp_display_is_unchanged(self):
        self.assertEqual(
            fog.verb_for("playwright·browser_navigate"), "Playwri"
        )

    def test_a_display_name_is_unchanged(self):
        self.assertEqual(fog.verb_for("Recall"), "Recall")
        self.assertEqual(fog.verb_for("Message user"), "Notify")


class NoShippedToolIsCut(unittest.TestCase):
    def test_every_tool_label_is_whole(self):
        import yvsai.tools as T

        labels = {}
        for m in pkgutil.iter_modules(T.__path__):
            mod = importlib.import_module(f"yvsai.tools.{m.name}")
            for v in vars(mod).values():
                for o in v if isinstance(v, list) else [v]:
                    n = getattr(o, "name", None)
                    if not (isinstance(n, str) and hasattr(o, "run")):
                        continue
                    if not n.replace("_", "").isalpha() or not n.islower():
                        continue
                    labels[n] = fog.verb_for(getattr(o, "display", None) or n)
        self.assertGreater(len(labels), 40, "the walk found the tools")
        cut = {n: lbl for n, lbl in labels.items() if "_" in lbl}
        self.assertEqual(cut, {})


if __name__ == "__main__":
    unittest.main()
