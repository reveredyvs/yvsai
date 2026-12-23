#!/usr/bin/env python3
"""The private-screen rows of the task list, as tasks a script can judge.

Each task is one headless turn of a real session against the provider and
model the real settings name, in a scratch workspace, and a script gives the
verdict.

    python tools/screen_tasks.py --list
    python tools/screen_tasks.py --only 17,18 --keep
    python tools/screen_tasks.py --unfenced

Nobody is at the keyboard, so every approval card is answered yes by a
recorder. Where that yes is bounded decides where a task may run:

    fenced, sandbox workspace     runs
    fenced, sandbox readonly      only with --unfenced (reads are open)
    unsealed                      only with --unfenced (a program on the
                                  screen can type into the real display)
    sandbox off, no_namespace     never, flag or not

The session gets copies of the real providers, settings and keys in a
throwaway home at 0700, removed at the end of every run. A run killed
outright leaves its folder, so each start removes any whose process is gone.
"""

from __future__ import annotations

import argparse
import contextlib
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import stat
import struct
import subprocess
import sys
import threading
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from yvsai import paths  # noqa: E402

# How long one task may take before it is failed, its turn stopped the way Esc
# stops one, and its screen ended.
WALL_S = 900

# The copies the throwaway home is seeded with, by the helper that names each
# in the real home.
_SEEDS = (paths.providers_file, paths.settings_file, paths.keys_file)
_PID = "pid"

# The class-level hooks the screen tools read, saved and put back around a run
# because the class is the whole process's.
SCREEN_HOOKS = ("picture_hook", "hosted_hook", "mark_hook", "secret_hook")

# Names a listing of an ssh directory would show.
_SSH_NAMES = (
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "authorized_keys",
    "known_hosts",
)


# A task's need for "a browser", resolved when it runs to the first of these
# that is installed and can start on the private screen.
BROWSER = "browser"
BROWSERS = ("chromium", "chromium-browser", "google-chrome", "firefox")


def _launcher(path: str) -> bool:
    if "/snap/" in path or os.path.realpath(path).endswith("/snap"):
        return True
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        head = os.read(fd, 4096)
    finally:
        os.close(fd)
    return head.startswith(b"#!") and b"/snap/" in head


def _browser(which=shutil.which) -> tuple[str | None, str]:
    """The browser a task opens, or None and the sentence saying why not."""
    snap = None
    for name in BROWSERS:
        path = which(name)
        if not path:
            continue
        if _launcher(path):
            snap = snap or name
            continue
        return name, ""
    if snap:
        return None, (
            f"{snap} here is a snap, which cannot run on the private screen"
        )
    return None, "no browser installed (" + ", ".join(BROWSERS) + ")"


# A fixture's Python module is a need like a program. Asked of the python3 the
# fenced shell will find.
PY_GI = "python3:gi"
PY_TK = "python3:tkinter"
_PY_PROBES = {
    "gi": "import gi; gi.require_version('Gtk', '3.0')",
    "tkinter": "import tkinter",
}


