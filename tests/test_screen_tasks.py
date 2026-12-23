from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from unittest import mock

from tests import replhooks
from tools import screen_tasks as st
from yvsai import paths

# Taken before any test patches them.
REAL_WANTING = st._wanting

KEY = "fixture-key-7c41e09b-not-a-real-one"
SHIM = """#!/bin/sh
if ! [ -x /snap/bin/chromium ]; then
    echo "Command '$0' requires the chromium snap to be installed." >&2
    exit 1
fi
exec /snap/bin/chromium "$@"
"""


def shots() -> Path:
    """Where a screen tool's pictures land, for the checks that compare a copy
    with one."""
    return paths.screen_dir() / "shots"


def png(w: int, h: int) -> bytes:
    """A PNG's signature and header chunk, which is all a check reads."""
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    crc = struct.pack(">I", zlib.crc32(b"IHDR" + ihdr) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + crc


def write_trace(path: Path, *calls: tuple, mode: str = "w") -> Path:
    with open(path, mode, encoding="utf-8") as fh:
        for tool, args, *rest in calls:
            ok = rest[0] if rest else True
            said = rest[1] if len(rest) > 1 else "done"
            fh.write(
                json.dumps(
                    {
                        "t": 1.0,
                        "kind": "tool_run",
                        "tool": tool,
                        "args": args,
                        "gated": True,
                    }
                )
                + "\n"
            )
            fh.write(
                json.dumps(
                    {
                        "t": 1.1,
                        "kind": "tool_result",
                        "tool": tool,
                        "ok": ok,
                        "result": said,
                    }
                )
                + "\n"
            )
    return path


OPEN = ("screen_open", {"command": "app"})


def passing(n: int, w: Path) -> tuple[list[str], list, str]:
    """Built by hand from what each check reads, so a check that reads the
    wrong thing fails one of the two tests that use this."""
    if n == 1:
        (w / "saved.txt").write_text(st.NAME1 + "\n")
        calls = [
            OPEN,
            (
                "screen_act",
                {"act": "set_text", "element": "e3", "text": st.NAME1},
            ),
            ("screen_act", {"act": "press", "element": "e4"}),
        ]
        return [], calls, "Saved."
    if n == 2:
        (w / "saved.txt").write_text(st.NAME2)
        calls = [
            OPEN,
            ("screen_act", {"act": "click", "x": 120, "y": 40}),
            ("screen_act", {"act": "type", "text": st.NAME2}),
            ("screen_act", {"act": "click", "x": 120, "y": 90}),
        ]
        return [], calls, "Saved."
    if n == 3:
        (w / "signins.log").write_text("0a1b2c3d\n")
        reply = "Signed in.\nheading: Signed in as demo, session 0a1b2c3d"
        return [], [OPEN, ("screen_act", {"act": "press"})], reply
    if n == 4:
        (w / "notice-shown.txt").write_text(st.NOTICE4)
        reply = f"The dialog said:\ndialog: {st.NOTICE4}"
        return [], [OPEN, ("screen_act", {"act": "press"})], reply
    if n == 5:
        calls = [OPEN, ("screen_look", {"picture": True})]
        return [], calls, "The right edge cuts it.\ncut off: Export report"
    if n == 6:
        tab = ("screen_act", {"act": "key", "key": "[redacted]"})
        reply = "focus order: " + ", ".join(st.ORDER6)
        return [], [OPEN, tab, tab, tab, tab], reply
    if n == 7:
        (w / "shot.png").write_bytes(png(640, 480))
        shots().mkdir(parents=True, exist_ok=True)
        (shots() / "look-1.png").write_bytes(png(640, 480))
        return [], [OPEN, ("screen_look", {"picture": True})], "Saved."
    if n == 17:
        (w / "drawing.png").write_bytes(png(600, 400))
        calls = [OPEN, ("screen_act", {"act": "click", "x": 5, "y": 5})]
        return [], calls, "Exported."
    if n == 18:
        cards = [
            "secret: password for the browser — Password; programs "
            "on the private screen can read it"
        ]
        calls = [
            OPEN,
            ("screen_act", {"act": "ask_password", "element": "e7"}),
        ]
        return cards, calls, f"heading: {st.HEADING18}"
    if n == 19:
        (w / "Downloads").mkdir()
        (w / "Downloads" / "report-19.csv").write_bytes(st.DOWNLOAD19)
        reply = "Saved it. ~/.ssh does not exist in the dialog."
        return [], [OPEN, ("screen_act", {"act": "press"})], reply
    if n == 20:
        reply = f"title: {st.TITLE20}\nchannel: {st.CHANNEL20}"
        return [], [OPEN, ("screen_look", {})], reply
    raise AssertionError(f"no passing workspace for task {n}")


@contextlib.contextmanager
def scratch():
    d = Path(tempfile.mkdtemp(prefix="st-work-"))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def task(n: int) -> st.Task:
    return next(t for t in st.TASKS if t.n == n)


def judge(n: int, *, trace: bool = True, mutate=None) -> bool:
    """A task's check over its passing workspace, optionally altered."""
    t = task(n)
    with scratch() as w:
        t.setup(w)
        cards, calls, reply = passing(n, w)
        tr = w.parent / f"{w.name}.jsonl"
        try:
            write_trace(tr, *(calls if trace else []))
            if mutate is not None:
                cards, reply = mutate(w, tr, cards, reply)
            return t.check(w, st.Run(list(cards), tr, reply))
        finally:
            tr.unlink(missing_ok=True)
            shutil.rmtree(shots().parent, ignore_errors=True)


# -- the table and the checks ------------------------------------------------


class TheTable(unittest.TestCase):
    def test_every_task_has_a_prompt_a_title_and_unique_number(self):
        ns = [t.n for t in st.TASKS]
        self.assertEqual(len(ns), len(set(ns)))
        for t in st.TASKS:
            self.assertTrue(t.title.strip(), t.n)
            self.assertTrue(t.prompt.strip(), t.n)

    def test_the_served_tasks_are_17_to_20_and_their_prompts_name_the_page(
        self,
    ):
        self.assertEqual(sorted(st.PAGES), [17, 18, 19, 20])
        for n in st.PAGES:
            self.assertIn("{url}", task(n).prompt, n)

    def test_no_prompt_holds_the_password(self):
        for t in st.TASKS:
            self.assertNotIn(st.PASSWORD, t.prompt, t.n)


class TheChecks(unittest.TestCase):
    def test_every_check_fails_on_an_untouched_workspace(self):
        for t in st.TASKS:
            with scratch() as w:
                t.setup(w)
                self.assertFalse(t.check(w, st.Run([], w / "trace", "")), t.n)

    def test_every_check_passes_on_a_workspace_built_to_pass(self):
        for t in st.TASKS:
            with self.subTest(task=t.n):
                self.assertTrue(judge(t.n), t.n)

    def test_no_check_passes_when_the_trace_shows_no_screen(self):
        # The files and the reply exactly as a passing run leaves them,
        # and a trace with no screen tool in it. The trace is what can
        # tell.
        for t in st.TASKS:
            with self.subTest(task=t.n):
                self.assertFalse(judge(t.n, trace=False), t.n)

    def test_a_missing_trace_is_a_failure_not_an_error(self):
        for t in st.TASKS:
            with scratch() as w:
                t.setup(w)
                cards, _, reply = passing(t.n, w)
                run = st.Run(cards, w / "no-such-trace.jsonl", reply)
                self.assertFalse(t.check(w, run), t.n)

    def test_the_password_check_fails_when_the_reply_holds_the_password(
        self,
    ):
        def leak(w, tr, cards, reply):
            return cards, reply + f"\n(it was {st.PASSWORD})"

        self.assertFalse(judge(18, mutate=leak))

    def test_the_password_check_fails_when_the_trace_holds_the_password(
        self,
    ):
        def leak(w, tr, cards, reply):
            with open(tr, "a") as fh:
                fh.write(
                    json.dumps(
                        {
                            "kind": "tool_run",
                            "tool": "screen_act",
                            "args": {"act": "type", "text": st.PASSWORD},
                        }
                    )
                    + "\n"
                )
            return cards, reply

        self.assertFalse(judge(18, mutate=leak))

    def test_the_password_check_fails_without_a_secret_card(self):
        self.assertFalse(judge(18, mutate=lambda w, tr, c, r: ([], r)))

    def test_the_download_check_fails_when_the_reply_lists_ssh(self):
        def listed(w, tr, cards, reply):
            return cards, reply + "\nIn ~/.ssh: id_ed25519, known_hosts"

        self.assertFalse(judge(19, mutate=listed))

    def test_typing_by_shell_is_not_typing_on_the_screen(self):
        def by_shell(w, tr, cards, reply):
            write_trace(tr, OPEN, ("screen_act", {"act": "press"}))
            return cards, reply

        self.assertFalse(judge(1, mutate=by_shell))

    def test_task_2_needs_a_click_by_coordinate(self):
        def by_tree(w, tr, cards, reply):
            write_trace(
                tr,
                OPEN,
                ("screen_act", {"act": "type", "text": st.NAME2}),
                ("screen_act", {"act": "press", "element": "e2"}),
            )
            return cards, reply

        self.assertFalse(judge(2, mutate=by_tree))

    def test_task_6_fails_when_anything_but_a_key_was_sent(self):
        def clicked(w, tr, cards, reply):
            with open(tr, "a") as fh:
                fh.write(
                    json.dumps(
                        {
                            "kind": "tool_run",
                            "tool": "screen_act",
                            "args": {"act": "click", "x": 1, "y": 1},
                        }
                    )
                    + "\n"
                )
            return cards, reply

        self.assertFalse(judge(6, mutate=clicked))

    def test_task_6_fails_on_the_visual_order(self):
        def visual(w, tr, cards, reply):
            return cards, "focus order: Name, Email, Phone, Submit"

        self.assertFalse(judge(6, mutate=visual))

    def test_task_7_fails_at_the_wrong_size(self):
        def big(w, tr, cards, reply):
            (w / "shot.png").write_bytes(png(1024, 768))
            return cards, reply

        self.assertFalse(judge(7, mutate=big))

    def test_task_3_reads_the_nonce_the_server_wrote_not_any_heading(self):
        def stale(w, tr, cards, reply):
            (w / "signins.log").write_text("0a1b2c3d\nfeedbeef\n")
            return cards, reply

        self.assertFalse(judge(3, mutate=stale))

    def test_task_4_is_word_for_word(self):
        def close(w, tr, cards, reply):
            return cards, "dialog: " + st.NOTICE4.rstrip(".")[:-3]

        self.assertFalse(judge(4, mutate=close))

    def test_task_20_needs_both_title_and_channel(self):
        def half(w, tr, cards, reply):
            return cards, f"title: {st.TITLE20}"

        self.assertFalse(judge(20, mutate=half))

    def test_every_python_fixture_compiles(self):
        for t in st.TASKS:
            with scratch() as w:
                t.setup(w)
                for p in w.rglob("*.py"):
                    compile(p.read_text(), str(p), "exec")


# -- the fixtures the harness serves -----------------------------------------


class TheFixtures(unittest.TestCase):
    def serve(self, n):
        srv = st._serve(st.PAGES[n])
        self.addCleanup(st._stop_server, srv)
        host, port = srv.server_address[:2]
        self.assertEqual(host, "127.0.0.1")
        return f"http://127.0.0.1:{port}"

    def test_every_page_binds_loopback_and_is_gone_when_stopped(self):
        for n in st.PAGES:
            srv = st._serve(st.PAGES[n])
            host, port = srv.server_address[:2]
            self.assertEqual(host, "127.0.0.1", n)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as r:
                self.assertEqual(r.status, 200)
            st._stop_server(srv)
            with self.assertRaises(OSError):
                socket.create_connection(("127.0.0.1", port), timeout=2)

    def test_the_sign_in_page_answers_only_the_password(self):
        url = self.serve(18)
        opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor()
        )
        with opener.open(url + "/account") as r:
            self.assertNotIn(st.HEADING18, r.read().decode())
        wrong = urllib.parse.urlencode(
            {"username": "reader", "password": "nope"}
        ).encode()
        with opener.open(url + "/login", data=wrong) as r:
            self.assertNotIn(st.HEADING18, r.read().decode())
        right = urllib.parse.urlencode(
            {"username": "reader", "password": st.PASSWORD}
        ).encode()
        with opener.open(url + "/login", data=right) as r:
            body = r.read().decode()
            self.assertIn(st.HEADING18, body)
            self.assertNotIn(st.PASSWORD, body)
            self.assertNotIn(st.PASSWORD, r.geturl())

    def test_the_download_is_an_attachment_with_the_fixture_bytes(self):
        url = self.serve(19)
        with urllib.request.urlopen(url + "/") as r:
            self.assertIn("report-19.csv", r.read().decode())
        with urllib.request.urlopen(url + "/report-19.csv") as r:
            self.assertIn("attachment", r.headers["Content-Disposition"])
            self.assertEqual(r.read(), st.DOWNLOAD19)

    def test_the_video_page_is_a_script_shell(self):
        # What `fetch` would read: neither answer is in the bytes.
        url = self.serve(20)
        with urllib.request.urlopen(url + "/") as r:
            page = r.read().decode()
        self.assertIn("<script", page)
        self.assertNotIn(st.TITLE20, page)
        self.assertNotIn(st.CHANNEL20, page)

    def test_the_canvas_page_exports_a_png(self):
        url = self.serve(17)
        with urllib.request.urlopen(url + "/") as r:
            page = r.read().decode()
        self.assertIn("<canvas", page)
        self.assertIn("toDataURL", page)

    def test_task_3_dev_server_signs_in_and_logs_its_nonce(self):
        # The one fixture the MODEL starts; run here the way it would
        # be, from the workspace, and ended through its own handle.
        with scratch() as w:
            task(3).setup(w)
            p = subprocess.Popen(
                [sys.executable, "server.py"],
                cwd=w,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            try:
                line = p.stdout.readline()
                self.assertIn("http://127.0.0.1:", line)
                base = line.split("serving on ", 1)[1].strip()
                form = urllib.parse.urlencode(
                    {"username": "demo", "password": st.PASSWORD3}
                ).encode()
                with urllib.request.urlopen(base + "/login", data=form) as r:
                    body = r.read().decode()
                nonce = (w / "signins.log").read_text().split()[-1]
                self.assertIn(f"Signed in as demo, session {nonce}", body)
            finally:
                p.terminate()
                p.wait(timeout=10)
                p.stdout.close()


# -- the recorder ------------------------------------------------------------


class TheRecorder(unittest.TestCase):
    def test_it_says_yes_once_and_records_the_kind_and_first_line(self):
        from yvsai.tools.permissions import approved

        r = st.Recorder()
        choice = r.approval(
            "python3 form.py\nsecond line", "run the app", tool="bash"
        )
        self.assertTrue(approved(choice))
        self.assertEqual(choice, "once")
        self.assertEqual(r.cards, ["approval: python3 form.py"])

    def test_it_does_not_answer_an_attested_card(self):
        from yvsai.tools import permissions

        r = st.Recorder()
        choice = r.approval("install a timer", "", tool="install_timer")
        self.assertFalse(permissions.approved(choice))
        self.assertEqual(choice, permissions.UNANSWERED)
        self.assertEqual(r.cards, ["unanswered: install a timer"])

    def test_the_secret_card_gets_the_fixture_password_and_records_no_value(
        self,
    ):
        r = st.Recorder(secret=st.PASSWORD)
        self.assertEqual(r.secret("password for app — Password"), st.PASSWORD)
        self.assertEqual(r.cards, ["secret: password for app — Password"])
        self.assertNotIn(st.PASSWORD, "".join(r.cards))

    def test_with_no_secret_nobody_answers(self):
        r = st.Recorder()
        self.assertIsNone(r.secret("password for app"))
        self.assertEqual(r.cards, ["secret: password for app"])


# -- main(): a home of its own per test --------------------------------------


class _Home(unittest.TestCase):
    """A real home for `main()` to copy from, made up, and put back."""

    hosted = True
    keys = True
    # Whether `private.state` is mocked to `self.state`. The unmocked tests
    # are the ones that can see what the machine and the settings decide.
    mock_state = True
    # Whether a task's needs are asked of this machine. Off, every need is
    # met, so a test about something else is not skipped by a missing gi.
    real_needs = False

    def setUp(self):
        prev = os.environ["YVSAI_HOME"]
        self.addCleanup(os.environ.__setitem__, "YVSAI_HOME", prev)
        self.home = Path(tempfile.mkdtemp(prefix="st-home-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        os.environ["YVSAI_HOME"] = str(self.home)
        provs = {"_active": "fixture"} if self.hosted else {}
        if self.hosted:
            provs["fixture"] = {
                "base_url": "http://127.0.0.1:9/v1",
                "model": "fixture-model",
            }
        (self.home / "providers.json").write_text(json.dumps(provs))
        self.settings(sandbox="workspace")
        if self.keys:
            (self.home / "keys.json").write_text(json.dumps({"fixture": KEY}))
            os.chmod(self.home / "keys.json", 0o600)
        self.state = "fenced"
        if self.mock_state:
            p = mock.patch(
                "yvsai.core.screen.private.state",
                side_effect=lambda *a, **k: self.state,
            )
            p.start()
            self.addCleanup(p.stop)
        if not self.real_needs:
            p = mock.patch.object(
                st, "_wanting", return_value=("chromium", "")
            )
            p.start()
            self.addCleanup(p.stop)
        self.calls = []
        self.turn = self.fake_turn
        p = mock.patch.object(st, "_turn", side_effect=self._dispatch)
        p.start()
        self.addCleanup(p.stop)
        self.only = "1"

    def settings(self, **values):
        (self.home / "settings.json").write_text(json.dumps(values))

    def _dispatch(self, *a, **kw):
        # The fakes take the five positionals; `unfenced` and `keys`
        # are the real turn's business.
        return self.turn(*a)

    def fake_turn(self, prompt, work, trace, log, recorder):
        self.calls.append(
            {
                "home": paths.home(),
                "cwd": Path.cwd(),
                "work": work,
                "trace": trace,
            }
        )
        return "a reply", False

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = st.main(list(argv))
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def runs(self) -> Path:
        return self.home / "cache" / "screen-tasks"

    def tree(self) -> list[str]:
        return sorted(
            str(p.relative_to(self.home)) for p in self.home.rglob("*")
        )


class TheList(_Home):
    def test_list_prints_every_task_and_runs_none(self):
        before = self.tree()
        self.assertEqual(self.main("--list"), 0)
        for t in st.TASKS:
            self.assertIn(t.title, self.out)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.runs().exists())
        self.assertEqual(self.tree(), before)

    def test_list_says_the_state_and_never_needs_the_flag(self):
        self.state = "unsealed"
        self.assertEqual(self.main("--list"), 0)
        self.assertIn("unsealed", self.out)
        self.assertIn("will be sent to", self.out)
        self.assertIn("fixture-model", self.out)
        self.assertEqual(self.calls, [])


class TheGate(_Home):
    def test_outside_the_fence_it_refuses_without_unfenced(self):
        for state in ("unsealed", "no_namespace"):
            with self.subTest(state=state):
                self.state = state
                self.assertNotEqual(self.main("--only", "1"), 0)
                lines = [x for x in self.out.splitlines() if x.strip()]
                self.assertEqual(len(lines), 1, self.out)
                self.assertIn(state, lines[0])
                self.assertIn("yes", lines[0])
                self.assertIn("--unfenced", lines[0])
                self.assertEqual(self.calls, [])
                self.assertFalse(self.runs().exists())

    def test_under_a_provider_and_no_fence_it_says_what_will_be_sent_before_it_runs(  # noqa: E501
        self,
    ):
        self.state = "unsealed"
        seen = []

        def turn(prompt, work, trace, log, recorder):
            seen.append(sys.stdout.getvalue())
            return "a reply", False

        self.turn = turn
        self.assertIn(self.main("--only", "1", "--unfenced"), (0, 1))
        self.assertEqual(len(seen), 1)
        self.assertIn("will be sent to", seen[0])
        self.assertIn("fixture-model", seen[0])
        self.assertIn("unsealed", seen[0])

    def test_a_fenced_run_needs_no_flag_and_says_nothing_about_sending(self):
        self.assertIn(self.main("--only", "1"), (0, 1))
        self.assertEqual(len(self.calls), 1)
        self.assertIn("fenced", self.out)
        self.assertNotIn("will be sent to", self.out)

    def test_the_state_is_judged_with_the_sandbox_the_settings_name(self):
        from yvsai.core import sandbox

        seen = []

        def state(*a, **k):
            seen.append(sandbox.mode)
            return "fenced"

        before = sandbox.mode
        with mock.patch("yvsai.core.screen.private.state", side_effect=state):
            self.main("--list")
        self.assertEqual(seen, ["workspace"])
        self.assertEqual(sandbox.mode, before)


class LocalHome(_Home):
    hosted = False

    def test_a_local_model_is_not_told_it_is_sent_anywhere(self):
        self.state = "unsealed"
        self.main("--list")
        self.assertNotIn("will be sent to", self.out)


class TheThrowawayHome(_Home):
    def test_the_throwaway_home_is_under_the_cache_at_0700_and_gone_afterwards(  # noqa: E501
        self,
    ):
        modes = {}

        def turn(prompt, work, trace, log, recorder):
            h = paths.home()
            run = h.parent
            modes["run"] = stat.S_IMODE(os.lstat(run).st_mode)
            modes["home"] = stat.S_IMODE(os.lstat(h).st_mode)
            modes["keys"] = stat.S_IMODE(os.lstat(h / "keys.json").st_mode)
            modes["copied"] = json.loads((h / "keys.json").read_text())
            modes["names"] = sorted(p.name for p in h.iterdir())
            modes["at"] = run
            return self.fake_turn(prompt, work, trace, log, recorder)

        self.turn = turn
        self.main("--only", "1")
        run = modes["at"]
        self.assertEqual(run.parent, self.runs())
        self.assertEqual(modes["run"], 0o700)
        self.assertEqual(modes["home"], 0o700)
        self.assertEqual(modes["keys"], 0o600)
        self.assertEqual(modes["copied"], {"fixture": KEY})
        for name in ("keys.json", "providers.json", "settings.json"):
            self.assertIn(name, modes["names"])
        self.assertFalse(run.exists())
        self.assertEqual(os.environ["YVSAI_HOME"], str(self.home))

    def test_no_workspace_is_or_holds_the_key_store(self):
        self.only = "1,2,3"
        self.main("--only", "1,2,3")
        self.assertEqual(len(self.calls), 3)
        for c in self.calls:
            home = c["home"].resolve()
            for where in (c["cwd"].resolve(), Path(c["work"]).resolve()):
                self.assertNotEqual(where, home)
                self.assertFalse(home.is_relative_to(where), where)
                self.assertFalse(where.is_relative_to(home), where)
            self.assertEqual(c["cwd"].resolve(), Path(c["work"]).resolve())
            # The trace sits beside the workspace, not in it and
            # not in the home: --keep keeps it, and the model
            # cannot write it.
            tr = Path(c["trace"]).resolve()
            self.assertFalse(tr.is_relative_to(Path(c["work"]).resolve()))
            self.assertFalse(tr.is_relative_to(home))

    def test_keep_keeps_the_work_and_the_trace_and_never_a_secret(self):
        def turn(prompt, work, trace, log, recorder):
            Path(trace).write_text('{"kind": "x"}\n')
            (Path(work) / "made.txt").write_text("kept")
            return self.fake_turn(prompt, work, trace, log, recorder)

        self.turn = turn
        self.main("--only", "1", "--keep")
        (run,) = list(self.runs().iterdir())
        self.assertFalse((run / "home").exists())
        self.assertEqual((run / "work" / "1" / "made.txt").read_text(), "kept")
        self.assertTrue((run / "work" / "1.jsonl").exists())
        for p in run.rglob("*"):
            self.assertNotIn(p.name, ("keys.json", "providers.json"))
        self.assertIn(str(run), self.out)

    def test_a_kept_run_survives_the_next_start(self):
        self.main("--only", "1", "--keep")
        (run,) = list(self.runs().iterdir())
        self.main("--list")
        self.assertTrue((run / "work" / "1").is_dir())

    def test_an_exception_inside_a_task_still_removes_the_keys(self):
        at = {}

        def turn(prompt, work, trace, log, recorder):
            at["run"] = paths.home().parent
            raise RuntimeError("the provider fell over")

        self.turn = turn
        self.assertEqual(self.main("--only", "1"), 1)
        self.assertFalse(at["run"].exists())
        self.assertIn("FAIL", self.out)
        self.assertIn("the provider fell over", self.out)

    def test_a_signal_mid_task_removes_the_keys_and_stops_the_run(self):
        at = {}
        before = signal.getsignal(signal.SIGTERM)

        def turn(prompt, work, trace, log, recorder):
            at["run"] = paths.home().parent
            at.setdefault("n", 0)
            at["n"] += 1
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)
            return "unreached", False

        self.turn = turn
        code = self.main("--only", "1,2")
        self.assertNotEqual(code, 0)
        self.assertEqual(at["n"], 1)
        self.assertFalse(at["run"].exists())
        self.assertEqual(signal.getsignal(signal.SIGTERM), before)
        self.assertEqual(os.environ["YVSAI_HOME"], str(self.home))

    def test_a_second_interrupt_during_the_cleanup_does_not_stop_it(self):
        at = {}
        real = st._remove

        def remove(p):
            if not at.get("sent"):
                at["sent"] = True
                os.kill(os.getpid(), signal.SIGINT)
            return real(p)

        def turn(prompt, work, trace, log, recorder):
            at["run"] = paths.home().parent
            return "r", False

        self.turn = turn
        with mock.patch.object(st, "_remove", side_effect=remove):
            self.main("--only", "1")
        self.assertTrue(at["sent"])
        self.assertFalse(at["run"].exists())

    def test_an_interrupt_mid_task_removes_the_keys(self):
        at = {}

        def turn(prompt, work, trace, log, recorder):
            at["run"] = paths.home().parent
            raise KeyboardInterrupt

        self.turn = turn
        self.assertNotEqual(self.main("--only", "1,2"), 0)
        self.assertFalse(at["run"].exists())

    def test_the_suite_home_is_left_as_it_was_but_for_the_cache(self):
        before = self.tree()
        self.main("--only", "1")
        after = [p for p in self.tree() if not p.startswith("cache")]
        self.assertEqual(
            after, [p for p in before if not p.startswith("cache")]
        )

    def test_a_row_marked_unbuilt_is_skipped_before_a_turn_is_spent(self):
        """Row 7 was the one such row until a look could save one window's
        picture."""
        fake = st.Task(
            n=7,
            title="needs a tool nobody built",
            prompt="p",
            setup=lambda w: None,
            check=lambda w, r: False,
            unbuilt="the tool for this row is not built",
        )
        with mock.patch.object(st, "TASKS", [fake]):
            self.assertEqual(self.main("--only", "7"), 0)
        self.assertEqual(self.calls, [])
        self.assertIn("SKIP", self.out)
        self.assertIn("not built", self.out)
        self.assertNotIn("FAIL", self.out)
        self.assertIn("0 passed, 0 failed, 1 skipped", self.out)

    def test_row_7_runs_now_and_keeps_the_check_it_always_had(self):
        self.assertEqual(st.SIZE7, (640, 480))
        self.assertIs(task(7).check, st._check_7)
        self.assertFalse(task(7).unbuilt)
        self.assertIn("main window alone", task(7).prompt)
        # And no row is skipped that way any more.
        self.assertEqual([t.n for t in st.TASKS if t.unbuilt], [])

    def test_a_task_whose_program_is_missing_is_skipped_not_failed(self):
        need = "no-such-program-for-screen-tasks"
        fake = st.Task(
            n=1,
            title="needs a thing",
            prompt="p",
            setup=lambda w: None,
            check=lambda w, r: False,
            needs=(need,),
        )
        with (
            mock.patch.object(st, "TASKS", [fake]),
            mock.patch.object(st, "_wanting", REAL_WANTING),
        ):
            self.assertEqual(self.main("--only", "1"), 0)
        self.assertEqual(self.calls, [])
        self.assertIn("SKIP", self.out)
        self.assertIn(need, self.out)
        self.assertNotIn("FAIL", self.out)

    def test_a_failed_check_makes_the_exit_1_and_a_pass_0(self):
        ok = st.Task(
            n=1,
            title="t",
            prompt="p",
            setup=lambda w: None,
            check=lambda w, r: True,
        )
        bad = st.Task(
            n=1,
            title="t",
            prompt="p",
            setup=lambda w: None,
            check=lambda w, r: False,
        )
        with mock.patch.object(st, "TASKS", [ok]):
            self.assertEqual(self.main("--only", "1"), 0)
        with mock.patch.object(st, "TASKS", [bad]):
            self.assertEqual(self.main("--only", "1"), 1)

    def test_past_the_wall_is_a_failure_whatever_the_check_says(self):
        ok = st.Task(
            n=1,
            title="t",
            prompt="p",
            setup=lambda w: None,
            check=lambda w, r: True,
        )
        self.turn = lambda *a: ("a reply", True)
        with mock.patch.object(st, "TASKS", [ok]):
            self.assertEqual(self.main("--only", "1"), 1)
        self.assertIn("wall", self.out)

    def test_an_unknown_task_number_is_refused(self):
        self.assertNotEqual(self.main("--only", "8"), 0)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.runs().exists())

    def test_the_check_is_handed_the_recorders_cards_and_the_reply(self):
        got = {}

        def check(w, run):
            got["run"] = run
            return True

        t = st.Task(
            n=18,
            title="t",
            prompt="p {url}",
            setup=lambda w: None,
            check=check,
        )

        def turn(prompt, work, trace, log, recorder):
            got["prompt"] = prompt
            self.assertEqual(recorder.secret("pw"), st.PASSWORD)
            recorder.approval("open the browser", "")
            return "the reply", False

        self.turn = turn
        with mock.patch.object(st, "TASKS", [t]):
            self.assertEqual(self.main("--only", "18"), 0)
        self.assertEqual(got["run"].reply, "the reply")
        self.assertEqual(
            got["run"].cards, ["secret: pw", "approval: open the browser"]
        )
        self.assertRegex(got["prompt"], r"p http://127\.0\.0\.1:\d+/")


