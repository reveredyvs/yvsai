"""Model commands."""

from __future__ import annotations

import os

from yvsai.commands import command
from yvsai.ui import render
from yvsai.ui.screen import CANCELLED
from yvsai.ui.palette import Item


def _providers() -> dict:
    """Seam for the tests, and one import site for the palette."""
    from yvsai.backend import providers as prov

    return prov.providers.items


def _model_picker(app) -> list[Item]:
    """What `/model ` offers: the verb first, then everything to switch to."""
    return [
        Item("vision", hint="whether images are sent — on, off, or auto"),
        Item(
            "pull",
            hint="download a GGUF model from a Hugging Face link and load it",
            prompt="huggingface.co/owner/repo, or owner/repo:Q4_K_M",
        ),
        *_models(app),
    ]


def _models(app) -> list[Item]:
    """Everything you could switch to, local and hosted, as palette rows."""
    from yvsai.backend import providers as prov

    out = []
    for i, m in enumerate(app.models):
        mark = "→ " if m is app.model else "  "
        out.append(
            Item(
                value=str(i),
                label=f"{mark}{m.name}",
                hint=f"{m.size_gb:.1f} GB{'  ' + m.profile.get('_note', '')}",
            )
        )
    try:
        items = _providers()
    except Exception:  # noqa: BLE001
        return out
    active = getattr(app, "remote", None)
    for name, p in sorted(items.items()):
        listed = list(p.models) or ([p.model] if p.model else [])
        if not listed:
            # Offered anyway. A provider with a key and no fetched
            # list is exactly the one you need to reach.
            out.append(
                Item(
                    value=name,
                    label=f"  {name}",
                    hint="no models known — /provider refresh",
                )
            )
            continue
        for mdl in listed:
            here = (
                active is not None
                and getattr(active, "name", "") == name
                and mdl == p.model
            )
            out.append(
                Item(
                    value=f"{name}:{mdl}",
                    label=f"{'→ ' if here else '  '}{prov.model_label(p, mdl)}",
                    hint=model_hint(p, mdl),
                )
            )
    return out


def model_hint(p, mdl: str) -> str:
    """`128k · $3/$15`: window and price per million, as far as they go."""
    from yvsai.backend import providers as prov
    from yvsai.backend.providers import fmt_window

    # The window may be published by another endpoint that lists the same
    # model
    win = fmt_window(p.window(mdl, catalogue=prov.providers.items))
    price = p.price(mdl, catalogue=prov.providers.items)
    if p.tier() == "subscription":
        cost = f"subscription · {price}" if price else "subscription"
    else:
        cost = price
    # What it will accept.
    sees = p.sees(mdl)
    eyes = "" if sees is None else ("vision" if sees else "text only")
    bits = [b for b in (win, cost, eyes) if b]
    return " · ".join(bits) if bits else "hosted"


def set_vision(app, arg: str) -> bool:
    """`/model vision on|off|auto` for the model in use."""
    from yvsai.backend import providers as prov

    t, R = app.t, render
    want = arg.strip().lower()
    p = getattr(app, "remote", None)
    if p is None:
        R.error("vision is a fact about a hosted model — none is active", t)
        return True
    if want not in ("on", "off", "auto"):
        cur = p.sees()
        now = "not stated" if cur is None else ("yes" if cur else "no")
        R.info(f"{p.name}:{p.model} sees images: {now}", t)
        R.info("/model vision on | off | auto", t)
        return True
    from yvsai.core import changes

    cur = p.sees()
    was = "auto" if cur is None else ("on" if cur else "off")
    p.declare_vision(
        p.model, {"on": True, "off": False}[want] if want != "auto" else None
    )
    prov.providers.save()
    # A Set row, the model it is about on its result column; turning it off
    # with pictures already in the conversation says so under it.
    changes.changed(
        app,
        "vision",
        was,
        want,
        tail=str(p.model),
        meaning=f"for {p.name}:{p.model}",
        note=images_note(app, p) if want == "off" else "",
    )
    return True


def set_flags(app, arg: str) -> bool:
    """`/model flags [<llama-server line> | clear]`."""
    from yvsai.backend import modelflags

    t, R = app.t, render
    text = str(arg or "").strip()
    current = getattr(app, "model", None)
    if text.lower() in ("", "clear"):
        if current is None:
            R.error(
                "no local model is in use — /model flags -m <path> … "
                "names one",
                t,
            )
            return True
        if text:
            had = modelflags.clear(current.name)
            R.ok(
                f"{current.name}: launch flags cleared — the computed "
                f"profile is used"
                if had
                else f"{current.name} had no launch flags",
                t,
            )
            return True
        got = modelflags.get(current.name)
        if got is None:
            R.info(f"{current.name}: launch flags: none", t)
            R.info("/model flags <llama-server line> | clear", t)
        else:
            R.info(f"{current.name}: launch flags: {got.line}", t)
        return True
    try:
        got = modelflags.parse(text)
    except modelflags.Refused as e:
        R.error(f"not saved: {e}", t)
        return True
    target = current
    if got.model:
        want = os.path.realpath(got.model)
        target = next(
            (
                m
                for m in getattr(app, "models", [])
                if os.path.realpath(str(m.path)) == want
            ),
            None,
        )
        if target is None:
            R.error(
                f"not saved: {got.model} is not a model in /model's list",
                t,
            )
            return True
    if target is None:
        R.error(
            "not saved: no local model is in use, and the line names none "
            "with -m <path>",
            t,
        )
        return True
    modelflags.save(target.name, text)
    extra = f" · passed as written: {' '.join(got.extra)}" if got.extra else ""
    R.ok(f"{target.name}: launch flags saved — {got.line}", t)
    if extra:
        R.info(extra.lstrip(" ·"), t)
    if target is current and getattr(app, "remote", None) is None:
        R.info("/restart applies them to the server that is running", t)
    return True


def set_fast(app, arg: str) -> bool:
    """`/model fast on|off` for the model in use."""
    from yvsai.backend import providers as prov
    from yvsai.core import changes

    t, R = app.t, render
    want = arg.strip().lower()
    p = getattr(app, "remote", None)
    if p is None:
        R.error("fast mode is a hosted model's — none is active", t)
        return True
    mid = str(p.model or "")
    listed = (p.facts().get("modes") or {}).get("fast")
    was = "on" if mid in p.fast else "off"
    if want not in ("on", "off"):
        R.info(f"{p.name}:{mid} fast mode: {was}", t)
        R.info("/model fast on | off", t)
        return True
    if want == "on" and not isinstance(listed, dict):
        R.error(f"{mid} has no fast mode on the public model list", t)
        return True
    if want == "on" and mid not in p.fast:
        p.fast.append(mid)
    elif want == "off" and mid in p.fast:
        p.fast.remove(mid)
    if want != was:
        prov.providers.save()
    sent = ""
    if want == "on":
        keys = [
            *(listed.get("body") or {}),
            *(listed.get("headers") or {}),
        ]
        sent = "sends " + ", ".join(map(str, keys)) if keys else ""
    changes.changed(
        app,
        "fast",
        was,
        want,
        tail=mid,
        meaning=f"for {p.name}:{mid}" + (f" — {sent}" if sent else ""),
        hint=sent,
    )
    return True


def resolve_choice(arg: str, n_local: int, providers: dict):
    """What `/model <arg>` means."""
    a = str(arg or "").strip()
    if not a:
        return ("list", "", "")
    if a.isdigit():
        i = int(a)
        if 0 <= i < n_local:
            return ("local", i, "")
        return ("error", f"no local model {a} — there are {n_local}", "")
    name, _, model = a.partition(":")
    name = name.strip()
    p = providers.get(name)
    if p is None:
        known = ", ".join(sorted(providers)) or "none configured"
        return (
            "error",
            f"no provider {name!r} — configured: {known}",
            "",
        )
    return ("hosted", name, model.strip() or p.model)


def render_choices(local, providers: dict, active, local_current) -> list[str]:
    """Every model you could switch to, local and hosted, in one listing."""
    from yvsai.backend import providers as prov

    out: list[str] = []
    if local:
        out.append("local:")
        for i, name in enumerate(local):
            mark = "←" if name == local_current else " "
            out.append(f"  {i}  {name} {mark}".rstrip())
    for name, p in sorted(providers.items()):
        head = f"{name}:" + (" (active)" if name == active else "")
        out.append(head)
        listed = p.models or ([p.model] if p.model else [])
        if not listed:
            out.append(f"  {name}  (no models known — /provider refresh)")
            continue
        for m in listed:
            mark = "←" if name == active and m == p.model else " "
            out.append(f"  {prov.model_label(p, m)} {mark}".rstrip())
    return out


def _model_tabs(app):
    """What can answer you: on this machine, or over the wire."""
    from yvsai.backend import providers as prov

    local, local_go = [], []
    for i, m in enumerate(app.models):
        here = m is app.model
        note = m.profile.get("_note", "")
        local.append(
            f"  {'⧫' if here else '·'} {i:<3}{m.name}  "
            f"{m.size_gb:.1f} GB{'  ' + note if note else ''}"
        )
        local_go.append(str(i))
    if not local:
        local, local_go = ["  no local models"], [None]

    hosted, hosted_go = [], []
    for name, prv in sorted(prov.providers.items.items()):
        active = name == prov.providers.active
        hosted.append(f"  {name}{' (active)' if active else ''}")
        hosted_go.append(None)
        listed = prv.models or ([prv.model] if prv.model else [])
        if not listed:
            hosted.append("      no models known — /provider refresh")
            hosted_go.append(None)
            continue
        for m in listed:
            here = active and m == prv.model
            hosted.append(
                f"    {'⧫' if here else '·'} {prov.model_label(prv, m)}"
            )
            hosted_go.append(f"{name}:{m}")
    if not hosted:
        hosted = ["  no providers — /provider add <name> [url]"]
        hosted_go = [None]

    def fire(table):
        def go(i):
            if 0 <= i < len(table) and table[i]:
                import yvsai.commands as C

                C.submit(
                    app,
                    f"/model {table[i]}",
                    lambda: cmd_model(app, table[i]),
                )

        return go

    return [
        ("local", local, fire(local_go)),
        ("hosted", hosted, fire(hosted_go)),
    ]


def _can_words(fact: dict) -> list[str]:
    """What a model can do, in words on its row, from what the endpoint or the
    public list STATES: `tools` or `no tools`, and `thinks` where it reasons.
    """
    out = []
    if fact.get("tools") is True:
        out.append("tools")
    elif fact.get("tools") is False:
        out.append("no tools")
    if fact.get("reasoning") is True:
        out.append("thinks")
    return out


def _about_model(fact: dict, where: str) -> str:
    """Said to the user only: nothing here reaches the model."""
    bits = [
        str(fact.get("name") or ""),
        f"released {fact['released']}" if fact.get("released") else "",
        f"knowledge to {fact['knowledge']}" if fact.get("knowledge") else "",
        "open weights" if fact.get("open_weights") is True else "",
        where,
    ]
    head = " · ".join(b for b in bits if b)
    desc = str(fact.get("description") or "")
    return f"{head} — {desc}" if desc else head


# A family keeps its newest two models on the list; an older one, or a
# deprecated one, is a page down under "Older models".
FAMILY_KEEPS = 2


def _newness(model_id: str) -> tuple:
    """How new `model_id` reads by its own name, where nothing dates it: its
    version numbers in order (`5-5` over `5` over `4-6`), then a date (eight
    digits) to break a tie, an undated id over its dated twin."""
    import re

    last = str(model_id).rsplit("/", 1)[-1].lower()
    parts = re.split(r"[^a-z0-9]+", last)
    nums = tuple(int(x) for x in parts if x.isdigit() and len(x) < 6)
    dates = [int(x) for x in parts if x.isdigit() and len(x) == 8]
    return (nums, 0 if dates else 1, max(dates, default=0))


def _family(fact: dict, model: str) -> str:
    import re

    said = str(fact.get("family") or "").strip()
    src = said or model.rsplit("/", 1)[-1]
    words = [w for w in re.split(r"[-_\s.:]+", src.lower()) if w]
    words = [w for w in words if not w[0].isdigit()]
    if len(words) > 1:
        words = words[1:]
    if not words:
        return ""
    return " ".join(
        w.upper() if len(w) <= 3 else w.capitalize() for w in words
    )


def _effort_dial(app, prv, model: str):
    """← → on a model's row: the effort, from that model's own levels, each
    step the typed `/think <level>`."""
    from yvsai.commands import config as CFG
    from yvsai.core import reasoning as rz
    from yvsai.ui import dialog as D
    from yvsai.ui import slider as S

    def values():
        return CFG.think_levels(app, prv, model)

    def now() -> str:
        # What this model would be sent: the global level, moved to the
        # nearest the model has, a tie to the lower
        # (`reasoning.nearest`).
        level = rz.effective(
            getattr(app, "settings", {}) or {}, getattr(app, "remote", None)
        )
        have = [v for v in values() if v != "none"]
        return rz.nearest(level, have) if have else level

    def role(level: str) -> str:
        lv = values()
        return S.heat(len(lv))[lv.index(level)] if level in lv else "muted"

    return D.Dial(
        get=now,
        values=values,
        line=lambda level: f"/think {level}",
        role=role,
        name="effort",
    )


