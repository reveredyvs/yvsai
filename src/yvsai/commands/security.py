"""`/security`: the security review: its switch, its reviewer, and what it
found.
"""

from __future__ import annotations

import os
from pathlib import Path

from yvsai import paths
from yvsai.commands import command
from yvsai.core import trace
from yvsai.ui import render
from yvsai.ui.palette import Item

# What `/security model` takes for "the session's own".
_OWN = ("default", "off", "none", "clear", "-")

# The order a status is listed in: what still needs somebody first.
_STANDING = {"open": 0, "dismissed": 1, "fixed": 2}

_NOT_SEEN = (
    "shell writes are not seen here — outside a git repository only the "
    "file tools' writes are reviewed"
)


def _store(app):
    from yvsai.core.security.findings import Store

    return Store(getattr(app, "_scope", "") or paths.current_scope())


def _root() -> Path | None:
    """The repository the terminal is in, or None outside one."""
    from yvsai.core.security import snapshot

    try:
        return snapshot.repo_root(Path.cwd())
    except Exception:  # noqa: BLE001
        return None


def _path_of(root: Path | None, f) -> str:
    """Where a finding's file is on this disk: under the repository's root when
    there is one, the working folder otherwise."""
    base = root if root is not None else Path(os.getcwd())
    return str(base / f.file)


def _ordered(found: list) -> list:
    """Open first, then dismissed, then fixed; newest first in each."""

    def number(f) -> int:
        digits = "".join(ch for ch in str(f.id) if ch.isdigit())
        return int(digits) if digits else 0

    return sorted(
        found,
        key=lambda f: (
            _STANDING.get(f.status, 3),
            -float(f.found_at or 0.0),
            -number(f),
        ),
    )


def _state(f) -> str:
    """`open`, or a closed finding's status and whose word closed it."""
    if f.status == "open" or not f.closed_by:
        return f.status
    return f"{f.status} · {f.closed_by}"


def _flat(text) -> str:
    from yvsai.ui.dialog import one_line

    return one_line(text)


def _loc(f) -> str:
    """`file:line` as one line of text, for drawing only."""
    return f"{_flat(f.file)}:{f.line}"


def _about(f) -> str:
    if f.status != "open" and f.reason:
        return f"reason: {_flat(f.reason)}"
    return _flat(f.why)


def _models(app) -> list[Item]:
    from yvsai.commands.loop import _provider_models

    rows = [
        Item(
            "default",
            label="model · default (the session's own)",
            hint="reads the turn's own request, so the review is a cache hit",
        )
    ]
    for pair in _provider_models(app):
        rows.append(
            Item(
                value=pair,
                label=f"model · {pair}",
                hint="reviews the diff and the changed files only",
            )
        )
    return rows


@command(
    "security",
    "the security review of the code the model changes, and its findings",
    group="wards",
    choices=lambda app: [
        Item("model", hint="which model reviews the code", choices=_models),
        Item("dismiss", hint="close a finding", prompt="id and your reason"),
        Item("reopen", hint="open a closed finding again", prompt="id"),
    ],
    verbs={
        "review": "reviews the branch, or a path, commit or range, now, "
        "even with the automatic review off",
        "on": "reviews every turn that changes code",
        "off": "stops the automatic review",
        "model": "names the model that reviews, or off for the session's own",
        "dismiss": "closes a finding with your reason",
        "reopen": "opens a closed finding again",
    },
    view=True,
    live=("on", "off", "model", "dismiss", "reopen"),
    dialog=True,
)
def cmd_security(app, arg: str = "") -> None:
    import yvsai.commands as C

    said = (arg or "").strip()
    if not said and C.open_dialog(app, lambda: _spec(app)):
        return
    verb, _, rest = said.partition(" ")
    verb, rest = verb.lower(), rest.strip()
    if verb == "on":
        _switch(app, True)
    elif verb == "off":
        _switch(app, False)
    elif verb == "model":
        _set_model(app, rest)
    elif verb == "dismiss":
        _dismiss(app, rest)
    elif verb == "reopen":
        _reopen(app, rest)
    elif verb == "review":
        _review(app, rest)
    elif verb:
        render.error(
            f"unknown: /security {verb} — "
            f"review · on · off · model · dismiss · reopen",
            app.t,
        )
    else:
        _panel(app)


# -- the switch and the reviewer -------------------------------------------


