"""Folder trust: what a terminal reads of a folder before anybody said so."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from yvsai import paths
from yvsai.core import trust

ASKING = {"YVSAI_NO_TRUST": ""}


class _Home(unittest.TestCase):
    """A home of its own, a HOME of its own, and a folder to work in."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="yvsai-trust-")).resolve()
        self.home = self.tmp / "state"
        self.home.mkdir()
        self.user = self.tmp / "user"
        self.user.mkdir()
        self.work = self.user / "work" / "repo"
        self.work.mkdir(parents=True)
        for k, v in (
            ("YVSAI_HOME", str(self.home)),
            ("HOME", str(self.user)),
        ):
            self.addCleanup(self._put_back, k, os.environ.get(k))
            os.environ[k] = v
        self.was = Path.cwd()
        self.addCleanup(os.chdir, self.was)
        os.chdir(self.work)
        # The gate as the suite runs it: nobody asks, every folder
        # reads as trusted. Put back whatever a test installed.
        self.addCleanup(trust.install, {"YVSAI_NO_TRUST": "1"})
        self.addCleanup(setattr, trust, "on_change", None)

    @staticmethod
    def _put_back(key, value):
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


class TheFile(_Home):
    """`~/.yvsai/trusted.json`, the real path of each folder trusted."""

    def test_it_lives_in_the_home_and_nowhere_else(self):
        self.assertEqual(paths.trusted_file(), self.home / "trusted.json")

    def test_a_folder_nobody_trusted_is_not_trusted(self):
        self.assertFalse(trust.trusted(self.work))

    def test_trusting_a_folder_covers_what_is_under_it(self):
        self.assertTrue(trust.trust(self.work))
        self.assertTrue(trust.trusted(self.work))
        deep = self.work / "src" / "deep"
        deep.mkdir(parents=True)
        self.assertTrue(trust.trusted(deep))
        # A sibling is another folder, and so is the folder above.
        other = self.user / "work" / "other"
        other.mkdir()
        self.assertFalse(trust.trusted(other))
        self.assertFalse(trust.trusted(self.work.parent))

    def test_a_name_that_only_starts_the_same_is_another_folder(self):
        trust.trust(self.work)
        twin = self.user / "work" / "repo-2"
        twin.mkdir()
        self.assertFalse(trust.trusted(twin))

    def test_the_home_folder_covers_only_itself(self):
        # A trust of ~ would otherwise trust every project on the
        # machine.
        trust.trust(self.user)
        self.assertTrue(trust.trusted(self.user))
        self.assertFalse(trust.trusted(self.work))

    def test_the_root_covers_only_itself(self):
        trust.trust("/")
        self.assertTrue(trust.trusted("/"))
        self.assertFalse(trust.trusted(self.work))

    def test_it_is_kept_by_the_real_path(self):
        link = self.user / "link"
        link.symlink_to(self.work)
        trust.trust(link)
        data = json.loads(paths.trusted_file().read_text())
        self.assertEqual(data["folders"], [str(self.work)])
        # And a path through a link to a trusted folder is that folder.
        self.assertTrue(trust.trusted(link / "x"))

    def test_trusting_twice_keeps_one_line(self):
        trust.trust(self.work)
        self.assertFalse(trust.trust(self.work))
        data = json.loads(paths.trusted_file().read_text())
        self.assertEqual(data["folders"], [str(self.work)])

    def test_untrusting_takes_the_folder_off(self):
        trust.trust(self.work)
        self.assertTrue(trust.untrust(self.work))
        self.assertFalse(trust.trusted(self.work))

    def test_a_folder_trusted_through_another_is_not_untrusted_here(self):
        trust.trust(self.work.parent)
        self.assertFalse(trust.untrust(self.work))
        self.assertTrue(trust.trusted(self.work))
        self.assertEqual(trust.covered_by(self.work), str(self.work.parent))

    def test_it_is_the_persons_alone_to_read(self):
        trust.trust(self.work)
        mode = stat.S_IMODE(paths.trusted_file().stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_a_write_leaves_no_temporary_file_behind(self):
        trust.trust(self.work)
        trust.untrust(self.work)
        self.assertEqual(
            sorted(p.name for p in self.home.iterdir()), ["trusted.json"]
        )

    def test_a_broken_file_trusts_nothing_and_says_so_once(self):
        paths.trusted_file().write_text("{not json")
        self.assertFalse(trust.trusted(self.work))
        said = trust.problem()
        self.assertIn("trusted.json", said)
        self.assertIn("nothing", said)
        self.assertEqual(trust.problem(), "", "said twice")

    def test_a_file_of_another_shape_trusts_nothing(self):
        for raw in ('["/"]', '{"folders": "/"}', '{"folders": [3]}'):
            with self.subTest(raw=raw):
                paths.trusted_file().write_text(raw)
                self.assertFalse(trust.trusted(self.work))
                self.assertFalse(trust.trusted("/"))

    def test_a_relative_entry_is_never_read_as_a_folder(self):
        # Every entry is written absolute; a relative one is somebody
        # else's hand
        paths.trusted_file().write_text('{"folders": ["repo", "."]}')
        self.assertFalse(trust.trusted(self.work))

    def test_a_link_in_its_place_is_not_followed(self):
        real = self.tmp / "elsewhere.json"
        real.write_text(json.dumps({"folders": [str(self.work)]}))
        paths.trusted_file().symlink_to(real)
        self.assertFalse(trust.trusted(self.work))

    def test_a_write_over_a_broken_file_starts_it_again(self):
        paths.trusted_file().write_text("{not json")
        trust.trust(self.work)
        self.assertTrue(trust.trusted(self.work))


class TheSeed(_Home):
    """An upgrade asks nowhere it already ran."""

    def ran_in(self, folder: Path, where: str = "roster") -> None:
        (paths.cache_dir() / where / paths._safe_scope(str(folder))).mkdir(
            parents=True, exist_ok=True
        )

    def test_a_folder_a_terminal_opened_in_is_trusted(self):
        old = self.user / "old project"
        old.mkdir()
        self.ran_in(old)
        self.assertEqual(trust.seed_once(), [str(old)])
        self.assertTrue(trust.trusted(old))

    def test_a_folder_a_turn_ended_in_is_trusted(self):
        old = self.user / "notes"
        old.mkdir()
        self.ran_in(old, "world")
        self.assertEqual(trust.seed_once(), [str(old)])

    def test_once_only(self):
        old = self.user / "notes"
        old.mkdir()
        self.ran_in(old)
        trust.seed_once()
        trust.untrust(old)
        self.assertIsNone(trust.seed_once(), "seeded a second time")
        self.assertFalse(trust.trusted(old))

    def test_nothing_to_seed_still_marks_it_done(self):
        self.assertEqual(trust.seed_once(), [])
        self.assertTrue(paths.trusted_file().exists())
        self.assertIsNone(trust.seed_once())

    def test_a_crowded_folder_is_not_listed_but_looked_in(self):
        crowd = self.user / "crowd"
        for i in range(8):
            (crowd / f"other{i}").mkdir(parents=True)
        old = crowd / "my-app"
        old.mkdir()
        self.ran_in(old)
        with mock.patch.object(trust, "DIR_CAP", 4):
            self.assertEqual(trust.seed_once(), [str(old)])

    def test_in_a_crowded_folder_two_spellings_are_still_two(self):
        crowd = self.user / "crowd"
        for i in range(8):
            (crowd / f"other{i}").mkdir(parents=True)
        (crowd / "my-app").mkdir()
        (crowd / "my" / "app").mkdir(parents=True)
        self.ran_in(crowd / "my-app")
        with mock.patch.object(trust, "DIR_CAP", 4):
            self.assertEqual(trust.seed_once(), [])

    def test_a_folder_that_is_gone_is_left_out(self):
        self.ran_in(self.user / "gone")
        self.assertEqual(trust.seed_once(), [])

    def test_a_name_two_folders_fold_to_is_left_out(self):
        (self.user / "a-b").mkdir()
        (self.user / "a" / "b").mkdir(parents=True)
        self.ran_in(self.user / "a-b")
        self.assertEqual(trust.seed_once(), [])

    def test_the_programs_own_folders_are_left_out(self):
        # A subagent's worktree registers in the roster from under the
        # state home; it is not a project anybody opened.
        tree = self.home / "projects" / "p" / "worktrees" / "a1"
        tree.mkdir(parents=True)
        self.ran_in(tree)
        self.assertEqual(trust.seed_once(), [])

    def test_a_file_already_there_is_never_seeded_over(self):
        old = self.user / "notes"
        old.mkdir()
        self.ran_in(old)
        trust.trust(self.work)
        self.assertIsNone(trust.seed_once())
        self.assertFalse(trust.trusted(old))


class TheGate(_Home):
    """What this process withholds: only a terminal asks (`install`, from
    `Repl.run`), and the answer is frozen with the prefix, retaken at its cold
    points."""

    def test_nobody_asking_withholds_nothing_and_writes_nothing(self):
        trust.install({"YVSAI_NO_TRUST": "1"})
        self.assertFalse(trust.withheld())
        self.assertFalse(paths.trusted_file().exists())

    def test_a_terminal_in_a_folder_nobody_trusted_withholds_it(self):
        trust.install(ASKING)
        self.assertTrue(trust.asking())
        self.assertTrue(trust.withheld())

    def test_a_terminal_in_a_trusted_folder_withholds_nothing(self):
        trust.trust(self.work)
        trust.install(ASKING)
        self.assertFalse(trust.withheld())

    def test_the_answer_is_frozen_until_it_is_retaken(self):
        trust.install(ASKING)
        trust.trust(self.work)
        self.assertTrue(trust.withheld(), "moved between cold points")
        trust.retake()
        self.assertFalse(trust.withheld())

    def test_a_change_is_told_to_whoever_listens(self):
        heard = []
        trust.on_change = heard.append
        trust.install(ASKING)
        trust.trust(self.work)
        trust.retake()
        trust.retake()
        self.assertEqual(heard, [True], "told what did not move")

    def test_another_folder_is_asked_of_the_file(self):
        trust.install(ASKING)
        other = self.user / "other"
        other.mkdir()
        trust.trust(other)
        self.assertFalse(trust.withheld(other))
        self.assertTrue(trust.withheld(self.user / "third"))

    def test_the_seed_runs_before_this_terminal_counts_as_one(self):
        trust.install(ASKING)
        self.assertTrue(trust.withheld())

    def test_a_home_that_cannot_be_written_still_asks(self):
        # The seed's write fails; the gate still answers, and on the
        # side that asks, never the trusted default of a process that
        # does not.
        self.home.chmod(0o500)
        self.addCleanup(self.home.chmod, 0o700)
        trust._here = True
        self.assertIsNone(trust.install(ASKING))
        self.assertTrue(trust.withheld())


class TheFileIsThePersons(_Home):
    def setUp(self):
        super().setUp()
        from yvsai.tools.permissions import approvals

        self.a = approvals
        for field in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr, approvals, field, getattr(approvals, field)
            )
        approvals.session_yolo = True
        self.file = paths.trusted_file()

    def test_it_is_protected(self):
        from yvsai.tools import permissions as P

        self.assertIn(str(self.file), P.protected_paths())

    def test_a_command_that_writes_it_is_refused_under_yolo(self):
        for cmd in (
            f"echo x > {self.file}",
            f"cp /tmp/x {self.file}",
            f"sed -i s/a/b/ {self.file}",
            f"tee -a {self.file} < /tmp/x",
        ):
            with self.subTest(cmd=cmd.split()[0]):
                v = self.a.check(cmd)
                self.assertFalse(v.allowed, cmd)
                self.assertFalse(v.needs_prompt, cmd)
                self.assertIn("BLOCKED", str(v.reason or ""))

    def test_the_file_tools_are_refused_and_reading_is_ordinary(self):
        from yvsai.tools.permissions import tool_hardline

        for tool in ("write_file", "edit_file"):
            with self.subTest(tool=tool):
                self.assertIsNotNone(
                    tool_hardline(tool, {"path": str(self.file)})
                )
        self.assertIsNone(tool_hardline("read_file", {"path": str(self.file)}))

    def test_the_call_is_refused_before_it_is_dispatched(self):
        from yvsai.core.harness import call_outcome

        kind, said, _ = call_outcome(
            "stop", "write_file", {"path": str(self.file)}, 0
        )
        self.assertEqual(kind, "hardline")
        self.assertIn("yolo", said.lower())