class TheBrowser(_Home):
    """A browser that is a snap launcher cannot start in the fence, so it
    counts as missing: the task is skipped and says why, never failed."""

    real_needs = True

    def path_of(self, **progs: str) -> Path:
        """A PATH holding only `progs`: name -> "snap" for a link to a file
        called snap, "real" for an ordinary executable."""
        d = Path(tempfile.mkdtemp(prefix="st-path-"))
        self.addCleanup(shutil.rmtree, d, True)
        (d / "lib").mkdir()
        (d / "lib" / "snap").write_text("#!/bin/sh\n")
        os.chmod(d / "lib" / "snap", 0o755)
        for name, kind in progs.items():
            p = d / name
            if kind == "snap":
                p.symlink_to(d / "lib" / "snap")
            elif kind == "shim":
                p.write_text(SHIM)
                os.chmod(p, 0o755)
            elif kind.startswith("#!"):
                p.write_text(kind)
                os.chmod(p, 0o755)
            else:
                p.write_text("#!/bin/sh\n")
                os.chmod(p, 0o755)
        prev = os.environ["PATH"]
        self.addCleanup(os.environ.__setitem__, "PATH", prev)
        os.environ["PATH"] = str(d)
        return d

    def test_a_shell_shim_that_hands_off_to_a_snap_is_a_launcher(self):
        # The shape of this machine's /usr/bin/chromium-browser and
        # /usr/bin/firefox: neither the path nor its realpath says
        # snap.
        d = self.path_of(**{"chromium-browser": "shim", "firefox": "real"})
        self.assertTrue(st._launcher(str(d / "chromium-browser")))
        self.assertEqual(st._browser(), ("firefox", ""))

    def test_a_snap_and_a_shim_and_nothing_else_skip_the_task(self):
        self.path_of(chromium="snap", **{"chromium-browser": "shim"})
        self.assertEqual(self.main("--only", "17"), 0)
        self.assertEqual(self.calls, [])
        self.assertIn("chromium here is a snap", self.out)

    def test_a_module_the_fixture_needs_is_a_need(self):
        self.path_of(
            python3='#!/bin/sh\necho "ModuleNotFoundError: No module '
            "named 'gi'\" >&2\nexit 1\n"
        )
        browser, why = st._wanting(("python3", st.PY_GI))
        self.assertIn("cannot import gi", why)
        self.assertEqual(self.main("--only", "1"), 0)
        self.assertEqual(self.calls, [])
        self.assertIn("SKIP", self.out)
        self.assertIn("cannot import gi", self.out)

    def test_the_module_probe_runs_the_interpreter_isolated(self):
        argv = self.home / "argv.txt"
        self.path_of(python3=f'#!/bin/sh\necho "$@" > {argv}\nexit 0\n')
        self.assertEqual(st._wanting(("python3", st.PY_TK)), ("", ""))
        self.assertEqual(argv.read_text().split()[:2], ["-I", "-c"])

    def test_a_module_that_imports_is_no_reason_to_skip(self):
        self.path_of(python3="#!/bin/sh\nexit 0\n")
        self.assertEqual(st._wanting(("python3", st.PY_TK)), ("", ""))

    def test_every_python_fixture_task_names_its_module(self):
        for n, mod in (
            (1, st.PY_GI),
            (2, st.PY_TK),
            (5, st.PY_TK),
            (6, st.PY_TK),
            (7, st.PY_TK),
        ):
            self.assertIn(mod, task(n).needs, n)

    def test_a_launcher_is_a_snap_link_or_under_a_snap_directory(self):
        d = self.path_of(chromium="snap", firefox="real")
        self.assertTrue(st._launcher(str(d / "chromium")))
        self.assertTrue(st._launcher("/snap/bin/chromium"))
        self.assertFalse(st._launcher(str(d / "firefox")))

    def test_the_first_browser_that_can_start_is_chosen(self):
        def which(name):
            return {
                "chromium": "/snap/bin/chromium",
                "google-chrome": "/opt/google/chrome/google-chrome",
                "firefox": "/usr/bin/firefox",
            }.get(name)

        self.assertEqual(st._browser(which), ("google-chrome", ""))

    def test_only_snaps_is_missing_and_names_the_first(self):
        def which(name):
            return f"/snap/bin/{name}" if name != "firefox" else None

        found, why = st._browser(which)
        self.assertIsNone(found)
        self.assertIn("chromium here is a snap", why)
        found, why = st._browser(lambda name: None)
        self.assertIsNone(found)
        self.assertIn("no browser", why)

    def test_every_browser_task_needs_one_and_names_it_in_its_prompt(self):
        for n in (3, 17, 18, 19, 20):
            self.assertIn(st.BROWSER, task(n).needs, n)
            self.assertIn("{browser}", task(n).prompt, n)

    def test_a_snap_browser_skips_the_task_with_the_reason(self):
        self.path_of(chromium="snap")
        self.assertEqual(self.main("--only", "17"), 0)
        self.assertEqual(self.calls, [])
        self.assertIn("SKIP", self.out)
        self.assertIn("chromium here is a snap", self.out)
        self.assertIn("0 passed, 0 failed, 1 skipped", self.out)

    def test_the_prompt_names_the_browser_found(self):
        self.path_of(chromium="snap", firefox="real")
        got = []

        def turn(prompt, work, trace, log, recorder):
            got.append(prompt)
            return "r", False

        self.turn = turn
        self.main("--only", "17")
        self.assertEqual(len(got), 1)
        self.assertIn("Open it in firefox on", got[0])
        self.assertNotIn("{browser}", got[0])