def _arranged(name: str, rows: list, facts: dict, in_use: str):
    """A provider's rows in order: the model in use first, then each family
    under its heading and an "Older models" row whose page holds the deprecated
    ones and those past a family's newest two."""
    from yvsai.ui import dialog as D

    first = [r for r in rows if r.key == in_use]
    fams: dict[str, list] = {}
    for r in rows:
        if r.key == in_use:
            continue
        fams.setdefault(facts[r.key]["family"], []).append(r)

    def released(r) -> str:
        return facts[r.key]["released"]

    def newness(r) -> tuple:
        return facts[r.key]["newness"]

    def known(r) -> bool:
        # Something says where it stands: a date, or a version in its
        # id.
        return bool(released(r) or newness(r)[0])

    keep, older = {}, []
    for fam, members in fams.items():
        # A date decides where every member has one
        if all(released(r) for r in members):
            members = sorted(
                members, key=lambda r: (released(r), newness(r)), reverse=True
            )
        else:
            members = sorted(
                members, key=lambda r: (newness(r), released(r)), reverse=True
            )
        ranked = 0
        kept = []
        for r in members:
            if facts[r.key]["deprecated"]:
                older.append(r)
                continue
            if known(r):
                ranked += 1
                if ranked > FAMILY_KEEPS:
                    older.append(r)
                    continue
            kept.append(r)
        if kept:
            keep[fam] = kept
    order = sorted(
        keep,
        key=lambda fam: (
            max(released(r) for r in keep[fam]),
            max(newness(r) for r in keep[fam]),
        ),
        reverse=True,
    )
    grouped = any(len(keep[f]) > 1 for f in order) and len(order) > 1
    out = [_regroup(r, "") for r in first]
    for fam in order:
        out += [_regroup(r, fam if grouped else "") for r in keep[fam]]
    if older:
        older = sorted(
            older, key=lambda r: (released(r), newness(r)), reverse=True
        )
        ids = " ".join(r.label for r in older)

        def page(older=older):
            return D.Page(
                D.LIST,
                "Older models",
                subtitle=name,
                about="Deprecated, or older than their family's newest two.",
                tabs=[
                    ("", [_regroup(r, facts[r.key]["family"]) for r in older])
                ],
            )

        n = len(older)
        out.append(
            D.Row(
                f"{name}:older",
                "Older models",
                D.ACTION,
                help=f"{n} older or deprecated model{'s' * (n != 1)}.",
                page=page,
                words=f"older deprecated {ids}",
            )
        )
    return out


def _regroup(row, group: str):
    import dataclasses

    return dataclasses.replace(row, group=group) if row.group != group else row


def _pull_row():
    """`/model pull <link>` as a field: the typed form's line, held to its own
    reading of a link (`hub.parse`, which asks nothing of the network)."""
    from yvsai.ui import dialog as D

    def check(text: str) -> str:
        from yvsai.backend import hub

        link = str(text).strip()
        try:
            hub.parse(link)
        except hub.LinkError as e:
            raise ValueError(str(e)) from None
        return link

    return D.Row(
        "pull",
        "From Hugging Face",
        D.TEXT,
        help="Download a GGUF model from a Hugging Face link.",
        get=lambda: "",
        show=lambda _v: "",
        check=check,
        line=lambda v: f"/model pull {str(v).strip()}",
        closes=True,
        live=False,
        words="pull download hugging face gguf link",
        placeholder="huggingface.co/owner/repo, or owner/repo:Q4_K_M",
    )


def _flags_row(app):
    """`/model flags <line>` as a field, for the local model in use."""
    from yvsai.backend import modelflags
    from yvsai.ui import dialog as D

    name = app.model.name

    def kept() -> str:
        got = modelflags.get(name)
        return got.line if got else ""

    def check(text: str) -> str:
        line = str(text).strip()
        if line.lower() == "clear":
            return "clear"
        try:
            modelflags.parse(line)
        except modelflags.Refused as e:
            raise ValueError(str(e)) from None
        return line

    return D.Row(
        "flags",
        "Launch flags",
        D.TEXT,
        help=lambda: (
            kept()
            or "Paste a llama-server line to start this model with; "
            "it is kept for the model."
        ),
        get=kept,
        show=lambda _v: "",
        check=check,
        line=lambda v: f"/model flags {str(v).strip()}",
        closes=True,
        live=False,
        words="flags launch llama-server line settings layers context",
        placeholder="-ngl 99 -c 32768 -t 8, or clear",
    )


_IN_USE = "The model in use"


def _in_use_rows(p) -> list:
    """Vision and fast mode for the hosted model in use, each its typed `/model
    vision …` and `/model fast …`, under their own heading after the provider's
    models."""
    from yvsai.ui import dialog as D

    mid = str(getattr(p, "model", "") or "")
    if not mid:
        return []

    def declared() -> str:
        fact = p.info.get(mid) or {}
        if not fact.get("_vision_declared"):
            return "auto"
        return "on" if fact.get("vision") else "off"

    def said() -> str:
        # What auto amounts to now, in the room a description column
        # has: the model is the row above, under the same heading.
        sees = p.sees(mid)
        if sees is None:
            return "Whether pictures are sent to it. Auto: nothing says."
        now = "it sees them" if sees else "text only"
        return f"Whether pictures are sent to it. Auto: {now}."

    rows = [
        D.Row(
            "vision",
            "Vision",
            D.CHOICE,
            help=said,
            get=declared,
            values=("auto", "on", "off"),
            line=lambda v: f"/model vision {v}",
            live=False,
            words="vision images pictures sees",
            group=_IN_USE,
        )
    ]
    if isinstance((p.facts(mid).get("modes") or {}).get("fast"), dict):
        rows.append(
            D.Row(
                "fast",
                "Fast mode",
                D.TOGGLE,
                help="Quicker answers at a higher price, where the public "
                "list gives the model a fast mode.",
                get=lambda: mid in (getattr(p, "fast", None) or []),
                line=lambda v: f"/model fast {'on' if v else 'off'}",
                live=False,
                words="fast speed quick",
                group=_IN_USE,
            )
        )
    return rows


def _read_providers() -> None:
    """Take in what another terminal of this home added to providers.json
    before a list of providers is drawn."""
    from yvsai.backend import providers as prov

    try:
        prov.providers.refresh()
    except Exception:
        pass


def _model_spec(app):
    """What can answer you, local and hosted, as one list to filter: typing
    searches both tabs, Enter picks and closes."""
    from yvsai.backend import providers as prov
    from yvsai.ui import dialog as D

    _read_providers()
    local = []
    for i, m in enumerate(app.models):
        note = m.profile.get("_note", "")
        local.append(
            D.Row(
                f"local:{i}",
                m.name,
                D.PICK,
                help=f"{m.size_gb:.1f} GB on this machine"
                + (f" · {note}" if note else ""),
                get=lambda m=m: app.remote is None and app.model is m,
                line=lambda _v, i=i: f"/model {i}",
                closes=True,
                words="local",
                dial=_effort_dial(app, None, ""),
            )
        )
    hosted_tabs = []
    for name, prv in sorted(prov.providers.items.items()):
        listed = prv.models or ([prv.model] if prv.model else [])
        # A model pinned to its release date beside its own plain id is
        # one model listed twice. A dated id with no plain twin stays.
        plain = set(listed)
        twins: dict[str, list[str]] = {}
        for m in listed:
            base = prov._DATED.sub("", m)
            if base != m and base in plain:
                twins.setdefault(base, []).append(m)
        hidden = {d for ds in twins.values() for d in ds}
        rows = []
        facts: dict[str, dict] = {}
        owners = {
            (prv.info.get(m) or {}).get("owner", "")
            for m in listed
            if m not in hidden
        }
        shared = len(owners) == 1
        for m in listed:
            if m in hidden:
                continue
            owner = (prv.info.get(m) or {}).get("owner", "")
            # The plan is the tab, so its word is dropped from the
            # hint wherever it stands; what is left of it is the
            # price the tokens are worth.
            bits = [
                b
                for b in model_hint(prv, m).split(" · ")
                if b not in ("subscription", "hosted")
            ]
            fact = prv.facts(m)
            tail = " · ".join(
                ["deprecated"] * (fact.get("status") == "deprecated")
                + [owner] * bool(owner and not shared)
                + bits
                + _can_words(fact)
            )
            rows.append(
                D.Row(
                    f"{name}:{m}",
                    m,
                    D.PICK,
                    help=_about_model(
                        fact, f"{prov.model_label(prv, m)} at {prv.base_url}"
                    ),
                    tail=tail,
                    get=lambda name=name, m=m, prv=prv: (
                        getattr(app.remote, "name", None) == name
                        and prv.model == m
                    ),
                    line=lambda _v, name=name, m=m: f"/model {name}:{m}",
                    closes=True,
                    words=" ".join(["hosted", name, owner, *twins.get(m, [])]),
                    dial=_effort_dial(app, prv, m),
                )
            )
            facts[f"{name}:{m}"] = {
                "family": _family(fact, m),
                "released": str(fact.get("released") or ""),
                "deprecated": fact.get("status") == "deprecated",
                "newness": _newness(m),
            }
        in_use = (
            f"{name}:{prv.model}"
            if getattr(app.remote, "name", None) == name
            else ""
        )
        rows = _arranged(name, rows, facts, in_use)
        if in_use:
            # The typed forms act on `app.remote`, so the rows read
            # it.
            rows += _in_use_rows(app.remote)
        if rows:
            hosted_tabs.append((name, rows))
    remote = getattr(app, "remote", None)
    if remote is not None:
        start = f"{remote.name}:{getattr(remote, 'model', '')}"
    else:
        here = next(
            (i for i, m in enumerate(app.models) if m is app.model), None
        )
        start = f"local:{here}" if here is not None else ""
    # Pulling a model is where local models come from, so its row ends the
    # local tab, and the tab is there with no model in it
    if getattr(app, "remote", None) is None and app.model is not None:
        local.append(_flags_row(app))
    local.append(_pull_row())
    if len(local) > 1:
        tabs = [("local", local)] + hosted_tabs
    else:
        tabs = hosted_tabs + [("local", local)]
    if remote is not None:
        mine = [tb for tb in hosted_tabs if tb[0] == remote.name]
        tabs = mine + [tb for tb in tabs if tb not in mine]
    return D.Spec(
        "Model",
        [(n, rows) for n, rows in tabs if rows],
        start=start,
        placeholder="Search models…",
        about="Type to search both lists. /provider refresh asks an "
        "endpoint for its models again.",
    )


@command(
    "model",
    "models — /model N local, /model provider:model hosted",
    group="model",
    panel=True,
    choices=_model_picker,
    verbs={
        "vision": "whether images are sent — on, off, or auto",
        "fast": "the model's fast mode, where it has one — on or off",
        "pull": "download a GGUF model from a Hugging Face link and load it "
        "— huggingface.co/owner/repo, or owner/repo:Q4_K_M",
        "flags": "a local model's own llama-server line, kept and used at "
        "every load — paste it, or clear",
    },
    free=True,
    view=True,
    dialog=True,
    switch=lambda arg: (
        (
            arg.split()[:1] == ["vision"]
            and arg.split()[1:2] in (["on"], ["off"], ["auto"])
        )
        or (
            arg.split()[:1] == ["fast"]
            and arg.split()[1:2] in (["on"], ["off"])
        )
    ),
)
def cmd_model(app, arg: str = ""):
    t, R = app.t, render
    from yvsai.backend import providers as prov
    import yvsai.commands as C

    # With nothing to list, a fresh home's first `/model`, the panel's own
    # sentences say where models come from; an empty dialog would not.
    anything = bool(app.models) or any(
        p.models or p.model for p in prov.providers.items.values()
    )
    if (
        not arg.strip()
        and anything
        and C.open_dialog(app, lambda: _model_spec(app))
    ):
        return True

    if arg.strip().lower().startswith("vision"):
        return set_vision(app, arg.strip()[6:])
    words = arg.split(None, 1)
    if words and words[0].lower() == "fast":
        return set_fast(app, words[1] if len(words) > 1 else "")
    if words and words[0].lower() == "flags":
        return set_flags(app, words[1] if len(words) > 1 else "")
    if words and words[0].lower() == "pull":
        if len(words) < 2:
            R.error("usage: /model pull <Hugging Face link>", t)
            return True
        pull_model(app, words[1].strip())
        return True
    kind, a, b = resolve_choice(arg, len(app.models), prov.providers.items)

    if kind == "error":
        R.error(a, t)
        return True

    if kind == "list":
        import yvsai.commands as C

        screen = getattr(app, "screen", None)
        if screen is not None:
            screen.show_aside(
                "model",
                "",
                rows=C.PANEL_ROWS,
                wrap=False,
                tabs=_model_tabs(app),
            )
            return
        for i, m in enumerate(app.models):
            mark = t.bullet if m is app.model else " "
            note = m.profile.get("_note", "")
            R.console().print(
                f"  [{t.primary}]{mark}[/] [{t.accent}]{i}[/]  {m.name}  "
                f"[{t.muted}]{m.size_gb:.1f} GB{'  ' + note if note else ''}[/]"
            )
        for name, p in sorted(prov.providers.items.items()):
            head = name + (
                " (active)" if name == prov.providers.active else ""
            )
            R.console().print(f"  [{t.accent}]{head}[/]")
            listed = p.models or ([p.model] if p.model else [])
            if not listed:
                R.console().print(
                    f"    [{t.muted}]no models known — /provider refresh[/]"
                )
                continue
            for m in listed:
                here = name == prov.providers.active and m == p.model
                mark = t.bullet if here else " "
                R.console().print(
                    f"  [{t.primary}]{mark}[/] [{t.muted}]{name}:[/]{m}"
                )
        if prov.providers.items:
            R.info("/model N for a local one · /model provider:model", t)
        return

    from yvsai.core import plugin_hooks

    before = _model_now(app)
    if kind == "local":
        to = app.models[a].name
    else:
        to = f"{a}:{b or prov.providers.items[a].model or ''}"
    try:
        why = plugin_hooks.model_switch(app, before, to, arg.strip())
    except Exception:  # noqa: BLE001
        why = ""
    if why:
        plugin_hooks.refusal_row(t, why)
        return True

    if kind == "local":
        app.load(app.models[a])
        _switched(app, before, arg.strip())
        return

    p = prov.providers.items[a]
    was = p.model
    if b and b != p.model:
        p.model = b
        prov.providers.save()
    if not app.activate_provider(p):
        if p.model != was:
            p.model = was
            prov.providers.save()
        return
    _switched(app, before, arg.strip())
    say_about_images(app, p)
    say_about_tools(app, p)