def _switch(app, on: bool) -> None:
    from yvsai.store import settings as store

    t, R = app.t, render
    app.settings["security_review"] = on
    store.save_settings(app.settings)
    if on:
        R.ok(
            "security review on — the code each turn changes is reviewed "
            "when the turn ends; /security lists what it finds",
            t,
        )
        R.info(
            "  code from a conversation on this machine goes to a hosted "
            "reviewer only after you say so on a card",
            t,
        )
        return
    R.ok("security review off — /security review still reviews on request", t)


def _set_model(app, rest: str) -> None:
    from yvsai.commands.advisor import model_pair, say_model_refused
    from yvsai.store import settings as store

    t, R = app.t, render
    if not rest:
        cur = str(app.settings.get("security_model", "") or "")
        R.info(
            f"security model: {cur or 'the session' + chr(39) + 's own'}", t
        )
        R.info("  pick from /security model, or give a provider:model", t)
        return
    if rest.lower() in _OWN:
        app.settings["security_model"] = ""
        store.save_settings(app.settings)
        R.ok("security model: the session's own", t)
        return
    pair, why = model_pair(rest, "/security model")
    if why:
        say_model_refused(why, "/security model", t)
        return
    app.settings["security_model"] = pair
    store.save_settings(app.settings)
    R.ok(f"security model: {pair} — it reviews the diff and the files", t)


# -- a dismissal and its undo ------------------------------------------------


def _open_finding(store, fid: str):
    from yvsai.core.security.findings import _norm_id

    want = _norm_id(fid)
    return next(
        (f for f in store.findings() if f.id == want and f.status == "open"),
        None,
    )


def _ask_reason(app, f) -> str | None:
    """The user's reason, typed on a card; None with nobody to ask."""
    from yvsai.core.ask import Question

    screen = getattr(app, "screen", None)
    ask = getattr(screen, "ask_question", None)
    if not callable(ask):
        return None
    try:
        answers = ask(
            Question(
                question=f"Why does {f.id} not apply to this code? — "
                f"{_flat(f.title)} ({_loc(f)})",
                kind="text",
                header="dismiss",
            )
        )
    except Exception:  # noqa: BLE001
        return None
    _, typed = (answers or [([], "")])[0]
    return str(typed or "")


def _dismiss(app, rest: str) -> None:
    t, R = app.t, render
    fid, _, reason = rest.partition(" ")
    reason = reason.strip()
    if not fid:
        R.error("usage: /security dismiss <id> <your reason>", t)
        return
    store = _store(app)
    if not reason:
        f = _open_finding(store, fid)
        typed = _ask_reason(app, f) if f is not None else None
        if typed is not None and not typed.strip():
            R.info(f"not dismissed — {f.id} needs your reason", t)
            return
        reason = (typed or "").strip()
    from yvsai.tools.security import kept_reason

    try:
        f = store.dismiss(fid, kept_reason(reason), by="person")
    except ValueError as e:
        R.error(str(e), t)
        return
    trace.event("security_dismiss", id=f.id, by="person", status=f.status)
    R.ok(f"{f.id} dismissed — /security reopen {f.id} puts it back", t)


def _reopen(app, rest: str) -> None:
    t, R = app.t, render
    fid = rest.split(maxsplit=1)[0] if rest else ""
    if not fid:
        R.error("usage: /security reopen <id>", t)
        return
    try:
        f = _store(app).reopen(fid)
    except ValueError as e:
        R.error(str(e), t)
        return
    trace.event("security_reopen", id=f.id, by="person")
    R.ok(f"{f.id} is open again", t)


_BASES = ("main", "master")
_NO_BASE = (
    "nothing reviewed — this branch has no upstream, main or master to be "
    "measured from; name what to review: /security review <commit> or "
    "/security review <a>..<b>"
)


def _commit(root: Path, name: str) -> str | None:
    """The commit `name` names, or None."""
    from yvsai.core.security import snapshot

    if not name:
        return None
    return (
        snapshot.git(
            root,
            "rev-parse",
            "--verify",
            "--quiet",
            "--end-of-options",
            f"{name}^{{commit}}",
        )
        or None
    )


def _merge_base(root: Path, a: str, b: str) -> str | None:
    """Where two commits parted, both already resolved to object ids."""
    from yvsai.core.security import snapshot

    return snapshot.git(root, "merge-base", "--end-of-options", a, b) or None


