"""Drive the real binary under a pty and read back SCREENS, not bytes."""

from __future__ import annotations

import json
import os
import pty
import select
import shutil
import sys
import tempfile
import threading
import time
import warnings
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(ROOT / "tests"))

try:
    import pyte

    HAVE_PYTE = True
except ImportError:  # pragma: no cover
    pyte = None
    HAVE_PYTE = False

from test_app_end_to_end import SEEN, _Handler  # noqa: E402

ROUNDS = [
    (
        "First the cheap check: an echo proves the tool path is live.",
        "bash",
        {"command": "echo one-two-three"},
    ),
    (
        "Now the project file, to see what the repo calls itself.",
        "read_file",
        {"path": str(ROOT / "pyproject.toml"), "limit": 12},
    ),
]
FINAL = (
    "Done. The echo answered and the project file names the package. "
    "Nothing else was needed."
)


def _pieces(text: str, n: int = 4) -> list[str]:
    step = max(1, len(text) // n)
    return [text[i : i + step] for i in range(0, len(text), step)]


class FeedHandler(_Handler):
    """Two tool rounds and a final text for "do the task"; pong otherwise."""

    def rounds(self) -> list[tuple[str, str, dict]]:
        """The tool calls to feed, in order."""
        return ROUNDS

    # -- a compaction's summary request
    # -------------------------------------
    SUMMARY_STEP_S = 1.0
    # Two characters a piece, a token's worth, so the summary half of the
    # rule fills the way it does against a real model.
    SUMMARY_TOKEN_S = 0.005
    SUMMARY_PIECE = 2

    def summary(self):
        return None

    def reason_pause(self, done: int) -> float:
        """Seconds between the pieces of round `done`'s reasoning (0 is the
        first round)."""
        return 0.05

    def final_reason(self) -> str:
        """The thought before the final answer, empty by default: a feed about
        where each round's Think row lands gives the answering round one too.
        """
        return ""

    def final(self) -> str:
        """The answer after the last tool round."""
        return FINAL

    @staticmethod
    def is_summary(body: dict) -> bool:
        # Against the summariser's own prompts, so a fold in a future
        # feed cannot fall through to the rounds replay.
        try:
            from yvsai.core import compaction as comp

            heads = (comp.SUMMARY_PROMPT[:30], comp.FOLD_PROMPT[:30])
        except ImportError:  # pragma: no cover
            heads = ("Summarise the conversation", "Merge the summaries")
        msgs = body.get("messages") or []
        first = msgs[0] if msgs else {}
        text = str(first.get("content") or "")
        opening = text[: text.find(">") + 1] if text.startswith("<") else ""
        asked = 'kind="summary_ask"' in opening or 'kind="fold_ask"' in opening
        last = str((msgs[-1] if msgs else {}).get("content") or "")
        if last.startswith("<") and 'kind="compact_ask"' in last[:200]:
            return True
        return first.get("role") == "user" and (
            asked or text[:60].startswith(heads)
        )

    def _serve_summary(self, emit, plan) -> None:
        steps, text = plan
        for done, total in steps:
            c = {
                "choices": [
                    {
                        "delta": {"role": "assistant", "content": None},
                        "index": 0,
                        "finish_reason": None,
                    }
                ],
                "prompt_progress": {
                    "total": total,
                    "cache": 0,
                    "processed": done,
                    "time_ms": 0,
                },
            }
            self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
            self.wfile.flush()
            time.sleep(self.SUMMARY_STEP_S)
        n = self.SUMMARY_PIECE
        for ch in (text[i : i + n] for i in range(0, len(text), n)):
            emit({"content": ch})
            time.sleep(self.SUMMARY_TOKEN_S)
        emit({}, "stop", {"prompt_tokens": 6000, "completion_tokens": 300})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        SEEN.append(
            {"method": "POST", "path": self.path, "body": body, "auth": ""}
        )
        msgs = body.get("messages", [])
        done = sum(1 for m in msgs if m.get("role") == "tool")
        task = any(
            m.get("role") == "user" and "do the task" in str(m.get("content"))
            for m in msgs
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(delta, finish=None, usage=None):
            c = {
                "choices": [
                    {"delta": delta, "index": 0, "finish_reason": finish}
                ]
            }
            if usage:
                c["usage"] = usage
            self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
            self.wfile.flush()

        rounds = self.rounds()
        if self.is_summary(body):
            plan = self.summary() or ([], "The conversation so far, in short.")
            self._serve_summary(emit, plan)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        if task and done < len(rounds):
            reason, tool, args = rounds[done]
            for ch in _pieces(reason):
                emit({"reasoning_content": ch})
                time.sleep(self.reason_pause(done))
            emit(
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": f"call_{done}",
                            "type": "function",
                            "function": {"name": tool, "arguments": ""},
                        }
                    ]
                }
            )
            emit(
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "function": {"arguments": json.dumps(args)},
                        }
                    ]
                }
            )
            emit(
                {},
                "tool_calls",
                {"prompt_tokens": 800 + 200 * done, "completion_tokens": 40},
            )
        else:
            if task:
                for ch in _pieces(self.final_reason()):
                    emit({"reasoning_content": ch})
                    time.sleep(0.05)
                for ch in _pieces(self.final(), 6):
                    emit({"content": ch})
                    time.sleep(0.03)
            else:
                emit({"content": "pong"})
            emit({}, "stop", {"prompt_tokens": 1200, "completion_tokens": 30})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