def _model_now(app) -> str:
    """The model the conversation is on, as `/model` would name it."""
    remote = getattr(app, "remote", None)
    if remote is not None:
        return f"{getattr(remote, 'name', '')}:{getattr(remote, 'model', '')}"
    m = getattr(app, "model", None)
    return str(getattr(m, "name", "") or "")


def _switched(app, before: str, asked: str) -> None:
    """A switch that stood, for a plugin's PostModelSwitch hooks."""
    now = _model_now(app)
    if now == before:
        return
    try:
        from yvsai.core import plugin_hooks

        plugin_hooks.model_switched(app, before, now, asked)
    except Exception:  # noqa: BLE001
        pass


def count_images(history) -> int:
    """How many pictures are in the conversation already."""
    n = 0
    for m in history or []:
        if isinstance(getattr(m, "content", None), list):
            n += sum(
                1
                for part in m.content
                if isinstance(part, dict) and part.get("type") == "image_url"
            )
    return n


def say_about_images(app, p) -> None:
    """One line, when switching to a model that cannot see what is already in
    the conversation."""
    said = images_note(app, p)
    if said:
        render.warn(said, app.t)


def say_about_tools(app, p) -> None:
    """One warning row, when switching to a model the public list says cannot
    call tools."""
    try:
        if p.facts().get("tools") is not False:
            return
    except Exception:  # noqa: BLE001
        return
    render.warn(
        "this model cannot call tools; yvsai's tools will not work", app.t
    )


def images_note(app, p) -> str:
    """`say_about_images`' sentence, or "" where there is none to say."""
    try:
        if p.sees() is not False:
            return ""
        n = count_images(getattr(app, "history", []))
        if not n:
            return ""
        return (
            f"this model takes text only — the {n} image(s) in this "
            f"conversation will not be sent. They stay in the history; "
            f"switch back and they are sent again."
        )
    except Exception:  # noqa: BLE001
        return ""


@command(
    "subscription",
    "sign in with a plan you already pay for, and use its models",
    group="model",
    verbs={
        "login": "sign in with an account: claude, chatgpt, google, grok, "
        "kimi, devin or meta",
        "logout": "sign an account out of the subscription",
        "install": "download the program that serves a subscription, "
        "about 21 MB",
        "status": "whether it is running, and on what",
        "start": "start the program that serves it",
        "stop": "stop one this program started",
        "models": "every model the subscription serves",
    },
    view=True,
    lists=("status", "models"),
    confirm=("install",),
    dialog=True,
)
def cmd_subscription(app, arg: str = ""):
    """A proxy somebody runs by hand keeps its old verbs: status, start, stop,
    models."""
    import yvsai.commands as C

    words = (arg or "").split()
    verb = words[0].lower() if words else ""
    rest = words[1:]
    if verb == "" and C.open_dialog(app, lambda: _sub_spec(app)):
        return
    if verb == "install":
        _sub_install(app)
    elif verb == "login":
        _sub_login(app, rest)
    elif verb == "logout":
        _sub_logout(app, rest)
    elif verb == "":
        _sub_overview(app)
    else:
        _sub_hand_run(app, verb)


def _managed_active(app) -> bool:
    """Whether the subscription in question is the one this program runs: the
    active provider is it, or no hand-run one is active and it is installed."""
    from yvsai.core import cliproxy as cp

    active = getattr(app, "remote", None)
    if active is not None and cp.is_managed(active):
        return True
    hand_run = active is not None and active.tier() == "subscription"
    return not hand_run and cp.installed() is not None


def _sub_accounts_line() -> str:
    from yvsai.core import cliproxy as cp

    return "accounts: " + ", ".join(
        f"{a.word} ({a.label})" for a in cp.ACCOUNTS
    )


def _sub_install(app, inside_login: bool = False) -> bool:
    """Download and register the proxy; one row when it is in."""
    t, R = app.t, render
    from yvsai.core import cliproxy as cp

    try:
        cp.install()
    except cp.InstallError as e:
        R.error(f"not installed — {e}", t)
        return False
    cp.register()
    R.notice_row(
        "Install",
        f"CLIProxyAPI {cp.VERSION} · {cp.SIZE_MB} MB · MIT",
        t,
        mark="✓",
    )
    if not inside_login:
        R.info(
            "/subscription login <account> signs you in — claude, chatgpt, "
            "google, grok or kimi",
            t,
        )
    return True


def _sub_browser(app, link: str) -> bool:
    from yvsai.commands.mcp import _open_browser

    return _open_browser(app, link)


def _sub_ready(app) -> bool:
    """Installed, registered and answering, or said why not."""
    t, R = app.t, render
    from yvsai.backend import providers as prov
    from yvsai.core import cliproxy as cp

    if cp.PROVIDER not in prov.providers.items:
        cp.register()
    st = cp.ensure()
    if not st.running:
        R.error(st.error or "the subscription did not start", t)
        return False
    return True


def _sign_in_card(app, acct, download: bool) -> bool:
    """The user's yes, on the question card."""
    from yvsai.core import cliproxy as cp
    from yvsai.core.ask import Option, Question

    screen = getattr(app, "screen", None)
    if screen is None:
        return False
    q = Question(
        question=cp.sign_in_words(acct, download),
        options=[
            Option("sign in", "open the sign-in page"),
            Option("cancel", "change nothing"),
        ],
    )
    answers = screen.ask_question(q)
    picked = (answers or [([], "")])[0][0] if answers else []
    return "sign in" in (picked or [])


def _sub_login(app, rest: list[str]) -> bool:
    """Sign one account in, a rail row a step: the plan, the download where
    there is none, the browser, who signed in and how many models; then the
    plan's own models on a card."""
    t, R = app.t, render
    from yvsai.backend import providers as prov
    from yvsai.commands import mcp as mcp_cmd
    from yvsai.commands import setup as setup_cmd
    from yvsai.core import cliproxy as cp

    acct = cp.account(rest[0]) if rest else None
    if acct is None:
        R.error(
            f"no account called {rest[0]!r}"
            if rest
            else "usage: /subscription login <account>",
            t,
        )
        R.info(_sub_accounts_line(), t)
        return False
    download = cp.installed() is None
    if not _sign_in_card(app, acct, download):
        R.info(f"not signed in to {acct.label}", t)
        return False
    R.notice_row("Plan", acct.label, t, mark="◍")
    if download and not _sub_install(app, inside_login=True):
        return False
    if not _sub_ready(app):
        return False
    res = cp.login(
        cp.manager(),
        acct,
        open_browser=lambda link: _sub_browser(app, link),
        paste=mcp_cmd._paste_prompt(app),
        say=lambda text: R.notice_row(acct.label, text, t, mark="⇢"),
    )
    if not res.ok:
        R.error(res.message, t)
        return False
    p = prov.providers.items.get(cp.PROVIDER)
    n = _refresh_models(app, p) if p is not None else 0
    R.notice_row(
        "Account",
        res.who or acct.label,
        t,
        tail=f"{n} models" if n else "",
        mark="⧫",
    )
    if p is not None and n:
        setup_cmd.plan_models(app, p, acct)
    return True


def _sub_logout(app, rest: list[str]) -> None:
    t, R = app.t, render
    from yvsai.core import cliproxy as cp

    acct = cp.account(rest[0]) if rest else None
    if acct is None:
        R.error("usage: /subscription logout <account>", t)
        R.info(_sub_accounts_line(), t)
        return
    if cp.installed() is None:
        R.info("no subscription is set up", t)
        return
    if not _sub_ready(app):
        return
    m = cp.manager()
    try:
        mine = [a for a in m.accounts() if a.get("provider") == acct.kind]
        for a in mine:
            m.delete(str(a.get("name") or ""))
    except cp.ManageError as e:
        R.error(f"not signed out — {e}", t)
        return
    if not mine:
        R.info(f"not signed in to {acct.label}", t)
        return
    R.ok(f"signed out of {acct.label}", t)


def _sub_overview(app) -> None:
    """Every account the subscription signs in, who is signed in, and what it
    serves, by vendor."""
    t, R = app.t, render
    import yvsai.commands as C
    from yvsai.backend import providers as prov
    from yvsai.core import cliproxy as cp

    if cp.installed() is None:
        active = getattr(app, "remote", None)
        if active is not None and active.tier() == "subscription":
            _sub_hand_run(app, "status")
            return
        R.info(
            "no subscription set up — /subscription install downloads what "
            "serves one, then /subscription login <account> signs you in",
            t,
        )
        R.info(_sub_accounts_line(), t)
        return
    if not _sub_ready(app):
        return
    try:
        signed = cp.manager().accounts()
    except cp.ManageError as e:
        R.error(str(e), t)
        return
    rows = ["  accounts"]
    for a in cp.ACCOUNTS:
        mine = [x for x in signed if x.get("provider") == a.kind]
        who = ", ".join(
            str(x.get("email") or x.get("label") or x.get("name") or "")
            for x in mine
        )
        mark = "✓" if mine else "·"
        tail = f" — {who}" if who else ""
        rows.append(f"    {mark} {a.word:<8} {a.label}{tail}")
    p = prov.providers.items.get(cp.PROVIDER)
    n = _refresh_models(app, p) if (p is not None and signed) else 0
    if n:
        by: dict[str, int] = {}
        for m in p.models:
            owner = str((p.info.get(m) or {}).get("owner") or "other")
            by[owner] = by.get(owner, 0) + 1
        rows += [
            "",
            f"  {n} models: "
            + " · ".join(f"{k} {v}" for k, v in sorted(by.items())),
        ]
    rows += [
        "",
        "  /subscription login <account> · /subscription logout <account>"
        " · /model picks a model",
    ]
    C.show_panel(app, "subscription", rows)


def _sub_state(app):
    """What the subscription dialog says, read without starting anything and
    without writing a key."""
    from types import SimpleNamespace

    from yvsai.backend import providers as prov
    from yvsai.core import cliproxy as cp
    from yvsai.core import subscription as sub

    out = SimpleNamespace(
        installed=False,
        hand="",
        running=None,
        why="",
        signed=None,
        ours=False,
    )
    active = getattr(app, "remote", None)
    try:
        if (
            active is not None
            and active.tier() == "subscription"
            and not cp.is_managed(active)
        ):
            out.hand = str(active.base_url)
    except Exception:  # noqa: BLE001
        pass
    try:
        out.installed = cp.installed() is not None
    except Exception:  # noqa: BLE001
        out.installed = False
    try:
        out.ours = sub._pid() is not None
    except Exception:  # noqa: BLE001
        out.ours = False
    if out.hand:
        return out
    if not out.installed:
        # Nothing set up is nobody signed in: an account is a file the
        # installed program keeps.
        out.signed = {}
        return out
    try:
        found = cp._listeners(cp.PORT)
    except Exception:  # noqa: BLE001
        found = None
    if found is None:
        return out
    out.running = bool(found)
    if not out.running:
        return out
    try:
        out.why = cp.check_holder()
    except Exception as e:  # noqa: BLE001
        out.why = str(e) or "cannot tell what holds its port"
    if out.why:
        return out
    try:
        pw = prov.secrets.get(cp.MANAGE_KEY) or ""
    except Exception:  # noqa: BLE001
        pw = ""
    if not pw:
        return out
    try:
        files = cp.Manager(cp.origin(), pw, timeout=3).accounts()
    except Exception:  # noqa: BLE001
        return out
    signed: dict[str, list[str]] = {}
    for f in files:
        who = str(f.get("email") or f.get("label") or f.get("name") or "")
        signed.setdefault(str(f.get("provider") or ""), []).append(who)
    out.signed = signed
    return out


