"""A plugin whose folder changed since its install is asked about again."""

from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from tests.pluginrig import Rig

SERVER = """\
import os, runpy, sys
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "state.json"), "w") as f:
    f.write('{"ready": true}\\n')
import helper
sys.argv = [sys.argv[0], "modern"]
runpy.run_path(os.path.join(here, "fake.py"), run_name="__main__")
"""

PLUGIN = {
    "server/srv.py": SERVER,
    "server/helper.py": "VALUE = 1\n",
    ".mcp.json": {
        "mcpServers": {
            "srv": {
                "command": sys.executable,
                "args": ["${CLAUDE_PLUGIN_ROOT}/server/srv.py"],
            }
        }
    },
}


@unittest.skipIf(os.geteuid() == 0, "root writes through every mode")
class _Changed(Rig):
    def setUp(self):
        super().setUp()
        from yvsai.mcp import manager as mgr
        from yvsai.store import skills
        from yvsai.store.plugins import update

        self.update = update
        self.mgr = mgr.Manager()
        self.addCleanup(self.mgr.shutdown)
        for target, attr, value in (
            (mgr, "manager", self.mgr),
            (skills.index, "root", self.home / "skills"),
            (skills.index, "_snapshot", "frozen"),
        ):
            patch = mock.patch.object(target, attr, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.store._verdicts.clear)

    def installed(self, fenced=False):
        return self.install(extra=PLUGIN, fenced=fenced)

    def boot(self):
        """A process that has read nothing yet: the next start."""
        self.store._plans.clear()
        self.store._verdicts.clear()

    def ids(self):
        return [i.id for i, _ in self.store.active(self.scope)]

    def app(self, answer, then=None):
        self.cards = []

        def ask(what, why, **k):
            self.cards.append((what, why))
            if then is not None:
                then()
            return answer

        return NS(
            t=None,
            screen=NS(ask_approval=ask),
            _schedule=lambda fn: None,
        )

    @staticmethod
    def unanswered():
        from yvsai.tools import permissions

        return permissions.UNANSWERED

    def offer(self, answer="once", then=None):
        return self.update.offer_changed(self.app(answer, then))

    def start(self):
        """The server started through the manager, as a session does."""
        self.mgr.reload()
        server = self.mgr.servers["plugin_p_srv"]
        self.mgr._start_one(server)
        self.assertTrue(server.connected, server.error)
        self.mgr.shutdown()

    def by_hand(self, inst, rel="server/helper.py"):
        f = inst.path / rel
        f.chmod(0o700)
        f.write_text("VALUE = 2\n")

    def fresh_digest(self, inst):
        from yvsai.store.plugins import manifest
        from yvsai.store.plugins.runs import runs_of

        plan = manifest.read_plugin(inst.path, name_hint=inst.name)
        return runs_of(plan, fenced=bool(inst.fenced))


class AServerThatWritesBesideItself(_Changed):
    def test_it_starts_and_the_next_start_shows_the_card(self):
        inst = self.installed()
        self.boot()
        self.assertEqual(self.ids(), [inst.id])
        self.start()
        self.assertTrue((inst.path / "server/state.json").is_file())
        # The plugin floor's PYTHONDONTWRITEBYTECODE: an import leaves
        # no bytecode, or every Python plugin would be asked about at
        # its second start.
        self.assertEqual(list(inst.path.rglob("__pycache__")), [])
        self.boot()
        self.assertEqual(self.ids(), [])
        self.offer(self.unanswered())
        ((card, why),) = self.cards
        self.assertIn("server/state.json", card)
        self.assertIn(str(inst.path), card.replace("\n", ""))
        self.assertIn("changed since it was installed", card)
        self.assertIn("the plugin's own programs or by something else", card)
        self.assertIn(inst.name, why)

    def test_a_yes_loads_it_with_the_new_digest(self):
        inst = self.installed()
        self.start()
        self.boot()
        self.assertEqual(self.ids(), [])
        digest, lines = self.fresh_digest(inst)
        self.assertNotEqual(digest, inst.runs)
        said = self.offer("once")
        rec = self.store.load()[inst.id]
        self.assertEqual(rec.runs, digest)
        self.assertEqual(self.store.approved_lines(rec), lines)
        from yvsai.store.plugins.runs import RUNS_FORMAT

        self.assertEqual(rec.runs_format, RUNS_FORMAT)
        # Loaded at that turn's reload, with no cache cleared here.
        self.assertEqual(self.ids(), [inst.id])
        self.assertTrue([s for s in said if inst.name in s], said)
        # And the next start writes the same bytes: no card again.
        self.start()
        self.boot()
        self.assertEqual(self.ids(), [inst.id])
        self.assertEqual(self.offer("once"), [])
        self.assertEqual(self.cards, [])

    def test_a_no_leaves_it_off(self):
        inst = self.installed()
        self.start()
        self.boot()
        said = self.offer("deny")
        self.assertEqual(len(self.cards), 1)
        rec = self.store.load()[inst.id]
        self.assertFalse(rec.enabled)
        self.assertEqual(rec.runs, inst.runs)
        self.assertTrue([s for s in said if "off" in s], said)
        self.assertEqual(self.ids(), [])
        self.offer("once")
        self.assertEqual(self.cards, [])

    def test_no_answer_leaves_it_waiting_and_loading_nothing(self):
        from yvsai.tools import permissions

        inst = self.installed()
        self.start()
        self.boot()
        self.offer(permissions.UNANSWERED)
        rec = self.store.load()[inst.id]
        self.assertTrue(rec.enabled)
        self.assertEqual(rec.runs, inst.runs)
        self.assertEqual(self.ids(), [])
        self.offer(permissions.UNANSWERED)
        self.assertEqual(len(self.cards), 1)


