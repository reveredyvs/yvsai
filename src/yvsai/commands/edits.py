"""What the session did to the disk, and one health check."""

from __future__ import annotations

import difflib
from pathlib import Path

from yvsai.commands import command
from yvsai.ui import render


@command(
    "undo",
    "put the last file the model wrote back as it was",
    group="tools",
)
def cmd_undo(app, arg: str = "") -> None:
    t, R = app.t, render
    from yvsai.core import snapshots

    sid = getattr(app, "_session_id", None)
    if sid is None:
        R.info("nothing to undo — no file has been written this session", t)
        return
    path, what = snapshots.undo_last(sid)
    if what == "nothing":
        R.info("nothing to undo — no file has been written this session", t)
    elif what == "restored":
        R.ok(f"restored {path}", t)
    elif what == "removed":
        R.ok(f"removed {path} — it did not exist before the write", t)
    else:
        R.warn(
            f"could not put {path} back — its earlier bytes were not kept", t
        )


@command(
    "diff",
    "what this session changed on disk, file by file",
    group="tools",
    view=True,
    live=True,
    dialog=True,
)
def cmd_diff(app, arg: str = "") -> None:
    """Every file this session wrote, against its earliest kept state."""
    import yvsai.commands as C

    t, R = app.t, render
    from yvsai.core import snapshots

    sid = getattr(app, "_session_id", None)
    rows = snapshots.changes(sid) if sid is not None else []
    want = (arg or "").strip()
    if want:
        mine = [r for r in rows if _same_path(r[0], want)]
        if not mine:
            R.info(f"no change to {want} this session", t)
            return
        if getattr(app, "screen", None) is None:
            _print_diffs(app, mine)
            return
        C.show_panel(
            app,
            f"diff · {_shown_path(mine[0][0])}",
            C.capture(_print_diffs, app, mine),
        )
        return
    if not rows:
        R.info("nothing changed on disk this session", t)
        return
    if C.open_dialog(app, lambda: _diff_spec(rows)):
        return
    _print_diffs(app, rows)


def _same_path(path: str, want: str) -> bool:
    import os

    if path == want:
        return True
    return os.path.abspath(os.path.expanduser(want)) == path


def _shown_path(path: str) -> str:
    """A path as a row says it: under the working folder relative to it, under
    the home folder from `~`, otherwise whole."""
    p = Path(path)
    try:
        bases = ((Path.cwd(), ""), (Path.home(), "~/"))
    except (OSError, RuntimeError):  # a working folder deleted under us
        return path
    for base, lead in bases:
        try:
            return lead + str(p.relative_to(base))
        except ValueError:
            continue
    return path


def _diff_of(path: str, before: bytes | None, kept: bool) -> dict:
    """One path's change: `said` where there is no diff to show (too large,
    binary, gone again, unchanged), else the unified diff's lines with whether
    the file was new or is gone."""
    p = Path(path)
    try:
        now = p.read_bytes() if p.is_file() else None
    except OSError:
        now = None
    out = {"said": "", "lines": [], "new": before is None, "gone": now is None}
    if not kept:
        out["said"] = "changed — too large to diff"
        return out
    if before is None and now is None:
        out["said"] = "created, then removed"
        return out
    try:
        a = (before or b"").decode()
        b = (now or b"").decode()
    except UnicodeDecodeError:
        out["said"] = "binary — changed"
        return out
    out["lines"] = list(
        difflib.unified_diff(
            a.splitlines(),
            b.splitlines(),
            "before",
            "now",
            lineterm="",
            n=2,
        )
    )[2:]
    if not out["lines"]:
        out["said"] = "written, and identical now"
    return out


def _summary(d: dict) -> str:
    """What a row says of its file: `+3 −1`, `new file · +12`."""
    if d["said"]:
        return d["said"]
    adds = sum(1 for ln in d["lines"] if ln.startswith("+"))
    dels = sum(1 for ln in d["lines"] if ln.startswith("-"))
    if d["new"]:
        return f"new file · +{adds}"
    if d["gone"]:
        return f"removed · −{dels}"
    return f"+{adds} −{dels}"


def _lines(n: int) -> str:
    return f"{n} line{'' if n == 1 else 's'}"


def _in_words(d: dict) -> str:
    if d["said"]:
        return d["said"][:1].upper() + d["said"][1:] + "."
    adds = sum(1 for ln in d["lines"] if ln.startswith("+"))
    dels = sum(1 for ln in d["lines"] if ln.startswith("-"))
    if d["new"]:
        return f"A new file of {_lines(adds)}."
    if d["gone"]:
        return f"Removed; it had {_lines(dels)}."
    return f"{_lines(adds)} added and {dels} taken out."


def _diff_spec(rows):
    """The files this session wrote, each with what changed; Enter opens its
    diff."""
    from yvsai.ui import dialog as D

    items = []
    for path, before, kept in rows:
        d = _diff_of(path, before, kept)
        shown = D.one_line(_shown_path(path))
        said = _summary(d)
        items.append(
            D.Row(
                path,
                shown,
                D.ACTION,
                help=_in_words(d),
                tail=said,
                page=lambda p=path, s=shown, d=d, said=said: _diff_page(
                    p, s, d, said
                ),
                words=path,
            )
        )
    n = len(items)
    return D.Spec(
        "Changes",
        [("", items)],
        about="What this session wrote, against each file's earliest kept "
        "state. /undo puts the last one back.",
        subtitle=f"{n} file{'' if n == 1 else 's'} changed this session",
        placeholder="Search files…",
    )


