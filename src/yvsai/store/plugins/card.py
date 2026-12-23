"""The card an install puts, and the one an update puts."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

from yvsai import paths
from yvsai.store.plugins import store
from yvsai.store.plugins.runs import _shown, runs_of
from yvsai.store.skills import scrubbed

WIDTH = 100

_ROOT = re.compile(
    r"\$\{(?:CLAUDE_PLUGIN_ROOT|PLUGIN_ROOT)(?::-[^}]*)?\}"
    r"|\$(?:CLAUDE_PLUGIN_ROOT|PLUGIN_ROOT)(?![A-Za-z0-9_])"
)
_DATA = re.compile(
    r"\$\{(?:CLAUDE_PLUGIN_DATA|PLUGIN_DATA)(?::-[^}]*)?\}"
    r"|\$(?:CLAUDE_PLUGIN_DATA|PLUGIN_DATA)(?![A-Za-z0-9_])"
)
_VAR = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_.]*)(?::-[^}]*)?\}|\$([A-Za-z_][A-Za-z0-9_]*)"
)
# The program's own variables, given to a plugin and never read from the user's
# environment.
_OWN = frozenset(
    {
        "CLAUDE_PLUGIN_ROOT",
        "PLUGIN_ROOT",
        "CLAUDE_PLUGIN_DATA",
        "PLUGIN_DATA",
        "CLAUDE_PROJECT_DIR",
    }
)
_DIGEST = re.compile(r"[0-9a-f]{64}|unreadable")
_WORDS_ASIDE = " (its words aside)"


def _rows(text: str) -> list[str]:
    """One card line as rows of at most `WIDTH`: shown as one line (`_shown`),
    then wrapped, never cut."""
    text = _shown(str(text))
    if len(text) <= WIDTH:
        return [text]
    lead = " " * (len(text) - len(text.lstrip(" ")) + 4)
    out = [text[:WIDTH]]
    rest = text[WIDTH:]
    room = max(20, WIDTH - len(lead))
    while rest:
        out.append(lead + rest[:room])
        rest = rest[room:]
    return out


def _join(rows: list[str]) -> str:
    return "\n".join(r for row in rows for r in _rows(row))


def _folders(p) -> tuple[str, str]:
    """(the version folder the install writes, its data folder)."""
    pin = store._pin_of(p.pinned)
    base = paths.plugins_dir()
    name = p.plan.name
    root = (
        str(base / "cache" / p.market / name / pin[:12])
        if pin
        else "${CLAUDE_PLUGIN_ROOT}"
    )
    return root, str(base / "data" / p.market / name)


def _put_in(text: str, root: str, data: str) -> str:
    text = _ROOT.sub(lambda _m: root, text)
    return _DATA.sub(lambda _m: data, text)


def _command(command, root: str, data: str) -> str:
    if isinstance(command, list):
        return shlex.join(_put_in(str(c), root, data) for c in command)
    return _put_in(str(command), root, data)


def _env_names(plan) -> list[str]:
    """The variables the plugin's commands and servers read from the
    environment, by name: what a fenced program is given (the builder check's
    item 2), so each is on the card."""
    texts: list[str] = []
    for h in plan.hooks:
        c = h.command
        texts += [str(x) for x in c] if isinstance(c, list) else [str(c)]
    texts += [mon.command for mon in getattr(plan, "monitors", None) or []]

    def walk(v):
        if isinstance(v, str):
            texts.append(v)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(plan.servers)
    walk(getattr(plan, "lsp", None) or {})
    found = set()
    for t in texts:
        for m in _VAR.finditer(t):
            name = m.group(1) or m.group(2)
            if name in _OWN or name.startswith("user_config."):
                continue
            found.add(name)
    return sorted(found)


def _hooks(plan, root: str, data: str) -> list[str]:
    """One line a handler: when it runs and what runs."""
    out = []
    for h in plan.hooks:
        on = f"on {h.matcher}" if h.matcher else "on every one"
        if getattr(h, "if_", ""):
            on += f" if {h.if_}"
        how = []
        if h.shell:
            how.append(h.shell)
        if h.async_:
            how.append("not waited for")
        if getattr(h, "on_failure", "") == "block":
            how.append("a failure refuses")
        how_s = f" ({', '.join(how)})" if how else ""
        kind = getattr(h, "type", "command")
        if kind == "http":
            what = (
                f"posts the event to {scrubbed(h.url)} — the data leaves "
                "this machine"
            )
        elif kind == "mcp_tool":
            what = f"calls {scrubbed(h.tool)} on its server {h.server}"
        elif kind in ("prompt", "agent"):
            who = "asks the model" if kind == "prompt" else "starts an agent"
            model = f" ({scrubbed(h.model)})" if h.model else ""
            what = f"{who}{model}: {scrubbed(' '.join(h.prompt.split()))}"
        else:
            what = _command(h.command, root, data)
        out.append(f"  hook {h.event} {on}{how_s}: {what}")
    return out


def _monitors(plan, root: str, data: str) -> list[str]:
    """Each monitor with when it starts and its command after the plugin's
    folder is put in: a program left running for the session, whose output the
    model is told."""
    out = []
    for mon in getattr(plan, "monitors", None) or []:
        if mon.when.startswith("on-skill-invoke:"):
            skill = mon.when.split(":", 1)[1]
            if ":" not in skill:
                skill = f"{plan.name}:{skill}"
            when = f"from the first time {skill} is loaded"
        else:
            when = "from each start"
        cmd = _command(mon.command, root, data)
        out.append(
            f"  monitor {mon.name} ({when}, left running, its output told "
            f"to the model): {cmd}"
        )
    return out


def _servers(plan, root: str, data: str) -> list[str]:
    out = []
    for key in sorted(plan.servers):
        spec = plan.servers[key]
        if not isinstance(spec, dict):
            out.append(f"  server {key}: {spec!r}")
            continue
        if spec.get("command"):
            argv = [
                str(spec.get("command")),
                *map(str, spec.get("args") or []),
            ]
            line = shlex.join(_put_in(a, root, data) for a in argv)
            if b := (getattr(plan, "bundles", None) or {}).get(key):
                # Its files are not in the version folder: an
                # archive there is unpacked where it runs
                # (`bundle.py`).
                line += f" (unpacked from {b.get('path')})"
            out.append(f"  server {key}: {line}")
        elif spec.get("url"):
            out.append(f"  server {key}: {spec.get('url')} (remote)")
        else:
            out.append(f"  server {key}: names no command and no address")
        env = spec.get("env")
        if isinstance(env, dict):
            for k in sorted(env, key=str):
                v = _put_in(str(env[k]), root, data)
                out.append(f"    env {_shown(f'{k}={v}')}")
        headers = spec.get("headers")
        if isinstance(headers, dict):
            for k in sorted(headers, key=str):
                v = _put_in(str(headers[k]), root, data)
                out.append(f"    header {_shown(f'{k}: {v}')}")
    return out


def _lsp(plan, root: str, data: str) -> list[str]:
    """Each language server: its command line, the extensions it takes and its
    environment value and all, as a server's."""
    out = []
    table = getattr(plan, "lsp", None) or {}
    for key in sorted(table):
        spec = table[key]
        argv = [str(spec.get("command")), *map(str, spec.get("args") or [])]
        line = shlex.join(_put_in(a, root, data) for a in argv)
        exts = ", ".join(sorted(spec.get("extensionToLanguage") or {}))
        out.append(f"  language server {key} ({exts}): {line}")
        env = spec.get("env")
        if isinstance(env, dict):
            for k in sorted(env, key=str):
                v = _put_in(str(env[k]), root, data)
                out.append(f"    env {_shown(f'{k}={v}')}")
    return out


