"""The opening screen: the sigil, the wordmark and the boot readout."""

from __future__ import annotations

import contextlib
import io as _io
from pathlib import Path

from yvsai.backend import providers as prov
from yvsai.core import metrics
from yvsai.mcp.manager import manager as mcp_manager
from yvsai.store import skills
from yvsai.tools.registry import registry
from yvsai.ui import render


def describe_gpu(app, cuda_ok_: bool) -> str:
    """The gpu line, computed once. nvidia-smi is a subprocess with a ten
    second timeout, and the banner is painted again on every /new."""
    t = app.t
    gpu = "—"
    try:
        import subprocess as _sp

        g = _sp.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total",
                "--format=csv,noheader",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
        if g:
            nm, mem = [x.strip() for x in g.split(",")[:2]]
            gpu = f"{nm.replace('NVIDIA GeForce ', '')} · {mem}"
    except Exception:  # noqa: BLE001
        pass
    return gpu + (
        f" · [{t.ok}]CUDA ✓[/]" if cuda_ok_ else f" · [{t.error}]CUDA ✗[/]"
    )


def fence_line(app) -> str:
    """The sandbox, in one line."""
    st = getattr(app, "settings", {}) or {}
    mode = str(st.get("sandbox", "off") or "off")
    if mode == "off":
        # `workspace`, a value the setting takes.
        return "off — /set sandbox workspace fences the model to the workspace"
    bits = [mode]
    if st.get("sandbox_read"):
        bits.append(f"reads {st['sandbox_read']}")
    if st.get("sandbox_write"):
        bits.append(f"writes {st['sandbox_write']}")
    try:
        from yvsai.core import sandbox

        if not sandbox.available():
            bits.append("Landlock unavailable here")
        if note := sandbox.degrade_banner():
            bits.append(note.strip())
    except Exception:  # noqa: BLE001
        pass
    return " · ".join(bits)


def peers_line() -> str:
    """Who else is in this directory, by roster name."""
    import os

    from yvsai.core import roster

    try:
        rows = roster.live(os.getcwd())
    except Exception:  # noqa: BLE001
        rows = []
    others = [r for r in rows if not roster.is_mine(r)]
    if not others:
        return "alone in this directory"
    names = ", ".join(r.name for r in others[:4])
    more = f" +{len(others) - 4}" if len(others) > 4 else ""
    return f"{names}{more} — /peers for what they are doing"


def _mode(app, record: bool) -> str:
    """A repaint draws the one already on screen."""
    if not record:
        return getattr(app, "_banner_mode", "") or "auto"
    mode = str((getattr(app, "settings", {}) or {}).get("banner", "auto"))
    return mode if mode in ("auto", "full", "compact", "rule") else "auto"


def _fresh(app, record: bool) -> bool:
    """The first start of this version, at a terminal's boot: the one time what
    is new is said."""
    return bool(
        record
        and getattr(app, "_booting", False)
        and getattr(app, "screen", None) is not None
        and _first_of_version()
    )


def _first_of_version() -> bool:
    """True once per version: the first start that draws the banner since the
    version changed records it, so the next start is compact."""
    from yvsai import __version__, paths

    p = paths.banner_seen_file()
    try:
        if p.read_text().strip() == __version__:
            return False
    except OSError:
        pass
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(__version__)
    except OSError:
        pass
    return True


def _repo_root(here: Path) -> Path | None:
    """The folder holding `.git`, walking up."""
    for d in (here, *here.parents):
        if (d / ".git").exists():
            return d
        if d == Path.home():
            break
    return None


def _clean(text: str) -> str:
    """Text from outside the program (a model id, a title, a name) as it may go
    into markup: controls flattened, brackets escaped."""
    from yvsai.ui import fog

    return render.esc(fog._flat(str(text or "")))


