"""What a failed request means, whether waiting will fix it, and the waiting."""

from __future__ import annotations

import json
import re
import socket
import ssl
from dataclasses import dataclass, field

# The curve, in seconds: two immediate retries, then a minute more each time,
# capped at five.
FIRST_DELAY = 1
IMMEDIATE = 2  # attempts before the long waits begin
STEP = 60
MAX_DELAY = 300

# A Retry-After longer than this is not a number to obey
MAX_RETRY_AFTER = 3600

MID_STREAM_TRIES = 3


@dataclass
class Verdict:
    """One failed request, classified."""

    kind: str
    retryable: bool
    headline: str = ""
    action: str = ""
    status: int = 0
    detail: str = ""
    retry_after: int = 0
    mid_stream: bool = field(default=False)
    # The tool name inside a gateway's alias-restore failure, as this
    # program knows it (the gateway's server component dropped).
    tool: str = ""
    plan: str = ""
    reset_in: int = 0
    body: str = ""

    def __str__(self) -> str:
        """What reaches the screen."""
        head = f"HTTP {self.status} from the provider" if self.status else ""
        parts = [p for p in (head, self.headline) if p]
        line = " — ".join(parts) if parts else "the request failed"
        if self.detail:
            line = f"{line}: {self.detail}"
        return f"{line}\n{self.action}" if self.action else line


class ApiError(RuntimeError):
    """Carries a Verdict past the layers that only know how to print."""

    def __init__(self, verdict: Verdict, partial: str = ""):
        super().__init__(str(verdict))
        self.verdict = verdict
        self.partial = partial

    def __str__(self) -> str:
        return str(self.verdict)


def delay_for(attempt: int, retry_after: int = 0) -> int:
    """Seconds to wait before attempt `attempt` + 1."""
    n = max(1, int(attempt))
    curve = (
        FIRST_DELAY
        if n <= IMMEDIATE
        else min(MAX_DELAY, STEP * (n - IMMEDIATE))
    )
    if 0 < retry_after <= MAX_RETRY_AFTER:
        return max(curve, int(retry_after))
    return curve


# 429 arrives for two unrelated reasons.
_EXHAUSTED = re.compile(
    r"insufficient[_ ]quota|exceeded your current quota|quota[_ ]exceeded"
    r"|credit balance|insufficient[_ ]credits|out of credits"
    r"|billing[_ ]hard[_ ]limit|payment required",
    re.I,
)

# The third kind of 429, and the one with a clock on it.
_COOLDOWN = re.compile(
    r"model[_ ]cooldown|usage[_ ]limit[_ ]reached|cooling down", re.I
)

# Where the wait is written when a provider bothers to say. Read out of the raw
# body rather than through json.loads.
_RESET_KEYS = re.compile(
    r'"(?:reset_seconds|resets_in_seconds|retry_after_seconds'
    r"|cooldown_seconds)\"\s*:\s*(\d+)"
)


def _reset_seconds(body: str) -> int:
    """How long the provider says it will be, or 0."""
    found = [int(m) for m in _RESET_KEYS.findall(str(body or ""))]
    return max(found) if found else 0


def _human_wait(seconds: int) -> str:
    """A wait a user can act on."""
    n = int(seconds)
    if n < 60:
        return f"{n}s"
    if n < 3600:
        return f"{n // 60}m"
    if n < 172_800:
        return f"{n // 3600}h{(n % 3600) // 60:02d}m"
    return f"{n // 86_400}d"


# status -> (kind, retryable, headline, action)
_TABLE: dict[int, tuple[str, bool, str, str]] = {
    400: (
        "bad_request",
        False,
        "the provider rejected the request as malformed",
        "",
    ),
    401: (
        "auth",
        False,
        "the API key was rejected",
        "/provider key — set a new one for this provider",
    ),
    402: (
        "billing",
        False,
        "this account is out of credit",
        "",
    ),
    403: (
        "forbidden",
        False,
        "this key may not use that model, or not from here",
        "/models — what this provider will serve you",
    ),
    404: (
        "not_found",
        False,
        "no such model at this base_url",
        "/models — the ids this provider answers to",
    ),
    408: ("server", True, "the provider timed out reading the request", ""),
    413: (
        "too_big",
        False,
        "the request body was refused as too large",
        "",
    ),
    422: (
        "bad_request",
        False,
        "the provider could not process the request as sent",
        "",
    ),
    429: ("rate", True, "rate limited", ""),
}


