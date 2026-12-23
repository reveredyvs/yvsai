"""The bot's navigation and pages."""

from __future__ import annotations

import hashlib
import json
import os

from yvsai.core.telegram import cards as c
from yvsai.core.telegram import topics

# label -> page. The rows are the on-screen layout; the map is the lookup.
NAV_ROWS = [
    ["◉ Status", "⟳ Loop", "⚙ Jobs"],
    ["⧉ Terminals", "⛁ Agents", "◈ Model"],
    ["◐ Mode", "⏻ Bridge", "⌂ Repos"],
]
NAV = {
    "◉ Status": "status",
    "⟳ Loop": "loop",
    "⚙ Jobs": "jobs",
    "⧉ Terminals": "terminals",
    "⛁ Agents": "agents",
    "◈ Model": "model",
    "◐ Mode": "mode",
    "⏻ Bridge": "bridge",
    "⌂ Repos": "repos",
}


def nav_keyboard() -> dict:
    return c.reply_keyboard(NAV_ROWS)


def page_for(text: str) -> str | None:
    """The page a reply-keyboard tap opens, or None if this is not a nav label."""
    return NAV.get((text or "").strip())


# -- pages ------------------------------------------------------------------


SAVED_NOTE = "<i>the saved state — no session is running.</i>"


def render(
    page: str, snap: dict, saved: bool = False
) -> tuple[str, dict | None]:
    """(HTML text, reply_markup or None) for a page."""
    fn = _PAGES.get(page, _stub)
    text, kb = fn(snap)
    if saved:
        text = f"{text}\n{SAVED_NOTE}"
    return text, kb


def _status(snap: dict) -> tuple[str, dict | None]:
    loop = snap.get("loop")
    jobs = snap.get("jobs") or {}
    lines = [
        f"{c.BOT} <b>yvs</b>",
        f"model    <code>{c.esc(snap.get('model') or '—')}</code>",
        f"context  {snap.get('context_pct', 0)}%",
    ]
    if loop and loop.get("active"):
        lines.append(
            f"loop     turn {loop.get('turn', 0)} · "
            f"{c.esc(loop.get('goal') or '')}"
        )
    else:
        lines.append("loop     —")
    lines.append(f"jobs     {jobs.get('running', 0)} running")
    lines.append(f"agents   {(snap.get('agents') or {}).get('count', 0)}")
    lines.append(f"mode     {c.esc(snap.get('mode') or 'message')}")
    return "\n".join(lines), None


def _loop(snap: dict) -> tuple[str, dict | None]:
    loop = snap.get("loop")
    if not (loop and loop.get("active")):
        return (
            f"{c.BOT} <b>loop</b>\nnot running.\n"
            "start one at the terminal with /loop.",
            None,
        )
    text = (
        f"{c.BOT} <b>loop</b> · turn {loop.get('turn', 0)}\n"
        f"goal  {c.esc(loop.get('goal') or '')}"
    )
    kb = c.inline([[(f"{c.STOP} Stop", c.cb("act", "loopstop"))]])
    return text, kb


def _jobs(snap: dict) -> tuple[str, dict | None]:
    jobs = snap.get("jobs_list") or []
    lines = [f"{c.BOT} <b>jobs</b>"]
    if not jobs:
        lines.append("none.")
    for j in jobs[:12]:
        mark = c.DONE if j.get("done") else c.WORKING
        tail = ""
        if j.get("done") and j.get("exit") is not None:
            tail = f" · exit {j['exit']}"
        lines.append(
            f"{mark} <code>{c.esc(j.get('cmd', ''))[:44]}</code>{tail}"
        )
    return "\n".join(lines), None


def _agents(snap: dict) -> tuple[str, dict | None]:
    agents = snap.get("agents_list") or []
    lines = [f"{c.BOT} <b>agents</b>"]
    if not agents:
        lines.append("no children.")
    for a in agents[:12]:
        lines.append(
            f"• {c.esc(a.get('goal', ''))[:48]} — {c.esc(a.get('state', ''))}"
        )
    return "\n".join(lines), None


def _model(snap: dict) -> tuple[str, dict | None]:
    models = snap.get("used_models") or []
    cur = snap.get("model")
    lines = [f"{c.BOT} <b>model</b>", f"now  <code>{c.esc(cur or '—')}</code>"]
    if not models:
        lines.append("no history yet — switch at the terminal with /model.")
        return "\n".join(lines), None
    key = models_key(models)
    rows = []
    for i, m in enumerate(models[:8]):
        here = m == cur
        data = c.cb("act", f"model:{i}:{key}")
        rows.append([(f"◆ {m}" if here else m, data)])
    return "\n".join(lines), c.inline(rows)


def models_key(models) -> str:
    drawn = json.dumps([str(m) for m in list(models)[:8]])
    return hashlib.sha256(drawn.encode()).hexdigest()[:8]


def _mode(snap: dict) -> tuple[str, dict | None]:
    watch = bool(snap.get("watch"))
    if watch:
        now, note, label, to = (
            "watch",
            "every reply here is mirrored to your phone.",
            f"{c.STOP} Watch off",
            "watch:off",
        )
    else:
        now, note, label, to = (
            "message",
            "you get a reply when the model sends one to your phone.",
            "◉ Watch on",
            "watch:on",
        )
    kb = c.inline([[(label, c.cb("act", to))]])
    return f"{c.BOT} <b>mode</b>\nnow  {c.esc(now)}\n{c.esc(note)}", kb


def _bridge(snap: dict) -> tuple[str, dict | None]:
    kb = c.inline([[(f"{c.STOP} Turn off", c.cb("act", "bridgeoff"))]])
    return f"{c.BOT} <b>bridge</b>\non — paired.", kb


