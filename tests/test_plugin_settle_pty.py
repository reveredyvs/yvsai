"""A terminal takes the plugin check after its first frame, under a pty."""

from __future__ import annotations

import hashlib
import json
import os
import pty
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pty_screen as ps  # noqa: E402

try:
    import pyte  # noqa: F401

    HAVE_PYTE = True
except ImportError:  # pragma: no cover
    HAVE_PYTE = False

_COUNTER = """\
import json, os, threading
from yvsai.store.plugins import store as _s
_real = _s._intact
_out = os.environ["SETTLE_RECORD"]
def _counted(inst, plan):
    if (str(inst.path), inst.runs, bool(inst.fenced)) not in _s._verdicts:
        with open(_out, "a") as f:
            f.write(json.dumps(threading.current_thread().name) + "\\n")
        if os.environ.get("SETTLE_SLOW"):
            import time
            time.sleep(float(os.environ["SETTLE_SLOW"]))
    return _real(inst, plan)
_s._intact = _counted
if os.environ.get("SETTLE_SLOW"):
    # The settle's retake held too, so a line typed meanwhile has the
    # skill only by waiting for all of it, not for the check alone.
    from yvsai.store import skills as _sk
    _snap = _sk.SkillIndex.refresh_snapshot
    def _slow_snap(self):
        if threading.current_thread().name == "plugin-settle":
            import time
            time.sleep(float(os.environ["SETTLE_SLOW"]))
        return _snap(self)
    _sk.SkillIndex.refresh_snapshot = _slow_snap
"""

SKILL = (
    "---\nname: settled\ndescription: a skill the settle brings back\n"
    "---\n\nSETTLED-SKILL-BODY\n"
)


HOOK_SAID = "SESSION-START-RAN"


def _install(home: str, work: Path, hook: bool = False):
    """A plugin with one skill and a script, placed through the real store;
    with `hook`, a SessionStart handler whose words ride the first request."""
    from tests.pluginrig import Pin, build
    from yvsai.store.plugins import manifest, store

    spec = {
        ".claude-plugin/plugin.json": {"name": "p", "version": "1"},
        "skills/settled/SKILL.md": SKILL,
        "scripts/run.sh": "#!/bin/sh\necho run\n",
    }
    if hook:
        spec["hooks/hooks.json"] = {
            "hooks": {
                "SessionStart": [
                    {
                        "matcher": "",
                        "hooks": [
                            {"type": "command", "command": f"echo {HOOK_SAID}"}
                        ],
                    }
                ]
            }
        }
    with mock.patch.dict(os.environ, {"YVSAI_HOME": home}):
        store._cached = None
        root = build(work / "src" / "p", spec)
        plan = manifest.read_plugin(root, name_hint="p")
        assert not plan.problems, plan.problems
        pin = Pin(sha=hashlib.sha256(b"settle").hexdigest())
        inst = store.place(root, plan, "m", pin, True)
        items = store.load()
        items[inst.id] = inst
        store.save(items)
        store._cached = None
        store._plans.clear()
        store._verdicts.clear()
        return inst


def _text(m) -> str:
    c = m.get("content")
    if isinstance(c, list):
        return " ".join(str(p.get("text", "")) for p in c)
    return str(c or "")


