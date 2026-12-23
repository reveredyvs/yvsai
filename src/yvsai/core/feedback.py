"""Feedback: the report a user sends, the ticket it gets, the replies."""

from __future__ import annotations

import contextlib
import json
import os
import platform
import re
import threading
import time
from dataclasses import dataclass, field

from yvsai import paths
from yvsai.core.security.findings import RULES, SEVERITIES, SOURCES

# The user's words, in characters. Refused past it rather than cut: a report
# that loses its end without saying so is worse than one asked to be shorter.
BODY_MAX = 20_000
# What the trace's tail and the doctor's report may take of it, in characters,
# and the rows the trace is read from.
TRACE_CHARS = 20_000
TRACE_ROWS = 400
TRACE_READ = 512 * 1024
DOCTOR_CHARS = 12_000
FIELD_CHARS = 300
REPLY_MAX = 8_000
REPLY_DEADLINE_S = 10.0
REPLY_ASKERS = 6
_MARGIN = 2_000
# A ticket's thread as this machine keeps it
MESSAGES_KEPT = 50
THREAD_CHARS = 40_000
_SCAN = 200
# The four states the server gives a ticket, and the version a fix is in.
STATUSES = frozenset({"open", "need-info", "fixed", "wont-fix"})
_FIXED_IN = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}")
_SIDES = ("us", "you")
_KEPT = frozenset(
    {"tool", "finish", "where", "think", "route", "mode", "verb", "kind_"}
)
_NUMBERS = frozenset(
    {
        "elapsed",
        "ok",
        "n",
        "tokens",
        "exit",
        "count",
        "code",
        "status",
        "round",
        "rounds",
        "calls",
        "prompt",
        "completion",
        "cached",
        "reasoning",
        "ms",
        "chars",
        "bytes",
        "lines",
        "rows",
        "ttft",
        "attempt",
        "gated",
        "duplicate",
        "failed",
        "denied",
        "depth",
    }
)
_REDACTED = frozenset({"args", "result", "exc", "error"})
_WORDS = {
    "severity": frozenset(SEVERITIES),
    "source": SOURCES,
    "rule": RULES,
}
_HEX64 = re.compile(r"[0-9a-f]{64}")

# The server's refusals, in this program's words. Nothing the server says
# reaches the screen or the model as text.
_WHY = {
    "rate": "this install has sent 50 reports today — try again tomorrow",
    "size": "the report is larger than the server takes",
    "shape": "the server could not read the report",
    "server": "the server failed to file it — try again later",
    "install": "the server did not take this install's id",
}
NO_ANSWER = (
    "no answer from the server — it may have been filed; sending the "
    "same words again returns the same ticket"
)

_lock = threading.RLock()
_LAST: dict[str, int] = {}


@dataclass(frozen=True)
class Report:
    """Exactly what will be sent and shown."""

    source: str
    body: str
    attachments: dict = field(default_factory=dict)

    def wire(self) -> dict:
        return {
            "source": self.source,
            "body": self.body,
            "attachments": dict(self.attachments),
        }

    def without_trace(self) -> Report:
        rest = {k: v for k, v in self.attachments.items() if k != "trace"}
        return Report(self.source, self.body, rest)

    def text(self) -> str:
        return render(self)


@dataclass(frozen=True)
class Ticket:
    number: int
    duplicate: bool = False
    kept: bool = True


# Each attachment's heading on the card, in its order there.
_HEADS = (
    ("about", "this install"),
    ("settings", "settings changed from their defaults"),
    ("doctor", "the doctor's quick check"),
    ("failures", "failures this install reported in the last 7 days"),
    ("trace", "this session's trace, newest last"),
)


def render(report: Report) -> str:
    """The card: what goes, byte for byte, under headings of its own."""
    from yvsai.core.report import send

    who = send._who("feedback")
    out = [
        report.body,
        "",
        "── sent with it ──",
        f"install {who['install']} (random, made on this machine) · "
        f"yvsai {who['version']} · {who['os']} {who['arch']}",
    ]
    for key, head in _HEADS:
        if key in report.attachments:
            out += ["", f"── {head} ──", report.attachments[key]]
    for key in sorted(set(report.attachments) - {k for k, _ in _HEADS}):
        out += ["", f"── {key} ──", report.attachments[key]]
    return "\n".join(out)


