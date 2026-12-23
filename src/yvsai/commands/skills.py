"""Skill commands."""

from __future__ import annotations

from yvsai.commands import command
from yvsai.ui.palette import Item
from yvsai.store import skills
from yvsai.tools import rows as _rows
from yvsai.ui import fog, render


def _skills_tabs(app):
    """Installed and drafts, with Enter reading one."""
    import yvsai.commands as C

    ix = skills.index
    ix.refresh()
    st = ix.stats()

    def read(title, body):
        def go():
            C.show_panel(
                app, title, [f"  {ln}" for ln in (body or "").splitlines()]
            )

        return go

    live, live_go = [], []
    for sk in sorted(ix.skills.values(), key=lambda x: x.name):
        live.append(f"  ⧫ {sk.name:<22}{sk.short}")
        live_go.append(read(f"skill · {sk.name}", ix.view(sk.name)))
    if not live:
        live, live_go = ["  no skills yet — /skills new <name> <desc>"], [None]
    else:
        live += [
            "",
            f"  {st['count']} skill(s) · ~{st['index_tokens']} tokens in the "
            f"prompt · bodies load only when used",
            f"  {st['root']}",
        ]
        live_go += [None, None, None]
    for err in st["errors"]:
        live.append(f"  ⚠ {err}")
        live_go.append(None)

    drafts, draft_go = [], []
    for d in ix.drafts():
        drafts.append(f"  ◍ {d.name:<22}{d.description[:56]}")
        draft_go.append(
            read(
                f"draft · {d.name}",
                d.path.read_text(errors="replace"),
            )
        )
    if not drafts:
        drafts = ["  no drafts — the model proposes them with skill_draft"]
        draft_go = [None]
    else:
        drafts += ["", "  /skills accept <name> · /skills reject <name>"]
        draft_go += [None, None]

    def fire(table):
        def go(i):
            if 0 <= i < len(table) and table[i]:
                table[i]()

        return go

    return [
        ("installed", live, fire(live_go)),
        ("drafts", drafts, fire(draft_go)),
    ]