def _boot(cls, steps, slow="", env=None, hook=False, before=None):
    tmp = tempfile.TemporaryDirectory()
    cls.addClassCleanup(tmp.cleanup)
    work = Path(tmp.name)
    guard = work / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(_COUNTER)
    cls.record = work / "intact.jsonl"
    ps.SEEN.clear()
    d = ps.Driver(
        cols=100,
        rows=40,
        env={
            "PYTHONPATH": f"{guard}{os.pathsep}{SRC}",
            "SETTLE_RECORD": str(cls.record),
            "SETTLE_SLOW": slow,
            **(env or {}),
        },
    )
    inst = _install(d.home, work, hook=hook)
    if before is not None:
        before(Path(d.home), inst)
    with d:
        cls.frames = d.run(steps)
    cls.requests = [
        r["body"]["messages"]
        for r in ps.SEEN
        if r.get("method") == "POST" and "messages" in r.get("body", {})
    ]


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class TheScreenAnswersWhileItChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _boot(
            cls,
            [
                ("slash", b"/", 1.0, "commands"),
                ("closed", b"\x1b", 0.3),
                ("asked", b"/provider use stub\rhello\r", 40.0, "pong"),
            ],
            slow="3",
        )

    def test_the_list_draws_while_it_checks(self):
        self.assertRegex("\n".join(self.frames["slash"]), r"\d+ commands")

    def test_a_line_typed_meanwhile_goes_with_the_skill(self):
        self.assertTrue(self.requests, "no request reached the stub")
        system = " ".join(
            _text(m) for m in self.requests[0] if m.get("role") == "system"
        )
        self.assertIn("a skill the settle brings back", system)


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class TheCheckIsAfterTheFrame(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        work = Path(tmp.name)
        guard = work / "guard"
        guard.mkdir()
        (guard / "sitecustomize.py").write_text(_COUNTER)
        cls.record = work / "intact.jsonl"
        ps.SEEN.clear()
        d = ps.Driver(
            cols=100,
            rows=40,
            env={
                "PYTHONPATH": f"{guard}{os.pathsep}{SRC}",
                "SETTLE_RECORD": str(cls.record),
            },
        )
        _install(d.home, work)
        with d:
            cls.frames = d.run(
                [
                    ("provider", b"/provider use stub\r", 3.0),
                    ("asked", b"hello\r", 30.0, "pong"),
                    ("palette", b"/settl", 1.0),
                ]
            )
        cls.requests = [
            r["body"]["messages"]
            for r in ps.SEEN
            if r.get("method") == "POST" and "messages" in r.get("body", {})
        ]

    def threads(self) -> list[str]:
        if not self.record.exists():
            return []
        return [json.loads(x) for x in self.record.read_text().splitlines()]

    def test_the_folder_is_checked(self):
        self.assertTrue(self.threads(), "the plugin was never checked")

    def test_never_on_the_thread_that_draws_the_frame(self):
        self.assertNotIn("MainThread", self.threads())

    def test_its_skill_reaches_the_first_request(self):
        self.assertTrue(self.requests, "no request reached the stub")
        system = " ".join(
            _text(m) for m in self.requests[0] if m.get("role") == "system"
        )
        self.assertIn("a skill the settle brings back", system)

    def test_the_control_the_palette_offers_it(self):
        self.assertIn("/settled", "\n".join(self.frames["palette"]))


def _first_text(requests) -> str:
    return " ".join(_text(m) for m in requests[0]) if requests else ""


def _crashed(home: Path, inst) -> None:
    import subprocess

    p = subprocess.Popen(["true"])
    p.wait()
    run = home / "doctor" / "running"
    run.mkdir(parents=True)
    (run / f"{p.pid}.json").write_text(
        json.dumps({"pid": p.pid, "start": "1"})
    )


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class AStartAfterACrash(unittest.TestCase):
    """The advisor's review: an inline settle before the frame took the hold
    down, so nothing was owed a retake and the skills list stayed as the hold
    left it."""

    @classmethod
    def setUpClass(cls):
        _boot(
            cls,
            [
                ("provider", b"/provider use stub\r", 3.0),
                ("asked", b"hello\r", 30.0, "pong"),
            ],
            env={"YVSAI_NO_DOCTOR": None},
            hook=True,
            before=_crashed,
        )

    def test_its_skill_reaches_the_first_request(self):
        self.assertIn(
            "a skill the settle brings back", _first_text(self.requests)
        )

    def test_session_start_fires_once(self):
        self.assertEqual(_first_text(self.requests).count(HOOK_SAID), 1)


def _changed(home: Path, inst) -> None:
    """A file of the installed folder written after its card."""
    f = Path(inst.path) / "scripts" / "run.sh"
    f.chmod(0o755)
    f.write_text("#!/bin/sh\necho something else\n")


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class AFolderChangedSinceItsCard(unittest.TestCase):
    """Named after the frame, on the screen, and loading nothing: the notice is
    said from the settle's thread now."""

    @classmethod
    def setUpClass(cls):
        _boot(
            cls,
            [
                ("settled", b"", 4.0, "approved again"),
                ("palette", b"/settl", 1.0),
            ],
            before=_changed,
        )

    def test_the_notice_is_on_the_screen(self):
        self.assertIn(
            "m/p · nothing loaded until approved again",
            " ".join(self.frames["settled"]),
        )

    def test_its_skill_is_not_offered(self):
        self.assertNotIn("/settled", "\n".join(self.frames["palette"]))


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class ASkillTypedWhileItChecks(unittest.TestCase):
    """`/settled` typed while the check is held: the worker waits for the
    settle before it asks which skill a word names."""

    @classmethod
    def setUpClass(cls):
        _boot(
            cls,
            [("asked", b"/provider use stub\r/settled\r", 25.0, "pong")],
            slow="3",
        )

    def test_the_skill_rides_the_request(self):
        self.assertIn("SETTLED-SKILL-BODY", _first_text(self.requests))


def _skills_count(frame: list[str]) -> int | None:
    import re

    m = re.search(r"(\d+) skills", "\n".join(frame))
    return int(m.group(1)) if m else None


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class TheBoxCountsThePluginsOnceChecked(unittest.TestCase):
    """The box is painted while the check is held, when the plugin's skill
    answers nothing; on the sealed home it read `0 skills` over rea's
    twenty-four for the life of the session."""

    @classmethod
    def setUpClass(cls):
        _boot(cls, [("settled", b"", 10.0)], slow="2")

    def test_the_first_frame_counts_without_it_and_then_with_it(self):
        before = _skills_count(self.frames["boot"])
        after = _skills_count(self.frames["settled"])
        self.assertIsNotNone(before, "\n".join(self.frames["boot"]))
        self.assertEqual(after, before + 1, "\n".join(self.frames["settled"]))