def _clean(text: str) -> str:
    """Escapes and control characters out, lines kept."""
    from yvsai.core.agentboard import clean

    return clean(str(text or ""), one_line=False)


def _norm(body: str) -> str:
    """The server's own reading of "the same words": trimmed, with every run of
    whitespace one space."""
    return re.sub(r"\s+", " ", str(body or "").strip())


_SESSION = re.compile(r"[0-9a-f]{8}[0-9a-f-]{0,56}")


def _about(app=None) -> str:
    """The provider and the model are telemetry's labels (`provider_labels`),
    an allowlist, so a provider the user added reads `custom` and a model is
    named only where it is a public one."""
    from yvsai import __version__

    build = "compiled" if paths.is_compiled() else "from source"
    lines = [
        f"yvsai {__version__} · {platform.system().lower()} "
        f"{platform.machine()} · python {platform.python_version()} · "
        f"{build}"
    ]
    if app is not None and hasattr(app, "remote"):
        try:
            from yvsai.core import telemetry

            prov, model = telemetry.provider_labels(app.remote)
            lines.append(f"provider {_line(prov)} · model {_line(model)}")
        except Exception:  # noqa: BLE001
            pass
    sid = paths.current_session()
    if _SESSION.fullmatch(sid or ""):
        lines.append(f"session {sid[:8]}")
    return "\n".join(lines)


FAILURES_DAYS = 7
FAILURES_CHARS = 6_000
_FAILURE_KIND = re.compile(r"[a-z][a-z0-9_.:-]{0,59}")
_SENT_VERSION = re.compile(r"[0-9A-Za-z.+-]{1,40}")


_FRACTION = re.compile(r"(T[0-9:]+)\.([0-9]{1,6})[0-9]*")


def _when(raw):
    """An ISO time as an aware datetime, or None."""
    from datetime import datetime

    if not isinstance(raw, str) or len(raw) > 40:
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    s = _FRACTION.sub(lambda m: f"{m[1]}.{m[2].ljust(6, '0')}", s, count=1)
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo is not None else d.astimezone()


def _failures() -> str | None:
    """This install's sent failure signatures of the last `FAILURES_DAYS`,
    newest first, one a line, or None."""
    from datetime import datetime, timedelta, timezone

    try:
        data = json.loads(
            (paths.telemetry_dir() / "sent-failures.json").read_text()
        )
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    now = datetime.now(timezone.utc)
    rows = []
    for sig, rec in list(data.items())[:1_000]:
        if not isinstance(sig, str) or not 1 <= len(sig) <= 300:
            continue
        if not isinstance(rec, dict):
            continue
        kind = rec.get("kind")
        if not isinstance(kind, str) or not _FAILURE_KIND.fullmatch(kind):
            continue
        last = _when(rec.get("last"))
        if last is None or not (
            now - timedelta(days=FAILURES_DAYS) <= last <= now + timedelta(1)
        ):
            continue
        ver = rec.get("version")
        ver = (
            ver
            if isinstance(ver, str) and _SENT_VERSION.fullmatch(ver)
            else "?"
        )
        when = last.astimezone().strftime("%Y-%m-%d %H:%M")
        rows.append((last, f"{when} · yvsai {ver} · {_line(sig)}"))
    if not rows:
        return None
    rows.sort(key=lambda r: r[0], reverse=True)
    kept: list[str] = []
    used = 0
    for _, line in rows:
        if used + len(line) + 1 > FAILURES_CHARS:
            break
        kept.append(line)
        used += len(line) + 1
    return _redacted("\n".join(kept), FAILURES_CHARS) or None


def _settings(app=None) -> str:
    from yvsai.core import params

    s = getattr(app, "settings", None)
    if not isinstance(s, dict):
        try:
            from yvsai.store.settings import load_settings

            s = load_settings()
        except Exception:  # noqa: BLE001
            s = {}
    lines = []
    for name in sorted(params.ALL):
        if name not in s:
            continue
        p, v = params.ALL[name], s[name]
        if v == p.default:
            continue
        if p.choices and v in p.choices:
            lines.append(f"{name} = {v}")
        else:
            lines.append(name)
    return "\n".join(lines) or "(every setting is at its default)"