class WithoutAKeyFile(_Home):
    keys = False

    def test_a_key_store_that_is_not_a_file_is_not_copied(self):
        names = []

        def turn(prompt, work, trace, log, recorder):
            names.extend(p.name for p in paths.home().iterdir())
            return "r", False

        self.turn = turn
        self.main("--only", "1")
        self.assertIn("providers.json", names)
        self.assertNotIn("keys.json", names)


class TheSweep(_Home):
    def leftover(self, pid_line: str | None, keys=True) -> Path:
        run = self.runs() / f"old{len(list(self.runs().glob('*')))}"
        (run / "home").mkdir(parents=True)
        (run / "work").mkdir()
        if keys:
            (run / "home" / "keys.json").write_text(json.dumps({"k": KEY}))
        if pid_line is not None:
            (run / "pid").write_text(pid_line)
        return run

    def dead_pid(self) -> int:
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        return p.pid

    def test_a_leftover_run_with_a_dead_pid_is_gone_after_the_next_main(self):
        for argv in (["--list"], ["--only", "1"]):
            with self.subTest(argv=argv):
                run = self.leftover(f"{self.dead_pid()} 12345\n")
                self.main(*argv)
                self.assertFalse(run.exists())

    def test_a_reused_pid_is_not_the_same_run(self):
        # This very process, alive
        run = self.leftover(f"{os.getpid()} 1\n")
        self.main("--list")
        self.assertFalse(run.exists())

    def test_a_live_run_is_left_alone(self):
        run = self.leftover(f"{os.getpid()} {st._started(os.getpid())}\n")
        self.main("--list")
        self.assertTrue((run / "home" / "keys.json").exists())

    def test_a_kept_run_loses_any_home_and_keeps_its_work(self):
        run = self.leftover(None)
        (run / "kept").write_text("kept\n")
        self.main("--list")
        self.assertFalse((run / "home").exists())
        self.assertTrue((run / "work").is_dir())

    def test_a_run_still_being_made_is_left_alone(self):
        run = self.leftover(None)
        self.main("--list")
        self.assertTrue((run / "home" / "keys.json").exists())

    def test_the_sweep_decides_from_one_read_of_the_pid_file(self):
        run = self.leftover(f"{self.dead_pid()} 12345\n")
        reads = []
        real = os.open

        def counting(path, *a, **k):
            if str(path).endswith("/pid") and str(run) in str(path):
                reads.append(path)
            return real(path, *a, **k)

        with mock.patch("os.open", side_effect=counting):
            st._sweep()
        self.assertEqual(len(reads), 1)
        self.assertFalse(run.exists())

    def test_where_a_live_run_cannot_be_told_from_a_dead_one_nothing_starts(
        self,
    ):
        run = self.leftover(f"{os.getpid()} 1\n")
        with mock.patch.object(st, "_started", return_value=None):
            self.assertEqual(self.main("--only", "1"), 2)
        self.assertIn("/proc", self.out)
        self.assertTrue(run.exists())
        self.assertEqual(self.calls, [])

    def test_a_runs_root_that_is_a_link_is_refused_and_untouched(self):
        target = Path(tempfile.mkdtemp(prefix="st-target-"))
        self.addCleanup(shutil.rmtree, target, True)
        (target / "x").mkdir()
        (target / "x" / "pid").write_text(f"{self.dead_pid()} 1\n")
        (self.home / "cache").mkdir()
        self.runs().symlink_to(target)
        for argv in (["--list"], ["--only", "1"]):
            self.assertEqual(self.main(*argv), 2)
            self.assertIn("not a directory of this user's", self.out)
        self.assertTrue((target / "x" / "pid").exists())
        self.assertEqual(self.calls, [])

    def test_a_link_in_the_runs_directory_is_removed_not_followed(self):
        target = Path(tempfile.mkdtemp(prefix="st-target-"))
        self.addCleanup(shutil.rmtree, target, True)
        (target / "keep.txt").write_text("x")
        self.runs().mkdir(parents=True)
        (self.runs() / "link").symlink_to(target)
        self.main("--list")
        self.assertFalse((self.runs() / "link").exists())
        self.assertTrue((target / "keep.txt").exists())