# The desktop, replaced for every boot.
_DESKTOP_STUB = r"""#!/bin/sh
d=__DIR__
n=$(date +%s%N).$$
tool=$(basename "$0")
printf '%s\n' "$tool" "$@" > "$d/$n.args"
out=
for a in "$@"; do
  case "$a" in -o|--output|-out) out=1 ;; esac
done
case "$tool" in
  xdg-open) ;;
  wl-copy) cat > "$d/$n.in" ;;
  wl-paste) out=1 ;;
  xclip|xsel) [ -n "$out" ] || cat > "$d/$n.in" ;;
esac
if [ -n "$out" ]; then
  case " $* " in
    *" TARGETS "*) printf 'UTF8_STRING\nTEXT\n' ;;
    *) cat "$d/clipboard" 2>/dev/null ;;
  esac
fi
exit 0
"""
DESKTOP_TOOLS = ("xdg-open", "xclip", "xsel", "wl-copy", "wl-paste")


def boot_env(home: str, cols: int, rows: int) -> dict:
    """The environment a driven boot starts from, before a test's own keys are
    laid over it."""
    return dict(
        os.environ,
        YVSAI_HOME=home,
        HOME=home,
        YVSAI_LLAMA_SERVER="",
        YVSAI_STUB_API_KEY="sk-stub-key",
        TERM="xterm-256color",
        PYTHONPATH=str(SRC),
        COLUMNS=str(cols),
        LINES=str(rows),
        # The trust card off, whatever imported the driver: the smoke
        # run does not import tests/__init__.py.
        YVSAI_NO_TRUST="1",
        PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring",
    )


