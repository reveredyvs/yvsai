"""/memory: the human view over the pages store."""

from __future__ import annotations

from yvsai.commands import command
from yvsai.core import changes, identity
from yvsai.ui import render
from yvsai.ui.palette import Item


@command(
    "memory",
    "the pages the model remembers, and what is held for approval",
    group="memory",
    choices=lambda _app: [
        Item("list", hint="what is kept"),
        Item("view", hint="read one in full", prompt="page name"),
        Item("pin", hint="keep in the prompt", prompt="page name"),
        Item("forget", hint="drop one", prompt="page name"),
        Item("sweep", hint="run decay now"),
        Item("approve", hint="apply held writes"),
    ],
    verbs={
        "list": "every page that is kept, grouped by kind, as a panel",
        "view": "read one page in full, its reasoning and how to apply it",
        "pin": "keep a page in the prompt in full, on every request",
        "unpin": "take a pinned page out of the prompt again",
        "forget": "delete a page for good, its versions included",
        "sweep": "run the decay sweep now and hide the pages gone cold",
        "pending": "the writes held for your approval, with their text",
        "approve": "apply the held writes so they reach the store and the prompt",
        "reject": "drop the held writes, or one by its number; nothing is "
        "written",
    },
    verb_aliases={"view": ("show",)},
    confirm=["approve", "forget", "reject"],
    view=True,
    lists=("list", "view", "pending"),
    live=True,
    dialog=True,
)
def cmd_memory(app, arg: str = ""):
    t, R = app.t, render
    mem = getattr(app, "pages_mem", None)
    if mem is None:
        R.info("memory is off (or unavailable) — /set pages_memory on", t)
        return

    verb, _, rest = arg.strip().partition(" ")
    rest = rest.strip()

    import yvsai.commands as C

    if not verb and C.open_dialog(app, lambda: _memory_spec(mem)):
        return
    if verb in ("", "list", "show"):
        _list(app, mem)
    elif verb == "view":
        _view(app, mem, rest)
    elif verb == "pin":
        _pin(app, mem, rest, on=True)
    elif verb == "unpin":
        _pin(app, mem, rest, on=False)
    elif verb == "forget":
        _forget(app, mem, rest)
    elif verb == "sweep":
        _sweep(app, mem)
    elif verb in ("approve", "pending"):
        _approve(app, mem, rest, list_only=(verb == "pending"))
    elif verb == "reject":
        _reject(app, rest)
    else:
        R.error(f"unknown: {verb!r} — try list/view/pin/forget/sweep", t)


# The kinds, in the order their weight puts them, and the word each tab says:
# `user` is the one kind whose name is not what it holds.
_KIND_TABS = ("feedback", "user", "project", "reference")
_KIND_WORDS = {"user": "about you"}


def _kind_word(kind: str) -> str:
    return _KIND_WORDS.get(kind, kind)


def _memory_spec(mem):
    """The pages by kind, a page per page, and the held writes."""
    from yvsai.store.pages import headline
    from yvsai.tools.pages_tools import PageWrite
    from yvsai.ui import dialog as D

    try:
        recs = sorted(mem.index.all(), key=lambda r: r.slug)
    except Exception:  # noqa: BLE001
        recs = []
    # Whether each page is pinned, as this dialog last sent it.
    pins = {r.slug: bool(getattr(r, "pinned", False)) for r in recs}

    by_kind: dict[str, list] = {}
    for r in recs:
        n = r.slug
        said = D.one_line(
            getattr(r, "description", "") or headline(getattr(r, "body", ""))
        )
        by_kind.setdefault(r.kind, []).append(
            D.Row(
                n,
                D.one_line(n),
                D.PICK,
                help=said or "A page with no description.",
                get=lambda n=n: pins.get(n, False),
                page=lambda r=r, said=said: _page_page(mem, r, said, pins),
                words=f"{_kind_word(r.kind)} {said}",
            )
        )
    tabs = [
        (_kind_word(k), by_kind.pop(k)) for k in _KIND_TABS if k in by_kind
    ]
    tabs += sorted(by_kind.items())
    held = list(PageWrite.pending)
    tabs.append(("pending", _pending_rows(held)))
    n = len(recs)
    subtitle = f"{n} page{'' if n == 1 else 's'}"
    if held:
        subtitle += f" · {len(held)} held"
    return D.Spec(
        "Memory",
        tabs,
        about=(
            "What the model keeps, in this project and about you. A ✓ is "
            "a page kept whole in the prompt."
        ),
        subtitle=subtitle,
        placeholder="Search pages…",
    )


