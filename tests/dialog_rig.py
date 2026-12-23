"""A real Screen with a dialog, driven through its own key processor."""

from __future__ import annotations

import asyncio
import io
import tempfile
import time
import unittest
from pathlib import Path

from prompt_toolkit.application.current import create_app_session, set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.layout.screen import Screen as PScreen
from prompt_toolkit.layout.screen import WritePosition
from prompt_toolkit.output.vt100 import Vt100_Output

from yvsai.ui import theme
from yvsai.ui.screen import Screen, Transcript

_KEYS = {
    "enter": (Keys.ControlM, "\r"),
    "up": (Keys.Up, "\x1b[A"),
    "down": (Keys.Down, "\x1b[B"),
    "left": (Keys.Left, "\x1b[D"),
    "right": (Keys.Right, "\x1b[C"),
    "tab": (Keys.ControlI, "\t"),
    "s-tab": (Keys.BackTab, "\x1b[Z"),
    "escape": (Keys.Escape, "\x1b"),
    "c-c": (Keys.ControlC, "\x03"),
    "c-d": (Keys.ControlD, "\x04"),
    "c-f": (Keys.ControlF, "\x06"),
    "space": (" ", " "),
    "pageup": (Keys.PageUp, "\x1b[5~"),
    "pagedown": (Keys.PageDown, "\x1b[6~"),
}


def press(sc, *keys: str) -> None:
    kp = sc.app.key_processor
    with set_app(sc.app):
        for k in keys:
            if k in _KEYS:
                kp.feed(KeyPress(*_KEYS[k]))
            else:
                for ch in k:
                    kp.feed(KeyPress(ch, ch))
        kp.process_keys()


def wait_for(pred, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


class Rig(unittest.TestCase):
    COLS, ROWS = 100, 30

    def setUp(self):
        self.cols, self.rows = self.COLS, self.ROWS
        out = io.StringIO()
        vt = Vt100_Output(
            out,
            lambda: Size(rows=self.rows, columns=self.cols),
            term="xterm",
        )
        ctx = create_app_session(output=vt)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.tr = Transcript()
        self.sent: list[str] = []
        self.stopped: list[int] = []
        self.cycled: list[int] = []
        self.sc = Screen(
            theme.get("fool", "night"),
            str(Path(tempfile.mkdtemp()) / "h"),
            self.tr,
            on_submit=self.sent.append,
            on_interrupt=lambda: self.stopped.append(1),
        )
        self.sc.on_mode_cycle = lambda: self.cycled.append(1)
        self.sc.app.timeoutlen = None
        self.exited: list[int] = []
        self.sc.app.exit = lambda *a, **k: self.exited.append(1)
        self.tr.write("the transcript\n")
        self.state = {
            "hooks": True,
            "sandbox": "off",
            "temperature": 0.6,
            "sandbox_read": "",
            "model": "b",
        }

    def grid(self) -> list[str]:
        ps, mh = PScreen(), MouseHandlers()
        self.sc.app.render_counter += 1

        async def draw():
            with set_app(self.sc.app):
                self.sc.app.layout.container.write_to_screen(
                    ps,
                    mh,
                    WritePosition(0, 0, self.cols, self.rows),
                    "",
                    False,
                    None,
                )
                ps.draw_all_floats()

        asyncio.run(draw())
        return [
            "".join(ps.data_buffer[y][x].char for x in range(self.cols))
            for y in range(self.rows)
        ]

    def row_with(self, rows, needle) -> str:
        for r in rows:
            if needle in r:
                return r
        self.fail(f"{needle!r} not on screen:\n" + "\n".join(rows))