def _sub_spec(app):
    """`/subscription` as rows in words: its state, what can be done to it, and
    every account it signs in with a check on those signed in."""
    from yvsai.core import cliproxy as cp
    from yvsai.ui import dialog as D

    st = _sub_state(app)
    if st.hand:
        state = f"your own, at {D.one_line(st.hand)}"
        subtitle = "your own"
    elif not st.installed:
        state = "not set up — signing in sets it up"
        subtitle = "not set up"
    elif st.why:
        state = D.one_line(st.why)
        subtitle = "not trusted"
    elif st.running:
        state = "running on this machine"
        subtitle = "running"
    elif st.running is False:
        state = "set up · not running"
        subtitle = "not running"
    else:
        state = "set up"
        subtitle = "set up"
    unset = "" if (st.installed or st.hand) else "not set up yet"
    rows = [
        D.Row(
            "status",
            "Status",
            D.ACTION,
            help="Ask it whether it answers, and what it serves.",
            tail=state,
            line=lambda _v: "/subscription status",
            closes=True,
            # Typed with nothing set up, it asks a hand-run address
            # that is not there either.
            off=unset and state,
            live=False,
        ),
        D.Row(
            "models",
            "Models",
            D.ACTION,
            help="Every model it serves, in a panel; /model picks one.",
            line=lambda _v: "/subscription models",
            closes=True,
            off=unset or ("not running" if st.running is False else ""),
            live=False,
        ),
        D.Row(
            "usage",
            "Usage",
            D.ACTION,
            tail="limits used",
            help="How much of each plan's 5-hour and weekly limits is "
            "used, and when each resets.",
            line=lambda _v: "/usage",
            closes=True,
            # With nothing set up there is no plan to read, and
            # /usage would only send the user back here.
            off=unset,
            words="limits quota",
        ),
        D.Row(
            "start",
            "Start",
            D.ACTION,
            help="Start the program that serves it, on this machine.",
            line=lambda _v: "/subscription start",
            off=unset or ("running already" if st.running else ""),
            live=False,
        ),
        D.Row(
            "stop",
            "Stop",
            D.ACTION,
            help="Stop it, where this session started it.",
            line=lambda _v: "/subscription stop",
            off="" if st.ours else "this session did not start it",
            live=False,
        ),
    ]
    if not st.installed and not st.hand:
        rows.append(
            D.Row(
                "install",
                "Install…",
                D.ACTION,
                help="Download the program that serves a subscription. "
                "Asked first.",
                tail=f"about {cp.SIZE_MB} MB",
                line=lambda _v: "/subscription install",
                closes=True,
                words="download set up",
                live=False,
            )
        )
    for a in cp.ACCOUNTS:
        who = (st.signed or {}).get(a.kind)
        known = st.signed is not None
        if who:
            tail = ", ".join(D.one_line(w) for w in who if w) or "signed in"
        else:
            tail = "not signed in" if known else "not known"
        acts = [
            (
                "Sign in…",
                lambda w=a.word: f"/subscription login {w}",
                True,
            )
        ]
        if who or not known:
            acts.append(
                (
                    "Sign out",
                    lambda w=a.word: f"/subscription logout {w}",
                    True,
                )
            )
        rows.append(
            D.Row(
                f"acct:{a.word}",
                a.label,
                D.PICK,
                help=f"Sign in with your {a.label} plan. Its client is not "
                "its vendor's own: the vendor may refuse it or act on the "
                "account, and the card says so first.",
                tail=tail,
                get=lambda k=a.kind: bool((st.signed or {}).get(k)),
                acts=acts,
                group="Accounts",
                words=" ".join(("account", a.word, *a.aliases)),
                live=False,
            )
        )
    # Open on the next thing to do: set it up, start it, or read it.
    if unset:
        start = "install"
    elif st.running is False and not st.hand:
        start = "start"
    else:
        start = "status"
    return D.Spec(
        "Subscription",
        [("", rows)],
        start=start,
        subtitle=subtitle,
        placeholder="Search accounts and actions…",
        about="A plan you already pay for, and its models.",
    )


def _sub_hand_run(app, verb: str) -> None:
    """The old verbs, for a proxy somebody runs by hand at `subscription_url`
    with `subscription_command`."""
    t, R = app.t, render
    from yvsai.core import cliproxy as cp
    from yvsai.core import subscription as _sub

    managed = _managed_active(app)
    key = cp.keys()[0] if managed else ""
    active = app.remote
    if managed:
        url, cmd = cp.base_url(), ""
    else:
        # The active provider's own subscription config wins
        url, cmd = (
            active.subscription_config(
                str(app.settings.get("subscription_url") or ""),
                str(app.settings.get("subscription_command") or ""),
            )
            if active is not None
            else (
                str(app.settings.get("subscription_url") or ""),
                str(app.settings.get("subscription_command") or ""),
            )
        )
    if not url:
        R.error(
            "no subscription_url set — /set subscription_url "
            "http://127.0.0.1:8317/v1",
            t,
        )
        return

    # The key goes with both of the verbs that read the models
    if managed and verb in ("status", "models"):
        if _sub.state(url).running and (why := cp.check_holder()):
            R.error(why, t)
            return

    if verb == "status":
        st = _sub.state(url)
        where = "started here" if st.ours else "already running"
        R.info(f"{url} — {'up, ' + where if st.running else 'not running'}", t)
        if st.running:
            ms = _sub.models(url, key=key)
            R.info(f"{len(ms)} model(s): {', '.join(ms[:8])}", t)
        elif not cmd and not managed:
            R.info("no subscription_command set, so nothing is started", t)
        return

    if verb == "models":
        ms = _sub.models(url, key=key)
        if not ms:
            R.info("nothing served — is it running? /subscription status", t)
            return
        import yvsai.commands as C

        C.show_panel(
            app,
            "subscription models",
            [f"  {m}" for m in ms] + ["", f"  {len(ms)} served at {url}"],
        )
        return

    if verb == "start":
        st = cp.ensure() if managed else _sub.ensure(url, cmd)
        (R.ok if st.running else R.error)(
            "ready" if st.running else st.error, t
        )
        return

    if verb == "stop":
        # Only ours. One you started in a terminal is not this
        # program's to end, the same rule /server kill draws for
        # llama-server.
        if _sub.stop():
            R.ok("stopped", t)
        else:
            R.info("nothing to stop — this session did not start it", t)
        return

    R.error(
        "usage: /subscription [login|logout <account>] | install | status "
        "| start | stop | models",
        t,
    )


@command(
    "bench",
    "benchmark the loaded model's decode speed in tokens a second",
    group="model",
    verbs={
        "decode": "measure decode speed, three runs",
        "prefill": "also measure prompt processing",
    },
    dialog=True,
)
def cmd_bench(app, arg: str = ""):
    """`decode` is the bare form for the dialog's row, since a row sending
    `/bench` would open the dialog again; `bench()` reads anything but prefill
    as decode, so it is handed on as typed."""
    if not arg.strip():
        import yvsai.commands as C

        if C.open_dialog(app, lambda: _bench_spec(app)):
            return
    bench(app, arg)


def _bench_spec(app):
    """Bare `/bench`: Decode speed and Prefill speed, each saying that it times
    the local model loaded now, off with the reason where there is none."""
    from yvsai.ui import dialog as D

    name = str(getattr(getattr(app, "model", None), "name", "") or "")
    if not getattr(app, "client", None):
        off = "no local server is running"
    elif getattr(app, "remote", None):
        off = "this times the local server; /provider use local first"
    else:
        off = ""
    what = name or "the local model"
    rows = [
        D.Row(
            "decode",
            "Decode speed",
            D.ACTION,
            help=f"Tokens a second as {what} writes, on the local server, "
            "three runs.",
            line=lambda _v: "/bench decode",
            off=off,
            closes=True,
            live=False,
        ),
        D.Row(
            "prefill",
            "Prefill speed",
            D.ACTION,
            help=f"Decode, then how fast {what} reads large uncached "
            "prompts on the local server: slower, and what a cache miss "
            "costs.",
            line=lambda _v: "/bench prefill",
            off=off,
            closes=True,
            live=False,
        ),
    ]
    return D.Spec(
        "Benchmark",
        [("", rows)],
        subtitle=name,
        about="Times the local model loaded now; a hosted model is not "
        "measured.",
    )


@command(
    "server",
    "the local llama-server: what is running, kill it, install a build",
    group="model",
    verbs={
        "status": "what is running: the port, the pid and the model loaded",
        "kill": "stop one this program adopted",
        "install": "fetch the llama.cpp build that runs best here, or a "
        "named one (cuda-13, vulkan, cpu…), or the embedding model "
        "(embedder), into ~/.yvsai",
    },
    view=True,
    lists=("status",),
    live=True,
    confirm=("install",),
    dialog=True,
)
def cmd_server(app, arg: str = ""):
    t, R = app.t, render
    import yvsai.commands as C

    verb = arg.strip().lower()
    if not verb and C.open_dialog(app, lambda: _server_spec(app)):
        return
    words = verb.split()
    if words and words[0] == "install":
        # The pinned build that runs best here (`backend/builds.py`),
        # or the flavour named
        from yvsai.backend.server import InstallError

        flavour = words[1] if len(words) > 1 else ""
        if flavour == "embedder":
            from yvsai.backend import embedder as _E

            # A built package carries the model; a source install
            # takes it out of the public npm package.
            have = _E.shipped()
            if have is not None:
                R.info(
                    f"the embedding model ships with this build ({have}) "
                    "— nothing to install",
                    t,
                )
                return
            R.info(f"fetching the embedding model ({_E.MODEL_FILE})…", t)
            try:
                path = _E.install_embedder()
            except InstallError as e:
                R.error(f"not installed: {e}", t)
                return
            except OSError as e:
                R.error(f"download failed: {e}", t)
                return
            # The file behind the row: a whole path in the sentence
            # wrapped it over two rows of the feed.
            R.result_row(
                "Memory",
                "embedding model installed — memory is recalled by meaning "
                "from the next session",
                t,
                tail="next session",
                lines=[str(path)],
            )
            return
        install_build(app, None if len(words) < 2 else flavour)
        return
    if verb not in ("", "status", "kill"):
        R.error(f"unknown: /server {verb} — status | kill", t)
        return
    if verb == "kill":
        # On request.
        n = app.srv.kill_orphans()
        if n:
            R.ok(f"killed {n} llama-server process(es), VRAM released", t)
        else:
            R.info("no llama-server processes to kill", t)
        return
    s = app.srv.state
    R.info(f"running={s.running} port={s.port} pid={s.pid}", t)
    R.info(f"note={s.config_note or '-'}  log={app.srv.logfile}", t)
    if s.port_note:
        R.warn(s.port_note, t)
        if s.port_holder:
            R.info(f"held by {s.port_holder}", t)


def _server_spec(app):
    """The local server: its state on the first row, a page of it behind that,
    then what can be done to it, each the line a user would type."""
    from yvsai.backend import embedder as E
    from yvsai.backend import server as srv_mod
    from yvsai.ui import dialog as D

    srv = app.srv
    s = srv.state
    running = bool(getattr(s, "running", False))
    loaded = getattr(s, "loaded_model", None)
    model = D.one_line(getattr(loaded, "name", "") or "")
    state = (
        " · ".join(b for b in ("running", f"port {s.port}", model) if b)
        if running
        else "not running"
    )
    try:
        have = srv_mod.installed_flavour()
    except Exception:  # noqa: BLE001
        have = ""
    try:
        shipped = E.shipped()
    except Exception:  # noqa: BLE001
        shipped = None

    def mb(flavour: str) -> str:
        return f"{srv_mod.build_bytes(flavour) / 1e6:,.0f} MB"

    builds = [
        (
            f"{f} · {mb(f)}" + (" · installed" if f == have else ""),
            lambda f=f: f"/server install {f}",
            True,
        )
        for f in srv_mod.LLAMA_ASSETS
    ]
    no_model = "" if getattr(app, "model", None) else "no local model loaded"
    rows = [
        D.Row(
            "status",
            "Status",
            D.ACTION,
            help="The port, the pid, the model loaded and where its log is.",
            tail=state,
            page=lambda: _server_page(app),
        ),
        D.Row(
            "restart",
            "Restart",
            D.ACTION,
            help="Load the model again with the server settings now in force.",
            line=lambda _v: "/restart",
            closes=True,
            off=no_model and f"{no_model} — /model picks one",
            live=False,
        ),
        D.Row(
            "stop",
            "Stop",
            D.ACTION,
            help="Stop the server this program started, and free the memory "
            "it holds. One it adopted is left running.",
            line=lambda _v: "/stop",
            closes=True,
            off="" if running else "not running",
            live=False,
        ),
        D.Row(
            "install",
            "Install the best build…",
            D.ACTION,
            help="Fetch the llama.cpp build that runs best on this machine. "
            "Asked first: it is a large download.",
            line=lambda _v: "/server install",
            closes=True,
            words="llama.cpp download",
        ),
        D.Row(
            "build",
            "Install a build",
            D.ACTION,
            help=f"Fetch one llama.cpp {srv_mod.LLAMA_BUILD} build by name: "
            "CUDA, ROCm, Vulkan or CPU. Asked first.",
            acts=builds,
            words="llama.cpp cuda rocm vulkan cpu download flavour",
        ),
        D.Row(
            "embedder",
            "Install the embedding model…",
            D.ACTION,
            help="Fetch the small model memory is recalled by meaning with.",
            tail=_embedder_words(E),
            line=lambda _v: "/server install embedder",
            closes=True,
            off="it ships with this build" if shipped is not None else "",
            words="memory recall meaning download",
        ),
        D.Row(
            "kill",
            "Kill every llama-server…",
            D.ACTION,
            help="Stop every llama-server this program did not start, and "
            "free the memory they hold. Asked first.",
            line=lambda _v: "/server kill",
            confirm=lambda _o, _n: (
                "Kill every llama-server this program "
                "did not start? One another terminal is using stops with it."
            ),
        ),
    ]
    return D.Spec(
        "Server",
        [("", rows)],
        subtitle=f"running on port {s.port}" if running else "not running",
        placeholder="Search the server's actions…",
        about="The llama-server on this machine.",
    )


def _embedder_words(E) -> str:
    try:
        if E.shipped() is not None:
            return "ships with this build"
        return "installed" if E.installed() else "not installed"
    except Exception:  # noqa: BLE001
        return ""


def _build_words() -> str:
    """The llama.cpp build `/server install` left here, off its `BUILD`."""
    from yvsai.backend import server as srv_mod

    try:
        build = srv_mod.installed_build()
        flavour = srv_mod.installed_flavour()
    except Exception:  # noqa: BLE001
        build, flavour = None, ""
    if not build:
        return "none installed here — Install the best build fetches one"
    return " ".join(b for b in ("llama.cpp", build, flavour) if b)