def _facts(app, fresh: bool = False) -> dict:
    """Everything the opening screen says, read once at paint time."""
    from yvsai import __version__
    from yvsai.core import reasoning
    from yvsai.core.world import head as git_head
    from yvsai.tools import permissions

    f: dict = {"version": __version__}
    # The model, its effort and the way it is reached.
    remote = getattr(app, "remote", None)
    # The hosted model first: a switch to one keeps the local model the
    # session last loaded, and `status.model_name` asks in this order.
    if remote is None and getattr(app, "model", None):
        f["model"] = app.model.name.split("-UD-")[0].rsplit("/", 1)[-1]
        f["via"] = "local"
    elif remote is not None:
        f["model"] = str(getattr(remote, "model", "") or "hosted")
        try:
            label = prov.model_label(remote, f["model"])
        except Exception:  # noqa: BLE001
            label = ""
        f["via"] = (
            label.rsplit(" · ", 1)[0]
            if " · " in label
            else str(getattr(remote, "name", "") or "")
        )
    else:
        f["model"], f["via"] = "no model", ""
    try:
        eff = reasoning.effective(app.settings, remote)
    except Exception:  # noqa: BLE001
        eff = ""
    f["effort"] = "" if eff in ("", "none") else str(eff)
    # Where: the folder as a user writes it, and the branch.
    here = Path.cwd()
    try:
        rel = here.relative_to(Path.home())
        f["place"] = "~" if str(rel) == "." else f"~/{rel}"
    except ValueError:
        f["place"] = str(here)
    root = _repo_root(here)
    f["branch"] = git_head(root) if root else ""
    # The GPU, only where the model runs on this machine.
    f["gpu"] = ""
    if getattr(app, "model", None):
        used = metrics.vram_mib()
        gpu = getattr(app, "_gpu_line", "")
        f["gpu"] = " · ".join(
            b for b in (gpu, f"{used} MiB in use" if used else "") if b
        )
    # What needs the user.
    warn: list[str] = []
    st = getattr(app, "settings", {}) or {}
    mode = str(getattr(permissions.approvals, "session_mode", "") or "")
    if mode == "yolo" and str(st.get("sandbox", "off") or "off") == "off":
        warn.append(
            # Sixty-six cells with its lead: whole at eighty
            # columns beside the side column's strip, fix included.
            "yolo, no fence: runs unasked, anywhere · /set sandbox workspace"
        )
    nmem = len(app.pages_mem.index.all()) if app.pages_mem is not None else 0
    svc = getattr(app, "embeddings", None)
    if (
        nmem
        and svc is not None
        and not getattr(svc, "active", False)
        and getattr(svc, "why_not", "") != "off by setting"
    ):
        warn.append(
            "memory is recalled by words only · /server install embedder"
        )
    f["warn"] = warn
    # What is loaded, on one line.
    f["kit"] = _kit(app, root, here, nmem)
    f["notes"] = _whats_new(__version__) if fresh else []
    f["recent"] = _recent()
    return f


def _kit(app, root, here, nmem: int) -> list[str]:
    """What is loaded, on one line: the project file, the tools, the skills,
    the servers, the memories and who else is here."""
    from yvsai.core import projectdoc

    try:
        found = projectdoc.found(root, here)
    except Exception:  # noqa: BLE001
        found = None
    doc = found.short() if found is not None else ""
    if doc:
        from yvsai.core import trust

        if trust.withheld():
            doc = f"{doc} not trusted"
    n_mcp = sum(
        1 for sv in mcp_manager.servers.values() if not sv.spec.disabled
    )
    kit = [
        doc,
        f"{len(registry.tools)} tools"
        if registry.tools_enabled
        else "tools off",
        f"{len(skills.index.names())} skills",
        f"{n_mcp} servers" if n_mcp else "",
        f"{nmem} memories" if nmem else "",
    ]
    peers = _peers()
    if peers:
        kit.append(f"with {peers} here")
    return [b for b in kit if b]


def _peers() -> str:
    """Other sessions in this directory by name, or ""."""
    import os

    from yvsai.core import roster

    try:
        rows = roster.live(os.getcwd())
    except Exception:  # noqa: BLE001
        return ""
    others = [r.name for r in rows if not roster.is_mine(r)]
    if not others:
        return ""
    more = f" +{len(others) - 2}" if len(others) > 2 else ""
    return ", ".join(_clean(n) for n in others[:2]) + more


def _whats_new(version: str) -> list[str]:
    """This version's notes, from the file each release ships."""
    import json
    from importlib import resources

    try:
        data = json.loads(
            resources.files("yvsai").joinpath("data/whatsnew.json").read_text()
        )
    except Exception:  # noqa: BLE001
        return []
    notes = data.get(version) if isinstance(data, dict) else None
    return [str(n) for n in notes[:3]] if isinstance(notes, list) else []


def _recent(limit: int = 3) -> list[tuple[str, str]]:
    """The last conversations in this project, title and age."""
    try:
        from yvsai.store import settings as _store

        rows = _store.sessions(limit)
    except Exception:  # noqa: BLE001
        return []
    return [
        (_clean(r["title"]), _store.when_label(r["updated"])) for r in rows
    ]


def _model_line(f: dict, t) -> str:
    bits = [f"[{t.text}]{_clean(f['model'])}[/]"]
    if f["effort"]:
        bits.append(_clean(f["effort"]))
    if f["via"]:
        bits.append(_clean(f["via"]))
    return f" [{t.muted}]·[/] ".join(bits)


