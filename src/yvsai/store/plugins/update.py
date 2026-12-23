"""A newer version is read into staging and compared with what is installed.
The same bytes under a new pin is nothing to do.
"""

from __future__ import annotations

import dataclasses
import threading
import time

from yvsai import paths
from yvsai.core import trace
from yvsai.store import config_io
from yvsai.store.plugins import card as pcard
from yvsai.store.plugins import fetch as pf
from yvsai.store.plugins import install, store
from yvsai.store.plugins import market as pm
from yvsai.store.plugins.runs import runs_of

DAY = 86400.0

_LOCK = threading.RLock()
_WAITING: dict[str, tuple[object, install.Prepared]] = {}


def _file():
    return paths.plugins_dir() / "updates.json"


def state() -> dict:
    """`{"last": when a pass last began, "error": the last failure's sentence,
    "error_at": its time}`; empty where none is kept."""
    try:
        data = config_io.load(_file())
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(**kw) -> None:
    with _LOCK:
        data = {**state(), **kw, "version": 1}
        data.pop("_readme", None)
        try:
            store._mkdirs(_file().parent)
            config_io.save(_file(), data)
        except OSError:
            pass


def due(now: float | None = None) -> bool:
    now = time.time() if now is None else now
    try:
        last = float(state().get("last") or 0)
    except (TypeError, ValueError):
        last = 0.0
    return now - last >= DAY


def _latest(inst, src: pf.Pinned, markets: dict) -> pf.Pinned:
    """The pin the plugin's source names now."""
    if inst.market in ("github", "git", "npm"):
        return pf.pin(dataclasses.replace(src, sha="", label=""))
    m = markets.get(inst.market)
    if m is None:
        try:
            m = install.load_market(inst.market, refresh=True)
        except ValueError as e:
            m = e
        markets[inst.market] = m
    if isinstance(m, Exception):
        raise ValueError(str(m))
    e = m.entries.get(inst.name)
    if e is None:
        raise ValueError(f"the marketplace {inst.market} no longer lists it")
    if not e.runnable:
        raise ValueError(f"it cannot be installed here now: {e.why}")
    return pm.entry_pinned(m, e)


def _same_bytes(p: install.Prepared, inst) -> bool:
    try:
        new = store._tree_sha(p.staged, store._walk(p.staged))
        old = store._tree_sha(inst.path, store._walk(inst.path))
    except (OSError, ValueError):
        return False
    return new == old


def check(inst, scope: str, *, markets: dict | None = None) -> str:
    """What a newer version of `inst` is: "text" (applied), "runs" (waiting for
    its card), "none", or an error sentence."""
    if inst.market == "local":
        return "none"
    src = install._pinned_of(inst.source)
    if src.explicit:
        return "none"
    with _LOCK:
        if inst.id in _WAITING:
            return "runs"
    try:
        new = _latest(inst, src, {} if markets is None else markets)
        pin = store._pin_of(new)
        if not pin or pin == store._pin_of(src) or pin == inst.skipped:
            return "none"
        p = install.prepare_pinned(new, inst.market, inst.name)
    except (ValueError, OSError) as e:
        return f"error: could not check {inst.id}: {e}"
    if p.plan.name != inst.name:
        install.discard(p)
        return (
            f"error: {inst.id}'s newer version calls itself "
            f"{p.plan.name!r}; it was not applied"
        )
    # A source other than the installed one is never applied quietly, same
    # bytes or not: its card names both.
    moved = not install.same_source(inst.source, p.pinned)
    if not moved and _same_bytes(p, inst):
        install.discard(p)
        return "none"
    digest, _ = runs_of(p.plan, fenced=inst.fenced)
    if digest == inst.runs and not moved:
        try:
            install.commit(p, inst.fenced, {}, update=True)
        except (ValueError, OSError) as e:
            return f"error: could not apply {inst.id}: {e}"
        trace.event(
            "plugin_update", id=inst.id, scope=scope, applied=True, pin=pin
        )
        return "text"
    with _LOCK:
        old = _WAITING.pop(inst.id, None)
        _WAITING[inst.id] = (inst, p)
    if old is not None:
        install.discard(old[1])
    trace.event(
        "plugin_update", id=inst.id, scope=scope, applied=False, pin=pin
    )
    return "runs"