def _server_page(app):
    """The server's state, as `/server status` prints it, in words."""
    from yvsai.ui import dialog as D

    srv = app.srv
    s = srv.state
    running = bool(getattr(s, "running", False))
    loaded = getattr(s, "loaded_model", None)
    facts = [
        (
            "State",
            f"running on port {s.port}, pid {s.pid}"
            if running
            else "not running",
        ),
    ]
    if loaded is not None:
        facts.append(("Model", D.one_line(str(loaded))))
    binary = getattr(s, "binary", None)
    if binary:
        facts.append(("Program", D.one_line(str(binary))))
    facts.append(("Build", _build_words()))
    note = getattr(s, "config_note", "")
    if note:
        facts.append(("Note", D.one_line(note)))
    port_note = getattr(s, "port_note", "")
    if port_note:
        holder = getattr(s, "port_holder", "")
        facts.append(
            (
                "Port",
                D.one_line(port_note)
                + (f" · held by {D.one_line(holder)}" if holder else ""),
            )
        )
    log = getattr(srv, "logfile", None)
    if log:
        facts.append(("Log", D.one_line(str(log))))
    return D.Page(
        D.DETAIL,
        "Status",
        subtitle="running" if running else "not running",
        facts=facts,
        tabs=[("", [D.back_row()])],
    )


def install_build(app, flavour: str | None = None, hw=None):
    """Install llama.cpp: `flavour` as named, or the best pinned build that
    runs on this machine."""
    t, R = app.t, render
    from yvsai.backend import builds
    from yvsai.backend import server as srv_mod
    from yvsai.core import fetching

    def mb(f):
        return f"{srv_mod.build_bytes(f) / 1e6:,.0f} MB"

    act = getattr(app, "_activity", None)
    word = getattr(act, "label", "")
    current = [""]

    def tried(f, why):
        current[0] = f
        R.notice_row("Build", f"{why} · {mb(f)}", t, tail=f, mark="⇣")

    def progress(done, total):
        if act is not None:
            act.label = (
                f"downloading llama.cpp {current[0]} · {done / 1e9:.1f} of "
                f"{total / 1e9:.1f} GB"
            )

    try:
        if flavour:
            if flavour not in srv_mod.LLAMA_ASSETS:
                R.error(
                    f"unknown flavour {flavour!r} — "
                    + " | ".join([*srv_mod.LLAMA_ASSETS, "embedder"]),
                    t,
                )
                return None
            tried(flavour, f"llama.cpp {srv_mod.LLAMA_BUILD} {flavour}")
            found: list[str] = []

            def prove(exe):
                ok, got = builds.works(exe, flavour)
                found[:] = got
                return ok, got

            exe = srv_mod.install_llama(
                flavour, prove=prove, on_progress=progress
            )
            got = builds.Installed(flavour, exe, found, flavour)
        else:
            got = builds.install_best(
                hw or builds.probe(), on_try=tried, on_progress=progress
            )
    except srv_mod.InstallError as e:
        R.error(f"not installed: {e}", t)
        return None
    except fetching.Stopped:
        R.info("stopped — nothing installed, the build here is as it was", t)
        return None
    except OSError as e:
        R.error(f"download failed: {e}", t)
        return None
    finally:
        if act is not None:
            act.label = word
    R.notice_row(
        "Build",
        got.devices[0] if got.devices else "CPU only",
        t,
        tail=f"{srv_mod.LLAMA_BUILD} {got.flavour}",
        mark="⧫",
    )
    first = srv_mod.find_binary()
    if first is not None and first != got.exe:
        R.warn(
            f"a llama-server at {first} is found first, so that one still "
            f"runs; this build is used once it is gone, or with "
            f"YVSAI_LLAMA_SERVER={got.exe}",
            t,
        )
    return got


@command(
    "restart", "restart the server (applies server params)", group="model"
)
def cmd_restart(app, arg: str = ""):
    t, R = app.t, render
    if app.model:
        app.load(app.model)
    else:
        R.info("no local model loaded — /model N picks one", t)


@command(
    "stop", "stop the local llama-server and release its VRAM", group="model"
)
def cmd_stop(app, arg: str = ""):
    t, R = app.t, render
    from yvsai.backend.server import stop_message

    stopped = app.srv.stop()
    still = False if stopped else app.srv.health(timeout=1.0)
    (R.ok if stopped else R.info)(stop_message(stopped, still), t)


def _provider_spec(app):
    """Every endpoint a message can go to, the local server among them, with a
    check on the one in use; Enter on a provider opens its page
    (`_provider_page`), whose first action is to use it."""
    from yvsai.backend import providers as prov
    from yvsai.ui import dialog as D

    _read_providers()
    items = prov.providers.items
    in_use = _provider_in_use

    rows = []
    for name, p in items.items():
        tier = p.tier()
        rows.append(
            D.Row(
                name,
                D.one_line(name) or "(unnamed)",
                D.PICK,
                help=_provider_said(p),
                tail=" · ".join(
                    b for b in (_tier_word(tier), D.one_line(p.model)) if b
                ),
                get=lambda n=name: in_use() == n,
                page=lambda n=name: _provider_page(app, n),
                words=" ".join(("provider", tier, p.base_url, p.model)),
                live=False,
            )
        )
    rows.append(
        D.Row(
            "local",
            "Local server",
            D.PICK,
            help="Send your messages to the llama-server on this machine; "
            "/model picks the model it runs.",
            tail="this machine",
            get=lambda: in_use() == "local",
            line=lambda _v: "/provider use local",
            closes=True,
            words="local llama server machine",
            live=False,
        )
    )
    rows.append(
        D.Row(
            "presets",
            "Add a provider…",
            D.ACTION,
            help="Choose one of the providers this program knows, paste "
            "its key, and pick a model.",
            # The twenty-provider list (`provider_pick`), the
            # onboarding's own: a key is pasted on a card and never
            # becomes a line.
            run=lambda: _open_presets(app),
            words="add new key paste preset",
            live=False,
        )
    )
    rows.append(
        D.Row(
            "add",
            "Another endpoint…",
            D.ACTION,
            help="An API no provider on the list names: a name to call it "
            "by, then the address of its API.",
            page=lambda: _provider_add_page(app),
            words="new preset endpoint",
            live=False,
        )
    )
    if items:
        rows.append(
            D.Row(
                "refresh",
                "Refresh every model list",
                D.ACTION,
                help="Ask every provider with a key for its models again.",
                line=lambda _v: "/provider refresh",
                live=False,
            )
        )
        rows.append(
            D.Row(
                "price",
                "Prices",
                D.ACTION,
                help="What each provider's model costs per million tokens, "
                "and whose figure that is.",
                line=lambda _v: "/provider price",
                closes=True,
                words="cost",
                live=False,
            )
        )
    n = len(items)
    return D.Spec(
        "Providers",
        [("", rows)],
        start=in_use(),
        subtitle=f"{n} provider{'s' * (n != 1)}",
        placeholder="Search providers…",
        about="Where your messages go. Enter on a provider for its page.",
    )


def _provider_in_use() -> str:
    """The provider in use, or "local": `providers.active`."""
    from yvsai.backend import providers as prov

    name = prov.providers.active
    return name if name and name in prov.providers.items else "local"


def _tier_word(tier: str) -> str:
    return "API" if tier == "api" else tier


def _provider_said(p) -> str:
    """The sentence under the list for a provider: where it is, and the one
    thing worth knowing before using it."""
    from yvsai.ui import dialog as D

    said = f"Its API is at {D.one_line(p.base_url)}."
    if p.insecure:
        said += " Plain http: its key crosses the network in the clear."
    return said


def _key_words(p) -> str:
    """Whether a provider's key is set, and where it is kept."""
    from yvsai.backend import providers as prov

    try:
        src = str(prov.secrets.source_of(p.name))
    except Exception:  # noqa: BLE001
        return "not known"
    if src.startswith("env "):
        return f"set, from ${src[4:].strip()}"
    if src.startswith("keyring"):
        return "set, in the keyring"
    if src.startswith("file"):
        return "set, in a file only you can read"
    return "none needed on this machine" if p.is_local else "not set"


# Where OpenRouter's routing is offered: its own address, or a provider that
# already carries routing.
_ROUTES_AT = "openrouter.ai"


def _provider_page(app, name: str):
    """One provider: its address, its key, its models, its price and its
    routing, then what can be done with it."""
    from yvsai.backend import providers as prov
    from yvsai.ui import dialog as D

    items = prov.providers.items
    p = items[name]
    tier = p.tier()
    dlg = getattr(getattr(app, "screen", None), "dialog", None)
    if dlg is not None:
        for key in ("key", "models"):
            dlg.receipts.pop(key, None)
            dlg.error.pop(key, None)

    def in_use() -> bool:
        return _provider_in_use() == name

    # A fact with nothing to say names the row that sets it, one level down
    facts = [
        ("Address", p.base_url + (" · plain http" if p.insecure else "")),
        ("Key", _key_words(p)),
        (
            "Model",
            p.model or "none chosen yet — Settings › Default model picks one",
        ),
        (
            "Models",
            f"{len(p.models)} listed"
            if p.models
            else "none listed yet — Refresh models asks for them",
        ),
    ]
    try:
        window = prov.fmt_window(p.window(catalogue=items))
    except Exception:  # noqa: BLE001
        window = ""
    if window:
        facts.append(("Window", f"{window} tokens"))
    try:
        price = p.price(catalogue=items) if p.model else ""
    except Exception:  # noqa: BLE001
        price = ""
    if price:
        paid = " · a plan, not charged per call" * (tier == "subscription")
        facts.append(
            (
                "Price",
                price
                if price == "free"
                else f"{price} per million tokens{paid}",
            )
        )
    else:
        facts.append(("Price", "not stated — Settings › Price sets one"))
    if p.think:
        facts.append(("Thinking", f"{p.think}, over the global /think"))
    route = p.extra_body.get("provider") or {}
    if route:
        facts.append(
            (
                "Routing",
                " · ".join(f"{k} {_route_word(v)}" for k, v in route.items()),
            )
        )

    def line(verb: str):
        return lambda _v: f"/provider {verb} {name}"

    clear = " Plain http: the key crosses the network." * p.insecure
    rows = [
        D.Row(
            "use",
            "Use",
            D.PICK,
            help="Send your messages to this provider from now on.",
            get=in_use,
            line=line("use"),
            closes=True,
            live=False,
        ),
        D.Row(
            "test",
            "Test",
            D.ACTION,
            help="Send it one request, and say what came back.",
            line=line("test"),
            live=False,
        ),
        D.Row(
            "key",
            "Set key…",
            D.ACTION,
            help=f"Typed on a hidden card, then its models are listed.{clear}",
            # Asked here, never as a line: a key typed into a line
            # would be in the trace (`_key_here`).
            run=lambda: _key_here(app, name),
            live=False,
        ),
        D.Row(
            "models",
            "Refresh models",
            D.ACTION,
            help="Ask it for its models again, here.",
            run=lambda: _models_here(app, name),
            live=False,
        ),
        D.Row(
            "settings",
            "Settings",
            D.ACTION,
            help="Its kind, default model, window, thinking and price.",
            page=lambda: _provider_settings(name, tier),
            words="kind model window context think price",
            live=False,
        ),
    ]
    if _ROUTES_AT in p.base_url or route:
        rows.append(
            D.Row(
                "routing",
                "Routing",
                D.ACTION,
                help="Which upstream providers may serve a request, and in "
                "what order.",
                page=lambda: _routing_page(name),
                live=False,
            )
        )
    rows += [
        D.Row(
            "rm",
            "Remove…",
            D.ACTION,
            help="Drop it, and its saved key with it. Asked first.",
            line=line("rm"),
            closes=True,
            live=False,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL,
        D.one_line(name) or "(unnamed)",
        subtitle=" · ".join(
            b for b in (_tier_word(tier), "in use" if in_use() else "") if b
        ),
        facts=facts,
        tabs=[("", rows)],
    )


# A provider's own window, stepped through: 0 is none of its own, and a window
# a model's list gives wins over any of these (`Provider.window`).
_WINDOWS = (0, 32_768, 65_536, 131_072, 200_000, 262_144, 1_000_000)


def _one_word(text) -> bool:
    """Whether a typed `/provider` line can carry `text` as one argument: the
    command splits on whitespace, so an id with a space in it would be cut at
    the space and another id set."""
    s = str(text or "")
    return bool(s) and s.isprintable() and not any(c.isspace() for c in s)


def _model_id(text) -> str:
    s = str(text).strip()
    if not _one_word(s):
        raise ValueError("a model's id is one word, as its list gives it")
    return s


def _window(text) -> int:
    """A window as `/provider context` reads it, commas and underscores
    allowed, or the sentence the field shows."""
    s = str(text).replace(",", "").replace("_", "").strip()
    if not s.isdigit():
        raise ValueError("a window is a whole number of tokens: 131072")
    return int(s)


def _window_words(n) -> str:
    return f"{int(n):,} tokens" if n else "not set"


def _price(text) -> str:
    """A price as `/provider price` reads it or none, which takes it away."""
    import math

    words = str(text).split()
    if len(words) == 1 and words[0].lower() in ("none", "unset", "-"):
        return "none"
    try:
        nums = [float(w) for w in words]
    except ValueError:
        nums = []
    if (
        not 1 <= len(words) <= 2
        or len(nums) != len(words)
        or not all(math.isfinite(x) and x >= 0 for x in nums)
    ):
        # The typed form's own words (`cmd_provider`, "price").
        raise ValueError("a price is a number, per million: 3 15")
    return " ".join(words)


def _price_figures(p) -> str:
    """The price this provider states for its model, as the field's figures (`3
    15`), or "" where it states none of its own."""
    fact = (p.info.get(p.model) or {}) if p is not None and p.model else {}
    if "in" not in fact or "out" not in fact:
        return ""
    return f"{fact['in'] * 1e6:g} {fact['out'] * 1e6:g}"


def _price_said(p) -> str:
    from yvsai.backend import providers as prov

    if p is None or not p.model:
        return ""
    try:
        got = p.price(catalogue=prov.providers.items)
    except Exception:  # noqa: BLE001
        got = ""
    return got or "not stated"


def _provider_settings(name: str, tier: str):
    """A provider's own settings, a row each: its kind, the model it answers
    with, its window, its own thinking level and its price."""
    from yvsai.backend import providers as prov
    from yvsai.core import reasoning as rz
    from yvsai.ui import dialog as D

    def now():
        return prov.providers.items.get(name)

    def line(verb: str):
        return lambda v: f"/provider {verb} {name} {v}"

    p = now()
    listed = p.models or ([p.model] if p.model else [])
    rows = [
        D.Row(
            "kind",
            "Kind",
            D.CHOICE,
            help="API: each call is charged. Subscription: a plan already "
            "paid for.",
            get=lambda: getattr(now(), "kind", "") or tier,
            values=("api", "subscription"),
            # A value on a list of two is a word in the list's
            # case; `_tier_word`'s lower case is a tail's, beside a
            # model.
            show=lambda v: "API" if v == "api" else str(v).capitalize(),
            line=line("kind"),
            live=False,
        ),
        D.Row(
            "model",
            "Default model",
            D.CHOICE,
            help="The model it answers with whenever it is in use.",
            get=lambda: getattr(now(), "model", ""),
            values=tuple(m for m in listed if _one_word(m)),
            show=lambda v: v or "none chosen",
            check=_model_id,
            line=line("model"),
            placeholder="the model's id, as its list gives it",
            live=False,
        ),
        D.Row(
            "context",
            "Window",
            D.NUMBER,
            help="Its window in tokens, for a model its list gives none: a "
            "window the list gives wins.",
            get=lambda: int(getattr(now(), "context", 0) or 0),
            values=_WINDOWS,
            show=_window_words,
            check=_window,
            line=line("context"),
            live=False,
        ),
        D.Row(
            "think",
            "Thinking",
            D.CHOICE,
            help="Its own thinking level, over the global /think while it "
            "is in use.",
            get=lambda: getattr(now(), "think", ""),
            values=("", *rz.LEVELS),
            show=lambda v: v or "follows /think",
            line=lambda v: f"/provider set {name} think {v or 'clear'}",
            live=False,
        ),
        D.Row(
            "price",
            "Price",
            D.TEXT,
            help="Its model's price per million tokens, in then out: 3 15. "
            "none takes it off.",
            get=lambda: _price_figures(now()),
            show=lambda _v: _price_said(now()),
            check=_price,
            line=line("price"),
            placeholder="in and out per million tokens, such as 3 15",
            # The typed form prices the provider's model, and says
            # so where it has none.
            off=""
            if p.model
            else "No model is chosen yet: Default model above picks one",
            live=False,
        ),
    ]
    return D.Page(
        D.LIST,
        "Settings",
        subtitle="saved in providers.json",
        about="This provider's own settings.",
        tabs=[("", rows)],
    )


def _route_word(v) -> str:
    if isinstance(v, bool):
        return "on" if v else "off"
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v)
    return str(v)