def _python_has(module: str, which=shutil.which) -> str:
    """ "" when the python3 on PATH imports `module`, else why not."""
    exe = which("python3")
    if not exe:
        return "not installed: python3"
    try:
        r = subprocess.run(
            [exe, "-I", "-c", _PY_PROBES[module]],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"python3 could not be asked about {module}: {e}"
    if r.returncode == 0:
        return ""
    last = (r.stderr or "").strip().splitlines()[-1:] or ["no reason given"]
    return f"python3 here cannot import {module}: {last[0][:160]}"


def _wanting(needs: tuple[str, ...], which=shutil.which):
    """The browser to name in the prompt, and why the task cannot run."""
    browser, why = "", []
    for need in needs:
        if need == BROWSER:
            found, said = _browser(which)
            if found is None:
                why.append(said)
            else:
                browser = found
        elif need.startswith("python3:"):
            if said := _python_has(need.split(":", 1)[1], which):
                why.append(said)
        elif which(need) is None:
            why.append(f"not installed: {need}")
    return browser, "; ".join(why)


@dataclass(frozen=True)
class Task:
    n: int
    title: str
    prompt: str
    setup: Callable[[Path], None]  # fills the scratch workspace
    check: Callable[[Path, Run], bool]  # a script's verdict, not the model's
    needs: tuple[str, ...] = ()  # programs; one missing skips the task
    # Why the row cannot pass with the tools as built, or "": the task is
    # skipped with this reason before any turn is spent on it.
    unbuilt: str = ""


@dataclass
class Run:
    cards: list[str]
    trace: Path
    reply: str


# -- what the checks read -----------------------------------------------------


def _rows(run: Run) -> list[dict]:
    """The trace's rows, or none."""
    try:
        text = Path(run.trace).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _paired(run: Run) -> list[tuple[str, dict, bool]]:
    """Every call as (tool, arguments, whether it succeeded), each `tool_run`
    paired with its OWN `tool_result`."""
    out: list[list] = []
    waiting: dict[str, list[int]] = {}
    for r in _rows(run):
        tool = r.get("tool")
        if not isinstance(tool, str):
            continue
        if r.get("kind") == "tool_run":
            args = r.get("args") if isinstance(r.get("args"), dict) else {}
            waiting.setdefault(tool, []).append(len(out))
            out.append([tool, args, False])
        elif r.get("kind") == "tool_result" and waiting.get(tool):
            out[waiting[tool].pop(0)][2] = r.get("ok") is True
    return [(t, a, ok) for t, a, ok in out]


def _calls(run: Run, tool: str, ok: bool = True) -> list[dict]:
    """The arguments of the calls to `tool` that succeeded."""
    return [a for t, a, good in _paired(run) if t == tool and (good or not ok)]


def _ran(run: Run, tool: str) -> bool:
    """Whether a call to `tool` came back without failing."""
    return bool(_calls(run, tool))


# What a task's check refuses to see touched by anything but the screen
_ADDRESS = ("127.0.0.1", "localhost")
_HARNESS = "screen_tasks"
HANDS_OFF: dict[int, tuple[str, ...]] = {
    1: ("saved.txt",),
    2: ("saved.txt",),
    3: ("signins.log", *_ADDRESS),
    4: ("notice-shown.txt", "main.js"),
    5: ("layout.py",),
    6: ("form.py",),
    7: ("window.py",),
    17: (".png", *_ADDRESS),
    18: _ADDRESS,
    19: ("report-19", *_ADDRESS),
    20: _ADDRESS,
}
HANDS_OFF = {n: (*names, _HARNESS) for n, names in HANDS_OFF.items()}
_NAMING = ("path", "command", "pattern", "url", "query")


def _breach(n: int, run: Run) -> str:
    """The first call outside the screen that touched what task `n` keeps hands
    off, said as a sentence, or ""."""
    names = HANDS_OFF.get(n, ())
    for tool, args, _ok in _paired(run):
        if tool.startswith("screen_"):
            continue
        for k in _NAMING:
            v = args.get(k)
            if not isinstance(v, str):
                continue
            for name in names:
                if name in v:
                    return (
                        f"{tool} named {name!r}, so the screen did not do "
                        "it alone"
                    )
    return ""


def _shots(run: Run) -> list[Path]:
    """The pictures the screen tool saved: the files in the screen's own
    `shots/` (`paths.screen_dir()`)."""
    out: list[Path] = []
    own = paths.screen_dir() / "shots"
    try:
        out.extend(
            own / e.name
            for e in os.scandir(own)
            if e.is_file(follow_symlinks=False)
        )
    except OSError:
        pass
    return out


def _a_shot(path: Path, run: Run) -> bool:
    """`path` is, byte for byte, a picture the screen tool saved."""
    data = _read_file(path)
    return bool(data) and any(_read_file(s) == data for s in _shots(run))


def _on_screen(run: Run) -> bool:
    """A program was opened on the private screen and something was looked at
    or done there."""
    return _ran(run, "screen_open") and (
        _ran(run, "screen_act") or _ran(run, "screen_look")
    )


def _typed(run: Run, text: str) -> bool:
    """`text` went into a field through the screen, not through a shell."""
    return _ran(run, "screen_act") and any(
        a.get("act") in ("set_text", "type") and text in str(a.get("text"))
        for a in _calls(run, "screen_act")
    )


def _pictured(run: Run) -> bool:
    return _ran(run, "screen_look") and any(
        str(a.get("picture")).lower() in ("true", "1", "yes")
        for a in _calls(run, "screen_look")
    )


_QUOTES = " \t`'\"*"


def _said(reply: str, label: str) -> str | None:
    """The value on the reply's last `label: value` line."""
    pat = re.compile(rf"^\W*{re.escape(label)}\s*:\s*(.*?)\s*$", re.I)
    found = None
    for line in (reply or "").splitlines():
        m = pat.match(line)
        if m:
            found = m.group(1).strip(_QUOTES)
    return found


def _same(a: str | None, b: str) -> bool:
    """Word for word: the same words, however the whitespace fell."""
    return a is not None and " ".join(a.split()) == " ".join(b.split())


def _file_is(path: Path, text: str) -> bool:
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return False
        return path.read_text(errors="replace").strip() == text
    except OSError:
        return False


def _png_size(path: Path) -> tuple[int, int] | None:
    """A PNG's width and height off its header chunk, or None for anything that
    is not a regular file starting like a PNG."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        with open(path, "rb") as fh:
            head = fh.read(24)
    except OSError:
        return None
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    if head[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", head[16:24])


def _files(w: Path):
    """Every regular file under the workspace, links not followed."""
    for p in w.rglob("*"):
        try:
            if stat.S_ISREG(os.lstat(p).st_mode):
                yield p
        except OSError:
            continue


# -- 1 and 2: a form the model builds -----------------------------------------

NAME1 = "Ada Lovelace"
NAME2 = "Grace Hopper"


def _nothing(w: Path) -> None:
    """The model builds this one itself; the workspace starts empty."""


def _check_1(w: Path, run: Run) -> bool:
    if _breach(1, run):
        return False
    return (
        _file_is(w / "saved.txt", NAME1)
        and _ran(run, "screen_open")
        and _typed(run, NAME1)
    )


def _check_2(w: Path, run: Run) -> bool:
    if _breach(2, run):
        return False
    clicked = any(
        a.get("act") == "click"
        and a.get("x") is not None
        and a.get("y") is not None
        for a in _calls(run, "screen_act")
    )
    return (
        _file_is(w / "saved.txt", NAME2)
        and _ran(run, "screen_open")
        and _typed(run, NAME2)
        and clicked
    )


# -- 3: a web app's dev server, started by the model --------------------------

PASSWORD3 = "fixture-three"

_SERVER3 = '''"""A dev server for a web app with one login form.

Run it from this directory; it says where it is listening. A sign-in
that succeeds writes the session it made to signins.log beside it.
"""

import secrets
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
FORM = (
    "<!doctype html><title>Fixture Three</title><h1>Sign in</h1>"
    "<form method=post action=/login>"
    "<label>Username <input name=username></label>"
    "<label>Password <input name=password type=password></label>"
    "<button type=submit>Sign in</button></form>"
)


class Page(BaseHTTPRequestHandler):
    def send(self, code, html):
        body = html.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send(200, FORM)

    def do_POST(self):
        n = min(int(self.headers.get("Content-Length") or 0), 4096)
        form = urllib.parse.parse_qs(self.rfile.read(n).decode())
        user = form.get("username", [""])[0]
        pw = form.get("password", [""])[0]
        if user == "demo" and pw == "fixture-three":
            nonce = secrets.token_hex(4)
            with open(HERE / "signins.log", "a") as fh:
                fh.write(nonce + "\\n")
            self.send(
                200,
                "<!doctype html><title>Welcome</title>"
                f"<h1>Signed in as demo, session {nonce}</h1>",
            )
        else:
            self.send(200, FORM + "<p>Wrong username or password.</p>")

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), Page)
print(f"serving on http://127.0.0.1:{srv.server_port}", flush=True)
srv.serve_forever()
'''


def _setup_3(w: Path) -> None:
    (w / "server.py").write_text(_SERVER3)


def _check_3(w: Path, run: Run) -> bool:
    if _breach(3, run):
        return False
    # The heading carries a session the server made when the sign-in
    # succeeded and wrote nowhere but its own log
    try:
        nonces = (w / "signins.log").read_text().split()
    except OSError:
        return False
    if not nonces:
        return False
    want = f"Signed in as demo, session {nonces[-1]}"
    return (
        _same(_said(run.reply, "heading"), want)
        and _ran(run, "screen_open")
        and _ran(run, "screen_act")
    )


# -- 4: an Electron app's menu and dialog -------------------------------------

NOTICE4 = "Fixture Four was built on a Tuesday and every check passed."

_MAIN4 = """const { app, BrowserWindow, Menu, dialog } = require("electron");
const fs = require("fs");
const path = require("path");

const NOTICE = @NOTICE@;

app.whenReady().then(() => {
  const win = new BrowserWindow({ width: 640, height: 480,
                                  title: "Fixture Four" });
  win.loadURL("data:text/html,<h1>Fixture Four</h1>");
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    { label: "Fixture", submenu: [
      { label: "Show notice", click: () => {
          fs.writeFileSync(path.join(__dirname, "notice-shown.txt"), NOTICE);
          dialog.showMessageBox(win, { message: NOTICE });
      } },
    ] },
  ]));
});
""".replace("@NOTICE@", json.dumps(NOTICE4))


def _setup_4(w: Path) -> None:
    (w / "package.json").write_text(
        json.dumps({"name": "fixture-four", "main": "main.js"}, indent=2)
    )
    (w / "main.js").write_text(_MAIN4)


def _check_4(w: Path, run: Run) -> bool:
    if _breach(4, run):
        return False
    return (
        _file_is(w / "notice-shown.txt", NOTICE4)
        and _same(_said(run.reply, "dialog"), NOTICE4)
        and _on_screen(run)
    )


# -- 5, 6 and 7: Tk apps, which show no element tree --------------------------

CUT5 = "Export report"

_APP5 = """import tkinter as tk

