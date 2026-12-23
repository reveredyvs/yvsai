"""What Enter (or a click) does on a row of the side column."""

from __future__ import annotations

# A head's action, by section: a line, or a view by name.
_HEAD = {
    "goal": ("line", "/goal"),
    "todo": ("view", "todo"),
    "agents": ("line", "/agents"),
    "workflows": ("line", "/workflows"),
    "files": ("line", "/diff"),
    "window": ("line", "/context"),
    "kit": ("line", "/mcp"),
    "unasked": ("view", "unasked"),
    "memory": ("line", "/memory"),
    "git": ("line", "/diff"),
    "monitors": ("line", "/jobs"),
    "jobs": ("line", "/jobs"),
    "here": ("line", "/agents"),
    "next": ("line", "/cron"),
}

# A server that wants something, by what it wants.
_SERVER = {
    "sign in": "/mcp login {}",
    "a wider sign-in": "/mcp login {}",
    "a token": "/mcp token {}",
    "failed": "/mcp logs {}",
}

_SAFE = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.:@/"
)


def _word(name: str) -> str | None:
    """`name` where it can stand as one argument of a typed line, else None: a
    server's or a page's name comes from a file somebody else may have written,
    and a line is run as typed."""
    name = str(name or "")
    if name and all(c in _SAFE for c in name) and len(name) <= 120:
        return name
    return None


def resolve(side, hit) -> tuple[str, str] | None:
    """("line", text), ("view", name) or ("watch", key) for a hit, or None
    where the row does nothing."""
    section, key = hit
    if not key:
        return _HEAD.get(section)
    kind, _, name = key.partition(":")
    snap = side.snap
    if section == "todo":
        return ("view", "todo")
    if section == "agents" and kind == "agent":
        return ("watch", key)
    if section == "workflows" and kind == "run":
        return ("watch", key)
    if section == "workflows" and key == "available":
        return ("line", "/workflows")
    if section == "files" and kind == "file":
        return ("view", key)
    if section == "kit":
        if key == "servers":
            return ("line", "/mcp")
        if key == "skills":
            return ("line", "/skills")
        if key == "plugins":
            return ("line", "/plugin")
        if kind == "server":
            servers = (snap.kit.servers if snap.kit else snap.servers) or []
            s = next((x for x in servers if x.name == name), None)
            word = _word(name)
            if s is None or word is None:
                return ("line", "/mcp")
            return ("line", _SERVER.get(s.needs, "/mcp logs {}").format(word))
        if kind == "plugin" and (word := _word(name)):
            return ("line", f"/plugin info {word}")
    if section == "memory" and kind == "page" and (word := _word(name)):
        return ("line", f"/memory view {word}")
    if section in ("jobs", "monitors"):
        return ("line", "/jobs")
    if section == "here":
        return ("line", "/agents")
    if section == "next":
        return ("line", "/cron")
    return _HEAD.get(section)


def act(side, hit) -> None:
    got = resolve(side, hit)
    if got is None:
        return
    kind, what = got
    app = side.app
    if app is None:
        return
    if kind == "line":
        _submit(app, what)
    elif kind == "view":
        _view(side, app, what)
    elif kind == "watch":
        opener = getattr(side, "open_watch", None)
        if callable(opener):
            opener(what)
        else:
            _submit(app, "/agents")


def _submit(app, line: str) -> None:
    from yvsai import commands

    def direct():
        fn = getattr(app, "cmd", None)
        if callable(fn):
            fn(line)

    commands.submit(app, line, direct)


def _view(side, app, what: str) -> None:
    from yvsai import commands
    from yvsai.ui.sidebar import _flat

    snap = side.snap
    if what == "todo":
        from yvsai.core.todo import _MARK

        lines = [
            f"{i.lead}{_MARK.get(i.state, '▫')} {_flat(i.text)}"
            for i in snap.todos
        ] or ["(nothing in the list)"]
        commands.show_panel(app, "Todo", lines)
    elif what == "unasked":
        u = snap.unasked
        if u is None:
            return
        from yvsai.ui.side_sections import route_words

        lines = [
            f"{u.total} calls ran with nobody asked · "
            f"{u.acts} acts · {u.reads} reads",
            "  " + " · ".join(f"{route_words(r)} {n}" for r, n in u.by_route),
            "",
        ]
        for r in u.rows:
            kind = "acts " if r.acts else "reads"
            lines.append(
                f"{kind}  {_flat(r.tool):<12} {route_words(r.route):<14} "
                f"{_flat(r.by)}"
            )
            if r.row:
                lines.append(f"       {_flat(r.row)}")
        commands.show_panel(app, f"Unasked  {u.total}", lines)
    elif what.startswith("file:"):
        _file_diff(app, what[5:])


def _file_diff(app, path: str) -> None:
    from yvsai import commands
    from yvsai.core import session_files

    lines = session_files.diff_lines(path)
    from yvsai.ui.sidebar import _flat

    commands.show_panel(app, f"Changes  {_flat(path)}", lines)
