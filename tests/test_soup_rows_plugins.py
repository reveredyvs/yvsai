"""What `/plugin`, a reload and `/mcp` did is one row, its detail folded."""

from __future__ import annotations

import re
from types import SimpleNamespace as NS

from tests.plugin_fixtures import with_hook
from tests.test_plugin_command import _Cmd

_SGR = re.compile(r"\x1b\[[0-9;]*m")


class _Drawn:
    """Draw what runs into a fresh `Transcript` at `cols` columns."""

    cols = 100

    def draw_into(self):
        from yvsai.ui import render
        from yvsai.ui.screen import Transcript

        self.tr = Transcript()
        prev = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: self.cols)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        render._prev_group = None

        def restore():
            hook, tr, sink = prev
            render.set_width_hook(hook)
            render.set_transcript(tr)
            render.set_sink(sink)
            render.end_batch()

        self.addCleanup(restore)

    def rows(self) -> list[str]:
        plain = _SGR.sub("", self.tr._compose())
        return [ln.rstrip() for ln in plain.splitlines() if ln.strip()]

    def opened(self) -> str:
        for blk in list(self.tr.blocks.values()):
            if blk.collapsed:
                self.tr.toggle(blk)
        return "\n".join(self.rows())


class PluginOnOff(_Drawn, _Cmd):
    def drawn(self, line: str, reload=()) -> list[str]:
        from unittest import mock

        from yvsai import app as A

        self.draw_into()
        with mock.patch.object(
            self.install, "_reload", lambda app: list(reload)
        ):
            A.Repl.cmd(self.app(), line)
        return self.rows()

    def test_off_is_one_row_with_the_names_folded(self):
        self.installed_p()
        rows = self.drawn(
            "/plugin off p", ["skills removed: p:a", "themes removed: p:t"]
        )
        self.assertEqual(len(rows), 1, rows)
        (row,) = rows
        self.assertIn("Plugin", row)
        self.assertIn("p off everywhere", row)
        self.assertIn("1 skill, 1 theme", row)
        self.assertIn("next message", row)
        self.assertTrue(row.endswith("⋯"), row)
        self.assertNotIn("removed:", row)
        self.assertIn("p:a", self.opened())

    def test_on_again_is_one_row_too(self):
        self.installed_p()
        self.drawn("/plugin off p")
        rows = self.drawn("/plugin on p")
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("p on everywhere", rows[0])

    def test_a_person_must_act_stays_on_the_row(self):
        # On here, off everywhere: the command that switches it on is
        # on a row of its own and not behind a fold.
        self.installed_p()
        self.drawn("/plugin off p")
        rows = self.drawn("/plugin on p here")
        self.assertTrue(any("/plugin on p" in r for r in rows), rows)


class PluginInstall(_Drawn, _Cmd):
    def test_install_is_one_row(self):
        from yvsai import app as A

        src = self.plugin(with_hook("p"))
        app = self.app(answers=[(["fenced"], ""), ([], "eu")], secrets=["k"])
        self.draw_into()
        A.Repl.cmd(app, f"/plugin install {src}")
        rows = [r for r in self.rows() if "reading" not in r]
        self.assertEqual(len(rows), 1, rows)
        (row,) = rows
        self.assertIn("Plugin", row)
        self.assertIn("installed local/p", row)
        self.assertNotIn("its skills and agent types", row)
        self.assertIn("next message", row)

    def test_a_setting_not_set_is_its_own_row_with_the_command(self):
        from yvsai import app as A

        src = self.plugin(with_hook("p"))
        # No answers to the config: every key is left unset.
        app = self.app(answers=[(["fenced"], "")])
        self.draw_into()
        A.Repl.cmd(app, f"/plugin install {src}")
        rows = self.rows()
        self.assertTrue(
            any("/plugin config p" in r and "⋯" not in r for r in rows), rows
        )

    def test_not_installable_is_a_failure_row_with_its_problems_folded(self):
        from yvsai import app as A

        src = self.plugin({".claude-plugin/plugin.json": "{nope"})
        self.draw_into()
        A.Repl.cmd(self.app(), f"/plugin install {src}")
        failed = [r for r in self.rows() if "✗" in r]
        self.assertEqual(len(failed), 1, self.rows())


class PluginUpdate(_Drawn, _Cmd):
    def test_nothing_newer_is_one_row(self):
        from yvsai import app as A

        self.installed_p()
        self.draw_into()
        A.Repl.cmd(self.app(), "/plugin update")
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("Update", rows[0])
        self.assertIn("1 plugin checked", rows[0])
        self.assertNotIn("checking", rows[0])