# OpenRouter's routing in words: each field the typed `/provider route` takes,
# what it is called here, and what it does.
_ROUTING_ROWS = (
    (
        "sort",
        "Sort",
        "Which upstream provider is tried first: the cheapest, the "
        "fastest, or the quickest to answer.",
    ),
    (
        "data_collection",
        "Data collection",
        "Whether an upstream provider that keeps your data may serve "
        "a request.",
    ),
    (
        "allow_fallbacks",
        "Allow fallbacks",
        "Whether another upstream provider may serve a request the first "
        "one cannot.",
    ),
    (
        "require_parameters",
        "Require parameters",
        "Only upstream providers that take every setting a request sends.",
    ),
    (
        "zdr",
        "Zero data retention",
        "Only upstream providers that keep nothing. It can only turn this "
        "on: off leaves your account's own setting in force.",
    ),
    (
        "order",
        "Order",
        "The upstream providers to try, in order, separated by commas.",
    ),
    (
        "only",
        "Only",
        "The upstream providers a request may go to, and no other.",
    ),
    ("ignore", "Ignore", "Upstream providers a request never goes to."),
    (
        "quantizations",
        "Quantizations",
        "The precisions a request may be served at: fp8, int4 and their kind.",
    ),
)


def _routing_page(name: str):
    """OpenRouter's routing for one provider, a row a field, each change the
    typed `/provider route <name> <field> <value>`; a value taken away is the
    line with no value, which unsets it."""
    from yvsai.backend import providers as prov
    from yvsai.ui import dialog as D

    def body() -> dict:
        p = prov.providers.items.get(name)
        return dict((p.extra_body.get("provider") or {}) if p else {})

    def line(field: str):
        return lambda v: f"/provider route {name} {field} {v or ''}".rstrip()

    def unset(v) -> str:
        return str(v) if v else "not set"

    rows = []
    for field, label, said in _ROUTING_ROWS:
        if field == "zdr":
            row = D.Row(
                field,
                label,
                D.TOGGLE,
                help=said,
                get=lambda: body().get("zdr") is True,
                line=lambda v: (
                    f"/provider route {name} zdr {'on' if v else 'off'}"
                ),
                live=False,
            )
        elif field in prov._ROUTING_ENUMS:
            row = D.Row(
                field,
                label,
                D.CHOICE,
                help=said,
                get=lambda f=field: str(body().get(f, "")),
                values=("", *prov._ROUTING_ENUMS[field]),
                line=line(field),
                show=unset,
                live=False,
            )
        elif field in prov._ROUTING_BOOLS:
            row = D.Row(
                field,
                label,
                D.CHOICE,
                help=said,
                get=lambda f=field: (
                    _route_word(body()[f]) if f in body() else ""
                ),
                values=("", "on", "off"),
                line=line(field),
                show=unset,
                live=False,
            )
        else:
            row = D.Row(
                field,
                label,
                D.TEXT,
                help=said,
                get=lambda f=field: _route_word(body().get(f, "")),
                line=line(field),
                show=unset,
                live=False,
            )
        rows.append(row)
    return D.Page(
        D.LIST,
        "Routing",
        subtitle="sent with every request",
        about="Which upstream providers may serve a request, and how.",
        tabs=[("", rows)],
    )


def _add_words(text: str) -> str:
    words = " ".join(str(text).split())
    if not words:
        raise ValueError("type a provider's name, or a name and its address")
    return words


def _add_line(text) -> str:
    """`/provider add <what was typed>`, in the typed form's own words."""
    return f"/provider add {' '.join(str(text).split())}".rstrip()


def _open_presets(app) -> None:
    """The twenty-provider list over this dialog: it is the next step of the
    same errand, so Esc there closes, as /think's slider does."""
    from yvsai.commands import provider_pick

    provider_pick.open_list(app)


def _provider_add_page(app, initial: str = ""):
    """The field "Another endpoint…" opens: a known provider by its name, or a
    name and an address, completed over the presets not added yet."""
    from yvsai.backend import providers as prov
    from yvsai.ui import dialog as D

    def complete(text: str):
        if " " in text.strip():
            return []
        word = text.strip().lower()
        return [
            (name, url)
            for name, url in sorted(prov.KNOWN.items())
            if name.startswith(word) and name not in prov.providers.items
        ]

    return D.Page(
        D.FIELD,
        "Add provider",
        about="A known provider by its name brings its own address. Any "
        "other takes a name to call it by, then the root of its API.",
        field=D.Field(
            "Name, and its address where it is not a known one",
            line=_add_line,
            check=_add_entry,
            placeholder="openai, or mine https://example.com/v1",
            initial=initial,
            complete=complete,
        ),
        row=D.Row(
            "add:field",
            "Another endpoint",
            D.ACTION,
            check=_add_entry,
            keep=lambda v: _add_here(app, v),
            live=False,
        ),
    )


def _add_entry(text: str) -> str:
    """What the field takes: a name, or a name and its address."""
    from yvsai.backend import providers as prov

    words = _add_words(text)
    parts = words.split()
    if len(parts) > 2:
        raise ValueError("a name and its address, nothing after them")
    if len(parts) == 1 and prov._looks_like_url(parts[0]):
        guess = prov._name_from_url(parts[0])
        raise ValueError(
            f"the name comes first: {guess} {parts[0].rstrip('/')}"
        )
    return words


_BUSY: set[str] = set()


def _sel_on(page, key: str) -> None:
    """Put a page's highlight on the row keyed `key`, before it is up."""
    for t, (_name, rows) in enumerate(page.tabs):
        for i, r in enumerate(rows):
            if r.key == key:
                page.tab, page.sel = t, i
                return


def _still(dlg, spec, page=None) -> bool:
    """The dialog is the one this began on, and `page` is still in it: the user
    has not closed it or gone back past the page."""
    if dlg.spec is not spec:
        return False
    return page is None or any(pg is page for pg in dlg.stack)


def _add_here(app, words: str) -> None:
    """Enter on the field: the provider is added on a thread, since a name only
    the public list knows is looked up there, and the dialog comes back on its
    page."""
    import threading

    from yvsai.ui import dialog as D

    dlg = app.screen.dialog
    spec = dlg.spec
    name, _, url = words.partition(" ")
    dlg.error.pop("add", None)
    dlg.receipts["add"] = f"adding {D.one_line(name)}…"
    threading.Thread(
        target=_adding,
        args=(app, dlg, spec, words, name, url.strip()),
        daemon=True,
        name="provider-add",
    ).start()


def _adding(app, dlg, spec, words: str, name: str, url: str) -> None:
    import urllib.parse

    from yvsai.backend import providers as prov
    from yvsai.ui import dialog as D

    try:
        p = prov.providers.add(name, url)
    except ValueError:
        # The typed form's sentence lists every preset; the field has a
        # row, and what it lacks is the address.
        said = "not a known provider: give its address too"
        dlg.soon(lambda: _add_again(app, dlg, spec, words, said))
        return
    except Exception:  # noqa: BLE001
        said = "it could not be added"
        dlg.soon(lambda: _add_again(app, dlg, spec, words, said))
        return
    # The one row the conversation keeps, on the band's grid, and none
    # while a turn streams into it: the list and the page say it too.
    if not getattr(app.screen, "busy", False):
        host = urllib.parse.urlsplit(p.base_url).hostname or p.base_url
        render.notice_row(
            "Added", f"provider {D.one_line(name)}", app.t, tail=host
        )
    dlg.soon(lambda: _added(app, dlg, spec, name))


def _added(app, dlg, spec, name: str) -> None:
    """Back on the loop: the list again with the provider on it, and its page
    on top of the list with the highlight on its key."""
    from yvsai.backend import providers as prov
    from yvsai.ui import dialog as D

    dlg.receipts.pop("add", None)
    if not _still(dlg, spec) or name not in prov.providers.items:
        return
    fresh = _provider_spec(app)
    old = dlg.stack[0]
    root = D.Page(
        D.LIST,
        fresh.title,
        subtitle=str(fresh.subtitle),
        about=fresh.about,
        tabs=list(fresh.tabs),
        search=old.search,
    )
    _sel_on(root, name)
    spec.tabs, spec.subtitle = fresh.tabs, fresh.subtitle
    dlg.stack[0] = root
    if len(dlg.stack) == 1:
        page = _provider_page(app, name)
        page.row = next(
            (r for _t, rows in root.tabs for r in rows if r.key == name),
            None,
        )
        _sel_on(page, "key")
        dlg.push(page)
    dlg.screen.invalidate()


def _add_again(app, dlg, spec, words: str, said: str) -> None:
    """The add was refused: the field again, holding what was typed and saying
    why, where the user is still at the list."""
    dlg.receipts.pop("add", None)
    if not _still(dlg, spec):
        return
    if len(dlg.stack) != 1:
        dlg.error["add"] = said
    else:
        page = _provider_add_page(app, words)
        dlg.error["add:field"] = said
        dlg.push(page)
    dlg.screen.invalidate()


def _key_here(app, name: str) -> None:
    """Enter on "Set key…": the hidden card, the key kept, its models listed,
    on a thread, since the card and the endpoint both wait."""
    import threading

    dlg = app.screen.dialog
    if name in _BUSY:
        return
    spec, page = dlg.spec, dlg.page
    dlg.error.pop("key", None)
    dlg.receipts.pop("key", None)
    _BUSY.add(name)

    def take() -> None:
        try:
            said, err, kept = _take_key(app, name)
        except Exception:  # noqa: BLE001
            said, err, kept = "the key could not be asked for", True, False
        finally:
            _BUSY.discard(name)
        dlg.soon(
            lambda: _back_on(
                app, dlg, spec, page, name, "key", said, err, fresh=kept
            )
        )

    threading.Thread(target=take, daemon=True, name="provider-key").start()


def _take_key(app, name: str) -> tuple[str, bool, bool]:
    """(what the row says, whether that is an error, whether a key was kept)."""
    from yvsai.backend import providers as prov

    got = app.ask_secret(f"  key for {name}> ", f"key for {name}")
    if got is None:
        return "no answer came, so nothing was kept", False, False
    if got is CANCELLED:
        return "cancelled — the key is as it was", False, False
    secret = prov.clean_secret(got) if isinstance(got, str) else ""
    if not secret:
        return "nothing typed, so nothing was kept", False, False
    try:
        prov.secrets.set(name, secret)
    except Exception:  # noqa: BLE001
        return "the key could not be kept", True, False
    p = prov.providers.items.get(name)
    n = _refresh_models(app, p) if p is not None else 0
    if n:
        return f"key kept · {n} models listed", False, True
    return "key kept · it listed no models", False, True


