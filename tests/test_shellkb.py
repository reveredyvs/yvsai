"""Tests for the shell knowledge base."""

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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from yvsai.core import shellkb  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "shell_failures.json"


def as_tool_output(code: int, output: str) -> str:
    """Exactly how tools/builtin.py hands a failure to enrich()."""
    return f"error: exit {code}\n{output[:20000]}"


def run(cmd: str, cwd: str) -> tuple[int, str]:
    """Run a command the way the Command tool does, and return (code, output)."""
    p = subprocess.run(
        [os.environ.get("SHELL") or "/bin/bash", "-c", cmd],
        capture_output=True,
        text=True,
        cwd=cwd,
        timeout=30,
    )
    return p.returncode, (p.stdout or "") + (p.stderr or "")


# ---------------------------------------------------------------------------


class TestIndex(unittest.TestCase):
    def test_builtin_resolves(self):
        info = shellkb.lookup("cd")
        self.assertIsNotNone(info)
        self.assertEqual(info.kind, "builtin")
        self.assertIn("working directory", info.summary)
        self.assertTrue(info.usage.startswith("cd "), info.usage)
        # cd carries the subshell gotcha, which has no error signature.
        self.assertIn("subshell", info.note)

    def test_path_command_resolves(self):
        info = shellkb.lookup("ls")
        self.assertIsNotNone(info)
        self.assertEqual(info.kind, "path")
        self.assertIn("director", info.summary)
        self.assertTrue(info.path.endswith("/ls"), info.path)

    def test_reserved_word_resolves(self):
        info = shellkb.lookup("while")
        self.assertIsNotNone(info)
        self.assertEqual(info.kind, "keyword")

    def test_full_command_line_resolves_to_its_program(self):
        for line, want in (
            ("git status --short", "git"),
            ("sudo -u nobody git log", "git"),
            ("FOO=1 BAR=2 grep -r x .", "grep"),
            ("/usr/bin/env python3 -V", "python3"),
            ("time tar -tf a.tar", "tar"),
        ):
            with self.subTest(line=line):
                info = shellkb.lookup(line)
                self.assertIsNotNone(info, line)
                self.assertEqual(info.name, want)

    def test_syntax_and_test_primaries(self):
        self.assertIn("stderr", shellkb.lookup("2>&1").summary)
        self.assertEqual(shellkb.lookup("${var##pat}").kind, "syntax")
        self.assertIn("exists", shellkb.lookup("-e file").summary)

    def test_unknown_command_is_none(self):
        self.assertIsNone(shellkb.lookup("zzqq_not_a_real_command"))
        self.assertIsNone(shellkb.lookup(""))
        self.assertIsNone(shellkb.lookup("   "))

    def test_stats_are_populated(self):
        s = shellkb.stats()
        self.assertGreater(s["commands"], 500)
        self.assertGreaterEqual(s["builtins"], 30)
        self.assertGreater(s["rules"], 20)
        self.assertGreater(s["described"], 100)


class TestSuggest(unittest.TestCase):
    def test_transposition(self):
        self.assertIn("git", shellkb.suggest("gti"))

    def test_typo_and_truncation(self):
        self.assertIn("python3", shellkb.suggest("pyhton"))
        self.assertTrue(
            any(s.startswith("pyth") for s in shellkb.suggest("pytho"))
        )

    def test_never_suggests_a_command_that_is_not_here(self):
        """The whole point: a 4B runs what we suggest."""
        for typo in ("gti", "pyhton", "sl", "grpe", "mkdri", "gerp"):
            for s in shellkb.suggest(typo):
                with self.subTest(typo=typo, suggestion=s):
                    self.assertTrue(
                        shutil.which(s) or s in shellkb._data()["builtins"],
                        f"suggested {s!r}, which is not on this machine",
                    )

    def test_respects_n(self):
        self.assertLessEqual(len(shellkb.suggest("gti", n=1)), 1)
        self.assertLessEqual(len(shellkb.suggest("gti", n=5)), 5)

    def test_empty(self):
        self.assertEqual(shellkb.suggest(""), [])

    def test_nonsense_suggests_nothing(self):
        self.assertEqual(shellkb.suggest("qqzzxxvv_wwyy"), [])