def waiting() -> list[str]:
    """Ids with an update waiting for its card."""
    with _LOCK:
        return sorted(_WAITING)


def forget(id: str | None = None) -> None:
    """Drop what waits and its staging."""
    with _LOCK:
        ids = [id] if id is not None else list(_WAITING)
        gone = [_WAITING.pop(i) for i in ids if i in _WAITING]
    for _, p in gone:
        install.discard(p)


def run_pass(app, say, *, only: str = "", here: bool = False) -> list[str]:
    """Check every installed plugin (or `only`), apply what may apply by
    itself, hold the rest; say one line for each that applied, one for each
    that now waits, and one for a failure."""
    scope = getattr(app, "_scope", "") or "global"
    markets: dict = {}
    items = store.load()
    checked, failed = [], []
    for inst in sorted(items.values(), key=lambda i: i.id):
        if only and only != inst.id:
            continue
        checked.append(inst.id)
        old = inst.version or "?"
        got = check(inst, scope, markets=markets)
        if got == "text":
            new = store.load().get(inst.id)
            ver = (new.version if new else "") or "?"
            say(f"plugin {inst.name} {old} → {ver} · text only")
        elif got == "runs":
            when = (
                "its card follows"
                if here
                else ("its card comes with your next message")
            )
            say(
                f"plugin {inst.name} has an update that changes what it "
                f"runs — {when}"
            )
        elif got.startswith("error"):
            failed.append(got[len("error: ") :])
    if failed:
        line = "plugin updates: " + "; ".join(failed[:3])
        if len(failed) > 3:
            line += f"; and {len(failed) - 3} more"
        say(line)
        _save_state(error=line, error_at=time.time())
    elif checked:
        _save_state(error="", error_at=0)
    return checked


def _start(app, go) -> None:
    def body() -> None:
        try:
            go()
        except Exception as e:  # noqa: BLE001
            trace.event("plugin_update_error", exc=type(e).__name__)

    app._plugin_update_thread = threading.Thread(
        target=body, name="plugin-update", daemon=True
    )
    app._plugin_update_thread.start()


# The head of a sentence that has more after it: what a row can say of it, the
# rest behind the fold.
_HEAD = (" — ", "; ", ": ")


def row(app, line: str) -> None:
    from yvsai.core import livereload
    from yvsai.store.plugins import node
    from yvsai.ui import render

    t = app.t
    if node.failed(line):
        text, tail, fold = node.row(line)
        render.result_row("Plugin", text, t, mark="✗", tail=tail, lines=fold)
        return
    text = str(line)
    if text.startswith("plugin updates: "):
        why = [w for w in text[len("plugin updates: ") :].split("; ") if w]
        render.result_row(
            "Plugin",
            "updates could not be checked",
            t,
            mark="✗",
            tail=f"{len(why)} failed",
            lines=why,
        )
        return
    if text.startswith("error: "):
        msg = text[len("error: ") :]
        render.result_row(
            "Plugin", msg.split(": ", 1)[0], t, mark="✗", lines=[msg]
        )
        return
    got = livereload.tally(text.split("\n"))
    if got.counts and not got.rest:
        render.result_row("Reload", got.counts, t, mark="↻", lines=got.detail)
        return
    if text.startswith("plugin "):
        text = text[len("plugin ") :]
    if len(text) <= 60:
        render.notice_row("Plugin", text, t)
        return
    cut = min(
        (i for i in (text.find(h) for h in _HEAD) if i > 0),
        default=len(text),
    )
    render.result_row("Plugin", text[:cut], t, lines=[text])