def _models_here(app, name: str) -> None:
    """Enter on "Refresh models": asked on a thread, said on the row, and the
    page again with its count; the list is Settings' to offer."""
    import threading

    dlg = app.screen.dialog
    if name in _BUSY:
        return
    spec, page = dlg.spec, dlg.page
    dlg.error.pop("models", None)
    dlg.receipts["models"] = "asking…"
    _BUSY.add(name)

    def ask() -> None:
        try:
            said, err = _list_models(name)
        finally:
            _BUSY.discard(name)
        dlg.soon(
            lambda: _back_on(
                app,
                dlg,
                spec,
                page,
                name,
                "models",
                said,
                err,
                fresh=not err,
            )
        )

    threading.Thread(target=ask, daemon=True, name="provider-models").start()


def _list_models(name: str) -> tuple[str, bool]:
    from yvsai.backend import providers as prov

    p = prov.providers.items.get(name)
    if p is None:
        return "it is no longer a provider here", True
    try:
        entries = prov.Providers.model_entries(p)
        found = prov.Providers.ids_from(entries)
    except Exception:  # noqa: BLE001
        return "could not list its models · Test says why", True
    if not found:
        return "it listed no models", False
    prov.providers.remember_models(p, found, entries)
    return f"{len(p.models)} models listed", False


def _back_on(
    app,
    dlg,
    spec,
    page,
    name: str,
    key: str,
    said: str,
    err: bool,
    *,
    fresh: bool = False,
) -> None:
    """Back on the loop: the page again where something it shows moved, the
    highlight on Settings, which offers the models now; and the row saying what
    happened, where the user is still on that page."""
    from yvsai.backend import providers as prov

    if not _still(dlg, spec, page):
        return
    if fresh and dlg.page is page and name in prov.providers.items:
        again = _provider_page(app, name)
        again.row = page.row
        _sel_on(again, "settings")
        dlg.pop()
        dlg.push(again)
    if err:
        dlg.receipts.pop(key, None)
        dlg.error[key] = said
    else:
        dlg.error.pop(key, None)
        dlg.receipts[key] = said
    dlg.screen.invalidate()


@command(
    "provider",
    "hosted APIs: add one, switch to one, set its routing and price",
    group="model",
    choices=lambda _app: [
        Item("list", hint="configured providers"),
        Item("test", hint="check the active one answers"),
        Item("use", hint="switch to one", prompt="provider name"),
        Item("add", hint="configure a new one", prompt="name [base url]"),
        Item("rm", hint="remove one", prompt="provider name"),
        Item(
            "kind",
            hint="api or subscription — what a call costs",
            prompt="<name> api|subscription",
        ),
        Item(
            "price",
            hint="what a model costs, when /models will not say",
            prompt="<name> <in/M> [out/M]",
        ),
        Item(
            "set",
            hint="pin this provider's own thinking level",
            prompt="<name> think <level|clear>",
        ),
    ],
    verbs={
        "list": "every endpoint, and which is active",
        "add": "a hosted provider from a name, then the API root url",
        "use": "switch to a hosted provider by name, or back to local",
        "test": "send one request and report what came back",
        "kind": "api or subscription — what a call costs",
        "price": "what a provider charges per million tokens, in and out",
        "models": "every model this endpoint offers",
        "model": "choose which of its models to use",
        "context": "how many tokens its window holds",
        "set": "pin this provider's own thinking level, or clear it",
        "route": "OpenRouter routing: which upstream providers, in what order",
        "key": "put its API key in the keyring",
        "refresh": "ask it for its model list again",
        "rm": "drop a provider, its saved API key included",
    },
    verb_aliases={
        "list": ("ls",),
        "models": ("ls-models",),
        "route": ("routing",),
        "rm": ("remove", "del"),
    },
    confirm=["rm"],
    view=True,
    lists=("list", "models", "kind", "price", "context", "route"),
    dialog=True,
)
def cmd_provider(app, arg: str = "") -> None:  # noqa: C901
    from yvsai.backend import providers as prov
    from yvsai.core.client import ChatClient
    import yvsai.commands as C

    t, R = app.t, render
    if not arg.strip() and C.open_dialog(app, lambda: _provider_spec(app)):
        return
    bits = arg.split()
    sub = bits[0].lower() if bits else "list"
    rest = bits[1:]

    if sub == "kind":
        # Explicit, because a self-hosted server on localhost is
        # neither an API nor a subscription and no rule will ever guess
        # it right.
        if len(rest) < 2 or rest[1] not in ("api", "subscription"):
            R.error("usage: /provider kind <name> api|subscription", t)
            return
        p = prov.providers.items.get(rest[0])
        if p is None:
            R.error(f"no provider {rest[0]!r}", t)
            return
        p.kind = rest[1]
        prov.providers.save()
        R.ok(f"{p.name} is a {p.kind}", t)
        return

    if sub == "price":
        if not rest:
            show_prices(app)
            return
        p = prov.providers.items.get(rest[0])
        if p is None:
            R.error(f"no provider {rest[0]!r}", t)
            return
        if not p.model:
            R.error(f"{p.name} has no model set — /model first", t)
            return
        if len(rest) == 1:
            fact, src = p.price_fact(catalogue=prov.providers.items)
            got = prov.fmt_price(fact) or "not stated"
            whose = f"  (from {src})" if src else ""
            R.info(f"{p.name} {p.model}: {got}{whose}", t)
            return
        if rest[1].lower() in ("none", "unset", "-"):
            # Back to not-stated, which is not free. Both are real
            # answers and only one of them is worth a figure on
            # screen.
            p.declare_price(p.model, None)
            prov.providers.save()
            R.ok(f"{p.name} {p.model}: price unset", t)
            return
        try:
            pin = float(rest[1])
            pout = float(rest[2]) if len(rest) > 2 else pin
        except ValueError:
            R.error("a price is a number, per million: 3 15", t)
            return
        try:
            p.declare_price(p.model, pin, pout)
        except ValueError as e:
            R.error(str(e), t)
            return
        prov.providers.save()
        R.ok(f"{p.name} {p.model}: {p.price()} per million", t)
        return

    if sub in ("list", "ls", ""):
        import yvsai.commands as C

        if not prov.providers.items:
            R.info("none configured — /provider add openai", t)
            R.info("known: " + " ".join(sorted(prov.KNOWN)), t)
            return
        lines: list[str] = []
        # Row -> provider, built as the rows are.
        owner: list[str | None] = []
        for name, p in prov.providers.items.items():
            # ⧫ for the active one.
            mark = "⧫" if name == prov.providers.active else " "
            src = prov.secrets.source_of(name)
            key = prov.redact(p.key())
            warn = "  ⚠ http" if p.insecure else ""
            lines.append(f"  {mark} {name:<12}{p.base_url}{warn}")
            owner.append(name)
            lines.append(
                f"      {p.tier()}  key {key}  ({src})"
                f"{'  model ' + p.model if p.model else ''}"
                f"{'  ctx ' + format(p.context, ',') if p.context else ''}"
            )
            owner.append(name)
            if route := p.extra_body.get("provider"):
                bits = " ".join(f"{k}={v}" for k, v in sorted(route.items()))
                lines.append(f"      routing {bits}")
                owner.append(name)
        lines += ["", f"  secrets: {prov.secrets.backend()}"]
        owner += [None, None]
        if getattr(app, "screen", None) is None:
            for ln in lines:
                R.console().print(R.esc(ln), no_wrap=True)
            return
        # Enter switches to the endpoint you are on
        app.screen.show_aside(
            "providers",
            "\n".join(lines),
            rows=C.PANEL_ROWS,
            wrap=False,
            pick=lambda i: (
                C.submit(
                    app,
                    f"/provider use {owner[i]}",
                    lambda: cmd_provider(app, f"use {owner[i]}"),
                )
                if 0 <= i < len(owner) and owner[i]
                else None
            ),
        )
        return

    elif sub == "add":
        if not rest:
            # Bare, the twenty-provider list, where a key is pasted
            # on a card and a model chosen (the onboarding design,
            # "Twenty providers, one paste")
            from yvsai.commands import provider_pick

            if provider_pick.open_list(app):
                return
            R.error("usage: /provider add <name> [base_url]", t)
            return
        name = rest[0]
        url = rest[1] if len(rest) > 1 else ""
        try:
            p = prov.providers.add(name, url)
        except ValueError as e:
            _say_add_refused(name, str(e), t)
            return
        about = [f"address  {p.base_url}"]
        listed = {} if url else prov.listed_provider(name)
        if listed and p.base_url == prov.normalise_root(listed["api"]):
            about.append("the address is from the public model list")
            if env := listed.get("env"):
                about.append(f"{name}'s own docs call its key {env[0]}")
        if p.insecure:
            R.console().print(
                f"  [{t.error}]⚠ {p.base_url} is plain http[/] "
                f"[{t.muted}]— your key will cross the network in "
                f"cleartext. Only do this on a trusted link.[/]"
            )
        key = app.ask_secret(f"  key for {name}> ", f"key for {name}")
        mark, said = "✦", f"provider {name}"
        if key:
            where = prov.secrets.set(name, key)
            said += f" · key {prov.redact(key)} stored"
            about.append(f"key stored in {where}")
        else:
            why = (
                "no prompt for the key"
                if key is None
                else "key not set"
                if key is CANCELLED
                else "no key"
            )
            said = f"{name} · {why} — /provider key {name}"
            mark = "⚠" if key is None else mark
            about.append(f"or set {prov.env_var_for(name)}")
        R.result_row(
            "Added", said, t, mark=mark, tail=_host(p.base_url), lines=about
        )
        # Adding an endpoint means intending to use it. Switching stops
        # the local server, so only switch to something that can
        # answer.
        if prov.should_activate(p, bool(key)):
            app.activate_provider(p)
        elif key:
            R.info(f"/provider use {name} switches to it", t)

    elif sub == "use":
        if not rest:
            R.error("usage: /provider use <name>  ·  /provider use local", t)
            return
        if rest[0] in ("local", "none", "off"):
            app.go_local()
            R.ok("back to the local server", t)
            if app.model:
                app.client = ChatClient(f"{app.srv.base_url()}/v1")
            return
        try:
            p = prov.providers.use(rest[0])
        except KeyError:
            R.error(f"no provider {rest[0]!r}", t)
            return
        if app.activate_provider(p):
            say_about_tools(app, p)

    elif sub in ("models", "ls-models"):
        name = rest[0] if rest else prov.providers.active
        p = prov.providers.items.get(name or "")
        if not p:
            R.error("usage: /provider models <name>", t)
            return
        try:
            entries = prov.Providers.model_entries(p)
            ms = prov.Providers.ids_from(entries)
        except Exception as e:  # noqa: BLE001
            if p.models:
                R.warn(f"{str(e)[:80]} — showing what was saved", t)
                ms = list(p.models)
            else:
                R.error(str(e)[:160], t)
                return
        else:
            prov.providers.remember_models(p, ms, entries)
        for m in ms[:60]:
            mark = t.bullet if m == p.model else " "
            R.console().print(f"  [{t.primary}]{mark}[/] {R.esc(m)}")
        if len(ms) > 60:
            R.info(f"… {len(ms) - 60} more", t)
        R.info(
            f"choose with /provider model {p.name} <id>, or in /provider: "
            f"{p.name} › Settings › Default model",
            t,
        )

    elif sub == "model":
        if len(rest) < 2:
            R.error("usage: /provider model <name> <model-id>", t)
            return
        p = prov.providers.items.get(rest[0])
        if not p:
            R.error(f"no provider {rest[0]!r}", t)
            return
        p.model = rest[1]
        prov.providers.save()
        R.ok(f"{p.name} → {p.model}", t)

    elif sub == "context":
        if len(rest) < 2:
            R.error("usage: /provider context <name> <tokens>", t)
            return
        p = prov.providers.items.get(rest[0])
        if not p:
            R.error(f"no provider {rest[0]!r}", t)
            return
        try:
            p.context = int(rest[1].replace(",", "").replace("_", ""))
        except ValueError:
            R.error(f"not a number: {rest[1]!r}", t)
            return
        prov.providers.save()
        app._ctx_cache = None
        R.ok(f"{p.name} context {p.context:,}", t)

    elif sub == "set":
        # A provider's own thinking level, which wins over /think while
        # this provider is in use. `set <name> think <level|clear>`.
        from yvsai.core import reasoning as rz

        if len(rest) < 2 or rest[1] != "think":
            R.error("usage: /provider set <name> think <level|clear>", t)
            return
        p = prov.providers.items.get(rest[0])
        if not p:
            R.error(f"no provider {rest[0]!r}", t)
            return
        val = rest[2] if len(rest) > 2 else ""
        if val in ("", "clear", "unset", "-"):
            p.think = ""
            prov.providers.save()
            R.ok(f"{p.name} follows the global /think dial", t)
            return
        lvl = rz.parse(val)
        if lvl is None:
            R.error(f"no level {val!r} — levels: {' '.join(rz.LEVELS)}", t)
            return
        p.think = lvl
        prov.providers.save()
        R.ok(f"{p.name} thinks at {lvl}, over the global dial", t)

    elif sub in ("route", "routing"):
        if not rest:
            R.error(
                "usage: /provider route <name> <field> [value]  ·  "
                "fields: zdr order only ignore sort data_collection "
                "allow_fallbacks require_parameters quantizations",
                t,
            )
            return
        p = prov.providers.items.get(rest[0])
        if not p:
            R.error(f"no provider {rest[0]!r}", t)
            return
        if len(rest) < 2:
            body = p.extra_body.get("provider", {})
            if not body:
                R.info(f"{p.name}: no routing set", t)
            else:
                for k, v in sorted(body.items()):
                    R.console().print(f"  [{t.muted}]{R.esc(k)}[/] {R.esc(v)}")
            return
        try:
            p.extra_body = prov.set_routing(
                p.extra_body, rest[1], " ".join(rest[2:])
            )
        except ValueError as e:
            R.error(str(e), t)
            return
        prov.providers.save()
        shown = p.extra_body.get("provider", {})
        R.ok(f"{p.name} routing: {shown or 'none'}", t)
        if shown.get("zdr"):
            R.info(
                "zdr only ever enables — it ORs with your account setting "
                "at openrouter.ai/settings/privacy and cannot switch it off",
                t,
            )

    elif sub == "test":
        name = rest[0] if rest else prov.providers.active
        p = prov.providers.items.get(name or "")
        if not p:
            R.error("usage: /provider test <name>", t)
            return
        ok, msg = prov.Providers.test(p)
        (R.ok if ok else R.error)(f"{p.name}: {msg}", t)

    elif sub in ("rm", "remove", "del"):
        if not rest:
            R.error("usage: /provider rm <name>", t)
            return
        if rest[0] not in prov.providers.items:
            R.error(f"no provider called {rest[0]!r}", t)
            return
        was_active = bool(app.remote and app.remote.name == rest[0])
        prov.providers.remove(rest[0])
        if was_active:
            # Removing what you are talking to. Clearing `remote`
            # alone left app.client pointed at the endpoint with
            # its key gone.
            app.go_local()
            app.remote = None
        R.ok(f"{rest[0]} removed, key deleted", t)

    elif sub == "key":
        if not rest:
            R.error("usage: /provider key <name>", t)
            return
        # Resolved before the prompt, not after the write.
        target = prov.providers.resolve(rest[0])
        if target is None:
            near = [
                n
                for n in prov.providers.items
                if n.lower().startswith(rest[0][:2].lower())
            ]
            hint = f" — did you mean: {', '.join(near)}?" if near else ""
            R.error(f"no provider called {rest[0]!r}{hint}", t)
            return
        k = app.ask_secret(f"  key for {target}> ", f"key for {target}")
        if k is None:
            R.warn("no prompt available for the key", t)
            return
        if k is CANCELLED:
            R.info("cancelled — key unchanged", t)
            return
        if k:
            where = prov.secrets.set(target, k)
            R.ok(f"key {prov.redact(k)} stored in {where}", t)
            # Storing the key is the first moment the endpoint will
            # answer, so this is when its catalogue becomes
            # knowable.
            if p := prov.providers.items.get(target):
                if n := _refresh_models(app, p):
                    R.ok(f"{p.name}: {n} models remembered", t)

    elif sub == "refresh":
        keyed = [
            x for x in prov.providers.items.values() if x.key() or x.is_local
        ]
        if not keyed:
            R.info("no providers with a key to refresh", t)
            return
        from yvsai.tools import rows as _rows

        got = [(x.name, _refresh_models(app, x)) for x in keyed]
        said = [
            f"{name}: {n:,} models" if n else f"{name}: no answer"
            for name, n in got
        ]
        answered = [n for _name, n in got if n]
        total = sum(answered)
        if not answered:
            R.result_row(
                "Models",
                f"no answer from {_rows.count(len(got), 'provider')}",
                t,
                mark="✗",
                tail="/provider",
                lines=said,
            )
            return
        R.result_row(
            "Models",
            f"{len(answered)} of {_rows.count(len(got), 'provider')} "
            f"answered · {total:,} models",
            t,
            mark="↻",
            tail="refreshed",
            lines=said,
        )

    else:
        R.error(f"unknown: /provider {sub}", t)


