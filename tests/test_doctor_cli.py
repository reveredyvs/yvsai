"""`yvsai doctor` from the shell: its words, its exit codes, and a real boot of
the binary in a sealed home, both ways.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from yvsai.core import doctor  # noqa: E402
from yvsai.core.doctor import Finding, cli  # noqa: E402


def _checks(*found):
    by_area: dict[str, list] = {}
    for f in found:
        by_area.setdefault(f.area, []).append(f)
    return {a: (lambda q, n, a=a: by_area[a]) for a in by_area}


class Words(unittest.TestCase):
    def run_cli(self, argv, *found):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(doctor._CHECKS, _checks(*found), clear=True):
            code = cli.main(argv, out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_nothing_failing_is_zero(self):
        code, out, _ = self.run_cli(
            [],
            Finding("install", "ok", "fine"),
            Finding("system", "warn", "meh", fix="/deps install"),
        )
        self.assertEqual(code, 0)
        self.assertIn("  ✓ fine", out)
        self.assertIn("  ⚠ meh", out)
        self.assertIn("      fix: /deps install", out)
        self.assertTrue(out.rstrip().endswith("No problems found, 1 warning"))

    def test_a_failure_is_one(self):
        code, out, _ = self.run_cli([], Finding("providers", "fail", "bad"))
        self.assertEqual(code, 1)
        self.assertIn("  ✗ bad", out)
        self.assertTrue(out.rstrip().endswith("1 problem found"))

    def test_all_passed(self):
        _, out, _ = self.run_cli([], Finding("install", "ok", "fine"))
        self.assertTrue(out.rstrip().endswith("All checks passed"))

    def test_a_word_it_does_not_know_is_two(self):
        code, out, err = self.run_cli(["--fix"], Finding("install", "ok", "x"))
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("usage: yvsai doctor", err)

    def test_verbose_shows_detail(self):
        f = Finding("system", "warn", "x", detail="the detail line")
        _, quiet, _ = self.run_cli([], f)
        _, loud, _ = self.run_cli(["-v"], f)
        self.assertNotIn("the detail line", quiet)
        self.assertIn("the detail line", loud)

    def test_json(self):
        code, out, _ = self.run_cli(
            ["--json"], Finding("system", "fail", "x", code="bug-worker")
        )
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data["findings"][0]["code"], "bug-worker")

    def test_quick_and_offline_reach_the_checks(self):
        seen = []
        with mock.patch.dict(
            doctor._CHECKS,
            {"install": lambda q, n: seen.append((q, n)) or []},
            clear=True,
        ):
            cli.main(["--quick", "--offline"], out=io.StringIO())
        self.assertEqual(seen, [(True, False)])

    def test_the_ascii_fallback(self):
        with mock.patch.dict(os.environ, {"YVSAI_ASCII": "1"}):
            _, out, _ = self.run_cli(
                [],
                Finding("install", "ok", "a"),
                Finding("install", "fail", "b"),
            )
        self.assertIn("  + a", out)
        self.assertIn("  x b", out)
        self.assertNotIn("✓", out)


class ASealedBoot(unittest.TestCase):
    """The real binary, in a home of its own, with nothing of this machine's to
    adopt: HOME, YVSAI_HOME and the llama-server sealed."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-doctor-home-"))
        self.user = Path(tempfile.mkdtemp(prefix="yvsai-doctor-user-"))
        for d in (self.home, self.user):
            self.addCleanup(shutil.rmtree, d, True)
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.free_port = s.getsockname()[1]
        s.close()
        (self.home / "settings.json").write_text(
            json.dumps({"port": self.free_port})
        )

    def run_doctor(self, *args):
        env = dict(os.environ)
        for k in ("YVSAI_SESSION", "YVSAI_SCOPE", "DISPLAY"):
            env.pop(k, None)
        env.update(
            YVSAI_HOME=str(self.home),
            HOME=str(self.user),
            PYTHONPATH=str(SRC),
            YVSAI_NO_SEED="1",
            YVSAI_LLAMA_SERVER="",
        )
        return subprocess.run(
            [sys.executable, "-m", "yvsai", "doctor", *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_nothing_to_talk_to_fails(self):
        r = self.run_doctor("--offline")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("✗ there is no hosted provider", r.stdout)
        self.assertIn("fix: /setup", r.stdout)
        self.assertRegex(r.stdout.strip().splitlines()[-1], r"problems? found")

    def test_a_working_setup_exits_zero(self):
        # A local endpoint with no key needs nothing more: a
        # hosted-only home with no llama-server, no fence and the
        # sandbox off has nothing broken.
        (self.home / "providers.json").write_text(
            json.dumps(
                {
                    "_active": "lan",
                    "lan": {
                        "base_url": f"http://127.0.0.1:{self.free_port}/v1"
                    },
                }
            )
        )
        r = self.run_doctor("--offline")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        last = r.stdout.strip().splitlines()[-1]
        self.assertTrue(
            last == "All checks passed"
            or last.startswith("No problems found"),
            last,
        )
        self.assertNotIn("✗", r.stdout)

    def test_it_starts_no_boot(self):
        r = self.run_doctor("--offline", "--json")
        data = json.loads(r.stdout)
        self.assertIn("findings", data)
        # A boot makes the database and the session's rows; the doctor
        # makes neither.
        self.assertFalse(list(self.home.rglob("*.db")))
        self.assertFalse(list(self.home.rglob("trace.jsonl")))

    def test_the_report_names_no_home(self):
        r = self.run_doctor("--offline", "-v")
        self.assertNotIn(str(self.user), r.stdout)
        self.assertNotIn(str(self.home), r.stdout)


if __name__ == "__main__":
    unittest.main()
