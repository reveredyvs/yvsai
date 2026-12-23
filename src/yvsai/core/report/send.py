"""The POST every report goes out through."""

from __future__ import annotations

import json
import os
import platform
import threading
import time
import urllib.error
import urllib.request

from yvsai import paths
from yvsai.core.report import consent, ident

ENDPOINT = "https://qmtobnxsundbfwephdxg.supabase.co/functions/v1/ingest"
PUBLIC_KEY = "sb_publishable__sHhYwxBA1KdM_1nqDnCpA_hq5u59yo"
CAPS = {
    "usage": 16_384,
    "failure": 65_536,
    "feedback": 262_144,
    "reply": 2_048,
    "thread": 2_048,
    "say": 131_072,
    "issues": 32_768,
    "forget": 2_048,
}
KEEP = 200
NOT_KEPT = frozenset({"reply", "thread", "say", "forget"})
TIMEOUT_S = 10
ANSWER_MAX = 65_536


def endpoint() -> str:
    return "" if os.environ.get("YVSAI_NO_REPORTS") else ENDPOINT


def _who(kind: str) -> dict:
    from yvsai import __version__

    return {
        "kind": kind,
        "install": ident.install_id(),
        "version": __version__,
        "os": platform.system().lower()[:40],
        "arch": platform.machine()[:20],
    }


def _keep(kind: str, data: bytes) -> None:
    d = paths.telemetry_dir() / "sent"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{time.time_ns()}-{kind}.json"
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    old = sorted(d.iterdir())
    for gone in old[: max(0, len(old) - KEEP)]:
        try:
            gone.unlink()
        except OSError:
            pass


def post(kind: str, body: dict, level: str = "off") -> dict | None:
    """The server's answer as a dict, or None: not allowed, too large, no
    network, or an answer that is not JSON."""
    from yvsai import __version__

    try:
        if kind not in CAPS or not consent.allowed(kind, level):
            return None
        url = endpoint()
        out = {**body, **_who(kind)}
        data = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        raw = data.encode("utf-8")
        if len(raw) > CAPS[kind]:
            return None
        if kind not in NOT_KEPT:
            _keep(kind, raw)
        req = urllib.request.Request(
            url,
            data=raw,
            method="POST",
            headers={
                "content-type": "application/json",
                "apikey": PUBLIC_KEY,
                "user-agent": f"yvsai/{__version__}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                got = r.read(ANSWER_MAX)
        except urllib.error.HTTPError as e:
            got = e.read(ANSWER_MAX)
        answer = json.loads(got.decode("utf-8"))
        return answer if isinstance(answer, dict) else None
    except Exception:  # noqa: BLE001
        return None


def later(kind: str, body: dict, level: str = "off", then=None) -> None:
    def work() -> None:
        got = post(kind, body, level)
        if then is not None:
            try:
                then(got)
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=work, daemon=True, name=f"report-{kind}").start()
