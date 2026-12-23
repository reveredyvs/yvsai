"""The seam exists so a turn can run against a sandbox; the local half exists
so the terminal does not notice.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yvsai.core import backend  # noqa: E402


class TestLocalFs(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.fs = backend.LocalBackend()

    def test_write_then_read_round_trips_bytes(self):
        p = self.dir / "a.txt"
        self.fs.write(str(p), b"hello\n")
        self.assertEqual(self.fs.read(str(p)), b"hello\n")

    def test_append_adds_rather_than_replaces(self):
        p = self.dir / "a.txt"
        self.fs.write(str(p), b"one\n")
        self.fs.write(str(p), b"two\n", append=True)
        self.assertEqual(self.fs.read(str(p)), b"one\ntwo\n")

    def test_a_whole_file_write_preserves_the_mode(self):
        """A temp file inherits umask, not the original mode."""
        p = self.dir / "run.sh"
        self.fs.write(str(p), b"one\n")
        os.chmod(p, 0o755)
        self.fs.write(str(p), b"two\n")
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o755)

    def test_a_whole_file_write_replaces_rather_than_truncating(self):
        """Atomicity is not durability, and this is the atomicity half: a
        reader must never see a half-written file."""
        p = self.dir / "a.txt"
        self.fs.write(str(p), b"one\n")
        self.fs.write(str(p), b"two\n")
        self.assertEqual(sorted(os.listdir(self.dir)), ["a.txt"])

    def test_read_takes_an_offset_and_a_limit(self):
        """Three callers want part of a file: _looks_binary probes 8k,
        jobs._edge seeks to the tail of a build log, and Proc.read_new reads
        from a mark."""
        p = self.dir / "a.txt"
        self.fs.write(str(p), b"0123456789")
        self.assertEqual(self.fs.read(str(p), limit=4), b"0123")
        self.assertEqual(self.fs.read(str(p), offset=6), b"6789")
        self.assertEqual(self.fs.read(str(p), offset=2, limit=3), b"234")

    def test_stat_of_a_file(self):
        p = self.dir / "a.txt"
        self.fs.write(str(p), b"xyz")
        st = self.fs.stat(str(p))
        self.assertTrue(st.exists)
        self.assertTrue(st.is_file)
        self.assertFalse(st.is_dir)
        self.assertEqual(st.size, 3)

    def test_stat_of_something_absent_answers_rather_than_raises(self):
        """Every caller asks `exists` before acting, and an exception here
        would turn a routine miss into a lost turn."""
        st = self.fs.stat(str(self.dir / "nope"))
        self.assertFalse(st.exists)
        self.assertFalse(st.is_file)
        self.assertFalse(st.is_dir)

    def test_list_names_only(self):
        self.fs.write(str(self.dir / "a"), b"")
        self.fs.write(str(self.dir / "b"), b"")
        self.assertEqual(sorted(self.fs.list(str(self.dir))), ["a", "b"])

    def test_mkdir_makes_parents(self):
        self.fs.mkdir(str(self.dir / "x" / "y"))
        self.assertTrue(self.fs.stat(str(self.dir / "x" / "y")).is_dir)

    def test_remove_deletes(self):
        p = self.dir / "a"
        self.fs.write(str(p), b"")
        self.fs.remove(str(p))
        self.assertFalse(self.fs.stat(str(p)).exists)

    def test_rename_moves(self):
        """jobs.adopt() files a foreground log under its job number, so job 4's
        output is not sitting in fg-278950-1787225185964.log under a name with
        no job number in it."""
        a, b = self.dir / "a", self.dir / "b"
        self.fs.write(str(a), b"x")
        self.fs.rename(str(a), str(b))
        self.assertFalse(self.fs.stat(str(a)).exists)
        self.assertEqual(self.fs.read(str(b)), b"x")

    def test_walk_prunes_skipped_directories(self):
        self.fs.mkdir(str(self.dir / "src"))
        self.fs.mkdir(str(self.dir / "node_modules"))
        self.fs.write(str(self.dir / "src" / "a.py"), b"")
        self.fs.write(str(self.dir / "node_modules" / "b.js"), b"")
        got = self.fs.walk(str(self.dir), frozenset({"node_modules"}), 100)
        self.assertEqual([Path(p).name for p in got], ["a.py"])

    def test_walk_honours_the_cap(self):
        for i in range(5):
            self.fs.write(str(self.dir / f"f{i}"), b"")
        self.assertEqual(len(self.fs.walk(str(self.dir), frozenset(), 3)), 3)


class TestAWriteNeverParksOnAPipe(unittest.TestCase):
    """`open()` of a FIFO for writing waits for a reader, for ever, in a call
    Esc's push reaches nothing in."""

    WALL = 3.0

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.fs = backend.LocalBackend()

    def bounded(self, fn):
        """What `fn` returned or raised, or fail if it is still going."""
        import threading

        box = {}

        def run():
            try:
                box["out"] = fn()
            except BaseException as e:  # noqa: BLE001
                box["err"] = e

        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(self.WALL)
        if t.is_alive():
            # Let the parked writer go, so the suite does not keep
            # it.
            for name in os.listdir(self.dir):
                p = self.dir / name
                try:
                    fd = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
                except OSError:
                    continue
                self.addCleanup(os.close, fd)
            t.join(2)
            self.fail("the write parked on a pipe")
        return box

    def test_an_append_to_a_fifo_nobody_reads_is_refused(self):
        p = self.dir / "log.txt"
        os.mkfifo(p)
        box = self.bounded(lambda: self.fs.write(str(p), b"x", append=True))
        self.assertIsInstance(box.get("err"), OSError)
        self.assertIn("not a regular file", str(box["err"]))

    def test_an_append_to_a_fifo_somebody_reads_sends_it_nothing(self):
        """With a reader the open succeeds, and the bytes would go to whoever
        is listening: judged on the descriptor, before a byte."""
        p = self.dir / "log.txt"
        os.mkfifo(p)
        reader = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, reader)
        box = self.bounded(lambda: self.fs.write(str(p), b"x", append=True))
        self.assertIsInstance(box.get("err"), OSError)
        self.assertIn("not a regular file", str(box["err"]))
        try:
            got = os.read(reader, 16)
        except BlockingIOError:
            got = b""
        self.assertEqual(got, b"")

    def test_a_whole_write_whose_staging_name_is_a_fifo_is_refused(self):
        p = self.dir / "new.txt"
        os.mkfifo(str(p) + ".tmp")
        box = self.bounded(lambda: self.fs.write(str(p), b"data"))
        self.assertIsInstance(box.get("err"), OSError)
        self.assertIn("not a regular file", str(box["err"]))
        self.assertIn("new.txt.tmp", str(box["err"]))
        self.assertFalse(p.exists())

    def test_a_whole_write_over_a_fifo_replaces_it_with_the_file(self):
        """The control, and it always worked: a whole write never opens the
        target, it renames over it."""
        p = self.dir / "was-a-pipe.txt"
        os.mkfifo(p)
        box = self.bounded(lambda: self.fs.write(str(p), b"data"))
        self.assertNotIn("err", box)
        self.assertEqual(p.read_bytes(), b"data")

    def test_the_controls_an_ordinary_file_is_written_as_it_was(self):
        p = self.dir / "a.txt"
        (self.dir / "a.txt.tmp").write_bytes(b"stale staging file")
        self.fs.write(str(p), b"one\n")
        self.fs.write(str(p), b"two\n", append=True)
        self.assertEqual(p.read_bytes(), b"one\ntwo\n")
        self.assertFalse((self.dir / "a.txt.tmp").exists())
        q = self.dir / "made.txt"
        self.fs.write(str(q), b"x", append=True)
        self.assertEqual(q.read_bytes(), b"x")
        made = self.dir / "plain.txt"
        made.write_bytes(b"")
        self.assertEqual(q.stat().st_mode & 0o777, made.stat().st_mode & 0o777)
        os.chmod(p, 0o750)
        self.fs.write(str(p), b"three\n")
        self.assertEqual(p.stat().st_mode & 0o777, 0o750)

    def test_write_file_says_so_in_a_sentence(self):
        """Through the tool: an `error:` line the model can act on."""
        from yvsai.tools.builtin import WriteFile

        p = self.dir / "new.txt"
        os.mkfifo(str(p) + ".tmp")
        box = self.bounded(lambda: WriteFile().run(path=str(p), content="x"))
        self.assertNotIn("err", box)
        self.assertTrue(box["out"].startswith("error:"), box["out"])
        self.assertIn("not a regular file", box["out"])