def _base(root: Path) -> str | None:
    for other in ("@{u}", *_BASES):
        if _commit(root, other) is None:
            continue
        base = _merge_base(root, "HEAD", other)
        if base:
            return base
    return None


def _narrowing(root: Path, word: str) -> str | None:
    """`word` as a repository path, read from where the terminal is, or None
    when it is outside the repository."""
    full = (Path(os.getcwd()) / word).resolve()
    try:
        rel = full.relative_to(root.resolve()).as_posix()
    except ValueError:
        return None
    return "" if rel == "." else rel


def _target(root: Path, objects: Path, rest: str):
    """`(start, end, path, committed, said)` for what `/security review` was
    given, or `(None, None, None, False, why)` where it names nothing."""
    from yvsai.core.security import snapshot

    word = rest.split(maxsplit=1)[0] if rest else ""
    here = Path(os.getcwd())
    if ".." in word and not (here / word).exists():
        # `a..b` is b's tree against a's; `a...b`, as git diff reads
        # it, against where the two parted.
        a, dots, b = word.partition("...")
        if not dots:
            a, _, b = word.partition("..")
        ca, cb = _commit(root, a or "HEAD"), _commit(root, b or "HEAD")
        if ca is not None and cb is not None and dots:
            ca = _merge_base(root, ca, cb)
        ta = snapshot.tree_of(root, ca) if ca else None
        tb = snapshot.tree_of(root, cb) if cb else None
        if ta is None or tb is None:
            return (
                None,
                None,
                None,
                False,
                f"{word} is not a range of commits here",
            )
        return ta, tb, "", True, f"the commits {word}"
    sha = _commit(root, word) if word else None
    if sha is not None and not (here / word).exists():
        tree = snapshot.tree_of(root, sha)
        if tree is None:
            return None, None, None, False, f"{word} names no commit here"
        parent = snapshot.tree_of(root, f"{sha}^") or snapshot.EMPTY_TREE
        return parent, tree, "", True, f"the commit {sha[:12]}"
    path = ""
    if word:
        path = _narrowing(root, word)
        if path is None:
            return (
                None,
                None,
                None,
                False,
                f"{word} is outside this repository",
            )
    base = _base(root)
    start = snapshot.tree_of(root, base) if base else None
    if start is None:
        return None, None, None, False, _NO_BASE
    end = snapshot.take(root, objects)
    if end is None:
        why = snapshot.last_refusal() or "git refused it"
        return (
            None,
            None,
            None,
            False,
            f"the working tree could not be snapshotted: {why}",
        )
    if base == _commit(root, "HEAD"):
        said = "what is not committed since HEAD"
    else:
        said = f"the branch since {base[:12]} and what is not committed"
    return start, end, path, False, (f"{path} on {said}" if path else said)


def _reader(root: Path, objects: Path, tree: str):
    """`read(path)` for the checks a commit or a range is put through: the
    file's text exactly as `tree` holds it, `deliver.ABSENT` where the tree
    holds no such file, or None where that cannot be said."""
    from yvsai.core.security import deliver, review, snapshot

    def read(path: str):
        listed = snapshot.git(
            root,
            "--literal-pathspecs",
            "ls-tree",
            "-z",
            "--name-only",
            "--end-of-options",
            tree,
            "--",
            path,
        )
        if listed is None:
            return None
        # Exactly empty. A file that is there leaves at least its NUL,
        # which no strip takes.
        if listed == "":
            return deliver.ABSENT
        if path not in listed.split("\0"):
            return None
        return snapshot.blob(
            root, tree, path, objects=objects, max_bytes=review.TEXT_MAX
        )

    return read