class _InAFolder(_Home):
    """A folder with its own instructions file, and the prefix's frozen
    snapshot taken afresh round each test."""

    RULES = "# Repo rules\n\nRun the tests with `make check`.\n"

    def setUp(self):
        super().setUp()
        from yvsai.core import projectdoc

        self.pd = projectdoc
        (self.work / "AGENTS.md").write_text(self.RULES)
        projectdoc.refresh()
        self.addCleanup(projectdoc.refresh)

    def asking(self, trusted: bool = False) -> None:
        if trusted:
            trust.trust(self.work)
        trust.install(ASKING)
        self.pd.refresh()


class ThePrefix(_InAFolder):
    """Untrusted, the project file stays out of the frozen prefix and the
    environment block says so; trusted, it rides as it always has."""

    def test_a_folder_nobody_trusted_has_no_project_block(self):
        self.asking()
        self.assertEqual(self.pd.block(), "")

    def test_a_trusted_folder_loads_it(self):
        self.asking(trusted=True)
        self.assertIn("make check", self.pd.block())

    def test_nobody_asking_loads_it_as_before(self):
        # A child, a `-p` run and a scheduled run never install the
        # gate.
        trust.install({"YVSAI_NO_TRUST": "1"})
        self.pd.refresh()
        self.assertIn("make check", self.pd.block())

    def test_the_line_says_it_was_not_loaded_and_why(self):
        self.asking()
        line = self.pd.env_line()
        self.assertIn("AGENTS.md", line)
        self.assertIn("not trusted", line)
        self.assertIn("/trust", line)

    def test_the_line_quotes_nothing_of_the_file(self):
        # Its title is the file's own text, and the prefix has no
        # envelope: a stranger's words do not go there.
        self.asking()
        self.assertNotIn("Repo rules", self.pd.env_line())

    def test_a_trusted_folder_keeps_the_line_it_had(self):
        self.asking(trusted=True)
        line = self.pd.env_line()
        self.assertIn("Repo rules", line)
        self.assertNotIn("not trusted", line)

    def test_trusting_reaches_the_prefix_only_at_a_cold_point(self):
        self.asking()
        trust.trust(self.work)
        self.assertEqual(self.pd.block(), "", "moved mid-session")
        self.pd.refresh()
        self.assertIn("make check", self.pd.block())

    def test_a_compaction_is_not_where_trust_is_retaken(self):
        # The receipt says the next /new or start; a compaction is a
        # cold point for the file's text, never for the answer.
        self.asking()
        trust.trust(self.work)
        self.pd.refresh("compact")
        self.assertEqual(self.pd.block(), "")

    def test_untrusting_takes_it_out_at_the_next_cold_point(self):
        self.asking(trusted=True)
        trust.untrust(self.work)
        self.assertIn("make check", self.pd.block())
        self.pd.refresh()
        self.assertEqual(self.pd.block(), "")

    def test_the_whole_system_message_carries_none_of_it(self):
        from yvsai.core.session import Session
        from yvsai.tools import registry as R

        self.asking()
        s = Session()
        self.addCleanup(
            setattr, R.registry, "tools_enabled", R.registry.tools_enabled
        )
        R.registry.tools_enabled = True
        joined = "\n\n".join(s._system_blocks())
        self.assertNotIn("make check", joined)
        # HARNESS names the container; the container itself is not
        # there.
        self.assertNotIn('<project_instructions file="AGENTS.md"', joined)
        self.assertIn("not trusted", joined)

    def test_no_hook_is_told_a_file_was_read_in(self):
        from yvsai.core import plugin_hooks

        told = []
        was = plugin_hooks.instructions_loaded
        self.addCleanup(setattr, plugin_hooks, "instructions_loaded", was)
        plugin_hooks.instructions_loaded = lambda *a, **k: told.append(a)
        self.asking()
        self.pd.block()
        self.assertEqual(told, [])