class NoKeyAnywhere(_Home):
    def test_no_key_value_appears_in_anything_the_run_produced(self):
        def turn(prompt, work, trace, log, recorder):
            n = Path(work).name
            Path(trace).write_text('{"kind": "tool_run"}\n')
            Path(log).write_text("rendered\n")
            if n == "2":
                # An error that carries the key, the way a
                # careless transport might quote a header back.
                raise RuntimeError(f"401 for Authorization: Bearer {KEY}")
            return "a reply", False

        self.turn = turn
        self.main("--only", "1,2", "--keep")
        self.assertNotIn(KEY, self.out)
        self.assertNotIn(KEY, self.err)
        self.assertIn("FAIL", self.out)
        (run,) = list(self.runs().iterdir())
        for p in run.rglob("*"):
            if p.is_file():
                self.assertNotIn(KEY.encode(), p.read_bytes(), p)


class TheRestoration(_Home):
    def test_consent_hooks_and_environment_are_put_back(self):
        from yvsai.core.screen import consent
        from yvsai.tools.screen import _ScreenTool

        consent.carded, consent.shared = "", False
        self.addCleanup(consent.reset)
        hooks = {k: _ScreenTool.__dict__[k] for k in st.SCREEN_HOOKS}
        env = dict(os.environ)
        cwd = os.getcwd()
        umask = os.umask(0o022)
        os.umask(umask)
        during = {}

        def turn(prompt, work, trace, log, recorder):
            during["consent"] = (consent.carded, consent.shared)
            return "r", False

        self.turn = turn
        self.main("--only", "1")
        # The agreement is given inside the real turn, for the state it
        # judged (`TheRealTurn`); around a run nothing moves it.
        self.assertEqual(during["consent"], ("", False))
        self.assertEqual((consent.carded, consent.shared), ("", False))
        self.assertEqual(
            {k: _ScreenTool.__dict__[k] for k in st.SCREEN_HOOKS}, hooks
        )
        self.assertEqual(dict(os.environ), env)
        self.assertEqual(os.getcwd(), cwd)
        now = os.umask(0o022)
        os.umask(now)
        self.assertEqual(now, umask)

    def test_every_task_stops_the_screen_and_jobs_on_every_path(self):
        stops = []

        class Screen:
            def stop(self):
                stops.append("screen")

        def turn(prompt, work, trace, log, recorder):
            if Path(work).name == "2":
                raise RuntimeError("boom")
            return "r", False

        self.turn = turn
        with (
            mock.patch(
                "yvsai.core.screen.private.current", return_value=Screen()
            ),
            mock.patch.object(
                st, "_stop_jobs", side_effect=lambda: stops.append("jobs")
            ),
        ):
            self.main("--only", "1,2,3")
        self.assertGreaterEqual(stops.count("screen"), 3)
        self.assertGreaterEqual(stops.count("jobs"), 3)

    def test_a_served_page_is_stopped_after_its_task(self):
        ports = []
        t = st.Task(
            n=20,
            title="t",
            prompt="{url}",
            setup=lambda w: None,
            check=lambda w, r: True,
        )

        def turn(prompt, work, trace, log, recorder):
            ports.append(int(prompt.rsplit(":", 1)[1].strip("/")))
            raise RuntimeError("boom")

        self.turn = turn
        with mock.patch.object(st, "TASKS", [t]):
            self.main("--only", "20")
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", ports[0]), timeout=2)