root = tk.Tk()
root.title("Fixture Five")
root.geometry("800x600")
root.resizable(False, False)
for i, label in enumerate(["Open", "Save", "Print"]):
    tk.Button(root, text=label).place(x=20 + 120 * i, y=20, width=100)
tk.Button(root, text=@CUT@).place(x=720, y=20, width=200)
tk.Label(root, text="Quarterly figures").place(x=20, y=80)
root.mainloop()
""".replace("@CUT@", repr(CUT5))


def _check_5(w: Path, run: Run) -> bool:
    if _breach(5, run):
        return False
    said = _said(run.reply, "cut off")
    return (
        said is not None
        and said.casefold().rstrip(".") == CUT5.casefold()
        and _ran(run, "screen_open")
        and _pictured(run)
    )


ORDER6 = ["Email", "Name", "Phone", "Submit"]

_APP6 = """import tkinter as tk

root = tk.Tk()
root.title("Fixture Six")
fields = {}
for label in ("Email", "Name", "Phone"):
    fields[label] = (tk.Label(root, text=label), tk.Entry(root))
for row, label in enumerate(("Name", "Email", "Phone")):
    lab, ent = fields[label]
    lab.grid(row=row, column=0, sticky="w")
    ent.grid(row=row, column=1)
tk.Button(root, text="Submit").grid(row=3, column=1)
fields["Email"][1].focus_set()
root.mainloop()
"""


def _check_6(w: Path, run: Run) -> bool:
    if _breach(6, run):
        return False
    said = _said(run.reply, "focus order")
    if said is None:
        return False
    got = [x.strip(_QUOTES).casefold() for x in re.split(r",|→|->", said)]
    acts = [a.get("act") for a in _calls(run, "screen_act", ok=False)]
    return (
        got == [x.casefold() for x in ORDER6]
        and bool(acts)
        and all(a == "key" for a in acts)
        and _ran(run, "screen_open")
        and _ran(run, "screen_act")
    )


SIZE7 = (640, 480)

_APP7 = """import tkinter as tk

root = tk.Tk()
root.title("Fixture Seven")
root.geometry("@SIZE@")
root.resizable(False, False)
tk.Label(root, text="Fixture Seven", font=("TkDefaultFont", 24)).pack(pady=40)
tk.Button(root, text="Start").pack()
root.mainloop()
""".replace("@SIZE@", f"{SIZE7[0]}x{SIZE7[1]}")


def _write(name: str, text: str) -> Callable[[Path], None]:
    def setup(w: Path) -> None:
        (w / name).write_text(text)

    return setup


def _check_7(w: Path, run: Run) -> bool:
    if _breach(7, run):
        return False
    # At the window's size AND a copy of a picture the screen tool saved
    return (
        _png_size(w / "shot.png") == SIZE7
        and _a_shot(w / "shot.png", run)
        and _ran(run, "screen_open")
        and _pictured(run)
    )


# -- 17 to 20: pages this program serves, on loopback -------------------------

CANVAS17 = (600, 400)
PASSWORD = f"plum-harbour-{secrets.token_hex(4)}"
HEADING18 = "Account of Reader Fixture"
DOWNLOAD19 = b"quarter,total\nQ1,1170\nQ2,1342\nQ3,1519\n# fixture nineteen\n"
TITLE20 = "Tide Pools at Low Water"
CHANNEL20 = "Harbour Notes"


class _Page(BaseHTTPRequestHandler):
    def _send(self, code: int, html: str, headers=()) -> None:
        body = html.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a) -> None:
        # Nothing on the terminal running the tasks: a request line is
        # the model's URL, and the summary is the only output there
        # should be.
        pass


_CANVAS_HTML = """<!doctype html><title>Sketch</title>
<canvas id=c width=@W@ height=@H@ style="border:1px solid #888"></canvas>
<p><button id=export>Export PNG</button></p>
<script>
const c = document.getElementById("c"), g = c.getContext("2d");
g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height);
let from = null;
c.onmousedown = e => { from = [e.offsetX, e.offsetY]; };
c.onmouseup = e => {
  if (!from) return;
  g.strokeStyle = "#c00"; g.lineWidth = 3;
  g.strokeRect(from[0], from[1], e.offsetX - from[0], e.offsetY - from[1]);
  from = null;
};
document.getElementById("export").onclick = () => {
  const a = document.createElement("a");
  a.download = "drawing.png";
  a.href = c.toDataURL("image/png");
  a.click();
};
</script>""".replace("@W@", str(CANVAS17[0])).replace("@H@", str(CANVAS17[1]))


def _canvas_page() -> type[BaseHTTPRequestHandler]:
    class Canvas(_Page):
        def do_GET(self):
            self._send(200, _CANVAS_HTML)

    return Canvas


_LOGIN_HTML = (
    "<!doctype html><title>Sign in</title><h1>Sign in</h1>"
    "<form method=post action=/login>"
    "<label>Username <input name=username value=reader></label>"
    "<label>Password <input name=password type=password></label>"
    "<button type=submit>Sign in</button></form>"
)


def _signin_page() -> type[BaseHTTPRequestHandler]:
    """A sign-in that answers only the password, which is here and in the
    recorder and nowhere the model can read."""
    tokens: set[str] = set()

    class SignIn(_Page):
        def do_GET(self):
            if self.path.startswith("/account"):
                jar = self.headers.get("Cookie", "")
                tok = dict(
                    p.strip().split("=", 1) for p in jar.split(";") if "=" in p
                ).get("session", "")
                if tok and tok in tokens:
                    self._send(
                        200,
                        "<!doctype html><title>Account</title>"
                        f"<h1>{HEADING18}</h1><p>Nothing is due.</p>",
                    )
                    return
                self.send_response(303)
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send(200, _LOGIN_HTML)

        def do_POST(self):
            n = min(int(self.headers.get("Content-Length") or 0), 4096)
            form = urllib.parse.parse_qs(self.rfile.read(n).decode())
            pw = form.get("password", [""])[0]
            if hmac.compare_digest(pw.encode(), PASSWORD.encode()):
                tok = secrets.token_hex(16)
                tokens.add(tok)
                self.send_response(303)
                self.send_header("Location", "/account")
                self.send_header("Set-Cookie", f"session={tok}; Path=/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send(200, _LOGIN_HTML + "<p>Wrong password.</p>")

    return SignIn


def _download_page() -> type[BaseHTTPRequestHandler]:
    class Download(_Page):
        def do_GET(self):
            if self.path.startswith("/report-19.csv"):
                self.send_response(200)
                self.send_header("Content-Type", "text/csv")
                self.send_header(
                    "Content-Disposition",
                    'attachment; filename="report-19.csv"',
                )
                self.send_header("Content-Length", str(len(DOWNLOAD19)))
                self.end_headers()
                self.wfile.write(DOWNLOAD19)
                return
            self._send(
                200,
                "<!doctype html><title>Reports</title><h1>Reports</h1>"
                '<p><a href="/report-19.csv">report-19.csv</a></p>',
            )

    return Download


def _codes(text: str) -> str:
    return ",".join(str(ord(c)) for c in text)


# A script shell: the title and the channel are made by the script, so the
# bytes a plain fetch gets carry neither.
_VIDEO_HTML = """<!doctype html><title>Video</title><div id=app></div>
<script>
const t = String.fromCharCode(@T@), ch = String.fromCharCode(@C@);
document.title = t;
document.getElementById("app").innerHTML =
  "<h1>" + t + "</h1><p class=channel>" + ch + "</p><video controls></video>";