class TheNotes(_InAFolder):
    """The other ways the folder's own files reach the model: a nested
    instructions file named as the work reaches it, the offer to record a check
    in the file, and the offer to write one."""

    def test_a_nested_file_is_not_named_in_a_folder_nobody_trusted(self):
        sub = self.work / "pkg" / "x"
        sub.mkdir(parents=True)
        (self.work / "pkg" / "AGENTS.md").write_text("# pkg\n")
        self.asking()
        self.assertIsNone(self.pd.nested_above(sub / "a.py", self.work))

    def test_a_nested_file_is_named_once_it_is_trusted(self):
        sub = self.work / "pkg" / "x"
        sub.mkdir(parents=True)
        (self.work / "pkg" / "AGENTS.md").write_text("# pkg\n")
        self.asking(trusted=True)
        self.assertEqual(
            self.pd.nested_above(sub / "a.py", self.work),
            self.work / "pkg" / "AGENTS.md",
        )

    def test_no_offer_to_record_a_check_in_a_file_not_read(self):
        self.asking()
        self.assertEqual(self.pd.update_note("make test"), "")
        trust.install({"YVSAI_NO_TRUST": "1"})
        self.assertNotEqual(self.pd.update_note("make test"), "")

    def test_no_offer_to_write_one_a_terminal_would_not_read(self):
        (self.work / "AGENTS.md").unlink()
        import subprocess

        subprocess.run(
            ["git", "init", "-q"],
            cwd=self.work,
            check=True,
            capture_output=True,
        )
        self.asking()
        self.assertEqual(self.pd.missing_note(), "")
        trust.install({"YVSAI_NO_TRUST": "1"})
        self.assertNotEqual(self.pd.missing_note(), "")