class TestLocalExec(unittest.TestCase):
    def setUp(self):
        self.ex = backend.LocalBackend()
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_a_command_runs_and_its_output_comes_back(self):
        proc = self.ex.spawn(["/bin/sh", "-c", "echo hi"], cwd=None, env=None)
        self.assertEqual(proc.wait(timeout=10), 0)
        self.assertIn(b"hi", proc.read_new())

    def test_read_new_returns_only_what_is_new(self):
        proc = self.ex.spawn(
            ["/bin/sh", "-c", "echo one; sleep 0.4; echo two"],
            cwd=None,
            env=None,
        )
        first = b""
        while b"one" not in first:
            first += proc.read_new()
        proc.wait(timeout=10)
        rest = proc.read_new()
        self.assertNotIn(b"one", rest)
        self.assertIn(b"two", rest)

    def test_a_caller_may_name_the_log(self):
        """jobs.start writes to logs_dir()/job-<id>-<pid>.log."""
        want = self.dir / "job-1-999.log"
        proc = self.ex.spawn(
            ["/bin/sh", "-c", "echo hi"], cwd=None, env=None, log=str(want)
        )
        proc.wait(timeout=10)
        self.assertEqual(proc.log, str(want))
        self.assertIn(b"hi", want.read_bytes())

    def test_stdin_is_devnull(self):
        proc = self.ex.spawn(
            ["/bin/sh", "-c", "read x; echo got=$?"], cwd=None, env=None
        )
        self.assertEqual(proc.wait(timeout=10), 0)
        self.assertIn(b"got=1", proc.read_new())

    def test_kill_reaches_the_whole_group(self):
        """A shell pipeline is several processes; killing the first orphans the
        rest, which is why the child gets its own session at launch."""
        proc = self.ex.spawn(
            ["/bin/sh", "-c", "sleep 30 | cat"], cwd=None, env=None
        )
        proc.kill()
        self.assertIsNotNone(proc.wait(timeout=10))

    def test_wait_answers_none_while_it_is_still_running(self):
        proc = self.ex.spawn(["/bin/sh", "-c", "sleep 30"], cwd=None, env=None)
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.kill)
        self.assertIsNone(proc.wait(timeout=0.2))


