"""The readouts: the status bar, the composer's closing rule, the boot line."""

from __future__ import annotations

from yvsai import paths
from yvsai.backend import providers as prov
from yvsai.core import metrics
from yvsai.core import parent
from yvsai.core import reasoning
from yvsai.core import roster
from yvsai.core.harness import ctx_label, status_fields
from yvsai.core.params import SAMPLING, SERVER, groups
from yvsai.tools import permissions
from yvsai.tools.registry import registry
from yvsai.ui import render


def slate_label(app) -> str:
    """The composer's closing rule, minus the mode: model, then effort."""
    bits = []
    # The hosted model first, as `model_name` asks
    if app.remote:
        bits.append(str(getattr(app.remote, "model", "") or "hosted"))
    elif app.model:
        bits.append(app.model.name.replace("-UD-", " ").rsplit("/", 1)[-1])
    eff = reasoning.effective(app.settings, getattr(app, "remote", None))
    if eff not in ("", "none"):
        bits[-1:] = [f"{bits[-1]} ({eff})"] if bits else [str(eff)]
    return " · ".join(b for b in bits if b)


def slate_mode(app) -> tuple[str, str]:
    """(display, style class) for the permission mode on the closing rule."""
    mode = str(permissions.approvals.session_mode)
    style = "class:mode.yolo" if mode == "yolo" else "class:mode.manual"
    shown = mode.capitalize()
    st = getattr(app, "settings", None) or {}
    if mode == "yolo" and str(st.get("sandbox", "off") or "off") == "off":
        shown += " · unfenced"
    return shown, style


_BRANCH: list = [0.0, "", ""]  # [read at, cwd, branch]


def _branch() -> str:
    import os
    import time
    from pathlib import Path

    now, here = time.monotonic(), os.getcwd()
    if here == _BRANCH[1] and now - _BRANCH[0] < 5:
        return _BRANCH[2]
    from yvsai.core.world import head

    got = ""
    d = Path(here)
    for root in (d, *d.parents):
        if (root / ".git").exists():
            got = head(root)
            break
        if root == Path.home():
            break
    _BRANCH[:] = [now, here, got]
    return got


def slate_cost(app) -> str:
    """What this session has cost, for the rule."""
    # And every subagent's and workflow agent's, each its own process with
    # its own totals.
    try:
        from yvsai.core import agents

        tree = agents.tree_spend()
    except Exception:  # noqa: BLE001
        tree = None
    spent, worth = app._spent, app._worth
    spent_est, worth_est = app._spent_estimated, app._worth_estimated
    if tree is not None:
        spent += tree.paid
        worth += tree.worth
        spent_est = spent_est or (tree.paid_estimated and tree.paid > 0)
        worth_est = worth_est or (tree.worth_estimated and tree.worth > 0)
    paid = prov.fmt_spend(spent, spent_est)
    free = prov.fmt_spend(worth, worth_est)
    both = [b for b in (paid, f"({free})" if free else "") if b]
    return " · ".join(both)


def status_bits(app) -> list[str]:
    """The boot readout: what the status line has no room for."""
    bits = []
    if app.model:
        bits.append(app.model.name.replace("-UD-", " "))
    bits.append(f"temp {app.settings['temperature']}")
    if (v := metrics.vram_mib()) is not None:
        bits.append(f"{v}MiB")
    st = getattr(app, "_last_stats", None)
    if st is not None and st.prompt_tokens:
        bits.append(f"cache {100 * st.cached_tokens // st.prompt_tokens}%")
    if registry.tools_enabled:
        bits.append(f"tools {len(registry.tools)}")
    return bits


def print_status(app) -> None:
    bits = status_bits(app)
    room = max(20, render.width() - 1)
    while len(bits) > 1 and len("  ·  ".join(bits)) > room:
        bits.pop()
    render.console().print(
        f"[{app.t.muted}]{render.esc('  ·  '.join(bits))}[/]",
        no_wrap=True,
        overflow="ignore",
        crop=True,
    )


# A value that is not the default.
CHANGED = "*"


