"""A model's window and price, where its own endpoint says nothing."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from yvsai import paths

URL = "https://openrouter.ai/api/v1/models"
# The second list, asked after the first: an open catalogue of every provider's
# models, prices per MILLION tokens.
MD_URL = "https://models.dev/api.json"
# Within models.dev the vendor's own listing is read before a reseller's, since
# a reseller's window can be cut and its price is its own deal.
FIRST_PARTY = (
    "anthropic",
    "openai",
    "google",
    "xai",
    "deepseek",
    "mistral",
    "moonshotai",
    "alibaba",
    "zai",
)
# Whose a borrowed price is, as `/model` names it beside the figure.
NAME = "public model list"
EVERY = 24 * 3600
# How often a reader looks at the file's stamp.
LOOK_EVERY = 60.0

_lock = threading.Lock()
_memo: dict = {"path": None, "stamp": None, "looked": 0.0, "facts": None}
_used: Path | None = None


def enabled() -> bool:
    return not os.environ.get("YVSAI_NO_SCOUT", "").strip()


def use(path: Path | None) -> None:
    """Point the lookups at another file; None is the home's own."""
    global _used
    with _lock:
        _used = Path(path) if path is not None else None
        _memo.update(path=None, stamp=None, looked=0.0, facts=None)


def forget() -> None:
    use(None)


def _path(path) -> Path:
    if path is not None:
        return Path(path)
    return _used or paths.model_catalogue_file()


def _read(path: Path) -> dict:
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def facts(path=None) -> dict[str, dict]:
    """Id -> every fact kept for it, models.dev's first and OpenRouter's where
    models.dev says nothing, or {} where nothing was kept."""
    return _load(path)["facts"]


def fact(model: str, path=None) -> dict:
    """Everything known of one model, found however its id is spelled or {}."""
    from yvsai.backend.providers import price_key

    return _load(path)["index"].get(price_key(model), {})


def providers(path=None) -> dict[str, dict]:
    """models.dev's providers: id -> {name, api, env, doc, npm}."""
    return _load(path)["providers"]


_EMPTY = {"facts": {}, "index": {}, "providers": {}}


def _load(path=None) -> dict:
    p = _path(path)
    now = time.monotonic()
    with _lock:
        if _memo["path"] == p and now - _memo["looked"] < LOOK_EVERY:
            return _memo["facts"] or _EMPTY
        try:
            st = p.stat()
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        if _memo["path"] == p and _memo["stamp"] == stamp:
            _memo["looked"] = now
            return _memo["facts"] or _EMPTY
        kept = _read(p) if stamp else {}
        got = _merged(_facts_of(kept.get("md")), _facts_of(kept.get("facts")))
        from yvsai.backend.providers import price_key

        index: dict[str, dict] = {}
        for k, v in got.items():
            index.setdefault(price_key(k), v)
        for v in got.values():
            if isinstance(v.get("canonical"), str):
                index.setdefault(price_key(v["canonical"]), v)
        loaded = {
            "facts": got,
            "index": index,
            "providers": _facts_of(kept.get("md_providers")),
        }
        _memo.update(path=p, stamp=stamp, looked=now, facts=loaded)
        return loaded


def _facts_of(raw) -> dict[str, dict]:
    if not isinstance(raw, dict):
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, dict)}


def _merged(first: dict, second: dict) -> dict:
    """models.dev's facts first, then OpenRouter's: a model models.dev lists
    takes from OpenRouter only the facts it lacks, and a model it does not list
    is OpenRouter's whole."""
    from yvsai.backend.providers import price_key

    out = {k: dict(v) for k, v in first.items()}
    keyed = {price_key(k): k for k in out}
    for k, v in second.items():
        key = price_key(k)
        if key in keyed:
            held = out[keyed[key]]
            for field, value in v.items():
                held.setdefault(field, value)
        else:
            keyed[key] = k
            out[k] = dict(v)
    return out