@command(
    "skills",
    "the skills the model can load, and the drafts it proposed",
    group="skills",
    panel=True,
    # A tab in the panel, where Enter reads a proposal. Offering it as a
    # picker row too would be two ways to one view.
    tabs=("drafts",),
    choices=lambda _app: [
        Item(
            "install",
            hint="from a repo, a folder or a .skill file",
            prompt="owner/repo[/path] | folder | file",
        ),
        Item("show", hint="print one", prompt="skill name"),
        Item("edit", hint="open one", prompt="skill name"),
        Item("new", hint="start one", prompt="name and description"),
        Item("accept", hint="make a draft live", prompt="draft name"),
        Item("reject", hint="discard a draft", prompt="draft name"),
    ],
    verbs={
        "new": "scaffold a new skill folder with a SKILL.md to fill in",
        "edit": "open a skill's SKILL.md in your editor",
        "show": "print a skill's body as the model sees it",
        "install": (
            "install a skill from a GitHub owner/repo[/path], a folder or a "
            ".skill file, shown before it is written"
        ),
        "drafts": "the skills the model proposed and has not had accepted",
        "show-draft": "read one proposed skill in full before deciding",
        "accept": "make a draft live so the model can load it",
        "reject": "drop a draft the model proposed, without installing it",
    },
    verb_aliases={"edit": ("open",), "show-draft": ("showdraft",)},
    free=True,
    view=True,
    dialog=True,
    lists=("show", "drafts", "show-draft"),
)
def cmd_skills(app, arg: str = "") -> None:
    t, R = app.t, render
    ix = skills.index
    verb, _, rest = arg.partition(" ")
    verb, rest = verb.strip().lower(), rest.strip()

    if verb in ("new", "accept", "install"):
        # `--scope project` right after the verb, as `/mcp` and
        # `/plugin` take it: anything later is the name, the sentence
        # or the source.
        from yvsai.commands.plugin import read_scope

        try:
            scope, rest = read_scope(rest)
        except ValueError as e:
            R.error(str(e), t)
            return
    else:
        scope = "everywhere"
    only = " · this project only" if scope == "project" else ""

    if verb == "new":
        name, _, desc = rest.partition(" ")
        if not name or not desc.strip():
            R.error(
                "usage: /skills new [--scope project] <name> <one-line "
                "description>",
                t,
            )
            R.info(
                "the description is what the model sees — make it say when "
                "to use the skill, not what it is",
                t,
            )
            return
        try:
            path = ix.create(name, desc, scope=scope)
        except (ValueError, FileExistsError) as e:
            R.error(str(e), t)
            return
        R.result_row(
            "Skills",
            f"created {name}{only} — write the procedure in its body",
            t,
            tail="opening it",
            lines=[str(path)],
        )
        app.open_in_editor(str(path))
        return

    if verb == "drafts":
        ds = ix.drafts()
        if not ds:
            R.info("no drafts — the model proposes them with skill_draft", t)
            return
        for d in ds:
            # Escaped: a draft is the model's text and a `[/]` in
            # its description raised MarkupError and printed
            # nothing.
            R.console().print(
                f"  [{t.accent}]{R.esc(d.name)}[/] "
                f"[{t.muted}]{R.esc(d.description[:64])}[/]"
            )
        R.info("/skills show-draft <name> · accept <name> · reject <name>", t)
        return

    if verb in ("show-draft", "showdraft"):
        d = next((x for x in ix.drafts() if x.name == rest), None)
        if d is None:
            R.error(f"no draft named {rest!r}", t)
            return
        R.console().print(d.path.read_text(errors="replace"), markup=False)
        return

    if verb == "accept":
        from yvsai.store import skill_install as si

        # Shown before it is live: it showed nothing, and a draft is
        # the model's text, with files beside it now.
        try:
            if why := ix.accept_refusal(rest, scope):
                R.error(why, t)
                return
            files, shown = ix.draft_snapshot(rest)
            dest = ix.root_for(scope)
        except (KeyError, ValueError) as e:
            R.error(str(e), t)
            return
        slug = ix._slug(rest)
        scripts = [rel for rel, script in files if script]
        asks = _draft_grants(ix, slug)
        card = "\n".join(
            [
                f"draft {slug} → {dest / slug}",
                si.scope_line(scope),
                *_proposal_line(ix, slug, scope),
                *(
                    [f"allowed-tools: {asks} (run without a card when loaded)"]
                    if asks
                    else []
                ),
                "scripts: " + (", ".join(scripts) if scripts else "none"),
                f"{len(files)} file{'' if len(files) == 1 else 's'}:",
            ]
            + [f"  {rel}" for rel, _ in files]
        )
        if not _confirmed(
            app,
            card,
            f"make the draft {slug} a live skill",
            no="not accepted — still a draft",
        ):
            return
        try:
            dest = ix.accept(rest, digest=shown, scope=scope)
        except (KeyError, FileExistsError, ValueError) as e:
            R.error(str(e), t)
            return
        app._on_prompt_change()
        R.result_row(
            "Skills",
            f"accepted {rest}{only}",
            t,
            tail="next message",
            lines=[str(dest)],
        )
        return

    if verb == "reject":
        try:
            gone = ix.reject(rest)
        except ValueError as e:
            R.error(f"usage: /skills reject <name> — {e}", t)
            return
        if not gone:
            R.error(f"no draft named {rest!r}", t)
            return
        R.ok(f"rejected {rest}", t)
        return

    if verb == "install":
        _install(app, rest, scope)
        return

    if verb in ("edit", "open"):
        ix.refresh()
        s = ix.skills.get(rest)
        if s is None:
            R.error(f"no skill named {rest!r}", t)
            return
        if s.plugin:
            # Its files are the pinned plugin's: an edit would be a
            # change no card showed, under a digest that says
            # nothing moved.
            R.error(
                f"{s.name} is the plugin {s.plugin}'s, kept as it was "
                f"installed — /plugin is where it changes",
                t,
            )
            return
        app.open_in_editor(str(s.path))
        ix.refresh(force=True)
        ix.refresh_snapshot()
        return

    if verb == "show":
        R.console().print(ix.view(rest), markup=False)
        return

    # default: the two views, with Enter reading one.
    import yvsai.commands as C

    screen = getattr(app, "screen", None)
    if screen is None:
        ix.refresh()
        for sk in sorted(ix.skills.values(), key=lambda x: x.name):
            R.console().print(f"  {R.esc(sk.name)}  {R.esc(sk.short)}")
        return
    if C.open_dialog(app, lambda: _skills_spec(app)):
        return
    screen.show_aside(
        "skills", "", rows=C.PANEL_ROWS, wrap=False, tabs=_skills_tabs(app)
    )


# A skill's page lists this many of its files, and says how many more.
_FILES_SHOWN = 8
# And walks no further than this to count them: a bundle may be large.
_FILES_WALKED = 400