class PluginRemove(_Drawn, _Cmd):
    def test_the_data_folder_is_folded(self):
        from yvsai import app as A

        self.installed_p()
        data = self.store.data_dir(self.store.load()["local/p"])
        self.draw_into()
        A.Repl.cmd(self.app("once"), "/plugin remove p")
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("removed", rows[0])
        self.assertNotIn(str(data), rows[0])
        self.assertIn(data.name, self.opened())


class TheTally(_Drawn, _Cmd):
    def test_counts_names_and_the_rest(self):
        from yvsai.core import livereload

        got = livereload.tally(
            [
                "skills removed: caveman:a, caveman:b",
                "commands removed: caveman:init",
                "docs did not start: boom",
            ]
        )
        self.assertEqual(got.counts, "2 skills, 1 command")
        self.assertIn("  caveman:a", got.detail)
        self.assertEqual(got.rest, ["docs did not start: boom"])

    def test_both_ways_are_signed(self):
        from yvsai.core import livereload

        got = livereload.tally(["skills added: a", "servers removed: s, t"])
        self.assertEqual(got.counts, "+1 skill, −2 servers")

    def test_a_server_that_did_not_start_is_a_failure_row(self):
        from yvsai.core import livereload

        self.draw_into()
        livereload.warning_row(
            self.theme, "docs did not start: Traceback\n  boom: exit 1"
        )
        (row,) = self.rows()
        self.assertIn("✗", row)
        self.assertIn("docs did not start", row)
        self.assertNotIn("Traceback", row)
        self.assertIn("boom", self.opened())


class _FakeServer(NS):
    pass


class _FakeManager:
    def __init__(self, names, failing=(), after=None):
        self.servers = {
            n: _FakeServer(spec=NS(disabled=False), tools=[1, 2])
            for n in names
        }
        self.failing = set(failing)
        self.after = after

    def reload(self):
        if self.after is not None:
            new = set(self.after) - set(self.servers)
            for n in set(self.servers) - set(self.after):
                del self.servers[n]
            for n in new:
                self.servers[n] = _FakeServer(
                    spec=NS(disabled=False), tools=[]
                )
            return sorted(new)
        return []

    def start(self, name):
        if name in self.failing:
            return "Traceback (most recent call last):\n  exit 1"
        return ""

    def stop(self, name):
        pass


class Mcp(_Drawn, _Cmd):
    def run_mcp(self, line, mgr):
        from unittest import mock

        from yvsai import app as A

        self.draw_into()
        app = self.app()
        app.refresh_mcp_tools = lambda: None
        with mock.patch("yvsai.commands.mcp.manager", mgr):
            A.Repl.cmd(app, line)
        return self.rows()

    def test_reload_is_one_row_and_a_failure_row(self):
        mgr = _FakeManager(["a", "b"], failing={"c"}, after=["a", "b", "c"])
        rows = self.run_mcp("/mcp reload", mgr)
        self.assertEqual(len(rows), 2, rows)
        self.assertIn("Reload", rows[0])
        self.assertIn("2 unchanged · 1 added", rows[0])
        self.assertIn("✗", rows[1])
        self.assertIn("c did not start", rows[1])
        self.assertNotIn("Traceback", rows[1])

    def test_start_all_is_one_row_with_a_failure_row(self):
        mgr = _FakeManager(["a", "b", "c"], failing={"b"})
        rows = self.run_mcp("/mcp start", mgr)
        self.assertEqual(len(rows), 2, rows)
        self.assertIn("2 started", rows[0])
        self.assertIn("b did not start", rows[1])

    def test_stop_all_is_one_row(self):
        mgr = _FakeManager(["a", "b", "c"])
        rows = self.run_mcp("/mcp stop", mgr)
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("3 stopped", rows[0])


class WhatTheModelIsTold(_Drawn, _Cmd):
    def test_a_folded_row_and_a_failures_cause_are_recorded(self):
        from yvsai.app import _command_text
        from yvsai.ui import render

        self.draw_into()
        mark = self.tr.mark()
        render.result_row(
            "Plugin",
            "caveman off everywhere · 22 skills",
            self.theme,
            tail="next message",
            lines=["  caveman:secret-name"],
        )
        render.result_row(
            "Server",
            "docs did not start",
            self.theme,
            mark="✗",
            lines=["ConnectionRefusedError: port 9"],
        )
        said = _command_text(self.tr, mark, self.tr.mark())
        self.assertIn("caveman off everywhere", said)
        self.assertNotIn("secret-name", said)
        self.assertIn("docs did not start", said)
        self.assertIn("ConnectionRefusedError", said)


if __name__ == "__main__":
    import unittest

    unittest.main()
