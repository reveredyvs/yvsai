"""A subscription's limits: how much of each plan's 5-hour and weekly windows
is used, read where they are already kept.
"""

from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime

# A vendor's usage page, asked at most this often an account.
FLOOR = 300
# After a 429 from it: this long, doubling to the ceiling.
BACKOFF = 900
BACKOFF_MAX = 7200
# The record itself is a loopback read, still not one for every turn.
READ_EVERY = 30
# How long a call to the proxy may take: a usage page is a round trip to the
# vendor through it, not a loopback answer.
ASK_WAIT = 10
STALE = 900
WARN_AT = (80, 95)
# A window this full is spent.
SPENT = 99.5

# The plans the user bought, by the word the proxy files the account under.
# Anything else by its own word.
PLAN_NAMES = {
    "codex": "ChatGPT",
    "claude": "Claude",
    "antigravity": "Google",
    "gemini": "Google",
    "gemini-cli": "Google",
    "vertex": "Google",
    "aistudio": "Google",
    "xai": "Grok",
    "grok": "Grok",
    "kimi": "Kimi",
    "devin": "Devin",
    "meta": "Meta",
}

# The two whose limits can be read.
REPORTS = ("claude", "codex")

# A model's `owned_by` on the proxy's list, to the account that serves it.
OWNERS = {
    "openai": "codex",
    "anthropic": "claude",
    "google": "antigravity",
    "xai": "xai",
    "moonshot": "kimi",
    "cognition": "devin",
    "meta": "meta",
}

CODEX_USAGE = "https://chatgpt.com/backend-api/wham/usage"
CLAUDE_USAGE = "https://api.anthropic.com/api/oauth/usage"

FIVE_HOURS = 5 * 3600
WEEK = 7 * 86400


@dataclass(frozen=True)
class Window:
    """One limit of a plan: how long it is, how much of it is used (a percent,
    None where nobody said), when it starts again (seconds since the epoch,
    None where nobody said)."""

    span: int
    used: float | None
    resets: float | None = None
    reached: bool = False

    @property
    def label(self) -> str:
        if abs(self.span - FIVE_HOURS) <= 600:
            return "5-hour"
        if abs(self.span - WEEK) <= 86400:
            return "Weekly"
        if self.span < 2 * 86400:
            return f"{max(1, round(self.span / 3600))}-hour"
        return f"{round(self.span / 86400)}-day"

    @property
    def short(self) -> str:
        if abs(self.span - FIVE_HOURS) <= 600:
            return "5h"
        if abs(self.span - WEEK) <= 86400:
            return "wk"
        if self.span < 2 * 86400:
            return f"{max(1, round(self.span / 3600))}h"
        return f"{round(self.span / 86400)}d"

    @property
    def spent(self) -> bool:
        return self.reached or (self.used is not None and self.used >= SPENT)


@dataclass
class Plan:
    """A signed-in account and what is known of its windows."""

    provider: str
    who: str = ""
    index: str = ""  # the proxy's auth_index, for api-call
    account: str = ""
    windows: list[Window] = field(default_factory=list)
    observed: float | None = None
    source: str = ""  # "record" or "vendor"
    asked: float = 0.0
    hold: float = 0.0
    held: int = 0  # how many 429s in a row
    failed: str = ""

    @property
    def name(self) -> str:
        return plan_name(self.provider)

    @property
    def reports(self) -> bool:
        return self.provider in REPORTS


def plan_name(provider: str) -> str:
    word = str(provider or "").strip().lower()
    return f"{PLAN_NAMES.get(word, word or 'subscription')} plan"


# -- reading what was said -------------------------------------------------


def _num(v) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        n = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _epoch(v) -> float | None:
    """Seconds since the epoch, from a number or an ISO time (Go writes nine
    digits of a second, which Python 3.11 and later read)."""
    n = _num(v)
    if n is not None:
        # Milliseconds, defensively: no reset is in the year 50,000.
        return n / 1000 if n > 1e11 else n
    if not isinstance(v, str) or not v.strip():
        return None
    s = v.strip().replace("Z", "+00:00")
    if "." in s:
        # Go's nanoseconds, cut to the microseconds Python reads.
        head, _, rest = s.partition(".")
        n = 0
        while n < len(rest) and rest[n].isdigit():
            n += 1
        digits, zone = rest[:n], rest[n:]
        s = f"{head}.{digits[:6]}{zone}"
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    if d.tzinfo is None:
        return None
    return d.timestamp()


