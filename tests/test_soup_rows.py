"""Workflows, agents, sessions, boot and background events: one row each."""

from __future__ import annotations

import re
import unittest

from yvsai.ui import render, theme
from yvsai.ui.screen import Transcript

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
        for blk in list(self.tr.blocks.values()):
            if blk.collapsed:
                self.tr.toggle(blk)
        return "\n".join(self.rows())


class WhatTheModelIsTold(_Feed):
    """`_command_text` reads a folded row as its row and its lines."""

    def test_a_told_fold_is_read_whole(self):
        from yvsai.app import _command_text

        mark = self.tr.mark()
        render.result_row(
            "Flow",
            "tidy done · 3 agents · 12s",
            self.t,
            tail="result",
            lines=["the workflow tidy returned (3 agents):", "ALL GREEN"],
            tell=True,
        )
        said = _command_text(self.tr, mark, self.tr.mark())
        self.assertIn("tidy done", said)
        self.assertIn("ALL GREEN", said)

    def test_a_list_behind_a_row_is_not_told(self):
        from yvsai.app import _command_text

        mark = self.tr.mark()
        render.result_row(
            "Images", "2 attached", self.t, lines=["/tmp/a.png", "/tmp/b.png"]
        )
        said = _command_text(self.tr, mark, self.tr.mark())
        self.assertIn("2 attached", said)
        self.assertNotIn("/tmp/a.png", said)

    def test_a_plain_row_reads_as_before(self):
        from yvsai.app import _command_text

        mark = self.tr.mark()
        render.result_row("Open", "/tmp/x", self.t, tail="opened")
        said = _command_text(self.tr, mark, self.tr.mark())
        self.assertIn("/tmp/x", said)
        self.assertIn("opened", said)

    def test_a_fold_before_the_mark_is_not_read(self):
        from yvsai.app import _command_text

        render.result_row("Flow", "old run", self.t, lines=["OLD BODY"])
        mark = self.tr.mark()
        render.info("now", self.t)
        said = _command_text(self.tr, mark, self.tr.mark())
        self.assertNotIn("OLD BODY", said)

    def test_a_folded_line_loses_its_escapes(self):
        from yvsai.app import _command_text

        mark = self.tr.mark()
        render.result_row(
            "Hook", "refused", self.t, lines=["a\x1b]0;title\x07b"]
        )
        said = _command_text(self.tr, mark, self.tr.mark())
        self.assertNotIn("\x1b", said)


class _App:
    def __init__(self, t):
        self.t = t
        self.settings = {}


def _run(value=None, error=None, folder=""):
    from yvsai.core import workflow
    from yvsai.core import workflow_runs as wr

    out = workflow.Outcome(value=value, error=error, agents=3)
    run = wr.Run(id="r7", name="tidy", kind="person", folder=folder)
    run._outcome = out
    run.state = "failed" if error else "done"
    run.started, run.ended = 100.0, 112.0
    run.result = workflow.result_text("tidy", out)
    return run


class AWorkflowRun(_Feed):
    """`/workflows run` in the foreground printed its whole result."""

    def src(self):
        class Src:
            name = "tidy"

        return Src()

    def test_its_result_is_one_row(self):
        from yvsai.commands import workflows

        value = {"files": [f"src/module_{i}.py" for i in range(400)]}
        workflows._started(
            _App(self.t), self.src(), _run(value, folder="/tmp/w/r7")
        )
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows[:5])
        self.assertIn("Flow", rows[0])
        self.assertIn("tidy", rows[0])
        self.assertIn("3 agents", rows[0])
        self.assertTrue(rows[0].endswith("⋯"), rows[0])
        self.assertNotIn("module_1", rows[0])

    def test_the_fold_says_where_the_whole_result_is(self):
        from yvsai.commands import workflows

        value = {"files": [f"src/module_{i}.py" for i in range(400)]}
        workflows._started(
            _App(self.t), self.src(), _run(value, folder="/tmp/w/r7")
        )
        text = self.opened()
        self.assertIn("/tmp/w/r7/result.txt", text)
        self.assertIn("module_0", text)
        self.assertIn("more lines", text)

    def test_the_model_is_told_what_it_was_told(self):
        from yvsai.app import _command_text
        from yvsai.commands import workflows

        mark = self.tr.mark()
        workflows._started(
            _App(self.t), self.src(), _run("ALL GREEN", folder="/tmp/w/r7")
        )
        said = _command_text(self.tr, mark, self.tr.mark())
        self.assertIn("the workflow tidy returned (3 agents)", said)
        self.assertIn("ALL GREEN", said)

    def test_a_failure_is_its_own_marked_row(self):
        from yvsai.commands import workflows

        workflows._started(
            _App(self.t), self.src(), _run(error="TypeError: x is null")
        )
        (row,) = self.rows()
        self.assertIn("✗", row)
        self.assertIn("failed", row)
        self.assertIn("TypeError: x is null", self.opened())


