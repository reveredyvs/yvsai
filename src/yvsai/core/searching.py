"""Turning a question into a list of pages worth reading."""

from __future__ import annotations

import html as _html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import threading
import urllib.request
from dataclasses import dataclass

from yvsai import paths
from yvsai.core import fetching

ENDPOINT = "https://lite.duckduckgo.com/lite/"

# One page is ten results and one request. Each further page is another round
# trip, which is why the tool's default is a single page.
PER_PAGE = 10
MAX_RESULTS = 50
MAX_PAGES = 6
SNIPPET = 300

_LINK = re.compile(
    r"""<a[^>]*href=["']([^"']+)["'][^>]*class=['"]result-link['"][^>]*>"""
    r"""(.*?)</a>""",
    re.S | re.I,
)
_SNIP = re.compile(
    r"""<td[^>]*class=['"]result-snippet['"][^>]*>(.*?)</td>""", re.S | re.I
)
_FORM = re.compile(r'<form[^>]*class="next_form".*?</form>', re.S | re.I)
_HIDDEN = re.compile(
    r"""<input[^>]*type=["']hidden["'][^>]*name=["']([^"']+)["']"""
    r"""[^>]*value=["']([^"']*)["']""",
    re.I,
)
_BLOCKED = ("anomaly-modal", "anomaly.js")
# DuckDuckGo's own "no results" page, which it returns for a query narrow
# enough to genuinely match nothing
_NO_RESULTS = ("no-results__container", "no-results__message")
_QUOTES = "\"'“”‘’"


@dataclass(frozen=True)
class Result:
    title: str
    url: str
    snippet: str