def _scripts(plan) -> list[str]:
    by: dict[str, int] = {}
    for rel in plan.scripts:
        parts = str(rel).split("/")
        folder = "/".join(parts[:2]) if len(parts) > 2 else str(rel)
        by[folder] = by.get(folder, 0) + 1
    return [
        f"  {n} script{'' if n == 1 else 's'} under {folder}"
        for folder, n in sorted(by.items())
    ]


def _fence_line(plan, fenced: bool) -> str:
    from yvsai.store.plugins import install

    if not install._can_fence():
        return (
            "  not fenced on this machine: its programs run with your "
            "environment and your access"
        )
    if fenced:
        return (
            "  fenced: the working folder and its own data folder "
            "written, its own folder read, the network open"
        )
    return (
        "  not fenced: its programs run with your environment and your access"
    )


def _front(path: Path) -> dict:
    from yvsai.store.skills import _split

    try:
        fm, _ = _split(Path(path).read_text(errors="replace"))
    except OSError:
        return {}
    return fm if isinstance(fm, dict) else {}


def _agents(plan) -> list[str]:
    out = []
    for name, path in plan.agents:
        tools = _front(path).get("tools")
        if tools is None:
            out.append(f"  agent {name}: writes (no tools list: every tool)")
            continue
        items = (
            tools
            if isinstance(tools, list)
            else re.split(r"[,\s]+", str(tools))
        )
        named = ", ".join(t for t in (str(x).strip() for x in items) if t)
        out.append(f"  agent {name}: may use {named or 'nothing'}")
    return out


