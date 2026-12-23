"""A plugin's size does not decide how long yvsai takes to open."""

from __future__ import annotations

import os
import tempfile
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock


def _tree(root: Path) -> Path:
    """A plugin folder holding one of every kind of entry the two walks tell
    apart."""
    files = {
        ".claude-plugin/plugin.json": (
            '{"name": "p", "version": "1.0.0", "description": "words"}'
        ),
        "README.md": "read me",
        "skills/a/SKILL.md": "---\nname: a\ndescription: d\n---\nbody\n",
        "skills/a/résumé.md": "text with a name outside ASCII",
        "skills/a/scripts/do.py": "print('x')\n",
        "skills/b/notes.txt": "plain text",
        "node_modules/pkg/index.js": "module.exports = 1;\n",
        "node_modules/pkg/package.json": '{"name": "pkg"}',
        "node_modules/pkg/README.md": "not text here",
        "deep/x/y/z/data.bin": "\x00\x01\x02",
        "bin/x": "#!/bin/sh\necho x\n",
        "commands/c.md": "a command",
        "themes/t.json": "{}",
        "bad\x1bname.txt": "a name holding an escape",
        "secret.bin": "nobody may read this",
    }
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    (root / "bin/x").chmod(0o755)
    (root / "empty").mkdir()
    os.symlink("../pkg/index.js", root / "node_modules/tool")
    os.symlink("node_modules/pkg", root / "libs")
    os.symlink("/etc/hostname", root / "out")
    os.mkfifo(root / "deep/fifo")
    (root / "secret.bin").chmod(0)
    return root