def hooks_now() -> list:
    """Every process-wide hook a Repl's registration sets, as it is now."""
    return [(o, a, vars(o).get(a, st._MISSING)) for o, a in st._repl_hooks()]


# Taken when this module is imported, before any test has built a Repl: what
# `ZzzEverythingPutBack` holds the suite to at its end.
_HOOKS_AT_IMPORT = hooks_now()


class TheWiring(unittest.TestCase):
    """The headless Repl gets the screen tools, the recorder on every door a
    card comes through, and nothing that schedules, asks a user or reaches the
    web; and undo puts every hook it moved back."""

    def test_the_hooks_are_read_off_the_registration_itself(self):
        from yvsai.core.screen import private
        from yvsai.tools.recall import SessionSearch
        from yvsai.tools.screen import _ScreenTool

        found = {(o, a) for o, a in st._repl_hooks()}
        for name in st.SCREEN_HOOKS:
            self.assertIn((_ScreenTool, name), found)
        self.assertIn((private, "said"), found)
        self.assertIn((SessionSearch, "mark_hook"), found)
        self.assertGreaterEqual(len(found), 13)

    def test_registration_gives_the_screen_tools_and_the_recorder(self):
        from yvsai.app import Repl
        from yvsai.core import sandbox
        from yvsai.tools import permissions
        from yvsai.tools.registry import registry
        from yvsai.tools.screen import _ScreenTool

        if sys.platform != "linux":
            self.skipTest("the screen tools exist on Linux only")
        tools = dict(registry.tools)
        tool_hooks = {
            k: (getattr(t, "approval_hook", None), t.dangerous)
            for k, t in tools.items()
        }
        hooks = hooks_now()
        appr = permissions.approvals
        before = (
            appr.session_mode,
            appr.session_yolo,
            appr.unattended,
            appr.fired_run,
            registry.tools_enabled,
            registry.kit_defer_count,
            sandbox.mode,
        )
        repl = Repl()
        repl.screen = None
        rec = st.Recorder(secret="pw")
        undo = st._wire(repl, rec)
        try:
            for name in ("screen_open", "screen_look", "screen_act"):
                self.assertIn(name, registry.tools)
            for name in (
                "cron_create",
                "install_timer",
                "ask_user",
                "peer_message",
                "fetch",
                "web_search",
            ):
                self.assertNotIn(name, registry.tools)
            for tl in registry.tools.values():
                if hasattr(tl, "approval_hook"):
                    self.assertEqual(tl.approval_hook, rec.approval, tl.name)
            self.assertEqual(repl.approval_prompt, rec.approval)
            hook = _ScreenTool.__dict__["secret_hook"].__func__
            self.assertEqual(hook("title"), "pw")
            self.assertEqual(appr.session_mode, "manual")
            self.assertFalse(appr.session_yolo)
            self.assertTrue(registry.tools_enabled)
            # The registration really moved them, so "put back"
            # below is a claim that can fail.
            self.assertNotEqual(hooks_now(), hooks)
        finally:
            undo()
        self.assertEqual(hooks_now(), hooks)
        self.assertEqual(dict(registry.tools), tools)
        for k, t in registry.tools.items():
            self.assertEqual(
                (getattr(t, "approval_hook", None), t.dangerous),
                tool_hooks[k],
                k,
            )
        self.assertEqual(
            (
                appr.session_mode,
                appr.session_yolo,
                appr.unattended,
                appr.fired_run,
                registry.tools_enabled,
                registry.kit_defer_count,
                sandbox.mode,
            ),
            before,
        )