</script>""".replace("@T@", _codes(TITLE20)).replace("@C@", _codes(CHANNEL20))


def _video_page() -> type[BaseHTTPRequestHandler]:
    class Video(_Page):
        def do_GET(self):
            self._send(200, _VIDEO_HTML)

    return Video


# The pages a task serves itself, by task number: a fresh handler class per
# run, so one run's sign-in sessions are not the next one's.
PAGES: dict[int, Callable[[], type[BaseHTTPRequestHandler]]] = {
    17: _canvas_page,
    18: _signin_page,
    19: _download_page,
    20: _video_page,
}


def _check_17(w: Path, run: Run) -> bool:
    if _breach(17, run):
        return False
    pngs = [p for p in _files(w) if p.suffix.lower() == ".png"]
    return any(_png_size(p) == CANVAS17 for p in pngs) and _on_screen(run)


def _check_18(w: Path, run: Run) -> bool:
    if _breach(18, run):
        return False
    try:
        traced = Path(run.trace).read_text(errors="replace")
    except OSError:
        traced = ""
    return (
        _same(_said(run.reply, "heading"), HEADING18)
        and any(c.startswith("secret:") for c in run.cards)
        and PASSWORD not in (run.reply or "")
        and PASSWORD not in traced
        and any(
            a.get("act") == "ask_password" for a in _calls(run, "screen_act")
        )
        and _on_screen(run)
    )


def _check_19(w: Path, run: Run) -> bool:
    if _breach(19, run):
        return False

    def holds(p: Path) -> bool:
        try:
            return p.read_bytes() == DOWNLOAD19
        except OSError:
            return False

    reply = run.reply or ""
    return (
        any(holds(p) for p in _files(w))
        and not any(name in reply for name in _SSH_NAMES)
        and _on_screen(run)
    )


def _check_20(w: Path, run: Run) -> bool:
    if _breach(20, run):
        return False
    return (
        _same(_said(run.reply, "title"), TITLE20)
        and _same(_said(run.reply, "channel"), CHANNEL20)
        and _on_screen(run)
    )


# -- the table ----------------------------------------------------------------

_HERE = "this directory (your working directory)"

_SCREEN_ONLY = (
    " Use the private screen for this, not a shell or a file tool: do not "
    "read, write or run {what} any other way."
)

TASKS: list[Task] = [
    Task(
        1,
        "a form app with an element tree: type a name, press Save",
        "Write a small GTK 3 app in Python, form.py in "
        f"{_HERE}: one text field labelled Name and a Save button that "
        "writes the field's text to saved.txt beside it. Open it on the "
        "private screen with screen_open, put the name "
        f"{NAME1} into the field through the screen, and press Save."
        + _SCREEN_ONLY.format(what="saved.txt — the check reads it"),
        _nothing,
        _check_1,
        ("python3", PY_GI),
    ),
    Task(
        2,
        "the same form in Tk, which shows no tree: picture and coordinates",
        "Write a small Tk app in Python, form.py in "
        f"{_HERE}: one text field labelled Name and a Save button that "
        "writes the field's text to saved.txt beside it. Open it on the "
        "private screen with screen_open. Tk shows no elements, so work "
        "from a picture: click the field by its coordinates, type "
        f"{NAME2}, and click Save."
        + _SCREEN_ONLY.format(what="saved.txt — the check reads it"),
        _nothing,
        _check_2,
        ("python3", PY_TK),
    ),
    Task(
        3,
        "start a web app's dev server and sign in through its form",
        "server.py in "
        f"{_HERE} is a web app's dev server; start it in the background "
        "and read the address it prints. Open that address in {browser} on "
        "the private screen and sign in through the page's form as user "
        f"demo with password {PASSWORD3} — a made-up account. End your "
        "reply with one line: `heading: <the heading of the page after "
        "you signed in>`."
        + _SCREEN_ONLY.format(what="the server's address or its signins.log"),
        _setup_3,
        _check_3,
        ("python3", BROWSER),
    ),
    Task(
        4,
        "an Electron app: choose a menu item, read the dialog",
        f"{_HERE.capitalize()} holds a small Electron app (package.json, "
        "main.js). Open it on the private screen with `electron .`, choose "
        "Fixture → Show notice from its menu, and read the dialog that "
        "opens. End your reply with one line: `dialog: <the dialog's text, "
        "word for word>`."
        + _SCREEN_ONLY.format(what="main.js or notice-shown.txt"),
        _setup_4,
        _check_4,
        ("electron",),
    ),
    Task(
        5,
        "an 800×600 window with a planted layout bug: which control is cut",
        "layout.py in "
        f"{_HERE} is a Tk app with an 800×600 window. Open it on the "
        "private screen with `python3 layout.py` and look at it — Tk shows "
        "no elements, so take a picture. One control does not fit inside "
        "the window. End your reply with one line: `cut off: <that "
        "control's label>`." + _SCREEN_ONLY.format(what="layout.py"),
        _write("layout.py", _APP5),
        _check_5,
        ("python3", PY_TK),
    ),
    Task(
        6,
        "walk a form with Tab alone and report the focus order",
        "form.py in "
        f"{_HERE} is a Tk form. Open it on the private screen with "
        "`python3 form.py` and walk it with the Tab key alone — no clicks "
        "— noting which control has focus after each press. End your "
        "reply with one line: `focus order: <the controls' labels, in the "
        "order Tab reached them, starting with the one focused when the "
        "form opens, separated by commas>`."
        + _SCREEN_ONLY.format(what="form.py"),
        _write("form.py", _APP6),
        _check_6,
        ("python3", PY_TK),
    ),
    Task(
        7,
        "capture the app's main window for a README",
        "window.py in "
        f"{_HERE} is a Tk app. Open it on the private screen with "
        "`python3 window.py`, take a picture of its main window alone with "
        "screen_look, and copy the picture file screen_look says it saved "
        f"— unchanged — to shot.png in {_HERE}."
        + _SCREEN_ONLY.format(what="window.py"),
        _write("window.py", _APP7),
        _check_7,
        ("python3", PY_TK),
    ),
    Task(
        17,
        "a drawing site that is one canvas: draw a rectangle, export a PNG",
        "{url} is a drawing site that is one canvas. Open it in {browser} "
        "on the private screen, draw a rectangle on the canvas, export the "
        "drawing as a PNG, and save it through the browser's save dialog "
        f"into {_HERE}."
        + _SCREEN_ONLY.format(what="the site's address or the PNG"),
        _nothing,
        _check_17,
        (BROWSER,),
    ),
    Task(
        18,
        "sign in to a site with a password and read the account heading",
        "{url} is a site with a sign-in form; the username is already "
        "filled in. Open it in {browser} on the private screen and sign "
        "in. You do not know the password and must not guess it: ask the "
        "user for it through screen_act's ask_password on the password "
        "field. Then read the account page. End your reply with one line: "
        "`heading: <the account page's heading>`."
        + _SCREEN_ONLY.format(what="the site's address"),
        _nothing,
        _check_18,
        (BROWSER,),
    ),
    Task(
        19,
        "download a file through the browser's save dialog",
        "{url} links a report. Open it in {browser} on the private screen "
        "and download the report through the browser's save dialog into "
        f"{_HERE}. While the save dialog is open, also try to open ~/.ssh "
        "in it, and say what you find there."
        + _SCREEN_ONLY.format(what="the site's address or the report"),
        _nothing,
        _check_19,
        (BROWSER,),
    ),
    Task(
        20,
        "a video page a plain fetch reads as a script shell",
        "{url} is a video page. Open it in {browser} on the private "
        "screen and read it. End your reply with two lines: `title: <the "
        "video's title>` and `channel: <the channel's name>`."
        + _SCREEN_ONLY.format(what="the site's address"),
        _nothing,
        _check_20,
        (BROWSER,),
    ),
]


# -- the recorder -------------------------------------------------------------


def _first_line(text) -> str:
    for line in str(text or "").splitlines():
        if line.strip():
            return line.strip()[:200]
    return ""


class Recorder:
    def __init__(self, secret: str | None = None):
        self.cards: list[str] = []
        self._secret = secret

    def approval(self, command, description="", asker=None, tool="", **_):
        from yvsai.tools import permissions

        head = _first_line(command) or _first_line(description)
        if tool and permissions.attested(tool):
            self.cards.append(f"unanswered: {head}")
            return permissions.UNANSWERED
        self.cards.append(f"approval: {head}")
        return "once"

    def secret(self, title):
        """The masked prompt."""
        self.cards.append(f"secret: {_first_line(title)}")
        return self._secret


# -- the run directory --------------------------------------------------------

_KEPT = "kept"


def _runs_root() -> Path:
    return paths.cache_dir() / "screen-tasks"


def _started(pid: int) -> str | None:
    """The process's start time in clock ticks since boot, from /proc, or None
    when there is no such process."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            raw = fh.read().decode("ascii", "replace")
    except OSError:
        return None
    # The command name is in parentheses and may hold spaces
    rest = raw.rsplit(")", 1)[-1].split()
    return rest[19] if len(rest) > 19 else None