def _terminals(snap: dict) -> tuple[str, dict | None]:
    """Every open conversation: its title, its folder, running or idle."""
    convs = snap.get("conversations") or []
    bot = str(snap.get("bot") or "")
    lines = [f"{c.BOT} <b>terminals</b>"]
    if not convs:
        return "\n".join(lines + ["none open."]), None
    rows = []
    for conv in convs[:12]:
        folder = str(conv.get("folder") or "").rstrip("/")
        name = str(conv.get("title") or folder.rsplit("/", 1)[-1] or "—")
        state = "running" if conv.get("running") else "idle"
        thread = conv.get("thread")
        if thread and bot:
            href = c.esc(topics.link(bot, int(thread)))
            shown = f'<a href="{href}">{c.esc(name[:48])}</a>'
        else:
            shown = c.esc(name[:48])
            uuid = str(conv.get("uuid") or "")
            if uuid:
                rows.append([(f"open {name[:32]}", c.cb("t", "open", uuid))])
        lines.append(f"• {shown} · <code>{c.esc(folder)}</code> · {state}")
    return "\n".join(lines), (c.inline(rows) if rows else None)


REPOS_SHOWN = 10


def repos_key(folders) -> str:
    drawn = json.dumps([str(f) for f in list(folders)[:REPOS_SHOWN]])
    return hashlib.sha256(drawn.encode()).hexdigest()[:8]


def folder_label(folder: str, width: int = 40) -> str:
    """A folder as a button says it: the home folder as `~`, and a long path
    kept by its end, which is the part that names the repository."""
    home = os.path.expanduser("~").rstrip("/")
    f = str(folder).rstrip("/") or "/"
    if home and (f == home or f.startswith(home + "/")):
        f = "~" + f[len(home) :]
    if len(f) > width:
        f = "…" + f[-(width - 1) :]
    return f


def _repos(snap: dict) -> tuple[str, dict | None]:
    """The folders a conversation can work in: recent ones first."""
    folders = [str(f) for f in (snap.get("folders") or [])][:REPOS_SHOWN]
    now = str(snap.get("now") or "")
    lines = [f"{c.BOT} <b>repos</b>"]
    if now:
        lines.append(f"now  <code>{c.esc(folder_label(now, 64))}</code>")
        lines.append(
            "tap a folder to move this conversation there, or send "
            "/repo &lt;path&gt;."
        )
    else:
        lines.append(
            "tap a folder to start a conversation there, or send "
            "/repo &lt;path&gt;."
        )
    key = repos_key(folders)
    rows = []
    for i, f in enumerate(folders):
        here = bool(now) and f.rstrip("/") == now.rstrip("/")
        label = folder_label(f)
        rows.append([(f"◆ {label}" if here else label, c.cb("r", i, key))])
    return "\n".join(lines), (c.inline(rows) if rows else None)


def _stub(snap: dict) -> tuple[str, dict | None]:
    return f"{c.BOT} this page is coming soon.", None


_PAGES = {
    "status": _status,
    "loop": _loop,
    "jobs": _jobs,
    "agents": _agents,
    "model": _model,
    "mode": _mode,
    "bridge": _bridge,
    "terminals": _terminals,
    "repos": _repos,
}


# -- questions --------------------------------------------------------------


def ask_card(state: dict) -> tuple[str, dict]:
    """Render the question card: the one being looked at, its options, and the
    row that moves between them."""
    qs, ans, idx = state["qs"], state["ans"], state["idx"]
    token, n = state["token"], len(qs)
    q = qs[idx]
    head = f"❓ <b>{c.esc(q.header)}</b>" if q.header else "❓"
    if n > 1:
        done = sum(1 for a in ans if a)
        head += f"  <i>({idx + 1}/{n} · {done} answered)</i>"
    lines = [head, c.esc(q.question)]

    rows = []
    mine = ans[idx]
    if q.kind == "text":
        lines.append("")
        lines.append("<i>reply with your answer</i>")
        if mine and mine[1]:
            lines.append(f"you said: <b>{c.esc(mine[1])}</b>")
    else:
        chosen = set(mine[0]) if mine else set()
        for i, opt in enumerate(q.rows()):
            mark = "◆ " if opt.label in chosen else ""
            rows.append(
                [
                    (
                        f"{mark}{opt.label}"[:48],
                        c.cb("act", f"ask:{token}:{idx}:{i}"),
                    )
                ]
            )
        if mine and mine[1]:
            lines.append(f"you said: <b>{c.esc(mine[1])}</b>")

    if n > 1:
        nav = []
        if idx > 0:
            nav.append(
                (f"{c.BACK} back", c.cb("act", f"askmv:{token}:{idx - 1}"))
            )
        if idx < n - 1:
            nav.append(("next →", c.cb("act", f"askmv:{token}:{idx + 1}")))
        if nav:
            rows.append(nav)
        left = n - sum(1 for a in ans if a)
        label = "✅ send" if not left else f"✅ send ({left} unanswered)"
        rows.append([(label, c.cb("act", f"askdone:{token}"))])
    return "\n".join(lines), c.inline(rows)


def ask_summary(state: dict) -> str:
    """What the card becomes once answered."""
    qs, ans = state["qs"], state["ans"]
    out = ["❓ <b>answered</b>"]
    for q, a in zip(qs, ans, strict=False):
        said = ""
        if a:
            said = ", ".join(a[0]) or a[1]
        out.append(f"• {c.esc(q.question)[:60]} — <b>{c.esc(said or '—')}</b>")
    return "\n".join(out)