def _diff_page(path: str, shown: str, d: dict, said: str):
    from yvsai.ui import dialog as D

    rows = []
    if d["lines"]:
        rows.append(
            D.Row(
                "whole",
                "Show the whole diff",
                D.ACTION,
                help="This file's whole diff in a panel you can scroll.",
                line=lambda _v, p=path: f"/diff {p}",
                closes=True,
            )
        )
    rows.append(D.back_row())
    return D.Page(
        D.DETAIL,
        shown,
        facts=[("Path", D.one_line(path)), ("Change", _in_words(d))],
        code=[_code_line(ln) for ln in d["lines"][:200]],
        tabs=[("", rows)],
    )


def _code_line(line: str) -> str:
    """One line of the diff as a detail page draws it."""
    from yvsai.ui import dialog as D

    if line.startswith(" "):
        line = "·" + line[1:]
    return D.one_line(line)


def _print_diffs(app, rows) -> None:
    t, R = app.t, render
    for path, before, kept in rows:
        R.console().print(f"  [{t.accent}]{R.esc(path)}[/]")
        d = _diff_of(path, before, kept)
        if d["said"]:
            R.console().print(f"  [{t.muted}]  {d['said']}[/]")
            continue
        lines = d["lines"]
        for ln in lines:
            style = (
                t.diff_added
                if ln.startswith("+")
                else t.diff_removed
                if ln.startswith("-")
                else t.muted
            )
            R.console().print(f"  [{style}]{R.esc(ln)}[/]", no_wrap=True)


@command(
    "edit",
    "put your last message back in the composer, to change and resend",
    group="session",
    live=True,
)
def cmd_edit(app, arg: str = "") -> None:
    t, R = app.t, render
    from yvsai.core import provenance

    screen = getattr(app, "screen", None)
    if screen is None:
        R.error("no composer here — /edit needs the terminal", t)
        return
    last = ""
    for m in reversed(getattr(app, "history", []) or []):
        if m.role != "user" or not isinstance(m.content, str):
            continue
        said = provenance.strip(m.content).strip()
        # A harness note arrives with role=user and is not yours to
        # resend.
        if provenance.is_harness_text(said):
            continue
        last = said
        break
    if not last:
        R.info("nothing to edit — you have not sent a message yet", t)
        return
    screen.input.buffer.text = last
    screen.input.buffer.cursor_position = len(last)
    R.info(
        "your last message is in the composer — change it and press Enter", t
    )


@command(
    "health",
    "the server, the provider, the keys, MCP and the sandbox, checked at once",
    group="system",
    view=True,
)
def cmd_health(app, arg: str = "") -> None:
    t, R = app.t, render

    def row(ok, name, detail):
        mark = "✓" if ok is True else "✗" if ok is False else "◦"
        R.console().print(
            f"  {mark} [{t.accent}]{name:<10}[/] [{t.muted}]{R.esc(detail)}[/]"
        )

    srv = getattr(app, "srv", None)
    try:
        up = bool(srv and srv.health(timeout=1.0))
    except Exception:  # noqa: BLE001
        up = False
    row(
        up if up else None,
        "server",
        "llama-server answering" if up else "no local server running",
    )

    from yvsai.backend import providers as prov

    remote = getattr(app, "remote", None)
    if remote is not None:
        try:
            ok, msg = prov.Providers.test(remote, timeout=10)
        except Exception as e:  # noqa: BLE001
            ok, msg = False, str(e)[:80]
        row(ok, "provider", f"{remote.name} · {msg}")
    else:
        row(None, "provider", "none active — local model or none")
    names = list(getattr(prov.providers, "items", {}) or {})
    if names:
        missing = [n for n in names if not prov.providers.items[n].key()]
        row(
            not missing,
            "keys",
            f"{len(names) - len(missing)} of {len(names)} providers have a key"
            + (f" — missing: {', '.join(missing)}" if missing else ""),
        )
    else:
        row(None, "keys", "no hosted providers configured")

    try:
        from yvsai.mcp.manager import manager

        servers = list(manager.servers.values())
        live = [s for s in servers if s.connected()]
        off = [s for s in servers if s.spec.disabled]
        broken = [s for s in servers if s.error and not s.spec.disabled]
        detail = (
            (
                f"{len(live)} of {len(servers)} connected"
                + (f" · {len(off)} off" if off else "")
                + (
                    f" · failing: {', '.join(s.spec.name for s in broken)}"
                    if broken
                    else ""
                )
            )
            if servers
            else "no servers configured"
        )
        row(None if not servers else not broken, "mcp", detail)
    except Exception as e:  # noqa: BLE001
        row(False, "mcp", str(e)[:80])

    try:
        from yvsai.core import sandbox

        mode = str((getattr(app, "settings", {}) or {}).get("sandbox", "off"))
        avail = sandbox.available()
        row(
            None if mode == "off" else avail,
            "sandbox",
            f"{mode}"
            + ("" if avail else " · Landlock unavailable on this kernel"),
        )
    except Exception as e:  # noqa: BLE001
        row(False, "sandbox", str(e)[:80])

    try:
        from yvsai.core.telegram import glue

        tg = glue.attached(app)
    except Exception:  # noqa: BLE001
        tg = False
    row(
        None,
        "phone",
        "attached to the phone daemon" if tg else "telegram bridge off",
    )