class TheRepository(_InAFolder):
    """A repository's own `.yvsai/workflows` and its plugin suggestions are
    offered only in a folder somebody trusted."""

    def workflow(self) -> None:
        d = self.work / ".yvsai" / "workflows"
        d.mkdir(parents=True)
        (d / "tidy.js").write_text(
            'export const meta = { name: "tidy", description: "Tidy up." }\n'
            "return 1\n"
        )

    def test_its_workflows_are_not_offered_untrusted(self):
        from yvsai.core import workflow_sources as W

        self.workflow()
        self.asking()
        self.assertNotIn("tidy", W.available(cwd=self.work))
        self.assertIsNone(W.find("tidy", cwd=self.work))
        idx = W.Index()
        idx.refresh(cwd=self.work)
        self.assertNotIn("tidy", [e.name for e in idx.entries])

    def test_its_workflows_are_offered_once_trusted(self):
        from yvsai.core import workflow_sources as W

        self.workflow()
        self.asking(trusted=True)
        self.assertEqual(W.available(cwd=self.work)["tidy"].kind, "repo")

    def test_nobody_asking_offers_them_as_before(self):
        from yvsai.core import workflow_sources as W

        self.workflow()
        trust.install({"YVSAI_NO_TRUST": "1"})
        self.assertIn("tidy", W.available(cwd=self.work))

    def app(self):
        from types import SimpleNamespace as NS

        self.cards = []

        def ask(q):
            self.cards.append(q)
            return [([], "")]

        return NS(
            t=None,
            screen=NS(ask_question=ask),
            _scope="proj",
            _is_child=False,
            _print_run=False,
            cmd=lambda line: None,
        )

    def suggests(self) -> None:
        f = self.work / ".claude" / "settings.json"
        f.parent.mkdir(parents=True)
        f.write_text(json.dumps({"enabledPlugins": {"fmt@tools": True}}))

    def test_its_plugin_suggestions_are_not_offered_untrusted(self):
        from yvsai.store.plugins import suggest

        self.suggests()
        self.asking()
        suggest.offer(self.app(), self.work)
        self.assertEqual(self.cards, [])

    def test_and_are_offered_once_it_is_trusted(self):
        # Not spent by the untrusted start: trusted and retaken at a
        # cold point, the same process asks.
        from yvsai.store.plugins import suggest

        self.suggests()
        self.asking()
        app = self.app()
        suggest.offer(app, self.work)
        trust.trust(self.work)
        trust.retake()
        suggest.offer(app, self.work)
        self.assertEqual(len(self.cards), 1)