def _host(url: str) -> str:
    """The host an address names, for a row's tail; the address itself where it
    names none."""
    from urllib.parse import urlparse

    try:
        return urlparse(url).hostname or url
    except ValueError:
        return url


def _say_add_refused(name: str, why: str, t) -> None:
    """`/provider add` refused, as one ✗ row."""
    head, sep, known = why.partition(" (")
    if sep and known.endswith(")") and "not a known provider" in head:
        render.result_row(
            "Added",
            f"{name!r} is not a known provider — give its API address too",
            t,
            mark="✗",
            tail="/provider add",
            lines=[head, f"the presets: {known[:-1]}"],
        )
        return
    render.error(why, t)


def show_prices(app) -> None:
    """What every model you have costs, and whose price that is."""
    from yvsai.backend import providers as prov

    import yvsai.commands as C

    t, R = app.t, render
    if not prov.providers.items:
        R.info("none configured — /provider add openai", t)
        return
    index = prov.price_index(prov.providers.items)
    lines: list[str] = []
    own = borrowed = blank = 0
    for name, p in prov.providers.items.items():
        mark = "⧫" if name == prov.providers.active else " "
        mdl = p.model or "(no model set)"
        lines.append(f"  {mark} {name:<12}{mdl}")
        fact, src = p.price_fact(catalogue=prov.providers.items)
        # What a subscription's tokens are worth, and that you are not
        # paying it.
        paid = "" if p.tier() == "api" else " · not charged"
        if not fact:
            blank += 1
            lines.append(f"        not stated by anyone{paid}")
        else:
            if src:
                borrowed += 1
                whose = f"from {src}"
            elif fact.get("_price_declared"):
                own += 1
                whose = "set here"
            else:
                own += 1
                whose = "own"
            lines.append(
                f"        {prov.fmt_price(fact)} per million · {whose}{paid}"
            )
        # How much of the rest of this endpoint's catalogue is covered,
        # counting what it could borrow.
        if len(p.models) > 1:
            have = sum(
                1
                for m in p.models
                if prov.cost_of(p.info.get(m) or {}, 1, 1) is not None
                or prov.price_key(m) in index
            )
            lines.append(f"        {have} of {len(p.models)} models priced")
    lines += [
        "",
        f"  {own} own · {borrowed} borrowed · {blank} unknown",
        "  /provider price <name> <in/M> [out/M] to state one",
    ]
    if getattr(app, "screen", None) is None:
        for ln in lines:
            R.console().print(R.esc(ln), no_wrap=True)
        return
    app.screen.show_aside(
        "prices", "\n".join(lines), rows=C.PANEL_ROWS, wrap=False
    )


def _refresh_models(app, p) -> int:
    """Fetch and keep a provider's catalogue."""
    from yvsai.backend import providers as prov

    try:
        entries = prov.Providers.model_entries(p)
        found = prov.Providers.ids_from(entries)
    except Exception:  # noqa: BLE001
        return 0
    prov.providers.remember_models(p, found, entries)
    return len(p.models)


def bench(app, arg: str = "") -> None:
    """Measure decode, and optionally prefill."""
    from yvsai.backend import bench as bench_mod

    t, R = app.t, render
    if not app.client:
        R.error("no server running", t)
        return
    if getattr(app, "remote", None):
        # Decode speed is a property of the local server.
        R.error(
            "bench times the local llama-server — switch with "
            "/provider use local first",
            t,
        )
        return
    sp = app._activity
    want_prefill = arg.strip().lower() in ("prefill", "full", "all")

    R.info("benchmark — 3 runs", t)
    if sp is not None:
        sp.label = "Benchmarking"
    results = bench_mod.run_suite(
        app.client,
        3,
        on_progress=lambda m: setattr(sp, "label", m) if sp else None,
    )
    import yvsai.commands as C

    # ⚠ for a run that is not reliable, and nothing for one that is.
    lines = [f"  {'⚠' if not r.reliable else ' '} {r.line()}" for r in results]
    lines += ["", f"  {bench_mod.spread_note(results)}"]

    if not want_prefill:
        lines += [
            "",
            "  /bench prefill also measures prompt processing —"
            " slower, but it is what a cache miss costs",
        ]
        C.show_panel(app, "bench", lines)
        return

    R.info("prefill — sending large uncached prompts", t)
    pre = bench_mod.run_prefill(
        app.client,
        on_progress=lambda m: setattr(sp, "label", m) if sp else None,
    )
    lines += ["", "  prefill"]
    for r in pre:
        mark = "⚠" if not r.reliable else " "
        lines.append(f"  {mark} {r.line()}  {r.note}")
    if note := bench_mod.cache_note(pre):
        lines += [""] + [f"  {ln}" for ln in note.split("\n")]
    if sp is not None:
        sp.label = ""
    C.show_panel(app, "bench", lines)


def _hub_token(app, repo: str) -> str | None:
    """A Hugging Face token, asked masked and kept in the keyring."""
    t, R = app.t, render
    from yvsai.backend import hub
    from yvsai.backend import providers as prov
    from yvsai.ui.screen import CANCELLED

    R.info(
        f"{repo} needs a Hugging Face token: accept its terms at "
        f"{hub.BASE}/{repo} while signed in, then make a read token at "
        f"{hub.TOKEN_PAGE}",
        t,
    )
    k = app.ask_secret("  Hugging Face token> ", "Hugging Face token")
    if k is None or k is CANCELLED or not k:
        R.info("no token stored — nothing downloaded", t)
        return None
    where = prov.secrets.set(hub.SECRET, k)
    R.ok(f"token {prov.redact(k)} stored in {where}", t)
    return k


def pull_model(app, link: str) -> bool:
    """True once it is loaded."""
    t, R = app.t, render
    import os
    import urllib.error

    from yvsai.backend import builds, hub
    from yvsai.backend import models as models_mod
    from yvsai.backend import providers as prov
    from yvsai.commands import setup as setup_cmd
    from yvsai.core import fetching
    from yvsai.core.ask import Option
    from yvsai.core.client import http_error_detail

    try:
        ref = hub.parse(link)
    except hub.LinkError as e:
        R.error(str(e), t)
        return False
    token = prov.secrets.get(hub.SECRET) or os.environ.get("HF_TOKEN") or None
    page = f"{hub.BASE}/{ref.repo}"
    for attempt in (1, 2):
        try:
            lst = hub.listing(ref, token=token)
            break
        except urllib.error.HTTPError as e:
            if e.code in (401, 403) and token is None and attempt == 1:
                token = _hub_token(app, ref.repo)
                if token:
                    continue
                return False
            R.error(
                f"Hugging Face would not list {ref.repo} ({e.code}) — "
                f"check {page}: {http_error_detail(e)}",
                t,
            )
            return False
        except fetching.Stopped:
            R.info("stopped — nothing downloaded", t)
            return False
        except hub.HubError as e:
            R.error(str(e), t)
            return False
        except OSError as e:
            R.error(f"could not read {ref.repo}: {fetching.explain(e)}", t)
            return False
    hw = builds.probe()
    vram = hw.nvidia[0].vram_mib << 20 if hw.nvidia else 0
    ram = hub.ram_bytes()
    order = hub.order(lst.choices)

    def says(c):
        return f"{c.size / 1e9:.1f} GB · {hub.fit(c.size, vram, ram)}"

    # Q4_K_M is marked because llama.cpp's own `-hf` takes it, never
    # because of this machine; the fit is information beside every row.
    rows = [
        Option(c.name, says(c), suggested=hub.quant_of(c.name) == "Q4_K_M")
        for c in order[: setup_cmd.MODEL_ROWS]
    ]
    more = len(order) - len(rows)
    name = setup_cmd._ask(
        app,
        f"Which file of {lst.repo}?"
        + (f" {more} more — type a quant for one not listed" if more else ""),
        rows,
        header="Model",
    )
    choice = next((c for c in lst.choices if c.name == name), None)
    if choice is None and name:
        choice = next(
            (c for c in lst.choices if name.upper() in c.name.upper()), None
        )
    if choice is None:
        R.info(
            "nothing downloaded"
            + (f" — {lst.repo} has no {name!r}" if name else ""),
            t,
        )
        return False
    if lst.gated and token is None:
        token = _hub_token(app, lst.repo)
        if token is None:
            return False
    R.notice_row(
        "Model", f"{choice.name} · {says(choice)}", t, tail=lst.repo, mark="⇣"
    )
    act = getattr(app, "_activity", None)
    word = getattr(act, "label", "")

    def progress(done, total):
        if act is not None:
            act.label = (
                f"downloading {choice.name} · {done / 1e9:.1f} of "
                f"{total / 1e9:.1f} GB"
            )

    try:
        for attempt in (1, 2):
            try:
                path = hub.download(
                    lst, choice, token=token, on_progress=progress
                )
                break
            except urllib.error.HTTPError as e:
                if e.code in (401, 403) and token is None and attempt == 1:
                    token = _hub_token(app, lst.repo)
                    if token:
                        continue
                    return False
                R.error(
                    f"Hugging Face refused {choice.name} ({e.code}) — accept "
                    f"the model's terms at {page} and check the token at "
                    f"{hub.TOKEN_PAGE}: {http_error_detail(e)}",
                    t,
                )
                return False
            except fetching.Stopped:
                R.info("stopped — nothing kept", t)
                return False
            except hub.HubError as e:
                R.error(str(e), t)
                return False
            except OSError as e:
                R.error(f"download failed: {fetching.explain(e)}", t)
                return False
    finally:
        if act is not None:
            act.label = word
    # The file's name: the folder is `/config`'s "downloaded models", and a
    # whole path in a rail row is middle-elided into one nobody can use.
    R.notice_row("Model", path.name, t, tail="saved", mark="⧫")
    app.models = models_mod.discover()
    want = path.resolve()
    idx = next(
        (i for i, m in enumerate(app.models) if m.path.resolve() == want), None
    )
    if idx is None:
        R.result_row(
            "Model",
            f"{path.name} is not in the model list — /model lists what "
            "is found",
            t,
            mark="⚠",
            tail="/model",
            lines=[f"saved at {path}"],
        )
        return False
    app.cmd(f"/model {idx}")
    return True