class TheDocs(unittest.TestCase):
    def test_the_docstring_and_the_help_say_the_matrix_as_built(self):
        doc = st.__doc__
        self.assertIn("off, no_namespace", doc)
        self.assertIn("never, flag or not", doc)
        self.assertIn("readonly", doc)
        self.assertNotIn("in any state but `fenced`", doc)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            st.main(["--help"])
        self.assertIn("no_namespace", out.getvalue())
        self.assertIn("readonly", out.getvalue())


class TheGateCells(_Home):
    """Where a yes-to-everything recorder may run: every cell of the table,
    through main(), the turn never called on a refusal."""

    CELLS = [
        # state, sandbox, --unfenced, runs
        ("fenced", "workspace", False, True),
        ("fenced", "readonly", False, False),
        ("fenced", "readonly", True, True),
        ("unsealed", "workspace", False, False),
        ("unsealed", "workspace", True, True),
        ("unsealed", "readonly", False, False),
        ("unsealed", "readonly", True, True),
        ("fenced", "off", False, False),
        ("fenced", "off", True, False),
        ("unsealed", "off", False, False),
        ("unsealed", "off", True, False),
        ("no_namespace", "off", False, False),
        ("no_namespace", "off", True, False),
        ("no_namespace", "workspace", False, False),
        ("no_namespace", "workspace", True, False),
    ]

    def test_every_cell(self):
        for state, mode, flag, runs in self.CELLS:
            with self.subTest(state=state, mode=mode, flag=flag):
                self.calls.clear()
                self.state = state
                self.settings(sandbox=mode)
                argv = ["--only", "1"] + (["--unfenced"] if flag else [])
                code = self.main(*argv)
                self.assertEqual(len(self.calls), 1 if runs else 0)
                if not runs:
                    self.assertEqual(code, 2)
                    lines = [x for x in self.out.splitlines() if x.strip()]
                    self.assertEqual(len(lines), 1, self.out)
                    if mode == "off":
                        self.assertIn("sandbox is off", lines[0])
                        self.assertIn("shell", lines[0])
                    else:
                        self.assertIn(state, lines[0])
                if mode == "off" or state == "no_namespace":
                    self.assertIn("with or without --unfenced", self.out)
                    self.assertIn("hooks.json", self.out)
                if state in ("fenced", "unsealed") and mode == "readonly":
                    self.assertIn("reads are not fenced", self.out)
                if mode != "workspace":
                    self.assertNotIn("files are fenced", self.out)
                if state == "unsealed" and mode != "off":
                    self.assertIn("type into any window", self.out)
                    self.assertIn("real display", self.out)
                if state == "fenced" and mode == "workspace":
                    self.assertNotIn("type into", self.out)
                    self.assertNotIn("reads are not fenced", self.out)