def _review(app, rest: str) -> None:
    from yvsai.core.security import scope, snapshot

    t, R = app.t, render
    root = _root()
    if root is None:
        R.error(
            "not a git repository — /security review reads a branch; here "
            "the file tools' writes are reviewed at each turn's end",
            t,
        )
        return
    store = _store(app)
    objects = snapshot.objects_dir(
        getattr(app, "_scope", "") or paths.current_scope()
    )
    start, end, path, committed, said = _target(root, objects, rest)
    if start is None:
        R.error(said, t)
        return
    got = scope.turn_hunks(root, objects, start, end, store, manual=True)
    # Every text file as well, for the checks that need no model: a key
    # pasted into a README is still a key, and only the model's review
    # needs code.
    every = scope.turn_hunks(
        root, objects, start, end, store, manual=True, code_only=False
    )
    failed = got.failed or every.failed
    if failed:
        R.error(
            f"not reviewed: {said} — git could not diff it: {_flat(failed)}",
            t,
        )
        return

    def under(p: str) -> bool:
        return not path or p == path or p.startswith(path + "/")

    hunks = [h for h in got.hunks if under(h.path)]
    text = [h for h in every.hunks if under(h.path)]
    unread = [u for u in got.unreviewable if under(u.path)]
    for u in unread:
        R.warn(f"not reviewed: {u.why} · {_flat(u.path)}", t)
    if not hunks and not text:
        if not unread:
            R.info(f"nothing to review in {said} — no code changed", t)
        return
    if hunks:
        files = len({h.path for h in hunks})
        R.info(
            f"reviewing {said}: {files} file{'' if files == 1 else 's'}, "
            f"{len(hunks)} hunk{'' if len(hunks) == 1 else 's'}",
            t,
        )
    from yvsai.core.security import deliver

    deliver.manual(
        app,
        hunks,
        root=root,
        trees={h.key: (start, end) for h in [*hunks, *text]},
        text=text,
        what=said,
        # A commit or a range ends at a tree that is not the working
        # tree, so its checks read that tree, exactly
        read=_reader(root, objects, end) if committed else None,
    )
    if not hunks:
        files = len({h.path for h in text})
        none = "" if unread else "no code changed; "
        R.info(
            f"{said}: {none}checked {files} "
            f"file{'' if files == 1 else 's'} for secrets and pins",
            t,
        )


# -- the panel ---------------------------------------------------------------


def _rows(app) -> tuple[list[str], dict[int, str]]:
    """The panel's lines, and the file each finding's line opens."""
    root = _root()
    store = _store(app)
    found = _ordered(store.findings())
    rows: list[str] = []
    targets: dict[int, str] = {}
    if root is None:
        rows += [f"  {_NOT_SEEN}", ""]
    # Hunks three reviews could not read are sent again by nothing but a
    # review the user asks for, so the panel says they are waiting.
    aside = len(store.aside())
    if aside:
        rows += [
            f"  not reviewed, set aside · {aside} "
            f"hunk{'' if aside == 1 else 's'} — /security review retries "
            f"{'it' if aside == 1 else 'them'}",
            "",
        ]
    if not found:
        rows.append(
            "  no findings in this project — /security review reviews the "
            "branch now"
        )
        return rows, targets
    # A file name may hold any byte but `/` and NUL, and a line break in
    # one would split its row and move every row below off the file it
    # opens
    locs = [_loc(f) for f in found]
    loc_w = min(40, max(len(x) for x in locs))
    state_w = max(len(_state(f)) for f in found)
    for f, loc in zip(found, locs, strict=True):
        where = _path_of(root, f)
        targets[len(rows)] = where
        rows.append(
            f"  {f.id:<5}{f.severity:<8}{_state(f):<{state_w}}  "
            f"{loc:<{loc_w}}  {_flat(f.title)}"
        )
        # Whose word closed it is on the row; why is under it, because
        # that is what the user reads before reopening one.
        if f.status != "open" and f.reason:
            targets[len(rows)] = where
            rows.append(f"{'':15}reason: {_flat(f.reason)}")
    rows += [
        "",
        "  Enter opens the file · /security dismiss <id> <reason> · "
        "/security reopen <id>",
    ]
    return rows, targets


def _panel(app) -> None:
    import yvsai.commands as C

    rows, targets = _rows(app)
    screen = getattr(app, "screen", None)
    if screen is None:
        C.show_panel(app, "security", rows)
        return

    def pick(i: int) -> None:
        where = targets.get(i)
        if where:
            C.submit(app, f"/open {where}", lambda: screen.open_link(where))

    screen.show_aside(
        "security", "\n".join(rows), rows=C.PANEL_ROWS, wrap=False, pick=pick
    )


# -- the dialog --------------------------------------------------------------


def _group(f) -> str:
    if f.status == "open":
        return _flat(f.severity).capitalize() or "Open"
    return _flat(f.status).capitalize()


def _by_severity(found: list) -> list:
    """`_ordered`, with the open findings by severity, high first, so a
    heading's rows sit together; newest first under each."""
    from yvsai.core.security.findings import SEVERITIES

    def rank(f) -> int:
        if f.severity in SEVERITIES:
            return SEVERITIES.index(f.severity)
        return len(SEVERITIES)

    ordered = _ordered(found)
    open_ = [f for f in ordered if f.status == "open"]
    shut = [f for f in ordered if f.status != "open"]
    return sorted(open_, key=rank) + shut