def _retry_after(headers) -> int:
    """Seconds from a Retry-After header, or 0."""
    if not headers:
        return 0
    try:
        raw = headers.get("Retry-After") or headers.get("retry-after") or ""
        return max(0, int(str(raw).strip()))
    except (AttributeError, TypeError, ValueError):
        return 0


_PLAN_WORD = re.compile(
    r"via provider ([a-z][a-z0-9-]{0,30})"
    r'|"provider"\s*:\s*"([a-z][a-z0-9-]{0,30})"'
)


def _plan_of(text: str) -> str:
    m = _PLAN_WORD.search(text)
    if m:
        return m.group(1) or m.group(2)
    if "usage_limit_reached" in text and '"plan_type"' in text:
        return "codex"
    return ""


def from_http(
    status: int, body: str = "", headers=None, raw: str = ""
) -> Verdict:
    code = int(status or 0)
    text = str(body or "")
    raw = str(raw or "")
    kind, retryable, headline, action = _TABLE.get(
        code,
        ("server", True, "the provider failed to answer", "")
        if code >= 500
        else ("bad_request", False, "the provider refused the request", ""),
    )
    wait = _retry_after(headers)
    if code == 429:
        reset = _reset_seconds(text)
        if _EXHAUSTED.search(text):
            kind, retryable = "quota", False
            headline = "this account's quota or credit is exhausted"
        elif reset > MAX_RETRY_AFTER or (
            (_COOLDOWN.search(text) or _COOLDOWN.search(raw)) and not reset
        ):
            # The number decides, and its absence decides the same
            # way: a cooldown of unknown length is not one to sit
            # through behind a spinner.
            kind, retryable = "cooldown", False
            clears = f", clearing in {_human_wait(reset)}" if reset else ""
            headline = f"the provider has this model in cooldown{clears}"
            action = "/model — another model or provider may still be served"
        elif 0 < reset <= MAX_RETRY_AFTER:
            wait = max(wait, reset)
    plan, reset_in, detail = "", 0, text.strip()
    if kind == "cooldown":
        plan = _plan_of(raw) or _plan_of(text)
    if plan:
        # A subscription plan's window, spent.
        reset_in = _reset_seconds(raw) or _reset_seconds(text) or wait
        headline = "the subscription's usage window is used up"
        if reset_in:
            headline += f"; it resets in {_human_wait(reset_in)}"
        detail = ""
    return Verdict(
        kind=kind,
        retryable=retryable,
        headline=headline,
        action=action,
        status=code,
        detail=detail,
        retry_after=wait,
        plan=plan,
        reset_in=reset_in,
        body=raw or text,
    )


def from_transport(exc: BaseException) -> Verdict:
    """Classify a failure with no HTTP response behind it."""
    e = getattr(exc, "reason", exc) or exc
    if isinstance(e, ConnectionRefusedError):
        # Nothing is listening. Since the harness stopped auto-loading
        # a model at startup, that is the ordinary state of the local
        # server rather than a fault.
        return Verdict(
            kind="refused",
            retryable=False,
            headline="nothing is listening at that address",
            action="/server start — or switch to a hosted provider",
            detail=str(exc),
        )
    if isinstance(e, socket.gaierror):
        return Verdict(
            kind="dns",
            retryable=True,
            headline="that host will not resolve",
            detail=str(e),
        )
    if isinstance(e, (TimeoutError, socket.timeout)):
        return Verdict(
            kind="timeout",
            retryable=True,
            headline="the provider stopped answering",
            detail=str(exc),
        )
    if isinstance(e, ssl.SSLError):
        return Verdict(
            kind="tls",
            retryable=True,
            headline="the secure connection failed",
            detail=str(e),
        )
    return Verdict(
        kind="transport",
        retryable=True,
        headline="the connection to the provider failed",
        detail=str(exc) or type(exc).__name__,
    )