class TestTheDefaultBackend(unittest.TestCase):
    def test_active_is_local_until_configured(self):
        self.assertIsInstance(backend.active(), backend.LocalBackend)

    def test_is_local_says_so(self):
        """Grep's ripgrep path and view_media are gated on this: both are host
        calls, and a remote backend has to take another route."""
        self.assertTrue(backend.is_local())

    def test_the_spill_directory_is_the_session_results_dir_locally(self):
        """Overflow tells the model to grep the file it wrote, so the file has
        to be where the tools that grep are going to look."""
        from yvsai import paths

        self.assertEqual(backend.spill_dir(), str(paths.session_results_dir()))


if __name__ == "__main__":
    unittest.main()


class TestResolve(unittest.TestCase):
    """Where a relative path lands."""

    def test_a_relative_path_resolves_against_the_session_cwd(self):
        backend.set_cwd("/tmp/somewhere")
        self.addCleanup(backend.set_cwd, None)
        self.assertEqual(backend.resolve("a/b.txt"), "/tmp/somewhere/a/b.txt")

    def test_an_absolute_path_is_left_alone(self):
        backend.set_cwd("/tmp/somewhere")
        self.addCleanup(backend.set_cwd, None)
        self.assertEqual(backend.resolve("/etc/hosts"), "/etc/hosts")

    def test_a_tilde_expands(self):
        self.assertEqual(
            backend.resolve("~/x"),
            os.path.join(os.path.expanduser("~"), "x"),
        )

    def test_with_no_cwd_set_it_falls_back_to_the_process(self):
        """The terminal has always resolved against os.getcwd(), and must keep
        doing so."""
        backend.set_cwd(None)
        self.assertEqual(backend.resolve("x"), os.path.join(os.getcwd(), "x"))