class TestExitMeaning(unittest.TestCase):
    def test_success_is_none(self):
        self.assertIsNone(shellkb.exit_meaning(0))

    def test_126_127(self):
        self.assertIn("not executable", shellkb.exit_meaning(126))
        self.assertIn("not found", shellkb.exit_meaning(127))

    def test_130_is_sigint(self):
        self.assertIn("SIGINT", shellkb.exit_meaning(130))

    def test_other_signals(self):
        self.assertIn("SIGKILL", shellkb.exit_meaning(137))
        self.assertIn("SIGTERM", shellkb.exit_meaning(143))
        self.assertIn("SIGPIPE", shellkb.exit_meaning(141))
        self.assertIn("SIGSEGV", shellkb.exit_meaning(139))

    def test_negative_codes_are_signals_too(self):
        """Subprocess reports a signalled shell as -N, bash reports 128+N."""
        self.assertIn("SIGKILL", shellkb.exit_meaning(-9))
        self.assertIn("SIGINT", shellkb.exit_meaning(-2))
        self.assertEqual(shellkb.exit_meaning(-9), shellkb.exit_meaning(137))

    def test_timeout_convention(self):
        self.assertIn("timed out", shellkb.exit_meaning(124))

    def test_garbage_is_none(self):
        self.assertIsNone(shellkb.exit_meaning("nonsense"))
        self.assertIsNone(shellkb.exit_meaning(None))


class TestDiagnoseSilence(unittest.TestCase):
    """A wrong hint is worse than no hint, so silence is a feature."""

    def test_empty_error(self):
        self.assertIsNone(shellkb.diagnose("ls", ""))
        self.assertIsNone(shellkb.diagnose("ls", "   "))

    def test_unknown_error(self):
        self.assertIsNone(
            shellkb.diagnose(
                "mycmd --run",
                "error: exit 1\nmycmd: the flux capacitor is misaligned (code Q7)",
            )
        )

    def test_unknown_error_with_no_status_line(self):
        self.assertIsNone(
            shellkb.diagnose(
                "widget build", "widget: build profile 'x' is not registered"
            )
        )

    def test_plain_failure_says_nothing(self):
        """Exit 1 with no output is not something we can explain."""
        self.assertIsNone(shellkb.diagnose("false", "error: exit 1\n"))

    def test_git_own_suggestion_is_left_alone(self):
        err = (
            "error: exit 1\ngit: 'statuss' is not a git command. See 'git --help'.\n"
            "\nThe most similar command is\n\tstatus\n"
        )
        self.assertIsNone(shellkb.diagnose("git statuss", err))