def _skills_spec(app):
    """Bare `/skills` on the picker kit: Installed and Drafts."""
    from yvsai.ui import dialog as D

    ix = skills.index
    ix.refresh()
    live = sorted(
        ix.skills.values(), key=lambda s: (bool(s.plugin), s.plugin, s.name)
    )
    grouped = any(s.plugin for s in live)
    rows = []
    for sk in live:
        name = sk.name
        typed = _plain(name)
        about = D.one_line(sk.description)
        rows.append(
            D.Row(
                name if typed else f"_{len(rows)}",
                D.one_line(name),
                D.ACTION,
                help=about or "It says nothing of when to use it.",
                tail=_whose(sk) + D.one_line(sk.short),
                group=(
                    f"plugin {D.one_line(sk.plugin)}" if sk.plugin else "Yours"
                )
                if grouped
                else "",
                words=f"{sk.plugin} {about}",
                page=(lambda sk=sk: _skill_page(sk)) if typed else None,
                off="" if typed else "its name is not one to type",
            )
        )
    rows.append(
        _grouped(
            _where_first(
                "install",
                "Install…",
                "Install a skill",
                "owner/repo[/path], a folder or a .skill file",
                "Shows every file it brings before anything is written.",
                "name where the skill is",
                tail="from GitHub, a folder or a .skill file",
            ),
            grouped,
        )
    )
    rows.append(
        _grouped(
            _where_first(
                "new",
                "New skill…",
                "New skill",
                "a name, then when the model should use it",
                "Makes its folder and opens SKILL.md in your editor.",
                "a name, then a sentence saying when to use it",
                words=2,
                tail="a folder of your own, opened in your editor",
            ),
            grouped,
        )
    )
    drafts = []
    for d in ix.drafts():
        folder = d.path.parent.name
        typed = _plain(folder) and _plain(d.name)
        drafts.append(
            D.Row(
                folder if typed else f"_{len(drafts)}",
                D.one_line(d.name) or D.one_line(folder),
                D.ACTION,
                help=D.one_line(d.description)
                or "It says nothing of when to use it.",
                tail=D.one_line(d.description),
                page=(lambda d=d, folder=folder: _draft_page(ix, d, folder))
                if typed
                else None,
                off="" if typed else "its name is not one to type",
            )
        )
    if not drafts:
        drafts.append(
            D.Row(
                "none",
                "No drafts",
                D.ACTION,
                off="the model proposes them with skill_draft",
            )
        )
    n = len(live)
    return D.Spec(
        "Skills",
        [("Installed", rows), ("Drafts", drafts)],
        subtitle=f"{n} skill{'' if n == 1 else 's'}",
        placeholder="Search skills…",
        about="What the model can load. A skill's body is read only when it "
        "is used.",
    )


def _names_only(rows: list) -> list:
    """`/plugin`'s rule for a page's acts: names, the sentence under the list."""
    from yvsai.commands.plugin import _names_only as names_only

    return names_only(rows)


def _grouped(row, grouped: bool):
    """`/plugin`'s rule for a field row after grouped rows: a heading of its
    own, or it reads as one of the last group's skills."""
    from yvsai.commands.plugin import _grouped as grouped_row

    return grouped_row(row, grouped)


def _plain(name: str) -> bool:
    """One printable line: what may stand at the end of a typed line."""
    from yvsai.ui import dialog as D

    return bool(name) and D.one_line(name) == name


def _field_row(key, label, title, hint, about, line, need, words=1, tail=""):
    """A row that opens a field: its own page, for the placeholder the kit's
    write-in does not take."""
    from yvsai.ui import dialog as D

    def check(raw: str) -> str:
        text = raw.strip()
        if not text or len(text.split(None, words - 1)) < words:
            raise ValueError(need)
        return text

    def page():
        return D.Page(
            D.FIELD,
            title,
            about=about,
            field=D.Field(title, line=line, placeholder=hint),
        )

    return D.Row(
        key,
        label,
        D.ACTION,
        help=f"{about} From {hint}." if key == "install" else about,
        tail=tail,
        line=lambda v: line(str(v)),
        check=check,
        page=page,
        live=False,
        closes=True,
    )