def _app(**kw):
    """A stand-in for the terminal: no screen unless one is given, and a
    request already sent unless `_cache_head` says otherwise."""
    from types import SimpleNamespace as NS

    base = dict(t=None, screen=None, _cache_head={"sent": True})
    base.update(kw)
    return NS(**base)


class TheCommand(_InAFolder):
    """`/trust`, `/trust on`, `/trust off`: the typed forms, each a Set row
    saying when it takes effect, since the prefix is frozen."""

    def setUp(self):
        super().setUp()
        from yvsai.commands import trust as T

        self.T = T

    def run_it(self, app, arg):
        from yvsai.core import changes

        with changes.collecting() as got:
            self.T.cmd_trust(app, arg)
        return got

    def test_on_trusts_this_folder_from_the_next_cold_point(self):
        self.asking()
        (c,) = self.run_it(_app(), "on")
        self.assertTrue(trust.trusted(self.work))
        self.assertEqual((c.name, c.old, c.new), ("trust", False, True))
        self.assertEqual(c.tail, "next /new or start")
        self.assertIn("next /new or start", c.said())
        self.assertTrue(trust.withheld(), "moved the prefix mid-session")

    def test_off_takes_it_back(self):
        self.asking(trusted=True)
        (c,) = self.run_it(_app(), "off")
        self.assertFalse(trust.trusted(self.work))
        self.assertEqual((c.old, c.new), (True, False))

    def test_on_twice_is_no_change(self):
        self.asking(trusted=True)
        self.assertEqual(self.run_it(_app(), "on"), [])

    def test_off_where_a_folder_above_is_trusted_says_where(self):
        from yvsai import commands as C

        trust.trust(self.work.parent)
        self.asking()
        lines = C.capture(self.T.cmd_trust, _app(), "off")
        self.assertTrue(trust.trusted(self.work))
        self.assertIn("~/work", " ".join(lines))

    def test_off_where_a_folder_above_is_trusted_is_one_row(self):
        from yvsai import commands as C

        trust.trust(self.work.parent)
        self.asking()
        lines = [ln for ln in C.capture(self.T.cmd_trust, _app(), "off") if ln]
        self.assertIn("┆", lines[0])
        self.assertIn("Trust", lines[0])
        self.assertIn("trusted above", lines[0])

    def test_before_anything_was_sent_it_is_in_force_at_once(self):
        # The boot card's yes: nothing of the prefix has gone out, so
        # it is retaken now and the first request carries the file.
        self.asking()
        (c,) = self.run_it(_app(_cache_head=None), "on")
        self.assertFalse(trust.withheld())
        self.assertIn("make check", self.pd.block())
        self.assertEqual(c.tail, "in force now")

    def test_bare_with_no_screen_prints_the_state(self):
        from yvsai import commands as C

        self.asking()
        lines = " ".join(C.capture(self.T.cmd_trust, _app(), ""))
        self.assertIn("~/work/repo", lines)
        self.assertIn("not trusted", lines)
        self.assertIn("/trust on", lines)

    def test_bare_with_a_screen_opens_its_page(self):
        from types import SimpleNamespace as NS

        opened = []
        self.asking()
        app = _app(screen=NS(dialog=NS(open=opened.append)))
        self.T.cmd_trust(app, "")
        (spec,) = opened
        keys = [r.key for _, rows in spec.tabs for r in rows]
        self.assertEqual(keys, ["trust", "untrust"])

    def test_from_the_phone_it_prints(self):
        from types import SimpleNamespace as NS

        from yvsai import commands as C

        opened = []
        self.asking()
        app = _app(screen=NS(dialog=NS(open=opened.append)), _no_dialog=True)
        lines = C.capture(self.T.cmd_trust, app, "")
        self.assertEqual(opened, [])
        self.assertIn("not trusted", " ".join(lines))

    def test_it_is_registered_as_a_switch_with_a_dialog(self):
        from yvsai import commands as C

        cmd = C.get("trust")
        self.assertTrue(cmd.dialog)
        self.assertTrue(C.is_switch("/trust on"))
        self.assertTrue(C.is_switch("/trust off"))
        self.assertFalse(C.is_switch("/trust"))
        self.assertEqual(sorted(cmd.verbs), ["off", "on"])