def _text(raw: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", "", raw or "")).strip()


def unwrap(href: str) -> str:
    """The destination, out of the redirect the results page wraps it in."""
    m = re.search(r"uddg=([^&]+)", str(href or ""))
    return urllib.parse.unquote(m.group(1)) if m else str(href or "")


def parse(body: str) -> list[Result]:
    """Rows out of one results page."""
    text = str(body or "")
    links = [
        (m.start(), unwrap(m.group(1)), _text(m.group(2)))
        for m in _LINK.finditer(text)
    ]
    snips = [(m.start(), _text(m.group(1))) for m in _SNIP.finditer(text)]
    out: list[Result] = []
    for i, (pos, url, title) in enumerate(links):
        end = links[i + 1][0] if i + 1 < len(links) else len(text)
        snip = next((t for p, t in snips if pos < p < end), "")
        out.append(Result(title, url, snip[:SNIPPET]))
    return out


def next_fields(body: str) -> dict[str, str]:
    """The hidden fields that fetch the following page, or {} at the end."""
    f = _FORM.search(str(body or ""))
    return dict(_HIDDEN.findall(f.group(0))) if f else {}


def looks_blocked(body: str) -> bool:
    """The engine's challenge page: its markup, and no result rows."""
    low = str(body or "").lower()
    return any(w in low for w in _BLOCKED) and not parse(body)


def genuinely_empty(body: str) -> bool:
    """DuckDuckGo said "no results" itself, rather than the parser finding
    none."""
    low = str(body or "").lower()
    return any(m in low for m in _NO_RESULTS)


def without_quotes(q: str) -> str:
    """The same query with its quotes dropped and spacing tidied."""
    out = str(q or "")
    for ch in _QUOTES:
        out = out.replace(ch, " ")
    return " ".join(out.split())


def query_url(q: str) -> str:
    """Where the first page comes from."""
    return ENDPOINT + "?q=" + urllib.parse.quote(str(q or ""))


def _get(url: str, fields: dict | None, timeout: float) -> str:
    if fields:
        req = urllib.request.Request(
            ENDPOINT,
            data=urllib.parse.urlencode(fields).encode(),
            headers={
                **fetching.headers(),
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
    else:
        req = urllib.request.Request(url, headers=fetching.headers())
    limit = float(fetching.DEADLINE_S)
    box: dict = {}

    def go() -> None:
        try:
            with (
                fetching.opener().open(req, timeout=timeout) as r,
                fetching.watching(r),
            ):
                box["resp"] = r
                if fetching.stopped():
                    raise fetching.Stopped(f"{req.full_url}: stopped")
                # The headers above ask for gzip, so the body
                # has to be undone the way `fetching.fetch`
                # undoes it.
                raw = fetching.decode_body(
                    r.read(), r.headers.get("Content-Encoding")
                )
                if fetching.stopped():
                    raise fetching.Stopped(f"{req.full_url}: stopped")
                box["ok"] = raw.decode("utf-8", "replace")
        except BaseException as e:  # noqa: BLE001
            box["err"] = e

    t = threading.Thread(target=go, name="search-read", daemon=True)
    t.start()
    t.join(limit)
    if "ok" in box:
        return box["ok"]
    if "err" in box:
        raise box["err"]
    r = box.get("resp")
    if r is not None:
        try:
            r.close()
        except Exception:  # noqa: BLE001
            pass
    raise TimeoutError(f"the search did not answer within {limit:g}s")


COOLDOWN_FIRST_S = 60.0
COOLDOWN_MAX_S = 600.0


def _cooldown_file():
    return paths.search_cooldown_file()


def _stamp() -> dict:
    try:
        d = json.loads(_cooldown_file().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def cooling(now: float | None = None) -> float:
    """Seconds left of the pause, 0.0 when searching may ask."""
    try:
        until = float(_stamp().get("until", 0.0))
    except (TypeError, ValueError):
        return 0.0
    left = until - (time.time() if now is None else now)
    return min(max(0.0, left), COOLDOWN_MAX_S)


def _cool(now: float | None = None) -> None:
    now = time.time() if now is None else now
    try:
        prev = float(_stamp().get("step", 0.0))
    except (TypeError, ValueError):
        prev = 0.0
    step = min(prev * 2, COOLDOWN_MAX_S) if prev else COOLDOWN_FIRST_S
    f = _cooldown_file()
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f"{f.name}.{os.getpid()}")
        tmp.write_text(json.dumps({"until": now + step, "step": step}))
        os.replace(tmp, f)
    except OSError:
        pass


def clear_cooldown() -> None:
    try:
        _cooldown_file().unlink()
    except OSError:
        pass


def cooling_note(left: float) -> str:
    return (
        f"rate-limited by the search engine — searching is paused for "
        f"another {int(left) + 1}s while the block on this machine's "
        f"address lifts. Other words will not help; fetch a likely source "
        f"directly meanwhile."
    )


# What a block leaves the model to do, and it is not this call again
BLOCKED_NOTE = (
    "rate-limited by the search engine — it is refusing this machine's "
    "address, not your query, so other words will not help. Searching "
    "pauses until the block lifts; fetch a likely source directly "
    "meanwhile."
)


def search(
    q: str, want: int = PER_PAGE, timeout: float = 20.0, _relaxed=False
):
    """(results, note)."""
    want = max(1, min(int(want or PER_PAGE), MAX_RESULTS))
    seen: set[str] = set()
    out: list[Result] = []
    left = cooling()
    if left:
        return [], cooling_note(left)
    try:
        body = _get(query_url(q), None, timeout)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            _cool()
            return [], BLOCKED_NOTE
        raise
    for _page in range(MAX_PAGES):
        if looks_blocked(body):
            _cool()
            return out, BLOCKED_NOTE
        if not _page:
            clear_cooldown()
        rows = parse(body)
        if not rows and not out:
            if genuinely_empty(body):
                # DuckDuckGo honoured the query and found
                # nothing
                bare = without_quotes(q)
                if not _relaxed and bare and bare != q:
                    sub, sub_note = search(bare, want, timeout, _relaxed=True)
                    if not sub and sub_note:
                        # A refusal of the bare query
                        # is the answer, not an empty
                        # web.
                        return [], sub_note
                    if sub:
                        return sub, (
                            f"no exact match for {q!r} — showing results "
                            f"for {bare!r} (drop the quotes unless you need "
                            f"the phrase verbatim)"
                        )
                # Honestly nothing, quotes or not. Empty with
                # no error note, which render says plainly
                # rather than as a failure.
                return [], ""
            return (
                [],
                "the results page could not be read — its layout changed",
            )
        fresh = [r for r in rows if r.url not in seen]
        for r in fresh:
            seen.add(r.url)
        out += fresh
        if len(out) >= want or not fresh:
            break
        fields = next_fields(body)
        if not fields:
            break
        body = _get("", fields, timeout)
    return out[:want], ""


def render(q: str, results: list, note: str, read: int = 0) -> str:
    """What the model reads."""
    if not results:
        if note:
            return f"error: {note} (searching for {q!r})"
        return f"nothing came back for {q!r}"
    lines = []
    if read and read > len(results):
        lines.append(
            f"{read} results read, {len(results)} shown by fit to the question"
        )
    if note:
        lines.append(note)
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r.title}")
        lines.append(f"   {r.url}")
        if r.snippet:
            lines.append(f"   {r.snippet}")
    return "\n".join(lines)