def _finding_page(f, root):
    """One finding: what was found, where and why, then what can be done to it,
    each the line a user types."""
    from yvsai.ui import dialog as D

    loc = _loc(f)
    where = _path_of(root, f)
    facts = [
        ("Severity", _flat(f.severity)),
        ("State", _state(f)),
        ("File", loc),
        ("Source", _flat(f.source)),
    ]
    if _flat(f.fix):
        facts.append(("Fix", _flat(f.fix)))
    if f.status != "open" and f.reason:
        facts.append(("Reason", _flat(f.reason)))
    rows = [
        D.Row(
            f"open:{f.id}",
            "Open the file",
            D.ACTION,
            help=f"Open {loc} in the desktop's opener; it opens the file, "
            "not the line.",
            line=lambda _v: f"/open {where}",
            # `/open` waits for a running turn.
            live=False,
        )
    ]
    if f.status == "open":
        rows.append(
            D.Row(
                f"dismiss:{f.id}",
                "Dismiss…",
                D.ACTION,
                help="It does not apply here: it asks your reason on a "
                f"card, and /security reopen {f.id} puts it back.",
                line=lambda _v: f"/security dismiss {f.id}",
                closes=True,
            )
        )
    else:
        rows.append(
            D.Row(
                f"reopen:{f.id}",
                "Reopen",
                D.ACTION,
                help="Open it again, as it was found.",
                line=lambda _v: f"/security reopen {f.id}",
                closes=True,
            )
        )
    rows.append(D.back_row())
    return D.Page(
        D.DETAIL,
        _flat(f.title),
        subtitle=f"{f.id} · {_flat(f.severity)}",
        about=_flat(f.why),
        facts=facts,
        tabs=[("", rows)],
    )


def _spec(app):
    """The findings by severity, each a page of what was found and what can be
    done to it, then the review's own rows."""
    from yvsai.commands.loop import _provider_models
    from yvsai.ui import dialog as D

    st = app.settings
    root = _root()
    found = _by_severity(_store(app).findings())
    rows = []
    for f in found:
        rows.append(
            D.Row(
                f.id,
                _flat(f.title),
                D.ACTION,
                help=f"{_state(f)} · {f.source} · {_about(f)}",
                tail=f"{f.id} · {_loc(f)}",
                page=lambda f=f: _finding_page(f, root),
                group=_group(f),
                words=f"{f.id} {f.severity} {f.status} {f.source} "
                f"{_flat(f.file)}",
            )
        )
    pairs = ["default", *_provider_models(app)]
    switch_said = (
        "Review the code each turn changes as the turn ends, and tell the "
        "model what was found; a hosted reviewer gets code from here only "
        "after a card."
    )
    if root is None:
        # First, as the description is two rows: outside a repository
        # it is what the switch cannot do.
        switch_said = (
            "Outside a git repository only the file tools' writes are "
            f"seen. {switch_said}"
        )
    review = [
        D.Row(
            "security_review",
            "Review each turn",
            D.TOGGLE,
            help=switch_said,
            get=lambda: bool(st.get("security_review", False)),
            line=lambda v: f"/security {'on' if v else 'off'}",
        ),
        D.Row(
            "security_model",
            "Reviewer",
            D.CHOICE,
            help="Which model reviews: default is the session's own, which "
            "reads the turn's own request; another sees the diff and the "
            "changed files only.",
            get=lambda: str(st.get("security_model", "") or "") or "default",
            default="default",
            values=pairs,
            line=lambda v: f"/security model {v}",
        ),
        D.Row(
            "review",
            "Review now",
            D.ACTION,
            help="Review the branch against its base, and everything not yet "
            "committed, now. A model call: it waits for a running turn.",
            line=lambda _v: "/security review",
            closes=True,
            live=False,
        ),
    ]
    tabs = ([("Findings", rows)] if rows else []) + [("Review", review)]
    still = sum(1 for f in found if f.status == "open")
    if still:
        subtitle = f"{still} open"
    elif found:
        subtitle = "nothing open"
    else:
        subtitle = "nothing found"
    return D.Spec(
        "Security review",
        tabs,
        subtitle=subtitle,
        placeholder="Search findings…",
        about=_NOT_SEEN.capitalize() + "." if root is None else "",
    )