def _where_first(key, label, title, hint, about, need, words=1, tail=""):
    """`_field_row` for `/skills <key>`, with the scope step in front of its
    field where a project is open (`plugin.scoped_field`): Install… and New
    skill… ask where, then what."""
    from yvsai.commands import plugin as P

    row = _field_row(
        key,
        label,
        title,
        hint,
        about,
        lambda t: f"/skills {key} {t}",
        need,
        words=words,
        tail=tail,
    )
    return P.scoped_field(
        row,
        title,
        lambda s, v: f"/skills {key} {P.scope_flag(s)}{v}",
        about=about,
        placeholder=hint,
    )


def _whose(sk) -> str:
    """ "this project · " in front of a skill of this project's own, "" for the
    home's or a plugin's: a row's tail is its description, and the mark goes
    first so a narrow row crops the sentence and not it."""
    if getattr(sk, "scope", "everywhere") == "project" and not sk.plugin:
        return "this project · "
    return ""


def _files(folder, path=None) -> tuple[list, int]:
    """`([(relative path, "script" or ""), …], how many in all)` under a
    skill's folder, walked no further than `_FILES_WALKED`: a page is built
    when it is opened, never as the dialog opens."""
    import os
    from pathlib import Path

    folder = Path(folder)
    out, n = [], 0
    try:
        for root, dirs, files in os.walk(folder):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for f in sorted(files):
                n += 1
                if n > _FILES_WALKED:
                    return out, n
                p = Path(root) / f
                rel = str(p.relative_to(folder))
                try:
                    mode = p.lstat().st_mode
                except OSError:
                    mode = 0
                out.append(
                    (rel, "script" if skills.is_script(rel, mode) else "")
                )
    except OSError:
        pass
    return out, n


def _files_section(folder):
    from yvsai.ui import dialog as D

    got, n = _files(folder)
    items = [
        (D.one_line(rel), kind, False) for rel, kind in got[:_FILES_SHOWN]
    ]
    if n > len(items):
        more = f"{n - len(items)}+" if n > _FILES_WALKED else n - len(items)
        items.append((f"and {more} more", "", False))
    return ("Files", items), n


