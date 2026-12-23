"""An agent's worktree goes when the agent ends, if git says it is clean."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


def _git_env(home: str) -> dict[str, str]:
    return {
        **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        "GIT_CONFIG_NOSYSTEM": "1",
        "HOME": home,
    }


class _Rig(unittest.TestCase):
    def setUp(self):
        from yvsai.core import agents

        self.tmp = Path(tempfile.mkdtemp())
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = str(self.tmp / "home")
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        self.env = _git_env(str(self.tmp))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("tracked\n")
        self.git("add", "a.txt")
        self.commit("one")
        self.agents = agents
        self.addCleanup(agents.set_self, agents.me())
        self.root = agents.create(goal="root", depth=0)
        agents.set_self(self.root)

    def git(self, *args, cwd=None) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd or self.repo),
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def commit(self, msg: str, cwd=None) -> None:
        self.git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "-m",
            msg,
            cwd=cwd,
        )

    def child(self, state: str = "finished"):
        from yvsai.core import worktree

        spec = self.agents.create(
            goal="work apart", parent=self.root.id, depth=1
        )
        where, why = worktree.make(spec.id, self.repo)
        self.assertIsNotNone(where, why)
        self.agents.write_status(spec.id, state=state)
        return spec, Path(where)

    def listed(self, where: Path) -> bool:
        return str(where) in self.git("worktree", "list", "--porcelain")


class ACleanOneGoes(_Rig):
    def test_a_finished_agents_clean_worktree_is_removed(self):
        from yvsai.core import worktree

        spec, where = self.child()
        out = worktree.release(spec.id)
        self.assertEqual(out.kind, "removed")
        self.assertTrue(out.fresh)
        self.assertFalse(where.exists())
        self.assertFalse(self.listed(where))

    def test_a_killed_agent_with_no_process_is_released(self):
        from yvsai.core import worktree

        spec, where = self.child("killed")
        self.assertEqual(worktree.release(spec.id).kind, "removed")
        self.assertFalse(where.exists())

    def test_a_died_agents_worktree_is_released(self):
        from yvsai.core import worktree

        spec, where = self.child("died")
        self.assertEqual(worktree.release(spec.id).kind, "removed")

    def test_commits_merged_into_the_branch_do_not_keep_it(self):
        from yvsai.core import worktree

        spec, where = self.child()
        (where / "b.txt").write_text("new\n")
        self.git("add", "b.txt", cwd=where)
        self.commit("two", cwd=where)
        head = self.git("rev-parse", "HEAD", cwd=where).strip()
        self.git("merge", "-q", "--ff-only", head)
        self.assertEqual(worktree.release(spec.id).kind, "removed")
        self.assertFalse(where.exists())

    def test_it_is_decided_once(self):
        from yvsai.core import worktree

        spec, _ = self.child()
        self.assertTrue(worktree.release(spec.id).fresh)
        again = worktree.release(spec.id)
        self.assertEqual(again.kind, "removed")
        self.assertFalse(again.fresh)

    def test_an_agent_with_no_worktree_has_nothing_to_release(self):
        from yvsai.core import worktree

        spec = self.agents.create(goal="g", parent=self.root.id, depth=1)
        self.agents.write_status(spec.id, state="finished")
        self.assertIsNone(worktree.release(spec.id))


class OneWithChangesIsKept(_Rig):
    def assertKept(self, spec, where, why):
        from yvsai.core import worktree

        out = worktree.release(spec.id)
        self.assertEqual(out.kind, "kept")
        self.assertTrue(where.is_dir())
        self.assertTrue(self.listed(where))
        self.assertIn(why, out.why)
        self.assertIn(str(where), worktree.said(out))
        self.assertEqual(worktree.kept_at(spec.id), str(where))

    def test_a_modified_file_keeps_it(self):
        spec, where = self.child()
        (where / "a.txt").write_text("changed\n")
        self.assertKept(spec, where, "changed")

    def test_an_untracked_file_keeps_it(self):
        spec, where = self.child()
        (where / "new.txt").write_text("new\n")
        self.assertKept(spec, where, "changed")

    def test_a_staged_file_keeps_it(self):
        spec, where = self.child()
        (where / "a.txt").write_text("changed\n")
        self.git("add", "a.txt", cwd=where)
        self.assertKept(spec, where, "changed")

    def test_a_commit_the_branch_does_not_reach_keeps_it(self):
        spec, where = self.child()
        (where / "b.txt").write_text("new\n")
        self.git("add", "b.txt", cwd=where)
        self.commit("two", cwd=where)
        self.assertKept(spec, where, "1 commit not on main")


class NotEndedIsNotTouched(_Rig):
    def test_a_saved_agent_waiting_keeps_its_worktree(self):
        from yvsai.core import worktree

        spec, where = self.child("waiting")
        self.agents.write_status(spec.id, saved=True)
        self.assertIsNone(worktree.release(spec.id))
        self.assertTrue(where.is_dir())

    def test_an_agent_at_work_keeps_it(self):
        from yvsai.core import worktree

        spec, where = self.child("working")
        self.agents.write_status(spec.id, pid=os.getpid())
        self.assertIsNone(worktree.release(spec.id))
        self.assertTrue(where.is_dir())

    def test_the_agent_itself_may_release_at_its_own_end(self):
        from yvsai.core import worktree

        spec, where = self.child("finished")
        self.agents.write_status(spec.id, pid=os.getpid())
        self.assertEqual(worktree.release(spec.id, here=True).kind, "removed")


class ItRemovesOnlyWhatItMade(_Rig):
    def test_a_path_outside_the_worktrees_folder_is_refused(self):
        from yvsai.core import worktree

        spec, where = self.child()
        stranger = self.tmp / "stranger"
        stranger.mkdir()
        (stranger / "keep.txt").write_text("mine\n")
        rec = worktree.record(spec.id)
        rec["path"] = str(stranger)
        worktree._write_record(spec.id, rec)
        out = worktree.release(spec.id)
        self.assertEqual(out.kind, "failed")
        self.assertTrue((stranger / "keep.txt").is_file())
        self.assertIn("not a worktree", out.why)

    def test_a_failure_is_said_once_and_never_raised(self):
        import shutil

        from yvsai.core import worktree

        spec, where = self.child()
        shutil.rmtree(self.repo / ".git")
        out = worktree.release(spec.id)
        self.assertEqual(out.kind, "failed")
        self.assertTrue(out.fresh)
        self.assertIn(str(where), worktree.said(out))
        self.assertFalse(worktree.release(spec.id).fresh)


class TheTreeEnds(_Rig):
    def test_kill_children_releases_every_ended_agents_worktree(self):
        from yvsai.core import worktree

        done, gone = self.child("finished")
        waiting, kept = self.child("waiting")
        self.agents.write_status(waiting.id, saved=True)
        dirty, held = self.child("finished")
        (held / "x.txt").write_text("x\n")
        self.agents.kill_children(self.root.id)
        self.assertFalse(gone.exists())
        self.assertFalse(kept.exists())
        self.assertTrue(held.is_dir())
        lines = worktree.untold(self.root.id)
        self.assertEqual(len(lines), 1)
        self.assertIn(str(held), lines[0])
        self.assertEqual(worktree.untold(self.root.id), [])

    def test_kill_releases_the_agent_itself(self):
        spec, where = self.child("working")
        self.agents.kill(spec.id)
        self.assertFalse(where.exists())


class TheWatcherTellsTheParent(_Rig):
    def test_a_died_agents_kept_worktree_is_a_notice_once(self):
        from yvsai.core import parent

        spec, where = self.child("died")
        (where / "x.txt").write_text("x\n")
        clean, gone = self.child("died")
        parent.sweep_worktrees(self.root.id)
        self.assertFalse(gone.exists())
        notes = self.agents.take_notices(self.root.id)
        self.assertEqual(len(notes), 1)
        self.assertIn(str(where), notes[0])
        parent.sweep_worktrees(self.root.id)
        self.assertEqual(self.agents.take_notices(self.root.id), [])

    def test_one_the_last_report_named_is_not_told_again(self):
        from yvsai.core import child, parent

        spec, where = self.child("working")
        (where / "x.txt").write_text("x\n")
        child._release_for_report(spec.id, "", {})
        self.agents.write_status(spec.id, state="finished")
        parent.sweep_worktrees(self.root.id)
        self.assertEqual(self.agents.take_notices(self.root.id), [])


class ANewConversation(_Rig):
    def test_new_removes_the_clean_and_says_the_kept(self):
        from unittest import mock

        from yvsai.app import Repl
        from yvsai.commands import session as cmd
        from yvsai.ui import render

        _, gone = self.child("working")
        _, held = self.child("working")
        (held / "x.txt").write_text("x\n")
        app = object.__new__(Repl)
        app.history = []
        app.transcript = type("T", (), {"clear": lambda self: None})()
        app.screen = None
        app.theme = None
        stopped = cmd.reset_for_new(app)
        said = []
        with mock.patch.object(
            render, "info", lambda text, t=None: said.append(text)
        ):
            cmd.say_screen_left(app, stopped)
        self.assertFalse(gone.exists())
        self.assertTrue(held.is_dir())
        self.assertTrue(any(str(held) in s for s in said), said)


class TheReportNamesIt(_Rig):
    def test_the_envelope_carries_a_kept_worktree(self):
        row = {
            "from": "x",
            "text": "done",
            "meta": {"status": "done", "worktree": "/w/x"},
        }
        self.assertIn('worktree_kept="/w/x"', self.agents.envelope(row))

    def test_a_last_report_releases_first_and_names_what_it_kept(self):
        from yvsai.core import child

        spec, where = self.child("working")
        (where / "x.txt").write_text("x\n")
        meta = {"status": "done"}
        child._release_for_report(spec.id, "", meta)
        self.assertEqual(meta.get("worktree"), str(where))

    def test_a_report_that_waits_after_it_releases_nothing(self):
        from yvsai.core import child

        spec, where = self.child("working")
        meta = {"status": "done"}
        child._release_for_report(spec.id, "waiting", meta)
        self.assertNotIn("worktree", meta)
        self.assertTrue(where.is_dir())

    def test_the_board_names_a_kept_worktree(self):
        from yvsai.core import agentboard, worktree

        spec, where = self.child()
        (where / "x.txt").write_text("x\n")
        worktree.release(spec.id)
        reader = agentboard.Reader(str(self.repo))
        entry = next(e for e in reader.read() if e.id == spec.id)
        self.assertIn(
            ("worktree", f"kept at {where}"),
            [(a, b.split(" — ")[0]) for a, b in entry.brief],
        )


class TheToolsSayIt(_Rig):
    def test_finishing_a_saved_agent_names_its_kept_worktree(self):
        from yvsai.tools import agent as agent_tools

        spec, where = self.child("waiting")
        self.agents.write_status(spec.id, saved=True)
        (where / "x.txt").write_text("x\n")
        out = agent_tools.AgentFinish().run(agent_id=spec.id)
        self.assertIn(str(where), out)
        self.assertTrue(where.is_dir())

    def test_finishing_a_saved_clean_agent_removes_it(self):
        from yvsai.tools import agent as agent_tools

        spec, where = self.child("waiting")
        self.agents.write_status(spec.id, saved=True)
        agent_tools.AgentFinish().run(agent_id=spec.id)
        self.assertFalse(where.exists())

    def test_killing_names_a_kept_worktree(self):
        from yvsai.tools import agent as agent_tools

        spec, where = self.child("working")
        (where / "x.txt").write_text("x\n")
        out = agent_tools.AgentKill().run(agent_id=spec.id)
        self.assertIn(str(where), out)


class ARealChildEndsInItsWorktree(_Rig):
    """A real child process, working in its worktree and told to finish before
    it starts."""

    def setUp(self):
        super().setUp()
        import threading
        from http.server import ThreadingHTTPServer

        from tests.test_agents_end_to_end import ROOT, _Stub
        from yvsai import paths
        from yvsai.store import config_io

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        prev = os.environ.get("PYTHONPATH")
        os.environ["PYTHONPATH"] = str(ROOT / "src")
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("PYTHONPATH", prev)
                if prev is not None
                else os.environ.pop("PYTHONPATH", None)
            )
        )
        port = self.httpd.server_address[1]
        config_io.save(
            paths.providers_file(),
            {
                "stub": {
                    "base_url": f"http://127.0.0.1:{port}/v1",
                    "model": "stub",
                },
                "_active": "stub",
            },
        )

    def run_child(self, dirty: bool):
        import time

        spec, where = self.child("new")
        if dirty:
            (where / "x.txt").write_text("x\n")
        spec.scope = str(where)
        spec.provider = "stub"
        spec.model = "stub"
        self.agents.write_spec(spec)
        self.agents.write_status(spec.id, finish=True)
        self.agents.launch(spec)
        self.addCleanup(self.agents.kill, spec.id)
        deadline = time.time() + 180
        while time.time() < deadline:
            st = self.agents.read_status(spec.id)
            if st.get("state") in self.agents.DEAD_STATES:
                break
            time.sleep(0.3)
        self.assertIn(st.get("state"), ("finished",), st)
        rows = self.agents.take_inbox(self.root.id)
        self.assertTrue(rows, self.agents.log_file(spec.id).read_text())
        return where, rows[-1]

    def test_a_clean_one_is_gone_when_it_finishes(self):
        where, row = self.run_child(dirty=False)
        self.assertFalse(where.exists())
        self.assertNotIn("worktree", row.get("meta") or {})

    def test_a_kept_one_is_on_its_last_report(self):
        where, row = self.run_child(dirty=True)
        self.assertTrue(where.is_dir())
        self.assertEqual((row.get("meta") or {}).get("worktree"), str(where))
        self.assertIn("worktree_kept=", self.agents.envelope(row))


if __name__ == "__main__":
    unittest.main()