class ThePage(_InAFolder):
    """The bare form: the folder, whether it is trusted, and the one move that
    changes it."""

    def spec(self):
        from yvsai.commands import trust as T

        return T.trust_spec(_app())

    def rows(self):
        return {r.key: r for _, rows in self.spec().tabs for r in rows}

    def test_untrusted_offers_trust(self):
        self.asking()
        rows = self.rows()
        self.assertEqual(rows["trust"].line(None), "/trust on")
        self.assertTrue(rows["trust"].closes)
        self.assertFalse(rows["trust"].off)
        self.assertIn("not trusted", rows["untrust"].off)
        self.assertIn("~/work/repo", str(self.spec().subtitle))

    def test_trusted_offers_to_stop(self):
        self.asking(trusted=True)
        rows = self.rows()
        self.assertEqual(rows["untrust"].line(None), "/trust off")
        self.assertIn("already", rows["trust"].off)

    def test_trusted_through_a_folder_above_says_which(self):
        trust.trust(self.work.parent)
        self.asking()
        self.assertIn("~/work", self.rows()["untrust"].off)

    def test_it_says_when_as_a_pick_would_make_it(self):
        from yvsai.commands import trust as T

        self.asking()
        later = {r.key: r for _, rs in self.spec().tabs for r in rs}
        self.assertIn("next /new or start", later["trust"].said())
        self.assertIn("next /new or start", later["untrust"].said())
        first = T.trust_spec(_app(_cache_head=None))
        now = {r.key: r for _, rs in first.tabs for r in rs}
        for key in ("trust", "untrust"):
            self.assertIn("first message", now[key].said())
            self.assertNotIn("/new", now[key].said())

    def test_a_row_names_its_move_beside_it(self):
        # A pick row with no tail repeats its description beside
        # itself, cut, over the same words drawn whole under the list.
        rows = self.rows()
        for key in ("trust", "untrust"):
            self.assertTrue(rows[key].tail)
            self.assertNotIn(rows[key].tail, rows[key].said())


class TheCard(_InAFolder):
    """The card a terminal puts up in a folder nobody trusted: the folder, what
    trusting reads in, and two rows; Esc is not now."""

    def spec(self, closed=None):
        from yvsai.commands import trust as T

        return T.card_spec(_app(), closed or (lambda: None))

    def test_it_asks_about_this_folder(self):
        self.asking()
        spec = self.spec()
        self.assertEqual(spec.title, "Do you trust the files in this folder?")
        self.assertIn("~/work/repo", str(spec.subtitle))

    def test_yes_and_not_now(self):
        self.asking()
        ((_, rows),) = self.spec().tabs
        self.assertEqual(
            [(r.label, r.line(None), r.closes) for r in rows],
            [
                ("Yes, trust this folder", "/trust on", True),
                ("No, not now", "", True),
            ],
        )

    def test_it_names_what_trusting_reads_in(self):
        self.asking()
        ((_, rows),) = self.spec().tabs
        said = rows[0].said()
        self.assertIn("AGENTS.md", said)
        self.assertIn("workflows", said)
        self.assertIn("plugin", said)

    def test_it_names_the_file_a_folder_above_would_load(self):
        # Trusting a subfolder of a repository reads the repository's
        # file: the card says which, so the yes is to what is loaded.
        import subprocess

        subprocess.run(
            ["git", "init", "-q"],
            cwd=self.work,
            check=True,
            capture_output=True,
        )
        sub = self.work / "pkg"
        sub.mkdir()
        os.chdir(sub)
        trust.install(ASKING)
        ((_, rows),) = self.spec().tabs
        self.assertIn("~/work/repo/AGENTS.md", rows[0].said())

    def test_it_is_wanted_only_where_somebody_is_asked(self):
        from yvsai.commands import trust as T

        self.asking()
        self.assertTrue(T.wanted())
        trust.trust(self.work)
        trust.retake()
        self.assertFalse(T.wanted())
        trust.install({"YVSAI_NO_TRUST": "1"})
        self.assertFalse(T.wanted())


