"""The providers: each hosted endpoint answers and takes its key, the local
llama-server, the subscription proxy, and the embedder.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

from yvsai.core.doctor import Finding
from yvsai.core.doctor._text import name, plain, shown

CODES = {
    "provider-none": "no hosted provider and no local model",
    "provider-ok": "a provider answers with its key",
    "provider-no-key": "a hosted provider holds no key",
    "provider-key-refused": "a provider refused its key",
    "provider-no-access": "a key that may not list models",
    "provider-error": "a provider answered with an error",
    "provider-unreachable": "a provider did not answer",
    "provider-not-checked": "a provider's check was stopped",
    "provider-insecure": "a key sent over plain http",
    "proxy-not-installed": "the subscription proxy is not installed",
    "proxy-not-running": "the subscription proxy is not running",
    "proxy-not-trusted": "something else holds the subscription's port",
    "local-no-server": "no llama-server to run a local model",
    "local-ok": "a llama-server is installed",
    "local-answers": "the local server answers",
    "local-down": "the local server does not answer",
    "embedder-meaning": "recall by meaning is ready",
    "embedder-off": "recall by meaning is switched off",
    "embedder-words-only": "recall works by words only",
    "embedder-given-up": "the embedder was given up on this session",
    "embedder-broken": "the embedding server does not run here",
}

# Seconds a provider's socket may sit idle while its model list is asked.
TIMEOUT = 8
# Seconds every provider together has: each is asked on a thread of its own,
# side by side, and the check waits this long in all.
DEADLINE = 10.0
# The most of a model list that is read.
ANSWER_MAX = 4 * 1024 * 1024

_stop = threading.Event()
_live: set = set()
_live_lock = threading.Lock()


def abort() -> None:
    from yvsai.core import sockets

    _stop.set()
    with _live_lock:
        held = list(_live)
    for conn in held:
        sockets.wake(conn)


def resume() -> None:
    _stop.clear()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A model list is asked of the address the provider names and of no other:
    a redirect is answered as the status it is, never followed with the key on
    it, wherever it points."""

    def redirect_request(self, *a, **kw):
        return None


def _f(level, text, code, **kw) -> Finding:
    return Finding("providers", level, text, code=code, **kw)


def check(quick: bool, network: bool) -> list:
    from yvsai.backend import providers as prov

    reg = prov.Providers()
    ask = network and not quick
    out = []
    active = reg.current()
    each = [(p, nm == (reg.active or "")) for nm, p in reg.items.items()]
    if ask:
        out += _side_by_side(each)
    else:
        for p, in_use in each:
            out += _provider(p, in_use, False)
    if not reg.items and not _have_local():
        out.append(
            _f(
                "fail",
                "there is no hosted provider and no local model server",
                "provider-none",
                route="program",
                fix="/setup",
            )
        )
    else:
        out += _local(active, ask)
    out += _embedder(prove=not quick)
    return out


def _says(p, in_use: bool):
    """(label, used, bad): how a provider is named in a sentence, the words
    that say it is the one in use, and the level a problem with it takes."""
    label = shown(p.name, "a provider")
    return label, " (in use)" if in_use else "", "fail" if in_use else "warn"


def _side_by_side(each: list) -> list:
    """A provider not heard from by the wall did not answer; one not heard from
    when Esc landed was not checked."""
    slots: list = [None] * len(each)

    def ask(i: int, p, in_use: bool) -> None:
        try:
            slots[i] = _provider(p, in_use, True)
        except Exception as e:  # noqa: BLE001
            label, used, bad = _says(p, in_use)
            slots[i] = [
                _f(
                    bad,
                    f"{label}{used} could not be checked",
                    "provider-error",
                    detail=plain(f"{type(e).__name__}: {e}", 300),
                )
            ]

    for i, (p, in_use) in enumerate(each):
        threading.Thread(
            target=ask, args=(i, p, in_use), daemon=True, name="doctor-ask"
        ).start()
    wall = time.monotonic() + DEADLINE
    while not _stop.is_set() and any(s is None for s in slots):
        left = wall - time.monotonic()
        if left <= 0:
            break
        _stop.wait(min(0.05, left))
    out = []
    for (p, in_use), got in zip(each, slots, strict=True):
        if got is not None:
            out += got
            continue
        label, used, bad = _says(p, in_use)
        if _stop.is_set():
            out.append(
                _f(
                    "warn",
                    f"{label}{used} was not checked: the check was stopped",
                    "provider-not-checked",
                )
            )
        else:
            out.append(
                _f(
                    bad,
                    f"{label}{used} did not answer within {DEADLINE:g} "
                    f"seconds",
                    "provider-unreachable",
                )
            )
    return out