class _Home(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        # The unreadable file stops a tree's own cleanup otherwise.
        self.addCleanup(self._unlock)

    def _unlock(self):
        for dirpath, _, filenames in os.walk(self.base):
            for f in filenames:
                p = os.path.join(dirpath, f)
                if not os.path.islink(p):
                    os.chmod(p, 0o600)


WANT_PROBLEMS = [
    '"bad?name.txt": a file name holding a control character',
    '"out": a link that leads out of the plugin folder',
]

WANT_LINES = [
    "file .claude-plugin/plugin.json 652dadf0b229729d5ce548c0f54bc9c14ff4"
    "f5127080afca8f8cdeb1cb020e14 (its words aside)",
    "file README.md 3f22095641508576e91dc7c6c7f7e08a093985d53ea998043c66"
    "19ad240dc92c",
    '"file bad\\u001bname.txt 18bdd98f59fb49587a7a743f9b5f7eac5aa823d95ce6'
    'c172612a0065992d7802"',
    "file bin/x 50bb8b785d76ecb643a01e926592d51ab70987a5433f301c5ab98586"
    "7e9f3ab7",
    "file deep/fifo: not a regular file",
    "file deep/x/y/z/data.bin ae4b3280e56e2faf83f414a6e3dabe9d5fbe189765"
    "44c05fed121accb85b53fc",
    "link libs -> node_modules/pkg",
    "file node_modules/pkg/README.md 24be1672bb6797ad29e54c8440c2302a5f5"
    "635ed6a179a87481bcbb78e958b2d",
    "file node_modules/pkg/index.js 6e66e366f0aefb84ad8110afcd9b2245702c"
    "643c831edf8316ff048fec739d2e",
    "file node_modules/pkg/package.json 60f2cec71e1c8aa8923246b62da807d8"
    "502f9ce2a7672029e9d6ef813a5d5bd6",
    "link node_modules/tool -> ../pkg/index.js",
    "link out -> /etc/hostname",
    "file secret.bin unreadable",
    "file skills/a/scripts/do.py 96dd2db88b7dc8e28cabe68d8e766dde83570e8"
    "050ca995a1af38b609cec8395",
    "fence: on",
]
WANT_DIGEST = (
    "d645e080a53257e06b8395cdd62afb9f2eea76e54bcb9fc6f2bb1c15d92cded0"
)


class TheLinesAreWhatTheyWere(_Home):
    """The digest is over these lines, and every installed plugin's record
    holds the digest they made: one line moved is every plugin asked about
    again at the next start, worded as a folder change."""

    def test_the_readers_problems(self):
        from yvsai.store.plugins import manifest

        plan = manifest.read_plugin(_tree(self.base / "p"), name_hint="p")
        self.assertEqual(sorted(plan.problems), sorted(WANT_PROBLEMS))

    def test_the_digest_lines(self):
        from yvsai.store.plugins import manifest
        from yvsai.store.plugins.runs import runs_of

        plan = manifest.read_plugin(_tree(self.base / "p"), name_hint="p")
        digest, lines = runs_of(plan)
        self.assertEqual(lines, WANT_LINES)
        self.assertEqual(digest, WANT_DIGEST)


def _many(root: Path, n: int) -> Path:
    """A plugin with a manifest and `n` small files in folders of a hundred,
    the shape an installed `node_modules` has."""
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin/plugin.json").write_text('{"name": "p"}')
    for i in range(n):
        d = root / "node_modules" / f"m{i // 100}"
        if i % 100 == 0:
            d.mkdir(parents=True)
        (d / f"f{i}.js").write_text(f"module.exports = {i};\n")
    return root


class AFolderOfManyFiles(_Home):
    """Read and digested inside a wall: 20,000 files took 5.4 s before the
    walks were rewritten (rea's 40,351 took 10.9 s), and the floor is about a
    fifth of a second here."""

    N = 20_000
    WALL = 2.0

    def test_read_and_digest(self):
        from yvsai.store.plugins import manifest
        from yvsai.store.plugins.runs import runs_of

        root = _many(self.base / "p", self.N)
        t = time.perf_counter()
        plan = manifest.read_plugin(root, name_hint="p")
        _, lines = runs_of(plan)
        took = time.perf_counter() - t
        self.assertEqual(plan.problems, [])
        self.assertEqual(len(lines), self.N + 2)  # the manifest, the fence
        self.assertLess(took, self.WALL, f"{self.N:,} files in {took:.2f}s")


class OneLookAtEachEntry(_Home):
    """A folder's entries say what they are when it is listed, so the reader
    asks no entry whether it is a link."""

    def _lstats(self, fn):
        calls = []
        real = os.lstat

        def counting(p, *a, **k):
            calls.append(p)
            return real(p, *a, **k)

        with mock.patch("os.lstat", counting):
            fn()
        return len(calls)

    def test_the_reader(self):
        from yvsai.store.plugins import manifest

        root = _many(self.base / "p", 500)
        n = self._lstats(lambda: manifest.read_plugin(root, name_hint="p"))
        self.assertLess(n, 25, n)

    def test_the_digest(self):
        """One `lstat` a file, for its size, times and mode, and none a folder."""
        from yvsai.store.plugins import manifest
        from yvsai.store.plugins.runs import runs_of

        root = _many(self.base / "p", 500)
        plan = manifest.read_plugin(root, name_hint="p")
        n = self._lstats(lambda: runs_of(plan))
        self.assertEqual(n, 501)  # 500 files and the manifest

    def test_the_walk_is_os_walks(self):
        """In `os.walk`'s order, folder by folder, with a link to a folder
        listed beside the folders and never walked into, and a folder the walk
        cannot list left out."""
        from yvsai.store.plugins.walk import tree

        root = _tree(self.base / "p")
        locked = root / "locked"
        (locked / "in").mkdir(parents=True)
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        want = []
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames.sort()
            want.append((dirpath, list(dirnames), sorted(filenames)))
        got, links = [], set()
        for dirpath, dirnames, filenames, here in tree(str(root)):
            dirnames.sort()
            got.append((dirpath, list(dirnames), sorted(filenames)))
            links |= {os.path.join(dirpath, n) for n in here}
        self.assertEqual(got, want)
        self.assertEqual(
            links,
            {str(root / x) for x in ("libs", "out", "node_modules/tool")},
        )


class _Cache(_Home):
    """A throwaway home with a version folder in its plugin cache, where
    `store.place` puts one: the memo is kept only for those."""

    PIN = "0a1b2c3d4e5f"

    def setUp(self):
        super().setUp()
        from yvsai import paths

        patch = mock.patch.dict(os.environ, {"YVSAI_HOME": str(self.base)})
        patch.start()
        self.addCleanup(patch.stop)
        self.root = paths.plugins_dir() / "cache" / "m" / "p" / self.PIN
        self.memo = (
            paths.plugins_dir() / "hashes" / "m" / "p" / (f"{self.PIN}.json")
        )

    def digest(self, root=None):
        """`runs_of` as a fresh start takes it, and how many files it opened to
        hash."""
        from yvsai.store.plugins import manifest, runs

        plan = manifest.read_plugin(root or self.root, name_hint="p")
        with mock.patch.object(runs, "_read_sha", wraps=runs._read_sha) as m:
            digest, lines = runs.runs_of(plan)
        return digest, lines, m.call_count

    def settled(self, seconds=0.0):
        from yvsai.store.plugins import runs

        patch = mock.patch.object(runs, "SETTLE_S", seconds)
        patch.start()
        self.addCleanup(patch.stop)


class TheHashMemo(_Cache):
    """The memo is of contents only and the decision is still the digest
    against the record, so a memo that is gone or malformed costs a re-read and
    one that is wrong a card."""

    def test_a_second_start_opens_no_file(self):
        self.settled()
        _many(self.root, 300)
        first = self.digest()
        again = self.digest()
        self.assertEqual(first[2], 300)
        self.assertEqual(again[2], 0)
        self.assertEqual(again[:2], first[:2])
        self.assertTrue(self.memo.is_file())

    def test_a_file_rewritten_at_its_size_and_mtime_is_read_again(self):
        """The control: size and mtime are what a user can put back, and the
        change time is what nobody can."""
        self.settled()
        _many(self.root, 50)
        before = self.digest()
        f = self.root / "node_modules/m0/f7.js"
        st = f.stat()
        time.sleep(0.02)  # past the clock's grain, or the ctime may not move
        f.write_text("module.exports = X;\n")
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(f.stat().st_size, st.st_size)
        after = self.digest()
        self.assertEqual(after[2], 1)
        self.assertNotEqual(after[0], before[0])
        changed = [x for x in after[1] if x not in before[1]]
        self.assertEqual(len(changed), 1)
        self.assertTrue(changed[0].startswith("file node_modules/m0/f7.js "))

    def test_a_file_replaced_by_another_is_read_again(self):
        self.settled()
        _many(self.root, 20)
        self.digest()
        f = self.root / "node_modules/m0/f3.js"
        new = f.with_name("new")
        new.write_text("module.exports = 9;\n")
        os.replace(new, f)
        self.assertEqual(self.digest()[2], 1)

    def test_what_the_lines_say_does_not_move(self):
        self.settled()
        _tree(self.root)
        for _ in range(2):
            from yvsai.store.plugins import manifest
            from yvsai.store.plugins.runs import runs_of

            plan = manifest.read_plugin(self.root, name_hint="p")
            digest, lines = runs_of(plan)
            self.assertEqual(lines, WANT_LINES)
            self.assertEqual(digest, WANT_DIGEST)

    def test_a_file_that_has_just_moved_is_not_remembered(self):
        """A change inside the clock's grain after the read would carry the
        same stat as the bytes hashed, so a file is remembered only once it has
        sat still for `SETTLE_S`."""
        _many(self.root, 10)
        self.assertEqual(self.digest()[2], 10)
        self.assertEqual(self.digest()[2], 10)

    def test_an_unreadable_file_is_never_remembered(self):
        self.settled()
        _many(self.root, 5)
        (self.root / "node_modules/m0/f2.js").chmod(0)
        first = self.digest()
        self.assertIn("file node_modules/m0/f2.js unreadable", first[1])
        self.assertEqual(self.digest()[2], 1)
        self.assertNotIn("f2.js", self.memo.read_text())

    def test_a_broken_memo_is_an_empty_one(self):
        self.settled()
        _many(self.root, 10)
        want = self.digest()[:2]
        for junk in ("{", "[]", '{"format": 9, "files": {}}', "\x00"):
            with self.subTest(junk=junk):
                self.memo.write_text(junk)
                got = self.digest()
                self.assertEqual(got[:2], want)
                self.assertEqual(got[2], 10)

    def test_a_malformed_entry_is_read_past_and_a_wrong_one_moves_the_digest(
        self,
    ):
        """An entry that is not a sha256 is read past."""
        import json

        self.settled()
        _many(self.root, 3)
        want = self.digest()[0]
        memo = json.loads(self.memo.read_text())
        rel = "node_modules/m0/f1.js"
        key = memo["files"][rel].rsplit(" ", 1)[0]
        memo["files"][rel] = f"{key} not-a-hash"
        self.memo.write_text(json.dumps(memo))
        got = self.digest()
        self.assertEqual((got[0], got[2]), (want, 1))
        memo["files"][rel] = f"{key} {'0' * 64}"
        self.memo.write_text(json.dumps(memo))
        self.assertNotEqual(self.digest()[0], want)

    def test_a_folder_outside_the_cache_keeps_none(self):
        """A staged download, `/plugin validate` on a folder: nothing of those
        is installed, and their memo would be kept for nobody."""
        from yvsai import paths

        self.settled()
        root = _many(self.base / "elsewhere", 10)
        self.assertEqual(self.digest(root)[2], 10)
        self.assertEqual(self.digest(root)[2], 10)
        self.assertFalse((paths.plugins_dir() / "hashes").exists())

    def test_the_memo_is_the_owners_alone(self):
        self.settled()
        _many(self.root, 3)
        self.digest()
        self.assertEqual(self.memo.stat().st_mode & 0o777, 0o600)
        for d in (self.memo.parent, self.memo.parent.parent):
            self.assertEqual(d.stat().st_mode & 0o777, 0o700, d)

    def test_deleting_the_version_deletes_its_memo(self):
        from yvsai.store.plugins import store

        self.settled()
        _many(self.root, 3)
        self.digest()
        self.assertTrue(store._delete_version(self.root))
        self.assertFalse(self.memo.exists())

    def test_writing_the_memo_is_refused_at_every_door(self):
        from yvsai.tools.permissions import (
            approvals,
            writing_here_is_hardline,
        )

        self.settled()
        _many(self.root, 3)
        self.digest()
        self.assertIsNotNone(writing_here_is_hardline(str(self.memo)))
        prev = approvals.session_yolo
        self.addCleanup(setattr, approvals, "session_yolo", prev)
        approvals.session_yolo = True
        v = approvals.check(f"echo '{{}}' > {self.memo}")
        self.assertFalse(v.allowed)


class UnprintableIsTheCategoryRule(unittest.TestCase):
    """`unprintable` decides whether a name can draw a line of its own on an
    approval card, so a faster spelling of it must answer as the category rule
    does for every character there is a question about."""

    @staticmethod
    def _rule(text: str) -> bool:
        return any(unicodedata.category(c) in ("Cc", "Cf") for c in text)

    def test_every_character_alone_and_inside_a_word(self):
        from yvsai.store.skills import unprintable

        points = [*range(0, 0x3000), 0x202E, 0x2066, 0xFEFF, 0xE0001]
        points += [0x1F600, 0x10FFFF, 0xD7FF, 0xFFFD]
        for cp in points:
            ch = chr(cp)
            for text in (ch, f"name{ch}", f"{ch}.md", f"a b{ch}c"):
                self.assertEqual(
                    unprintable(text), self._rule(text), (hex(cp), text)
                )

    def test_a_suffix_is_the_paths_own(self):
        """`is_text` reads a name's suffix the way `PurePath` does, with no
        path built: a different answer moves a file between text and counted,
        and so a digest."""
        from pathlib import PurePosixPath

        from yvsai.store.plugins.runs import _suffix

        names = ["a.md", ".md", "a.", "a..md", ".hidden.md", "x.MD", "a"]
        names += ["a.b.c", "..", "a.tar.gz", "résumé.md", ".", "a. md"]
        for name in names:
            self.assertEqual(_suffix(name), PurePosixPath(name).suffix, name)

    def test_ordinary_names(self):
        from yvsai.store.skills import unprintable

        for text in ("", "index.js", "README.md", "a b", "résumé.md"):
            self.assertEqual(unprintable(text), self._rule(text), text)


if __name__ == "__main__":
    unittest.main()


from tests.pluginrig import Rig  # noqa: E402


class AMemoReachedThroughALink(_Cache):
    """The memo is read only from the real folders under `hashes/`: one whose
    folder is a link is somebody's file, and is read past."""

    def _linked(self, link_at):
        """A memo that would answer every file, moved behind a link planted at
        `link_at`."""
        import shutil

        self.settled()
        _many(self.root, 20)
        self.digest()
        self.assertEqual(self.digest()[2], 0)  # the control: it answers
        elsewhere = self.base / "elsewhere"
        if link_at.is_dir():
            shutil.copytree(link_at, elsewhere)
            shutil.rmtree(link_at)
        else:
            shutil.copy2(link_at, elsewhere)
            link_at.unlink()
        link_at.symlink_to(elsewhere)

    def test_a_linked_plugin_folder_is_read_past(self):
        self._linked(self.memo.parent)
        self.assertEqual(self.digest()[2], 20)

    def test_a_linked_hashes_folder_is_read_past(self):
        self._linked(self.memo.parent.parent.parent)
        self.assertEqual(self.digest()[2], 20)

    def test_a_linked_memo_file_is_read_past(self):
        self._linked(self.memo)
        self.assertEqual(self.digest()[2], 20)


class TheMemoAtBoot(Rig):
    """Through the door a start uses: a plugin placed and recorded by the real
    store, then `store.active` as two fresh starts ask it."""

    def _boot(self):
        from yvsai.store.plugins import runs

        self.store._plans.clear()
        self.store._verdicts.clear()
        with mock.patch.object(runs, "_read_sha", wraps=runs._read_sha) as m:
            got = self.store.active(self.scope)
        return [i.id for i, _ in got], m.call_count

    def test_a_second_start_reads_no_file(self):
        from yvsai.store.plugins import runs

        with mock.patch.object(runs, "SETTLE_S", 0.0):
            inst = self.install(
                extra={f"lib/f{i}.js": f"x={i};\n" for i in range(60)}
            )
            first = self._boot()
            second = self._boot()
        self.assertEqual(first[0], [inst.id])
        self.assertEqual(second, ([inst.id], 0))

    def test_a_file_changed_since_loads_nothing(self):
        """The control: the memo does not stand in for the bytes."""
        from yvsai.store.plugins import runs

        with mock.patch.object(runs, "SETTLE_S", 0.0):
            inst = self.install(extra={"lib/a.js": "a=1;\n"})
            self._boot()
            f = Path(inst.path) / "lib/a.js"
            f.chmod(0o600)
            f.write_text("a=2;\n")
            got = self._boot()
        self.assertEqual(got, ([], 1))


class TheListIsSlim(Rig):
    """installed.json carried every line a plugin's digest was taken over, so
    rea's record was 5.5 MB and every start parsed it whole, a 48 MB peak, for
    the update and changed-folder cards alone."""

    def lines_file(self, digest):
        return self.paths.plugins_dir() / "runs" / f"{digest}.json"

    def test_a_record_carries_no_lines(self):
        import json

        inst = self.install(extra={f"lib/f{i}.js": "x;\n" for i in range(300)})
        raw = json.loads(self.store._file().read_text())
        rec = raw["plugins"][inst.id]
        self.assertNotIn("runs_list", rec)
        self.assertLess(self.store._file().stat().st_size, 4000)
        got = self.store.load()[inst.id]
        self.assertEqual(self.store.approved_lines(got), inst.runs_list)
        self.assertGreater(len(inst.runs_list), 300)

    def test_a_record_written_before_keeps_its_lines_where_they_are(self):
        """A terminal still running the version before writes the list with the
        lines in it, and this one reads them."""
        import json

        inst = self.install()
        raw = json.loads(self.store._file().read_text())
        raw["plugins"][inst.id]["runs_list"] = ["old", "fence: on"]
        self.store._file().write_text(json.dumps(raw))
        got = self.store.load()[inst.id]
        self.assertEqual(self.store.approved_lines(got), ["old", "fence: on"])

    def test_lines_that_are_not_the_digests_are_none(self):
        import json

        inst = self.install()
        f = self.lines_file(inst.runs)
        f.chmod(0o600)
        f.write_text(json.dumps(["not", "these"]))
        got = self.store.load()[inst.id]
        self.assertEqual(self.store.approved_lines(got), [])

    def test_a_list_written_before_is_slimmed_once(self):
        import json

        inst = self.install()
        raw = json.loads(self.store._file().read_text())
        rec = raw["plugins"][inst.id]
        rec["runs_list"] = list(inst.runs_list)
        rec["extra_key"] = "kept as written"
        self.store._file().write_text(json.dumps(raw))
        self.lines_file(inst.runs).unlink()
        self.assertTrue(self.store.slim())
        after = json.loads(self.store._file().read_text())["plugins"]
        self.assertNotIn("runs_list", after[inst.id])
        self.assertEqual(after[inst.id]["extra_key"], "kept as written")
        self.assertEqual(
            {k: v for k, v in after[inst.id].items()},
            {k: v for k, v in rec.items() if k != "runs_list"},
        )
        got = self.store.load()[inst.id]
        self.assertEqual(self.store.approved_lines(got), inst.runs_list)
        self.assertFalse(self.store.slim())

    def test_lines_that_do_not_hash_to_the_record_stay_in_it(self):
        """A list hand-edited so its lines are not the digest's is the user's
        line and the card's evidence: left where it is."""
        import json

        inst = self.install()
        raw = json.loads(self.store._file().read_text())
        raw["plugins"][inst.id]["runs_list"] = ["edited by hand"]
        self.store._file().write_text(json.dumps(raw))
        self.assertFalse(self.store.slim())
        after = json.loads(self.store._file().read_text())["plugins"]
        self.assertEqual(after[inst.id]["runs_list"], ["edited by hand"])

    def test_lines_no_record_names_are_pruned(self):
        inst = self.install()
        stale = self.lines_file("0" * 64)
        stale.write_text("[]")
        old = time.time() - 2 * 3600
        os.utime(stale, (old, old))
        self.store.prune_old()
        self.assertFalse(stale.exists())
        self.assertTrue(self.lines_file(inst.runs).exists())

    def test_lines_written_a_moment_ago_are_kept(self):
        """Another terminal writes the lines and then its record: a prune
        between the two would take lines that record is about to name."""
        self.install()
        fresh = self.lines_file("1" * 64)
        fresh.write_text("[]")
        self.store.prune_old()
        self.assertTrue(fresh.exists())


class ATerminalSlimsTheList(unittest.TestCase):
    """Pinned by source, as `test_livereload` pins its wiring: the terminal's
    start slims the list before the Repl is made, since the Repl's first act is
    the skills snapshot, which reads it."""

    def test_main_slims_before_the_repl(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.main)
        self.assertIn("_plugin_store.slim()", src)
        self.assertLess(
            src.index("_plugin_store.slim()"), src.index("Repl().run()")
        )


class TheDigestIsHashedAsItGoes(unittest.TestCase):
    """Rea's 40,413 lines were joined into one 6 MB string and then encoded
    into 6 MB more, just to be hashed: the check's peak, left behind as
    fragments in a terminal that stays open all day."""

    def lines(self):
        return [
            f"file skills/s{i}/data/part-{i:05d}.bin {'a' * 64}"
            for i in range(20_000)
        ]

    def test_the_bytes_hashed_are_the_list_as_json(self):
        import hashlib
        import json

        from yvsai.store.plugins import runs

        for lines in ([], ["one"], ['q"uote', "é", "a\nb"], self.lines()):
            whole = json.dumps(list(lines), ensure_ascii=False)
            self.assertEqual(
                runs.digest_of(lines),
                hashlib.sha256(whole.encode()).hexdigest(),
            )

    def test_its_peak_is_less_than_the_text_it_hashes(self):
        import tracemalloc

        from yvsai.store.plugins import runs

        lines = self.lines()
        size = sum(len(x) for x in lines)
        tracemalloc.start()
        try:
            tracemalloc.reset_peak()
            runs.digest_of(lines)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, size // 4)
