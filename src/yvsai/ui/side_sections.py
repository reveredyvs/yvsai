"""Each builder reads the snapshot and nothing else and answers a `_Rows`,
empty where the section has nothing to say. Every string from outside this
program (a path, a server's name, a peer's, a page's, an agent's `doing`) goes
through `_flat` first, and every row is cropped in cells by the column.
"""

from __future__ import annotations

import os

from yvsai.ui.sidebar import (
    Kit,
    _tag,
    _ago,
    _beside,
    _cells,
    _flat,
    _Rows,
    _short,
    _spread,
)

# How many files the Files section draws; the rest are counted.
FILES_DRAWN = 8
# Page and skill names a section lists before the rest are left to `/memory`.
NAMES_DRAWN = 4

# A part of a cell, by eighths.
_EIGHTHS = " ▏▎▍▌▋▊▉"

# A route, in the words the user would use for it.
_ROUTE = {
    "yolo": "yolo",
    "session": "this session",
    "always": "always allowed",
    "plan_read": "plan reads",
    "safelist": "safelist",
}


def route_words(route: str) -> str:
    if route.startswith("skill:"):
        return f"skill {_flat(route[6:])}".strip()
    if route.startswith("plugin:"):
        return f"plugin {_flat(route[7:])}".strip()
    return _ROUTE.get(route, _flat(route) or "other")