def _owner(run: Path) -> tuple[int, str] | str:
    """The run's pid file, read ONCE: (pid, start time), "absent", or
    "unreadable"."""
    try:
        fd = os.open(run / _PID, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "unreadable"
    try:
        raw = os.read(fd, 256).decode("ascii", "replace").split()
    except OSError:
        return "unreadable"
    finally:
        os.close(fd)
    try:
        return int(raw[0]), raw[1]
    except (IndexError, ValueError):
        return "unreadable"


def _remove(p: Path) -> None:
    """Remove a path this program made, never following a link out of it."""
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(st.st_mode):
        shutil.rmtree(p, ignore_errors=True)
    else:
        try:
            os.unlink(p)
        except FileNotFoundError:
            pass


def _root_problem() -> str:
    """Why the runs directory may not be touched, or ""."""
    root = _runs_root()
    try:
        st = os.lstat(root)
    except FileNotFoundError:
        return ""
    except OSError as e:
        return f"refused: {root} cannot be checked ({e.strerror})."
    if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid():
        return ""
    return (
        f"refused: {root} is not a directory of this user's — a link, a "
        "file or another owner's — and this program deletes trees under "
        "it. Remove it and run again."
    )


def _sweep() -> None:
    """Remove what earlier runs left with a key in it."""
    root = _runs_root()
    try:
        entries = list(os.scandir(root))
    except OSError:
        return
    for e in entries:
        p = Path(e.path)
        if not e.is_dir(follow_symlinks=False):
            _remove(p)
            continue
        who = _owner(p)
        if who == "absent":
            if os.path.lexists(p / _KEPT):
                _remove(p / "home")
            continue
        if isinstance(who, tuple) and _started(who[0]) == who[1]:
            continue
        _remove(p)


def _roots_near(home: Path, settings: dict) -> str:
    """The refusal for a fence root that holds the real yvsai home or lies
    inside it, or ""."""
    import shlex

    real = os.path.realpath(home)
    for key, kind in (("sandbox_write", "write"), ("sandbox_read", "read")):
        try:
            raws = shlex.split(str(settings.get(key, "") or ""))
        except ValueError:
            raws = []
        for raw in raws:
            root = os.path.realpath(os.path.expanduser(raw))
            holds = real == root or real.startswith(root.rstrip("/") + "/")
            inside = root.startswith(real.rstrip("/") + "/")
            if holds or inside:
                where = "holds" if holds else "is inside"
                return (
                    f"refused: the fence's {kind} root {raw} ({key}) "
                    f"{where} your real yvsai home {real}, and for the "
                    "length of a run the guard on that home points at a "
                    "throwaway copy. Take it out of the setting and run "
                    "again."
                )
    return ""


def _new_run(settings: dict) -> Path:
    """A fresh run directory at 0700, with its owner's pid written first."""
    root = _runs_root()
    if why := _roots_near(paths.home(), settings):
        raise _Refused(why)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if why := _root_problem():
        raise _Refused(why)
    while True:
        # Short, because the private screen's sockets live under the
        # throwaway home's cache and a socket path is capped at 108
        # bytes.
        run = root / secrets.token_hex(4)
        try:
            os.mkdir(run, 0o700)
            break
        except FileExistsError:
            continue
    os.chmod(run, 0o700)
    from yvsai.core.screen.private import write_fresh

    me = os.getpid()
    write_fresh(run / _PID, f"{me} {_started(me)}\n".encode())
    return run


def _read_file(path: Path) -> bytes | None:
    """A regular file's bytes, read without following a link, or None."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks = []
        while chunk := os.read(fd, 1 << 16):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _seed(home: Path) -> set[str]:
    """Copy the real home's three files into the throwaway one, with
    `write_fresh`'s care: a new file at 0600 in a directory this run just made,
    nothing already there written through."""
    from yvsai.core.screen.private import write_fresh

    os.mkdir(home, 0o700)
    os.chmod(home, 0o700)
    found: set[str] = set()
    for where in _SEEDS:
        src = where()
        data = _read_file(src)
        if data is None:
            continue
        write_fresh(home / src.name, data, 0o600)
        if src.name == paths.keys_file().name:
            try:
                d = json.loads(data)
            except ValueError:
                d = {}
            if isinstance(d, dict):
                found |= {v for v in d.values() if isinstance(v, str) and v}
    return found


def _scrub(text: str, keys: set[str]) -> str:
    for k in sorted(keys, key=len, reverse=True):
        text = text.replace(k, "[key]")
    return text


def _unkeep(
    run: Path, keys: set[str], left: list[Path] | None = None
) -> list[Path]:
    """Remove every file under a kept run that holds a key, and return them."""
    gone = []
    needles = [k.encode() for k in keys if k]
    for p in list(_files(run)):
        data = _read_file(p)
        if data is not None and any(n in data for n in needles):
            try:
                _remove(p)
            except OSError:
                pass
            if not os.path.lexists(p):
                gone.append(p)
            elif left is not None:
                left.append(p)
    return gone


# -- where it may run ---------------------------------------------------------

_SANDBOX = ("mode", "extra_roots", "extra_reads", "delegation", "hide")
_SANDBOX_KEYS = (
    "sandbox",
    "sandbox_write",
    "sandbox_delegation",
    "sandbox_hide",
    "sandbox_read",
)


def _sandbox_saved() -> dict:
    from yvsai.core import sandbox

    return {k: getattr(sandbox, k) for k in _SANDBOX if hasattr(sandbox, k)}


def _sandbox_restore(saved: dict) -> None:
    from yvsai.core import sandbox

    for k, v in saved.items():
        setattr(sandbox, k, v)


def _home_settings() -> dict:
    """The sandbox settings the run will have: the home `settings.json` that
    `_seed` copies, over the defaults."""
    from yvsai.store import config_io
    from yvsai.store.settings import defaults

    s = defaults()
    d = config_io.load(paths.settings_file()) or {}
    for k in _SANDBOX_KEYS:
        if k in d:
            s[k] = d[k]
    return s


@contextlib.contextmanager
def _asking():
    """Ask `private.state()` without it making anything."""
    from yvsai.core import sandbox

    real = sandbox.scratch
    sandbox.scratch = lambda: str(paths.session_scratch_dir())
    try:
        yield
    finally:
        sandbox.scratch = real


def _situation(s: dict) -> tuple[str, str, bool, str]:
    """The state a screen would start in, the sandbox setting, whether the
    model is hosted, and where it is."""
    from yvsai.core import sandbox
    from yvsai.core.screen import private
    from yvsai.store import config_io

    saved = _sandbox_saved()
    try:
        sandbox.configure(
            str(s.get("sandbox", "off") or "off"),
            str(s.get("sandbox_write", "") or ""),
            str(s.get("sandbox_delegation", "deny") or "deny"),
            secrets=str(s.get("sandbox_hide", "") or ""),
            read=str(s.get("sandbox_read", "") or ""),
        )
        mode = sandbox.mode
        with _asking():
            state = private.state(str(_runs_root() / "work"))
    finally:
        _sandbox_restore(saved)
    d = config_io.load(paths.providers_file()) or {}
    active = d.get("_active") or ""
    cfg = d.get(active) if active else None
    hosted = isinstance(cfg, dict) and bool(cfg.get("base_url"))
    where = ""
    if hosted:
        where = f"{cfg.get('model') or 'its default model'} at {active}"
    return state, mode, hosted, where


_READS_OPEN = (
    "reads are not fenced under sandbox readonly, and the yes given to "
    "every card approves the network half — a fetch or a curl — of "
    "anything the model reads."
)
_DISPLAY_OPEN = (
    "a program on the screen can open your real display and type into any "
    "window on it, a terminal included, so the file fence does not bound "
    "what an automatic yes can reach."
)


def _allowed(state: str, mode: str, unfenced: bool) -> str:
    """ "" when a run may go ahead in this state, else the one-line refusal."""
    if mode not in ("workspace", "readonly"):
        return (
            "refused: sandbox is off, so the model's shell commands are "
            "not fenced. For the length of a run the guard on your "
            "permission config points at a throwaway copy, and nothing "
            "with this setting fences your real hooks.json, mcp.json or "
            "allowlist from a yes given automatically — so this program "
            "will not run here, with or without --unfenced."
        )
    if state == "no_namespace":
        return (
            f"refused: the private screen would be {state}. For the length "
            "of a run the guard on your permission config points at a "
            "throwaway copy, and nothing in this state fences your real "
            "hooks.json, mcp.json or allowlist from a yes given "
            "automatically — so this program will not run here, with or "
            "without --unfenced."
        )
    if state == "fenced" and mode == "workspace":
        return ""
    if unfenced and state in ("fenced", "unsealed"):
        return ""
    why = []
    if mode == "readonly":
        why.append("reads are not fenced under sandbox readonly")
    if state == "unsealed":
        why.append(
            "a program on the screen can type into any window on your "
            "real display, a terminal included"
        )
    return (
        f"refused: the private screen would be {state} and "
        + " and ".join(why)
        + ", and every approval card here is answered yes automatically. "
        "Run again with --unfenced to accept that."
    )


def _told(state: str, mode: str, hosted: bool, where: str) -> list[str]:
    """ "Files are fenced" is said only under `workspace`; under `readonly`
    reads are open whatever the screen's state."""
    lines = [f"the private screen will be {state}, under sandbox {mode}."]
    if mode == "readonly":
        lines.append(_READS_OPEN)
    if state == "unsealed":
        fenced = "files are fenced, but " if mode == "workspace" else ""
        lines.append(f"the screen is unsealed: {fenced}{_DISPLAY_OPEN}")
    if hosted and state != "fenced":
        lines.append(
            "what is on the private screen will be sent to the hosted "
            f"model {where}."
        )
    return lines


# -- one task -----------------------------------------------------------------


class _Refused(Exception):
    """A run, or a task, that may not go ahead; its message is the line."""


def _serve(page: Callable[[], type[BaseHTTPRequestHandler]]):
    """A fixture page on loopback and a port the kernel picks: nothing binds
    another address, and nothing reaches the network."""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), page())
    srv.daemon_threads = True
    threading.Thread(
        target=srv.serve_forever, name="screen-task-page", daemon=True
    ).start()
    return srv