def _per_token(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v / 1_000_000 if v >= 0 else None


def _positive(v):
    return (
        v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
    )


def _text(v, cap: int = 300) -> str:
    from yvsai.store.skills import scrubbed

    return scrubbed(str(v))[:cap] if isinstance(v, str | int | float) else ""


def _prices(cost) -> dict:
    """A cost block, per million there, as per-token facts here."""
    out: dict = {}
    if not isinstance(cost, dict):
        return out
    pin, pout = _per_token(cost.get("input")), _per_token(cost.get("output"))
    if pin is not None and pout is not None:
        out["in"], out["out"] = pin, pout
    for src, dst in (
        ("cache_read", "cache_in"),
        ("cache_write", "cache_write"),
        ("reasoning", "reasoning_out"),
        ("input_audio", "audio_in"),
        ("output_audio", "audio_out"),
    ):
        if (v := _per_token(cost.get(src))) is not None:
            out[dst] = v
    long = cost.get("context_over_200k")
    if isinstance(long, dict):
        li, lo = _per_token(long.get("input")), _per_token(long.get("output"))
        if li is not None and lo is not None:
            out["long_in"], out["long_out"] = li, lo
    tiers = cost.get("tiers")
    if isinstance(tiers, list) and tiers:
        out["tiers"] = tiers[:8]
    return out


def _model_fact(m: dict) -> dict:
    """Every fact one models.dev entry gives, under this program's names,
    prices per token."""
    fact: dict = {}
    limit = m.get("limit") if isinstance(m.get("limit"), dict) else {}
    for src, dst in (
        ("context", "ctx"),
        ("output", "out_limit"),
        ("input", "in_limit"),
    ):
        if (v := _positive(limit.get(src))) is not None:
            fact[dst] = v
    fact.update(_prices(m.get("cost")))
    modes = m.get("modalities")
    if isinstance(modes, dict) and isinstance(modes.get("input"), list):
        given = {str(x).lower() for x in modes["input"]}
        for kind, word in (
            ("vision", "image"),
            ("audio", "audio"),
            ("video", "video"),
            ("pdf", "pdf"),
        ):
            fact[kind] = word in given
        out_modes = modes.get("output")
        if isinstance(out_modes, list):
            fact["outputs"] = [_text(x, 20) for x in out_modes][:6]
    for src, dst in (
        ("attachment", "attachment"),
        ("reasoning", "reasoning"),
        ("tool_call", "tools"),
        ("structured_output", "structured"),
        ("temperature", "temperature"),
        ("open_weights", "open_weights"),
    ):
        if isinstance(m.get(src), bool):
            fact[dst] = m[src]
    opts = m.get("reasoning_options")
    if isinstance(opts, list):
        for o in opts:
            if not isinstance(o, dict):
                continue
            if o.get("type") == "toggle":
                fact["think_toggle"] = True
            elif o.get("type") == "effort" and isinstance(
                o.get("values"), list
            ):
                fact["efforts"] = [_text(v, 20) for v in o["values"]][:12]
    for src, dst, cap in (
        ("family", "family", 60),
        ("release_date", "released", 20),
        ("last_updated", "updated", 20),
        ("knowledge", "knowledge", 20),
        ("status", "status", 20),
        ("canonical_model_id", "canonical", 120),
        ("name", "name", 80),
        ("description", "description", 240),
    ):
        v = m.get(src)
        if v is not None and (t := _text(v, cap)):
            fact[dst] = t
    inter = m.get("interleaved")
    if isinstance(inter, dict) and isinstance(inter.get("field"), str):
        fact["interleaved"] = _text(inter["field"], 60)
    exp = m.get("experimental")
    modes_ = exp.get("modes") if isinstance(exp, dict) else None
    if isinstance(modes_, dict):
        kept = {}
        for name, mode in list(modes_.items())[:4]:
            if not isinstance(mode, dict):
                continue
            entry = _prices(mode.get("cost"))
            req = mode.get("provider")
            if isinstance(req, dict):
                for part in ("body", "headers"):
                    if isinstance(req.get(part), dict):
                        entry[part] = req[part]
            if entry:
                kept[_text(name, 30)] = entry
        if kept:
            fact["modes"] = kept
    return fact


def md_facts(answer) -> dict[str, dict]:
    """models.dev's answer as facts: id -> every fact `_model_fact` keeps."""
    if not isinstance(answer, dict):
        return {}
    order = [n for n in FIRST_PARTY if n in answer] + sorted(
        n for n in answer if n not in FIRST_PARTY
    )
    out: dict[str, dict] = {}
    for name in order:
        models = (answer.get(name) or {}).get("models")
        if not isinstance(models, dict):
            continue
        for mid, m in models.items():
            if mid in out or not isinstance(m, dict):
                continue
            fact = _model_fact(m)
            if fact:
                out[str(mid)] = fact
    return out


def md_providers(answer) -> dict[str, dict]:
    """models.dev's providers: id -> {name, api, env, doc, npm}."""
    out: dict[str, dict] = {}
    if not isinstance(answer, dict):
        return out
    for pid, p in answer.items():
        if not isinstance(p, dict):
            continue
        entry = {
            k: _text(p.get(k), 200)
            for k in ("name", "api", "doc", "npm")
            if isinstance(p.get(k), str)
        }
        env = p.get("env")
        if isinstance(env, list):
            entry["env"] = [_text(e, 60) for e in env if isinstance(e, str)][
                :4
            ]
        out[_text(pid, 60)] = entry
    return out


def due(now: float | None = None, path=None) -> bool:
    now = time.time() if now is None else now
    at = _read(_path(path)).get("fetched_at")
    try:
        return now - float(at) >= EVERY
    except (TypeError, ValueError):
        return True


def _fetch() -> dict:
    from yvsai.core import fetching

    return fetching.get_json(URL, timeout=30)


def _fetch_md() -> dict:
    from yvsai.core import fetching

    return fetching.get_json(MD_URL, timeout=30)


def _ask(fetch, default):
    """One list's answer, or None."""
    if fetch is None and not enabled():
        return None
    try:
        return (fetch or default)()
    except Exception:  # noqa: BLE001
        return None


def refresh(
    fetch=None, fetch_md=None, now: float | None = None, path=None
) -> bool:
    """Ask both lists where a day has passed; True where something was kept."""
    from yvsai.backend.providers import model_facts

    p = _path(path)
    now = time.time() if now is None else now
    if not due(now, p):
        return False
    kept = _read(p)
    answer = _ask(fetch, _fetch)
    entries = answer.get("data") if isinstance(answer, dict) else None
    got = (
        {k: v for k, v in model_facts(entries).items() if v}
        if isinstance(entries, list)
        else {}
    )
    md_answer = _ask(fetch_md, _fetch_md)
    md = md_facts(md_answer)
    mdp = md_providers(md_answer)
    if not got and not md:
        return False
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        tmp.write_text(
            json.dumps(
                {
                    "fetched_at": now,
                    "facts": got or _facts_of(kept.get("facts")),
                    "md": md or _facts_of(kept.get("md")),
                    "md_providers": mdp or _facts_of(kept.get("md_providers")),
                }
            ),
            encoding="utf-8",
        )
        os.replace(tmp, p)
    except OSError:
        return False
    with _lock:
        _memo.update(path=None, stamp=None, looked=0.0, facts=None)
    return True


def start() -> threading.Thread | None:
    """A terminal's start: ask on a thread where a day has passed."""
    if not enabled():
        return None
    t = threading.Thread(target=refresh, name="model-scout", daemon=True)
    t.start()
    return t