def _models(p, timeout: float) -> list:
    """`p`'s model list, asked as `Providers.list_models` asks it and held to
    three rules that one is not."""
    from yvsai.core import sockets

    if _stop.is_set():
        raise TimeoutError("the check was stopped")
    req = urllib.request.Request(f"{p.base_url}/models")
    for h, v in p.extra_headers.items():
        req.add_header(h, v)
    if (k := p.key()) and p.auth_header:
        req.add_header(p.auth_header, f"{p.auth_prefix}{k}")
    mine: list = []

    def hold(conn) -> None:
        mine.append(conn)
        with _live_lock:
            _live.add(conn)

    opener = sockets.opener(_NoRedirect(), on_conn=hold)
    try:
        with opener.open(req, timeout=timeout) as r:
            hold(r)
            raw = r.read(ANSWER_MAX + 1)
    finally:
        with _live_lock:
            for c in mine:
                _live.discard(c)
    if _stop.is_set():
        raise TimeoutError("the check was stopped")
    if len(raw) > ANSWER_MAX:
        raise _TooLarge(f"a model list of more than {ANSWER_MAX} bytes")
    d = json.loads(raw)
    items = (
        (d.get("data") or d.get("models") or []) if isinstance(d, dict) else []
    )
    out = []
    for m in items if isinstance(items, list) else []:
        mid = m.get("id") or m.get("name") if isinstance(m, dict) else str(m)
        if mid:
            out.append(mid)
    return out


class _TooLarge(ValueError):
    pass


def _provider(p, in_use: bool, ask: bool) -> list:
    from yvsai.core import cliproxy

    label, used, bad = _says(p, in_use)
    key_fix = f"/provider key {p.name}" if name(p.name) else "/provider"
    out = []
    managed = cliproxy.is_managed(p)
    if managed:
        if cliproxy.installed() is None:
            return [
                _f(
                    bad,
                    "the subscription is set up and the program that "
                    "serves it is not installed",
                    "proxy-not-installed",
                    route="program",
                    fix="/subscription install",
                )
            ]
        if not cliproxy._answers(cliproxy.PORT):
            # Started by the app on the first request; from the
            # shell, not running is the ordinary state, so only in
            # use is news.
            if in_use:
                out.append(
                    _f(
                        "warn",
                        "the subscription is in use and the program that "
                        "serves it is not running",
                        "proxy-not-running",
                        route="program",
                        fix="/subscription start",
                    )
                )
            return out
    elif not p.is_local and not p.key():
        return [
            _f(
                bad,
                f"{label}{used} has no API key",
                "provider-no-key",
                route="program",
                fix=key_fix,
            )
        ]
    if p.insecure and p.key():
        out.append(
            _f(
                "warn",
                f"{label} sends its key over plain http",
                "provider-insecure",
            )
        )
    if not ask:
        if refused(p):
            out.append(_refusal(401, label, used, bad, key_fix, p))
        return out
    if managed and (why := cliproxy.check_holder()):
        # The subscription's key goes to whatever answers on its port,
        # and any user of the machine can bind a loopback port first
        return out + [
            _f(
                "fail",
                "the subscription's port is held by a program that is not "
                "its proxy, so its key was not sent there",
                "proxy-not-trusted",
                detail=plain(why, 300),
            )
        ]
    try:
        models = _models(p, min(TIMEOUT, DEADLINE))
    except urllib.error.HTTPError as e:
        return out + [_refusal(e.code, label, used, bad, key_fix, p)]
    except _TooLarge as e:
        return out + [
            _f(
                bad,
                f"{label}{used} answered a model list too large to read",
                "provider-error",
                detail=str(e),
            )
        ]
    except Exception as e:  # noqa: BLE001
        if _stop.is_set():
            return out + [
                _f(
                    "warn",
                    f"{label}{used} was not checked: the check was stopped",
                    "provider-not-checked",
                )
            ]
        msg = str(e)
        if k := p.key():
            msg = msg.replace(k, "…")
        return out + [
            _f(
                bad,
                f"{label}{used} did not answer",
                "provider-unreachable",
                detail=plain(msg, 300),
            )
        ]
    out.append(
        _f(
            "ok",
            f"{label}{used} answers: {len(models)} models",
            "provider-ok",
        )
    )
    return out


