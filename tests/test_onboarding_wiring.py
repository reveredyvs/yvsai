"""The onboarding's pieces wired into the commands a user types."""

from __future__ import annotations

import io
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from yvsai import commands
from yvsai.backend import providers as prov
from yvsai.commands import model as M
from yvsai.ui import render, theme

from tests.dialog_rig import Rig, press, wait_for

commands.load()


class _On(Rig):
    def setUp(self):
        super().setUp()
        self.sent: list[str] = []
        self.sc.on_submit = self.sent.append
        for target, name, value in (
            (prov.providers, "items", {}),
            (prov.providers, "active", ""),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def app(self, **kw):
        base = dict(
            settings={},
            t=theme.get("fool", "night"),
            screen=self.sc,
            remote=None,
            models=[],
            model=None,
        )
        base.update(kw)
        return NS(**base)


class BareProviderAdd(_On):
    def test_opens_the_list_of_providers(self):
        M.cmd_provider(self.app(), "add")
        self.assertTrue(self.sc.dialog.is_open)
        self.assertEqual(self.sc.dialog.spec.title, "Add a provider")
        self.assertIn("OpenAI", "\n".join(self.grid()))

    def test_with_no_screen_it_says_how_to_type_it(self):
        out = io.StringIO()
        prev = render._sink
        render.set_sink(out)
        self.addCleanup(render.set_sink, prev)
        M.cmd_provider(NS(settings={}, t=theme.get("fool", "night")), "add")
        self.assertIn("usage: /provider add <name> [base_url]", out.getvalue())

    def test_a_name_still_adds_it(self):
        with mock.patch.object(prov.providers, "add") as add:
            add.side_effect = ValueError("stop here")
            M.cmd_provider(self.app(), "add groq")
        add.assert_called_once_with("groq", "")


class TheProviderDialogLeadsWithTheList(_On):
    def open(self):
        M.cmd_provider(self.app(), "")
        return [r.label for r in self.sc.dialog.rows()]

    def test_add_a_provider_comes_before_another_endpoint(self):
        labels = self.open()
        self.assertIn("Add a provider…", labels)
        self.assertIn("Another endpoint…", labels)
        self.assertLess(
            labels.index("Add a provider…"), labels.index("Another endpoint…")
        )

    def test_enter_on_it_opens_the_list(self):
        labels = self.open()
        i = labels.index("Add a provider…")
        for _ in range(i):
            press(self.sc, "down")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.spec.title, "Add a provider")
        self.assertEqual(self.sent, [])

    def test_another_endpoint_is_the_name_and_address_field(self):
        # Added in place, its page next (test_dialog_gaps holds the
        # rest).
        out = io.StringIO()
        prev = render._sink
        render.set_sink(out)
        self.addCleanup(render.set_sink, prev)
        labels = self.open()
        i = labels.index("Another endpoint…")
        for _ in range(i):
            press(self.sc, "down")
        press(self.sc, "enter")
        from tests.test_pickers_providers import _Secrets

        with (
            mock.patch.object(prov.providers, "save", lambda: None),
            mock.patch.object(prov, "secrets", _Secrets()),
        ):
            press(self.sc, "mine https://example.test/v1", "enter")
            self.assertTrue(
                wait_for(lambda: self.sc.dialog.page.title == "mine")
            )
        self.assertEqual(self.sent, [])
        self.assertEqual(
            prov.providers.items["mine"].base_url, "https://example.test/v1"
        )


from tests.test_onboarding_trust import _InAFolder  # noqa: E402


class AFolderNobodyTrusted(_InAFolder):
    """The trust worker's one-line calls: what claims the project file is in
    the prompt says nothing of a folder whose file was kept out."""

    def test_project_doc_is_not_offered(self):
        from yvsai.tools import project_doc

        self.asking()
        self.assertEqual(project_doc.project_doc_tools(), [])
        self.asking(trusted=True)
        self.assertEqual(len(project_doc.project_doc_tools()), 1)

    def test_init_s_sync_registers_nothing(self):
        from yvsai.tools import project_doc
        from yvsai.tools.registry import registry

        self.asking()
        was = registry.tools.pop("project_doc", None)
        if was is not None:
            self.addCleanup(registry.tools.__setitem__, "project_doc", was)
        self.assertFalse(project_doc.sync_project_doc())
        self.assertNotIn("project_doc", registry.tools)

    def test_the_banner_says_the_file_was_not_read(self):
        from pathlib import Path

        from yvsai.ui import banner

        self.asking()
        line = " ".join(banner._kit(NS(), None, Path(self.work), 0))
        self.assertIn("AGENTS.md not trusted", line)
        self.asking(trusted=True)
        line = " ".join(banner._kit(NS(), None, Path(self.work), 0))
        self.assertIn("AGENTS.md", line)
        self.assertNotIn("not trusted", line)

    def test_a_changed_file_is_read_with_read_file(self):
        from yvsai.core import roster

        rows = [{"who": "agent a", "verb": "wrote", "path": "AGENTS.md"}]
        self.asking()
        note = roster.tree_edits_note(rows)
        self.assertIn("read_file", note)
        self.assertNotIn("project_doc", note)
        self.asking(trusted=True)
        self.assertIn("project_doc", roster.tree_edits_note(rows))


class DepsInstallOneHelper(unittest.TestCase):
    """The setup's helpers step composes `/deps install <name>` for one helper;
    `/deps install` alone installs every missing one, and with a name it
    installed them all too, or showed the table."""

    def setUp(self):
        from yvsai.commands import deps as cmd
        from yvsai.core import deps as D

        self.cmd, self.D = cmd, D
        self.gone = [
            D.Need(
                "xclip",
                "copying to the clipboard",
                D.APT,
                probes=("xclip",),
                packages=("xclip",),
            ),
            D.Need(
                "pyte",
                "the shell pane",
                D.PIP,
                imports=("pyte",),
                packages=("pyte",),
            ),
        ]
        p = mock.patch.object(D, "missing", lambda *a, **k: list(self.gone))
        p.start()
        self.addCleanup(p.stop)
        self.queued: list[str] = []
        q = mock.patch.object(
            cmd.sudo, "request", lambda line, why: self.queued.append(line)
        )
        q.start()
        self.addCleanup(q.stop)
        self.ran: list[str] = []
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)
        self.app = NS(
            t=theme.get("fool", "night"),
            shell=lambda c, wake=False: self.ran.append(c),
            screen=None,
        )

    def test_a_name_installs_that_helper_alone(self):
        self.cmd.cmd_deps(self.app, "install xclip")
        self.assertEqual(len(self.queued), 1)
        self.assertIn("xclip", self.queued[0])
        self.assertEqual(self.ran, [])

    def test_a_python_helper_by_name(self):
        self.cmd.cmd_deps(self.app, "install pyte")
        self.assertEqual(self.queued, [])
        self.assertTrue(self.ran)

    def test_a_helper_that_is_not_missing_says_so(self):
        self.cmd.cmd_deps(self.app, "install zenity")
        self.assertEqual((self.queued, self.ran), ([], []))
        self.assertIn("zenity is not missing", self.out.getvalue())

    def test_install_alone_still_installs_all(self):
        self.cmd.cmd_deps(self.app, "install")
        self.assertEqual(len(self.queued), 1)
        self.assertTrue(self.ran)