class _Booting:
    """What `Session._boot_say` and `banner.release_held` ask of an app."""

    def __init__(self, t):
        import threading

        self.t = t
        self._boot_lock = threading.Lock()
        self._booting = True
        self._boot_held = None

    def say(self, say, text, held=True):
        from yvsai.core.session import Session

        Session._boot_say(self, say, text, held=held)


class BootNotes(_Feed):
    def test_a_held_row_is_drawn_once_the_box_is(self):
        from yvsai.app import _held_row
        from yvsai.ui import banner

        app = _Booting(self.t)
        app.say(
            *_held_row(
                "Skills",
                "added 14 files to 3 bundled skills · yours unchanged",
                lines=[f"brainstorming/file-{i}.md" for i in range(14)],
            )
        )
        self.assertEqual(self.rows(), [])
        banner.release_held(app)
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("Skills", rows[0])
        self.assertTrue(rows[0].endswith("⋯"), rows[0])
        self.assertIn("file-13.md", self.opened())

    def test_after_boot_it_is_drawn_at_once(self):
        from yvsai.app import _held_row

        app = _Booting(self.t)
        app._booting = False
        app.say(*_held_row("CUDA", "libcudart.so.12 not found", tail="CPU"))
        (row,) = self.rows()
        self.assertIn("libcudart.so.12 not found", row)

    def test_the_trace_keeps_every_line(self):
        from yvsai.app import _held_row

        _say, text = _held_row("Plugin", "2 plugins", lines=["one", "two"])
        self.assertIn("one", text)
        self.assertIn("two", text)

    def test_the_skills_seed_is_one_row(self):
        from yvsai.app import _seed_row
        from yvsai.store import skills

        keep = skills.last_added
        self.addCleanup(setattr, skills, "last_added", keep)
        skills.last_added = [f"brainstorming/f{i}.md" for i in range(5)] + [
            "debugging/a.md",
            "debugging/b.md",
        ]
        say, text = _seed_row()
        say(text, self.t)
        (row,) = self.rows()
        self.assertIn("7 files", row)
        self.assertIn("2 bundled skills", row)
        self.assertNotIn("brainstorming (5)", row)
        self.assertIn("brainstorming/f4.md", self.opened())

    def test_a_doctor_finding_at_boot_is_its_row(self):
        from yvsai.core.doctor import Finding, auto
        from yvsai.ui import banner

        app = _Booting(self.t)
        app._boot_say = app.say
        auto.say(
            app,
            [
                Finding(
                    "install",
                    "warn",
                    "the embedding server gave up",
                    fix="/doctor",
                )
            ],
        )
        banner.release_held(app)
        (row,) = self.rows()
        self.assertIn("Doctor", row)
        self.assertIn("the embedding server gave up", row)
        self.assertIn("/doctor", row)

    def test_no_seed_is_no_row(self):
        from yvsai.app import _seed_row
        from yvsai.store import skills

        keep = skills.last_added
        self.addCleanup(setattr, skills, "last_added", keep)
        skills.last_added = []
        self.assertIsNone(_seed_row())

    def test_changed_plugins_are_named_and_the_next_step_shown(self):
        from yvsai.app import _altered_row

        lines = [
            f"plugin m/{n} loads nothing until it is approved again: what "
            f"it runs no longer matches what its card showed; its card "
            f"comes with the next message typed at a terminal"
            for n in ("caveman", "rea")
        ]
        say, text = _altered_row(lines)
        say(text, self.t)
        (row,) = self.rows()
        self.assertIn("m/caveman, m/rea", row)
        self.assertIn("card at next message", row)
        self.assertIn("what its card showed", self.opened())

    def test_many_lines_of_one_kind_are_one_row(self):
        from yvsai.app import _lines_row

        say, text = _lines_row(
            "Agents",
            "agent type file",
            "not read",
            [f"agents/x{i}.md: no frontmatter" for i in range(3)],
        )
        say(text, self.t)
        (row,) = self.rows()
        self.assertIn("3 agent type files not read", row)
        self.assertIn("⚠", row)
        self.assertIn("x2.md", self.opened())