def param_lines(app) -> list[str]:
    """Every parameter and its value, one per row."""
    room = max(24, render.width() - 40)
    out: list[str] = []
    for kind, title in (
        (SAMPLING, "sampling · live"),
        (SERVER, "server · needs /restart"),
    ):
        if out:
            out.append("")
        out.append(f"  {title}")
        ps = [p for g in groups(kind).values() for p in g]
        pad = max((len(p.name) for p in ps), default=0) + 2
        for p in ps:
            v = app.settings.get(p.name, p.default)
            shown = "on" if v is True else "off" if v is False else str(v)
            if len(shown) > room:
                shown = render.elide(shown, room)
            mark = CHANGED if v != p.default else " "
            out.append(f"   {mark} {p.name:<{pad}}{shown}")
    out += ["", f"   {CHANGED} differs from the default"]
    return out


def model_name(app) -> str:
    """The model in force, as the status line names it: a subscription's by
    plan and vendor (`providers.model_label`), never the proxy's."""
    if app.remote:
        from yvsai.backend import providers as prov

        return prov.model_label(app.remote, app.remote.model or "?")
    if app.model:
        return app.model.name.split("-UD-")[0]
    return "no model"


def _column_shown(app) -> bool:
    """Whether the side column is drawn, full or strip."""
    try:
        sc = app.screen
        return sc.side.state(sc.width()) != "hidden"
    except Exception:  # noqa: BLE001
        return False


def toolbar(app):
    """One dim line."""
    from yvsai.tools import jobs as jobs_mod

    model = model_name(app)
    try:
        running = [(j.command, j.elapsed()) for j in jobs_mod.running()]
    except Exception:  # noqa: BLE001
        running = []
    return status_fields(
        model="",
        ctx_label=ctx_label(
            app.remote, app.effective_ctx(), app.settings["ctx"]
        ),
        ctx_pct=app.ctx_pct(),
        temp_c=metrics.cpu_temp(),
        jobs=running,
        yolo=False,  # on the slate's rule; see status_fields
        rag=registry.rag_enabled,
        tools_on=registry.tools_enabled,
        loop=bool(getattr(getattr(app, "loop", None), "active", False)),
        telegram=_phone_on(app),
        agents_running=parent.agents_running(app),
        workflows=_workflows_running(),
        **_plan_limits(app),
        column=_column_shown(app),
        # Work beside the conversation, named while it runs.
        background=str(
            getattr(app, "_background_label", "")
            or getattr(app, "_dream_elsewhere", "")
            or ""
        ),
        todos_open=app.todo.open_count(),
        scope=(
            f"{paths.scope_label()} ({_branch()})"
            if paths.scope_label() and _branch()
            else paths.scope_label()
        ),
        # Only when somebody else is here.
        name=_roster_name(app),
        # The state fields drop in their own order when they will not
        # fit
        budget=max(20, status_width(app) - 2),
    )


def _plan_limits(app) -> dict:
    """`limits` and `limits_used` for the bar: the plan's windows where the
    built-in subscription serves the model in use, from memory."""
    try:
        from yvsai.core import planlimits

        provider = planlimits.in_use(getattr(app, "remote", None))
        if not provider:
            return {}
        text, used = planlimits.STORE.status(provider)
        return {"limits": text, "limits_used": used} if text else {}
    except Exception:  # noqa: BLE001
        return {}


def _workflows_running() -> int:
    """Live workflow runs, a count of memory (`workflow_runs.running`)."""
    try:
        from yvsai.core import workflow_runs

        return int(workflow_runs.running())
    except Exception:  # noqa: BLE001
        return 0


def _phone_on(app) -> bool:
    """This terminal is attached to the phone daemon and the connection is up."""
    try:
        from yvsai.core.telegram import glue

        return glue.attached(app)
    except Exception:  # noqa: BLE001
        return False


def _roster_name(app) -> str:
    """This session's roster name, or "" when it is alone."""
    try:
        if not getattr(app, "_peers_here", False):
            return ""
        row = roster.mine()
        return row.name if row is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def status_width(app) -> int:
    """The terminal, or a sane default when there is no screen."""
    try:
        return int(app.screen.width())
    except Exception:  # noqa: BLE001
        return 80