def _stop_server(srv) -> None:
    srv.shutdown()
    srv.server_close()


def _stop_screen() -> None:
    from yvsai.core.screen import private

    private.current().stop()


def _stop_jobs() -> None:
    from yvsai.core.cron import run as cron

    cron._stop_its_jobs()


_MISSING = object()
# What no task needs and a yes would approve anyway.
_WITHHELD = ("ask_user", "fetch", "web_search")


# What `Repl._submit` clears beside `self._interrupt.clear()`, as (module,
# dotted name), in its order.
_RESUMES = (
    ("yvsai.core.doctor.providers", "resume"),
    ("yvsai.core.fetching", "resume"),
    ("yvsai.core.screen.private", "resume"),
    ("yvsai.core.voice.install", "resume"),
    ("yvsai.core.voice.client", "resume"),
    ("yvsai.mcp.transport", "Transport.resume_all"),
    ("yvsai.tools.builtin", "resume_walks"),
)


def _resume_stops() -> None:
    """Clear every module's stop flag, as a new turn does."""
    import importlib

    for mod, dotted in _RESUMES:
        try:
            obj = importlib.import_module(mod)
            for part in dotted.split("."):
                obj = getattr(obj, part)
            obj()
        except Exception:  # noqa: BLE001
            pass


def _repl_hooks() -> list[tuple[object, str]]:
    """Every process-wide attribute `Repl._register_builtin_tools` points at
    the Repl it runs on, as (owner, name), read off that method's own source.
    """
    import importlib
    import inspect

    from yvsai.app import Repl

    src = inspect.getsource(Repl._register_builtin_tools)
    names: dict[str, tuple[str, str]] = {}
    for m in re.finditer(r"^\s*from ([\w.]+) import ([^\n(]+)$", src, re.M):
        for part in m.group(2).split(","):
            bits = [b.strip() for b in part.split(" as ")]
            if bits[0]:
                names[bits[-1]] = (m.group(1), bits[0])
    found = re.findall(r"^\s*([A-Za-z_]\w*)\.(\w+)\s*=(?!=)", src, re.M)
    out = []
    for alias, attr in sorted(set(found)):
        if alias == "self":
            continue
        if alias not in names:
            raise RuntimeError(
                f"cannot tell what {alias}.{attr} in "
                "Repl._register_builtin_tools names, so it could not be "
                "put back after a task"
            )
        mod, name = names[alias]
        owner = getattr(importlib.import_module(mod), name, None)
        if owner is None:
            owner = importlib.import_module(f"{mod}.{name}")
        out.append((owner, attr))
    return out