class PeerEvents(_Feed):
    """A peer's pages, edits and messages were a line each and an `…and N
    more`, between the rows of whatever turn was running."""

    def setUp(self):
        super().setUp()
        from unittest import mock

        from yvsai.core import background

        for target in (
            mock.patch.object(background.toasts, "say", lambda *a, **k: 0),
            mock.patch.object(background, "_pages_headline", lambda p: "H"),
        ):
            target.start()
            self.addCleanup(target.stop)
        self.app = _App(self.t)
        # A turn is running, so a message wakes nothing here.
        self.app._worker = object()

    def test_pages_from_peers_are_one_row(self):
        from types import SimpleNamespace as NS
        from unittest import mock

        from yvsai.core import background, memory_watch

        fresh = [
            NS(
                slug=f"page-{i}",
                author="agent bravo",
                updated=i == 0,
                mark=f"page-{i}@1",
            )
            for i in range(9)
        ]
        self.app.pages_mem = NS(read=lambda slug: None)
        with mock.patch.object(memory_watch, "peer_pages", lambda m, t: fresh):
            background.check_peer_memory(self.app)
        (row,) = self.rows()
        self.assertIn("agent bravo", row)
        self.assertIn("9 pages", row)
        self.assertTrue(row.endswith("⋯"), row)
        text = self.opened()
        self.assertIn("page-8", text)
        self.assertIn("replaced page-0", text)

    def test_edits_from_peers_are_one_row(self):
        from unittest import mock

        from yvsai.core import background, roster

        rows = [
            {
                "id": str(i),
                "who": "bravo",
                "verb": "wrote",
                "path": f"/w/src/f{i}.py",
            }
            for i in range(8)
        ]
        with mock.patch.object(roster, "peer_edits", lambda *a, **k: rows):
            n = background.check_peer_edits(self.app, "/w")
        self.assertEqual(n, 8)
        (row,) = self.rows()
        self.assertIn("bravo", row)
        self.assertIn("8 files", row)
        text = self.opened()
        self.assertIn("src/f7.py", text)
        self.assertNotIn("/w/src", text)

    def test_one_message_keeps_its_words_on_the_row(self):
        from types import SimpleNamespace as NS
        from unittest import mock

        from yvsai.core import background, roster

        msgs = [{"id": "m1", "from": "bravo", "text": "stay off theme.py"}]
        with (
            mock.patch.object(roster, "mine", lambda: NS(name="alpha")),
            mock.patch.object(roster, "peek_messages", lambda *a: msgs),
        ):
            background.check_peer_messages(self.app)
        rows = [r for r in self.rows() if "┆" in r]
        self.assertEqual(len(rows), 1, self.rows())
        self.assertIn("bravo", rows[0])
        self.assertIn("stay off theme.py", rows[0])

    def test_messages_are_one_row(self):
        from types import SimpleNamespace as NS
        from unittest import mock

        from yvsai.core import background, roster

        msgs = [
            {"id": f"m{i}", "from": w, "text": f"note {i}\nsecond line"}
            for i, w in enumerate(["bravo", "charlie", "bravo", "delta"] * 2)
        ]
        with (
            mock.patch.object(roster, "mine", lambda: NS(name="alpha")),
            mock.patch.object(roster, "peek_messages", lambda *a: msgs),
        ):
            background.check_peer_messages(self.app)
        rows = [r for r in self.rows() if "┆" in r]
        self.assertEqual(len(rows), 1, self.rows())
        self.assertIn("8 messages", rows[0])
        self.assertIn("note 7", self.opened())


class ListsOfNames(_Feed):
    """An unknown name answered with every name there is, comma-joined and
    wrapped: `/workflows run` and `/agent`."""

    def test_an_unknown_workflow_is_one_failed_row(self):
        from unittest import mock

        from yvsai.commands import workflows
        from yvsai.core import workflow_sources as ws

        names = {f"flow-{i}": None for i in range(30)}
        app = _App(self.t)
        with (
            mock.patch.object(ws, "typed", lambda n: None),
            mock.patch.object(ws, "available", lambda: names),
            mock.patch.object(workflows, "_refused", lambda a: ""),
        ):
            workflows._run(app, "tidyy")
        (row,) = self.rows()
        self.assertIn("✗", row)
        self.assertIn("tidyy", row)
        self.assertIn("30", row)
        self.assertIn("flow-29", self.opened())

    def test_an_unknown_agent_type_is_one_failed_row(self):
        from unittest import mock

        from yvsai.commands import agents
        from yvsai.store import agent_types

        known = {"general": 1, "researcher": 1, "explorer": 1, "reviewer": 1}
        with (
            mock.patch.object(agent_types, "types", lambda: known),
            mock.patch.object(agent_types, "get", lambda k: None),
        ):
            agents.cmd_agent(_App(self.t), "reviewr look at it")
        (row,) = self.rows()
        self.assertIn("✗", row)
        self.assertIn("reviewer", row)
        self.assertIn("explorer", self.opened())


