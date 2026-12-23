"""Installing a plugin, in two halves a card sits between."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from yvsai import paths
from yvsai.store import config_io
from yvsai.store.plugins import fetch as pf
from yvsai.store.plugins import manifest
from yvsai.store.plugins import market as pm
from yvsai.store.plugins import store
from yvsai.store.plugins.runs import runs_of

RESERVED = frozenset({"local", "github", "git", "npm"})
_MARKET_OF = {
    "folder": "local",
    "archive": "local",
    "github": "github",
    "git": "git",
    "npm": "npm",
}
_HEADER = """yvsai — the marketplaces this program reads plugin listings
from: where each came from, the pin it was read at and when."""
_CONFIG_HEADER = """yvsai — the plugins' own settings that are not secret.
Secret ones are in the keyring as plugin.<market>.<plugin>.<KEY>."""

# One load→change→save at a time in this process
LOCK = threading.RLock()


class Refused(ValueError):
    """A refusal written for both doors: `str()` is the whole sentence, which
    may quote the plugin for the user's screen, which escapes it."""

    def __init__(self, text: str, told: str, kind: str = "refused"):
        super().__init__(text)
        self.told = told
        self.kind = kind


class Failed(ValueError):
    """A source that could not be read or fetched: `str()` carries the error's
    own words for the user's screen, `kind` says which."""

    def __init__(self, text: str, kind: str):
        super().__init__(text)
        self.kind = kind


def kind_of(e: Exception) -> str:
    return str(getattr(e, "kind", "") or "source")


def told(e: Exception, spec: str) -> str:
    """Fails closed: a refusal nobody wrote for the model is not repeated to
    it."""
    if isinstance(e, Refused):
        return e.told
    if isinstance(e, (pf.Refusal, Failed)):
        from yvsai.core.doctor.extensions import INSTALL_FINAL, said

        if why := said(e.kind):
            more = (
                ""
                if e.kind in INSTALL_FINAL
                else f" The user sees the whole of it with /plugin install "
                f"{spec}."
            )
            return f"{spec} could not be installed: {why}.{more}"
    return (
        f"{spec} could not be prepared for install; what went wrong is not "
        f"repeated here, since it may quote the plugin's own text. The user "
        f"sees it with /plugin install {spec}."
    )


