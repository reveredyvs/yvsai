"""A repository may carry `.claude/settings.json` naming `enabledPlugins`
(`"name@market": true`) and `extraKnownMarketplaces` (where a market comes
from). `suggested(cwd)` reads them and returns what is not installed yet:
`name@market` for a plugin, `marketplace:<name>` for a marketplace named with
nothing of it suggested.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from yvsai import paths
from yvsai.store import config_io
from yvsai.store.plugins import install, store

NEVER = "never for this project"
NOT_NOW = "not now"
MOST = 12

_PLAIN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,63}")
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_URL = re.compile(r"https://[A-Za-z0-9.-]+(?::\d+)?/[A-Za-z0-9._~/-]+")
_READ_MAX = 256 * 1024


def _json(f: Path) -> dict:
    try:
        if not f.is_file() or f.is_symlink() or f.stat().st_size > _READ_MAX:
            return {}
        data = json.loads(f.read_text(errors="replace"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _plain(name) -> bool:
    return isinstance(name, str) and bool(_PLAIN.fullmatch(name))


def _source_of(spec, cwd: Path) -> str:
    """The `/plugin marketplace add` argument for an `extraKnownMarketplaces`
    entry, or "" for one this does not take."""
    src = spec.get("source") if isinstance(spec, dict) else None
    if not isinstance(src, dict):
        return ""
    kind = src.get("source")
    if kind == "github" and _REPO.fullmatch(str(src.get("repo") or "")):
        return str(src["repo"])
    if kind == "git" and _URL.fullmatch(str(src.get("url") or "")):
        return str(src["url"])
    if kind == "directory":
        raw = str(src.get("path") or "")
        try:
            where = (cwd / raw).resolve()
            where.relative_to(cwd.resolve())
        except (OSError, ValueError):
            return ""
        return str(where) if where.is_dir() else ""
    return ""


def _own_entry(e: dict, cwd: Path) -> tuple[str, str]:
    """(the `/plugin install` argument, the id it installs as) for an entry of
    the repository's own list, or ("", "")."""
    name, src = e.get("name"), e.get("source")
    if isinstance(src, str) and src.startswith("./"):
        try:
            where = (cwd / src).resolve()
            where.relative_to(cwd.resolve())
        except (OSError, ValueError):
            return "", ""
        return (str(where), f"local/{name}") if where.is_dir() else ("", "")
    if isinstance(src, dict):
        kind = src.get("source")
        if kind == "github" and _REPO.fullmatch(str(src.get("repo") or "")):
            return str(src["repo"]), f"github/{name}"
        if kind in ("git", "url") and _URL.fullmatch(
            str(src.get("url") or "")
        ):
            return str(src["url"]), f"git/{name}"
    return "", ""


def _read(cwd: Path):
    """(suggestions in order, market -> where to add it from, suggestion ->
    what named it, suggestion -> (install argument, id) for the repository's
    own entries)."""
    cwd = Path(cwd)
    out: list[str] = []
    sources: dict[str, str] = {}
    why: dict[str, str] = {}
    direct: dict[str, tuple[str, str]] = {}
    theirs = _json(cwd / ".claude" / "settings.json")
    extra = theirs.get("extraKnownMarketplaces")
    if isinstance(extra, dict):
        for name, spec in extra.items():
            if _plain(name) and (src := _source_of(spec, cwd)):
                sources[name] = src
    enabled = theirs.get("enabledPlugins")
    named_markets = set()
    if isinstance(enabled, dict):
        for key, on in enabled.items():
            if on is not True or not isinstance(key, str):
                continue
            name, at, market = key.partition("@")
            if not at or not _plain(name) or not _plain(market):
                continue
            out.append(f"{name}@{market}")
            why[out[-1]] = "named in this repository's .claude/settings.json"
            named_markets.add(market)
    known = set(install.markets())
    for s in out:
        market = s.partition("@")[2]
        if market not in known and market in sources:
            why[s] += (
                f" · adds the marketplace {market} from {sources[market]}"
            )
    own = _json(cwd / ".agents" / "plugins" / "marketplace.json")
    own_name = own.get("name")
    if _plain(own_name) and isinstance(own.get("plugins"), list):
        for e in own["plugins"]:
            name = e.get("name") if isinstance(e, dict) else None
            if not _plain(name):
                continue
            arg, id = _own_entry(e, cwd)
            if not arg:
                continue
            key = f"{name}@{own_name}"
            out.append(key)
            direct[key] = (arg, id)
            why[key] = (
                f"listed in this repository's .agents/plugins/"
                f"marketplace.json · from {arg}"
            )
    for name, src in sources.items():
        if name not in named_markets and name not in known:
            out.append(f"marketplace:{name}")
            why[out[-1]] = f"add the marketplace {name} from {src}"
    return out, sources, why, direct


