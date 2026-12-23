"""The real module in a home of its own, as `test_doctor_cli.ASealedBoot` runs
it: HOME, YVSAI_HOME and the llama-server sealed. This copy is a source
checkout, never npm's install, so `yvsai update` says so and asks the registry
nothing; the doors past that are `test_update.TheCommand`'s.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"


class TheShell(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-update-home-"))
        self.user = Path(tempfile.mkdtemp(prefix="yvsai-update-user-"))
        for d in (self.home, self.user):
            self.addCleanup(shutil.rmtree, d, True)
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        (self.home / "settings.json").write_text(json.dumps({"port": port}))

    def yvsai(self, *args, env=None):
        e = dict(os.environ)
        for k in ("YVSAI_SESSION", "YVSAI_SCOPE", "DISPLAY"):
            e.pop(k, None)
        e.update(
            YVSAI_HOME=str(self.home),
            HOME=str(self.user),
            PYTHONPATH=str(SRC),
            YVSAI_NO_SEED="1",
            YVSAI_LLAMA_SERVER="",
        )
        e.update(env or {})
        return subprocess.run(
            [sys.executable, "-m", "yvsai", *args],
            env=e,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_update_answers_without_the_app(self):
        r = self.yvsai("update")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("not npm's install", r.stderr)
        self.assertNotIn("\x1b[?1049h", r.stdout)  # no full screen

    def test_update_check_and_its_usage(self):
        r = self.yvsai("update", "--check")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("not npm's install", r.stderr)
        r = self.yvsai("update", "-h")
        self.assertEqual(r.returncode, 0)
        self.assertIn("usage: yvsai update [--check]", r.stdout)

    def test_from_inside_yvsai_it_names_the_command(self):
        r = self.yvsai("update", env={"YVSAI_SESSION": "abc"})
        self.assertEqual(r.returncode, 2)
        self.assertIn("/update", r.stderr)

    def test_an_unknown_word_is_refused_not_opened(self):
        r = self.yvsai("updte")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no command 'updte'", r.stderr)
        self.assertIn("did you mean update", r.stderr)
        self.assertIn("yvsai -h", r.stderr)
        self.assertNotIn("\x1b[?1049h", r.stdout)
        r = self.yvsai("hello", "there")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no command 'hello'", r.stderr)
        self.assertNotIn("did you mean", r.stderr)

    def test_the_help_names_it(self):
        r = self.yvsai("-h")
        self.assertEqual(r.returncode, 0)
        self.assertIn("yvsai update [--check]", r.stdout)

    def test_flags_and_the_known_words_keep_their_paths(self):
        r = self.yvsai("--version")
        self.assertEqual(r.returncode, 0)
        self.assertRegex(r.stdout.strip(), r"^\d+\.\d+\.\d+")
        r = self.yvsai("--home", str(self.home), "--version")
        self.assertEqual(r.returncode, 0)
        r = self.yvsai("doctor", "--nonsense")
        self.assertEqual(r.returncode, 2)
        self.assertIn("yvsai doctor: no option", r.stderr)
        # The program starting itself always leads with a flag.
        r = self.yvsai("--cron-health")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("scheduled tasks", r.stdout)
        r = self.yvsai("--child", "nosuchagent")
        self.assertNotIn("no command", r.stderr)


if __name__ == "__main__":
    unittest.main()
