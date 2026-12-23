"""Commands that printed a soup print one row, the rest folded."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import render, theme  # noqa: E402
from yvsai.ui.screen import Transcript  # noqa: E402

_SGR = re.compile(r"\x1b\[[0-9;]*m")


class _Feed(unittest.TestCase):
    cols = 90

    def setUp(self):
        self.tr = Transcript()
        self.prev = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: self.cols)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        render._prev_group = None
        self.addCleanup(self.restore)
        self.t = theme.get("fool")

    def restore(self):
        hook, tr, sink = self.prev
        render.set_width_hook(hook)
        render.set_transcript(tr)
        render.set_sink(sink)
        render.end_batch()

    def rows(self) -> list[str]:
        plain = _SGR.sub("", self.tr._compose())
        return [ln.rstrip() for ln in plain.splitlines() if ln.strip()]

    def opened(self) -> str:
        """Every fold opened, read as one text."""
        for blk in list(self.tr.blocks.values()):
            if getattr(blk, "collapsed", False):
                self.tr.toggle(blk)
        return "\n".join(self.rows())


def _write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def _skill(name: str, desc: str) -> str:
    return f"---\nname: {name}\ndescription: {desc}\n---\n\nbody\n"


class SkillsInstall(_Feed):
    def setUp(self):
        super().setUp()
        from yvsai.store import skills as sk

        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(setattr, sk, "index", sk.index)
        sk.index = sk.SkillIndex(self.root)
        self.src = Path(tempfile.mkdtemp())
        self.asked: list = []

    def run_(self, arg: str, answer: str = "once") -> None:
        from yvsai.commands.skills import cmd_skills

        def ask(what, why, **k):
            self.asked.append((what, why))
            return answer

        app = NS(
            t=self.t,
            screen=NS(ask_approval=ask),
            _on_prompt_change=lambda: None,
            _skills_installed=lambda done: None,
        )
        cmd_skills(app, f"install {arg}")

    def three(self):
        for n in ("docx", "pdf", "xlsx"):
            _write(self.src, f"{n}/SKILL.md", _skill(n, f"Use for {n}."))
            _write(self.src, f"{n}/scripts/run.py", "print(1)")

    def test_several_without_all_is_one_row_naming_the_way_on(self):
        self.three()
        self.run_(str(self.src))
        rows = self.rows()
        self.assertEqual(len(rows), 2, rows)  # reading…, then the row
        self.assertIn("3 skills", rows[1])
        self.assertIn("--all", rows[1])
        self.assertTrue(rows[1].endswith("⋯"), rows[1])
        self.assertIn("xlsx", self.opened())

    def test_before_the_card_the_files_are_one_row(self):
        _write(self.src, "pdf/SKILL.md", _skill("pdf", "Use for PDFs."))
        for i in range(6):
            _write(self.src, f"pdf/ref/part{i}.md", "x")
        _write(self.src, "pdf/scripts/fill.py", "print(1)")
        self.run_(str(self.src / "pdf"), answer="deny")
        rows = self.rows()
        files = [r for r in rows if "part3.md" in r or "fill.py" in r]
        self.assertEqual(files, [], rows)
        head = [r for r in rows if "8 files" in r]
        self.assertEqual(len(head), 1, rows)
        self.assertIn("1 script", head[0])
        self.assertIn("part3.md", self.opened())

    def test_installed_is_one_row_with_the_folders_folded(self):
        self.three()
        self.run_(f"{self.src} --all")
        rows = self.rows()
        done = [r for r in rows if "installed" in r]
        self.assertEqual(len(done), 1, rows)
        self.assertIn("docx, pdf, xlsx", done[0])
        self.assertNotIn(str(self.root), "\n".join(rows))
        self.assertIn(str(self.root / "pdf"), self.opened())

    def test_skipped_ones_are_counted_not_listed(self):
        self.three()
        _write(self.root, "pdf/SKILL.md", _skill("pdf", "Mine."))
        self.run_(f"{self.src} --all")
        rows = self.rows()
        self.assertEqual([r for r in rows if "skipped pdf" in r], [], rows)
        self.assertTrue(any("1 skipped" in r for r in rows), rows)
        self.assertIn("already installed", self.opened())


class OfferModels(_Feed):
    def offer(self, ids, window=0):
        from yvsai.core.session import Session

        p = NS(name="openrouter", model="", context=0)
        app = NS(t=self.t, _warn_unknown_context=lambda p: None)
        entries = [
            {"id": i, **({"context_length": window} if window else {})}
            for i in ids
        ]
        with (
            mock.patch(
                "yvsai.backend.providers.Providers.model_entries",
                return_value=entries,
            ),
            mock.patch("yvsai.backend.providers.providers") as reg,
        ):
            reg.save = lambda: None
            Session._offer_models(app, p)

    def test_many_models_are_one_row_and_the_next_step(self):
        ids = [f"vendor/model-{i:03d}" for i in range(312)]
        self.offer(ids)
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("312", rows[0])
        self.assertIn("/model", rows[0])
        self.assertTrue(rows[0].endswith("⋯"), rows[0])
        self.assertIn("vendor/model-150", self.opened())

    def test_the_window_it_learned_rides_the_same_row(self):
        self.offer(["a", "b"], window=200_000)
        (row,) = self.rows()
        self.assertIn("200,000", row)

    def test_at_sixty_columns_the_next_step_survives(self):
        self.cols = 60
        self.offer([f"m{i}" for i in range(40)])
        (row,) = self.rows()
        self.assertIn("/model", row)
        self.assertLessEqual(len(row), 60)


class Open(_Feed):
    cols = 72

    def go(self, arg, opens=True):
        from yvsai.commands.system import cmd_open

        app = NS(t=self.t, screen=NS(open_link=lambda a: opens))
        cmd_open(app, arg)

    def test_a_long_path_is_one_row_with_its_file_name(self):
        p = os.path.join(
            os.path.expanduser("~"),
            ".yvsai/projects/home-sam-Desktop-test1/sessions/"
            "8afbda2a20f4464da5bcac2cc8133700/jobs/job-1-1199806.log",
        )
        self.go(p)
        (row,) = self.rows()
        self.assertIn("Open", row)
        self.assertIn("job-1-1199806.log", row)
        self.assertIn("opened", row)
        self.assertLessEqual(len(row), self.cols)

    def test_a_refusal_is_its_own_marked_row(self):
        self.go("/nowhere/at/all.txt", opens=False)
        (row,) = self.rows()
        self.assertIn("✗", row)
        self.assertIn("all.txt", row)


class ProviderRefresh(_Feed):
    def go(self, answers: dict):
        from yvsai.backend import providers as prov
        from yvsai.commands import model as M

        items = {
            n: NS(name=n, key=lambda: "k", is_local=False) for n in answers
        }
        app = NS(t=self.t)
        with (
            mock.patch.object(prov.providers, "items", items),
            mock.patch.object(
                M, "_refresh_models", lambda app, x: answers[x.name]
            ),
        ):
            M.cmd_provider(app, "refresh")

    def test_every_provider_is_one_row(self):
        self.go({"openrouter": 312, "deepseek": 4, "groq": 0, "xai": 9})
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("3 of 4", rows[0])
        self.assertIn("325 models", rows[0])
        text = self.opened()
        self.assertIn("groq", text)
        self.assertIn("no answer", text)

    def test_none_answering_is_a_failure(self):
        self.go({"groq": 0})
        (row,) = self.rows()
        self.assertIn("✗", row)


class UnknownVerb(_Feed):
    def go(self, name, typed):
        from yvsai import commands as C

        C.load()
        C.say_unknown_verb(C.get(name), typed, self.t)

    def test_the_near_miss_leads_and_the_list_is_folded(self):
        self.go("provider", "refrsh")
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("refresh", rows[0])
        self.assertNotIn("All of them", rows[0])
        self.assertIn("price", self.opened())

    def test_with_no_near_miss_a_few_are_named_and_the_rest_folded(self):
        self.go("provider", "zzzzzz")
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("✗", rows[0])
        self.assertIn("+", rows[0])


class ASecondModelRefused(_Feed):
    """`/advisor model`, `/dream model`, `/security model` and `/loop checker`
    printed `spawn_target`'s sentence for the model whole."""

    def test_an_unknown_provider_is_one_row_with_no_tags(self):
        from yvsai.commands.advisor import model_pair, say_model_refused

        with mock.patch(
            "yvsai.backend.providers.providers",
            NS(current=lambda: None, items={"groq": object()}),
        ):
            _pair, why = model_pair("nosuch:big", "/advisor model")
        self.assertNotIn("<system_note", why)
        say_model_refused(why, "/advisor model", self.t)
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("✗", rows[0])
        self.assertIn("no provider named 'nosuch'", rows[0])
        self.assertIn("/advisor model", rows[0])
        self.assertIn("groq", self.opened())