def _place_line(f: dict, t) -> str:
    place = _clean(f["place"])
    if f["branch"]:
        return f"{place} [{t.muted}]·[/] {_clean(f['branch'])}"
    return place


def _wrap(parts: list[str], col: int) -> list[str]:
    """What is loaded, on as few rows of `col` cells as it takes, broken only
    between items: cropped, the tail was the part the box's edge took."""
    from rich.cells import cell_len

    rows: list[str] = []
    for part in parts:
        if rows and cell_len(rows[-1]) + 3 + cell_len(part) <= col:
            rows[-1] += f" · {part}"
        else:
            rows.append(part)
    return rows


def _rows(t, f: dict, col: int) -> list[str]:
    """Beside the mark: the model, how it is reached and the place, what is
    loaded, what is new on a version's first start, and the conversations to
    pick up."""
    out = [_model_line(dict(f, via=""), t)]
    if f["via"]:
        out.append(f"[{t.muted}]via {_clean(f['via'])}[/]")
    out.append(_place_line(f, t))
    if f["gpu"]:
        out.append(f"[{t.muted}]{_clean(f['gpu'])}[/]")
    if f["kit"]:
        out.append("")
        out += [f"[{t.muted}]{k}[/]" for k in _wrap(f["kit"], col)]
    if f["notes"]:
        out.append("")
        out.append(f"[{t.accent}]new in {f['version']}[/]")
        out += [f"[{t.muted}]·[/] {_clean(n)}" for n in f["notes"]]
    if f["recent"]:
        out.append("")
        out.append(f"[{t.accent}]recent here[/] [{t.muted}]· /resume[/]")
        out += [
            f"[{t.muted}]·[/] {title} [{t.muted}]{when}[/]"
            for title, when in f["recent"]
        ]
    return out


def _small_rows(t, f: dict) -> list[str]:
    """Three rows for the three-row mark: the model with how it is reached, the
    place, and what is loaded, cropped."""
    return [
        _model_line(f, t),
        _place_line(f, t),
        f"[{t.muted}]{' · '.join(f['kit'])}[/]",
    ]


def _below(t, f: dict) -> list[str]:
    """A warning per thing that needs the user, under the box."""
    return [f"[{t.warn}]⚠ {_clean(w)}[/]" for w in f["warn"]]


# Where each form starts, in cells of the transcript: the eye card needs its
# twenty-cell mark, the rails and about thirty cells of text
CARD_MIN = 58
SMALL_MIN = 38


def _draw(mode: str, t, f: dict) -> None:
    """One drawing at the width the window has now."""
    R = render
    w = R.width()
    title = f"yvsai {f['version']}"
    if mode == "full" or (mode == "auto" and w >= R._ART_W + 2):
        col = max(20, w - 4 - R._ROWS_GUTTER)
        R.banner(t, title=title, rows=[("", r) for r in _rows(t, f, col)])
    elif w >= CARD_MIN:
        col = min(60, w - 4 - len(R._EYE[0]) - 3)
        R.banner_card(t, title, R._EYE, _rows(t, f, col))
    elif w >= SMALL_MIN:
        R.banner_card(t, title, R._MARK, _small_rows(t, f))
    else:
        for ln in (
            f"[{t.accent}]yvsai[/] [{t.muted}]{f['version']}[/]",
            *_small_rows(t, f),
        ):
            R.console().print(f" {ln}", no_wrap=True, overflow="ellipsis")
    for ln in _below(t, f):
        R.console().print(f" {ln}", no_wrap=True, overflow="ellipsis")


def paint(app, record: bool = True) -> None:
    """The opening screen, from boot and from /new alike."""
    t, R = app.t, render
    mode = _mode(app, record)
    if mode == "rule":
        _paint_rule(app, record)
        return
    facts = _facts(app, _fresh(app, record))

    def draw() -> None:
        # The skin at the time it is drawn, so a resize after `/skin`
        # does not put the old one's mark back.
        _draw(mode, app.t, facts)

    tr = getattr(app, "transcript", None)
    start = len(tr.lines) if record and tr is not None else 0
    # A `Flow`: the box is drawn again at every width the window settles
    # at, in whichever of its three layouts fits there.
    R.flowing(draw)
    if record and tr is not None:
        # Trailing blanks are trimmed off the span.
        end = len(tr.lines)
        while end > start and not tr.lines[end - 1].strip():
            end -= 1
        app._banner_span = (start, end)
        app._banner_mode = mode
        # The drawing itself, so a repaint knows the box by identity: a
        # narrow layout's first row carries no cap for it to look for.
        flow = tr.sources.get(start)
        app._banner_flow = flow if isinstance(flow, R.Flow) else None
        # The facts the drawing reads, so the plugin check can take the
        # line of what is loaded again (`retake`).
        app._banner_facts = facts
        _hold(app, 0)
    release_held(app)