def from_stream_error(obj) -> Verdict:
    """Classify an error object that arrived *inside* a 200 stream."""
    if isinstance(obj, dict):
        inner = obj.get("error") if isinstance(obj.get("error"), dict) else obj
        msg = str(inner.get("message") or inner.get("detail") or "").strip()
        raw = inner.get("code", inner.get("status"))
        try:
            code = int(str(raw).strip())
        except (TypeError, ValueError):
            code = 0
        if code >= 400:
            v = from_http(code, msg or json.dumps(inner)[:400])
            v.kind = v.kind if v.kind != "server" else "server"
            return v
        detail = msg or json.dumps(inner)[:400]
    else:
        detail = str(obj or "").strip()
    if _tool_routing_failure(detail):
        return Verdict(
            kind="stream_error",
            retryable=False,
            headline=(
                "the provider could not map a tool name back to yours — its "
                "own routing, not your call"
            ),
            detail=detail,
            action=(
                "the call was well-formed; a gateway that renames tools to "
                "its own scheme failed to reverse the rename. Re-sending the "
                "identical call will fail the same way — try a differently "
                "named tool, or switch provider"
            ),
            tool=alias_tool(detail),
        )
    return Verdict(
        kind="stream_error",
        retryable=False,
        headline="the provider reported an error mid-stream",
        detail=detail,
    )


_TOOL_ROUTING = re.compile(
    r"(restore|rewrite)\b.*\btool\b.*\balias"
    r"|no unique request-local match"
    r"|tool name from (the )?(streaming )?response",
    re.I | re.S,
)


def _tool_routing_failure(detail: str) -> bool:
    return bool(_TOOL_ROUTING.search(str(detail or "")))


# A 400 that is about the thinking control, not the conversation.
_EFFORT_REFUSED = re.compile(
    r"reasoning_effort"
    r"|output_config\.effort"
    r"|thinking\.type\.(disabled|enabled|adaptive)"
    r'|\\?"thinking\\?"\s*:\s*\{\s*\\?"type',
    re.I,
)


def refused_effort(detail: str) -> bool:
    """Did the provider refuse the thinking level rather than the request?"""
    return bool(_EFFORT_REFUSED.search(str(detail or "")))


_ALIAS = re.compile(r"mcp__(\w+)")


def alias_tool(detail: str) -> str:
    """The tool the model named, out of the gateway's alias."""
    m = _ALIAS.search(str(detail or ""))
    if not m:
        return ""
    _server, sep, tool = m.group(1).partition("__")
    return tool if sep else ""


def run_with_retry(
    call,
    *,
    wait=None,
    rewind=None,
    announce=None,
    stopped=None,
):
    """Run `call()`, waiting and trying again while waiting can help."""
    attempt = 0
    drops = 0
    while True:
        attempt += 1
        try:
            return call(), attempt
        except ApiError as e:
            v = e.verdict
            # Consecutive, not total.
            drops = drops + 1 if v.mid_stream else 0
            if not v.retryable:
                raise
            if v.mid_stream and drops >= MID_STREAM_TRIES:
                raise
            if stopped is not None and stopped():
                raise
            delay = delay_for(attempt, v.retry_after)
            if announce is not None:
                announce(attempt, delay, v)
            if rewind is not None:
                rewind()
            if wait is not None and wait(delay):
                raise  # interrupted mid-wait


EMPTY_LIMIT = 3

_empty_streak = 0
_empty_spent = 0


def note_empty(completion_tokens: int = 0) -> int:
    """Returns the run."""
    global _empty_streak, _empty_spent
    _empty_streak += 1
    _empty_spent += max(0, int(completion_tokens or 0))
    return _empty_streak


def note_answered() -> None:
    """A reply arrived."""
    global _empty_streak, _empty_spent
    _empty_streak = 0
    _empty_spent = 0


def empty_streak() -> int:
    return _empty_streak


def stop_retrying(counting: int = 0) -> bool:
    """Whether the harness should stop asking again on its own."""
    return _empty_streak + max(0, int(counting)) >= EMPTY_LIMIT


def empty_note() -> str:
    """What to say when the run reaches the limit."""
    if not stop_retrying():
        return ""
    spent = f", {_empty_spent:,} output tokens" if _empty_spent else ""
    return (
        f"{_empty_streak} empty replies in a row{spent} — not retrying "
        f"again on my own. Each one is a request that succeeded and "
        f"returned nothing, so waiting will not help: this is the model "
        f"or the endpoint. /provider use <other> or /model to change it, "
        f"or send another message to try again anyway."
    )


def user_stop() -> Verdict:
    """Esc."""
    return Verdict(
        kind="user_stop",
        retryable=False,
        headline="stopped",
    )