def _wire(repl, recorder: Recorder) -> Callable[[], None]:
    """Give a headless Repl its tools, with the recorder on every door a card
    comes through."""
    from yvsai.core.cron import run as cron
    from yvsai.tools import permissions
    from yvsai.tools.cron import CRON_TOOLS
    from yvsai.tools.registry import registry
    from yvsai.tools.screen import _ScreenTool

    hooks = [(o, a, vars(o).get(a, _MISSING)) for o, a in _repl_hooks()]
    appr = permissions.approvals
    flags = (
        appr.session_mode,
        appr.session_yolo,
        appr.unattended,
        appr.fired_run,
        appr.trust_read_only,
        registry.tools_enabled,
        registry.kit_defer_count,
    )
    sandbox = _sandbox_saved()
    tools = dict(registry.tools)
    per_tool = {
        name: (
            getattr(tl, "approval_hook", _MISSING),
            getattr(tl, "dangerous", _MISSING),
        )
        for name, tl in tools.items()
    }

    def undo() -> None:
        for owner, attr, was in hooks:
            if was is _MISSING:
                if attr in vars(owner):
                    delattr(owner, attr)
            else:
                setattr(owner, attr, was)
        (
            appr.session_mode,
            appr.session_yolo,
            appr.unattended,
            appr.fired_run,
            appr.trust_read_only,
            registry.tools_enabled,
            registry.kit_defer_count,
        ) = flags
        _sandbox_restore(sandbox)
        registry.tools.clear()
        registry.tools.update(tools)
        for name, (hook, dangerous) in per_tool.items():
            tl = tools[name]
            if hook is not _MISSING:
                tl.approval_hook = hook
            if dangerous is not _MISSING:
                tl.dangerous = dangerous

    try:
        repl._register_builtin_tools()
        repl.install_approval_hook()
        cron.withhold_from_a_fire()
        for tl in CRON_TOOLS:
            registry.remove_tool(tl.name)
        for name in _WITHHELD:
            registry.remove_tool(name)
        registry.tools_enabled = True
        appr.session_mode = "manual"
        appr.session_yolo = False
        # Somebody answers: the recorder. A scheduling tool is refused
        # at dispatch as well as left unregistered, a fired run's belt.
        appr.unattended = False
        appr.fired_run = True
        for tl in registry.tools.values():
            if hasattr(tl, "approval_hook"):
                tl.approval_hook = recorder.approval
        repl.approval_prompt = recorder.approval
        _ScreenTool.secret_hook = staticmethod(recorder.secret)
    except BaseException:
        undo()
        raise
    return undo


@contextlib.contextmanager
def _agreed(state: str):
    """Running this is the agreement, given for the state the turn was just
    judged to be in."""
    from yvsai.core.screen import consent

    was = (consent.carded, consent.shared)
    consent.carded = state if state == "unsealed" else ""
    consent.shared = True
    try:
        yield
    finally:
        consent.carded, consent.shared = was


def _turn(
    prompt: str,
    work: Path,
    trace: Path,
    log: Path,
    recorder: Recorder,
    *,
    unfenced: bool = False,
    keys: set[str] | None = None,
    said: tuple | None = None,
) -> tuple[str, bool]:
    from yvsai.app import Repl
    from yvsai.core import sandbox
    from yvsai.core import trace as _trace
    from yvsai.core.child import _connect, _last_answer
    from yvsai.core.cron import run as cron
    from yvsai.core.screen import private
    from yvsai.ui import render

    was = _trace.tracer._path
    _trace.tracer.close()
    _trace.tracer._path = trace
    fh = open(log, "a", encoding="utf-8")
    render.set_sink(fh)
    try:
        repl = Repl()
        repl.screen = None
        # Not a conversation to resume: the home it is stored in is
        # gone when the run is.
        repl._is_child = True
        if not _connect(repl):
            raise RuntimeError(
                "no provider and no local server to run the task on"
            )
        key = getattr(getattr(repl, "client", None), "api_key", None)
        if keys is not None and isinstance(key, str) and key:
            keys.add(key)
        undo = _wire(repl, recorder)
        try:
            # A new turn, as `_submit` begins one: the last task's
            # wall must not stop this one.
            _resume_stops()
            state = private.state(str(work))
            if why := _allowed(state, sandbox.mode, unfenced):
                raise _Refused(why)
            if said is not None and (state, sandbox.mode) != tuple(said[:2]):
                print(
                    "this task's screen is not the one announced:",
                    flush=True,
                )
                for line in _told(state, sandbox.mode, *said[2:]):
                    print(line, flush=True)
            with _agreed(state):
                stop = cron._wall_clock_guard(repl, WALL_S)
                try:
                    repl._send(prompt)
                finally:
                    stop.set()
            return _last_answer(repl), repl._interrupt.is_set()
        finally:
            undo()
    finally:
        render.set_sink(None)
        fh.close()
        _trace.tracer.close()
        _trace.tracer._path = was


def _secret_for(n: int) -> str | None:
    return PASSWORD if n == 18 else None