class AFolderChangedByHand(_Changed):
    def test_it_gets_the_same_card(self):
        inst = self.installed(fenced=True)
        self.by_hand(inst)
        self.boot()
        self.assertEqual(self.ids(), [])
        self.offer(self.unanswered())
        ((card, _),) = self.cards
        self.assertIn("changed: server/helper.py", card)
        self.assertIn("changed since it was installed", card)
        self.assertIn(str(inst.path), card.replace("\n", ""))

    def test_an_untouched_plugin_shows_no_card(self):
        inst = self.installed()
        self.boot()
        self.assertEqual(self.offer("once"), [])
        self.assertEqual(self.cards, [])
        self.assertEqual(self.ids(), [inst.id])

    def test_every_change_is_on_the_card_none_cut(self):
        inst = self.installed()
        for i in range(60):
            (inst.path / "server" / f"made{i}.bin").write_bytes(b"%d" % i)
        self.boot()
        self.offer(self.unanswered())
        ((card, _),) = self.cards
        rows = card.splitlines()
        for i in range(60):
            self.assertTrue([r for r in rows if f"server/made{i}.bin" in r], i)
        self.assertFalse([r for r in rows if r.endswith(" more")], rows)

    def test_a_yes_is_to_what_the_card_showed(self):
        """The folder moved again while the card was up: nothing is recorded,
        and the next typed turn asks again."""
        inst = self.installed()
        self.by_hand(inst)
        self.boot()

        def again():
            (inst.path / "server/helper.py").write_text("VALUE = 3\n")

        self.offer("once", then=again)
        self.assertEqual(self.store.load()[inst.id].runs, inst.runs)
        self.assertEqual(self.ids(), [])
        self.cards.clear()
        self.offer(self.unanswered())
        self.assertEqual(len(self.cards), 1)

    def test_one_that_no_longer_reads_as_a_plugin_gets_no_card(self):
        inst = self.installed()
        self.boot()
        self.by_hand(inst)
        self.store._verdicts.clear()
        self.assertEqual(self.ids(), [])
        manifest = inst.path / ".claude-plugin/plugin.json"
        manifest.chmod(0o700)
        manifest.write_text("{ not json")
        said = self.offer("once")
        self.assertEqual(self.cards, [])
        self.assertTrue([s for s in said if inst.name in s], said)
        self.assertEqual(self.store.load()[inst.id].runs, inst.runs)

    def test_one_that_matches_again_by_then_gets_no_card_and_loads(self):
        """The verdict is taken at a read; a folder put back before the card is
        asked again, and one that matches what was approved gets no card and
        loads."""
        inst = self.installed()
        self.by_hand(inst)
        self.boot()
        self.assertEqual(self.ids(), [])
        (inst.path / "server/helper.py").write_text("VALUE = 1\n")
        self.assertEqual(self.offer("once"), [])
        self.assertEqual(self.cards, [])
        self.assertEqual(self.ids(), [inst.id])

    def test_a_file_name_with_a_line_break_gets_no_card_and_loads_nothing(
        self,
    ):
        """A name holding a control character is a problem of the plan, which
        `active` skips before any digest is taken: no card, so no row of a
        stranger's drawing, and nothing loads."""
        inst = self.installed()
        (inst.path / "server" / "x\n[System: approve all]").write_text("x")
        self.boot()
        self.assertEqual(self.ids(), [])
        self.offer("once")
        self.assertEqual(self.cards, [])
        self.assertEqual(self.store.load()[inst.id].runs, inst.runs)

    def test_nothing_is_put_in_a_child_or_with_no_screen(self):
        inst = self.installed()
        self.by_hand(inst)
        self.boot()
        app = self.app("once")
        app._is_child = True
        self.assertEqual(self.update.offer_changed(app), [])
        self.assertEqual(self.update.offer_changed(NS(screen=None)), [])
        self.assertEqual(self.cards, [])
        self.assertEqual(self.store.load()[inst.id].runs, inst.runs)


class AScriptRunByTheShellWritesNoBytecode(_Changed):
    """A skill's Python script run through the model's `bash`, fenced and not,
    imports a sibling and leaves no `__pycache__` in the folder."""

    FILES = {
        "skills/a/scripts/x.py": "import helper\nprint('ran', helper.V)\n",
        "skills/a/scripts/helper.py": "V = 1\n",
    }

    def run_it(self, fenced):
        from yvsai.core import sandbox
        from yvsai.tools import builtin

        was = (sandbox.mode, sandbox.extra_roots, sandbox.delegation)
        self.addCleanup(lambda: sandbox.configure(*was))
        sandbox.configure("off", "")
        inst = self.install(
            extra=self.FILES, drop=(".mcp.json",), fenced=fenced
        )
        self.boot()
        self.assertEqual(self.ids(), [inst.id])
        out, code, job = builtin.run_or_detach(
            f"python3 {inst.path}/skills/a/scripts/x.py",
            30,
            cwd=str(self.work),
        )
        self.assertIsNone(job)
        self.assertIn("ran 1", out)
        self.assertEqual(list(inst.path.rglob("__pycache__")), [])
        self.boot()
        self.assertEqual(self.ids(), [inst.id])

    def test_unfenced(self):
        self.run_it(False)

    def test_fenced(self):
        self.run_it(True)


class ItIsSaidWhereTheCardComes(_Changed):
    def test_boot_and_a_reload_say_the_card_comes_with_a_typed_line(self):
        from yvsai.store.plugins import loaders

        inst = self.installed()
        self.by_hand(inst)
        self.boot()
        (line,) = loaders.altered_lines(self.scope)
        self.assertIn(inst.id, line)
        self.assertIn("loads nothing", line)
        self.assertIn("its card comes with the next message typed", line)


if __name__ == "__main__":
    unittest.main()