def _page_page(mem, r, said: str, pins: dict):
    """One page: what it is about, its dates, its writer and its newest source,
    then Read in full, Pinned, Forget… and Back."""
    from yvsai.store import sources
    from yvsai.ui import dialog as D

    n = r.slug
    page = None
    read = getattr(mem, "read", None)
    if callable(read):
        try:
            page = read(n)
        except Exception:  # noqa: BLE001
            page = None
    meta = getattr(page, "meta", None) or {}
    facts = [("Kind", _kind_word(r.kind))]
    if said:
        facts.append(("About", said))
    if meta.get("updated"):
        facts.append(("Updated", _when(meta["updated"])))
    if meta.get("author"):
        facts.append(("Written by", str(meta["author"])))
    try:
        srcs = sources.parse(str(meta.get("sources", "") or ""))
    except Exception:  # noqa: BLE001
        srcs = []
    if srcs:
        first = srcs[0]
        who = _SOURCE_WORDS.get(first.who, first.who)
        more = f", and {len(srcs) - 1} more" if len(srcs) > 1 else ""
        facts.append(("Source", f"{who} · {_when(first.at)}{more}"))
    if getattr(r, "tainted", False):
        facts.append(("Note", "written in a turn that read outside text"))
    facts = [(k, D.one_line(v)) for k, v in facts]

    def pin_line(v, n=n) -> str:
        pins[n] = bool(v)
        return f"/memory {'pin' if v else 'unpin'} {n}"

    rows = [
        D.Row(
            "view",
            "Read in full",
            D.ACTION,
            help="The whole page in a panel: what it says, why, and how "
            "to apply it.",
            line=lambda _v, n=n: f"/memory view {n}",
            closes=True,
        ),
        D.Row(
            "pin",
            "Pinned",
            D.TOGGLE,
            help="Kept whole in the prompt on every request. Off, it is "
            "listed by its name and description.",
            get=lambda n=n: pins.get(n, False),
            line=pin_line,
        ),
        D.Row(
            "forget",
            "Forget…",
            D.ACTION,
            help="Delete this page for good, its earlier versions too. "
            "Asked first.",
            line=lambda _v, n=n: f"/memory forget {n}",
            closes=True,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL,
        D.one_line(n),
        subtitle=f"{_kind_word(r.kind)} page",
        facts=facts,
        tabs=[("", rows)],
    )


# Whose a source is, as a page's frontmatter spells it (`store/sources.py`).
_SOURCE_WORDS = {
    "you": "your words",
    "model": "the model's reading",
    "outside": "outside text",
}


def _when(stamp) -> str:
    """A page's stamp as a date and a minute, in this machine's time."""
    import datetime as dt

    text = str(stamp)
    try:
        when = dt.datetime.fromisoformat(text)
    except ValueError:
        return text
    if when.tzinfo is not None:
        when = when.astimezone()
    return when.strftime("%Y-%m-%d %H:%M")


def _pending_rows(held: list) -> list:
    """The held writes, each opening its page; Approve all… and Reject all…
    where there are two or more; and the sweep."""
    from yvsai.store.pages import headline
    from yvsai.ui import dialog as D

    rows = []
    for i, op in enumerate(held, 1):
        body = str(op.get("body", "") or "")
        name = D.one_line(op.get("name", "")) or f"held write {i}"
        rows.append(
            D.Row(
                f"held:{i}",
                name,
                D.PICK,
                help=D.one_line(op.get("description", "") or headline(body))
                or "A held write with no text.",
                page=lambda i=i, op=op, name=name: _held_page(i, op, name),
                words="held",
                group="Held for your approval",
            )
        )
    if len(held) > 1:
        rows += [
            D.Row(
                "approve-all",
                "Approve all…",
                D.ACTION,
                help="Write every held page to the store and the prompt. "
                "Asked first.",
                line=lambda _v: "/memory approve",
                closes=True,
                group="Held for your approval",
            ),
            D.Row(
                "reject-all",
                "Reject all…",
                D.ACTION,
                help="Drop every held write; nothing is written. Asked first.",
                line=lambda _v: "/memory reject",
                closes=True,
                group="Held for your approval",
            ),
        ]
    rows.append(
        D.Row(
            "sweep",
            "Sweep now",
            D.ACTION,
            help="Run the decay sweep now, so pages gone cold are hidden.",
            line=lambda _v: "/memory sweep",
            closes=True,
            group="Upkeep",
        )
    )
    return rows


def _held_page(i: int, op: dict, name: str):
    """A held write: what it would save, its text, then Approve…, Reject… and
    Back."""
    from yvsai.ui import dialog as D

    body = str(op.get("body", "") or "")
    kind = str(op.get("kind", "") or "project")
    facts = [
        ("Kind", _kind_word(kind)),
        ("Kept", str(op.get("tier", "") or "durable")),
    ]
    if op.get("description"):
        facts.append(("About", str(op["description"])))
    if op.get("source"):
        facts.append(("Asked by", str(op["source"])))
    if op.get("pinned"):
        facts.append(("Pinned", "yes"))
    facts = [(k, D.one_line(v)) for k, v in facts]
    rows = [
        D.Row(
            "approve",
            "Approve…",
            D.ACTION,
            help="Write this page to the store and the prompt. Asked first.",
            line=lambda _v, i=i: f"/memory approve {i}",
            closes=True,
        ),
        D.Row(
            "reject",
            "Reject…",
            D.ACTION,
            help="Drop this held write; nothing is written. Asked first.",
            line=lambda _v, i=i: f"/memory reject {i}",
            closes=True,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL,
        name,
        subtitle="held for your approval",
        facts=facts,
        code=[D.one_line(ln) for ln in body.splitlines() if ln.strip()][:40],
        tabs=[("", rows)],
    )


def _list(app, mem) -> None:
    t, R = app.t, render
    rows = sorted(mem.index.all(), key=lambda r: r.slug)
    if not rows:
        R.info("nothing remembered yet", t)
        R.info("the model writes these itself when /tools is on", t)
        return
    R.console().print(
        f"  [{t.accent}]{len(rows)} page(s)[/] "
        f"[{t.muted}]memory · scope {mem.scope}[/]"
    )
    from yvsai.store.pages import headline

    for r in rows:
        pin = "*" if r.pinned else "·"
        first = headline(r.body)
        # Escaped: the headline is the model's or a peer's text, and a
        # `[/]` in it raised MarkupError and blanked the whole listing.
        line = (
            f"    [{t.muted}]{pin}[/] {R.esc(r.slug)} "
            f"[{t.muted}]{R.esc(first)}[/]"
        )
        R.console().print(line[: R.width() + 40], no_wrap=True, crop=True)


def _view(app, mem, name: str) -> None:
    t, R = app.t, render
    if not name:
        R.error("which page? /memory view <name>", t)
        return
    page = mem.read(name)
    if page is None:
        R.error(f"no page named {name!r}", t)
        return
    R.console().print(
        f"  [{t.accent}]{R.esc(name)}[/] [{t.muted}]{R.esc(page.kind)}[/]"
    )
    # The body is stored text, printed as text. With markup on, a page
    # holding `[/]` raised and the command printed nothing.
    R.console().print(page.body, markup=False)


def _pin(app, mem, name: str, on: bool) -> None:
    t, R = app.t, render
    if not name:
        R.error("which page? /memory pin <name>", t)
        return
    if mem.pin(name, on=on):
        mem.refresh_snapshot()
        R.ok(f"{'pinned' if on else 'unpinned'} {name}", t)
    else:
        R.error(f"no page named {name!r}", t)


def _forget(app, mem, name: str) -> None:
    t, R = app.t, render
    if not name:
        R.error("which page? /memory forget <name>", t)
        return
    if mem.forget(name):
        mem.refresh_snapshot()
        R.ok(f"deleted {name} — the page and its versions are gone", t)
    else:
        R.error(f"no page named {name!r}", t)


def _sweep(app, mem) -> None:
    t, R = app.t, render
    swept = mem.sweep()
    mem.refresh_snapshot()
    if swept:
        # Counted on the row, named behind it: eight names joined into
        # the sentence wrapped into the feed.
        R.result_row(
            "Memory",
            f"swept {len(swept)} page(s) — {', '.join(swept[:3])}"
            + (" …" if len(swept) > 3 else ""),
            t,
            tail="forgotten",
            lines=list(swept),
        )
    else:
        R.ok("sweep: nothing to forget", t)


def _approve(app, mem, rest: str, list_only: bool) -> None:
    """Writes held by stage_memory live on PageWrite.pending until approved."""
    t, R = app.t, render
    from yvsai.tools.pages_tools import PageWrite

    pend = PageWrite.pending
    if not pend:
        R.info("nothing waiting for approval", t)
        return
    if list_only:
        for i, op in enumerate(pend, 1):
            R.console().print(
                f"  [{t.warn}]{i}[/] [{t.muted}]"
                f"{op.get('kind', 'project')}/{op.get('tier', 'durable')}[/] "
                f"{str(op.get('body', ''))[:60]}",
                no_wrap=True,
                crop=True,
            )
        R.console().print(f"  [{t.muted}]/memory approve [n][/]")
        return
    if rest.isdigit() and 0 < int(rest) <= len(pend):
        take = [pend[int(rest) - 1]]
    elif rest:
        R.error(f"no pending item {rest!r}", t)
        return
    else:
        take = list(pend)
    for op in take:
        if not str(op.get("body", "")).strip():
            if op in pend:
                pend.remove(op)
            continue
        mem.write(
            op.get("kind", "project"),
            op.get("tier", "durable"),
            op["body"],
            name=op.get("name", ""),
            pinned=op.get("pinned", False),
            description=op.get("description", ""),
            # The process that wrote it, never the proposal's
            # `source`. See PageWrite.propose.
            author=op.get("author") or identity.whoami(),
        )
        if op in pend:
            pend.remove(op)
    mem.refresh_snapshot()
    R.ok(f"applied {len(take)} held write(s)", t)


def _reject(app, rest: str) -> None:
    """`/memory reject [n]`: drop held writes without writing them."""
    t, R = app.t, render
    from yvsai.tools.pages_tools import PageWrite

    pend = PageWrite.pending
    if not pend:
        R.info("nothing waiting for approval", t)
        return
    if rest.isdigit() and 0 < int(rest) <= len(pend):
        take = [pend[int(rest) - 1]]
    elif rest:
        R.error(f"no held write {rest} — /memory pending lists them", t)
        return
    else:
        take = list(pend)
    for op in take:
        if op in pend:
            pend.remove(op)
    n = len(take)
    R.ok(
        f"dropped {n} held write{'' if n == 1 else 's'} — nothing was written",
        t,
    )


def _dream_models(app) -> list[Item]:
    from yvsai.commands.loop import _provider_models

    rows = [
        Item(
            "default",
            label="model · default (the session's own model)",
            hint="read and sort with whatever this session runs on",
        )
    ]
    for pair in _provider_models(app):
        rows.append(
            Item(
                value=pair,
                label=f"model · {pair}",
                hint="read and sort the conversations with this model",
            )
        )
    return rows


@command(
    "dream",
    "read the conversations since the last pass into memory now",
    group="memory",
    choices=lambda app: [
        Item(
            "model",
            hint="which model reads and sorts the conversations",
            choices=_dream_models,
        ),
    ],
    verbs={
        "now": "read this project's conversations since the last pass into "
        "memory now",
        "status": "when it last ran, what is owed, waiting or set aside, "
        "and the last error",
        "on": "let the daily memory pass run by itself",
        "off": "stop the daily pass; a typed /dream still runs",
        "all": "read every project's conversations now, each into its own "
        "memory",
        "model": "which model reads and sorts the conversations",
        "undo": "put back every page the memory pass changed and read the "
        "conversations again; undo all does every project",
    },
    lists=("status",),
    switch=lambda arg: (
        arg.split()[:1] in (["on"], ["off"])
        or (arg.split()[:1] == ["model"] and len(arg.split()) > 1)
    ),
    dialog=True,
)
def cmd_dream(app, arg: str = "") -> None:
    """The memory pass by hand, its switch, its model and its state."""
    from yvsai.core.dream import run
    from yvsai.store import settings as store

    import yvsai.commands as C

    t, R = app.t, render
    verb, _, rest = (arg or "").strip().partition(" ")
    verb, rest = verb.lower(), rest.strip()
    if not verb and C.open_dialog(app, lambda: _dream_spec(app)):
        return
    if verb == "now":
        verb = ""
    if verb == "status":
        _dream_status(app)
        return
    if verb in ("on", "off"):
        was = bool(app.settings.get("dream", True))
        app.settings["dream"] = verb == "on"
        store.save_settings(app.settings)
        changes.changed(
            app,
            "dream",
            was,
            verb == "on",
            meaning=(
                "the daily memory pass runs by itself in a project a typed "
                "/dream has caught up"
                if verb == "on"
                else "only a typed /dream runs the memory pass"
            ),
        )
        return
    if verb == "model":
        _set_dream_model(app, rest)
        return
    if getattr(app, "pages_mem", None) is None:
        R.info("memory is off — /set pages_memory on", t)
        return
    if run._running(app):
        R.info(
            "a memory pass is already running — /dream status says how far", t
        )
        return
    if verb == "undo":
        _dream_undo(app, every=rest.lower() == "all")
        return
    every = verb == "all"
    send = _ask_local(app, every)
    if send is None:
        R.info("not started", t)
        return
    run.dream_now(app, all_projects=every, send_local=send)


def _dream_spec(app):
    """`/dream`'s rows: the pass now, here or everywhere; the daily switch; the
    model; where it stands; undo."""
    from yvsai.store import settings as store
    from yvsai.ui import dialog as D

    on = bool(app.settings.get("dream", True))
    model = str(app.settings.get("dream_model", "") or "").strip()
    sub = [f"daily pass {'on' if on else 'off'}"]
    try:
        from yvsai.core.dream import run, state

        if run._running(app):
            sub.append("reading now")
        else:
            st = state.load(getattr(app, "_scope", "") or "global")
            last = float(st.get("last_run") or 0.0)
            sub.append(
                f"last pass {store.when_label(last)}"
                if last
                else "never run here"
            )
    except Exception:  # noqa: BLE001
        pass

    try:
        from yvsai.commands.loop import _provider_models

        pairs = list(_provider_models(app))
    except Exception:  # noqa: BLE001
        pairs = []
    values = ["default"] + [p for p in pairs if p != "default"]
    if model and model not in values:
        values.insert(1, model)

    def shown(v) -> str:
        # Short: the value column is as wide as its widest value, and
        # "the session's own" cut every description on the real screen.
        return "same as chat" if v in ("", "default") else str(v)

    rows = [
        D.Row(
            "now",
            "Read this project now",
            D.ACTION,
            help="Read this project's new conversations into memory.",
            line=lambda _v: "/dream now",
            closes=True,
            live=False,
        ),
        D.Row(
            "all",
            "Read every project",
            D.ACTION,
            help="The same for every project, each into its own memory.",
            line=lambda _v: "/dream all",
            closes=True,
            live=False,
        ),
        D.Row(
            "dream",
            "Daily pass",
            D.TOGGLE,
            help="Once a day by itself, where a typed pass has caught up.",
            get=lambda: bool(app.settings.get("dream", True)),
            line=lambda v: f"/dream {'on' if v else 'off'}",
            live=False,
        ),
        D.Row(
            "model",
            "Model",
            D.CHOICE,
            help="Reads the conversations and sorts what they hold.",
            get=lambda: (
                str(app.settings.get("dream_model", "") or "").strip()
                or "default"
            ),
            values=values,
            show=shown,
            line=lambda v: f"/dream model {v}",
            live=False,
        ),
        D.Row(
            "status",
            "Where it stands",
            D.ACTION,
            help="When it last ran, what is owed, and the last error.",
            line=lambda _v: "/dream status",
            closes=True,
            live=False,
        ),
        D.Row(
            "undo",
            "Undo the last pass…",
            D.ACTION,
            help="Put back what the pass changed. Asked first.",
            line=lambda _v: "/dream undo",
            closes=True,
            live=False,
        ),
    ]
    return D.Spec(
        "Dream",
        [("", rows)],
        about=(
            "The memory pass reads old conversations and keeps what is "
            "worth keeping as pages."
        ),
        subtitle=" · ".join(sub),
    )


def _dream_undo(app, every: bool) -> None:
    from yvsai import paths
    from yvsai.core.ask import Option, Question
    from yvsai.core.dream import run, undo

    t, R = app.t, render
    here = getattr(app, "_scope", "") or "global"
    scopes = run._scopes(here) if every else [here]
    plans = [(s, undo.plan(s)) for s in scopes]
    plans = [(s, p) for s, p in plans if not p.empty()]
    if not plans:
        R.info("nothing to undo — the memory pass has changed nothing", t)
        return
    wrote, edited, renamed, forgot = (
        sum(p.counts()[i] for _, p in plans) for i in range(4)
    )
    waiting = sum(p.waiting for _, p in plans)
    marks = sum(p.marks for _, p in plans)

    def n(k: int, one: str, many: str = "") -> str:
        return f"{k} {one if k == 1 else (many or one + 's')}"

    parts = []
    if wrote:
        parts.append(f"{n(wrote, 'page it wrote', 'pages it wrote')} deleted")
    if edited:
        parts.append(f"{n(edited, 'page', 'pages')} it edited put back")
    if renamed:
        parts.append(f"{n(renamed, 'rename')} reversed")
    if forgot:
        parts.append(f"{n(forgot, 'page', 'pages')} it forgot brought back")
    if waiting:
        parts.append(f"{n(waiting, 'candidate')} waiting dropped")
    where = (
        f" across {n(len(plans), 'project')}" if every else " in this project"
    )
    q = Question(
        question=(
            "Undo the memory pass"
            + where
            + "? "
            + ("; ".join(parts) + ". " if parts else "")
            + f"{n(marks, 'conversation')} will be read again by the next "
            "/dream. A page changed since the pass is left as it is."
        ),
        options=[
            Option("undo", "put it all back now"),
            Option("keep", "change nothing"),
        ],
    )
    screen = getattr(app, "screen", None)
    answers = screen.ask_question(q) if screen is not None else None
    picked = (answers or [([], "")])[0][0] if answers else []
    if "undo" not in (picked or []):
        R.info("not undone", t)
        return
    for scope, p in plans:
        mine = paths._safe_scope(scope) == paths._safe_scope(here)
        mem = app.pages_mem if mine else run._open(scope)
        try:
            lines = undo.undo(scope, mem, p)
        except undo.Busy:
            R.warn(f"not undone in {scope}: a memory pass is running there", t)
            continue
        finally:
            if mem is not app.pages_mem:
                mem.close()
        _say_undone(scope, lines, every, t)


def _say_undone(scope: str, lines: list[str], every: bool, t) -> None:
    """A project's undo as one row: how many pages went back, how many were
    left, where the reading starts again; a line a page behind it."""
    from yvsai.tools import rows as _rows

    left = [ln for ln in lines if ln.startswith(("left", "kept", "could not"))]
    back = len(lines) - len(left)
    said = f"{_rows.count(back, 'page')} put back"
    if left:
        said += f" · {len(left)} left as they are"
    render.result_row(
        "Undo",
        f"{scope}: {said}" if every else said,
        t,
        mark="⚠" if left else "⧫",
        tail="/dream all reads again" if every else "/dream reads again",
        lines=lines,
    )


def _ask_local(app, every: bool) -> bool | None:
    """Send this machine's conversations to a hosted dream model?"""
    from yvsai.core.ask import Option, Question
    from yvsai.core.dream import run

    if not run._hosted(app):
        return True
    n = run.owed_local(app, every)
    if not n:
        return True
    screen = getattr(app, "screen", None)
    if screen is None:
        return False
    want = str(app.settings.get("dream_model", "") or "").strip()
    remote = app._reviewer_client(want)[1]
    host = getattr(remote, "name", "") or "a hosted provider"
    many = "" if n == 1 else "s"
    q = Question(
        question=(
            f"{n} conversation{many} to read ran on this machine, and the "
            f"dream model is on {host}. Send them there?"
        ),
        options=[
            Option(
                run.SEND,
                f"read them with the model on {host}, this pass only",
            ),
            Option(
                run.SKIP,
                "read the rest; these wait, listed in /dream status",
                suggested=True,
            ),
            Option(run.STOP, "start nothing"),
        ],
        header="Dream",
    )
    try:
        answers = screen.ask_question([q])
    except Exception:  # noqa: BLE001
        return None
    chosen = answers[0][0] if answers else []
    pick = chosen[0] if chosen else ""
    if pick == run.SEND:
        return True
    if pick == run.SKIP:
        return False
    return None


def _set_dream_model(app, rest: str) -> None:
    from yvsai.commands.advisor import model_pair, say_model_refused
    from yvsai.store import settings as store

    t, R = app.t, render
    if not rest:
        cur = str(app.settings.get("dream_model", "") or "")
        R.info(f"dream model: {cur or 'the session' + chr(39) + 's own'}", t)
        R.info("  pick from /dream model, or give a provider:model", t)
        return
    was = str(app.settings.get("dream_model", "") or "") or "default"
    if rest.lower() in ("default", "off", "none", "clear", "-"):
        app.settings["dream_model"] = ""
        store.save_settings(app.settings)
        changes.changed(
            app,
            "dream_model",
            was,
            "default",
            meaning="the session's own model reads and sorts",
        )
        return
    pair, why = model_pair(rest, "/dream model")
    if why:
        say_model_refused(why, "/dream model", t)
        return
    app.settings["dream_model"] = pair
    store.save_settings(app.settings)
    changes.changed(app, "dream_model", was, pair)


def _dream_status(app) -> None:
    import time as _time

    from yvsai.core.dream import read, run, state
    from yvsai.store import settings as store

    t, R = app.t, render
    here = getattr(app, "_scope", "") or "global"
    now = _time.time()
    on = bool(app.settings.get("dream", True))
    model = str(app.settings.get("dream_model", "") or "")
    R.info(
        f"dream: {'on' if on else 'off'} · model "
        f"{model or 'the session' + chr(39) + 's own model'}",
        t,
    )
    st = state.load(here)
    last = float(st.get("last_run") or 0.0)
    retry = float(st.get("retry_after") or 0.0)
    R.info(
        f"last pass {store.when_label(last)}" if last else "last pass — never",
        t,
    )
    # The lines a pass no longer prints as it goes.
    done = st.get("last_pass") or {}
    for line in done.get("changes") or []:
        R.ok(f"  {line}", t)
    for line in done.get("refused") or []:
        R.warn(f"  {line}", t)
    if not st.get("caught_up"):
        R.info(
            "the daily pass starts here once a typed /dream has caught this "
            "project up",
            t,
        )
    elif not on:
        R.info("off — only a typed /dream runs", t)
    elif retry > now:
        R.warn(
            f"the last pass failed; retrying after {store.when_label(retry)}",
            t,
        )
    elif state.due(st, now):
        R.info("due now — the next turn starts it", t)
    else:
        R.info(f"next after {store.when_label(last + state.DUE_AFTER)}", t)
    held = run._held_here(app)
    for scope in run._scopes(here):
        try:
            owed, _ = read.owed(
                scope, state.load(scope), now, held=held, retry=False
            )
        except Exception:  # noqa: BLE001
            continue
        n = len(owed)
        if scope == here:
            R.info(f"{n} session{'' if n == 1 else 's'} owed here", t)
        elif n:
            R.info(f"  {scope}: {n}", t)
    files = state.inbox(here)
    if files:
        c = sum(len(r.get("cands") or []) for _, r in files)
        R.info(
            f"{len(files)} read{'' if len(files) == 1 else 's'} waiting to be "
            f"sorted ({c} candidate{'' if c == 1 else 's'})",
            t,
        )
    for entry in st.get("aside") or []:
        sid, _, rng = str(entry).partition(":")
        frm = rng.split("-", 1)[0]
        R.info(
            f"set aside after {run.STRIKES} unreadable replies: session {sid} "
            f"from message {frm} — a typed /dream tries again",
            t,
        )
    local = len(st.get("held_local") or [])
    if local:
        R.info(
            f"{local} conversation{'' if local == 1 else 's'} that ran on this "
            "machine wait — a typed /dream asks whether to send them to the "
            "hosted model",
            t,
        )
    if st.get("last_error"):
        R.error(f"last error: {st['last_error']}", t)
    holder = state.lock_holder(here)
    if holder:
        step = holder.get("step") or "starting"
        R.info(
            f"dreaming now in {holder.get('name') or 'a terminal'}: {step}", t
        )