def _refusal(status, label, used, bad, key_fix, p) -> Finding:
    if status == 401:
        return _f(
            bad,
            f"{label}{used} refused its API key",
            "provider-key-refused",
            route="program",
            fix=key_fix,
        )
    if status == 403:
        return _f(
            bad,
            f"{label}{used} took the key and refused to list its models",
            "provider-no-access",
            detail="HTTP 403",
        )
    return _f(
        bad,
        f"{label}{used} answered an error",
        "provider-error",
        detail=f"HTTP {int(status)}",
    )


def key_print(key: str) -> str:
    import hashlib

    return hashlib.sha256(str(key or "").encode()).hexdigest()[:16]


def refused(p) -> bool:
    from yvsai.core import doctor

    app = doctor.live()
    seen = getattr(app, "_key_refused", None) if app is not None else None
    if not isinstance(seen, dict) or p.name not in seen:
        return False
    try:
        return seen[p.name] == key_print(p.key() or "")
    except Exception:  # noqa: BLE001
        return False


def _have_local() -> bool:
    from yvsai.backend import server

    return server.find_binary() is not None


def _port() -> int:
    try:
        from yvsai.store import settings

        return int(settings.load_settings().get("port", 8080))
    except Exception:  # noqa: BLE001
        return 8080


def _local(active, ask: bool) -> list:
    from yvsai.backend import server

    local = active is None
    exe = server.find_binary()
    if exe is None:
        if not local:
            return []
        return [
            _f(
                "fail",
                "no llama-server is installed to run a local model",
                "local-no-server",
                route="program",
                fix="/server install",
            )
        ]
    out = [
        _f(
            "ok",
            "a llama-server is installed",
            "local-ok",
            detail=str(exe),
        )
    ]
    if not (ask and local) or _stop.is_set():
        return out
    port = _port()
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/health", timeout=2
        ) as r:
            up = b'"ok"' in r.read(256)
    except Exception:  # noqa: BLE001
        up = False
    if up:
        out.append(
            _f(
                "ok",
                f"the local server answers on port {port}",
                "local-answers",
            )
        )
    else:
        from yvsai.core import doctor

        # From the shell a server not running is the ordinary state:
        # yvsai starts one when a model is picked.
        if doctor.live() is not None:
            out.append(
                _f(
                    "warn",
                    f"no local model server answers on port {port}",
                    "local-down",
                    route="program",
                    fix="/model",
                )
            )
    return out


def _prove_embedder() -> str:
    """A server already answering (another terminal's) is adopted and left
    running; one started here is stopped."""
    from yvsai.backend.embedder import Embedder

    emb = Embedder()
    try:
        if not emb.start():
            return emb.reason or "it did not start"
        got = emb.embed(["is recall by meaning working"])
        if not got or not got[0]:
            return "it started and answered no vector"
        return ""
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {e}"
    finally:
        try:
            emb.stop()
        except Exception:  # noqa: BLE001
            pass


def _embedder(prove: bool = False) -> list:
    from yvsai import paths
    from yvsai.backend import embedder, server
    from yvsai.core import doctor

    try:
        from yvsai.store import settings

        on = bool(settings.load_settings().get("embeddings", True))
    except Exception:  # noqa: BLE001
        on = True
    if not on:
        return [
            _f(
                "ok",
                "recall by meaning is switched off (/set embeddings on)",
                "embedder-off",
            )
        ]
    if not embedder.installed():
        return [
            _f(
                "warn",
                "memory is recalled by words only: the embedding model is "
                "not installed",
                "embedder-words-only",
                route="program",
                fix="/server install embedder",
            )
        ]
    if server.find_binary() is None and paths.vendor_llama() is None:
        return [
            _f(
                "warn",
                "memory is recalled by words only: there is no "
                "llama-server to run the embedding model",
                "embedder-words-only",
                route="program",
                fix="/server install",
            )
        ]
    app = doctor.live()
    emb = getattr(getattr(app, "embeddings", None), "embedder", None)
    if emb is not None and getattr(emb, "failed", False):
        return [
            _f(
                "warn",
                "the embedding server stopped and memory is recalled by "
                "words for the rest of this session",
                "embedder-given-up",
                detail=plain(getattr(emb, "reason", ""), 300),
            )
        ]
    why = _prove_embedder() if prove else ""
    if why:
        return [
            _f(
                "warn",
                "memory is recalled by words only: the embedding server "
                "did not answer when it was started",
                "embedder-broken",
                route="program",
                fix="/server install",
                detail=plain(why, 300),
            )
        ]
    return [
        _f(
            "ok",
            "memory is recalled by meaning as well as by words",
            "embedder-meaning",
        )
    ]