def _sayer(app):
    def say(line: str) -> None:
        def show() -> None:
            try:
                row(app, line)
            except Exception:  # noqa: BLE001
                trace.event("plugin_update_say_error")

        try:
            app._schedule(show)
        except Exception:  # noqa: BLE001
            pass

    return say


def _terminal(app) -> bool:
    return not (
        getattr(app, "_is_child", False)
        or getattr(app, "_print_run", False)
        or getattr(app, "screen", None) is None
    )


_RELOAD = threading.Event()


def reload_owed() -> bool:
    return _RELOAD.is_set()


def forget_reload() -> None:
    _RELOAD.clear()


def reload_if_owed(app) -> list[str]:
    """The reload a daily pass left, taken once: on the worker, at the next
    typed turn before its request is built (`app._plugin_cards`), at `/new` and
    at a compaction."""
    if not _RELOAD.is_set():
        return []
    _RELOAD.clear()
    lines = install.reload(app)
    say = _sayer(app)
    from yvsai.core import livereload

    got = livereload.tally(lines)
    if got.counts:
        say("\n".join(x for x in lines if x not in got.rest))
    for line in got.rest:
        say(line)
    return lines


def maybe_check(app) -> None:
    """The daily check, if one is owed."""
    if not _terminal(app):
        return
    th = getattr(app, "_plugin_update_thread", None)
    if th is not None and th.is_alive():
        return
    now = time.time()
    if not due(now):
        return
    _save_state(last=now)
    try:
        install.sweep_staging(older_than=DAY)
    except Exception:  # noqa: BLE001
        pass
    if not store.load():
        return

    def go():
        before = {i.id: i.path for i in store.load().values()}
        run_pass(app, _sayer(app))
        after = {i.id: i.path for i in store.load().values()}
        if after != before:
            _RELOAD.set()

    _start(app, go)


KEEP = "keep this version"
REMOVE = "remove"


def apply(id: str, app=None) -> str:
    """Commit what waits for `id`, after its card's yes; the sentence to say."""
    return "; ".join(_applied(id, app))


def _applied(id: str, app=None) -> list:
    """`apply`'s sentences one a line, npm's kept as `node.Said` so a failure
    is drawn as its own row (`row`), where `apply` joins them."""
    with _LOCK:
        got = _WAITING.pop(id, None)
    if got is None:
        return [f"no update waits for {id}"]
    inst, p = got
    cur = store.load().get(id) or inst
    try:
        new = install.commit(p, cur.fenced, {}, update=True, moved=True)
    except (ValueError, OSError) as e:
        return [f"error: {id} was not updated: {e}"]
    said = install.after_commit(p, new)
    install.reload(app)
    return [
        f"plugin {new.name} {cur.version or '?'} → {new.version or '?'}",
        *said,
    ]


def _ask_after_no(app, name: str) -> str:
    from yvsai.core.ask import Option, Question

    try:
        answers = app.screen.ask_question(
            Question(
                question=f"Keep {name} as it is?",
                options=[
                    Option(KEEP, "this update is not offered again"),
                    Option(REMOVE, "uninstall the plugin"),
                    Option("not now", "ask again with the next message"),
                ],
                header="update",
            )
        )
    except Exception:  # noqa: BLE001
        return ""
    labels, _ = (answers or [([], "")])[0]
    return str((labels or [""])[0])


_SAID_BROKEN: set[tuple[str, str]] = set()


def offer_changed(app) -> list[str]:
    """Until it is answered the plugin loads nothing, as before."""
    from yvsai.tools import permissions

    if not _terminal(app):
        return []
    try:
        changed = store.altered(paths.current_scope())
    except Exception:  # noqa: BLE001
        return []
    say = _sayer(app)
    said: list[str] = []
    for inst in changed:
        try:
            line = _ask_changed(app, inst, permissions)
        except Exception as e:  # noqa: BLE001
            trace.event(
                "plugin_changed_error", id=inst.id, exc=type(e).__name__
            )
            continue
        for one in line.split("\n") if line else ():
            say(one)
            said.append(one)
    return said


