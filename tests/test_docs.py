"""The README and docs/: their links resolve, and what they name exists."""

import importlib
import pkgutil
import re
import unittest
from pathlib import Path

import yvsai.commands as commands
from yvsai.backend import providers
from yvsai.core import params

ROOT = Path(__file__).resolve().parent.parent
PAGES = [
    *(ROOT / n for n in ("README.md", "CONTRIBUTING.md", "SECURITY.md")),
    *sorted((ROOT / "docs").glob("*.md")),
]
LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)")
# Typed like commands and answered by something else: the workflows that ship.
WORKFLOWS = {"review-changes", "deep-research", "fix-tests", "map"}


def _anchor(heading: str) -> str:
    """The id a rendered page gives a heading."""
    words = re.sub(r"[^\w\s-]", "", heading.strip().lower())
    return re.sub(r"\s", "-", words)


def _anchors(page: Path) -> set[str]:
    text = re.sub(r"```.*?```", "", page.read_text(), flags=re.S)
    found = re.findall(r"^#+ (.+)$", text, flags=re.M)
    return {_anchor(h) for h in found}


def _known(word: str) -> bool:
    return commands.get(word) is not None or word in WORKFLOWS


class Docs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for m in pkgutil.iter_modules(commands.__path__):
            importlib.import_module(f"yvsai.commands.{m.name}")

    def test_every_link_and_picture_resolves(self):
        for page in PAGES:
            for target in LINK.findall(page.read_text()):
                if target.startswith(("http://", "https://")):
                    continue
                path, _, anchor = target.partition("#")
                to = (page.parent / path).resolve() if path else page
                with self.subTest(page=page.name, target=target):
                    self.assertTrue(to.exists())
                    if anchor:
                        self.assertIn(anchor, _anchors(to))

    def test_every_page_is_in_the_index(self):
        index = (ROOT / "docs" / "README.md").read_text()
        front = (ROOT / "README.md").read_text()
        for page in (ROOT / "docs").glob("*.md"):
            if page.name == "README.md":
                continue
            with self.subTest(page=page.name):
                self.assertIn(f"({page.name})", index)
                self.assertIn(f"(docs/{page.name}", front)

    def test_every_command_named_exists(self):
        for page in PAGES:
            text = page.read_text()
            inline = re.findall(r"`/([a-z][a-z-]*)(?=[ `])", text)
            blocks = re.findall(r"```text\n(.*?)```", text, flags=re.S)
            typed = re.findall(r"^/([a-z-]+)", "\n".join(blocks), flags=re.M)
            for word in {*inline, *typed} - {"tmp", "etc"}:
                with self.subTest(page=page.name, command=word):
                    self.assertTrue(_known(word))

    def test_the_command_reference_leaves_none_out(self):
        text = (ROOT / "docs" / "commands.md").read_text()
        named = set(re.findall(r"`/([a-z-]+)`", text))
        self.assertEqual(set(commands.names()) - named, set())

    def test_the_settings_table_says_the_real_defaults(self):
        text = (ROOT / "docs" / "configuration.md").read_text()
        rows = re.findall(r"^\| `(\w+)` \| `(\w+)` \|", text, flags=re.M)
        self.assertGreater(len(rows), 8)
        for name, said in rows:
            real = params.ALL[name].default
            if isinstance(real, bool):
                real = "on" if real else "off"
            with self.subTest(setting=name):
                self.assertEqual(said, str(real))

    def test_the_counts_are_the_real_ones(self):
        themes = ROOT / "src" / "yvsai" / "data" / "themes"
        self.assertEqual(len(list(themes.glob("*.json"))), 16)
        self.assertIn(
            "Sixteen skins", (ROOT / "docs" / "interface.md").read_text()
        )
        self.assertEqual(len(providers.PRESETS), 23)
        self.assertIn(
            "Twenty-three presets", (ROOT / "docs" / "models.md").read_text()
        )


if __name__ == "__main__":
    unittest.main()