def _live(ws: list[Window], now: float) -> list[Window]:
    """The windows still running: one whose reset has passed says nothing of
    the window that followed it."""
    return [w for w in ws if w.resets is None or w.resets > now]


def _signals(record) -> tuple[dict, float | None]:
    if not isinstance(record, dict):
        return {}, None
    sig = record.get("signals")
    if not isinstance(sig, dict):
        return {}, None
    clean = {
        str(k).strip().lower(): str(v).strip()
        for k, v in sig.items()
        if isinstance(v, (str, int, float))
    }
    return clean, _epoch(record.get("observed_at"))


def from_record(provider: str, record, now: float):
    """`([], None)` for a record that states none."""
    sig, seen = _signals(record)
    if not sig:
        return [], seen
    word = str(provider or "").lower()
    if word == "claude":
        ws = _claude_record(sig)
    elif word == "codex":
        ws = _codex_record(sig, seen if seen is not None else now)
    else:
        ws = []
    return _live(ws, now), seen


def _claude_record(sig: dict) -> list[Window]:
    out = []
    for tag, span in (("5h", FIVE_HOURS), ("7d", WEEK)):
        pre = f"anthropic-ratelimit-unified-{tag}-"
        used = _num(sig.get(pre + "utilization"))
        status = sig.get(pre + "status", "").lower()
        if used is None and status != "rejected":
            continue
        if used is not None and used <= 1.0:
            used *= 100.0
        out.append(
            Window(
                span,
                used,
                _epoch(sig.get(pre + "reset")),
                reached=status == "rejected",
            )
        )
    return out


def _codex_record(sig: dict, seen: float) -> list[Window]:
    out = []
    for slot in ("primary", "secondary"):
        pre = f"x-codex-{slot}-"
        used = _num(sig.get(pre + "used-percent"))
        minutes = _num(sig.get(pre + "window-minutes"))
        if used is None or minutes is None or minutes <= 0:
            continue
        resets = _epoch(sig.get(pre + "reset-at"))
        if resets is None:
            after = _num(sig.get(pre + "reset-after-seconds"))
            resets = seen + after if after is not None else None
        reached = sig.get(pre + "limit-reached", "").lower() == "true"
        out.append(Window(int(minutes * 60), used, resets, reached))
    return out


def from_codex_usage(body, now: float) -> list[Window]:
    if not isinstance(body, dict):
        return []
    rl = body.get("rate_limit")
    if not isinstance(rl, dict):
        return []
    spent = rl.get("limit_reached") is True
    out = []
    for slot in ("primary_window", "secondary_window"):
        w = rl.get(slot)
        if not isinstance(w, dict):
            continue
        used = _num(w.get("used_percent"))
        span = _num(w.get("limit_window_seconds"))
        if used is None or span is None or span <= 0:
            continue
        resets = _epoch(w.get("reset_at"))
        if resets is None:
            after = _num(w.get("reset_after_seconds"))
            resets = now + after if after is not None else None
        out.append(Window(int(span), used, resets, spent and used >= SPENT))
    return _live(out, now)


def from_claude_usage(body, now: float) -> list[Window]:
    """A window it leaves out is not known, never zero."""
    if not isinstance(body, dict):
        return []
    out = []
    for key, span in (("five_hour", FIVE_HOURS), ("seven_day", WEEK)):
        w = body.get(key)
        if not isinstance(w, dict):
            continue
        used = _num(w.get("utilization"))
        if used is None:
            continue
        out.append(Window(span, used, _epoch(w.get("resets_at"))))
    return _live(out, now)


# -- words -----------------------------------------------------------------


def at(when: float, now: float) -> str:
    """A time on the user's clock: `16:20` today, `Thu 09:00` this week, and
    with its date further off."""
    t = time.localtime(when)
    n = time.localtime(now)
    clock = time.strftime("%H:%M", t)
    if t.tm_year == n.tm_year and t.tm_yday == n.tm_yday:
        return clock
    if when - now < 6 * 86400:
        return f"{time.strftime('%a', t)} {clock}"
    day, month = time.strftime("%a", t), time.strftime("%b", t)
    return f"{day} {t.tm_mday} {month} {clock}"