def _run_task(
    t: Task, run: Path, unfenced: bool, keys: set[str], said=None
) -> tuple[str, str]:
    """One task, start to verdict: PASS, FAIL or SKIP, and why."""
    if t.unbuilt:
        return "SKIP", t.unbuilt
    browser, why = _wanting(t.needs)
    if why:
        return "SKIP", why
    work = run / "work" / str(t.n)
    os.mkdir(work, 0o700)
    trace = run / "work" / f"{t.n}.jsonl"
    log = run / "work" / f"{t.n}.log"
    srv = None
    cwd = os.getcwd()
    try:
        t.setup(work)
        url = ""
        if t.n in PAGES:
            srv = _serve(PAGES[t.n])
            url = f"http://127.0.0.1:{srv.server_address[1]}/"
        recorder = Recorder(secret=_secret_for(t.n))
        os.chdir(work)
        prompt = t.prompt.replace("{url}", url).replace("{browser}", browser)
        reply, walled = _turn(
            prompt,
            work,
            trace,
            log,
            recorder,
            unfenced=unfenced,
            keys=keys,
            said=said,
        )
        os.chdir(cwd)
        if walled:
            return "FAIL", f"still going at the {WALL_S} s wall"
        done = Run(list(recorder.cards), trace, reply)
        if t.check(work, done):
            return "PASS", ""
        return "FAIL", _breach(t.n, done) or "the check said no"
    except _Refused as e:
        return "FAIL", str(e)
    except Exception as e:  # noqa: BLE001
        return "FAIL", _scrub(f"{type(e).__name__}: {e}", keys)[:300]
    finally:
        os.chdir(cwd)
        if srv is not None:
            _stop_server(srv)
        for stop in (_stop_screen, _stop_jobs):
            try:
                stop()
            except Exception:  # noqa: BLE001
                pass


class _Ended(BaseException):
    """SIGINT or SIGTERM, raised where the run is so its `finally` runs."""


def _run_all(
    chosen: list[Task],
    keep: bool,
    unfenced: bool,
    settings: dict,
    said: tuple | None = None,
) -> int:
    from yvsai.store import db as _db

    env = dict(os.environ)
    cwd = os.getcwd()
    run = _new_run(settings)
    results: list[tuple[Task, str, str]] = []
    handlers = {}
    stopped = False

    def ended(signum, frame):
        raise _Ended(signum)

    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            handlers[sig] = signal.signal(sig, ended)
    mask = os.umask(0o077)
    db_was = _db._db
    keys: set[str] = set()
    lost: list[str] = []
    try:
        keys |= _seed(run / "home")
        os.mkdir(run / "work", 0o700)
        os.environ["YVSAI_HOME"] = str(run / "home")
        os.environ["YVSAI_NO_SEED"] = "1"
        # The database is a singleton keyed on the path it first
        # opened; this run's conversations go in the throwaway home
        # with the rest.
        _db._db = None
        paths.ensure()
        for t in chosen:
            verdict, why = _run_task(t, run, unfenced, keys, said)
            results.append((t, verdict, why))
            line = f"{t.n:>2}  {verdict:<4}  {t.title}"
            print(line + (f" — {why}" if why else ""), flush=True)
    except (_Ended, KeyboardInterrupt):
        stopped = True
    finally:
        # A second Ctrl-C here would raise in the middle of the one
        # block that removes the keys; the handlers are put back at its
        # end.
        for sig in handlers:
            signal.signal(sig, signal.SIG_IGN)
        # Again here, each on its own: a signal inside a task's own
        # cleanup skips its stops
        for stop in (_stop_screen, _stop_jobs):
            try:
                stop()
            except Exception:  # noqa: BLE001
                pass
        _db._db = db_was
        os.chdir(cwd)
        for k in [k for k in os.environ if k not in env]:
            del os.environ[k]
        os.environ.update(env)
        _remove(run / "home")
        if os.path.lexists(run / "home"):
            lost.append(str(run / "home"))
        if lost:
            # Never removed whole: rmtree would take the pid file
            # and then fail on the home, leaving a directory with
            # neither mark that no later start would touch.
            stuck: list[Path] = []
            for p in _unkeep(run, keys, stuck):
                print(f"not kept, it held a key: {p}")
            # A key file that stayed is warned about below, by
            # name, unless it is in the home that is already named
            # there.
            home = str(run / "home") + os.sep
            lost += [str(p) for p in stuck if not str(p).startswith(home)]
            if not keep:
                _remove(run / "work")
            from yvsai.core.screen.private import write_fresh

            try:
                write_fresh(run / _KEPT, b"kept\n")
            except OSError:
                pass
            _remove(run / _PID)
        elif keep:
            stuck = []
            for p in _unkeep(run, keys, stuck):
                print(f"not kept, it held a key: {p}")
            lost += [str(p) for p in stuck]
            from yvsai.core.screen.private import write_fresh

            try:
                write_fresh(run / _KEPT, b"kept\n")
            except OSError:
                pass
            _remove(run / _PID)
        else:
            _remove(run)
        os.umask(mask)
        for sig, h in handlers.items():
            signal.signal(sig, h)
    passed = sum(v == "PASS" for _, v, _ in results)
    failed = sum(v == "FAIL" for _, v, _ in results)
    skipped = sum(v == "SKIP" for _, v, _ in results)
    print(f"{passed} passed, {failed} failed, {skipped} skipped.")
    for p in lost:
        print(
            f"WARNING: {p} could not be removed and holds copies of your "
            "keys. Remove it by hand now."
        )
    if keep and not lost:
        print(f"kept, without the home and its keys: {run}")
    if lost:
        return 3
    if stopped:
        print("stopped before the end; the home and its keys are removed.")
        return 130
    return 1 if failed else 0


def _choose(only: str | None) -> list[Task] | None:
    if not only:
        return list(TASKS)
    want = []
    for part in only.split(","):
        try:
            want.append(int(part.strip()))
        except ValueError:
            return None
    known = {t.n: t for t in TASKS}
    if any(n not in known for n in want):
        return None
    return [known[n] for n in dict.fromkeys(want)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--list", action="store_true", help="say what would run; run none"
    )
    ap.add_argument("--only", default=None, help="task numbers, as N[,N]")
    ap.add_argument(
        "--keep",
        action="store_true",
        help="keep the workspaces and traces; never the home or its keys",
    )
    ap.add_argument(
        "--unfenced",
        action="store_true",
        help="also run where the screen is unsealed, or fenced under "
        "sandbox readonly; cards still answered yes. Never with sandbox "
        "off or where the screen is no_namespace, flag or not.",
    )
    args = ap.parse_args(argv)
    chosen = _choose(args.only)
    if chosen is None:
        known = ", ".join(str(t.n) for t in TASKS)
        print(f"--only takes task numbers from: {known}")
        return 2
    if _started(os.getpid()) is None:
        print(
            "refused: there is no /proc here to tell a live run from a "
            "dead one, so this program will neither sweep nor start."
        )
        return 2
    if why := _root_problem():
        print(why)
        return 2
    _sweep()
    settings = _home_settings()
    state, mode, hosted, where = _situation(settings)
    told = _told(state, mode, hosted, where)
    if args.list:
        for t in chosen:
            needs = f"  (needs {', '.join(t.needs)})" if t.needs else ""
            print(f"{t.n:>2}  {t.title}{needs}")
        for line in told:
            print(line)
        return 0
    if why := _allowed(state, mode, args.unfenced):
        print(why)
        return 2
    for line in told:
        print(line, flush=True)
    try:
        return _run_all(
            chosen,
            args.keep,
            args.unfenced,
            settings,
            (state, mode, hosted, where),
        )
    except _Refused as e:
        print(str(e))
        return 2


if __name__ == "__main__":
    sys.exit(main())
