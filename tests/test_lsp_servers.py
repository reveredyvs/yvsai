"""Who runs a plugin's language servers, and when (`core/lsp/servers.py`)."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from unittest import mock

from tests import SLACK
from tests.pluginrig import Rig

FAKE = (Path(__file__).parent / "fixtures" / "fake_lsp_server.py").read_text()


def lsp_files(*flags: str, **spec) -> dict:
    conf = {
        "command": sys.executable,
        "args": ["${CLAUDE_PLUGIN_ROOT}/lsp/fake.py", *flags],
        "extensionToLanguage": {".py": "python"},
        "env": {"FAKE_LSP_LOG": "${CLAUDE_PLUGIN_DATA}/sent.jsonl"},
    }
    conf.update(spec)
    return {".lsp.json": {"fake": conf}, "lsp/fake.py": FAKE}


class Case(Rig):
    def setUp(self):
        super().setUp()
        here = os.getcwd()
        os.chdir(self.work)
        self.addCleanup(os.chdir, here)
        from yvsai.core.lsp import servers

        self.lsp = servers
        servers.reset()
        self.addCleanup(servers.reset)

    def add(self, *flags, name="p", **spec):
        return self.install(
            extra=lsp_files(*flags, **spec), name=name, fenced=False
        )

    def file(self, text: str, name: str = "a.py") -> Path:
        p = self.work / name
        p.write_text(text)
        return p

    def sent(self, inst) -> list[dict]:
        log = self.store.data_dir(inst) / "sent.jsonl"
        if not log.exists():
            return []
        return [json.loads(x) for x in log.read_text().splitlines()]


class NothingRunsUntilAFileIsTouched(Case):
    def test_reading_the_configs_starts_nothing(self):
        self.add()
        self.assertTrue(self.lsp.configured())
        self.assertEqual(self.lsp.running(), [])

    def test_a_file_no_server_takes_starts_nothing(self):
        self.add()
        self.assertIsNone(self.lsp.after_write(str(self.file("x", "a.txt"))))
        self.assertEqual(self.lsp.running(), [])

    def test_nothing_configured_is_nothing(self):
        self.assertFalse(self.lsp.configured())
        self.assertIsNone(self.lsp.after_write(str(self.file("x"))))


class AfterAnEdit(Case):
    def test_errors_and_warnings_come_back_as_a_note(self):
        self.add()
        p = self.file("x = 1  # ERROR\ny = 2  # WARN\nz = 3  # INFO\n")
        got = self.lsp.after_write(str(p))
        self.assertEqual((got.errors, got.warnings), (1, 1))
        # This program's sentence, in its own container; the server's
        # words in an envelope after it, information beside them.
        self.assertIn("<system_note_", got.note)
        self.assertIn("language server fake", got.note)
        self.assertIn("1 error and 1 warning", got.note)
        self.assertIn("<untrusted_data_", got.note)
        self.assertIn("a.py:1:10: error: error on line 1", got.note)
        self.assertIn("a.py:2:10: warning: warn on line 2", got.note)
        self.assertNotIn("info on line 3", got.note)
        self.assertEqual(self.lsp.running(), ["fake"])

    def test_a_clean_file_says_nothing(self):
        self.add()
        got = self.lsp.after_write(str(self.file("x = 1\n")))
        self.assertEqual((got.errors, got.warnings), (0, 0))
        self.assertEqual(got.note, "")

    def test_the_next_edit_is_a_change_and_its_fix_is_seen(self):
        self.add()
        p = self.file("x  # ERROR\n")
        self.assertEqual(self.lsp.after_write(str(p)).errors, 1)
        p.write_text("x\n")
        self.assertEqual(self.lsp.after_write(str(p)).errors, 0)

    def test_many_are_cut_and_counted(self):
        self.add()
        p = self.file("".join(f"v{i}  # ERROR\n" for i in range(40)))
        got = self.lsp.after_write(str(p))
        self.assertEqual(got.errors, 40)
        self.assertIn("… 20 more", got.note)

    def test_diagnostics_off_waits_for_nothing(self):
        self.add(diagnostics=False)
        self.assertIsNone(self.lsp.after_write(str(self.file("x # ERROR"))))

    def test_a_slow_server_is_not_waited_for_long(self):
        self.add("--slow-diagnostics")
        p = self.file("x  # ERROR\n")
        t0 = time.monotonic()
        got = self.lsp.after_write(str(p), wait=0.3)
        self.assertLess(time.monotonic() - t0, 1.8)
        self.assertIsNone(got)


class TheConfig(Case):
    def test_its_variables_are_put_in(self):
        inst = self.add(workspaceFolder="${CLAUDE_PROJECT_DIR}")
        self.lsp.after_write(str(self.file("x\n")))
        init = next(m for m in self.sent(inst) if m["method"] == "initialize")
        self.assertEqual(init["params"]["rootUri"], self.work.as_uri())

    def test_options_and_settings_reach_it(self):
        inst = self.add(
            initializationOptions={"o": 1}, settings={"fake": {"s": 2}}
        )
        self.lsp.after_write(str(self.file("x\n")))
        init = next(m for m in self.sent(inst) if m["method"] == "initialize")
        self.assertEqual(init["params"]["initializationOptions"], {"o": 1})
        self.assertIn(
            "workspace/didChangeConfiguration",
            [m["method"] for m in self.sent(inst)],
        )

    def test_its_request_timeout_is_in_milliseconds(self):
        self.add("--deaf-hover", requestTimeout=300)
        p = self.file("def thing():\n    pass\n")
        t0 = time.monotonic()
        out = self.lsp.navigate("hover", str(p), 1, 6)
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertIn("did not answer", out)

    def test_it_is_started_through_the_plugin_fence(self):
        from yvsai.store.plugins import fence

        self.add()
        seen = []
        real = fence.launch

        def launch(argv, inst, plan, cwd, extra=None):
            seen.append((list(argv), inst.id, cwd, dict(extra or {})))
            return real(argv, inst, plan, cwd, extra)

        with mock.patch.object(fence, "launch", launch):
            self.lsp.after_write(str(self.file("x\n")))
        (argv, pid, cwd, extra) = seen[0]
        self.assertEqual(argv[0], sys.executable)
        self.assertTrue(argv[1].endswith("/lsp/fake.py"))
        self.assertNotIn("${", argv[1])
        self.assertEqual(cwd, str(self.work))
        self.assertTrue(extra["FAKE_LSP_LOG"].endswith("sent.jsonl"))

    def test_a_command_that_is_not_there_is_said(self):
        self.install(
            extra={
                ".lsp.json": {
                    "nope": {
                        "command": "no-such-language-server-here",
                        "extensionToLanguage": {".py": "python"},
                    }
                }
            },
            fenced=False,
        )
        self.assertIsNone(self.lsp.after_write(str(self.file("x\n"))))
        out = self.lsp.navigate("hover", str(self.file("x\n")), 1, 1)
        self.assertIn("could not be started", out)


class EscDuringAStart(Case):
    def test_it_ends_the_wait_and_gives_nothing_up(self):
        # A first start holds the edit's turn for its handshake; Esc
        # ends that wait, and the next file tries again
        import threading

        self.add("--slow-init")
        p = self.file("x  # ERROR\n")
        threading.Timer(0.3, self.lsp.abort).start()
        t0 = time.monotonic()
        self.assertIsNone(self.lsp.after_write(str(p)))
        self.assertLess(time.monotonic() - t0, 1.5)
        got = self.lsp.after_write(str(p), wait=3.0)
        self.assertEqual(got.errors, 1)


class ACrash(Case):
    def test_it_is_started_again(self):
        self.add("--crash-once", str(self.tmp / "crashed"))
        p = self.file("a\n")
        self.lsp.after_write(str(p))
        p.write_text("b\n")
        self.assertIsNone(self.lsp.after_write(str(p)))  # it dies here
        p.write_text("c  # ERROR\n")
        got = self.lsp.after_write(str(p))
        self.assertEqual(got.errors, 1)

    def test_not_when_restart_on_crash_is_off(self):
        self.add(
            "--crash-once", str(self.tmp / "crashed"), restartOnCrash=False
        )
        p = self.file("a\n")
        self.lsp.after_write(str(p))
        p.write_text("b\n")
        self.lsp.after_write(str(p))
        p.write_text("c  # ERROR\n")
        self.assertIsNone(self.lsp.after_write(str(p)))
        out = self.lsp.navigate("hover", str(p), 1, 1)
        self.assertIn("restartOnCrash", out)

    def test_not_past_max_restarts(self):
        self.add("--crash-once", str(self.tmp / "crashed"), maxRestarts=0)
        p = self.file("a\n")
        self.lsp.after_write(str(p))
        p.write_text("b\n")
        self.lsp.after_write(str(p))
        p.write_text("c  # ERROR\n")
        self.assertIsNone(self.lsp.after_write(str(p)))


class TwoClaimOneExtension(Case):
    def test_the_first_installed_keeps_it_and_the_other_is_said(self):
        first = self.add(name="p")
        self.add(name="q")
        conf = self.lsp.for_path(str(self.work / "a.py"))
        self.assertEqual(conf.pid, first.id)
        from yvsai.store.plugins import loaders

        said = " ".join(loaders.clashes(self.scope))
        self.assertIn(".py", said)
        self.assertIn("m/q", said)


class TheNavigation(Case):
    SRC = "def thing():\n    pass\n\nthing()\n"

    def test_definition(self):
        self.add()
        p = self.file(self.SRC)
        out = self.lsp.navigate("definition", str(p), 4, 2)
        self.assertIn("a.py:1:5", out)

    def test_references(self):
        self.add()
        p = self.file(self.SRC)
        out = self.lsp.navigate("references", str(p), 4, 2)
        self.assertIn("2 references", out)
        self.assertIn("a.py:1:5", out)
        self.assertIn("a.py:4:1", out)

    def test_hover(self):
        self.add()
        p = self.file(self.SRC)
        self.assertIn("thing", self.lsp.navigate("hover", str(p), 4, 2))

    def test_a_file_no_server_takes(self):
        self.add()
        out = self.lsp.navigate("hover", str(self.file("x", "a.go")), 1, 1)
        self.assertIn("no language server", out)

    def test_it_reads_the_file_as_it_is_now(self):
        self.add()
        p = self.file("def a():\n    pass\n")
        self.lsp.after_write(str(p))
        p.write_text("x = 1\ndef thing():\n    pass\nthing()\n")
        out = self.lsp.navigate("definition", str(p), 4, 2)
        self.assertIn("a.py:2:5", out)


class TheLifetime(Case):
    def test_a_read_starts_it_without_waiting(self):
        self.add()
        t0 = time.monotonic()
        self.lsp.touch(str(self.file("x\n")))
        self.assertLess(time.monotonic() - t0, 0.5 * SLACK)
        deadline = time.monotonic() + 5
        while self.lsp.running() != ["fake"]:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)

    def test_stop_all_ends_them(self):
        self.add()
        self.lsp.after_write(str(self.file("x\n")))
        (pid,) = self.lsp.pids()
        self.lsp.stop_all()
        self.assertEqual(self.lsp.running(), [])
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_what_a_plugin_info_is_told(self):
        inst = self.add()
        _, plan = self.lsp._plugin(inst.id)
        lines = self.lsp.describe(inst, plan)
        self.assertEqual(len(lines), 1)
        self.assertIn("language server fake (.py)", lines[0])
        self.assertIn("not started", lines[0])
        self.assertIn(sys.executable, lines[0])