def until(seconds: float) -> str:
    """How long, in words a user reads at a glance: `3 h 20 min`."""
    n = max(0, int(seconds))
    if n < 60:
        return "under a minute"
    if n < 3600:
        return f"{n // 60} min"
    if n < 2 * 86400:
        h, m = n // 3600, (n % 3600) // 60
        return f"{h} h {m} min" if m else f"{h} h"
    d, h = n // 86400, (n % 86400) // 3600
    return f"{d} days {h} h" if h else f"{d} days"


def bar(used: float, cells: int = 16) -> str:
    share = min(1.0, max(0.0, float(used) / 100.0))
    full = int(round(share * cells))
    return "█" * full + "░" * (cells - full)


def _window_line(w: Window, now: float) -> str:
    used = w.used if w.used is not None else (100.0 if w.reached else None)
    if used is None:
        return f"  {w.label:<8} not known"
    line = f"  {w.label:<8} {bar(used)} {round(used):>3}%"
    if w.resets:
        line += f"  resets {at(w.resets, now)}"
    return line


def lines(plans, now: float) -> list[str]:
    """`/usage`'s words: a block a plan, the plans whose limits can be read
    first, a row a window."""
    out: list[str] = []
    order = sorted(
        plans or (), key=lambda p: (not p.reports, p.name.lower(), p.who)
    )
    for p in order:
        head = f"{p.name} · {p.who}" if p.who else p.name
        if not p.reports:
            out.append(f"{head}   limits not reported by this plan")
            continue
        if p.windows and p.observed and now - p.observed > STALE:
            head += f" · as of {at(p.observed, now)}"
        out.append(head)
        if not p.windows:
            out.append(
                "  not known yet" + (f" — {p.failed}" if p.failed else "")
            )
            continue
        out.extend(_window_line(w, now) for w in p.windows)
    return out


_NOTHING = {
    "none": "No subscription is set up here.",
    "stopped": "The subscription is not running, so no plan's limits can "
    "be read.",
    "nobody": "No plan is signed in to the subscription.",
    "silent": "The subscription did not answer, so no plan's limits can "
    "be read.",
}


def nothing(state: str) -> list[str]:
    """What `/usage` says with no plan to show, and where to go."""
    first = _NOTHING.get(state, _NOTHING["none"])
    if state == "silent":
        return [first, "/subscription to see what it is doing."]
    return [first, "/subscription to sign in to a plan."]


def why_empty(store, mgr, installed: bool) -> str:
    if mgr is not None and store.error:
        return "silent"
    if store.listed:
        return "nobody"
    if mgr is None:
        return "stopped" if installed else "none"
    return "nobody"


# -- what is known, and asking for more -----------------------------------


def _who(f: dict) -> str:
    for k in ("email", "label", "account", "name"):
        v = f.get(k)
        if isinstance(v, str) and v.strip():
            return " ".join(v.split())
    return ""


def _key(f: dict) -> str:
    for k in ("auth_index", "id", "name"):
        v = f.get(k)
        if isinstance(v, (str, int)) and str(v).strip():
            return str(v).strip()
    return ""


def _account_id(f: dict) -> str:
    tok = f.get("id_token")
    if isinstance(tok, dict):
        v = tok.get("chatgpt_account_id")
        if isinstance(v, str):
            return v.strip()
    return ""


def _usage_request(plan: Plan) -> tuple[str, dict] | None:
    """The vendor's usage page and the headers it wants, `$TOKEN$` for the
    proxy to fill in."""
    if plan.provider == "codex":
        header = {"Authorization": "Bearer $TOKEN$"}
        if plan.account:
            header["chatgpt-account-id"] = plan.account
        header["User-Agent"] = "codex-cli"
        return CODEX_USAGE, header
    if plan.provider == "claude":
        return CLAUDE_USAGE, {
            "Authorization": "Bearer $TOKEN$",
            "anthropic-beta": "oauth-2025-04-20",
            "Accept": "application/json",
        }
    return None


def _retry_after(headers: dict) -> int:
    for k, v in (headers or {}).items():
        if str(k).lower() == "retry-after":
            n = _num(v)
            if n is not None and n > 0:
                return int(n)
    return 0


