"""Drive a BUILT yvsai under a pty: boot, one two-round turn, three panels,
quit. `make dist-test` runs this against dist/; `make test` never does.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import Driver, FeedHandler  # noqa: E402

ENV = {
    "YVSAI_NO_SETUP": "1",
    # The smoke run is a real binary with a real home: it must send nothing
    # and put no telemetry card over the screen it reads.
    "YVSAI_NO_REPORTS": "1",
    "YVSAI_NO_NOTICE": "1",
    # Its throwaway folder is one nobody trusted: no card over the screen.
    "YVSAI_NO_TRUST": "1",
    "DISPLAY": None,
    "WAYLAND_DISPLAY": None,
    "XAUTHORITY": None,
}
PS1 = "pane$ "

PAGE = b"<html><body><h1>Vendored</h1><p>A page the build fetched.</p></body></html>"


class DepsHandler(FeedHandler):
    """The two compiled dependencies the echo round never touches."""

    def rounds(self):
        port = self.server.server_address[1]
        return [
            (
                "Exact first: an integral proves the symbolic stack loaded.",
                "compute",
                {"expression": "integrate(x**2, x)\nconst_c"},
            ),
            (
                "Then a page, to see the HTML pipeline end to end.",
                "fetch",
                {"url": f"http://127.0.0.1:{port}/page"},
            ),
        ]

    def do_GET(self):
        if self.path != "/page":
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)


def main(binary: str) -> int:
    exe = Path(binary)
    if not exe.exists():
        print(f"no such binary: {exe}")
        return 2
    checks: list[tuple[str, bool]] = []
    # 160 columns: the side column stands beside the transcript from 110,
    # and at 120 it cut the banner's KIT row before "memories".
    with Driver(cols=160, rows=40, argv=[str(exe)], env=ENV) as d:
        frames = d.run(
            [
                # Waits for the turn FOOTER, not for the tool
                # output
                ("turn", b"do the task\r", 60.0, "Turn"),
                ("help", b"/help\r", 10.0, "commands"),
                ("mcp", b"\x1b/mcp list\r", 10.0, "context7"),
                ("server", b"\x1b/server status\r", 10.0, "running="),
            ]
        )
    boot = "\n".join(frames["boot"])
    checks.append(("banner drawn", "yvsai " in boot and "stub-model" in boot))
    checks.append(
        ("kit line", re.search(r"\d+ tools · \d+ skills", boot) is not None)
    )
    turn = "\n".join(frames["turn"])
    # The command text itself carries "one-two-three", so that string
    # proves nothing about the run
    checks.append(
        ("tool round ran", "exit 0" in turn and "failed" not in turn)
    )
    checks.append(("turn footer", "Turn" in turn))
    checks.append(("help panel", "commands" in "\n".join(frames["help"])))
    checks.append(("mcp seeded", "context7" in "\n".join(frames["mcp"])))
    checks.append(("server status", "running=" in "\n".join(frames["server"])))
    # A second boot, because the feed decides the rounds at the top of the
    # turn and this one asks for different tools.
    with Driver(
        cols=120, rows=40, handler=DepsHandler, argv=[str(exe)], env=ENV
    ) as d:
        deps = "\n".join(
            d.run([("deps", b"do the task\r", 60.0, "Turn")])["deps"]
        )
    checks.append(
        (
            "compute and fetch ran",
            "2 calls" in deps and "✗" not in deps and "failed" not in deps,
        )
    )
    # The shell pane draws with pyte, compiled in since 0.3.6: without it
    # the pane says "pip install pyte", which no binary can act on.
    shell_env = dict(ENV, SHELL="/bin/sh", PS1=PS1, ENV=None)
    with Driver(cols=100, rows=30, argv=[str(exe)], env=shell_env) as d:
        f = d.run(
            [
                ("open", b"/shell\r", 15.0, PS1.strip()),
                ("typed", b"echo PANE-$((6*7))\r", 8.0, "PANE-42"),
            ]
        )
    pane = "\n".join(f["open"] + f["typed"])
    checks.append(
        ("shell pane", "PANE-42" in pane and "pip install pyte" not in pane)
    )
    # The LAN gateway is never compiled in: its verb is one line, exit 2.
    with tempfile.TemporaryDirectory() as home:
        env = dict(os.environ, HOME=home, YVSAI_HOME=home)
        r = subprocess.run(
            [str(exe), "gateway", "status"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
    checks.append(
        (
            "gateway left out",
            r.returncode == 2 and "not part of this build" in r.stderr,
        )
    )
    bad = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(("ok   " if ok else "FAIL ") + name)
    if bad:
        print("\n".join(frames["boot"]))
        print(deps)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ""))