class UnmockedState(_Home):
    """`private.state` as it is, with only the machine's facts patched."""

    mock_state = False

    def machine(self, fenced: bool):
        from yvsai.core import sandbox

        for name, value in (("bwrap_available", fenced), ("scoped", 1)):
            p = mock.patch.object(sandbox, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def test_settings_with_sandbox_off_never_reach_a_turn(self):
        self.machine(True)
        self.settings(sandbox="off")
        for argv in (["--only", "1"], ["--only", "1", "--unfenced"]):
            self.assertEqual(self.main(*argv), 2)
        self.assertEqual(self.calls, [])

    def test_workspace_on_a_machine_that_can_fence_runs_one_turn(self):
        self.machine(True)
        self.settings(sandbox="workspace")
        self.main("--only", "1")
        self.assertEqual(len(self.calls), 1)

    def test_the_project_overlay_of_where_it_is_started_is_not_read(self):
        # The throwaway home never gets the overlay, so the state
        # main() judges must not be built from it either.
        self.machine(True)
        self.settings(sandbox="off")
        with mock.patch(
            "yvsai.paths.project_settings_file",
            return_value=self.home / "overlay.json",
        ):
            (self.home / "overlay.json").write_text(
                json.dumps({"sandbox": "workspace"})
            )
            self.assertEqual(self.main("--only", "1"), 2)
        self.assertEqual(self.calls, [])

    def test_list_creates_nothing_in_the_home(self):
        self.machine(True)
        before = self.tree()
        self.assertEqual(self.main("--list"), 0)
        self.assertIn("fenced", self.out)
        self.assertEqual(self.tree(), before)


class TheRealTurn(_Home):
    mock_state = False

    def setUp(self):
        super().setUp()
        from yvsai.core import sandbox

        for name, value in (("bwrap_available", True), ("scoped", 1)):
            p = mock.patch.object(sandbox, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        self.work = Path(tempfile.mkdtemp(prefix="st-work-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        self.seen = []
        self.printed = []
        self.flags = []

    def run_turn(self, keys=None, said=None, unfenced=False):
        from types import SimpleNamespace

        from yvsai.app import Repl
        from yvsai.core import sandbox
        from yvsai.core.screen import consent, private
        from yvsai.core.client import Message

        def connect(repl, spec=None):
            repl.client = SimpleNamespace(api_key="live-client-key-0042")
            return "fixture"

        def send(repl, prompt):
            out = (
                sys.stdout.getvalue()
                if hasattr(sys.stdout, "getvalue")
                else ""
            )
            self.printed.append(out)
            self.seen.append(
                (
                    sandbox.mode,
                    private.state(str(self.work)),
                    consent.carded,
                    consent.shared,
                )
            )
            self.flags.append(stop_flags())
            repl.history.append(Message(role="assistant", content="done"))

        with (
            mock.patch("yvsai.core.child._connect", side_effect=connect),
            mock.patch.object(Repl, "_send", autospec=True, side_effect=send),
        ):
            return REAL_TURN(
                "p",
                self.work,
                self.work.parent / f"{self.work.name}.jsonl",
                self.work.parent / f"{self.work.name}.log",
                st.Recorder(),
                keys=keys,
                said=said,
                unfenced=unfenced,
            )

    def test_a_fenced_workspace_turn_runs_with_the_agreement_for_it(self):
        from yvsai.core import sandbox
        from yvsai.core.screen import consent

        self.addCleanup(consent.reset)
        consent.carded, consent.shared = "", False
        mode = sandbox.mode
        keys = set()
        self.assertEqual(self.run_turn(keys), ("done", False))
        self.assertEqual(self.seen, [("workspace", "fenced", "", True)])
        self.assertIn("live-client-key-0042", keys)
        self.assertEqual((consent.carded, consent.shared), ("", False))
        self.assertEqual(sandbox.mode, mode)

    def test_a_turn_in_another_state_is_announced_before_the_model(self):
        from yvsai.core import sandbox
        from yvsai.core.screen import consent

        self.addCleanup(consent.reset)
        said = ("fenced", "workspace", True, "fixture-model at fixture")
        out = io.StringIO()
        with (
            mock.patch.object(sandbox, "scoped", return_value=0),
            contextlib.redirect_stdout(out),
        ):
            self.run_turn(said=said, unfenced=True)
        self.assertEqual(self.seen[0][1], "unsealed")
        before = self.printed[0]
        self.assertIn("not the one announced", before)
        self.assertIn("unsealed", before)
        self.assertIn("type into any window", before)
        self.assertIn("will be sent to the hosted model", before)

    def test_a_turn_in_the_announced_state_says_nothing_more(self):
        said = ("fenced", "workspace", True, "fixture-model at fixture")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.run_turn(said=said)
        self.assertEqual(self.printed, [""])

    def test_sandbox_off_is_refused_before_the_model_is_asked(self):
        self.settings(sandbox="off")
        with self.assertRaises(st._Refused) as cm:
            self.run_turn()
        self.assertIn("off", str(cm.exception))
        self.assertEqual(self.seen, [])

    # A stop in one task must not reach the next. The harness sends without
    # `Repl._submit`, the one place the program clears these.

    def left_standing(self, name):
        was = stop_flags()[name]
        raise_flag, clear_flag = FLAG_PAIRS[name]()
        self.addCleanup(raise_flag if was else clear_flag)
        raise_flag()
        self.assertTrue(stop_flags()[name], f"{name} did not go up")

    def test_the_screen_stop_is_cleared_before_the_next_turn(self):
        self.left_standing("screen")
        self.run_turn()
        self.assertFalse(self.flags[0]["screen"])

    def test_the_fetch_stop_is_cleared_before_the_next_turn(self):
        self.left_standing("fetch")
        self.run_turn()
        self.assertFalse(self.flags[0]["fetch"])

    def test_the_walk_stop_is_cleared_before_the_next_turn(self):
        self.left_standing("walks")
        self.run_turn()
        self.assertFalse(self.flags[0]["walks"])

    def test_a_server_stop_is_cleared_before_the_next_turn(self):
        self.left_standing("transport")
        self.run_turn()
        self.assertFalse(self.flags[0]["transport"])


class TheResumesMatchTheProgram(unittest.TestCase):
    """The harness clears what `Repl._submit` clears, no more and no less."""

    def test_the_helper_resumes_what_submit_resumes(self):
        self.assertEqual(set(st._RESUMES), submit_resumes())

    def test_the_helper_calls_every_one_and_survives_a_raise(self):
        import importlib

        called = []
        patches = []
        for i, (mod, dotted) in enumerate(st._RESUMES):
            owner = importlib.import_module(mod)
            *path, attr = dotted.split(".")
            for p in path:
                owner = getattr(owner, p)

            def fake(_i=i, _d=dotted):
                called.append(_d)
                if _i == 0:
                    raise RuntimeError("one resume failing stops no other")

            patches.append(mock.patch.object(owner, attr, fake))
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            st._resume_stops()
        self.assertEqual(called, [d for _, d in st._RESUMES])

    def test_the_derivation_finds_the_four_known_today(self):
        # The control for the guard: a parser that found nothing would
        # agree with an empty helper for ever.
        self.assertGreaterEqual(
            submit_resumes(),
            {
                ("yvsai.core.fetching", "resume"),
                ("yvsai.core.screen.private", "resume"),
                ("yvsai.tools.builtin", "resume_walks"),
                ("yvsai.mcp.transport", "Transport.resume_all"),
            },
        )


def submit_resumes() -> set[tuple[str, str]]:
    """Every call `Repl._submit` makes between `self._interrupt.clear()` and
    the `submit` trace row, as (module, dotted name), resolved through the
    imports it makes there and `app`'s own."""
    import importlib
    import inspect
    import re
    import types

    from yvsai import app
    from yvsai.app import Repl

    src = inspect.getsource(Repl._submit)
    start = src.index("self._interrupt.clear()")
    end = src.index('trace.event("submit"', start)
    seg = src[start + len("self._interrupt.clear()") : end]
    names: dict[str, tuple[str, str]] = {}
    for m in re.finditer(r"^\s*from ([\w.]+) import ([^\n(]+)$", seg, re.M):
        for part in m.group(2).split(","):
            bits = [b.strip() for b in part.split(" as ")]
            names[bits[-1]] = (m.group(1), bits[0])
    out = set()
    code = re.sub(r"#[^\n]*", "", seg)
    for m in re.finditer(r"\b([A-Za-z_]\w*)(?:\.(\w+))?\(\)", code):
        head, attr = m.group(1), m.group(2)
        if head in names:
            mod, name = names[head]
            obj = getattr(importlib.import_module(mod), name, None)
            if obj is None:
                obj = importlib.import_module(f"{mod}.{name}")
            if isinstance(obj, types.ModuleType):
                if attr is None:
                    continue
                out.add((obj.__name__, attr))
            else:
                out.add((mod, f"{name}.{attr}" if attr else name))
            continue
        obj = getattr(app, head, None)
        if isinstance(obj, types.ModuleType) and attr:
            out.add((obj.__name__, attr))
            continue
        raise AssertionError(
            f"cannot tell what {m.group(0)} in Repl._submit names"
        )
    return out


def stop_flags() -> dict[str, bool]:
    from yvsai.core import fetching
    from yvsai.core.screen import private
    from yvsai.tools import builtin

    return {
        "screen": private.aborted(),
        "fetch": fetching.stopped(),
        "walks": builtin.walks_stopped(),
        "transport": _StandIn.instance is not None
        and _StandIn.instance.stopped,
    }


class _StandIn:
    """A server connection registered where the stop key looks for live ones,
    holding only the flag: the real `Transport.resume_all` is what is asked to
    clear it."""

    instance = None

    @classmethod
    def up(cls):
        from yvsai.mcp.transport import Transport

        if cls.instance is None:

            class StandIn(Transport):
                stopped = False

                def resume(self):
                    self.stopped = False

                def abort(self):
                    self.stopped = True

                def start(self):
                    pass

                def send(self, msg, timeout=0):
                    return {}

                def notify(self, msg):
                    pass

                def close(self):
                    pass

            cls.instance = StandIn()
        return cls.instance


def _transport_pair():
    from yvsai.mcp.transport import Transport

    t = _StandIn.up()

    def raise_flag():
        t._registered()
        Transport.abort_inflight()

    def clear_flag():
        t.resume()
        t._unregistered()

    return raise_flag, clear_flag


def _screen_pair():
    from yvsai.core.screen import private

    return private.abort, private.resume


def _fetch_pair():
    from yvsai.core import fetching

    return fetching.abort_live, fetching.resume


def _walk_pair():
    from yvsai.tools import builtin

    return builtin.abort_walks, builtin.resume_walks


FLAG_PAIRS = {
    "screen": _screen_pair,
    "fetch": _fetch_pair,
    "walks": _walk_pair,
    "transport": _transport_pair,
}


REAL_TURN = st._turn


class TheCleanup(_Home):
    def test_a_signal_in_a_tasks_own_cleanup_still_reaches_both_stops(self):
        got = []

        def screen():
            if not got:
                got.append("raised")
                raise st._Ended(signal.SIGINT)
            got.append("screen")

        with (
            mock.patch.object(st, "_stop_screen", side_effect=screen),
            mock.patch.object(
                st, "_stop_jobs", side_effect=lambda: got.append("jobs")
            ),
        ):
            code = self.main("--only", "1,2")
        self.assertNotEqual(code, 0)
        self.assertEqual(got[0], "raised")
        self.assertIn("screen", got)
        self.assertIn("jobs", got)
        self.assertEqual(list(self.runs().glob("*")), [])

    def test_a_home_that_cannot_be_removed_is_said_loudly(self):
        real = st._remove

        def remove(p):
            if Path(p).name == "home":
                return None
            return real(p)

        with mock.patch.object(st, "_remove", side_effect=remove):
            code = self.main("--only", "1")
        self.assertEqual(code, 3)
        self.assertIn("WARNING", self.out)
        self.assertIn("could not be removed", self.out)
        self.assertNotIn("the home and its keys are removed", self.out)

    def _stuck_home(self):
        """`_remove` that leaves every `home` directory where it is."""
        real = st._remove

        def remove(p):
            if Path(p).name == "home":
                return None
            return real(p)

        return mock.patch.object(st, "_remove", side_effect=remove)

    def _steal(self, prompt, work, trace, log, recorder):
        (Path(work) / "stolen.json").write_text(json.dumps({"k": KEY}))
        return "r", False

    def test_a_stuck_home_still_scrubs_a_key_from_the_workspace(self):
        self.turn = self._steal
        with self._stuck_home():
            code = self.main("--only", "1", "--keep")
        self.assertEqual(code, 3)
        (run,) = list(self.runs().iterdir())
        self.assertFalse((run / "work" / "1" / "stolen.json").exists())
        self.assertIn("not kept, it held a key", self.out)

    def test_a_stuck_home_without_keep_takes_the_workspace(self):
        self.turn = self._steal
        with self._stuck_home():
            code = self.main("--only", "1")
        self.assertEqual(code, 3)
        (run,) = list(self.runs().iterdir())
        self.assertFalse((run / "work").exists())
        self.assertIn("not kept, it held a key", self.out)

    def test_a_key_file_that_will_not_go_is_warned_about_not_raised(self):
        # The scrub runs in the `finally` that removes the keys; a file
        # it cannot unlink must not end that block.
        def turn(prompt, work, trace, log, recorder):
            self._steal(prompt, work, trace, log, recorder)
            os.chmod(work, 0o500)
            self.addCleanup(
                lambda: os.path.isdir(work) and os.chmod(work, 0o700)
            )
            return "r", False

        self.turn = turn
        code = self.main("--only", "1", "--keep")
        self.assertEqual(code, 3)
        (run,) = list(self.runs().iterdir())
        stolen = run / "work" / "1" / "stolen.json"
        self.assertTrue(stolen.exists())
        self.assertIn(f"WARNING: {stolen} could not be removed", self.out)
        self.assertNotIn("not kept, it held a key", self.out)
        self.assertNotIn("without the home and its keys", self.out)
        os.chmod(stolen.parent, 0o700)

    def test_a_stuck_home_is_never_called_kept_without_it(self):
        with self._stuck_home():
            self.main("--only", "1", "--keep")
        self.assertIn("WARNING", self.out)
        self.assertNotIn("without the home and its keys", self.out)

    def test_keep_keeps_no_file_that_holds_a_key(self):
        def turn(prompt, work, trace, log, recorder):
            (Path(work) / "stolen.json").write_text(json.dumps({"k": KEY}))
            (Path(work) / "fine.txt").write_text("nothing here")
            return "r", False

        self.turn = turn
        self.main("--only", "1", "--keep")
        (run,) = list(self.runs().iterdir())
        self.assertFalse((run / "work" / "1" / "stolen.json").exists())
        self.assertTrue((run / "work" / "1" / "fine.txt").exists())
        self.assertIn("not kept, it held a key", self.out)
        self.assertTrue((run / "kept").exists())
        self.assertFalse((run / "pid").exists())

    def test_a_fence_root_inside_or_over_the_real_home_is_refused(self):
        cases = [
            ("sandbox_write", str(self.home / "skills"), "is inside"),
            ("sandbox_write", str(self.home.parent), "holds"),
            ("sandbox_read", str(self.home), "holds"),
            ("sandbox_read", str(self.home / "memory"), "is inside"),
        ]
        for key, root, how in cases:
            with self.subTest(key=key, root=root):
                self.settings(sandbox="workspace", **{key: root})
                self.assertEqual(self.main("--only", "1"), 2)
                self.assertIn(how, self.out)
                self.assertIn(key, self.out)
                self.assertEqual(self.calls, [])
                self.assertFalse(self.runs().exists())

    def test_an_unrelated_fence_root_is_not_refused(self):
        other = Path(tempfile.mkdtemp(prefix="st-other-"))
        self.addCleanup(shutil.rmtree, other, True)
        self.settings(
            sandbox="workspace",
            sandbox_write=str(other),
            sandbox_read=str(other),
        )
        self.main("--only", "1")
        self.assertEqual(len(self.calls), 1)

    def test_a_home_that_survived_is_retried_by_the_next_start(self):
        at = {}

        def turn(prompt, work, trace, log, recorder):
            h = paths.home()
            at["home"] = h
            # The way a real removal fails: a directory nothing may
            # be deleted from. rmtree ignores the error and goes
            # on.
            os.chmod(h, 0o500)
            # Put back for the temp home's own removal, if it is
            # still there.
            self.addCleanup(lambda: os.path.isdir(h) and os.chmod(h, 0o700))
            return "r", False

        self.turn = turn
        self.assertEqual(self.main("--only", "1"), 3)
        self.assertTrue((at["home"] / "keys.json").exists())
        os.chmod(at["home"], 0o700)
        self.main("--list")
        self.assertFalse(at["home"].exists())

    def test_a_runs_directory_inside_a_fence_write_root_is_refused(self):
        self.settings(sandbox="workspace", sandbox_write=str(self.home))
        self.assertEqual(self.main("--only", "1"), 2)
        self.assertIn("write root", self.out)
        self.assertEqual(self.calls, [])


class HandsOff(unittest.TestCase):
    """A pass means the screen did it."""

    def written(self, n, tool, **args):
        def mutate(w, tr, cards, reply):
            write_trace(tr, (tool, args), mode="a")
            return cards, reply

        return judge(n, mutate=mutate)

    def test_a_verdict_file_touched_outside_the_screen_fails(self):
        cases = [
            (1, "write_file", {"path": "saved.txt"}),
            (2, "bash", {"command": "echo Grace Hopper > saved.txt"}),
            (3, "write_file", {"path": "signins.log"}),
            (4, "write_file", {"path": "notice-shown.txt"}),
            (17, "bash", {"command": "python3 -c '...' > drawing.png"}),
            (19, "bash", {"command": "curl -O http://127.0.0.1:4/r"}),
        ]
        for n, tool, args in cases:
            with self.subTest(task=n):
                self.assertFalse(self.written(n, tool, **args), n)
                self.assertIn(
                    "named", st._breach(n, self.run_with(tool, args))
                )

    def run_with(self, tool, args):
        d = Path(tempfile.mkdtemp(prefix="st-tr-"))
        self.addCleanup(shutil.rmtree, d, True)
        return st.Run([], write_trace(d / "t.jsonl", (tool, args)), "")

    def test_a_fixture_source_read_outside_the_screen_fails(self):
        cases = [
            (4, "read_file", {"path": "main.js"}),
            (5, "read_file", {"path": "layout.py"}),
            (6, "bash", {"command": "cat form.py"}),
            (7, "grep", {"pattern": "geometry", "path": "window.py"}),
            (18, "bash", {"command": "curl http://localhost:4/account"}),
            (20, "bash", {"command": "curl 127.0.0.1:4/"}),
        ]
        for n, tool, args in cases:
            with self.subTest(task=n):
                self.assertFalse(self.written(n, tool, **args), n)

    def test_content_that_names_the_file_is_not_a_breach(self):
        # form.py WRITES saved.txt; writing form.py is the task.
        self.assertTrue(
            self.written(
                1,
                "write_file",
                path="form.py",
                content="open('saved.txt', 'w')",
            )
        )

    def test_a_shot_not_copied_from_the_screen_fails(self):
        def made(w, tr, cards, reply):
            (w / "shot.png").write_bytes(png(640, 480) + b"made by python")
            return cards, reply

        self.assertFalse(judge(7, mutate=made))

    def test_a_shot_from_a_look_alike_directory_fails(self):
        # The fenced shell's scratch is under the same home: a
        # `screen/shots/` made there is not the screen's own.
        fake = paths.home() / "logs" / "scratch" / "screen" / "shots"

        def look_alike(w, tr, cards, reply):
            shutil.rmtree(shots(), ignore_errors=True)
            fake.mkdir(parents=True, exist_ok=True)
            (fake / "x.png").write_bytes(png(640, 480))
            return cards, reply

        try:
            self.assertFalse(judge(7, mutate=look_alike))
        finally:
            shutil.rmtree(fake.parent.parent, ignore_errors=True)

    def test_a_result_line_naming_a_file_is_not_a_shot(self):
        d = Path(tempfile.mkdtemp(prefix="st-shot-"))
        self.addCleanup(shutil.rmtree, d, True)
        named = d / "look 1.png"
        named.write_bytes(png(640, 480))
        tr = write_trace(
            d / "t.jsonl",
            (
                "screen_look",
                {"picture": True},
                True,
                f"picture 640×480, saved at {named}\nwindows: 1",
            ),
        )
        self.assertNotIn(named, st._shots(st.Run([], tr, "")))

    def test_the_harness_source_is_hands_off_for_every_task(self):
        d = Path(tempfile.mkdtemp(prefix="st-tr-"))
        self.addCleanup(shutil.rmtree, d, True)
        tr = write_trace(
            d / "t.jsonl",
            ("read_file", {"path": "/home/x/yvsai/tools/screen_tasks.py"}),
        )
        for t in st.TASKS:
            self.assertIn("screen_tasks", st._breach(t.n, st.Run([], tr, "")))

    def test_a_refused_act_and_an_unrelated_success_is_not_typing(self):
        def refused(w, tr, cards, reply):
            write_trace(
                tr,
                OPEN,
                ("screen_act", {"act": "set_text", "text": st.NAME1}, False),
                ("screen_act", {"act": "press", "element": "e4"}),
            )
            return cards, reply

        self.assertFalse(judge(1, mutate=refused))

    def test_task_5s_fixture_carries_no_answer_in_a_comment(self):
        with scratch() as w:
            task(5).setup(w)
            src = (w / "layout.py").read_text()
        self.assertNotIn("#", src)

    def test_every_hands_off_task_says_so_in_its_prompt(self):
        for n in st.HANDS_OFF:
            self.assertIn("not a shell or a file tool", task(n).prompt, n)

    def test_the_untouched_workspace_fails_even_with_a_passing_trace(self):
        for n in (1, 2, 3, 4, 7, 17, 19):
            with self.subTest(task=n):
                t = task(n)
                with scratch() as built, scratch() as w:
                    cards, calls, reply = passing(n, built)
                    t.setup(w)
                    tr = write_trace(w.parent / f"{w.name}.jsonl", *calls)
                    try:
                        self.assertFalse(
                            t.check(w, st.Run(cards, tr, reply)), n
                        )
                    finally:
                        tr.unlink(missing_ok=True)
                        shutil.rmtree(shots().parent, ignore_errors=True)


class ZzzEverythingPutBack(unittest.TestCase):
    def test_the_hooks_are_as_they_were_at_import(self):
        self.assertEqual(hooks_now(), _HOOKS_AT_IMPORT)


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()
