"""`installed.json` and the cache a plugin lives in (`store/plugins/store.py`)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from unittest import mock

from yvsai import paths


@dataclass
class Pinned:
    kind: str = "folder"
    url: str = "/somewhere/p"
    ref: str = ""
    sha: str = "ab" * 32
    subdir: str = ""
    label: str = ""
    explicit: bool = False


@dataclass
class Plan:
    name: str
    root: Path
    version: str = "1.0.0"
    description: str = ""
    author: str = ""
    layout: str = "claude"
    skills: list = field(default_factory=list)
    commands: list = field(default_factory=list)
    agents: list = field(default_factory=list)
    themes: list = field(default_factory=list)
    hooks: list = field(default_factory=list)
    servers: dict = field(default_factory=dict)
    bin: list = field(default_factory=list)
    scripts: list = field(default_factory=list)
    user_config: dict = field(default_factory=dict)
    unused: list = field(default_factory=list)
    skipped_events: list = field(default_factory=list)
    dropped_keys: list = field(default_factory=list)
    unpinned: list = field(default_factory=list)
    problems: list = field(default_factory=list)


def _dead_pid() -> int:
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


class _Home(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        patch = mock.patch.dict(os.environ, {"YVSAI_HOME": str(self.home)})
        patch.start()
        self.addCleanup(patch.stop)
        from yvsai.store.plugins import store

        self.store = store
        store._plans.clear()
        self.addCleanup(store._plans.clear)
        self.n = 0

    def staged(self, name="p", extra=None):
        """A fetched plugin in a staging folder outside the home."""
        self.n += 1
        root = self.tmp / f"staged{self.n}" / name
        files = {
            "skills/a/SKILL.md": "---\nname: a\n---\nbody\n",
            "skills/a/do.py": "print(1)\n",
            "bin/tool": "#!/bin/sh\necho tool\n",
            "README.md": "# p\n",
            **(extra or {}),
        }
        for rel, text in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        (root / "bin/tool").chmod(0o755)
        (root / "README.md").chmod(0o755)
        plan = Plan(
            name=name,
            root=root,
            bin=["bin/tool"],
            scripts=["skills/a/do.py"],
            user_config={"API_KEY": {"type": "string", "sensitive": True}},
        )
        return root, plan

    def place(self, market="m", name="p", sha=None, fenced=True, **kw):
        root, plan = self.staged(name, **kw)
        pin = Pinned(sha=sha or ("ab" * 32))
        return self.store.place(root, plan, market, pin, fenced)

    def everything_outside_plugins(self):
        out = {}
        for p in self.home.rglob("*"):
            rel = p.relative_to(self.home)
            if rel.parts[0] == "plugins":
                continue
            out[str(rel)] = p.is_dir() or p.read_bytes()
        return out


class TheFileRoundTrips(_Home):
    def test_save_and_load(self):
        inst = self.place()
        inst.off_in = ["github.com/a/b"]
        inst.skipped = "2.0.0"
        self.store.save({inst.id: inst})
        back = self.store.load()
        self.assertEqual(list(back), ["m/p"])
        got = back["m/p"]
        for f in (
            "id",
            "market",
            "name",
            "source",
            "version",
            "path",
            "enabled",
            "fenced",
            "runs",
            "off_in",
            "skipped",
            "config_keys",
            "installed_at",
            "updated_at",
        ):
            with self.subTest(field=f):
                self.assertEqual(getattr(got, f), getattr(inst, f))
        self.assertEqual(self.store.approved_lines(got), inst.runs_list)

    def test_it_lives_where_the_guard_looks(self):
        inst = self.place()
        self.store.save({inst.id: inst})
        f = paths.plugins_dir() / "installed.json"
        self.assertTrue(f.is_file())
        from yvsai.tools.permissions import protected_paths

        self.assertIn(str(f), protected_paths())
        # Owner-only, as every config file config_io writes.
        self.assertEqual(f.stat().st_mode & 0o077, 0)

    def test_a_folder_is_kept_relative_to_the_plugins_folder(self):
        inst = self.place()
        self.store.save({inst.id: inst})
        raw = (paths.plugins_dir() / "installed.json").read_text()
        self.assertNotIn(str(self.home), raw)

    def test_a_missing_or_broken_file_is_nothing(self):
        self.assertEqual(self.store.load(), {})
        f = paths.plugins_dir() / "installed.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("{not json")
        self.assertEqual(self.store.load(), {})

    def test_a_hand_edited_value_is_coerced_to_its_type(self):
        """The settings rule: `"enabled": "false"` is the string, and a string
        is truthy, so read raw it would have turned a plugin ON."""
        inst = self.place()
        self.store.save({inst.id: inst})
        f = paths.plugins_dir() / "installed.json"
        data = json.loads(f.read_text())
        rec = data["plugins"]["m/p"]
        rec["enabled"] = "false"
        rec["fenced"] = "no"
        rec["installed_at"] = "12.5"
        rec["off_in"] = "github.com/a/b"
        f.write_text(json.dumps(data))
        got = self.store.load()["m/p"]
        self.assertIs(got.enabled, False)
        self.assertIs(got.fenced, False)
        self.assertEqual(got.installed_at, 12.5)
        self.assertEqual(got.off_in, ["github.com/a/b"])

    def test_a_record_whose_folder_leaves_the_cache_is_not_read(self):
        """A record is where code is read from."""
        inst = self.place()
        self.store.save({inst.id: inst})
        f = paths.plugins_dir() / "installed.json"
        data = json.loads(f.read_text())
        for bad in ("/tmp", "cache/../../skills", str(self.tmp)):
            data["plugins"]["m/p"]["path"] = bad
            f.write_text(json.dumps(data))
            with self.subTest(path=bad):
                self.assertEqual(self.store.load(), {})
                self.assertTrue(
                    any("m/p" in s for s in self.store.skipped_on_load)
                )

    def test_a_record_whose_id_does_not_match_is_not_read(self):
        inst = self.place()
        self.store.save({inst.id: inst})
        f = paths.plugins_dir() / "installed.json"
        data = json.loads(f.read_text())
        data["plugins"]["other/p"] = data["plugins"].pop("m/p")
        f.write_text(json.dumps(data))
        self.assertEqual(self.store.load(), {})

    def test_a_list_that_cannot_be_read_is_never_written_over(self):
        """`load` reads it as nothing, so a load, an add and a save would
        replace every record with one."""
        f = paths.plugins_dir() / "installed.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("{broken")
        inst = self.place()
        with self.assertRaises(ValueError) as cm:
            self.store.save({inst.id: inst})
        self.assertIn("does not parse", str(cm.exception))
        self.assertEqual(f.read_text(), "{broken")

    def test_a_set_aside_record_is_kept_by_the_next_save(self):
        """A record `load` set aside is still the user's line: a save that
        dropped it would make a typo a removal, and the prune after it a
        deletion."""
        p, q = self.place(name="p"), self.place(name="q")
        self.store.save({p.id: p, q.id: q})
        f = paths.plugins_dir() / "installed.json"
        data = json.loads(f.read_text())
        data["plugins"]["m/p"]["market"] = "typo"
        f.write_text(json.dumps(data))
        self.store._set_marks(p.path, [_dead_pid()])
        self.store._set_marks(q.path, [_dead_pid()])
        self.assertTrue(self.store.remove("m/q"))
        after = json.loads(f.read_text())["plugins"]
        self.assertEqual(sorted(after), ["m/p"])
        self.assertEqual(after["m/p"]["market"], "typo")
        self.assertEqual(self.store.prune_old(), [])
        self.assertTrue(p.path.is_dir())

    def test_a_record_the_caller_dropped_is_not_carried(self):
        """The control: only what `load` could not read rides along."""
        p, q = self.place(name="p"), self.place(name="q")
        self.store.save({p.id: p, q.id: q})
        self.store.save({p.id: p})
        self.assertEqual(sorted(self.store.load()), ["m/p"])


class PlaceCopiesIntoTheCache(_Home):
    def test_the_folder_is_pinned_and_read_only(self):
        inst = self.place(sha="0123456789abcdef" * 4)
        want = paths.plugins_dir() / "cache" / "m" / "p" / "0123456789ab"
        self.assertEqual(inst.path, want)
        self.assertTrue((want / "skills/a/SKILL.md").is_file())
        for p in want.rglob("*"):
            if p.is_file():
                with self.subTest(p=str(p.relative_to(want))):
                    self.assertEqual(p.stat().st_mode & 0o222, 0)

    def test_the_execute_bit_is_kept_where_the_plugin_set_one(self):
        inst = self.place()
        self.assertTrue(os.access(inst.path / "bin/tool", os.X_OK))
        self.assertTrue(os.access(inst.path / "README.md", os.X_OK))
        self.assertFalse((inst.path / "skills/a/do.py").stat().st_mode & 0o111)

    def test_the_record(self):
        inst = self.place(fenced=False)
        self.assertEqual(inst.id, "m/p")
        self.assertEqual((inst.market, inst.name), ("m", "p"))
        self.assertEqual(inst.version, "1.0.0")
        self.assertEqual(inst.source["kind"], "folder")
        self.assertEqual(inst.source["sha"], "ab" * 32)
        self.assertIs(inst.enabled, True)
        self.assertIs(inst.fenced, False)
        self.assertEqual(inst.config_keys, ["API_KEY"])
        self.assertGreater(inst.installed_at, 0)
        from yvsai.store.plugins.runs import runs_of

        placed = Plan(name="p", root=inst.path, bin=["bin/tool"])
        placed.scripts = ["skills/a/do.py"]
        self.assertEqual(
            (inst.runs, inst.runs_list), runs_of(placed, fenced=False)
        )

    def test_the_digest_of_the_staged_and_the_placed_copy_agree(self):
        root, plan = self.staged()
        from yvsai.store.plugins.runs import runs_of

        before = runs_of(plan)
        inst = self.store.place(root, plan, "m", Pinned(), True)
        self.assertEqual(inst.runs, before[0])

    def test_it_does_not_save(self):
        self.place()
        self.assertEqual(self.store.load(), {})

    def test_nothing_is_written_outside_the_plugins_folder(self):
        before = self.everything_outside_plugins()
        self.place()
        self.assertEqual(self.everything_outside_plugins(), before)

    def test_two_markets_with_one_name_are_two_plugins(self):
        a = self.place(market="a")
        b = self.place(market="b")
        self.assertEqual((a.id, b.id), ("a/p", "b/p"))
        self.assertNotEqual(a.path, b.path)
        self.store.save({a.id: a, b.id: b})
        self.assertEqual(sorted(self.store.load()), ["a/p", "b/p"])

    def test_the_same_pin_twice_is_one_folder(self):
        a = self.place()
        b = self.place()
        self.assertEqual(a.path, b.path)
        self.assertTrue((b.path / "bin/tool").is_file())

    def test_no_pin_is_pinned_by_its_bytes(self):
        inst = self.place(sha="")
        self.assertRegex(inst.path.name, r"^[0-9a-f]{12}$")

    def test_a_link_or_a_device_is_refused_and_nothing_is_left(self):
        for kind in ("link", "fifo"):
            with self.subTest(kind=kind):
                root, plan = self.staged()
                odd = root / "skills" / "odd"
                if kind == "link":
                    os.symlink("/etc/passwd", odd)
                else:
                    os.mkfifo(odd)
                with self.assertRaises(ValueError) as cm:
                    self.store.place(root, plan, "m", Pinned(), True)
                self.assertIn("skills/odd", str(cm.exception))
                cache = paths.plugins_dir() / "cache"
                left = (
                    [p for p in cache.rglob("*") if p.is_file()]
                    if cache.exists()
                    else []
                )
                self.assertEqual(left, [])

    def test_a_name_that_is_not_one_folder_is_refused(self):
        """The market name comes off a stranger's marketplace file and becomes
        a folder name; nothing else checks it before here."""
        for market, name in (
            ("../x", "p"),
            ("m", "a/b"),
            ("", "p"),
            ("m", ".."),
            ("m/n", "p"),
            ("m", "p\n"),
            ("m", ".hidden"),
        ):
            with self.subTest(market=market, name=name):
                root, plan = self.staged()
                plan.name = name
                with self.assertRaises(ValueError):
                    self.store.place(root, plan, market, Pinned(), True)
        self.assertFalse((paths.home() / "x").exists())

    def test_a_placed_folder_is_in_use_by_this_process(self):
        """`place` does not save, so between it and the save the folder is
        named by no record; a `prune_old` in another terminal then would delete
        what this one is about to point at."""
        inst = self.place()
        self.assertEqual(self.store.prune_old(), [])
        self.assertTrue(inst.path.is_dir())


@unittest.skipIf(os.geteuid() == 0, "root writes through every mode")
class AVersionFolderIsThePluginsToWrite(_Home):
    """What a plugin writes there now changes its digest, and the load-time
    check puts the card again (`update.offer_changed`)."""

    def locked(self, inst):
        for d in [inst.path, *inst.path.rglob("*")]:
            if d.is_dir():
                d.chmod(0o500)

    def test_its_folders_are_writable_by_its_owner(self):
        inst = self.place()
        dirs = [inst.path, *[p for p in inst.path.rglob("*") if p.is_dir()]]
        self.assertGreater(len(dirs), 2)
        for d in dirs:
            with self.subTest(d=str(d.relative_to(inst.path))):
                self.assertTrue(os.access(d, os.W_OK))
        (inst.path / "skills/a/state.json").write_text("{}")

    def test_its_execute_bits_are_the_plugins_still(self):
        inst = self.place()
        self.assertTrue(os.access(inst.path / "bin/tool", os.X_OK))
        self.assertFalse((inst.path / "skills/a/do.py").stat().st_mode & 0o111)

    def test_one_left_read_only_is_writable_once_placed_again(self):
        inst = self.place()
        self.locked(inst)
        again = self.place()
        self.assertEqual(again.path, inst.path)
        self.assertTrue(os.access(inst.path / "skills", os.W_OK))
        self.assertTrue(os.access(inst.path, os.W_OK))

    def test_remove_deletes_one_left_read_only(self):
        inst = self.place()
        self.locked(inst)
        self.store.save({inst.id: inst})
        self.store._set_marks(inst.path, [_dead_pid()])
        self.assertTrue(self.store.remove("m/p"))
        self.assertFalse(inst.path.exists())

    def test_prune_deletes_one_left_read_only(self):
        old = self.place(sha="11" * 32)
        new = self.place(sha="22" * 32)
        self.locked(old)
        self.store.save({new.id: new})
        self.store._set_marks(old.path, [_dead_pid()])
        self.assertEqual(self.store.prune_old(), [old.path])
        self.assertFalse(old.path.exists())

    def test_a_changed_folder_left_read_only_placed_again_is_replaced(self):
        inst = self.place()
        f = inst.path / "bin/tool"
        f.chmod(0o700)
        f.write_text("#!/bin/sh\necho changed\n")
        self.locked(inst)
        again = self.place()
        self.assertEqual(again.path, inst.path)
        self.assertIn("echo tool", f.read_text())
        left = [
            p.name
            for p in inst.path.parent.iterdir()
            if p.name.startswith(self.store._STAGE)
        ]
        self.assertEqual(left, [])


class TheRecordSaysHowItsDigestWasTaken(_Home):
    """`runs_of`'s lines are the digest's format, and a later version of this
    program that changes them would read every installed plugin as one whose
    files changed, which loads nothing."""

    def test_a_placed_record_carries_the_format(self):
        from yvsai.store.plugins.runs import RUNS_FORMAT

        self.assertIsInstance(RUNS_FORMAT, int)
        inst = self.place()
        self.assertEqual(inst.runs_format, RUNS_FORMAT)

    def test_it_survives_the_file(self):
        from yvsai.store.plugins.runs import RUNS_FORMAT

        inst = self.place()
        self.store.save({inst.id: inst})
        self.store._cached = None
        self.assertEqual(self.store.load()["m/p"].runs_format, RUNS_FORMAT)

    def test_a_record_from_before_it_reads_as_format_zero(self):
        inst = self.place()
        self.store.save({inst.id: inst})
        f = paths.plugins_dir() / "installed.json"
        data = json.loads(f.read_text())

        def strip(d):
            if isinstance(d, dict):
                d.pop("runs_format", None)
                for v in d.values():
                    strip(v)

        strip(data)
        f.write_text(json.dumps(data))
        self.store._cached = None
        self.assertEqual(self.store.load()["m/p"].runs_format, 0)


class ActiveIsWhatIsOnHere(_Home):
    def setUp(self):
        super().setUp()
        self.reads = []

        def read(path, name):
            self.reads.append(Path(path))
            return Plan(name=name, root=Path(path))

        patch = mock.patch.object(self.store, "_read_plan", read)
        patch.start()
        self.addCleanup(patch.stop)

    def installed(self, *names):
        items = {}
        for i, n in enumerate(names):
            inst = self.place(name=n, sha=f"{i:02x}" * 32)
            inst.installed_at = 100.0 + i
            items[inst.id] = inst
        self.store.save(items)
        return items

    def test_enabled_and_off_here(self):
        items = self.installed("a", "b", "c")
        items["m/b"].enabled = False
        items["m/c"].off_in = ["github.com/x/here"]
        self.store.save(items)
        here = [i.id for i, _ in self.store.active("github.com/x/here")]
        there = [i.id for i, _ in self.store.active("github.com/x/there")]
        self.assertEqual(here, ["m/a"])
        self.assertEqual(there, ["m/a", "m/c"])

    def test_install_order(self):
        items = self.installed("z", "a")
        self.assertEqual(
            [i.id for i, _ in self.store.active("g")], ["m/z", "m/a"]
        )
        self.assertEqual(
            [p.name for _, p in self.store.active("g")],
            [
                "z",
                "a",
            ],
        )
        self.assertTrue(items)

    def test_the_file_is_read_every_time_and_the_plan_once(self):
        """Another terminal's `/plugin off` reaches this one at its next reload
        (Review Focus 4); a version folder never changes, so its plan is read
        once."""
        items = self.installed("a")
        self.assertEqual(len(self.store.active("g")), 1)
        items["m/a"].enabled = False
        self.store.save(items)
        self.assertEqual(self.store.active("g"), [])
        items["m/a"].enabled = True
        self.store.save(items)
        self.store.active("g")
        self.assertEqual(len(self.reads), 1)

    def parses(self):
        """Count the list's reads off the disk, through the one reader."""
        n = []
        real = self.store._parse

        def counted(f):
            n.append(f)
            return real(f)

        patch = mock.patch.object(self.store, "_parse", counted)
        patch.start()
        self.addCleanup(patch.stop)
        return n

    def test_an_unchanged_list_is_read_off_the_disk_once(self):
        """`active()` is asked at every hook event (T5), and the list can run
        to thousands of lines of what runs: it is parsed again only when the
        file is not the one parsed last."""
        self.installed("a", "b")
        n = self.parses()
        self.assertEqual(len(self.store.active("g")), 2)
        self.assertEqual(len(self.store.active("g")), 2)
        self.store.load()
        self.assertEqual(len(n), 1)

    def test_a_save_here_is_read_at_the_next_call(self):
        items = self.installed("a")
        n = self.parses()
        self.store.active("g")
        items["m/a"].enabled = False
        self.store.save(items)
        # Dropped outright, not left to the file's times: a filesystem
        # with coarse ones and a reused inode could keep the old key.
        self.assertIsNone(self.store._cached)
        self.assertEqual(self.store.active("g"), [])
        self.assertGreaterEqual(len(n), 2)

    def test_another_terminals_save_is_read_at_the_next_call(self):
        """Review Focus 4: off in another terminal is off here at the next
        reload."""
        items = self.installed("a")
        self.store.active("g")
        f = paths.plugins_dir() / "installed.json"
        data = json.loads(f.read_text())
        data["plugins"]["m/a"]["enabled"] = False
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(f)
        self.assertEqual(self.store.active("g"), [])
        self.assertTrue(items)

    def test_what_load_hands_back_is_the_callers_to_change(self):
        """The cache holds what was parsed, never the records handed out: a
        caller that changes one and does not save changes nothing."""
        import copy
        import dataclasses

        self.installed("a")
        first = self.store.load()["m/a"]
        kept = copy.deepcopy(first)
        for f in dataclasses.fields(first):
            value = getattr(first, f.name)
            if isinstance(value, list):
                value.append("changed")
            elif isinstance(value, dict):
                value["changed"] = True
                for v in value.values():
                    if isinstance(v, (list, dict)):
                        v.clear()
            else:
                setattr(first, f.name, None)
        self.assertEqual(self.store.load()["m/a"], kept)

    def test_a_plan_with_problems_or_no_folder_is_left_out(self):
        items = self.installed("a", "b")

        def read(path, name):
            if name == "a":
                return Plan(name=name, root=Path(path), problems=["bad"])
            return Plan(name=name, root=Path(path))

        with mock.patch.object(self.store, "_read_plan", read):
            self.assertEqual(
                [i.id for i, _ in self.store.active("g")], ["m/b"]
            )
        self.store._plans.clear()
        self.store.remove("m/b")
        items.pop("m/b")
        # A version folder is read-only, so it goes the way the store
        # deletes one, write bits back first.
        self.store._rmtree(items["m/a"].path)
        self.assertEqual(self.store.active("g"), [])

    def test_a_reader_that_raises_costs_that_plugin_only(self):
        self.installed("a", "b")

        def read(path, name):
            if name == "a":
                raise RuntimeError("boom")
            return Plan(name=name, root=Path(path))

        with mock.patch.object(self.store, "_read_plan", read):
            self.assertEqual(
                [i.id for i, _ in self.store.active("g")], ["m/b"]
            )

    def test_it_marks_what_it_read_as_in_use(self):
        items = self.installed("a")
        self.store._set_marks(items["m/a"].path, [])
        self.store.active("g")
        marks = self.store._marks(items["m/a"].path)
        self.assertIn(os.getpid(), marks)