class TestTheSessionOwnsTheWorkingDirectory(unittest.TestCase):
    def test_a_session_carries_a_cwd(self):
        """_in_scope and write_targets are asked on the host, so a guest-side
        chdir would make "is this path in scope" a round trip."""
        from yvsai.core.session import Session

        self.assertIn("cwd", Session.__init__.__code__.co_names)


class _Counting:
    """A backend that is not this machine's, wrapping one that is."""

    def __init__(self):
        self.inner = backend.LocalBackend()
        self.calls: list[tuple] = []

    def __getattr__(self, name):
        attr = getattr(self.inner, name)
        if not callable(attr):
            return attr

        def record(*a, **kw):
            self.calls.append((name, *a))
            return attr(*a, **kw)

        return record


class TestFileToolsUseTheBackend(unittest.TestCase):
    """The reroute, asserted where it can be seen: swap the backend for one
    that counts, and the tools must go through it."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.be = _Counting()
        backend.configure(self.be)
        self.addCleanup(backend.configure, backend.LocalBackend())

    def ops(self) -> set[str]:
        return {c[0] for c in self.be.calls}

    def test_read_file_goes_through_the_fs_backend(self):
        from yvsai.tools.builtin import ReadFile

        p = self.dir / "a.txt"
        p.write_text("hello\n")
        out = ReadFile().run(path=str(p))
        self.assertIn("hello", out)
        self.assertIn("read", self.ops())

    def test_write_file_goes_through_the_fs_backend(self):
        from yvsai.tools.builtin import WriteFile

        p = self.dir / "new.txt"
        WriteFile().run(path=str(p), content="x")
        self.assertIn("write", self.ops())
        self.assertEqual(p.read_text(), "x")

    def test_edit_file_goes_through_the_fs_backend(self):
        from yvsai.tools.builtin import EditFile

        p = self.dir / "a.txt"
        p.write_text("one\n")
        EditFile().run(path=str(p), old_string="one", new_string="two")
        self.assertIn("write", self.ops())
        self.assertEqual(p.read_text(), "two\n")

    def test_list_dir_goes_through_the_fs_backend(self):
        from yvsai.tools.builtin import ListDir

        (self.dir / "a.txt").write_text("x")
        out = ListDir().run(path=str(self.dir))
        self.assertIn("a.txt", out)
        self.assertIn("list", self.ops())

    def test_glob_walks_through_the_fs_backend(self):
        from yvsai.tools.builtin import Glob

        (self.dir / "a.py").write_text("x")
        out = Glob().run(pattern="*.py", path=str(self.dir))
        self.assertIn("a.py", out)
        self.assertIn("walk", self.ops())

    def test_grep_walks_and_reads_through_the_fs_backend(self):
        """Ripgrep is a host binary found with shutil.which, so a backend that
        is not this machine's takes the pure-python path."""
        from yvsai.tools.builtin import Grep

        (self.dir / "a.txt").write_text("needle\n")
        out = Grep().run(pattern="needle", path=str(self.dir))
        self.assertIn("needle", out)
        self.assertIn("walk", self.ops())
        self.assertIn("read", self.ops())


