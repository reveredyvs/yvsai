"""Draw a tool's row the way the turn loop does, and read it back."""

from __future__ import annotations

import re
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")

# What a row may never carry: a Python repr, JSON, a `key=value` dump, an
# internal note's tag.
RAW = (
    re.compile(r"\w=\S"),
    re.compile(r"[{}\[\]]"),
    re.compile(r"\b(True|False|None)\b"),
    re.compile(r"<\w+_[0-9a-f]{4,}"),
    re.compile(r"<system_"),
)


@contextmanager
def registered(tool):
    from yvsai.tools.registry import registry

    missing = object()
    had = registry.tools.get(tool.name, missing)
    registry.tools[tool.name] = tool
    try:
        yield tool
    finally:
        if had is missing:
            registry.tools.pop(tool.name, None)
        else:
            registry.tools[tool.name] = had


def head_of(tool, args: dict) -> str:
    from yvsai.core import session as S

    with registered(tool):
        own = getattr(tool, "row", None)
        try:
            said = own(args) if own is not None else None
        except Exception:  # noqa: BLE001
            said = None
        if said:
            return S._first_line(said)
        return S._header(tool.name, args)


class Band:
    """One transcript at one width, and the rows drawn into it."""

    def __init__(self, cols: int = 100):
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Transcript

        self.render = render
        self.t = theme.get(theme.DEFAULT)
        self.tr = Transcript()
        self.cols = cols
        self._prev = (render._sink, render._transcript, render._width_hook)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.set_width_hook(lambda: self.cols)
        render.end_batch()

    def close(self) -> None:
        sink, tr, hook = self._prev
        self.render.end_batch()
        self.render.clear_live_tool()
        self.render.set_sink(sink)
        self.render.set_transcript(tr)
        self.render.set_width_hook(hook)

    def call(self, tool, args: dict, result: str, ok: bool = True) -> None:
        """One call, through the loop's own three questions."""
        from yvsai.core import session as S

        with registered(tool):
            head = head_of(tool, args)
            disp = S._display(tool.name)
            self.render.tool_start(disp, head, self.t)
            try:
                view = tool.view(args, result)
            except AttributeError:
                view = None
            self.render.tool_block(
                disp,
                head,
                S._shown(tool.name, result),
                self.t,
                ok=ok,
                header_printed=True,
                view=view if ok else None,
            )

    def rows(self) -> list[str]:
        return [
            _ANSI.sub("", ln).rstrip()
            for ln in self.tr._compose().splitlines()
            if ln.strip()
        ]

    def opened(self) -> list[str]:
        """Every row with every fold opened."""
        for b in list(self.tr.blocks.values()):
            if b.collapsed:
                self.tr.toggle(b)
        return self.rows()

    def result(self, row: str) -> str:
        """The result field of a drawn row: its last `res_w` cells."""
        from yvsai.ui import fog

        _arg_w, res_w = fog.fields(self.cols)
        padded = row + " " * max(0, self.cols - fog.visible_len(row))
        return fog._cut(padded[::-1], res_w)[::-1].strip()

    def arg(self, row: str, verb: str) -> str:
        """The argument field: after the verb, before the result."""
        from yvsai.ui import fog

        arg_w, _res_w = fog.fields(self.cols)
        body = row.split(verb, 1)[1] if verb and verb in row else row
        return fog._cut(body.lstrip(" "), arg_w).strip()


def memory():
    """A pages memory on its own folders, and the tools over it."""
    from yvsai.store.memory_pages import Memory
    from yvsai.tools.pages_tools import read_tools, write_tools

    d = Path(tempfile.mkdtemp(prefix="yvsai-rows-mem-"))
    mem = Memory(
        global_dir=d / "g",
        project_dir=d / "p",
        index_path=d / "index.db",
        scope="tests",
    )
    tools = {t.name: t for t in write_tools(mem) + read_tools(mem)}
    return mem, tools, lambda: shutil.rmtree(d, ignore_errors=True)