def _skill_page(sk):
    """A skill's page: what it is for, where it lives, its files."""
    from yvsai.tools import rows as rw
    from yvsai.ui import dialog as D

    name = sk.name
    folder = sk.path.parent if sk.path else None
    section, n = _files_section(folder) if folder else (None, 0)
    ours = not sk.plugin and getattr(sk, "scope", "") == "project"
    facts = [
        (
            "From",
            f"the plugin {D.one_line(sk.plugin)}"
            if sk.plugin
            else "this project's skills folder"
            if ours
            else "your skills folder",
        ),
    ]
    if folder:
        facts.append(("Folder", D.one_line(rw.home(folder))))
    # A home skill of the same name this project's own stands in front of:
    # here it is not used, and every other project goes on using it.
    home = skills.index.shadowed.get(name) if ours else None
    if home is not None:
        facts.append(
            (
                "Over",
                f"your {D.one_line(name)} at "
                f"{D.one_line(rw.home(home.parent))}, which every other "
                f"project keeps",
            )
        )
        facts.append(("Files", str(n) if n <= _FILES_WALKED else f"{n}+"))
    grants = ", ".join(D.one_line(t) for t in sk.allowed_tools)
    if grants:
        facts.append(("Allowed tools", grants))
    rows = [
        D.Row(
            "show",
            "Show",
            D.ACTION,
            help="Its body as the model reads it, in a panel.",
            line=lambda _v: f"/skills show {name}",
            live=False,
            closes=True,
        ),
        D.Row(
            "edit",
            "Edit",
            D.ACTION,
            help="Open its SKILL.md in your editor.",
            line=lambda _v: f"/skills edit {name}",
            live=False,
            closes=True,
            off=(
                "it is the plugin's, kept as installed; /plugin is where it "
                "changes"
                if sk.plugin
                else ("it has no file of its own" if not folder else "")
            ),
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL,
        D.one_line(name),
        facts=facts,
        about=D.one_line(sk.description),
        section=section,
        tabs=[("", _names_only(rows))],
    )


def _draft_page(ix, d, folder: str):
    """A draft's page: what the model proposed it for, its files, its scripts
    and what it would let run unasked once loaded."""
    from yvsai.commands import plugin as P
    from yvsai.ui import dialog as D

    section, n = _files_section(d.path.parent)
    scripts = [it[0] for it in section[1] if it[1] == "script"]
    grants = _draft_grants(ix, folder)
    facts = [
        (
            "Proposed",
            "by the model, for this project only; not live until you accept it"
            if d.scope == "project"
            else "by the model; not live until you accept it",
        ),
        ("Files", str(n)),
        ("Scripts", ", ".join(scripts) if scripts else "none"),
        ("Allowed tools", grants or "none"),
    ]
    rows = [
        D.Row(
            "show",
            "Show",
            D.ACTION,
            help="Read it in full, in a panel, before deciding.",
            line=lambda _v: f"/skills show-draft {d.name}",
            live=False,
            closes=True,
        ),
        P.scoped(
            D.Row(
                "accept",
                "Accept…",
                D.ACTION,
                help="Make it a live skill the model can load; its card "
                "names every file first.",
                line=lambda _v: f"/skills accept {folder}",
                live=False,
                closes=True,
            ),
            lambda s: f"/skills accept {P.scope_flag(s)}{folder}",
            # The model's proposal is where the highlight starts,
            # and says so; Enter on it is still the user's pick.
            start=d.scope,
            tail={d.scope: "proposed"},
        ),
        D.Row(
            "reject",
            "Reject",
            D.ACTION,
            help="Drop it without installing it.",
            line=lambda _v: f"/skills reject {folder}",
            live=False,
            closes=True,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL,
        D.one_line(d.name),
        facts=facts,
        about=D.one_line(d.description),
        section=section,
        tabs=[("", _names_only(rows))],
    )


def _confirmed(app, what: str, why: str, no: str = "not installed") -> bool:
    """Only an explicit yes unpacks an archive; everything else is a no."""
    t, R = app.t, render
    from yvsai.tools import permissions

    screen = getattr(app, "screen", None)
    if screen is None:
        R.info(f"{no} — no screen to ask on; run it in a terminal", t)
        return False
    choice = screen.ask_approval(what, why)
    if not permissions.approved(choice):
        R.info(no, t)
        return False
    return True


def _install(app, spec: str, scope: str = "everywhere") -> None:
    """Install a skill from a repository, a folder or a `.skill` file."""
    t, R = app.t, render
    from yvsai.store import skill_install as si

    try:
        root = (
            skills.index.root
            if scope == "everywhere"
            else skills.index.root_for(scope)
        )
    except ValueError as e:
        R.error(str(e), t)
        return
    words = spec.split()
    want_all = "--all" in words
    replace = "--replace" in words
    spec = " ".join(w for w in words if w not in ("--all", "--replace"))
    if not spec:
        R.error(
            "usage: /skills install [--scope project] <owner/repo[/path] | "
            "folder | file> [--all] [--replace]",
            t,
        )
        R.info("e.g. /skills install anthropics/skills/skills/pdf", t)
        return
    try:
        src = si.resolve(spec)
    except ValueError as e:
        R.error(str(e), t)
        return

    R.info(f"reading {src.label}", t)
    try:
        found = si.find_skills(si.read(src), src.want)
    except Exception as e:  # noqa: BLE001
        R.error(f"could not read {src.label}: {str(e)[:160]}", t)
        return

    if not found:
        R.error(f"no SKILL.md found in {src.label}", t)
        if src.want:
            R.info(
                "the path after owner/repo must lead to the skill folder", t
            )
        return
    if len(found) > 1 and not want_all:
        R.result_row(
            "Skills",
            f"{len(found)} skills in {src.label} — "
            f"{fog.names([c.name for c in found])}",
            t,
            mark="◈",
            tail="add --all",
            lines=[_found_line(c) for c in found]
            + [f"/skills install {spec} --all  ·  or a path to one"],
        )
        return

    chosen, replaced, over, skipped = [], set(), {}, []
    for c in found:
        held = skills.index.find(c.name)
        if why := si.refusal(c, root, held, scope=scope):
            if want_all:
                skipped.append(f"skipped {c.name} — {why}")
                continue
            R.error(why, t)
            return
        if (root / c.slug).exists():
            if not replace:
                if want_all:
                    skipped.append(f"skipped {c.name} — already installed")
                    continue
                R.error(
                    f"{c.slug} is already installed at {root / c.slug} — "
                    f"add --replace to replace it; the installed copy is "
                    f"kept under {root / si.ARCHIVE_DIR}/",
                    t,
                )
                return
            replaced.add(c.name)
        if (
            held is not None
            and scope == "project"
            and getattr(held, "scope", "everywhere") != "project"
            and not held.plugin
        ):
            # The home's copy this one will be used in front of
            # here, the model door's rule (`skill_tools._prepare`)
            over[c.name] = held.path.parent
        chosen.append(c)
    if not chosen:
        if skipped:
            R.result_row(
                "Skills",
                f"nothing to install — {len(skipped)} skipped",
                t,
                mark="⚠",
                lines=skipped,
            )
        return

    _say_chosen(chosen, skipped, src.label, t)

    # The card's command slot wraps and scrolls; its description is one
    # cropped row. So every file goes in the first and the gist in the
    # second.
    if not _confirmed(
        app,
        f"from {src.label}\n{si.scope_line(scope)}\n"
        + "\n\n".join(
            si.card_line(
                c, root / c.slug, c.name in replaced, over=over.get(c.name)
            )
            for c in chosen
        ),
        f"install {', '.join(c.name for c in chosen)} into {root}",
    ):
        return
    done = []
    for c in chosen:
        try:
            si.install(c, root, replace=c.name in replaced, scope=scope)
            done.append(c)
        except (ValueError, OSError) as e:
            R.error(f"{c.name}: {e}", t)
    if not done:
        return
    skills.index.refresh(force=True)
    skills.index.refresh_snapshot()
    # The session's own hook, which also drops the nudge's corpus so a new
    # skill is a candidate; a bare app has only the prompt's.
    if callable(told := getattr(app, "_skills_installed", None)):
        told(done)
    else:
        app._on_prompt_change()
    only = " · this project only" if scope == "project" else ""
    n = sum(len(c.scripts) for c in done)
    R.result_row(
        "Skills",
        f"installed {fog.names([c.name for c in done])}{only}",
        t,
        mark="✦",
        tail="next message",
        lines=[f"{c.name}  {root / c.slug}" for c in done]
        + (
            [
                f"{n} script(s) came with it — running one is a bash call "
                f"and asks like any other"
            ]
            if n
            else []
        ),
    )


def _found_line(c) -> str:
    """A skill a source holds, as one plain line of a fold: its name, its
    description's head and how many scripts came with it."""
    scr = f"  {len(c.scripts)} script(s)" if c.scripts else ""
    return f"{c.name}  {' '.join(c.description.split())[:80]}{scr}"


def _say_chosen(chosen, skipped, label: str, t) -> None:
    """What the card is about to ask about, as one row: the skills, how many
    files and scripts, and what was skipped; every skill, file and requested
    tool behind it."""
    files = sum(len(c.payload) for c in chosen)
    scripts = sum(len(c.scripts) for c in chosen)
    asks = [c for c in chosen if c.requested_tools]
    lines: list[str] = []
    for c in chosen:
        lines.append(_found_line(c))
        for rel in sorted(c.payload):
            mark = "  ⚠ executable" if rel in c.scripts else ""
            lines.append(f"    {rel}  {len(c.payload[rel]):,} B{mark}")
        if c.requested_tools:
            lines.append(f"    the skill asks for: {c.requested_tools}")
            lines.append(
                "    they run without a card in a turn the skill is loaded "
                "in; never sudo, the hardline tier or the permission config"
            )
    lines += skipped
    said = [
        f"{_rows.count(files, 'file')}",
        f"{_rows.count(scripts, 'script')}" if scripts else "",
        f"{len(asks)} asking for tools" if asks else "",
        f"{len(skipped)} skipped" if skipped else "",
    ]
    render.result_row(
        "Skills",
        f"{fog.names([c.name for c in chosen])} · "
        + " · ".join(x for x in said if x),
        t,
        mark="⚠" if scripts or asks else "◈",
        tail=f"from {label}",
        lines=lines,
    )


def _proposal_line(ix, slug: str, scope: str) -> list[str]:
    """A line for the accept card where the model proposed the draft for the
    other scope, naming the line that does what it asked."""
    d = next((x for x in ix.drafts() if x.path.parent.name == slug), None)
    if d is None or d.scope == scope:
        return []
    if d.scope == "project":
        return [
            f"the model proposed it for this project only — /skills accept "
            f"--scope project {slug} does that"
        ]
    return [
        f"the model proposed it everywhere — /skills accept {slug} does that"
    ]


def _draft_grants(ix, slug: str) -> str:
    """The `allowed-tools` a draft's SKILL.md lists, as one line, or ""."""
    from yvsai.store.skills import FM_READ, _split, scrubbed
    from yvsai.store.plugins.runs import rules

    try:
        with open(
            ix.drafts_dir() / slug / "SKILL.md",
            encoding="utf-8",
            errors="replace",
        ) as fh:
            fm, _ = _split(fh.read(FM_READ))
    except OSError:
        return ""
    got = rules(fm.get("allowed-tools") or "")
    return scrubbed(", ".join(got)) if got else ""