def cost(plan) -> int:
    """What the plugin adds to every request, in `est_tokens`: a line in the
    skills index per skill and command, a line in the spawn description per
    agent type."""
    from yvsai.core.compaction import est_tokens

    lines = []
    for name, path in [*plan.skills, *plan.commands, *plan.agents]:
        desc = str(_front(path).get("description") or "")
        lines.append(f"- {name}: {desc[:250]}")
    return est_tokens("\n".join(lines)) if lines else 0


def _namesakes(p) -> list[str]:
    try:
        items = store.load()
    except Exception:  # noqa: BLE001
        return []
    me = f"{p.market}/{p.plan.name}"
    return sorted(
        i.id for i in items.values() if i.name == p.plan.name and i.id != me
    )


def _replaces(p) -> str:
    """The row saying this install takes the id of a plugin from another
    source, whose saved settings `install.commit` drops."""
    from yvsai.store.plugins import install

    try:
        old = store.load().get(f"{p.market}/{p.plan.name}")
    except Exception:  # noqa: BLE001
        return ""
    if old is None or install.same_source(old.source, p.pinned):
        return ""
    was = str(old.source.get("label") or old.source.get("url") or "?")
    now = p.pinned.label or p.pinned.url
    return (
        f"replaces {old.id} from {was} with {now}; its saved settings are "
        f"dropped"
    )


# How many copied links the card names before it counts the rest.
LINKS_SHOWN = 8


def links_line(p) -> str:
    """The links the fetch copied, as `link → target` with the target as the
    link wrote it, or ""."""
    links = list(getattr(p, "links", None) or ())
    if not links:
        return ""
    n = len(links)
    named = ", ".join(f"{a} → {b}" for a, b in links[:LINKS_SHOWN])
    more = f", and {n - LINKS_SHOWN} more" if n > LINKS_SHOWN else ""
    return f"{n} link{'' if n == 1 else 's'} copied: {named}{more}"


# The scripts npm runs at an install of the package itself.
_NPM_SCRIPTS = ("preinstall", "install", "postinstall")


def npm_line(p) -> str:
    """What npm does for this plugin, in this program's words, or ""."""
    from yvsai.store.plugins import node

    pkg = node.package(p.staged)
    if pkg is None:
        return ""
    parts = []
    if said := node.line(p.staged):
        parts.append(said)
    scripts = (
        pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
    )
    run = [
        s
        for s in _NPM_SCRIPTS
        if isinstance(scripts.get(s), str) and scripts[s].strip()
    ]
    if run:
        many = len(run) > 1
        parts.append(
            f"its own {' and '.join(run)} script{'s are' if many else ' is'} "
            f"not run"
        )
    return "; ".join(parts)