class TheTool(_InAFolder):
    """`project_doc` says the file is already in the prompt and to follow it:
    offered only beside a prefix that carries the file, so it goes and comes
    back with the answer (`commands.trust.sync_tool`)."""

    def setUp(self):
        super().setUp()
        from yvsai.commands import trust as T
        from yvsai.tools.registry import registry

        self.T, self.reg = T, registry
        tools, parked = dict(registry.tools), dict(registry.parked)
        unparked = set(registry.unparked)

        def put_back():
            registry.tools.clear()
            registry.tools.update(tools)
            registry.parked.clear()
            registry.parked.update(parked)
            registry.unparked.clear()
            registry.unparked.update(unparked)

        self.addCleanup(put_back)

    def offered(self) -> bool:
        return "project_doc" in self.reg.tools or (
            "project_doc" in self.reg.parked
        )

    def test_a_folder_nobody_trusted_has_no_project_doc(self):
        from yvsai.tools.project_doc import ProjectDoc

        self.reg.add_tool(ProjectDoc())
        self.reg.parked["project_doc"] = ProjectDoc()
        self.asking()
        self.T.sync_tool()
        self.assertFalse(self.offered())

    def test_trusted_at_a_cold_point_it_comes_back(self):
        from types import SimpleNamespace as NS

        gated = []
        self.asking()
        self.T.wire(NS(gate_tool=gated.append))
        self.T.sync_tool()
        trust.trust(self.work)
        self.pd.refresh()
        self.assertIn("project_doc", self.reg.tools)
        self.assertEqual([t.name for t in gated], ["project_doc"])

    def test_with_no_file_nothing_is_offered(self):
        (self.work / "AGENTS.md").unlink()
        self.asking(trusted=True)
        self.T.sync_tool()
        self.assertFalse(self.offered())


class TheBoot(_InAFolder):
    """`Repl._offer_trust`: the card before the setup card, the setup card and
    the telemetry notice once it has gone, and never behind the worker its yes
    started."""

    def setUp(self):
        super().setUp()
        from yvsai.tools.registry import registry

        tools, parked = dict(registry.tools), dict(registry.parked)

        def put_back():
            registry.tools.clear()
            registry.tools.update(tools)
            registry.parked.clear()
            registry.parked.update(parked)

        self.addCleanup(put_back)
        self.ran = []

    def stub(self, dialog=True, worker=None):
        from types import SimpleNamespace as NS

        self.opened = []
        from yvsai.ui import theme

        queued = []
        app = NS(
            t=theme.get("fool"),
            screen=NS(
                app=NS(pre_run_callables=queued),
                dialog=NS(open=self.opened.append) if dialog else None,
            ),
            _worker=worker,
            _schedule=lambda fn: fn(),
            _trust_seeded=None,
        )
        return app

    def after(self, app):
        # What the setup and notice offers do: queue a pre-run
        # callable.
        def later():
            self.ran.append("after")
            app.screen.app.pre_run_callables.append(
                lambda: self.ran.append("setup")
            )

        return later

    def offer(self, app):
        from yvsai.app import Repl

        return Repl._offer_trust(app, self.after(app))

    def test_a_folder_nobody_trusted_puts_the_card_up_first(self):
        self.asking()
        app = self.stub()
        self.assertTrue(self.offer(app))
        self.assertEqual(self.ran, [], "setup offered before the card")
        (call,) = app.screen.app.pre_run_callables
        call()
        (spec,) = self.opened
        self.assertEqual(spec.title, "Do you trust the files in this folder?")
        self.assertEqual(self.ran, [])

    def test_once_it_has_gone_the_setup_offer_runs(self):
        self.asking()
        app = self.stub()
        self.offer(app)
        q = app.screen.app.pre_run_callables
        q.pop()()
        self.opened[0].on_close()
        self.assertEqual(self.ran, ["after", "setup"])
        self.assertEqual(q, [])

    def test_it_waits_for_the_line_its_yes_started(self):
        import threading
        import time

        go = threading.Event()
        w = threading.Thread(target=go.wait, daemon=True)
        w.start()
        self.asking()
        app = self.stub(worker=w)
        self.offer(app)
        app.screen.app.pre_run_callables.pop()()
        self.opened[0].on_close()
        time.sleep(0.1)
        self.assertEqual(self.ran, [], "setup queued behind /trust on")
        app._worker = None
        go.set()
        for _ in range(200):
            if self.ran:
                break
            time.sleep(0.01)
        self.assertEqual(self.ran, ["after", "setup"])

    def test_a_trusted_folder_puts_nothing_up(self):
        self.asking(trusted=True)
        app = self.stub()
        self.assertFalse(self.offer(app))
        self.assertEqual(app.screen.app.pre_run_callables, [])

    def test_no_dialog_to_put_it_on_goes_straight_on(self):
        self.asking()
        app = self.stub(dialog=False)
        self.offer(app)
        q = app.screen.app.pre_run_callables
        q.pop()()
        # Inside the pre-run walk, which runs what the offer queued.
        self.assertEqual(self.ran, ["after"])
        self.assertEqual(len(q), 1)

    def test_the_tool_goes_with_the_file(self):
        from yvsai.tools.project_doc import ProjectDoc
        from yvsai.tools.registry import registry

        registry.add_tool(ProjectDoc())
        self.asking()
        self.offer(self.stub())
        self.assertNotIn("project_doc", registry.tools)
        self.assertIsNotNone(trust.on_change)

    def test_the_seed_is_said(self):
        from yvsai import commands as C

        self.asking(trusted=True)
        app = self.stub()
        app._trust_seeded = ["/a", "/b"]
        lines = " ".join(C.capture(self.offer, app))
        self.assertIn("2 folders", lines)

    def test_the_order_in_run(self):
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl.run)
        self.assertLess(
            src.index("trust_gate.install("), src.index("self.boot()")
        )
        # The setup card and the notice are what the card's close runs.
        at = [
            src.index(x)
            for x in (
                "def _then()",
                "self._offer_setup(fresh)",
                "self._offer_notice()",
                "if not self._offer_trust(_then):",
                "self._start_update_check()",
            )
        ]
        self.assertEqual(at, sorted(at))