class Limits:
    """What this process knows of every signed-in plan, in memory, read by the
    bar, `/usage` and the warning rows; filled by `refresh` on a thread of its
    own (`kick`)."""

    def __init__(self) -> None:
        self._plans: dict[str, Plan] = {}
        self._lock = threading.Lock()
        self._busy = threading.Lock()
        self.read_at = 0.0
        # None until a list has come back: "nobody signed in" and "not
        # asked yet" are two sentences.
        self.listed: bool | None = None
        self.error = ""
        self._told: dict = {}

    def plans(self) -> list[Plan]:
        with self._lock:
            return [replace(p) for p in self._plans.values()]

    def refresh(self, mgr, now: float | None = None, force=False) -> bool:
        """Read the proxy's record and, for an account it says nothing of, the
        vendor's usage page."""
        now = time.time() if now is None else now
        if mgr is None:
            return False
        if not force and now - self.read_at < READ_EVERY:
            return True
        # One refresh at a time: two would both find a vendor due.
        if not self._busy.acquire(blocking=False):
            return True
        try:
            return self._refresh(mgr, now)
        finally:
            self._busy.release()

    def _refresh(self, mgr, now: float) -> bool:
        try:
            files = mgr.accounts()
        except Exception as e:  # noqa: BLE001
            self.error = str(e) or type(e).__name__
            return False
        self.read_at = now
        self.error = ""
        with self._lock:
            old = dict(self._plans)
        fresh: dict[str, Plan] = {}
        for f in files:
            if not isinstance(f, dict) or f.get("disabled") is True:
                continue
            key = _key(f)
            provider = str(f.get("provider") or f.get("type") or "").lower()
            if not key or not provider:
                continue
            prev = old.get(key)
            plan = Plan(
                provider=provider,
                who=_who(f),
                index=str(f.get("auth_index") or ""),
                account=_account_id(f),
            )
            if prev is not None and prev.provider == provider:
                plan = replace(
                    prev, who=plan.who, index=plan.index, account=plan.account
                )
            ws, seen = from_record(provider, f.get("quota"), now)
            if ws:
                plan.windows, plan.observed, plan.source = ws, seen, "record"
            elif plan.source == "vendor":
                plan.windows = _live(plan.windows, now)
            else:
                plan.windows, plan.observed, plan.source = [], None, ""
            if not ws and plan.reports and self._due(plan, now):
                self._ask(mgr, plan, now)
            fresh[key] = plan
        with self._lock:
            self._plans = fresh
            self.listed = True
        return True

    @staticmethod
    def _due(plan: Plan, now: float) -> bool:
        return now - plan.asked >= FLOOR and now >= plan.hold

    @staticmethod
    def _ask(mgr, plan: Plan, now: float) -> None:
        req = _usage_request(plan)
        if req is None or not plan.index:
            return
        url, header = req
        plan.asked = now
        try:
            code, headers, body = mgr.api_call(plan.index, "GET", url, header)
        except Exception as e:  # noqa: BLE001
            plan.failed = str(e) or type(e).__name__
            return
        if code == 429:
            plan.held += 1
            wait = _retry_after(headers) or min(
                BACKOFF_MAX, BACKOFF * 2 ** (plan.held - 1)
            )
            plan.hold = now + wait
            plan.failed = "asked too often; asking again later"
            return
        if code != 200:
            plan.failed = f"its usage page answered {code}"
            return
        plan.held = 0
        try:
            data = json.loads(body)
        except ValueError:
            plan.failed = "its usage page answered in no form this reads"
            return
        read = (
            from_codex_usage if plan.provider == "codex" else from_claude_usage
        )
        ws = read(data, now)
        plan.failed = "" if ws else "its usage page stated no limits"
        if ws:
            plan.windows, plan.observed, plan.source = ws, now, "vendor"

    def warnings(self, now: float | None = None) -> list[tuple[str, str]]:
        now = time.time() if now is None else now
        with self._lock:
            return self._due_rows(now)

    def _due_rows(self, now: float) -> list[tuple[str, str]]:
        out = []
        for key, plan in self._plans.items():
            for w in plan.windows:
                if w.used is None:
                    continue
                past = [t for t in WARN_AT if w.used >= t]
                if not past:
                    continue
                top = past[-1]
                mark = (key, w.span, top)
                told = self._told.get(mark)
                fresh = (
                    told is None or (w.resets or 0) > (told or 0) + w.span / 2
                )
                if not fresh:
                    continue
                for t in past:
                    self._told[(key, w.span, t)] = w.resets or 0
                tail = f"resets {at(w.resets, now)}" if w.resets else ""
                out.append(
                    (f"{plan.name} · {w.label} {round(w.used)}% used", tail)
                )
        return out

    def status(self, provider: str) -> tuple[str, float]:
        """The field under the composer for the account in use, `5h 52% · wk
        71%`, and the fullest of them, for its colour."""
        with self._lock:
            mine = [p for p in self._plans.values() if p.provider == provider]
        mine = [p for p in mine if any(w.used is not None for w in p.windows)]
        if not mine:
            return "", 0.0
        plan = max(mine, key=lambda p: p.observed or 0)
        ws = sorted(
            (w for w in plan.windows if w.used is not None),
            key=lambda w: w.span,
        )
        text = " · ".join(f"{w.short} {round(w.used)}%" for w in ws)
        return text, max(w.used for w in ws)


