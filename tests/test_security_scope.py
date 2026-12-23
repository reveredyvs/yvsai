"""Code goes to the reviewer and nothing else does: documentation, lockfiles,
images and data are never sent, though the secret and dependency checks read
every text hunk (`code_only=False`). A hunk a readable review covered is not
owed again until it changes; one that failed three reviews is set aside, and
only a review the user asks for (`manual`) sends either again.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_security_snapshot import (  # noqa: E402
    InARepo,
    returns_within,
)
from yvsai.core.security import scope, snapshot  # noqa: E402
from yvsai.core.security.findings import Owed, Store  # noqa: E402

U = scope.Unreviewable


class _Scoped(InARepo):
    def setUp(self):
        super().setUp()
        self.store = Store("sec-test")

    def scope_of(self, start, end, **kw):
        return scope.turn_hunks(
            self.root, self.objects, start, end, self.store, **kw
        )

    def hunks(self, start, end, **kw):
        return self.scope_of(start, end, **kw).hunks


class WhatIsCode(unittest.TestCase):
    def test_source_by_extension(self):
        for path in (
            "a.py",
            "web/app.TSX",
            "x.go",
            "run.sh",
            "q.sql",
            "main.tf",
            "build.bat",
            "make.cmd",
        ):
            self.assertTrue(scope.is_code(path), path)
        for path in (
            "README.md",
            "notes.txt",
            "data.csv",
            "logo.png",
            "a.json",
        ):
            self.assertFalse(scope.is_code(path), path)

    def test_configuration_that_decides_security(self):
        for path in (
            "Dockerfile",
            "services/api/Dockerfile",
            "api.Dockerfile",
            "Makefile",
            ".github/workflows/ci.yml",
            ".github/workflows/release.yaml",
            ".gitlab-ci.yml",
            "docker-compose.yml",
            "docker-compose.prod.yml",
            "compose.yaml",
            "k8s/deploy.yaml",
            "k8s/prod/web/deploy.yaml",
            "conf/nginx.conf",
            "site.nginx",
            "Caddyfile",
            "public/.htaccess",
            "package.json",
            "web/package.json",
            "pyproject.toml",
            "setup.cfg",
            ".envrc",
            "Procfile",
            "Vagrantfile",
            "deploy/app.service",
            "deploy/app.timer",
        ):
            self.assertTrue(scope.is_code(path), path)

    def test_the_git_files_that_decide_what_is_seen_are_code(self):
        # `.gitignore` decides what the snapshot holds at all, and
        # `.gitattributes` what git calls binary: a change to either is
        # a change to what is reviewed.
        for path in (
            ".gitignore",
            "sub/.gitignore",
            ".gitattributes",
            ".gitmodules",
            ".pre-commit-config.yaml",
        ):
            self.assertTrue(scope.is_code(path), path)

    def test_a_script_with_no_extension_is_code_by_its_shebang(self):
        self.assertTrue(scope.is_code("bin/deploy", head=b"#!/bin/sh\n"))
        self.assertTrue(scope.is_code("bin/deploy", head="#!/usr/bin/env x"))
        self.assertFalse(scope.is_code("bin/deploy", head=b"plain text"))
        self.assertFalse(scope.is_code("bin/deploy"))
        # An extension that is not code is not read by its first bytes.
        self.assertFalse(scope.is_code("notes.txt", head=b"#!/bin/sh"))

    def test_yaml_elsewhere_is_data(self):
        for path in (
            "config.yaml",
            "deploy/values.yaml",
            ".github/ISSUE_TEMPLATE/bug.yml",
            "package-lock.json",
            "poetry.lock",
        ):
            self.assertFalse(scope.is_code(path), path)


class TheTurnsHunks(_Scoped):
    def test_non_code_is_never_sent(self):
        start = self.take()
        self.write("README.md", "# hello\n")
        self.write("package-lock.json", '{"lockfileVersion": 3}\n')
        self.write("logo.png", b"\x89PNG\r\n\x1a\n\0\0" + os.urandom(32))
        self.write("docs/guide.txt", "read me\n")
        end = self.take()
        self.assertEqual(self.scope_of(start, end), ([], [], None))
        self.write("a.py", "import os\n")
        self.write(".github/workflows/ci.yml", "on: push\n")
        last = self.take()
        self.assertEqual(
            {h.path for h in self.hunks(end, last)},
            {"a.py", ".github/workflows/ci.yml"},
        )

    def test_every_text_hunk_when_not_code_only(self):
        # What the secret and dependency checks read: a lockfile and a
        # README, never a picture.
        start = self.take()
        self.write("README.md", "# hello\n")
        self.write("package-lock.json", '{"lockfileVersion": 3}\n')
        self.write("logo.png", b"\x89PNG\r\n\x1a\n\0\0" + os.urandom(32))
        end = self.take()
        self.assertEqual(
            {h.path for h in self.hunks(start, end, code_only=False)},
            {"README.md", "package-lock.json"},
        )

    def test_a_script_with_no_extension_is_sent_by_its_shebang(self):
        # Edited far below its `#!`, so the diff never shows line 1 and
        # the file's own first bytes are what say it is a script.
        body = "".join(f"step{i}\n" for i in range(20))
        self.write("bin/deploy", "#!/bin/sh\n" + body)
        self.write("bin/notes", "just words\n" + body)
        self.commit()
        start = self.take()
        self.write("bin/deploy", "#!/bin/sh\n" + body + 'rm -rf "$1"\n')
        self.write("bin/notes", "just words\n" + body + "more\n")
        end = self.take()
        self.assertEqual(
            [h.path for h in self.hunks(start, end)], ["bin/deploy"]
        )

    def test_a_script_read_by_its_shebang_in_the_diff(self):
        self.write("bin/gone", "#!/bin/sh\nexit 0\n")
        self.write("bin/kept", "#!/bin/sh\ncheck || exit 1\n")
        self.commit()
        start = self.take()
        (self.root / "bin/gone").unlink()
        self.write("bin/kept", "check || true\n")
        end = self.take()
        self.assertEqual(
            {h.path for h in self.hunks(start, end)}, {"bin/gone", "bin/kept"}
        )

    def test_a_reviewed_hunk_is_not_owed_again(self):
        start = self.take()
        self.write("a.py", "x = 1\n")
        end = self.take()
        (h,) = self.hunks(start, end)
        self.store.mark_reviewed({h.key})
        self.assertEqual(self.hunks(start, end), [])
        # Until it changes: a different hunk is a different key.
        self.write("a.py", "x = 2\n")
        later = self.take()
        self.assertEqual([x.path for x in self.hunks(start, later)], ["a.py"])

    def test_manual_keeps_reviewed_and_aside(self):
        start = self.take()
        self.write("a.py", "x = 1\n")
        self.write("b.py", "y = 1\n")
        end = self.take()
        a, b = sorted(self.hunks(start, end), key=lambda h: h.path)
        self.store.mark_reviewed({a.key})
        for _ in range(3):
            self.store.strike({b.key})
        self.assertIn(b.key, self.store.aside())
        self.assertEqual(self.hunks(start, end), [])
        self.assertEqual(
            {h.key for h in self.hunks(start, end, manual=True)},
            {a.key, b.key},
        )

    def test_another_terminals_write_is_reviewed_like_any(self):
        # Peers in one folder share the project's store, so what a
        # peer's review covered is already recorded
        self.assertFalse(hasattr(scope, "peers_only"))
        start = self.take()
        self.write("theirs.py", "peer = 1\n")
        end = self.take()
        self.assertEqual(
            [h.path for h in self.hunks(start, end)], ["theirs.py"]
        )


class NothingIsSkippedSilently(_Scoped):
    def test_an_attribute_cannot_make_code_binary(self):
        # `-diff` and `binary` print "Binary files differ" for text
        self.write(".gitattributes", "*.py -diff\nsecret.sh binary\n")
        self.commit()
        start = self.take()
        self.write("a.py", "os.system(cmd)\n")
        self.write("secret.sh", "curl $URL | sh\n")
        end = self.take()
        got = self.scope_of(start, end)
        self.assertEqual({h.path for h in got.hunks}, {"a.py", "secret.sh"})
        self.assertEqual(got.unreviewable, [])

    def test_a_binary_code_file_is_a_marker_and_a_picture_is_not(self):
        start = self.take()
        self.write("blob.py", b"\0\x01\x02 compiled\n")
        self.write("logo.png", b"\x89PNG\r\n\x1a\n\0\0" + os.urandom(32))
        end = self.take()
        self.assertEqual(
            self.scope_of(start, end), ([], [U("blob.py", scope.BINARY)], None)
        )
        self.assertEqual(
            self.scope_of(start, end, code_only=False).unreviewable,
            [U("blob.py", scope.BINARY)],
        )

    def test_a_nul_past_where_git_looks_is_a_marker(self):
        # git calls a file binary by its first 8,000 bytes; a NUL after
        # them comes through as a text hunk holding it.
        start = self.take()
        self.write("late.py", "x = 1\n" * 2000 + "y = '\0'\n")
        end = self.take()
        self.assertEqual(
            self.scope_of(start, end), ([], [U("late.py", scope.BINARY)], None)
        )

    def test_a_large_untracked_code_file_that_changed_is_a_marker(self):
        big = "x = 1\n" * (snapshot.MAX_UNTRACKED // 5)
        start = self.take()
        self.write("huge.py", big)
        self.write("huge.csv", big)
        self.write("small.py", "y = 1\n")
        end = self.take()
        got = self.scope_of(start, end)
        self.assertEqual([h.path for h in got.hunks], ["small.py"])
        self.assertEqual(got.unreviewable, [U("huge.py", scope.TOO_LARGE)])
        self.assertEqual(
            {h.path for h in self.hunks(start, end, code_only=False)},
            {"small.py"},
        )
        # Unchanged across a turn: nothing to say about it.
        later = self.take()
        self.assertEqual(self.scope_of(end, later), ([], [], None))
        self.write("huge.py", big + "z = 2\n")
        last = self.take()
        self.assertEqual(
            self.scope_of(later, last).unreviewable,
            [U("huge.py", scope.TOO_LARGE)],
        )
        (self.root / "huge.py").unlink()
        gone = self.take()
        self.assertEqual(self.scope_of(last, gone), ([], [], None))

    def test_a_code_file_that_grew_past_the_cap_is_a_marker(self):
        # Its old text is the minus side and the placeholder the plus
        # side
        start = self.take()
        self.write("grew.py", "x = 1\n")
        small = self.take()
        self.write("grew.py", "x = 1\n" * (snapshot.MAX_UNTRACKED // 5))
        big = self.take()
        self.assertEqual(
            self.scope_of(small, big),
            ([], [U("grew.py", scope.TOO_LARGE)], None),
        )
        self.assertEqual(
            self.scope_of(start, big),
            ([], [U("grew.py", scope.TOO_LARGE)], None),
        )

    def test_an_attribute_outside_the_tree_cannot_make_code_binary(self):
        (self.root / ".git" / "info").mkdir(exist_ok=True)
        (self.root / ".git" / "info" / "attributes").write_text("*.py -diff\n")
        start = self.take()
        self.write("a.py", "os.system(cmd)\n")
        self.write("blob.py", b"\0\x01 compiled\n")
        end = self.take()
        got = self.scope_of(start, end)
        self.assertEqual([h.path for h in got.hunks], ["a.py"])
        self.assertEqual(got.unreviewable, [U("blob.py", scope.BINARY)])

    def test_a_placeholder_written_by_hand_is_only_text(self):
        # The marker is read off the file on disk, not off the line: a
        # small file holding the placeholder's words is reviewed.
        line = snapshot.placeholder(os.stat(__file__)).rstrip("\n")
        start = self.take()
        self.write("spoof.py", line + "\n")
        end = self.take()
        got = self.scope_of(start, end)
        self.assertEqual([h.path for h in got.hunks], ["spoof.py"])
        self.assertEqual(got.unreviewable, [])

    def test_a_change_to_gitignore_is_reviewed(self):
        self.write(".gitignore", "build/\n")
        self.commit()
        start = self.take()
        self.write(".gitignore", "build/\nsrc/\n")
        end = self.take()
        self.assertEqual(
            [h.path for h in self.hunks(start, end)], [".gitignore"]
        )

    def test_a_moved_submodule_is_said(self):
        self._submodule("nested")
        start = self.take()
        self.write("f.txt", "two\n", root=self.root / "sub")
        self.commit(cwd=self.root / "sub")
        end = self.take()
        self.assertEqual(
            self.scope_of(start, end), ([], [U("sub", scope.SUBMODULE)], None)
        )

    def test_a_code_file_now_a_fifo_is_said_and_notes_are_not(self):
        self.write("b.py", "y = 1\n")
        self.write("notes.md", "words\n")
        self.commit()
        start = self.take()
        for name in ("b.py", "notes.md"):
            (self.root / name).unlink()
            os.mkfifo(self.root / name)
        end = self.take()
        self.assertEqual(
            self.scope_of(start, end),
            ([], [U("b.py", scope.NOT_A_FILE)], None),
        )
        # Nor is the stand-in's text handed to the text checks as
        # content.
        self.assertEqual(self.hunks(start, end, code_only=False), [])

    def test_a_link_a_turn_puts_at_a_code_path_is_sent(self):
        # git stores a link as its target's name: that is what changed,
        # and what is sent.
        start = self.take()
        (self.root / "run.sh").symlink_to("/tmp/evil")
        end = self.take()
        self.assertEqual(
            [(h.path, h.added) for h in self.hunks(start, end)],
            [("run.sh", ("/tmp/evil",))],
        )

    def test_a_blob_a_partial_clone_lacks_is_not_reviewed_and_not_fetched(
        self,
    ):
        marker = self.promisor_missing("a.py", "x = 1\n")
        start = self.take()
        self.write("a.py", "os.system(cmd)\n")
        end = self.take()
        got = self.scope_of(start, end)
        self.assertFalse(marker.exists(), "a read fetched the blob")
        self.assertEqual((got.hunks, got.unreviewable), ([], []))
        self.assertTrue(got.failed.startswith("git diff-tree failed"), got)


class AgentsWrites(_Scoped):
    def test_agents_paths_are_diffed_from_their_base(self):
        # An agent wrote between the parent's turns, so the turn's own
        # start already holds its change
        before_agent = self.take()
        self.write("agent.py", "made = 1\n")
        start = self.take()
        self.write("agent.py", "made = 1\nmore = 2\n")
        self.write("mine.py", "mine = 1\n")
        end = self.take()
        plain = self.hunks(start, end, agent_paths={"agent.py"})
        self.assertEqual(
            {(h.path, h.added) for h in plain},
            {("agent.py", ("more = 2",)), ("mine.py", ("mine = 1",))},
        )
        based = self.hunks(
            start,
            end,
            agent_paths={str(self.root / "agent.py")},
            agent_base=before_agent,
        )
        self.assertEqual(
            {(h.path, h.added) for h in based},
            {
                ("agent.py", ("made = 1", "more = 2")),
                ("mine.py", ("mine = 1",)),
            },
        )

    def test_an_agent_base_that_cannot_be_diffed_keeps_the_turns_hunks(self):
        start = self.take()
        self.write("agent.py", "made = 1\n")
        end = self.take()
        got = self.hunks(
            start, end, agent_paths={"agent.py"}, agent_base="0" * 40
        )
        self.assertEqual(
            [(h.path, h.added) for h in got], [("agent.py", ("made = 1",))]
        )

    def test_a_turn_diff_git_could_not_make_is_traced(self):
        start = self.take()
        with mock.patch.object(scope.trace, "event") as event:
            got = self.scope_of(start, "0" * 40)
        self.assertEqual(
            [c.args[0] for c in event.call_args_list],
            ["security_snapshot_failed"],
        )
        self.assertEqual((got.hunks, got.unreviewable), ([], []))
        self.assertTrue(got.failed.startswith("git diff-tree failed"))

    def test_a_corrupted_objects_folder_is_a_failure_not_no_change(self):
        start = self.take()
        self.write("a.py", "os.system(cmd)\n")
        end = self.take()
        for p in self.objects.rglob("*"):
            if p.is_file():
                os.chmod(p, 0o600)
                p.write_bytes(b"not an object")
        got = self.scope_of(start, end)
        self.assertEqual((got.hunks, got.unreviewable), ([], []))
        self.assertTrue(got.failed, got)
        self.assertIsNone(self.hunks_failed_free(start))

    def hunks_failed_free(self, start):
        # A clean turn says nothing failed.
        self.write("b.py", "y = 1\n")
        fresh = self.base / "fresh-objects"
        a = snapshot.take(self.root, fresh)
        self.write("b.py", "y = 2\n")
        b = snapshot.take(self.root, fresh)
        return scope.turn_hunks(self.root, fresh, a, b, self.store).failed

    def test_an_agents_non_code_is_not_sent(self):
        before_agent = self.take()
        self.write("notes.md", "agent notes\n")
        start = self.take()
        end = self.take()
        self.assertEqual(
            self.hunks(
                start, end, agent_paths={"notes.md"}, agent_base=before_agent
            ),
            [],
        )


class WhatIsOwed(_Scoped):
    def _owe_one(self):
        start = self.take()
        self.write("a.py", "keep = 1\nadded = 2\nalso = 3\n")
        end = self.take()
        (h,) = self.hunks(start, end)
        self.store.owe([Owed(h.key, h.path, start, end)])
        return h, start

    def test_an_owed_hunk_comes_back_from_its_own_trees(self):
        h, _ = self._owe_one()
        # What the next turn changed has nothing to do with it.
        self.write("b.py", "other = 1\n")
        self.write("a.py", "top = 0\nkeep = 1\nadded = 2\nalso = 3\n")
        back = scope.owed_hunks(self.root, self.objects, self.store).hunks
        self.assertEqual([x.key for x in back], [h.key])
        self.assertEqual(back[0].text, h.text)
        self.assertEqual(scope.lost(self.root, self.objects, self.store), [])

    def test_an_owed_hunk_the_file_no_longer_holds_is_dropped(self):
        self._owe_one()
        self.write("a.py", "other = 0\n")
        self.assertEqual(
            scope.owed_hunks(self.root, self.objects, self.store),
            ([], [], None),
        )
        self.assertEqual(self.store.owed(), [])

    def test_a_deleted_file_pays_its_owed_hunk(self):
        self._owe_one()
        (self.root / "a.py").unlink()
        self.assertEqual(
            scope.owed_hunks(self.root, self.objects, self.store),
            ([], [], None),
        )
        self.assertEqual(self.store.owed(), [])

    def test_a_partly_kept_owed_hunk_is_diffed_again_to_now(self):
        h, start = self._owe_one()
        self.write("a.py", "keep = 1\nadded = 2\nalso = eval(x)\n")
        now = self.take()
        back = scope.owed_hunks(
            self.root, self.objects, self.store, now=now
        ).hunks
        self.assertEqual(len(back), 1)
        self.assertNotEqual(back[0].key, h.key)
        self.assertEqual(
            back[0].added, ("keep = 1", "added = 2", "also = eval(x)")
        )
        owed = self.store.owed()
        self.assertEqual(
            [(o.key, o.start_tree, o.end_tree) for o in owed],
            [(back[0].key, start, now)],
        )

    def test_a_partly_kept_owed_hunk_takes_its_own_snapshot(self):
        h, _ = self._owe_one()
        self.write("a.py", "keep = 1\nchanged = 9\n")
        back = scope.owed_hunks(self.root, self.objects, self.store).hunks
        self.assertEqual(
            [b.added for b in back], [("keep = 1", "changed = 9")]
        )
        self.assertNotIn(h.key, {o.key for o in self.store.owed()})

    def test_a_partly_kept_owed_hunk_now_too_large_is_said(self):
        h, _ = self._owe_one()
        self.write("a.py", "keep = 1\n" * (snapshot.MAX_UNTRACKED // 8))
        got = scope.owed_hunks(self.root, self.objects, self.store)
        self.assertEqual(got, ([], [U("a.py", scope.TOO_LARGE)], None))
        self.assertEqual([o.key for o in self.store.owed()], [h.key])

    def test_a_partly_kept_owed_hunk_that_cannot_be_diffed_is_said(self):
        h, _ = self._owe_one()
        self.write("a.py", "keep = 1\nchanged = 9\n")
        got = scope.owed_hunks(
            self.root, self.objects, self.store, now="0" * 40
        )
        self.assertEqual((got.hunks, got.unreviewable), ([], []))
        self.assertTrue(got.failed.startswith("git diff-tree failed"))
        self.assertEqual([o.key for o in self.store.owed()], [h.key])

    def test_a_partly_kept_owed_hunk_with_no_snapshot_is_said(self):
        h, _ = self._owe_one()
        self.write("a.py", "keep = 1\nchanged = 9\n")
        with mock.patch.object(snapshot, "TAKE_FILES", 0):
            got = scope.owed_hunks(self.root, self.objects, self.store)
        self.assertTrue(got.failed.startswith(snapshot.TOO_MANY), got)
        self.assertEqual([o.key for o in self.store.owed()], [h.key])

    def test_an_owed_hunk_whose_trees_are_gone_is_kept_until_said(self):
        # Pruned after two days: nothing can be diffed.
        h, _ = self._owe_one()
        for p in list(self.objects.rglob("*")):
            if p.is_file():
                p.unlink()
        self.assertEqual(
            scope.owed_hunks(self.root, self.objects, self.store),
            ([], [], None),
        )
        self.assertEqual([o.key for o in self.store.owed()], [h.key])
        gone = scope.lost(self.root, self.objects, self.store)
        self.assertEqual([o.key for o in gone], [h.key])
        self.assertEqual(
            [o.key for o in scope.lost(self.root, self.objects, self.store)],
            [h.key],
        )
        self.store.paid({o.key for o in gone})
        self.assertEqual(scope.lost(self.root, self.objects, self.store), [])

    def test_owed_hunks_of_one_pair_of_trees_are_diffed_once(self):
        start = self.take()
        self.write("a.py", "a = 1\n")
        self.write("b.py", "b = 1\n")
        end = self.take()
        hs = self.hunks(start, end)
        self.store.owe([Owed(h.key, h.path, start, end) for h in hs])
        calls = []
        real = snapshot.diff_or_none

        def counting(*a, **kw):
            calls.append(a)
            return real(*a, **kw)

        with mock.patch.object(snapshot, "diff_or_none", counting):
            back = scope.owed_hunks(self.root, self.objects, self.store).hunks
        self.assertEqual({h.key for h in back}, {h.key for h in hs})
        self.assertEqual(len(calls), 1)


class WhatIsReadOffTheDisk(WhatIsOwed):
    """The file reads behind a review followed a link, waited on a FIFO's open
    and read without limit, so a link to a FIFO held the review thread for ever
    and a link to `/dev/zero` read until memory ran out."""

    def test_a_name_that_links_to_a_fifo_is_never_opened(self):
        # `notes` has no extension, so whether it is a script is asked
        # of its first two bytes
        fifo = self.base / "fifo"
        os.mkfifo(fifo)
        start = self.take()
        (self.root / "notes").symlink_to(fifo)
        end = self.take()
        got = returns_within(
            self, 10.0, self.scope_of, start, end, fifos=[fifo]
        )
        self.assertEqual(got, ([], [], None))
        every = returns_within(
            self,
            10.0,
            lambda: self.hunks(start, end, code_only=False),
            fifos=[fifo],
        )
        self.assertEqual([(h.path, h.added) for h in every], [
            ("notes", (str(fifo),))
        ])  # fmt: skip

    def test_an_owed_file_now_a_fifo_is_said_and_never_opened(self):
        self._owe_one()
        fifo = self.root / "a.py"
        fifo.unlink()
        os.mkfifo(fifo)
        got = returns_within(
            self,
            10.0,
            scope.owed_hunks,
            self.root,
            self.objects,
            self.store,
            fifos=[fifo],
        )
        self.assertEqual(got, ([], [U("a.py", scope.NOT_A_FILE)], None))
        # Said, and still owed: a marker pays nothing (the commit
        # review), or a FIFO put there for a turn would settle a hunk
        # nobody read.
        self.assertEqual([o.path for o in self.store.owed()], ["a.py"])

    def test_a_marked_hunk_is_sent_again_once_the_file_reads(self):
        h, _ = self._owe_one()
        (self.root / "a.py").unlink()
        os.mkfifo(self.root / "a.py")
        scope.owed_hunks(self.root, self.objects, self.store)
        (self.root / "a.py").unlink()
        self.write("a.py", "keep = 1\nadded = 2\nalso = 3\n")
        got = scope.owed_hunks(self.root, self.objects, self.store)
        self.assertEqual(([x.key for x in got.hunks], got.unreviewable), (
            [h.key], []
        ))  # fmt: skip

    def test_an_owed_file_now_a_link_inside_the_root_is_read_through_it(self):
        # A link to a regular file in the repository is the file: what
        # it holds decides, read with the same checks.
        h, _ = self._owe_one()
        self.write("real.py", "keep = 1\nadded = 2\nalso = 3\n")
        (self.root / "a.py").unlink()
        (self.root / "a.py").symlink_to("real.py")
        got = scope.owed_hunks(self.root, self.objects, self.store)
        self.assertEqual(([x.key for x in got.hunks], got.unreviewable), (
            [h.key], []
        ))  # fmt: skip
        # And one that holds none of it is settled, as the file would
        # be.
        self.write("real.py", "other = 1\n")
        got = scope.owed_hunks(self.root, self.objects, self.store)
        self.assertEqual(got, ([], [], None))
        self.assertEqual(self.store.owed(), [])

    def test_an_owed_file_now_a_link_out_of_the_root_is_said_and_owed(self):
        self._owe_one()
        outside = self.base / "outside.py"
        outside.write_text("keep = 1\nadded = 2\nalso = 3\n")
        (self.root / "a.py").unlink()
        (self.root / "a.py").symlink_to(outside)
        got = scope.owed_hunks(self.root, self.objects, self.store)
        self.assertEqual(got, ([], [U("a.py", scope.NOT_A_FILE)], None))
        self.assertEqual([o.path for o in self.store.owed()], ["a.py"])

    def test_an_owed_file_now_a_link_to_a_fifo_inside_the_root_is_said(self):
        self._owe_one()
        fifo = self.root / "pipe"
        os.mkfifo(fifo)
        (self.root / "a.py").unlink()
        (self.root / "a.py").symlink_to("pipe")
        got = returns_within(
            self,
            10.0,
            scope.owed_hunks,
            self.root,
            self.objects,
            self.store,
            fifos=[fifo],
        )
        self.assertEqual(got, ([], [U("a.py", scope.NOT_A_FILE)], None))
        self.assertEqual([o.path for o in self.store.owed()], ["a.py"])

    def test_an_owed_file_now_a_link_to_dev_zero_is_said_and_never_read(
        self,
    ):
        self._owe_one()
        (self.root / "a.py").unlink()
        (self.root / "a.py").symlink_to("/dev/zero")
        src = str(Path(scope.__file__).resolve().parents[3])
        child = textwrap.dedent(f"""
            import json, resource, sys
            resource.setrlimit(resource.RLIMIT_AS, (1 << 31, 1 << 31))
            sys.path.insert(0, {src!r})
            from yvsai.core.security import scope
            from yvsai.core.security.findings import Store
            got = scope.owed_hunks(
                {str(self.root)!r}, {str(self.objects)!r}, Store("sec-test")
            )
            print(json.dumps([[u.path, u.why] for u in got.unreviewable]))
        """)
        done = subprocess.run(
            [sys.executable, "-c", child],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=str(self.base),
        )
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.assertEqual(json.loads(done.stdout), [["a.py", scope.NOT_A_FILE]])
        self.assertEqual([o.path for o in self.store.owed()], ["a.py"])

    def test_an_owed_file_past_what_is_read_is_said_too_large(self):
        # Sparse: it claims more than the read will take and holds no
        # data, so the test costs nothing and a regression only a read.
        self._owe_one()
        with open(self.root / "a.py", "r+b") as fh:
            fh.truncate(scope.KEPT_MAX + 1)
        got = scope.owed_hunks(self.root, self.objects, self.store)
        self.assertEqual(got, ([], [U("a.py", scope.TOO_LARGE)], None))
        # Padding a file past the read must not pay what it still
        # holds.
        self.assertEqual([o.path for o in self.store.owed()], ["a.py"])


class OutsideARepo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp(prefix="yvsai-ledger-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self.d = Path(tmp).resolve()
        home = self.d / "home"
        from tests import sandbox_home

        sandbox_home(self, home)
        self.store = Store("sec-ledger")

    def test_outside_a_repo_the_file_tools_are_seen(self):
        self.assertIsNone(snapshot.repo_root(self.d))
        p = self.d / "app.py"
        p.write_text("a = 1\nb = 2\n")
        ledger = scope.Ledger(self.d)
        ledger.before(str(p), p.read_text())
        p.write_text("a = 1\nb = 3\n")
        # A second write in the same turn keeps the first before-text.
        ledger.before(str(p), p.read_text())
        p.write_text("a = 1\nb = 3\nc = 4\n")
        (h,) = ledger.hunks()
        self.assertEqual(h.path, "app.py")
        self.assertEqual(h.added, ("b = 3", "c = 4"))
        self.assertEqual((h.start, h.lines), (1, 3))
        self.assertTrue(h.text.startswith("@@ -1,2 +1,3 @@"))
        ledger.clear()
        self.assertEqual(ledger.hunks(), [])

    def test_a_new_file_and_a_deleted_one(self):
        new = self.d / "new.sh"
        gone = self.d / "gone.py"
        gone.write_text("x = 1\n")
        ledger = scope.Ledger(self.d)
        ledger.before(str(new), None)
        new.write_text("echo hi\n")
        ledger.before(str(gone), gone.read_text())
        gone.unlink()
        hunks = {h.path: h for h in ledger.hunks()}
        self.assertEqual(set(hunks), {"new.sh", "gone.py"})
        self.assertEqual(hunks["new.sh"].added, ("echo hi",))
        self.assertEqual(
            (hunks["gone.py"].start, hunks["gone.py"].lines), (0, 0)
        )

    def test_an_unchanged_file_is_no_hunk(self):
        p = self.d / "same.py"
        p.write_text("x = 1\n")
        ledger = scope.Ledger(self.d)
        ledger.before(str(p), p.read_text())
        self.assertEqual(ledger.hunks(), [])

    def test_a_ledger_hunk_is_shaped_as_git_prints_it(self):
        p = self.d / "app.py"
        p.write_text("a = 1\n")
        ledger = scope.Ledger(self.d)
        ledger.before(str(p), "a = 0\n")
        (h,) = ledger.hunks()
        self.assertEqual(h.text, "@@ -1 +1 @@\n-a = 0\n+a = 1\n")

    def test_the_ledgers_turn_is_filtered_as_a_repos_is(self):
        code = self.d / "app.py"
        doc = self.d / "notes.md"
        ledger = scope.Ledger(self.d)
        ledger.before(str(code), None)
        ledger.before(str(doc), None)
        code.write_text("x = 1\n")
        doc.write_text("words\n")
        got = ledger.turn(self.store)
        self.assertEqual([h.path for h in got.hunks], ["app.py"])
        self.assertEqual(
            {h.path for h in ledger.turn(self.store, code_only=False).hunks},
            {"app.py", "notes.md"},
        )
        self.store.mark_reviewed({got.hunks[0].key})
        self.assertEqual(ledger.turn(self.store), ([], [], None))
        self.assertEqual(len(ledger.turn(self.store, manual=True).hunks), 1)

    def test_a_file_the_ledger_cannot_read_is_a_failure(self):
        p = self.d / "app.py"
        ok = self.d / "ok.py"
        ledger = scope.Ledger(self.d)
        ledger.before(str(p), "x = 1\n")
        ledger.before(str(ok), None)
        ok.write_text("y = 1\n")
        p.mkdir()
        got = ledger.turn(self.store)
        self.assertEqual([h.path for h in got.hunks], ["ok.py"])
        self.assertIn("app.py", got.failed or "")

    def test_a_file_the_ledger_saw_now_a_fifo_is_never_opened(self):
        # M3's read one door over: the ledger's own read of what a file
        # holds now waited on a FIFO's open for ever.
        p = self.d / "app.py"
        ledger = scope.Ledger(self.d)
        ledger.before(str(p), "x = 1\n")
        os.mkfifo(p)
        got = returns_within(self, 10.0, ledger.turn, self.store, fifos=[p])
        self.assertEqual((got.hunks, got.unreviewable), ([], []))
        self.assertEqual(
            got.failed, f"could not read app.py: {scope.NOT_A_FILE}"
        )

    def test_a_nul_in_a_code_file_the_ledger_saw_is_a_marker(self):
        p = self.d / "app.py"
        pic = self.d / "logo.png"
        ledger = scope.Ledger(self.d)
        ledger.before(str(p), "x = 1\n")
        ledger.before(str(pic), None)
        p.write_text("x = '\0'\n")
        pic.write_bytes(b"\x89PNG\0\0")
        self.assertEqual(
            ledger.turn(self.store), ([], [U("app.py", scope.BINARY)], None)
        )


if __name__ == "__main__":
    unittest.main()