def _installed() -> set[str]:
    try:
        return set(store.load())
    except Exception:  # noqa: BLE001
        return set()


def suggested(cwd: Path) -> list[str]:
    """What the repository at `cwd` suggests that is not installed, all of it:
    `offer` puts `MOST` on a card, counted after what was offered before is
    left out, so the rest come the next time."""
    out, _, _, direct = _read(Path(cwd))
    have = _installed()
    seen, kept = set(), []
    for s in out:
        if s in seen:
            continue
        seen.add(s)
        name, at, market = s.partition("@")
        id = direct[s][1] if s in direct else f"{market}/{name}"
        if at and id in have:
            continue
        kept.append(s)
    return kept


def _file() -> Path:
    return paths.plugins_dir() / "suggest.json"


def _scopes() -> dict:
    try:
        data = config_io.load(_file())
    except Exception:  # noqa: BLE001
        return {}
    scopes = data.get("scopes") if isinstance(data, dict) else None
    return scopes if isinstance(scopes, dict) else {}


def _remember(scope: str, offered: list[str], never: bool) -> None:
    with install.LOCK:
        scopes = _scopes()
        rec = scopes.get(scope) if isinstance(scopes.get(scope), dict) else {}
        had = [str(x) for x in rec.get("offered") or [] if isinstance(x, str)]
        rec = {
            "offered": sorted(set(had) | set(offered)),
            "never": bool(rec.get("never")) or never,
        }
        scopes[scope] = rec
        try:
            store._mkdirs(_file().parent)
            config_io.save(_file(), {"version": 1, "scopes": scopes})
        except OSError:
            pass


def _terminal(app) -> bool:
    return not (
        getattr(app, "_is_child", False)
        or getattr(app, "_print_run", False)
        or getattr(app, "screen", None) is None
    )


def _lines(pick: str, sources: dict[str, str], added: set[str], direct):
    if pick in direct:
        return [f"/plugin install {direct[pick][0]}"]
    known = set(install.markets())
    if pick.startswith("marketplace:"):
        name = pick.split(":", 1)[1]
        if name in known or name in added or name not in sources:
            return []
        added.add(name)
        return [f"/plugin marketplace add {sources[name]}"]
    _, _, market = pick.partition("@")
    out = []
    if market not in known and market not in added and market in sources:
        added.add(market)
        out.append(f"/plugin marketplace add {sources[market]}")
    return out + [f"/plugin install {pick}"]


def offer(app, cwd: Path | None = None) -> None:
    """The suggestion card, once per project and process; see the module
    docstring."""
    from yvsai.core.ask import Option, Question

    if not _terminal(app):
        return
    try:
        from yvsai.core import trust

        if trust.withheld(Path(cwd) if cwd is not None else None):
            return
    except Exception:  # noqa: BLE001
        pass
    scope = getattr(app, "_scope", "") or "global"
    asked = getattr(app, "_plugin_suggested", None)
    if not isinstance(asked, set):
        asked = set()
        try:
            app._plugin_suggested = asked
        except Exception:  # noqa: BLE001
            pass
    if scope in asked:
        return
    asked.add(scope)
    rec = _scopes().get(scope)
    rec = rec if isinstance(rec, dict) else {}
    if rec.get("never"):
        return
    cwd = Path(cwd) if cwd is not None else Path(os.getcwd())
    _, sources, why, direct = _read(cwd)
    had = set(rec.get("offered") or [])
    fresh = [s for s in suggested(cwd) if s not in had][:MOST]
    if not fresh:
        return
    try:
        answers = app.screen.ask_question(
            Question(
                question=(
                    "This repository suggests plugins. Pick any to install; "
                    "each shows its own card first."
                ),
                options=[Option(s, why.get(s, "")) for s in fresh]
                + [
                    Option(NOT_NOW, "ask about anything new another time"),
                    Option(NEVER, "do not suggest plugins in this project"),
                ],
                header="plugins",
                kind="many",
            )
        )
    except Exception:  # noqa: BLE001
        return
    labels, _ = (answers or [([], "")])[0]
    picks = [str(x) for x in labels or []]
    _remember(scope, fresh, never=NEVER in picks)
    if NEVER in picks:
        return
    added: set[str] = set()
    for pick in [s for s in fresh if s in picks]:
        for line in _lines(pick, sources, added, direct):
            app.cmd(line)