def _until(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 3600:
        return f"in {max(1, s // 60)}m"
    if s < 86400:
        return f"in {s // 3600}h"
    return f"in {s // 86400}d"


def _name(path: str) -> str:
    """A file's own name, with its folder where there is one."""
    p = _flat(path)
    base = os.path.basename(p) or p
    parent = os.path.basename(os.path.dirname(p))
    return f"{parent}/{base}" if parent else base


def agent_detail(side, t, a, room, now) -> list:
    """The rows under an agent of the tree: what it is doing, in its own words,
    while it works (`doing`, off its trace)."""
    if a.state not in ("starting", "working", "idle") or not a.doing:
        return []
    lead = "     " + "  " * max(0, a.depth - 1)
    return [[(t.muted, lead + "↳ "), (t.muted, _flat(a.doing))]]


def agent_spent(a) -> str:
    """`18 calls · 41k` once the tree reader has read its trace."""
    if not a.calls:
        return ""
    s = f"{a.calls} call{'s' if a.calls != 1 else ''}"
    if a.tokens:
        s += f" · {_short(a.tokens)}"
    return s


def available_rows(side, t, room) -> _Rows:
    names = side.snap.flows_available
    if not names:
        return _Rows()
    rows = _Rows([side._head(t, "⇶", "Workflows")])
    said = ", ".join(_flat(n) for n in names[:3])
    if len(names) > 3:
        said += ", …"
    rows.append(
        _tag(
            [(t.text, f"   {len(names)} available"), (t.muted, f" · {said}")],
            "workflows",
            "available",
        )
    )
    return rows


def file_rows(side, t, room) -> _Rows:
    got = side.snap.files
    if not got:
        return _Rows()
    rows_in, n, adds, dels = got
    if not n:
        return _Rows()
    rows = _Rows([side._head(t, "✎", "Files", f"{n} · +{adds} −{dels}")])
    for c in rows_in[:FILES_DRAWN]:
        if c.state in ("", "new") and c.adds is not None:
            right = [
                (t.ok, f"+{c.adds}"),
                (t.muted, " "),
                (t.error, f"−{c.dels}"),
            ]
            if c.state == "new":
                right = [(t.muted, "new ")] + right
        else:
            right = [(t.error if c.state == "deleted" else t.muted, c.state)]
        rows.append(
            _tag(
                _spread(t, [(t.text, "   " + _name(c.path))], right, room),
                "files",
                f"file:{c.path}",
            )
        )
    more = n - min(len(rows_in), FILES_DRAWN)
    if more > 0:
        rows.append([(t.muted, f"   +{more} more")])
    return rows


def window_rows(side, t, room) -> _Rows:
    w = side.snap.window
    fog = side.snap.fog
    if w is None:
        if fog is None or not fog[1]:
            return _Rows()
        pct, used, window = fog
        compact_at, head = 0, f"{_short(used)} of {_short(window)}"
    else:
        if not w.used:
            return _Rows()
        used, window, compact_at = w.used, w.window, w.compact_at
        pct = round(100 * used / window) if window else 0
        head = (
            f"{_short(used)} of {_short(window)}" if window else _short(used)
        )
        if w.cache_pct is not None:
            head += f" · cache {w.cache_pct}%"
    from yvsai.ui.theme import ctx_mark

    rows = _Rows([side._head(t, ctx_mark(pct), "Window", head)])
    n = max(4, room - 5)
    fx = getattr(side, "_fx", None)
    frac = fx.bars.get("window") if fx is not None else None
    if frac is None:
        frac = pct / 100
    frac = max(0.0, min(1.0, frac))
    full = min(n, int(n * frac))
    part = int((n * frac - full) * 8) if full < n else 0
    style = (
        t.error
        if compact_at and pct >= compact_at
        else t.warn
        if pct >= 60
        else t.primary
    )
    cells = [(style, "█")] * full
    if part:
        cells.append((style, _EIGHTHS[part]))
    cells += [(t.border, "░")] * (n - len(cells))
    if compact_at and 0 < compact_at < 100:
        at = min(n - 1, round(n * compact_at / 100))
        cells[at] = (t.warn, "┊")
    bar = [(t.muted, "   ")]
    for s, ch in cells:
        if bar and bar[-1][0] == s:
            bar[-1] = (s, bar[-1][1] + ch)
        else:
            bar.append((s, ch))
    rows.append(bar)
    if w is not None:
        parts = [
            (k, v)
            for k, v in (
                ("talk", w.talk),
                ("tools", w.tools),
                ("prompt", w.prompt),
            )
            if v
        ]
        if parts:
            rows.append(
                [
                    (
                        t.muted,
                        "   "
                        + " · ".join(f"{k} {_short(v)}" for k, v in parts),
                    )
                ]
            )
        tail = []
        if compact_at and window:
            tail.append(f"compacts at {_short(window * compact_at // 100)}")
        if w.last_delta:
            sign = "+" if w.last_delta > 0 else "−"
            tail.append(f"last turn {sign}{_short(abs(w.last_delta))}")
        if tail:
            rows.append([(t.muted, "   " + " · ".join(tail))])
    return rows


def kit_rows(side, t, room) -> _Rows:
    kit = side.snap.kit
    if kit is None:
        if not side.snap.servers:
            return _Rows()
        kit = Kit(servers=side.snap.servers)
    if not (kit.servers or kit.skills_total or kit.plugins):
        return _Rows()
    rows = _Rows([side._head(t, "⚙", "Kit")])
    # The servers that are fine share rows; one that wants something gets a
    # row saying what, in today's words.
    line: list = []
    used = 3
    for s in [s for s in kit.servers if s.up and not s.needs]:
        cell = f"✓ {_flat(s.name)}"
        w = _cells(cell) + 2
        if line and used + w > room:
            rows.append(_tag(line, "kit", "servers"))
            line, used = [], 3
        line += [(t.muted, "   " if not line else "  "), (t.ok, "✓ ")]
        line.append((t.text, _flat(s.name)))
        used += w
    if line:
        rows.append(_tag(line, "kit", "servers"))
    for s in [s for s in kit.servers if s.needs or not s.up]:
        how = {
            "sign in": "sign in: /mcp login",
            "a wider sign-in": "sign in again: /mcp login",
            "a token": "token: /mcp token",
            "failed": "failed · /mcp logs",
        }.get(s.needs, "not connected")
        mark = "✗" if s.needs == "failed" else "⊘"
        rows.append(
            _tag(
                [
                    (t.error if mark == "✗" else t.warn, f"   {mark} "),
                    (t.text, _flat(s.name)),
                    (t.muted, f"  {how}"),
                ],
                "kit",
                f"server:{s.name}",
            )
        )
    if kit.skills_total:
        row = [(t.text, f"   {kit.skills_total} skills")]
        if kit.skills_used:
            names = ", ".join(_flat(n) for n in kit.skills_used[:NAMES_DRAWN])
            row.append((t.muted, f" · used {names}"))
        rows.append(_tag(row, "kit", "skills"))
    if kit.plugins:
        hooks = sum(p.hooks for p in kit.plugins)
        mons = sum(p.monitors for p in kit.plugins)
        lsp = sum(p.lsp for p in kit.plugins)
        n = len(kit.plugins)
        said = [f"{n} plugin{'s' if n != 1 else ''}"]
        for k, v in (
            ("hook", hooks),
            ("monitor", mons),
            ("language server", lsp),
        ):
            if v:
                said.append(f"{v} {k}{'s' if v != 1 else ''}")
        rows.append(
            _tag(
                [
                    (t.text, "   " + said[0]),
                    (t.muted, "".join(f" · {x}" for x in said[1:])),
                ],
                "kit",
                "plugins",
            )
        )
        for p in kit.plugins:
            if p.problem:
                rows.append(
                    _tag(
                        [
                            (t.warn, "   ⊘ "),
                            (t.text, _flat(p.name)),
                            (t.muted, f"  {_flat(p.problem)}"),
                        ],
                        "kit",
                        f"plugin:{p.name}",
                    )
                )
    return rows


def unasked_rows(side, t, room) -> _Rows:
    u = side.snap.unasked
    if u is None or not u.total:
        return _Rows()
    rows = _Rows(
        [
            side._head(
                t,
                "⧫",
                "Unasked",
                f"{u.total} call{'s' if u.total != 1 else ''} ran unasked",
            )
        ]
    )
    rows.append(
        [
            (t.warn if u.acts else t.muted, f"   {u.acts} acts"),
            (t.muted, f" · {u.reads} reads"),
        ]
    )
    if u.by_route:
        rows.append(
            [
                (
                    t.muted,
                    "   "
                    + " · ".join(
                        f"{route_words(r)} {n}" for r, n in u.by_route[:3]
                    ),
                )
            ]
        )
    return rows


def memory_rows(side, t, room) -> _Rows:
    recalled, saved = side.snap.memory
    if not recalled and not saved:
        return _Rows()
    rows = _Rows(
        [
            side._head(
                t,
                "✦",
                "Memory",
                f"recalled {len(recalled)} · saved {len(saved)}",
            )
        ]
    )
    names = []
    for n in saved + recalled:
        if n not in names:
            names.append(n)
    for n in names[:NAMES_DRAWN]:
        mark = "✎ " if n in saved else "· "
        rows.append(
            _tag(
                [(t.muted, f"   {mark}"), (t.text, _flat(n))],
                "memory",
                f"page:{n}",
            )
        )
    return rows


def git_rows(side, t, room) -> _Rows:
    g = side.snap.git
    if g is None:
        return _Rows()
    dirty, ahead, behind = g
    if not (dirty or ahead or behind):
        said = "clean"
    else:
        said = f"{dirty} uncommitted · ↑{ahead} ↓{behind}"
    return _Rows([side._head(t, "⎇", "Git", said)])


def here_rows(side, t, room) -> _Rows:
    peers = side.snap.here
    if not peers:
        return _Rows()
    rows = _Rows([side._head(t, "⌾", "Here")])
    for p in peers:
        right = "working" if p.working else "idle"
        if p.file:
            right += f" · {os.path.basename(_flat(p.file))}"
        rows.append(
            _tag(
                _spread(
                    t,
                    [(t.text, "   " + _flat(p.name))],
                    [(t.warn if p.working else t.muted, right)],
                    room,
                ),
                "here",
                f"peer:{p.name}",
            )
        )
    return rows


def next_rows(side, t, room, now) -> _Rows:
    nxt = side.snap.nxt
    if not nxt:
        return _Rows()
    rows = _Rows([side._head(t, "◷", "Next")])
    for u in nxt:
        rows.append(
            _tag(
                _beside(
                    [(t.text, "   " + _flat(u.what))],
                    [(t.muted, _until(u.at - now))],
                    room,
                ),
                "next",
                f"task:{u.what}",
            )
        )
    return rows


def last_turn_rows(side, t, room) -> _Rows:
    lt = side.snap.last_turn
    if lt is None or side.snap.busy:
        return _Rows()
    rows = _Rows(
        [
            [
                (
                    t.muted,
                    f"   last turn {lt.calls} call{'s' if lt.calls != 1 else ''} · {_ago(lt.seconds)}",
                )
            ]
        ]
    )
    if lt.tokens:
        rows.append([(t.muted, f"   {_short(lt.tokens)} tokens")])
    return rows