class TestTheSeamStaysClosed(unittest.TestCase):
    """`Path.exists()` is one keystroke away forever."""

    FS = {
        "read_text",
        "write_text",
        "read_bytes",
        "write_bytes",
        "iterdir",
        "rglob",
        "unlink",
        "is_file",
        "is_dir",
        "exists",
        "touch",
    }
    OS = {"walk", "listdir", "scandir", "replace", "chmod", "makedirs"}
    EXEC = {"Popen", "run", "call", "check_output"}

    def offenders(self, path: Path, kinds=("fs", "exec")) -> list[str]:
        import ast

        text = path.read_text()
        lines = text.splitlines()
        tree = ast.parse(text)
        out = []

        def excused(node) -> bool:
            row = lines[node.lineno - 1] if node.lineno <= len(lines) else ""
            return "# host-only" in row

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or excused(node):
                continue
            f = node.func
            if not isinstance(f, ast.Attribute):
                continue
            on = f.value.id if isinstance(f.value, ast.Name) else None
            if "fs" in kinds and f.attr in self.FS and on != "backend":
                out.append(f"{path.name}:{node.lineno} .{f.attr}()")
            elif "fs" in kinds and on == "os" and f.attr in self.OS:
                out.append(f"{path.name}:{node.lineno} os.{f.attr}()")
            elif (
                "exec" in kinds
                and on == "subprocess"
                and f.attr in (self.EXEC)
            ):
                out.append(f"{path.name}:{node.lineno} subprocess.{f.attr}()")
        return out

    def test_builtin_asks_a_backend_for_files(self):
        src = ROOT / "src" / "yvsai" / "tools" / "builtin.py"
        self.assertEqual(self.offenders(src, kinds=("fs",)), [])

    def test_builtin_spawns_through_a_backend(self):
        src = ROOT / "src" / "yvsai" / "tools" / "builtin.py"
        self.assertEqual(self.offenders(src, kinds=("exec",)), [])

    def test_the_scan_would_catch_a_file_call(self):
        """A control."""
        p = Path(tempfile.mkdtemp()) / "x.py"
        self.addCleanup(shutil.rmtree, p.parent, True)
        p.write_text("from pathlib import Path\nPath('a').read_text()\n")
        self.assertEqual(len(self.offenders(p, kinds=("fs",))), 1)

    def test_the_scan_would_catch_a_spawn(self):
        p = Path(tempfile.mkdtemp()) / "x.py"
        self.addCleanup(shutil.rmtree, p.parent, True)
        p.write_text("import subprocess\nsubprocess.Popen(['x'])\n")
        self.assertEqual(len(self.offenders(p, kinds=("exec",))), 1)

    def test_the_marker_is_what_excuses_a_line(self):
        """The opt-out has to be visible in the source, or it is not an
        opt-out."""
        p = Path(tempfile.mkdtemp()) / "x.py"
        self.addCleanup(shutil.rmtree, p.parent, True)
        p.write_text(
            "import subprocess\nsubprocess.Popen(['x'])  # host-only\n"
        )
        self.assertEqual(self.offenders(p, kinds=("exec",)), [])