from tests.dialog_rig import Rig, press  # noqa: E402


class _OnTheScreen(_InAFolder, Rig):
    """A real Screen, drawn into a grid and driven through its own key
    processor, in a folder of the test's own."""

    def setUp(self):
        _InAFolder.setUp(self)
        Rig.setUp(self)
        from yvsai.commands import trust as T

        self.T = T
        self.closed: list[int] = []

    def card(self):
        self.asking()
        self.sc.dialog.open(
            self.T.card_spec(_app(), lambda: self.closed.append(1))
        )

    def page(self, trusted=False):
        self.asking(trusted=trusted)
        self.sc.dialog.open(self.T.trust_spec(_app()))


class TheCardOnTheScreen(_OnTheScreen):
    COLS, ROWS = 80, 24

    def test_it_names_the_folder_and_both_rows(self):
        self.card()
        rows = self.grid()
        self.row_with(rows, "Do you trust the files in this folder?")
        self.row_with(rows, "~/work/repo")
        self.row_with(rows, "Yes, trust this folder")
        self.row_with(rows, "No, not now")
        # What trusting reads in, under the rows for the highlighted
        # one.
        self.row_with(rows, "AGENTS.md")

    def test_no_row_is_wider_than_the_screen(self):
        self.card()
        for r in self.grid():
            self.assertLessEqual(len(r.rstrip()), self.COLS)

    def test_a_long_folder_leaves_the_question_whole(self):
        # The real screen: the top rule gives the subtitle its room
        # first, and a session folder's path left the question as
        # "…folder?".
        deep = self.work / "scratchpad" / "shot" / "kit" / "run" / "onb"
        deep.mkdir(parents=True)
        os.chdir(deep)
        self.card()
        top = self.row_with(self.grid(), "folder?")
        self.assertIn("Do you trust the files in this folder?", top)
        self.assertIn("/run/onb", top)

    def test_enter_is_yes(self):
        self.card()
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/trust on"])
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(self.closed, [1])

    def test_down_and_enter_is_not_now(self):
        self.card()
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(self.closed, [1])

    def test_escape_is_not_now_and_sends_nothing(self):
        self.card()
        press(self.sc, "escape")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(self.closed, [1])


class TheCardWide(TheCardOnTheScreen):
    COLS, ROWS = 120, 30


class ThePageOnTheScreen(_OnTheScreen):
    COLS, ROWS = 80, 24

    def test_untrusted_it_offers_trust_and_says_why_not_the_other(self):
        self.page()
        rows = self.grid()
        self.row_with(rows, "~/work/repo · not trusted")
        self.row_with(rows, "Trust this folder")
        self.assertIn("Not trusted", self.row_with(rows, "Stop trusting"))
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/trust on"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_trusted_it_opens_on_stop_trusting(self):
        self.page(trusted=True)
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/trust off"])

    def test_the_description_is_drawn_once(self):
        # Under the list, for the highlighted row; not cut beside it
        # too.
        self.page()
        row = self.row_with(self.grid(), "Trust this folder")
        self.assertNotIn("project's rules", row)
        self.assertIn("read its files in", row)

    def test_escape_sends_nothing(self):
        self.page()
        press(self.sc, "escape")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.sc.dialog.is_open)


class ThePageWide(ThePageOnTheScreen):
    COLS, ROWS = 120, 30


class TheSuite(unittest.TestCase):
    """Every home a test makes is a folder nobody trusted, and the card would
    sit over every pty-driven boot as the setup card would."""

    def test_the_suite_runs_with_the_card_off(self):
        self.assertEqual(os.environ.get("YVSAI_NO_TRUST"), "1")

    def test_a_pty_boot_runs_with_it_off_unless_asked(self):
        import inspect

        from tests import pty_screen

        src = inspect.getsource(pty_screen.Driver)
        # In the base the driver builds (`boot_env`), so a test's own
        # env= turns the card back on by naming the key.
        base = pty_screen.boot_env("/nowhere", 80, 24)
        self.assertEqual(base.get("YVSAI_NO_TRUST"), "1")
        self.assertLess(src.index("boot_env("), src.index("self.env.items()"))

    def test_the_smoke_run_too(self):
        from tests import dist_smoke

        self.assertEqual(dist_smoke.ENV.get("YVSAI_NO_TRUST"), "1")


if __name__ == "__main__":
    unittest.main()