def _redacted(text: str, keep: int) -> str:
    """`redact.redact`, cleaned, held to `keep` characters."""
    from yvsai.core.report import redact

    return _clean(redact.redact(text[: keep + _MARGIN]))[:keep]


def _doctor() -> str:
    try:
        from yvsai.core import doctor
    except Exception:  # noqa: BLE001
        return "the check is not available in this build"
    try:
        got = doctor.report(quick=True)
    except Exception as e:  # noqa: BLE001
        return f"the check failed: {type(e).__name__}"
    return _redacted(str(got or ""), DOCTOR_CHARS) or (
        "(the check said nothing)"
    )


def _known_tools(app=None) -> frozenset:
    """Every tool name this program has registered: the built-ins, and what the
    app's registry holds, loaded or parked."""
    names: set = set()
    try:
        from yvsai.tools.builtin import BUILTIN_TOOLS

        names |= {t.name for t in BUILTIN_TOOLS}
    except Exception:  # noqa: BLE001
        pass
    reg = getattr(app, "registry", None)
    for part in ("tools", "parked", "deferred"):
        got = getattr(reg, part, None)
        if isinstance(got, dict):
            names |= {n for n in got if isinstance(n, str)}
    return frozenset(names)


def _row(rec: dict, tools: frozenset = frozenset()) -> str | None:
    """One trace row by the allowlist, as one line of JSON."""
    if not isinstance(rec, dict) or not isinstance(rec.get("kind"), str):
        return None
    out: dict = {}
    t = rec.get("t")
    if isinstance(t, (int, float)) and not isinstance(t, bool):
        out["t"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
    out["kind"] = _clean(rec["kind"])[:60]
    for k, v in rec.items():
        if k in ("t", "kind", "s"):
            continue
        if isinstance(v, (bool, int, float)):
            if k in _NUMBERS:
                out[k] = v
        elif k == "tool" and isinstance(v, str):
            out[k] = v if v in tools else "custom"
        elif k in _WORDS:
            if isinstance(v, str) and v in _WORDS[k]:
                out[k] = v
        elif k in _KEPT and isinstance(v, str):
            out[k] = _clean(v)[:60]
        elif k in _REDACTED and v is not None:
            if k == "exc" and isinstance(v, str):
                word = re.split(r"[:\s(]", v.strip(), maxsplit=1)[0]
                out["error"] = _redacted(word, 60)
            # Not ASCII-escaped: `/home/jos\u00e9` is a home the
            # redaction cannot see, and the card would show the
            # escape.
            raw = (
                v
                if isinstance(v, str)
                else json.dumps(v, default=str, ensure_ascii=False)
            )
            out[k] = _redacted(raw, FIELD_CHARS)
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def _trace(app=None) -> str:
    """The session trace's tail by the allowlist, newest last, held to
    `TRACE_CHARS`."""
    tools = _known_tools(app)
    f = paths.session_trace_file()
    try:
        with open(f, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - TRACE_READ))
            raw = fh.read().decode("utf-8", "replace")
    except OSError:
        return "(this session has no trace yet)"
    lines = raw.splitlines()
    if size > TRACE_READ and lines:
        lines = lines[1:]  # the first is cut mid-row
    kept: list[str] = []
    used = 0
    for line in reversed(lines[-TRACE_ROWS:]):
        try:
            got = _row(json.loads(line), tools)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if got is None:
            continue
        if used + len(got) + 1 > TRACE_CHARS:
            break
        kept.append(got)
        used += len(got) + 1
    return "\n".join(reversed(kept)) or "(this session has no trace yet)"