class TestWalkKeepsWalkFilesProperties(unittest.TestCase):
    """The four properties `walk_files` was carrying before it moved."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.fs = backend.LocalBackend()

    def test_dot_directories_are_pruned(self):
        (self.dir / ".git").mkdir()
        (self.dir / ".git" / "HEAD").write_text("x")
        (self.dir / "a.py").write_text("x")
        got = self.fs.walk(str(self.dir), frozenset(), 100)
        self.assertEqual([Path(p).name for p in got], ["a.py"])

    def test_names_is_matched_inside_the_walk(self):
        """`cap` has to count files the caller wanted."""
        for i in range(5):
            (self.dir / f"x{i}.txt").write_text("")
        (self.dir / "a.py").write_text("")
        got = self.fs.walk(str(self.dir), frozenset(), 3, names="*.py")
        self.assertEqual([Path(p).name for p in got], ["a.py"])

    def test_ignore_case_matches_an_upper_case_name(self):
        """Fnmatch is case-sensitive on POSIX, so 'Upper.PY' was invisible to
        '*.py' with nothing on screen saying why."""
        (self.dir / "Upper.PY").write_text("")
        got = self.fs.walk(
            str(self.dir), frozenset(), 100, names="*.py", ignore_case=True
        )
        self.assertEqual([Path(p).name for p in got], ["Upper.PY"])

    def test_the_budget_stops_a_walk_that_is_taking_too_long(self):
        """A search on a cold cache must not hang the turn."""
        for i in range(3):
            d = self.dir / f"d{i}"
            d.mkdir()
            (d / "f.txt").write_text("")
        got = self.fs.walk(str(self.dir), frozenset(), 100, budget_s=-1.0)
        self.assertEqual(got, [])


class TestShellUsesTheExecBackend(unittest.TestCase):
    def setUp(self):
        self.be = _Counting()
        backend.configure(self.be)
        self.addCleanup(backend.configure, backend.LocalBackend())

    def test_run_or_detach_spawns_through_the_backend(self):
        from yvsai.tools.builtin import run_or_detach

        out, code, job = run_or_detach("echo hi", timeout=10)
        self.assertEqual(code, 0)
        self.assertIn("hi", out)
        self.assertIn("spawn", {c[0] for c in self.be.calls})

    def test_run_interruptible_spawns_through_the_backend(self):
        from yvsai.tools.builtin import run_interruptible

        r = run_interruptible(["/bin/sh", "-c", "echo hi"], timeout=10)
        self.assertEqual(r.returncode, 0)
        self.assertIn("hi", r.stdout)
        self.assertIn("spawn", {c[0] for c in self.be.calls})

    def test_a_timeout_still_raises_the_type_callers_catch(self):
        """Command.run catches subprocess.TimeoutExpired by name to say "timed
        out after Ns"."""
        import subprocess

        from yvsai.tools.builtin import run_interruptible

        with self.assertRaises(subprocess.TimeoutExpired):
            run_interruptible(["/bin/sh", "-c", "sleep 30"], timeout=0.3)

    def test_esc_stops_the_child_through_the_backend(self):
        """Under a sandbox that pid belongs to the guest, so the signal lands
        on the host or on nothing."""
        from yvsai.tools.builtin import Command

        proc = backend.active().spawn(
            ["/bin/sh", "-c", "sleep 30"], cwd=None, env=None
        )
        Command._running = proc
        self.addCleanup(setattr, Command, "_running", None)
        Command.abort_running()
        self.assertIsNotNone(proc.wait(timeout=10))
        self.assertIsNone(Command._running)


class TestTheRemainingConsumers(unittest.TestCase):
    def setUp(self):
        self.be = _Counting()
        backend.configure(self.be)
        self.addCleanup(backend.configure, backend.LocalBackend())

    def ops(self) -> set[str]:
        return {c[0] for c in self.be.calls}

    def test_the_spill_file_goes_through_the_fs_backend(self):
        """`overflow` tells the model to grep the file it wrote."""
        from yvsai.core import overflow

        out = overflow.apply("bash", "x" * (overflow.LIMIT + 1))
        self.assertIn("write", self.ops())
        self.assertIn("more characters in", out)

    def test_a_job_spawns_through_the_exec_backend(self):
        from yvsai.tools import jobs

        j = jobs.start("echo hi")
        self.addCleanup(jobs.kill, j.id)
        self.assertIn("spawn", self.ops())

    def test_a_job_log_is_read_through_the_fs_backend(self):
        from yvsai.tools import jobs

        j = jobs.start("echo hi")
        self.addCleanup(jobs.kill, j.id)
        j.proc.wait(timeout=10)
        self.assertIn("hi", jobs.output(j.id))
        self.assertIn("read", self.ops())

    def test_view_media_refuses_rather_than_reading_this_machine(self):
        """A guest path would answer "no such file" here, and a path that
        exists on both would read the host's copy."""
        from yvsai.tools.view_media import ViewMedia

        out = ViewMedia().run(path="/etc/hostname")
        self.assertIn("not available in this session", out)

    def test_view_media_still_works_on_the_local_path(self):
        """A control."""
        backend.configure(backend.LocalBackend())
        out = ViewMediaProbe()
        self.assertNotIn("not available in this session", out)


def ViewMediaProbe() -> str:
    from yvsai.tools.view_media import ViewMedia

    return ViewMedia().run(path="/nonexistent-abcdef.png")