class AttachingImages(_Feed):
    def app(self):
        app = _App(self.t)
        app.pending_images = []
        app.image_refusal = lambda: ""
        return app

    def shots(self, n):
        import tempfile
        from pathlib import Path

        d = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, d, True)
        for i in range(n):
            (d / f"screenshot-2026-11-30-{i:02d}.png").write_bytes(b"x")
        return d

    def test_a_glob_is_one_row(self):
        from yvsai.commands.session import cmd_img

        d = self.shots(12)
        app = self.app()
        cmd_img(app, f"{d}/*.png")
        (row,) = self.rows()
        self.assertIn("12 images", row)
        self.assertIn("tokens", row)
        self.assertEqual(len(app.pending_images), 12)
        self.assertIn("screenshot-2026-11-30-11.png", self.opened())

    def test_misses_are_one_failed_row(self):
        from yvsai.commands.session import cmd_img

        d = self.shots(1)
        cmd_img(self.app(), f"{d}/*.png {d}/a.png {d}/b.png {d}/c.png")
        rows = self.rows()
        self.assertEqual(len(rows), 2, rows)
        failed = [r for r in rows if "✗" in r]
        self.assertEqual(len(failed), 1, rows)
        self.assertIn("3 paths", failed[0])
        self.assertIn("c.png", self.opened())


class AHooksRefusal(_Feed):
    """A plugin hook's refusal was a paragraph: who, what, the plugin's own
    words, and two commands, wrapped over three or four rows."""

    SAID = (
        "plugin claude-plugins-official/caveman kept the model as it is: "
        "caveman says switching mid-task loses the grunt context, try "
        "again when the task is done"
    )

    def test_it_is_one_failed_row_with_the_way_out(self):
        from yvsai.core import plugin_hooks

        plugin_hooks.refusal_row(self.t, self.SAID)
        (row,) = self.rows()
        self.assertIn("✗", row)
        self.assertIn("Hook", row)
        self.assertIn("/plugin off", row)
        self.assertNotIn("grunt", row)
        text = self.opened()
        self.assertIn("grunt context", text)
        self.assertIn("/set hooks off", text)

    def test_a_stranger_s_words_are_flattened(self):
        from yvsai.app import _command_text
        from yvsai.core import plugin_hooks

        mark = self.tr.mark()
        plugin_hooks.refusal_row(
            self.t, "plugin m/x refused this message: a\x1b[2Jb [bold]c[/]"
        )
        said = _command_text(self.tr, mark, self.tr.mark())
        self.assertNotIn("\x1b", said)
        self.assertIn("[bold]c[/]", self.opened())

    def test_a_refused_message_is_that_row(self):
        from unittest import mock

        from yvsai.core import plugin_hooks

        out = plugin_hooks.Outcome()
        out.by, out.refuse = "m/caveman", "no swearing in this repo"
        app = _App(self.t)
        with mock.patch.object(plugin_hooks, "on", lambda *a, **k: out):
            self.assertTrue(plugin_hooks.prompt_refused(app, "damn it"))
        (row,) = self.rows()
        self.assertIn("refused this message", row)
        self.assertIn("/plugin off", row)

    def test_off_the_screen_it_is_the_whole_sentence(self):
        """`-p`'s stderr or a child's log has no fold: a row alone there would
        drop the plugin's words, and nobody's feed is kept clear."""
        import io

        from yvsai.commands import workflows
        from yvsai.core import plugin_hooks

        buf = io.StringIO()
        render.set_transcript(None)
        render.set_sink(buf)
        plugin_hooks.refusal_row(self.t, self.SAID)
        workflows._ran(
            _App(self.t), "tidy", _run("ALL GREEN"), _run("ALL GREEN")._outcome
        )
        shown = " ".join(_SGR.sub("", buf.getvalue()).split())
        self.assertIn("grunt context", shown)
        self.assertIn("/plugin off claude-plugins-official/caveman", shown)
        self.assertIn("ALL GREEN", shown)

    def test_every_door_draws_it(self):
        import inspect

        from yvsai.app import Repl
        from yvsai.commands import config, model
        from yvsai.core.session import Session

        for where in (
            Repl._expansion_refused,
            model,
            config.cmd_set,
            Session,
        ):
            self.assertIn("refusal_row(", inspect.getsource(where), where)


if __name__ == "__main__":
    unittest.main()