def _workflows(plan) -> list[str]:
    """One row per workflow: its name, its file, and that Node runs it."""
    out = []
    for name, path in getattr(plan, "workflows", None) or []:
        try:
            rel = path.relative_to(plan.root).as_posix()
        except ValueError:
            rel = path.name
        out.append(
            f"  workflow {name}: {rel} under node, its agents subagents "
            f"on your model"
        )
    return out


def _deps_rows(p, fenced: bool) -> list[str]:
    """Every plugin `p` brings, each with its own card, indented under it: one
    yes installs them all, so each is shown as it would be shown alone, what it
    runs included."""
    from yvsai.store.plugins import install

    rows = []
    if getattr(p, "already", None):
        rows.append("needs, already installed: " + ", ".join(p.already))
    deps = install.flat_deps(p) if getattr(p, "deps", None) else []
    if deps:
        n = len(deps)
        rows.append(
            f"needs {n} more plugin{'' if n == 1 else 's'}, installed with "
            f"it on this one yes:"
        )
        for d in deps:
            sub = card(d, fenced, cost(d.plan), alone=True).splitlines()
            rows += ["  " + r for r in sub]
    return rows


def card(p, fenced: bool, cost_tokens: int, alone: bool = False) -> str:
    """The install card for `p`, one row per line; with what it brings after it
    unless `alone`."""
    from yvsai.store.plugins import install

    plan = p.plan
    root, data = _folders(p)
    head = f"{plan.name} {plan.version}".strip()
    rows = [head, f"from {p.pinned.label or p.pinned.url}"]
    if copied := links_line(p):
        rows.append(copied)
    if left_out := npm_line(p):
        rows.append(left_out)
    if not plan.default_enabled:
        rows.append(
            "installs switched off, as its manifest says (defaultEnabled "
            f"false): /plugin on {plan.name} switches it on"
        )
    shown = [
        plan.display_name,
        plan.category,
        plan.brand_color and f"colour {plan.brand_color}",
        plan.logo and f"logo {plan.logo}",
    ]
    if any(shown):
        rows.append("shown as: " + " · ".join(x for x in shown if x))
    if plan.description:
        rows.append(f"says of itself: {plan.description}")
    if replaced := _replaces(p):
        rows.append(replaced)
    if others := _namesakes(p):
        rows.append(
            f"another plugin of this name is installed: {', '.join(others)}"
        )
    runs = install.runs_anything(plan)
    if runs:
        rows.append("runs:")
        rows += _hooks(plan, root, data)
        rows += _monitors(plan, root, data)
        rows += _servers(plan, root, data)
        rows += _lsp(plan, root, data)
        rows += [f"  program {b}" for b in plan.bin]
        rows += _scripts(plan)
        rows += _workflows(plan)
        if env := _env_names(plan):
            rows.append(f"  reads from your environment: {', '.join(env)}")
        rows += [
            f"  unpinned: {u} — runs whatever the registry serves at each "
            f"start"
            for u in plan.unpinned
        ]
        rows.append(_fence_line(plan, fenced))
    else:
        rows += _servers(plan, root, data)
        rows.append("runs nothing on this machine — text only")
    if plan.skills:
        rows.append("skills: " + ", ".join(n for n, _ in plan.skills))
    if plan.commands:
        rows.append(
            "commands, read as skills: "
            + ", ".join(n for n, _ in plan.commands)
        )
    rows += _agents(plan)
    if plan.themes:
        rows.append("themes: " + ", ".join(n for n, _ in plan.themes))
    if styles := getattr(plan, "output_styles", None):
        rows.append("output styles: " + ", ".join(n for n, _ in styles))
    if plan.unused:
        rows.append("not used here: " + ", ".join(plan.unused))
    if plan.skipped_events:
        rows.append(
            "hook events not fired here: " + ", ".join(plan.skipped_events)
        )
    if plan.dropped_keys:
        rows.append("not read: " + ", ".join(plan.dropped_keys))
    if plan.network_hosts:
        rows.append(
            "says it reaches: "
            + ", ".join(plan.network_hosts)
            + " (its own list, not enforced: the network is open)"
        )
    if plan.user_config:
        asked = []
        for key, spec in plan.user_config.items():
            spec = spec if isinstance(spec, dict) else {}
            what = key + (" (secret)" if spec.get("sensitive") else "")
            if title := spec.get("title"):
                what += f" — {title}"
            asked.append(what)
        rows.append("asks for: " + "; ".join(asked))
    rows.append(f"always in the prompt: ~{cost_tokens} tokens")
    if not alone:
        rows += _deps_rows(p, fenced)
    return _join(rows)