STORE = Limits()


# -- a spent window, told to the user ------------------------------------

AFTER = "/model to keep going on another model or provider."


# A refusal's reset and a window's, this close, are the same moment.
SAME_RESET = 120


def _spent_window(plans, provider: str, ends: float = 0) -> Window | None:
    """The window a plan's record says is spent, the fullest where it says
    several, of the newest reading of that plan's accounts."""
    mine = [p for p in plans or () if p.provider == provider and p.windows]
    mine.sort(key=lambda p: p.observed or 0, reverse=True)
    for p in mine:
        spent = [w for w in p.windows if w.spent]
        if spent:
            return max(spent, key=lambda w: (w.used or 0, w.span))
    if ends:
        for p in mine:
            near = [
                w
                for w in p.windows
                if w.resets and abs(w.resets - ends) <= SAME_RESET
            ]
            if len(near) == 1:
                return near[0]
    return None


def said(verdict, now: float, plans) -> str | None:
    """The user's three lines for a plan's spent window, or None for any other
    failure: whose plan, which limit, when it starts again, and the one move
    there is."""
    if verdict is None or not getattr(verdict, "plan", ""):
        return None
    provider = verdict.plan
    left = int(getattr(verdict, "reset_in", 0) or 0)
    win = _spent_window(plans, provider, now + left if left > 0 else 0)
    what = f"{win.label.lower()} limit" if win else "usage limit"
    lines = [f"Your {plan_name(provider)}'s {what} is used up."]
    if not left and win is not None and win.resets:
        left = int(win.resets - now)
    if left > 0:
        lines.append(f"It resets at {at(now + left, now)}, in {until(left)}.")
    else:
        lines.append("It did not say when it resets.")
    lines.append(AFTER)
    return "\n".join(lines)


# -- the account in use, and the only proxy asked ----------------------------


def in_use(remote) -> str:
    """The account the built-in subscription serves the model in use with:
    `codex`, `claude`, or ""."""
    if remote is None:
        return ""
    try:
        from yvsai.core import cliproxy

        if not cliproxy.is_managed(remote):
            return ""
    except Exception:  # noqa: BLE001
        return ""
    model = str(getattr(remote, "model", "") or "")
    info = getattr(remote, "info", None) or {}
    owner = ""
    if isinstance(info, dict) and isinstance(info.get(model), dict):
        owner = str(info[model].get("owner") or "").lower()
    if owner in OWNERS:
        return OWNERS[owner]
    low = model.lower()
    if low.startswith("claude"):
        return "claude"
    if low.startswith(("gpt", "o3", "o4")) or "codex" in low:
        return "codex"
    return ""


def managed():
    """The proxy's management API, or None: only the proxy this program
    installed, listening on its port and held by its own program
    (`cliproxy.check_holder`, off the kernel), with its password already kept.
    """
    try:
        from yvsai.backend import providers as prov
        from yvsai.core import cliproxy as cp

        if cp.installed() is None:
            return None
        if not cp._listeners(cp.PORT):
            return None
        if cp.check_holder():
            return None
        pw = prov.secrets.get(cp.MANAGE_KEY) or ""
        if not pw:
            return None
        return cp.Manager(cp.origin(), pw, timeout=ASK_WAIT)
    except Exception:  # noqa: BLE001
        return None


def kick(store: Limits | None = None, then=None, get=managed, force=False):
    """Refresh `store` on a thread of its own and call `then` when done,
    whether or not anything was read."""
    st = STORE if store is None else store

    def work() -> None:
        try:
            st.refresh(get(), force=force)
        except Exception:  # noqa: BLE001
            pass
        if then is not None:
            try:
                then()
            except Exception:  # noqa: BLE001
                pass

    t = threading.Thread(target=work, daemon=True, name="plan-limits")
    t.start()
    return t