class Driver:
    """One booted program, a stub behind it, and a screen to read."""

    def __init__(
        self,
        cols: int = 120,
        rows: int = 40,
        handler=FeedHandler,
        argv: list[str] | None = None,
        env: dict | None = None,
        feed: str | None = "calls",
        providers: dict | None = None,
    ):
        self.cols, self.rows = cols, rows
        # The feed the boot draws (`/set feed`).
        self.feed = feed
        self.handler = handler
        # Laid over the environment the boot is given, last: how a test
        # switches back on what the suite switches off
        # (`YVSAI_NO_SETUP`).
        self.env = dict(env or {})
        # More providers beside the stub, `{port}` in a base_url
        # standing for the stub's
        self.providers = dict(providers or {})
        # What to boot. The source tree by default; a built binary when
        # `make dist-test` hands one in. A binary gets no PYTHONPATH.
        self.argv = list(argv) if argv else [sys.executable, "-m", "yvsai"]
        self.set_pythonpath = argv is None
        self.home = tempfile.mkdtemp(prefix="yvsai-screen-")
        self.httpd = None
        self.pid = self.fd = None
        self.screen = self.stream = None
        # Every byte the program wrote, for what a grid cannot hold: an
        # OSC 52 clipboard write leaves no cell behind.
        self.raw = bytearray()
        self.desktop = Path(self.home, "desktop")
        self.desktop.mkdir()
        self._bin = Path(self.home, "desktop-bin")
        self._bin.mkdir()
        for tool in DESKTOP_TOOLS:
            stub = self._bin / tool
            stub.write_text(
                _DESKTOP_STUB.replace("__DIR__", str(self.desktop))
            )
            stub.chmod(0o755)

    def calls(self) -> list[tuple[list[str], str | None]]:
        out = []
        for args in sorted(self.desktop.glob("*.args")):
            argv = args.read_text().splitlines()
            fed = args.with_suffix(".in")
            out.append((argv, fed.read_text() if fed.exists() else None))
        return out

    def opened(self) -> list[str]:
        return [a[1] for a, _ in self.calls() if a[0] == "xdg-open"]

    def copied(self) -> list[str]:
        return [fed for _, fed in self.calls() if fed is not None]

    def set_clipboard(self, text: str) -> None:
        (self.desktop / "clipboard").write_text(text)

    def __enter__(self):
        SEEN.clear()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self.handler)
        port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        listed = {
            "_active": "stub",
            "stub": {
                "base_url": f"http://127.0.0.1:{port}/v1",
                "model": "stub-model",
                "note": "",
                "auth_header": "Authorization",
                "auth_prefix": "Bearer ",
            },
        }
        for name, entry in self.providers.items():
            entry = dict(entry)
            entry["base_url"] = str(entry.get("base_url", "")).replace(
                "{port}", str(port)
            )
            listed[name] = entry
        Path(self.home, "providers.json").write_text(json.dumps(listed))
        if self.feed:
            sfile = Path(self.home, "settings.json")
            try:
                saved = json.loads(sfile.read_text())
            except (OSError, ValueError):
                saved = {}
            if isinstance(saved, dict) and "feed" not in saved:
                saved["feed"] = self.feed
                sfile.write_text(json.dumps(saved))
        env = boot_env(self.home, self.cols, self.rows)
        env["PATH"] = f"{self._bin}{os.pathsep}{env.get('PATH', '')}"
        env.pop("NO_COLOR", None)
        env.pop("TERM_PROGRAM", None)
        # `light auto` falls back to COLORFGBG, which the developer's
        # own terminal may set: a pty test that wants a time of day
        # says so.
        env.pop("COLORFGBG", None)
        for k, v in self.env.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        if not self.set_pythonpath:
            env.pop("PYTHONPATH", None)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self.pid, self.fd = pty.fork()
        if self.pid == 0:  # pragma: no cover
            os.execve(self.argv[0], self.argv, env)
        import fcntl
        import struct
        import termios

        fcntl.ioctl(
            self.fd,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", self.rows, self.cols, 0, 0),
        )
        self.screen = pyte.Screen(self.cols, self.rows)
        self.stream = pyte.ByteStream(self.screen)
        self._pump_until(b"commands", 30.0)
        return self

    def __exit__(self, *exc):
        try:
            os.write(self.fd, b"\x1b\x1b/quit\r")
            self._pump(1.0)
        except OSError:
            pass
        try:
            os.kill(self.pid, 9)
            os.waitpid(self.pid, 0)
        except (ProcessLookupError, ChildProcessError, OSError):
            pass
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
        shutil.rmtree(self.home, ignore_errors=True)
        return False

    def resize(self, cols: int, rows: int | None = None) -> None:
        """The terminal made another size, as dragging its window does: the
        kernel tells the program with SIGWINCH, and pyte's grid is made the
        same size to read it."""
        import fcntl
        import struct
        import termios

        self.cols, self.rows = cols, rows or self.rows
        fcntl.ioctl(
            self.fd,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", self.rows, self.cols, 0, 0),
        )
        self.screen.resize(self.rows, self.cols)

    def _pump(self, secs: float) -> None:
        end = time.time() + secs
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], 0.1)
            if not r:
                continue
            try:
                chunk = os.read(self.fd, 65536)
            except OSError:
                return
            if not chunk:
                return
            self.raw += chunk
            self.stream.feed(chunk)

    def _pump_until(self, marker: bytes, secs: float) -> None:
        end = time.time() + secs
        while time.time() < end:
            self._pump(0.3)
            if marker.decode() in "\n".join(self.screen.display):
                return

    def snap(self) -> list[str]:
        rows = [ln.rstrip() for ln in self.screen.display]
        while rows and not rows[-1]:
            rows.pop()
        return rows

    def run(self, script) -> dict[str, list[str]]:
        """Keys in, a frame per step."""
        frames: dict[str, list[str]] = {"boot": self.snap()}
        for step in script:
            name, keys, wait = step[:3]
            until = step[3] if len(step) > 3 else None
            os.write(self.fd, keys)
            if until is None:
                self._pump(wait)
            else:
                marker = until if isinstance(until, bytes) else until.encode()
                self._pump_until(marker, wait)
                self._pump(0.5)  # the marker lands before the frame does
            frames[name] = self.snap()
        return frames