def _hold(app, cells: int) -> None:
    side = getattr(getattr(app, "screen", None), "side", None)
    if side is not None:
        try:
            side.hold_for(cells)
        except Exception:  # noqa: BLE001
            pass


def _paint_rule(app, record: bool) -> None:
    """`banner rule`: one row and what boot held under it, as under the box."""
    import time as _time

    t, R = app.t, render
    if record or not getattr(app, "_banner_clock", ""):
        app._banner_clock = _time.strftime("%H:%M")
    scope = str(getattr(app, "_scope", "") or "")
    extra = f"{scope} · {app._banner_clock}" if scope else app._banner_clock
    rule = R.Rule("banner", f"{t.icon} yvsai", extra)
    tr = getattr(app, "transcript", None)
    start = len(tr.lines) if record and tr is not None else 0
    R.banner_rule(t, rule, remember=record)
    app._banner_rule = rule
    if record and tr is not None:
        end = len(tr.lines)
        while end > start and not tr.lines[end - 1].strip():
            end -= 1
        app._banner_span = (start, end)
        app._banner_mode = "rule"
        # One remembered row follows any width: nothing to hold for.
        _hold(app, 0)
    release_held(app)


def release_held(app) -> None:
    """Boot is over: what it held for the box (`Session._boot_say`) is said
    here, under it, once."""
    lock = getattr(app, "_boot_lock", None) or contextlib.nullcontext()
    with lock:
        app._booting = False
        held = list(getattr(app, "_boot_held", None) or ())
        app._boot_held = []
    for say, text in held:
        say(text, app.t)


def retake(app) -> bool:
    """Take the line of what is loaded again and draw the box over itself,
    where the count moved."""
    facts = getattr(app, "_banner_facts", None)
    if facts is None or getattr(app, "_banner_flow", None) is None:
        return False
    try:
        here = Path.cwd()
        nmem = (
            len(app.pages_mem.index.all()) if app.pages_mem is not None else 0
        )
        kit = _kit(app, _repo_root(here), here, nmem)
        if kit == facts.get("kit"):
            return False
        facts["kit"] = kit
        return repaint(app)
    except Exception:  # noqa: BLE001
        return False


def model_moved(app) -> bool:
    """Take the model, how it is reached and its effort again, and draw the box
    over itself where one moved."""
    facts = getattr(app, "_banner_facts", None)
    if facts is None or getattr(app, "_banner_flow", None) is None:
        return False
    try:
        now = _facts(app)
        keys = ("model", "via", "effort", "gpu")
        if all(now.get(k) == facts.get(k) for k in keys):
            return False
        for k in keys:
            if k in now:
                facts[k] = now[k]
            else:
                facts.pop(k, None)
        return repaint(app)
    except Exception:  # noqa: BLE001
        return False


def repaint(app) -> bool:
    """Redraw the banner where it already is, in the new skin."""
    span = getattr(app, "_banner_span", None)
    if not span or app.transcript is None:
        return False
    start, end = span
    lines = app.transcript.lines
    if not (0 <= start < end <= len(lines)):
        return False
    # A box that follows the window is drawn again through its own drawing,
    # on this thread alone
    flow = getattr(app, "_banner_flow", None)
    if flow is not None and app.transcript.sources.get(start) is flow:
        with render.drawing_at(render.width()):
            rows = render.flow_rows(flow)
        app.transcript.put_flow(start, flow, rows)
        return True
    from yvsai.ui import caps

    if caps.CAPS[0] not in lines[start]:
        return False
    buf = _io.StringIO()
    prev = render._sink
    render.set_sink(buf)
    try:
        paint(app, record=False)
    finally:
        render.set_sink(prev)
    drawn = buf.getvalue().split("\n")
    while drawn and drawn[-1] == "":
        drawn.pop()
    if len(drawn) != end - start:
        return False
    for k, text in enumerate(drawn):
        app.transcript.replace_line(start + k, text)
    # The one-row banner is a remembered row: hand the re-bake the rule
    # drawn now, or the next resize would put the old skin's mark back.
    rule = getattr(app, "_banner_rule", None)
    if getattr(app, "_banner_mode", "") == "rule" and rule is not None:
        app.transcript.remember(start, rule)
    return True