def _counted(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _kinds(plan) -> str:
    """What runs in `plan` by kind and count."""
    servers = sum(
        1
        for spec in plan.servers.values()
        if isinstance(spec, dict) and spec.get("command")
    )
    parts = [
        (len(plan.hooks), "hook"),
        (servers, "server"),
        (len(getattr(plan, "lsp", None) or {}), "language server"),
        (len(plan.bin), "program"),
        (len(plan.scripts), "script"),
    ]
    return ", ".join(_counted(n, what) for n, what in parts if n)


@dataclass
class Prepared:
    pinned: pf.Pinned
    market: str
    staged: Path  # the staging root holding the fetched files
    plan: manifest.Plan
    runs: tuple[str, list[str]]
    # The plugins its manifest depends on that are not installed yet, each
    # prepared as it is, and the ids of those that already are.
    deps: list = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    # Every path the fetch copied a link to make, (its path, the link's
    # target as written), for the card
    links: list[tuple[str, str]] = field(default_factory=list)


def _can_fence() -> bool:
    """Whether this machine can build the fence a plugin's programs run in."""
    try:
        from yvsai.store.plugins import fence

        return bool(fence.can_fence())
    except Exception:  # noqa: BLE001
        return False


def _reload(app) -> list[str]:
    """The loaders read the installed list again: skills, agent types, themes,
    MCP servers."""
    try:
        from yvsai.store.plugins import loaders
    except ImportError:
        return []
    return list(loaders.reload_all(app) or [])


def reload(app) -> list[str]:
    """`_reload`, never raising: a reload that fails costs the screen a line,
    never the command that installed."""
    try:
        return _reload(app)
    except Exception as e:  # noqa: BLE001
        return [f"the plugins could not be read again: {e}"]


def _staging_dir() -> Path:
    d = paths.plugins_dir() / "staging"
    store._mkdirs(d)
    return d


def _new_staging() -> Path:
    return Path(tempfile.mkdtemp(prefix="p-", dir=_staging_dir()))


def _rm(p: Path) -> None:
    if p.exists() and not p.is_symlink():
        store._rmtree(p)


def sweep_staging(older_than: float) -> list[Path]:
    """Delete staging folders untouched for `older_than` seconds: what a
    process that ended mid-card, or an update that waited across a restart,
    left behind."""
    import time as _time

    top = _staging_dir()
    gone = []
    try:
        entries = list(top.iterdir())
    except OSError:
        return gone
    now = _time.time()
    for d in entries:
        try:
            if d.is_symlink() or now - d.lstat().st_mtime < older_than:
                continue
        except OSError:
            continue
        _rm(d)
        gone.append(d)
    return gone


def discard(p: Prepared) -> None:
    """Delete what `prepare` fetched, its dependencies' too."""
    for d in list(getattr(p, "deps", None) or []):
        discard(d)
    staged = Path(p.staged)
    top = _staging_dir().resolve()
    # The staging folder `prepare` made, or a folder inside it.
    try:
        real = staged.resolve()
    except OSError:
        return
    while real.parent != top and real.parent != real:
        real = real.parent
    if real.parent == top:
        _rm(real)


def runs_anything(plan) -> list[str]:
    """One phrase per thing in `plan` that runs a program on this machine: each
    hook, each stdio server, each `bin/` program, each script under a skill."""
    out = [f"hook {h.event}" for h in plan.hooks]
    out += [f"monitor {m.name}" for m in getattr(plan, "monitors", ())]
    out += [
        f"server {k}"
        for k, spec in sorted(plan.servers.items())
        if isinstance(spec, dict) and spec.get("command")
    ]
    out += [f"language server {k}" for k in getattr(plan, "lsp", None) or {}]
    out += list(plan.bin)
    out += [f"script {s}" for s in plan.scripts]
    # A workflow is a script Node runs, so a plugin of workflows alone is
    # not "text only".
    out += [f"workflow {n}" for n, _ in getattr(plan, "workflows", ())]
    from yvsai.store.plugins import node

    # Its dependencies' install scripts are programs this machine runs, so
    # a plugin that declares any runs something.
    if node.wants(plan.root):
        out.append("npm install")
    return out


def flat_deps(p) -> list:
    out: list = []
    seen: set[str] = set()

    def walk(q):
        for d in q.deps:
            key = f"{d.market}/{d.plan.name}"
            if key in seen:
                continue
            walk(d)
            if key not in seen:
                seen.add(key)
                out.append(d)

    walk(p)
    return out


def runs_all(p) -> list[str]:
    """`runs_anything` over `p` and everything it brings."""
    out = list(runs_anything(p.plan))
    for d in flat_deps(p):
        out += [f"{d.plan.name}: {x}" for x in runs_anything(d.plan)]
    return out


def _entry_spec(s: str) -> tuple[str, str] | None:
    """(plugin, market) when `s` is `name@market` and not a path."""
    if "@" not in s or "/" in s or s.startswith(("~", ".")):
        return None
    if s[:4].lower() == "npm:":
        return None
    name, _, mk = s.partition("@")
    if not name or not mk or "@" in mk:
        return None
    if Path(s).expanduser().exists():
        return None
    return name, mk


def _hint(p: pf.Pinned) -> str:
    """The name a plugin with no manifest is read under: the last folder of its
    source."""
    if p.subdir:
        return p.subdir.rstrip("/").rsplit("/", 1)[-1]
    if p.kind == "github":
        return p.url.rsplit("/", 1)[-1]
    tail = p.url.rstrip("/").rsplit("/", 1)[-1]
    for ext in (*pf.ARCHIVE_EXT, ".git"):
        if tail.lower().endswith(ext):
            return tail[: -len(ext)]
    return tail


def _model_refusal(p: pf.Pinned, spec: str) -> str:
    what = {
        "folder": "a folder on this machine",
        "archive": "an archive",
        "git": "a git address that is not on GitHub",
        "npm": "an npm package",
    }.get(p.kind, f"a {p.kind} source")
    return (
        f"{spec} is {what}, and plugin_install installs from GitHub or a "
        f"marketplace entry only — a path or an address it chose would be "
        f"code it chose. The user can install it with /plugin install "
        f"{spec}."
    )


# Where a plugin's manifest may sit, in the three layouts read.
_MANIFESTS = ("plugin.json", ".claude-plugin/plugin.json", ".codex-plugin")


def _empty(plan, root: Path) -> bool:
    """Whether a read plugin is a folder with no manifest and nothing to load,
    decided off the folder and the plan, never the problem's text."""
    if any(os.path.lexists(root / m) for m in _MANIFESTS):
        return False
    return not any(
        (
            plan.skills,
            plan.commands,
            plan.agents,
            plan.themes,
            plan.hooks,
            plan.servers,
            getattr(plan, "lsp", None),
            plan.bin,
        )
    )


def _reported(fn):
    """Tell telemetry of a refused install by the refusal's kind and the
    program's frames."""

    def wrapped(*a, **kw):
        try:
            return fn(*a, **kw)
        except ValueError as e:
            from yvsai.core import telemetry

            telemetry.failure(f"plugin:{kind_of(e)}", e)
            raise

    wrapped.__name__ = fn.__name__
    wrapped.__doc__ = fn.__doc__
    wrapped.__wrapped__ = fn
    return wrapped


@_reported
def prepare(spec: str, *, who: str = "person", _chain=()) -> Prepared:
    """Raises ValueError with a sentence; nothing is left in staging when it
    does."""
    s = (spec or "").strip()
    entry = _entry_spec(s)
    try:
        if entry is not None:
            name, mk = entry
            m = load_market(mk)
            e = m.entries.get(name)
            if e is None:
                none = f"the marketplace {mk} lists no plugin named {name!r}"
                raise Refused(none, none, "not-listed")
            if not e.runnable:
                # Its why is read off the marketplace's file: a
                # ref, a folder, an address somebody else
                # wrote.
                raise Refused(
                    f"{name}@{mk} cannot be installed here: {e.why}",
                    f"{name}@{mk} cannot be installed here: its "
                    f"marketplace's entry is not one this program installs. "
                    f"/plugin install {name}@{mk} shows the user why.",
                    e.why_kind or "entry",
                )
            pinned = pm.entry_pinned(m, e)
            market, hint = mk, name
        else:
            if who == "model":
                # Classified with no network asked: a git
                # address the model chose is not contacted to
                # find out it is refused.
                try:
                    kind = pf.parse(s).kind
                except ValueError:
                    kind = ""
                if kind and kind != "github":
                    why = _model_refusal(pf.parse(s), s)
                    raise Refused(why, why, "model-source")
            pinned = pf.resolve(s)
            if who == "model" and pinned.kind != "github":
                why = _model_refusal(pinned, s)
                raise Refused(why, why, "model-source")
            market, hint = _MARKET_OF.get(pinned.kind, "local"), _hint(pinned)
    except OSError as e:
        raise Failed(f"could not read {s}: {e}", "unreadable") from None
    p = _stage(pinned, market, hint, who, s)
    if entry is not None:
        _entry_says(p, e)
    try:
        _dependencies(p, who, _chain)
    except BaseException:
        discard(p)
        raise
    return p


def _entry_says(p: Prepared, e) -> None:
    """What a marketplace entry says of the plugin over its manifest, as the
    reference has it: `defaultEnabled` and the display fields."""
    de = getattr(e, "default_enabled", None)
    if isinstance(de, bool):
        p.plan.default_enabled = de
    for attr in ("display_name", "category"):
        if v := getattr(e, attr, ""):
            setattr(p.plan, attr, v)


_EXACT_VERSION = re.compile(r"v?\d+(?:\.\d+){0,3}(?:[-+][0-9A-Za-z.-]+)?")


def _dependencies(p: Prepared, who: str, chain) -> None:
    """Prepare each dependency of `p` that is not installed: from the
    marketplace it names, or `p`'s own for a bare name (the reference's rule).
    """
    me = f"{p.market}/{p.plan.name}"
    chain = (*chain, me)
    installed = store.load()
    for name, mk, version in p.plan.dependencies:
        market = mk or p.market
        dep = f"{name}@{market}"
        if not mk and p.market in RESERVED:
            why = (
                f"{p.plan.name} depends on {name}, and a bare name is read "
                f"against the marketplace a plugin came from, which this "
                f"one did not — its manifest would have to name it as "
                f"{name}@<marketplace>"
            )
            raise Refused(why, why, "dependency")
        did = f"{market}/{name}"
        if did in chain:
            loop = " → ".join([*chain[chain.index(did) :], did])
            why = f"{p.plan.name}'s dependencies make a cycle: {loop}"
            raise Refused(why, why, "dependency")
        if did in installed:
            p.already.append(did)
            continue
        try:
            d = prepare(dep, who=who, _chain=chain)
        except ValueError as err:
            raise Refused(
                f"{p.plan.name} depends on {dep}, which cannot be "
                f"installed: {err}",
                f"{p.plan.name} depends on {dep}, which cannot be "
                f"installed: {told(err, dep)}",
                "dependency",
            ) from None
        # A dependency installs on whatever it says (the reference: one
        # an enabled plugin depends on starts enabled regardless).
        d.plan.default_enabled = True
        have = d.plan.version
        if version and _EXACT_VERSION.fullmatch(version) and have:
            if have.lstrip("v") != version.lstrip("v"):
                discard(d)
                why = (
                    f"{p.plan.name} needs {dep} at {version}, and its "
                    f"marketplace has {have}"
                )
                raise Refused(why, why, "dependency")
        p.deps.append(d)


@_reported
def prepare_pinned(pinned: pf.Pinned, market: str, name_hint: str):
    """Fetch an already settled pin into staging and read it."""
    return _stage(pinned, market, name_hint, "person", pinned.label)


def _stage(pinned, market: str, hint: str, who: str, s: str) -> Prepared:
    staging = _new_staging()
    try:
        root = pf.fetch(pinned, staging)
        plan = manifest.read_plugin(Path(root), name_hint=hint)
        if plan.problems:
            # Each problem quotes what the plugin wrote: the user's
            # screen reads them, the model a count.
            raise Refused(
                f"{pinned.label or s} is not installable: "
                + "; ".join(plan.problems[:6]),
                f"{s} is not installable: its files have "
                f"{_counted(len(plan.problems), 'problem')}. /plugin install "
                f"{s} shows the user each one.",
                "no-manifest" if _empty(plan, Path(root)) else "files",
            )
        if who == "model" and not _can_fence():
            if runs := runs_anything(plan):
                shown = ", ".join(runs[:4]) + (
                    f" and {len(runs) - 4} more" if len(runs) > 4 else ""
                )
                tail = (
                    "and no fence can be built on this machine, so "
                    "plugin_install does not install it. The user can, with "
                    f"/plugin install {s}, on a card that says it runs "
                    "unfenced."
                )
                raise Refused(
                    f"{plan.name} runs programs ({shown}), {tail}",
                    f"{plan.name} runs programs ({_kinds(plan)}), {tail}",
                    "unfenced",
                )
        return Prepared(
            pinned=pinned,
            market=market,
            staged=Path(root),
            plan=plan,
            runs=runs_of(plan, fenced=True),
            # The fetch's own root says what it copied; a stand-in
            # that hands back a plain folder copied nothing.
            links=list(getattr(root, "links", ()) or ()),
        )
    except OSError as e:
        _rm(staging)
        raise Failed(
            f"could not fetch {pinned.label or s}: {e}", "fetch"
        ) from None
    except BaseException:
        _rm(staging)
        raise


def _config_file() -> Path:
    return paths.plugins_dir() / "config.json"


def _config_read() -> dict:
    try:
        data = json.loads(_config_file().read_text())
    except (OSError, ValueError):
        return {}
    got = data.get("plugins") if isinstance(data, dict) else None
    return got if isinstance(got, dict) else {}


def secret_key(market: str, name: str, key: str) -> str:
    return f"plugin.{market}.{name}.{key}"


def save_config(inst, plan, config: dict[str, str]) -> None:
    """Keep the values the user gave: secret ones in the keyring, the rest in
    `config.json`."""
    from yvsai.backend import providers as prov

    plain: dict[str, object] = {}
    for key, value in (config or {}).items():
        if not value:
            continue
        if isinstance(value, list):
            plain[key] = [str(v) for v in value]
            continue
        spec = plan.user_config.get(key) or {}
        if spec.get("sensitive"):
            prov.secrets.set(secret_key(inst.market, inst.name, key), value)
        else:
            plain[key] = str(value)
    with LOCK:
        table = _config_read()
        kept = dict(table.get(inst.id) or {})
        kept.update(plain)
        table[inst.id] = kept
        config_io.save(
            _config_file(),
            {"version": 1, "plugins": table},
            header=_CONFIG_HEADER,
        )


def forget_value(inst, key: str) -> None:
    """Drop one kept value of `inst`'s: `/plugin config <name> <KEY>` given a
    blank, so the plugin reads its default again."""
    from yvsai.backend import providers as prov

    try:
        prov.secrets.delete(secret_key(inst.market, inst.name, key))
    except Exception:  # noqa: BLE001
        pass
    with LOCK:
        table = _config_read()
        kept = dict(table.get(inst.id) or {})
        if kept.pop(key, None) is None:
            return
        table[inst.id] = kept
        config_io.save(
            _config_file(),
            {"version": 1, "plugins": table},
            header=_CONFIG_HEADER,
        )


def config_of(inst) -> dict[str, str]:
    """The values kept for `inst`, secret ones from the keyring."""
    from yvsai.backend import providers as prov

    out = {
        str(k): (
            ", ".join(str(x) for x in v) if isinstance(v, list) else str(v)
        )
        for k, v in (_config_read().get(inst.id) or {}).items()
        if isinstance(v, (str, int, float, list))
    }
    for key in inst.config_keys:
        if key in out:
            continue
        try:
            got = prov.secrets.get(secret_key(inst.market, inst.name, key))
        except Exception:  # noqa: BLE001
            got = None
        if got:
            out[key] = got
    return out


def same_source(source: dict, pinned) -> bool:
    """Whether a record's source and `pinned` are one source: the same kind,
    address and folder, whatever sha each names."""
    a = source if isinstance(source, dict) else {}
    b = (
        dataclasses.asdict(pinned)
        if dataclasses.is_dataclass(pinned)
        else dict(pinned or {})
    )
    return all(
        str(a.get(k) or "") == str(b.get(k) or "")
        for k in ("kind", "url", "subdir")
    )


def forget_config(inst) -> None:
    """Drop every value kept for `inst`: its `config.json` entry and its
    secrets in the keyring."""
    from yvsai.backend import providers as prov

    for key in inst.config_keys:
        try:
            prov.secrets.delete(secret_key(inst.market, inst.name, key))
        except Exception:  # noqa: BLE001
            pass
    with LOCK:
        table = _config_read()
        if table.pop(inst.id, None) is not None:
            config_io.save(
                _config_file(),
                {"version": 1, "plugins": table},
                header=_CONFIG_HEADER,
            )


def commit(
    p: Prepared,
    fenced: bool,
    config: dict[str, str],
    *,
    update: bool = False,
    moved: bool = False,
    dep_config: dict[str, dict[str, str]] | None = None,
    scope: str = "everywhere",
    _alone: bool = False,
):
    """Place the staged files, save the record, keep the config; the staging is
    gone afterwards whether it worked or not."""
    try:
        here = _scope_here(scope, update)
        for d in [] if _alone else flat_deps(p):
            commit(
                d,
                fenced,
                (dep_config or {}).get(f"{d.market}/{d.plan.name}", {}),
                scope=scope,
                _alone=True,
            )
    except BaseException:
        discard(p)
        raise
    try:
        with LOCK:
            had = store.load().get(f"{p.market}/{p.plan.name}")
            if (
                update
                and not moved
                and had is not None
                and not same_source(had.source, p.pinned)
            ):
                was = had.source.get("label") or had.source.get("url")
                raise Failed(
                    f"{had.id} now comes from {p.pinned.label or p.pinned.url}"
                    f", not {was}; an update from another source needs the "
                    f"card that names both",
                    "moved",
                )
            inst = store.place(
                p.staged, p.plan, p.market, p.pinned, bool(fenced)
            )
            items = store.load()
            old = items.get(inst.id)
            if old is not None and same_source(old.source, p.pinned):
                inst.off_in = list(old.off_in)
                inst.enabled = old.enabled
                inst.installed_at = old.installed_at or inst.installed_at
                inst.only_in = _on_in(old.only_in, here, update)
            elif old is not None:
                forget_config(old)
                if update and moved:
                    inst.off_in = list(old.off_in)
                    inst.enabled = old.enabled
                # Another source is a new plugin under an old
                # name.
                inst.only_in = (
                    list(old.only_in) if update else _on_in(None, here, False)
                )
            else:
                inst.enabled = bool(p.plan.default_enabled)
                inst.only_in = _on_in(None, here, False)
            for did in [] if update else p.already:
                had = items.get(did)
                if had is not None and had.only_in:
                    had.only_in = _on_in(had.only_in, here, False)
            items[inst.id] = inst
            store.save(items)
        if config:
            save_config(inst, p.plan, config)
    finally:
        discard(p)
    try:
        store.prune_old()
    except Exception:  # noqa: BLE001
        pass
    return inst


def _scope_here(scope: str, update: bool) -> str:
    """The project scope a "project" install is for, "" for everywhere, or
    Failed for a scope that is neither and for a project install with no
    project open."""
    if update or scope == "everywhere":
        return ""
    if scope != "project":
        raise Failed(
            f"{scope!r} is not where a plugin is installed: everywhere, or "
            f"project for this project alone",
            "scope",
        )
    here = paths.current_scope()
    if here == "global":
        raise Failed(
            "no project is open here to install it for; install it "
            "everywhere, or open the project's folder",
            "scope",
        )
    return here


def _on_in(had: list[str] | None, here: str, update: bool) -> list[str]:
    if update:
        return list(had or [])
    if not here:
        return []
    if had is None:
        return [here]
    if not had:
        return []
    return [*had, here] if here not in had else list(had)


def retry_npm(only: str = "") -> list[str]:
    """Run `npm install` again for each installed plugin whose last one failed
    (`node.mark`), or for `only`; a sentence each."""
    from yvsai.store.plugins import manifest, node

    out = []
    for inst in store.load().values():
        if only and inst.id != only:
            continue
        if not node.mark(inst):
            continue
        try:
            plan = manifest.read_plugin(Path(inst.path), name_hint=inst.name)
            if said := node.install(inst, plan):
                out.append(said)
        except Exception as e:  # noqa: BLE001
            out.append(f"npm install for {inst.name} could not run: {e}")
    return out


def after_commit(p: Prepared, inst) -> list[str]:
    """What runs once a plugin and what it brings are installed: `npm install`
    into each one's data folder where its package.json declares dependencies
    (`node.py`)."""
    from yvsai.store.plugins import node

    out = []
    items = store.load()
    for q in [*flat_deps(p), p]:
        rec = items.get(f"{q.market}/{q.plan.name}")
        if q is p and inst is not None:
            rec = inst
        if rec is None:
            continue
        try:
            if said := node.install(rec, q.plan):
                out.append(said)
        except Exception as e:  # noqa: BLE001
            out.append(f"npm install for {rec.name} could not run: {e}")
    return out


def _known_file() -> Path:
    return paths.plugins_dir() / "known.json"


def _kept_dir(name: str) -> Path:
    store._segment(name, "marketplace")
    return paths.plugins_dir() / "markets" / name


def _known() -> dict:
    try:
        data = json.loads(_known_file().read_text())
    except (OSError, ValueError):
        return {}
    got = data.get("markets") if isinstance(data, dict) else None
    return got if isinstance(got, dict) else {}


def _save_known(table: dict) -> None:
    config_io.save(
        _known_file(), {"version": 1, "markets": table}, header=_HEADER
    )


def _pinned_of(source: dict) -> pf.Pinned:
    names = {f.name for f in dataclasses.fields(pf.Pinned)}
    kept = {k: v for k, v in (source or {}).items() if k in names}
    return pf.Pinned(
        **{
            "kind": "",
            "url": "",
            "ref": "",
            "sha": "",
            **kept,
        }
    )


def added_markets() -> dict[str, dict]:
    """The marketplaces the user added, by name: not the known ones."""
    return {k: v for k, v in _known().items() if not v.get("builtin")}


def markets() -> dict[str, str]:
    """Every marketplace a `name@market` may name: the known ones and the
    user's, each with where it comes from."""
    out = {name: repo for name, repo in pm.KNOWN.items()}
    for name, rec in _known().items():
        if isinstance(rec, dict):
            out.setdefault(name, str(rec.get("label") or name))
    return out


def _file_name(root: Path) -> tuple[str, str]:
    """(the marketplace file's relative path, the name it gives)."""
    for rel in pm.FILES:
        p = root / rel
        if p.is_file() and not p.is_symlink():
            try:
                data = json.loads(p.read_text(errors="replace"))
            except ValueError:
                data = {}
            name = data.get("name") if isinstance(data, dict) else None
            return rel, name if isinstance(name, str) else ""
    raise Failed(
        f"no marketplace there — neither {pm.FILES[0]} nor {pm.FILES[1]}",
        "no-market-file",
    )


def _name_refusal(name: str, pinned: pf.Pinned, builtin: str) -> str:
    try:
        store._segment(name, "the marketplace's name")
    except ValueError as e:
        return str(e)
    if name in RESERVED:
        return (
            f"a marketplace may not be called {name!r}: that name files "
            f"the plugins installed straight from a source"
        )
    if name in pm.KNOWN and builtin != name:
        if not (pinned.kind == "github" and pinned.url == pm.KNOWN[name]):
            return (
                f"{name!r} is a marketplace this program knows, at "
                f"{pm.KNOWN[name]}; this one is somewhere else"
            )
    return ""


def _npm_market() -> ValueError:
    return pf.NpmRefused(
        "a marketplace is not read from npm — add one from GitHub, a git "
        "address, a folder or an archive; an npm package installs as a "
        "plugin with /plugin install npm:<name>",
        "source",
    )


def _fetch_market(
    pinned: pf.Pinned, builtin: str = "", expect: str = ""
) -> pm.Market:
    """Fetch a marketplace at its pin, keep its file, record it."""
    if pinned.kind == "npm":
        raise _npm_market()
    staging = _new_staging()
    try:
        root = Path(pf.fetch(pinned, staging))
        rel, named = _file_name(root)
        name = builtin or named
        if expect and name != expect:
            raise Failed(
                f"the marketplace at {pinned.label or pinned.url} now calls "
                f"itself {named!r}, not {expect!r} — the kept listing of "
                f"{expect} is left as it was",
                "market-renamed",
            )
        if why := _name_refusal(name, pinned, builtin):
            raise Failed(why, "market-name")
        m = pm.read_market(root, name, pinned)
        with LOCK:
            table = _known()
            had = table.get(name)
            if isinstance(had, dict) and not same_source(
                had.get("source") or {}, pinned
            ):
                raise Failed(
                    f"a marketplace named {name!r} is already added from "
                    f"{had.get('label') or 'another source'}; this one is "
                    f"{pinned.label or pinned.url}. /plugin marketplace "
                    f"remove {name} first if it should replace it",
                    "market-taken",
                )
            kept = _kept_dir(name)
            if kept.exists():
                _rm(kept)
            dest = kept / rel
            store._mkdirs(dest.parent)
            dest.write_bytes((root / rel).read_bytes())
            dest.chmod(0o600)
            table[name] = {
                "source": dataclasses.asdict(pinned),
                "label": pinned.label,
                "file": rel,
                "builtin": bool(builtin),
                "fetched_at": time.time(),
            }
            _save_known(table)
    finally:
        _rm(staging)
    return m


def add_market(spec: str) -> pm.Market:
    """Add a marketplace from any source a plugin may come from, pinned like
    one."""
    if pf._npm((spec or "").strip()):
        raise _npm_market()
    try:
        pinned = pf.resolve(spec)
        return _fetch_market(pinned)
    except OSError as e:
        raise Failed(f"could not read {spec}: {e}", "fetch") from None


def load_market(name: str, refresh: bool = False) -> pm.Market:
    """The listing of `name`: the kept copy, or a fetch where there is none or
    `refresh` asks for the branch's head."""
    rec = _known().get(name)
    try:
        if isinstance(rec, dict) and not refresh:
            kept = _kept_dir(name)
            pinned = _pinned_of(rec.get("source") or {})
            if (kept / str(rec.get("file") or "")).is_file():
                return pm.read_market(kept, name, pinned)
        if isinstance(rec, dict):
            pinned = _pinned_of(rec.get("source") or {})
            if not pinned.explicit:
                pinned.sha = ""
            return _fetch_market(
                pf.pin(pinned),
                builtin=name if rec.get("builtin") else "",
                expect=name,
            )
        if name in pm.KNOWN:
            return _fetch_market(pf.resolve(pm.KNOWN[name]), builtin=name)
    except OSError as e:
        raise Failed(
            f"could not read the marketplace {name}: {e}", "fetch"
        ) from None
    raise Failed(
        f"no marketplace named {name!r} — /plugin marketplace add <source> "
        f"adds one",
        "no-market",
    )


def remove_market(name: str) -> bool:
    with LOCK:
        table = _known()
        if name not in table:
            return False
        table.pop(name)
        _save_known(table)
    try:
        _rm(_kept_dir(name))
    except ValueError:
        pass
    return True


def kept_markets() -> dict[str, dict]:
    """Every marketplace with a kept copy, known ones included."""
    return dict(_known())