def _file_key(line: str) -> str | None:
    """A digest line's whole path part or None for any other line."""
    if not line.startswith("file "):
        return None
    body = line[: -len(_WORDS_ASIDE)] if line.endswith(_WORDS_ASIDE) else line
    head, _, last = body.rpartition(" ")
    return head if head and _DIGEST.fullmatch(last) else None


def _diff(old: list[str], new: list[str]) -> list[str]:
    """What went and came, counted and a file whose path stayed said once."""
    from collections import Counter

    def by_file(lines):
        files, rest = {}, []
        for ln in lines:
            key = _file_key(ln)
            if key is not None and key not in files:
                files[key] = ln
            else:
                rest.append(ln)
        return files, Counter(rest)

    of, orest = by_file(old)
    nf, nrest = by_file(new)
    out = []
    for ln, n in (orest - nrest).items():
        out += [f"- {ln}"] * n
    for ln, n in (nrest - orest).items():
        out += [f"+ {ln}"] * n
    for key in sorted(set(of) | set(nf)):
        if key in of and key in nf:
            if of[key] != nf[key]:
                out.append(f"changed: {key[len('file ') :]}")
        elif key in of:
            out.append(f"- {of[key]}")
        else:
            out.append(f"+ {nf[key]}")
    return out


def changes(old, p) -> list[str]:
    """The lines that differ between what `old` runs and what `p` would, under
    `old`'s fence."""
    _, lines = runs_of(p.plan, fenced=old.fenced)
    return _diff(store.approved_lines(old), lines)


def changed_card(inst, lines: list[str]) -> str:
    """The card a plugin gets when its own folder no longer hashes to what was
    approved (`update.offer_changed`): the update card's shape, what runs now
    against what was approved, every line and none cut."""
    diff = _diff(store.approved_lines(inst), list(lines))
    rows = [
        f"{inst.name} {inst.version or '?'}".rstrip(),
        "its own folder changed since it was installed, by the plugin's "
        "own programs or by something else:",
        f"  {inst.path}",
        "what runs now, against what was approved:",
        *(diff or ["  no line differs, though the digest does"]),
        "fence: " + ("on" if inst.fenced else "off, as set"),
        "a yes loads it as its folder is now; a no switches it off",
    ]
    return _join(rows)


def update_card(old, p) -> str:
    """The card an update that changes what runs puts."""
    plan = p.plan
    rows = [
        f"{old.name} {old.version or '?'} → {plan.version or '?'}",
        f"from {p.pinned.label or p.pinned.url}",
    ]
    if left_out := npm_line(p):
        rows.append(left_out)
    from yvsai.store.plugins import install

    if not install.same_source(old.source, p.pinned):
        was = str(old.source.get("label") or old.source.get("url") or "?")
        rows.append(
            f"the source moved: {was} → {p.pinned.label or p.pinned.url}; "
            f"its saved settings are dropped, and it stays on or off as it "
            f"is set"
        )
    rows.append("what runs changed:")
    diff = changes(old, p)
    rows += diff
    if not diff:
        rows.append("  nothing — only the text moved")
    rows.append(
        "fence: " + ("on, as installed" if old.fenced else "off, as set")
    )
    return _join(rows)