class RemovingAndPruning(_Home):
    def test_remove_keeps_a_folder_a_live_process_reads(self):
        inst = self.place()
        self.store.save({inst.id: inst})
        self.store.mark_in_use(inst)
        self.assertTrue(self.store.remove("m/p"))
        self.assertEqual(self.store.load(), {})
        self.assertTrue(inst.path.is_dir())

    def test_and_takes_it_once_nobody_does(self):
        inst = self.place()
        self.store.save({inst.id: inst})
        self.store._set_marks(inst.path, [_dead_pid()])
        self.assertTrue(self.store.remove("m/p"))
        self.assertFalse(inst.path.exists())
        self.assertFalse((paths.plugins_dir() / "cache" / "m").exists())

    def test_an_unknown_plugin_is_nothing_to_remove(self):
        self.assertFalse(self.store.remove("m/nothing"))

    def test_prune_takes_old_versions_nobody_uses(self):
        old = self.place(sha="11" * 32)
        new = self.place(sha="22" * 32)
        self.store.save({new.id: new})
        self.store._set_marks(old.path, [_dead_pid()])
        self.store._set_marks(new.path, [_dead_pid()])
        self.assertEqual(self.store.prune_old(), [old.path])
        self.assertFalse(old.path.exists())
        self.assertTrue(new.path.is_dir())

    def test_prune_keeps_an_old_version_a_live_process_reads(self):
        old = self.place(sha="11" * 32)
        new = self.place(sha="22" * 32)
        self.store.save({new.id: new})
        self.store.mark_in_use(old)
        self.assertEqual(self.store.prune_old(), [])
        self.assertTrue(old.path.is_dir())

    def test_prune_deletes_nothing_while_the_list_cannot_be_read(self):
        """A list that does not parse is not an empty list: read as one, every
        plugin's folder would be "named by no record"."""
        inst = self.place()
        self.store.save({inst.id: inst})
        self.store._set_marks(inst.path, [_dead_pid()])
        (paths.plugins_dir() / "installed.json").write_text("{broken")
        self.assertEqual(self.store.prune_old(), [])
        self.assertTrue(inst.path.is_dir())
        self.store.load()
        self.assertTrue(
            any("does not parse" in s for s in self.store.skipped_on_load)
        )

    def test_prune_keeps_a_folder_a_set_aside_record_names(self):
        """A typo in a hand edit is not a request to delete."""
        inst = self.place()
        self.store.save({inst.id: inst})
        self.store._set_marks(inst.path, [_dead_pid()])
        f = paths.plugins_dir() / "installed.json"
        data = json.loads(f.read_text())
        data["plugins"]["m/p"]["market"] = "typo"
        f.write_text(json.dumps(data))
        self.assertEqual(self.store.load(), {})
        self.assertEqual(self.store.prune_old(), [])
        self.assertTrue(inst.path.is_dir())

    def test_prune_never_follows_a_link_out_of_the_cache(self):
        victim = self.tmp / "victim"
        victim.mkdir()
        (victim / "keep.txt").write_text("keep")
        inst = self.place()
        self.store.save({inst.id: inst})
        os.symlink(victim, inst.path.parent / "0123456789ab")
        self.store.prune_old()
        self.assertTrue((victim / "keep.txt").is_file())

    def test_remove_never_deletes_outside_the_cache(self):
        """The record names the folder; a hand edit naming anything else is not
        read (above), and the delete asks again where it lands."""
        victim = self.tmp / "victim"
        victim.mkdir()
        (victim / "keep.txt").write_text("keep")
        inst = self.place()
        inst.path = victim
        self.assertFalse(self.store._delete_version(victim))
        self.assertTrue((victim / "keep.txt").is_file())

    def test_mark_in_use_is_this_process_and_idempotent(self):
        inst = self.place()
        self.store.mark_in_use(inst)
        self.store.mark_in_use(inst)
        self.assertEqual(self.store._marks(inst.path), [os.getpid()])

    def test_a_dead_marker_is_ignored(self):
        inst = self.place()
        self.store._set_marks(inst.path, [_dead_pid()])
        self.assertFalse(self.store._in_use(inst.path))
        self.store.mark_in_use(inst)
        self.assertTrue(self.store._in_use(inst.path))


class TheDataFolder(_Home):
    def test_it_is_made_on_demand_and_private(self):
        inst = self.place()
        d = self.store.data_dir(inst)
        self.assertEqual(d, paths.plugins_dir() / "data" / "m" / "p")
        self.assertTrue(d.is_dir())
        self.assertEqual(d.stat().st_mode & 0o077, 0)

    def test_it_survives_an_update(self):
        old = self.place(sha="11" * 32)
        (self.store.data_dir(old) / "state").write_text("kept")
        new = self.place(sha="22" * 32)
        self.assertEqual(
            (self.store.data_dir(new) / "state").read_text(), "kept"
        )


if __name__ == "__main__":
    unittest.main()