class TestDiagnoseLive(unittest.TestCase):
    """Reproduce the failure, then assert on whatever this machine printed."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="shellkb-test-")
        d = Path(cls.dir)
        (d / "adir").mkdir()
        (d / "afile.txt").write_text("alpha\nbeta\n")
        (d / "fulldir").mkdir()
        (d / "fulldir" / "x").write_text("x")
        (d / "noexec.sh").write_text("#!/bin/bash\necho hi\n")
        os.chmod(d / "noexec.sh", 0o644)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def check(self, cmd: str, *expected: str) -> str:
        code, output = run(cmd, self.dir)
        self.assertNotEqual(code, 0, f"{cmd!r} was supposed to fail")
        hint = shellkb.diagnose(cmd, as_tool_output(code, output))
        self.assertIsNotNone(
            hint, f"no hint for {cmd!r}\nreal output: {output!r}"
        )
        for want in expected:
            self.assertIn(
                want, hint, f"{cmd!r} -> {hint!r}\nreal output: {output!r}"
            )
        return hint

    # -- the ten-plus distinct real failures --------------------------------

    def test_01_command_not_found_suggests_a_real_command(self):
        self.check("gti status", "git")

    def test_02_cp_needs_recursive(self):
        self.check("cp adir adir2", "cp -r")

    def test_03_grep_needs_recursive(self):
        self.check("grep alpha adir", "grep -r")

    def test_04_rm_needs_recursive(self):
        self.check("rm adir", "rm -r")

    def test_05_rmdir_on_a_full_directory(self):
        self.check("rmdir fulldir", "rm -r")

    def test_06_mkdir_needs_parents(self):
        self.check("mkdir a/b/c", "mkdir -p")

    def test_07_find_exec_needs_a_terminator(self):
        self.check("find . -name '*.txt' -exec ls {}", "-exec", "\\;")

    def test_08_not_executable(self):
        self.check("./noexec.sh", "chmod +x")

    def test_09_glob_that_matched_nothing(self):
        self.check("ls *.nomatch", "glob")

    def test_10_unbalanced_quote(self):
        self.check("echo 'unterminated", "Unbalanced")

    def test_11_is_a_directory(self):
        self.check("cat adir", "directory")

    def test_12_missing_file_names_the_path(self):
        self.check("cat nosuchfile.txt", "nosuchfile.txt")

    def test_13_invalid_flag_blames_the_right_program(self):
        self.check("ls --nosuchoption", "ls", "--help")

    def test_14_invalid_flag_inside_a_pipeline(self):
        """The complaint comes from xargs, not from the echo in front of it."""
        hint = self.check("echo a | xargs --nosuchflag", "xargs")
        self.assertNotIn("echo", hint)

    def test_15_sed_script_unterminated(self):
        self.check("sed 's/a/b' afile.txt", "sed")

    def test_16_unquoted_expansion_word_splits(self):
        code, output = run(
            'touch "s p a c e.txt"; for f in $(ls); do wc -l $f; done',
            self.dir,
        )
        hint = shellkb.diagnose(
            "for f in $(ls); do wc -l $f; done", as_tool_output(code, output)
        )
        self.assertIsNotNone(hint, output)
        self.assertIn("split", hint)

    def test_17_xargs_exit_123_on_spaces(self):
        code, output = run('touch "a b.txt"; ls | xargs wc -l', self.dir)
        self.assertEqual(code, 123, "xargs' documented status changed")
        hint = shellkb.diagnose(
            "ls | xargs wc -l", as_tool_output(code, output)
        )
        self.assertIn("-print0", hint)

    def test_18_grep_exit_1_is_not_a_failure(self):
        code, output = run("grep zzznotthere afile.txt", self.dir)
        self.assertEqual(code, 1)
        hint = shellkb.diagnose(
            "grep zzznotthere afile.txt", as_tool_output(code, output)
        )
        self.assertIn("not a failure", hint)

    def test_19_cd_in_a_subshell_did_not_persist(self):
        code, output = run("(cd adir); cat nested_only.txt", self.dir)
        hint = shellkb.diagnose(
            "(cd adir); cat nested_only.txt", as_tool_output(code, output)
        )
        self.assertIn("subshell", hint)

    def test_19b_but_not_when_cd_itself_is_what_failed(self):
        """`(cd /nosuchdir && make)` already chains."""
        cmd = "(cd /nosuchdir && make)"
        code, output = run(cmd, self.dir)
        hint = shellkb.diagnose(cmd, as_tool_output(code, output))
        self.assertNotIn("subshell", hint or "")
        self.assertIn("/nosuchdir", hint or "")

    def test_20_crlf_line_endings(self):
        p = Path(self.dir) / "crlf.sh"
        p.write_bytes(b"ls -la\r\necho done\r\n")
        code, output = run("bash crlf.sh", self.dir)
        hint = shellkb.diagnose("bash crlf.sh", as_tool_output(code, output))
        self.assertIsNotNone(hint, output)
        self.assertIn("CRLF", hint)

    def test_21_makefile_needs_tabs(self):
        (Path(self.dir) / "Makefile.sp").write_text("all:\n    echo hi\n")
        self.check("make -f Makefile.sp", "TAB")

    def test_22_not_a_git_repository(self):
        self.check("git status", "git init")

    def test_23_python_module_missing(self):
        self.check("python3 -c 'import nosuchmodule_xyz'", "nosuchmodule_xyz")

    def test_24_signal_is_decoded(self):
        code, output = run("bash -c 'kill -9 $$'", self.dir)
        hint = shellkb.diagnose(
            "bash -c 'kill -9 $$'", as_tool_output(code, output)
        )
        self.assertIn("SIGKILL", hint)

    def test_25_timeout(self):
        code, output = run("timeout 1 sleep 5", self.dir)
        self.assertEqual(code, 124)
        self.assertIn(
            "timeout",
            shellkb.diagnose(
                "timeout 1 sleep 5", as_tool_output(code, output)
            ),
        )


class TestDiagnoseFixtures(unittest.TestCase):
    """The captured corpus: wide coverage and a regression net."""

    @classmethod
    def setUpClass(cls):
        cls.cases = json.loads(FIXTURES.read_text())
        cls.hints = {
            c["id"]: shellkb.diagnose(
                c["cmd"], as_tool_output(c["code"], c["output"])
            )
            for c in cls.cases
        }

    def test_fixture_is_substantial(self):
        self.assertGreaterEqual(len(self.cases), 100)

    def test_expected_fixes(self):
        """Each captured failure maps to the fix it is supposed to map to."""
        expect = {
            "not_found_typo": "python3",
            "not_found_typo2": "git",
            "noexec": "chmod +x",
            "perm_read": "not root",
            "bad_shebang": "#!",
            "exec_format": "#!",
            "cat_dir": "directory",
            "grep_dir_no_r": "grep -r",
            "cp_dir_no_r": "cp -r",
            "rm_dir_no_r": "rm -r",
            "rmdir_not_empty": "rm -r",
            "mkdir_no_parent": "mkdir -p",
            "find_exec_no_semicolon": "\\;",
            "sed_unterminated": "delimiter",
            "awk_syntax": "awk",
            "unmatched_quote": "Unbalanced",
            "syntax_near_token": "Syntax error",
            "ambiguous_redirect": "redirect target",
            "test_unary": "Quote it",
            "var_unbound": "set -u",
            "glob_no_match": "glob",
            "cd_subshell": "subshell",
            "cd_subshell_lost_cwd": "subshell",
            "cd_subshell_target_missing": "/nosuchdir",
            "cd_subshell_both_missing": "x.txt",
            "xargs_spaces": "-print0",
            "find_xargs_spaces": "-print0",
            "for_loop_space": "split",
            "grep_no_match": "not a failure",
            "sigpipe_broken": "pipe",
            "timeout_kill": "timeout",
            "tar_not_archive": "tar archive",
            "make_tab_error": "TAB",
            "make_bad_target": "target",
            "make_no_makefile": "Makefile",
            "git_not_repo": "git init",
            "git_merge_conflict": "conflict",
            "git_stash_empty": "stash",
            "git_no_upstream": "git remote add",
            "pip_externally_mgd": "venv",
            "python_module": "nosuchmodule_xyz",
            "node_module": "npm install",
            "npm_no_pkg": "package.json",
            "jq_parse": "valid JSON",
            "curl_dns": "DNS",
            "curl_refused": "listening",
            "ssh_nohost": "DNS",
            "sudo_noninteractive": "user to run",
            "apt_no_root": "root",
            "systemctl_user": "unit",
            "crlf_bash": "CRLF",
            "invalid_option": "--help",
            "kill_no_such_pid": "PID",
            "too_many_symlinks": "symlink",
            "ln_exists": "ln -sfn",
            "heredoc_unterminated": "here-doc",
            "mkdir_exists": "mkdir -p",
            "bad_arith": "zero",
            "sigkill": "SIGKILL",
        }
        self.assertGreaterEqual(len(expect), 10)
        for cid, want in expect.items():
            with self.subTest(case=cid):
                hint = self.hints.get(cid)
                self.assertIsNotNone(hint, f"{cid} produced no hint")
                self.assertIn(want, hint, f"{cid} -> {hint!r}")

    def test_expected_silence(self):
        for cid in (
            "git_bad_subcmd",
            "python_syntax",  # the traceback already points at it
            "pipefail_hidden",  # exit 1, no output, no signature
            "date_bad_fmt",
        ):  # nothing generalisable to say
            with self.subTest(case=cid):
                self.assertIsNone(self.hints.get(cid))

    def test_every_hint_fits_the_budget(self):
        """The whole design rests on this: ~50 tokens, injected into a result."""
        for cid, hint in self.hints.items():
            if hint is None:
                continue
            with self.subTest(case=cid):
                self.assertLessEqual(len(hint), shellkb.MAX_CHARS, hint)
                self.assertLessEqual(
                    len(hint.splitlines()), shellkb.MAX_LINES, hint
                )
                self.assertFalse(
                    hint.startswith(
                        (
                            "It looks like",
                            "It seems",
                            "You may want",
                            "Perhaps",
                        )
                    ),
                    f"{cid}: hedging prose, not a fix: {hint!r}",
                )

    def test_coverage(self):
        hinted = sum(1 for h in self.hints.values() if h)
        self.assertGreater(
            hinted / len(self.cases),
            0.8,
            f"only {hinted}/{len(self.cases)} captured failures hinted",
        )

    def test_deterministic(self):
        again = {
            c["id"]: shellkb.diagnose(
                c["cmd"], as_tool_output(c["code"], c["output"])
            )
            for c in self.cases
        }
        self.assertEqual(self.hints, again)


class TestSyntaxTableIsTrue(unittest.TestCase):
    """Every documented expansion is executed, so the table cannot rot."""

    def check(self, script: str, want: str):
        code, out = run(script, "/tmp")
        self.assertEqual(out.strip(), want, f"{script!r} -> {out!r}")

    def test_parameter_expansions_behave_as_documented(self):
        v = "v=/a/b/c.txt; "
        self.check(v + 'echo "${v##*/}"', "c.txt")  # longest prefix
        self.check(v + 'echo "${v#*/}"', "a/b/c.txt")  # shortest prefix
        self.check(v + 'echo "${v%.*}"', "/a/b/c")  # shortest suffix
        self.check(v + 'echo "${v%%/*}"', "")  # longest suffix
        self.check(v + 'echo "${#v}"', "10")  # length
        self.check(v + 'echo "${v/\\//-}"', "-a/b/c.txt")  # first replacement
        self.check(v + 'echo "${v//\\//-}"', "-a-b-c.txt")  # every replacement
        self.check(v + 'echo "${v:1:3}"', "a/b")  # substring
        self.check('unset u; echo "${u:-fallback}"', "fallback")
        self.check('u=set; echo "${u:-fallback}"', "set")
        self.check('unset u; echo "${u:+yes}"', "")
        self.check('u=x; echo "${u:+yes}"', "yes")
        self.check("echo $((3 * 4))", "12")

    def test_redirection_behaves_as_documented(self):
        self.check("ls /nosuchpath 2>/dev/null; true", "")
        self.check("ls /nosuchpath >/dev/null 2>&1; true", "")
        self.check("cat <<<'here string'", "here string")
        self.check("cat <<EOF\nbody\nEOF", "body")

    def test_pipefail_behaves_as_documented(self):
        code, _ = run("set -o pipefail; false | true", "/tmp")
        self.assertEqual(code, 1)
        code, _ = run("false | true", "/tmp")
        self.assertEqual(code, 0)


class TestLoad(unittest.TestCase):
    def test_cold_load_is_under_100ms(self):
        src = Path(__file__).resolve().parent.parent / "src"
        prog = textwrap.dedent(f"""
            import sys, time
            sys.path.insert(0, {str(src)!r})
            from yvsai.core import shellkb
            t = time.perf_counter()
            shellkb._data()
            print((time.perf_counter() - t) * 1000)
        """)
        best = min(
            float(
                subprocess.run(
                    [sys.executable, "-c", prog],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout
            )
            for _ in range(3)
        )
        self.assertLess(best, 100.0, f"cold load took {best:.1f} ms")

    def test_import_does_not_load_the_data(self):
        """Importing shellkb must cost nothing; the file loads on first use."""
        src = Path(__file__).resolve().parent.parent / "src"
        prog = textwrap.dedent(f"""
            import sys
            sys.path.insert(0, {str(src)!r})
            from yvsai.core import shellkb
            print(shellkb._data.cache_info().currsize)
        """)
        out = subprocess.run(
            [sys.executable, "-c", prog],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertEqual(out, "0")

    def test_data_file_ships_inside_the_package(self):
        from importlib import resources

        self.assertTrue(
            (resources.files("yvsai.data") / "shell.json.gz").is_file()
        )


if __name__ == "__main__":
    unittest.main()


class TranspositionsReachTheRanking(unittest.TestCase):
    """rank() has always promoted anagrams but it only ever saw what
    get_close_matches returned."""

    def test_the_two_letter_case_the_docstring_cites(self):
        self.assertIn("ls", shellkb.suggest("sl"))

    def test_it_comes_first(self):
        self.assertEqual(shellkb.suggest("sl")[0], "ls")

    def test_longer_transpositions_too(self):
        for typo, want in (
            ("grpe", "grep"),
            ("mkdri", "mkdir"),
            ("ecoh", "echo"),
        ):
            self.assertEqual(
                shellkb.suggest(typo)[0], want, f"{typo} did not find {want}"
            )

    def test_the_cases_that_already_worked_still_do(self):
        """The control."""
        self.assertEqual(shellkb.suggest("gti")[0], "git")

        pool = shellkb._live_commands()
        # Six to nine characters: long enough to be a truncation.
        # Longer than that and it is found but ranked out.
        probe = next(
            (
                c
                for c in pool
                if 6 <= len(c) <= 9
                and c.isalpha()
                and sum(1 for o in pool if o.startswith(c[:4])) <= 3
            ),
            None,
        )
        self.assertIsNotNone(probe, "no unambiguous command to truncate")
        self.assertIn(probe, shellkb.suggest(probe[:4]))

    def test_an_exact_name_is_not_offered_as_its_own_correction(self):
        self.assertNotIn("ls", shellkb.suggest("ls"))


class TheReadOnlyHintKnowsAboutTheFence(unittest.TestCase):
    """The advice has to name a path that is actually writable."""

    ERROR = as_tool_output(
        1, "touch: cannot touch '/tmp/probe': Read-only file system"
    )

    def hint(self, mode):
        from yvsai.core import sandbox

        was = sandbox.mode
        sandbox.mode = mode
        try:
            return shellkb.diagnose("touch /tmp/probe", self.ERROR, 1) or ""
        finally:
            sandbox.mode = was

    def test_inside_a_workspace_fence_it_does_not_send_you_to_tmp(self):
        h = self.hint("workspace")
        self.assertNotIn("under /tmp", h)
        self.assertIn("TMPDIR", h)

    def test_and_names_the_working_directory_too(self):
        self.assertIn("working directory", self.hint("workspace"))

    def test_under_a_readonly_fence_it_names_the_scratch(self):
        h = self.hint("readonly")
        self.assertNotIn("under /tmp", h)
        self.assertIn("readonly", h)
        self.assertIn("TMPDIR", h)
        self.assertNotIn("nothing on this", h)

    def test_with_the_fence_off_the_old_advice_stands(self):
        """The control."""
        self.assertIn("/tmp", self.hint("off"))


class TheReadOnlyHintRecognisesOtherWordingsForIt(unittest.TestCase):
    """A denied write does not always print "read-only file system"."""

    def hint(self, output):
        from yvsai.core import sandbox

        was = sandbox.mode
        sandbox.mode = "workspace"
        try:
            return (
                shellkb.diagnose(
                    "chromium --headless --screenshot=/tmp/x.png about:blank",
                    as_tool_output(1, output),
                    1,
                )
                or ""
            )
        finally:
            sandbox.mode = was

    def test_a_bare_erofs_token_names_the_fence(self):
        """The gap: node's full message DOES carry "read-only file system" and
        was already caught, but a terser tool prints only the errno name with
        no phrase behind it."""
        h = self.hint("could not write screenshot: [Errno 30] EROFS")
        self.assertIn("TMPDIR", h)
        self.assertIn("sandbox", h.lower())

    def test_node_style_full_message_is_still_caught(self):
        h = self.hint("Error: EROFS: read-only file system, open '/tmp/x.png'")
        self.assertIn("TMPDIR", h)

    def test_the_gnu_wording_still_works(self):
        """The control: the phrase the rule already knew is unaffected."""
        h = self.hint("cannot create '/tmp/x.png': Read-only file system")
        self.assertIn("TMPDIR", h)

    def test_erofs_is_a_word_not_a_substring(self):
        """`mkfs` and `kill -1` were anchored after exactly this shape of false
        positive."""
        h = self.hint("aerofs daemon: connection refused")
        self.assertNotIn("TMPDIR", h)
        self.assertNotIn("sandbox", h.lower())