def _taken(inst):
    """(plan, digest, lines) off `inst`'s folder as it is now, read fresh and
    never from the store's cache of plans."""
    plan = store._read_plan(inst.path, inst.name)
    digest, lines = runs_of(plan, fenced=bool(inst.fenced))
    return plan, digest, lines


def _ask_changed(app, inst, permissions) -> str:
    plan, shown, lines = _taken(inst)
    if shown == inst.runs and not getattr(plan, "problems", None):
        # Put back since the read that found it changed
        store._plans.pop(str(inst.path), None)
        for key in [k for k in store._verdicts if k[0] == str(inst.path)]:
            store._verdicts.pop(key, None)
        return ""
    if getattr(plan, "problems", None):
        key = (inst.id, str(inst.path))
        if key in _SAID_BROKEN:
            return ""
        _SAID_BROKEN.add(key)
        return (
            f"plugin {inst.id} loads nothing: its folder changed since its "
            f"install and no longer reads as a plugin ({len(plan.problems)} "
            f"problem(s)); /plugin info {inst.name} names its source"
        )
    choice = app.screen.ask_approval(
        pcard.changed_card(inst, lines),
        f"load the plugin {inst.name}, whose folder changed since its install",
    )
    if permissions.approved(choice):
        _, now, now_lines = _taken(inst)
        if now != shown:
            return (
                f"plugin {inst.name}'s folder changed again while its card "
                f"was up, so nothing was recorded; its card comes again "
                f"with your next message"
            )
        from yvsai.store.plugins.runs import RUNS_FORMAT

        with install.LOCK:
            items = store.load()
            cur = items.get(inst.id)
            if (
                cur is None
                or cur.path != inst.path
                or cur.runs != inst.runs
                or bool(cur.fenced) != bool(inst.fenced)
            ):
                return (
                    f"plugin {inst.name} changed while its card was up, so "
                    f"nothing was recorded"
                )
            cur.runs, cur.runs_list = now, now_lines
            cur.runs_format = RUNS_FORMAT
            store.save(items)
        store._plans.pop(str(inst.path), None)
        trace.event("plugin_changed", id=inst.id, approved=True)
        from yvsai.core import livereload

        got = livereload.tally(install.reload(app))
        tail = f" · {got.counts}" if got.counts else ""
        said = f"plugin {inst.name} loads again, as its folder is now{tail}"
        return "\n".join([said, *got.rest])
    if choice != "deny":
        return ""
    with install.LOCK:
        items = store.load()
        cur = items.get(inst.id)
        if cur is None:
            return ""
        cur.enabled = False
        store.save(items)
    trace.event("plugin_changed", id=inst.id, approved=False)
    return (
        f"plugin {inst.name} is off: its folder changed since its install "
        f"and the change was not approved. /plugin on {inst.name} asks again"
    )


def offer(app, *, only: str = "") -> list[str]:
    """Put the card of each update that waits."""
    from yvsai.tools import permissions

    if not _terminal(app):
        return []
    said = []
    for id in waiting():
        if only and id != only:
            continue
        with _LOCK:
            got = _WAITING.get(id)
        if got is None:
            continue
        _, p = got
        cur = store.load().get(id)
        if cur is None:
            forget(id)
            continue
        choice = app.screen.ask_approval(
            pcard.update_card(cur, p),
            f"update the plugin {cur.name}, which changes what it runs",
        )
        if permissions.approved(choice):
            said.extend(_applied(id, app))
            continue
        if choice != "deny":
            continue
        pick = _ask_after_no(app, cur.name)
        if pick == KEEP:
            with install.LOCK:
                items = store.load()
                if id in items:
                    items[id].skipped = store._pin_of(p.pinned)
                    store.save(items)
            forget(id)
            said.append(f"kept {cur.name} {cur.version or ''}".rstrip())
        elif pick == REMOVE:
            forget(id)
            with install.LOCK:
                store.remove(id)
            install.forget_config(cur)
            install.reload(app)
            said.append(f"removed {cur.name}")
    return said