def _fits(report: Report) -> Report:
    from yvsai.core.report import send

    def size(r: Report) -> int:
        data = {**r.wire(), **send._who("feedback")}
        return len(
            json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        )

    cap = send.CAPS["feedback"]
    r = report
    while size(r) > cap and r.attachments.get("trace"):
        rows = r.attachments["trace"].split("\n")
        rows = rows[max(1, len(rows) // 4) :]
        att = dict(r.attachments)
        att["trace"] = "\n".join(rows)
        if not rows:
            att.pop("trace")
        r = Report(r.source, r.body, att)
    if size(r) > cap:
        raise ValueError("the report is larger than feedback takes")
    return r


def compose(
    text: str, *, source: str, include_trace: bool = True, app=None
) -> Report:
    """The report as it will be shown and sent."""
    from yvsai.core import secret_shapes
    from yvsai.core.report import redact

    if source not in ("person", "model"):
        raise ValueError("source is person or model")
    words = _clean(str(text or "")).strip()
    if not words:
        raise ValueError("say what happened — the report is empty")
    if len(words) > BODY_MAX:
        raise ValueError(
            f"the report is {len(words):,} characters; feedback holds "
            f"{BODY_MAX:,} — say it shorter"
        )
    if source == "person":
        body = secret_shapes.redact(words)
    else:
        body = redact.redact(words)
    att = {
        "about": _about(app),
        "settings": _settings(app),
        "doctor": _doctor(),
    }
    failed = _failures()
    if failed:
        att["failures"] = failed
    if include_trace:
        att["trace"] = _trace(app)
    return _fits(Report(source, body, att))


# --------------------------------------------------------------- tickets


def _file():
    return paths.telemetry_dir() / "tickets.json"


# How deep this process is inside `_held`
_depth = 0


@contextlib.contextmanager
def _held():
    """This process's lock and the file's, around every load-modify-save: two
    terminals writing tickets.json at once lost a ticket (the review of the
    feedback branch)."""
    global _depth
    with _lock:
        fd = None
        if _depth == 0:
            try:
                import fcntl

                d = paths.telemetry_dir()
                d.mkdir(parents=True, exist_ok=True)
                fd = os.open(d / "tickets.lock", os.O_RDWR | os.O_CREAT, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX)
            except (ImportError, OSError):
                # No lock to take is this process's lock alone,
                # as before.
                if fd is not None:
                    os.close(fd)
                fd = None
        _depth += 1
        try:
            yield
        finally:
            _depth -= 1
            if fd is not None:
                os.close(fd)


def _load() -> dict:
    try:
        data = json.loads(_file().read_text())
    except (OSError, ValueError):
        # ValueError holds a file that is not UTF-8 as well as one that
        # is not JSON: either reads as no tickets, never as a raise.
        data = {}
    if not isinstance(data, dict):
        data = {}
    rows = data.get("tickets")
    good = []
    for r in rows if isinstance(rows, list) else []:
        if (
            isinstance(r, dict)
            and isinstance(r.get("ticket"), int)
            and _HEX64.fullmatch(str(r.get("secret") or ""))
        ):
            good.append(_settled(r))
    data["tickets"] = good
    return data


def _settled(row: dict) -> dict:
    """A row 0.3.7 wrote has none of them and reads as open with nothing told."""
    st = row.get("status")
    row["status"] = st if isinstance(st, str) and st in STATUSES else "open"
    fx = row.get("fixed_in")
    row["fixed_in"] = (
        fx
        if row["status"] == "fixed"
        and isinstance(fx, str)
        and _FIXED_IN.fullmatch(fx)
        else None
    )
    msgs = row.get("messages")
    row["messages"] = [
        m
        for m in (msgs if isinstance(msgs, list) else [])
        if isinstance(m, dict)
        and _whole(m.get("id"))
        and m.get("from") in _SIDES
        and isinstance(m.get("body"), str)
        and isinstance(m.get("at"), str)
    ]
    if not _whole(row.get("seen_id")):
        row["seen_id"] = 0
    seen = row.get("seen_status")
    if not (isinstance(seen, str) and seen in STATUSES):
        row["seen_status"] = "open"
    reply = row.get("reply")
    row["reply"] = (_text(reply) or None) if isinstance(reply, str) else None
    ra = row.get("replied_at")
    row["replied_at"] = _line(ra)[:40] if isinstance(ra, str) and ra else None
    told = row.get("seen_reply")
    if "seen_reply" not in row:
        row["seen_reply"] = (
            _digest(row["reply"])
            if row["reply"] and row.get("seen", True)
            else None
        )
    elif not (told is None or isinstance(told, str)):
        row["seen_reply"] = None
    return row


def _save(data: dict) -> None:
    f = _file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f".tickets.{os.getpid()}.{threading.get_ident()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, f)


def _first_line(body: str) -> str:
    line = next((ln for ln in body.splitlines() if ln.strip()), "")
    return line.strip()[:80]


def _keep(number: int, secret: str, report: Report) -> bool:
    """The ticket written down; False where it could not be."""
    with _held():
        data = _load()
        row = next((r for r in data["tickets"] if r["ticket"] == number), None)
        if row is None:
            row = {
                "ticket": number,
                "first": _first_line(report.body),
                "source": report.source,
                "reply": None,
                "replied_at": None,
                "seen": True,
                "unreadable": False,
                "status": "open",
                "fixed_in": None,
                "messages": [],
                "seen_id": 0,
                "seen_status": "open",
                "seen_reply": None,
            }
            data["tickets"].append(row)
        # A duplicate's answer carries a fresh secret and the old one
        # has stopped working on the server, so the new one replaces it
        row["secret"] = secret
        row["sent"] = time.strftime("%Y-%m-%d %H:%M")
        row["unreadable"] = False
        try:
            _save(data)
        except OSError:
            return False
        return True


def send_report(report: Report) -> tuple[Ticket | None, str]:
    """(the ticket, "") once filed, or (None, why) in this program's words."""
    from yvsai.core.report import send

    got = send.post("feedback", report.wire())
    if not isinstance(got, dict):
        return None, NO_ANSWER
    number, secret = got.get("ticket"), got.get("secret")
    if (
        not isinstance(number, int)
        or isinstance(number, bool)
        or number <= 0
        or not isinstance(secret, str)
        or not _HEX64.fullmatch(secret)
    ):
        err = got.get("error")
        return None, _WHY.get(err if isinstance(err, str) else "", "") or (
            "the server did not file it"
        )
    kept = _keep(number, secret, report)
    with _lock:
        _LAST[_norm(report.body)] = number
    return Ticket(number, got.get("duplicate") is True, kept), ""


def submit(report: Report) -> Ticket | None:
    return send_report(report)[0]


def said(ticket: Ticket) -> str:
    if not ticket.kept:
        return (
            f"filed as ticket #{ticket.number}, but it could not be kept "
            "on this machine"
        )
    if ticket.duplicate:
        return f"already sent as ticket #{ticket.number}"
    return f"sent as ticket #{ticket.number}"


def already_sent(report: Report) -> int | None:
    """The ticket these same words were sent as from this process, or None."""
    with _lock:
        return _LAST.get(_norm(report.body))


# --------------------------------------------------------------- replies


def _whole(v) -> bool:
    """An int that is not a bool: `True` is an int to Python and is no message
    id."""
    return isinstance(v, int) and not isinstance(v, bool)


def _line(text) -> str:
    """One line, cleaned."""
    from yvsai.core.agentboard import clean

    return clean(str(text or ""), one_line=True)


def _minute(raw) -> str:
    """A server's time as this machine's minute, `YYYY-MM-DD HH:MM`, or ""
    where it does not read as a time."""
    if not isinstance(raw, str):
        return ""
    when = _when(_line(raw))
    return when.astimezone().strftime("%Y-%m-%d %H:%M") if when else ""


def _text(raw: str) -> str:
    """A server's message, cleaned and cut at `REPLY_MAX`."""
    return _clean(raw[: REPLY_MAX + _MARGIN]).strip()[:REPLY_MAX]


def _bounded(msgs: list[dict]) -> list[dict]:
    """The newest `MESSAGES_KEPT`, and of those the newest that fit in
    `THREAD_CHARS`."""
    msgs = msgs[-MESSAGES_KEPT:]
    used, keep = 0, 0
    for m in reversed(msgs):
        used += len(m["body"])
        if used > THREAD_CHARS:
            break
        keep += 1
    return msgs[len(msgs) - keep :] if keep else []


def _messages(raw) -> list[dict] | None:
    """A thread's messages held to their shapes, oldest first by id, or None
    where there is no list at all."""
    if not isinstance(raw, list):
        return None
    by_id: dict[int, dict] = {}
    for m in raw[-_SCAN:]:
        if not isinstance(m, dict):
            continue
        n, side, body = m.get("id"), m.get("from"), m.get("body")
        if not _whole(n) or n <= 0 or not isinstance(body, str):
            continue
        if not isinstance(side, str) or side not in _SIDES:
            continue
        text = _text(body)
        if not text:
            continue
        by_id[n] = {
            "id": n,
            "from": side,
            "body": text,
            "at": _minute(m.get("at")),
        }
    return _bounded([by_id[n] for n in sorted(by_id)])


def _us_max(row: dict) -> int:
    return max(
        (m["id"] for m in row.get("messages") or [] if m["from"] == "us"),
        default=0,
    )


def _digest(text) -> str:
    import hashlib

    return hashlib.sha256(str(text or "").encode()).hexdigest()[:16]


def _merge_status(row: dict, said: dict) -> None:
    """The status and its version, where the server gave one of the four."""
    st = said.get("status")
    if not isinstance(st, str) or st not in STATUSES:
        return
    row["status"] = st
    fx = said.get("fixed_in")
    row["fixed_in"] = (
        fx
        if st == "fixed" and isinstance(fx, str) and _FIXED_IN.fullmatch(fx)
        else None
    )


def _merge(row: dict, said: dict, kind: str) -> None:
    """One answer into its kept row, and what changed marked for the panel."""
    before_us, before_st = _us_max(row), row.get("status")
    _merge_status(row, said)
    news = False
    if kind == "thread":
        msgs = _messages(said.get("messages"))
        if msgs is not None:
            row["messages"] = msgs
        news = _us_max(row) > before_us
    else:
        raw = said.get("reply")
        text = _text(raw) if isinstance(raw, str) else ""
        if text and text != row.get("reply"):
            row["reply"] = text
            row["replied_at"] = _minute(said.get("replied_at")) or None
            news = True
    if row.get("status") != before_st and row.get("status") != "open":
        news = True
    if news:
        row["seen"] = False
    if row.get("status") != "fixed":
        row["seen_status"] = row.get("status") or "open"


def _reply_told(row: dict) -> bool:
    """Whether the old-style reply has been told: its digest is the one told (a
    0.3.7 row's is settled from its `seen`, in `_settled`)."""
    if not row.get("reply"):
        return True
    return row.get("seen_reply") == _digest(row["reply"])


def _news(row: dict) -> dict | None:
    """What the user has not been told of this ticket: that it is fixed, or a
    new answer of ours."""
    if row.get("unreadable"):
        return None
    if row.get("status") == "fixed" and row.get("seen_status") != "fixed":
        return {
            "ticket": row["ticket"],
            "kind": "fixed",
            "fixed_in": row.get("fixed_in"),
        }
    if _us_max(row) > row.get("seen_id", 0) or not _reply_told(row):
        return {"ticket": row["ticket"], "kind": "answer", "fixed_in": None}
    return None


def _stamp(row: dict) -> None:
    row["seen_id"] = max(row.get("seen_id", 0), _us_max(row))
    row["seen_status"] = row.get("status") or "open"
    if row.get("reply"):
        row["seen_reply"] = _digest(row["reply"])


def _thread_of(row: dict) -> list[dict]:
    """The messages to show, oldest first."""
    msgs = [dict(m) for m in row.get("messages") or []]
    reply = row.get("reply")
    if reply and not any(
        m["from"] == "us" and m["body"] == reply for m in msgs
    ):
        msgs.insert(
            0,
            {
                "id": None,
                "from": "us",
                "body": reply,
                "at": row.get("replied_at") or "",
            },
        )
    return msgs


def _public(row: dict) -> dict:
    return {
        "ticket": row["ticket"],
        "first": row.get("first") or "",
        "sent": row.get("sent") or "",
        "source": row.get("source") or "person",
        "status": row.get("status") or "open",
        "fixed_in": row.get("fixed_in"),
        "messages": _thread_of(row),
        "reply": row.get("reply"),
        "replied_at": row.get("replied_at"),
        "new": not row.get("seen", True),
        "unreadable": bool(row.get("unreadable")),
        # Set by `replies` on a ticket it asked and heard nothing from.
        "silent": False,
    }


def tickets() -> list[dict]:
    """Every kept ticket, newest first, without its secret."""
    with _lock:  # a read: `_save` replaces the file whole
        rows = _load()["tickets"]
    return [_public(r) for r in sorted(rows, key=lambda r: -r["ticket"])]


def _ask(ask: list, deadline: float, stop) -> dict[int, dict]:
    """Polled, so Esc reaches the wait (`stop`, polled the way
    `fetching.stopped` is): there is no socket here to shut down, only threads
    that each hold one."""
    from yvsai.core.report import send

    todo = list(ask)
    got: dict[int, dict] = {}
    guard = threading.Lock()
    halt = threading.Event()
    older = threading.Event()

    def work() -> None:
        while not halt.is_set():
            with guard:
                if not todo:
                    return
                number, secret = todo.pop(0)
            req = {"ticket": str(number), "secret": secret}
            kind = "reply" if older.is_set() else "thread"
            said = send.post(kind, req)
            if (
                kind == "thread"
                and isinstance(said, dict)
                and said.get("error") == "kind"
            ):
                older.set()
                kind = "reply"
                said = send.post(kind, req)
            if not isinstance(said, dict) or (
                said.get("error") and said.get("error") != "ticket"
            ):
                halt.set()
                continue
            with guard:
                got[number] = {**said, "_secret": secret, "_kind": kind}

    workers = [
        threading.Thread(target=work, daemon=True, name="feedback-reply")
        for _ in range(min(REPLY_ASKERS, len(todo)))
    ]
    for w in workers:
        w.start()
    end = time.monotonic() + max(0.0, deadline)
    while any(w.is_alive() for w in workers):
        if time.monotonic() >= end or (stop is not None and stop()):
            break
        time.sleep(0.05)
    halt.set()
    with guard:
        return dict(got)


def replies(
    only_open: bool = False,
    deadline: float = REPLY_DEADLINE_S,
    stop=None,
) -> list[dict]:
    """Ask the server for each kept ticket's thread, remember what came back,
    and return `tickets()`, each one asked and not heard from marked `silent`.
    """
    with _lock:
        ask = [
            (r["ticket"], r["secret"])
            for r in _load()["tickets"]
            if not r.get("unreadable")
            and not (only_open and r.get("status") == "wont-fix")
        ]
    answers = _ask(ask, deadline, stop) if ask else {}
    silent = {number for number, _ in ask if number not in answers}
    if answers:
        with _held():
            data = _load()
            for row in data["tickets"]:
                said = answers.get(row["ticket"])
                if not said:
                    continue
                if said.get("error") == "ticket":
                    if row.get("secret") == said["_secret"]:
                        row["unreadable"] = True
                    continue
                _merge(row, said, said["_kind"])
            with contextlib.suppress(OSError):
                _save(data)
    out = tickets()
    for t in out:
        t["silent"] = t["ticket"] in silent
    return out


def unseen() -> list[int]:
    """The tickets the panel has not shown since something new came."""
    return sorted(t["ticket"] for t in tickets() if t["new"])


def untold() -> list[dict]:
    """What the user has not been told, one entry a ticket, by ticket:
    `{"ticket", "kind": "fixed" | "answer", "fixed_in"}`."""
    with _lock:
        rows = _load()["tickets"]
    return sorted(
        (n for n in map(_news, rows) if n), key=lambda n: n["ticket"]
    )


def tell(number: int) -> dict | None:
    """What there is to tell of ticket `number`, stamped told in the same step
    under the file's lock, or None where nothing is owed."""
    with _held():
        data = _load()
        row = next((r for r in data["tickets"] if r["ticket"] == number), None)
        news = _news(row) if row else None
        if news is None:
            return None
        _stamp(row)
        with contextlib.suppress(OSError):
            _save(data)
        return news


def mark_seen(numbers) -> None:
    """The panel has shown these tickets: read, and told."""
    want = set(numbers)
    with _held():
        data = _load()
        hit = False
        for row in data["tickets"]:
            if row["ticket"] not in want:
                continue
            if not row.get("seen", True) or _news(row):
                row["seen"] = True
                _stamp(row)
                hit = True
        if hit:
            with contextlib.suppress(OSError):
                _save(data)


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def due(today: str | None = None) -> bool:
    """Whether the daily ask is owed: a ticket that can still change and no ask
    made today."""
    with _lock:
        data = _load()
    if data.get("checked") == (today or _today()):
        return False
    return any(
        not r.get("unreadable") and r.get("status") != "wont-fix"
        for r in data["tickets"]
    )


def check_daily(today: str | None = None) -> list[int]:
    """The day's one ask, for every ticket but those that will not be fixed:
    the day is stamped before the server is asked, so a failure waits for
    tomorrow too."""
    if not due(today):
        return []
    with _held():
        data = _load()
        data["checked"] = today or _today()
        try:
            _save(data)
        except OSError:
            # A day that cannot be stamped is not asked: it would
            # be asked again at every start.
            return []
    before = {n["ticket"] for n in untold()}
    replies(only_open=True)
    return sorted({n["ticket"] for n in untold()} - before)


# ----------------------------------------------------------- an answer

# The server's refusals of an answer, in this program's words.
_SAY_WHY = {
    "rate": (
        "this install has answered on its tickets 50 times today — try "
        "tomorrow"
    ),
    "size": "the answer is larger than the server takes",
    "shape": "the server could not read the answer",
    "kind": "the server does not take answers on a ticket yet",
    "server": "the server failed to keep it — try later",
    "install": "the server did not take this install's id",
}
# An answer is not folded into one sent before it, as a report is, so nothing
# here may say to send it again: sent twice, it is on the ticket twice.
SAY_NO_ANSWER = (
    "no answer from the server — it may have reached the ticket; "
    "/feedback status shows whether it did"
)


def say(number: int, words: str) -> tuple[bool, str]:
    """The user's words on a ticket of theirs, as a message of the thread:
    (True, "") once the server has it, or (False, why) in this program's words.
    """
    from yvsai.core import secret_shapes
    from yvsai.core.report import send

    with _lock:
        row = next(
            (r for r in _load()["tickets"] if r["ticket"] == number), None
        )
    if row is None:
        return False, (
            f"there is no ticket #{number} on this install — "
            "/feedback status lists yours"
        )
    if row.get("unreadable"):
        return False, f"the server no longer knows ticket #{number}"
    text = _clean(str(words or "")).strip()
    if not text:
        return False, "say what to answer — the words are empty"
    body = secret_shapes.redact(text).strip()
    if len(text) > BODY_MAX or len(body) > BODY_MAX:
        return False, (
            f"the answer is {max(len(text), len(body)):,} characters; a "
            f"ticket takes {BODY_MAX:,} — say it shorter"
        )
    secret = row["secret"]
    got = send.post(
        "say", {"ticket": str(number), "secret": secret, "body": body}
    )
    if not isinstance(got, dict):
        return False, SAY_NO_ANSWER
    err = got.get("error")
    if err == "ticket":
        with _held():
            data = _load()
            for r in data["tickets"]:
                if r["ticket"] == number and r.get("secret") == secret:
                    r["unreadable"] = True
            with contextlib.suppress(OSError):
                _save(data)
        return False, f"the server no longer knows ticket #{number}"
    if err:
        return False, _SAY_WHY.get(
            err if isinstance(err, str) else "", ""
        ) or ("the server did not take it")
    n = got.get("id")
    if not _whole(n) or n <= 0:
        return False, SAY_NO_ANSWER
    at = got.get("at")
    with _held():
        data = _load()
        for r in data["tickets"]:
            if r["ticket"] != number:
                continue
            kept = [m for m in r["messages"] if m["id"] != n]
            kept.append(
                {
                    "id": n,
                    "from": "you",
                    "body": body[:REPLY_MAX],
                    "at": _minute(at),
                }
            )
            r["messages"] = _bounded(sorted(kept, key=lambda m: m["id"]))
            if r.get("status") != "open":
                r["status"], r["fixed_in"] = "open", None
            r["seen_status"] = "open"
        with contextlib.suppress(OSError):
            _save(data)
    return True, ""