class ProviderAdd(_Feed):
    def go(self, arg, key="sk-or-1234567890abcdef"):
        from yvsai.backend import providers as prov
        from yvsai.commands import model as M

        def add(name, url=""):
            if name == "nosuch" and not url:
                raise ValueError(
                    f"no base_url given and {name!r} is not a known "
                    f"provider ({', '.join(sorted(prov.KNOWN))})"
                )
            return NS(
                name=name,
                base_url="https://openrouter.ai/api/v1",
                insecure=False,
                is_local=False,
            )

        app = NS(
            t=self.t,
            ask_secret=lambda *a, **k: key,
            activate_provider=lambda p: True,
        )
        with (
            mock.patch.object(prov.providers, "add", add),
            mock.patch.object(prov, "listed_provider", lambda n: {}),
            mock.patch.object(prov.secrets, "set", lambda n, k: "the keyring"),
        ):
            M.cmd_provider(app, f"add {arg}")

    def test_a_key_stored_is_one_row_naming_the_host(self):
        self.go("openrouter")
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("Added", rows[0])
        self.assertIn("openrouter.ai", rows[0])
        self.assertNotIn("1234567890", " ".join(rows))
        self.assertIn("the keyring", self.opened())

    def test_no_key_keeps_the_next_step_on_the_row(self):
        self.go("openrouter", key="")
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("/provider key openrouter", rows[0])

    def test_an_unknown_name_folds_the_presets(self):
        self.go("nosuch")
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("✗", rows[0])
        self.assertIn("nosuch", rows[0])
        self.assertNotIn("deepseek, ", rows[0])
        self.assertIn("deepseek", self.opened())


class DreamUndone(_Feed):
    def test_a_scope_is_one_row_with_the_pages_folded(self):
        from yvsai.commands.memory import _say_undone

        lines = [
            f"restored page-{i} to its text of 2026-11-27" for i in range(5)
        ]
        lines.append("left page-x: it was changed since the pass")
        _say_undone("home-sam", lines, False, self.t)
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("5 pages put back", rows[0])
        self.assertIn("1 left", rows[0])
        self.assertIn("/dream", rows[0])
        self.assertIn("page-x", self.opened())

    def test_every_project_is_a_row_each(self):
        from yvsai.commands.memory import _say_undone

        _say_undone("alpha", ["deleted a"], True, self.t)
        _say_undone("beta", ["deleted b", "deleted c"], True, self.t)
        rows = self.rows()
        self.assertEqual(len(rows), 2, rows)
        self.assertIn("alpha", rows[0])
        self.assertIn("2 pages", rows[1])


if __name__ == "__main__":
    unittest.main()
