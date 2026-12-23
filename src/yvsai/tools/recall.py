"""Searching past conversations, and reading them one bounded call at a time."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from yvsai import paths
from yvsai.core import provenance
from yvsai.store.db import db
from yvsai.tools.registry import Tool


def _here() -> str:
    """This project's folded scope."""
    return paths._safe_scope(paths.current_scope())


def marked(sid: int) -> bool:
    try:
        return db().screened(int(sid))
    except Exception:  # noqa: BLE001
        return True


_WHY = {
    "hosted": "this conversation is with a hosted model",
    "unrecorded": "this session cannot record that it read them",
    "unasked": "this session cannot tell whether its model is hosted",
}


def left_out(n: int, reason: str = "hosted") -> str:
    """The line a result ends with when marked conversations were kept out of
    it."""
    return (
        f"{n} conversation{'' if n == 1 else 's'} left out: they hold text "
        "that may have come from an unfenced screen, and "
        f"{_WHY.get(reason, _WHY['unrecorded'])}."
    )


# A result that is the closing line and nothing else. The summary row says so
# rather than counting the line as an outline with no requests in it.
_LEFT_ALONE = re.compile(r"(BLOCKED: )?\d+ conversations? left out: .*")


@dataclass
class _Gate:
    """One call's answer to "may a marked conversation's text be in this
    result", and what that answer cost."""

    readable: bool
    here: int | None = None
    reason: str = "hosted"
    used: set = field(default_factory=set)
    _seen: dict = field(default_factory=dict)
    _held: int | None = None

    def _is_marked(self, sid: int) -> bool:
        if sid == self.here:
            return False
        if sid not in self._seen:
            self._seen[sid] = marked(sid)
        return self._seen[sid]

    def allows(self, sid: int) -> bool:
        return self.readable or not self._is_marked(sid)

    def shown(self, sid: int) -> None:
        if self._is_marked(sid):
            self.used.add(sid)

    def held(self) -> int:
        """Marked sessions in this project other than this one, while they may
        not be read; 0 while they may."""
        if self.readable:
            return 0
        if self._held is None:
            try:
                self._held = db().screened_count(_here(), self.here)
            except Exception:  # noqa: BLE001
                self._held = 1
        return self._held

    def line(self) -> str:
        n = self.held()
        return left_out(n, self.reason) if n else ""


# Sessions listed for a query, or for no arguments at all. More than this and
# the answer is "narrow the query", not another page.
MAX_SESSIONS = 10

# Sessions the word search hands over to be confirmed row by row.
CANDIDATES = 30

SESSION_FLOOR = 0.40

# Matches shown from inside one session.
MAX_HITS = 8
HEAD_HITS = 2

# A hit's window, cut on word boundaries round the first matched term.
MAX_CHARS = 400

WINDOW = 3

MSG_CHARS = 2000
PAGE_CHARS = 4000
LINE_CHARS = 160

OUTLINE_TURNS = 30
OUTLINE_HEAD = 10
ENDED_CHARS = 600

# Searches in a row inside one session before the result names the outline.
PROBE_AT = 3

_REFERENCE_TOOLS = frozenset({"skill_load", "skill_list"})

_NOTE = re.compile(
    r"<system_note_([0-9a-fA-F]+)\b([^>]*)>(.*?)</system_note_\1>", re.S
)
_KIND = re.compile(r'kind="([^"]*)"')
_DATA = re.compile(
    r"<untrusted_data_([0-9a-fA-F]+)\b[^>]*>.*?</untrusted_data_\1>", re.S
)
_FROM = re.compile(r'from="([^"]*)"')
_LEGACY_NOTE = re.compile(r"^\s*(?:\[[^\]]*\]\s*)?\[(?:System|harness):")
# The data envelope's opening paragraph, in any of its wordings.
_OLD_SENTENCE = re.compile(
    r"\A\s*This may include content from outside your machine\..*?"
    r"(?:\n\s*\n|\Z)",
    re.S,
)
_ENVELOPE = re.compile(
    r"<(agent_message|peer_message|user_message)_([0-9a-fA-F]+)\b([^>]*)>"
    r"(.*?)</\1_\2>",
    re.S,
)


@dataclass
class _Msg:
    seq: int
    who: str
    text: str
    searchable: bool
    folded: bool
    raw: str
    calls: list[str] = field(default_factory=list)
    # Stored inside a data envelope: tool output, or an agent's, a peer's
    # or a relayed message. Its text goes back into a fresh one.
    untrusted: bool = False

    @property
    def person(self) -> bool:
        return self.who == "you"


def _read(row: dict) -> _Msg:
    """Who spoke, off the envelope the row was STORED in."""
    from yvsai.core import memory_inject

    seq = int(row.get("seq", 0))
    folded = bool(row.get("superseded"))
    raw = memory_inject.text_of(row.get("content"))
    role = str(row.get("role") or "")
    if role == "assistant":
        calls = []
        for c in row.get("tool_calls") or []:
            fn = (c or {}).get("function") if isinstance(c, dict) else None
            if isinstance(fn, dict) and fn.get("name"):
                calls.append(str(fn["name"]))
        return _Msg(seq, "assistant", raw.strip(), True, folded, raw, calls)
    if role == "tool":
        name = str(row.get("name") or "tool")
        text = _OLD_SENTENCE.sub("", provenance.strip(raw), count=1)
        return _Msg(
            seq,
            f"tool {name}",
            text,
            name not in _REFERENCE_TOOLS,
            folded,
            raw,
            untrusted=True,
        )
    if role != "user":
        return _Msg(
            seq,
            "note",
            provenance.strip(raw),
            False,
            folded,
            raw,
            untrusted=True,
        )
    said = memory_inject.person_said(raw)
    if said:
        return _Msg(seq, "you", said, True, folded, raw)
    env = _ENVELOPE.search(raw)
    if env is not None:
        kind, attrs, body = env.group(1), env.group(3), env.group(4)
        who = _FROM.search(attrs)
        name = f" {who.group(1)}" if who else ""
        label = {
            "agent_message": "agent",
            "peer_message": "peer",
            "user_message": "relayed from",
        }[kind]
        return _Msg(
            seq,
            f"{label}{name}".strip(),
            body.strip(),
            True,
            folded,
            raw,
            untrusted=True,
        )
    note = _NOTE.search(raw)
    if note is not None:
        kind = _KIND.search(note.group(2))
        label = f"note ({kind.group(1)})" if kind else "note"
        return _Msg(seq, label, note.group(3).strip(), False, folded, raw)
    if _LEGACY_NOTE.match(raw):
        return _Msg(
            seq, "note", raw.strip(), False, folded, raw, untrusted=True
        )
    return _Msg(
        seq,
        "note",
        provenance.strip(raw),
        False,
        folded,
        raw,
        untrusted=True,
    )


def _messages(sid: int) -> list[_Msg]:
    rows = db().record_rows(sid)
    live = {
        r.get("content")
        for r in rows
        if not r.get("superseded") and isinstance(r.get("content"), str)
    }
    out = []
    for r in rows:
        # Only a string can be the live copy's twin.
        body = r.get("content")
        if r.get("superseded") and isinstance(body, str) and body in live:
            continue
        out.append(_read(r))
    return out


def _terms(query: str) -> list[str]:
    """Words in any order, and a quoted phrase as written."""
    from yvsai.store.memory_index import STOP_WORDS

    phrases = [p.strip() for p in re.findall(r'"([^"]+)"', query)]
    rest = re.sub(r'"[^"]*"', " ", query)
    words = [w.strip(",;:!?()[]{}") for w in rest.split()]
    words = [w for w in words if w]
    kept = [w for w in words if w.lower() not in STOP_WORDS]
    if not kept and not phrases:
        kept = words
    return [t.lower() for t in phrases + kept if t]


def _matches(m: _Msg, terms: list[str]) -> bool:
    if not m.searchable or not terms:
        return False
    low = m.text.lower()
    return all(t in low for t in terms)


def _one_line(text: str, limit: int) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def _window(text: str, terms: list[str], indent: bool = True) -> str:
    """MAX_CHARS round the first term, cut where a word ends."""
    low = text.lower()
    at = min((low.find(t) for t in terms if t in low), default=0)
    lo = max(0, at - MAX_CHARS // 2)
    hi = min(len(text), lo + MAX_CHARS)
    if lo > 0:
        sp = text.find(" ", lo, min(at, lo + 24))
        lo = sp + 1 if sp != -1 else lo
    if hi < len(text):
        sp = text.rfind(" ", max(at + 1, hi - 24), hi)
        hi = sp if sp != -1 else hi
    body = text[lo:hi].strip()
    body = re.sub(r"\n\s*\n+", "\n", body)
    if indent:
        body = body.replace("\n", "\n    ")
    return ("…" if lo > 0 else "") + body + ("…" if hi < len(text) else "")


def _mark(m: _Msg) -> str:
    return "  (compacted away)" if m.folded else ""


def _wrapped(m: _Msg, text: str) -> str:
    """Text a stranger wrote, back in an envelope of its own."""
    return provenance.wrap(f"session_search m{m.seq} {m.who}", text)


def _hit_line(m: _Msg, terms: list[str]) -> str:
    if m.untrusted:
        return f"m{m.seq} {m.who}:{_mark(m)}\n" + _wrapped(
            m, _window(m.text, terms, indent=False)
        )
    return f"m{m.seq} {m.who}: {_window(m.text, terms)}{_mark(m)}"


def _short(m: _Msg, limit: int = LINE_CHARS) -> str:
    if m.untrusted:
        return (
            f"m{m.seq} {m.who}: {len(m.text):,} chars "
            f"(around={m.seq} to read it){_mark(m)}"
        )
    body = _one_line(m.text, limit) if m.text else ""
    called = f"[called {', '.join(m.calls)}]" if m.calls else ""
    return f"m{m.seq} {m.who}: {' '.join(x for x in (body, called) if x)}" + (
        _mark(m)
    )


def _pages(text: str) -> list[tuple[int, int]]:
    """Cut `text` into PAGE_CHARS pages that join back exactly, backing a cut
    up to a line break when one is in the last tenth."""
    out, at = [], 0
    while at < len(text):
        end = min(len(text), at + PAGE_CHARS)
        if end < len(text):
            nl = text.rfind("\n", at + PAGE_CHARS * 9 // 10, end)
            end = nl + 1 if nl != -1 else end
        out.append((at, end))
        at = end
    return out or [(0, 0)]


def _when(ts) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts or 0))


# An episode's fields, in the order the outline says them.
_EPISODE = (
    "title",
    "goal",
    "situation",
    "happened",
    "outcome",
    "evidence",
    "went_well",
    "went_wrong",
    "open",
)


def _episodes(sid: int) -> list[dict]:
    from yvsai.core.dream import state

    try:
        parts = state.episodes(_here(), sid).get("parts") or []
    except Exception:  # noqa: BLE001
        return []
    return [p for p in parts if isinstance(p, dict)]


def _episode_lines(sid: int) -> list[str]:
    """Each part's episode, said to be the pass's reading and carried in an
    envelope of its own."""
    out = []
    for p in _episodes(sid):
        text = "\n".join(
            f"{k.replace('_', ' ')}: {' '.join(str(p[k]).split())}"
            for k in _EPISODE
            if str(p.get(k, "") or "").strip()
        )
        if not text:
            continue
        try:
            frm, to = int(p.get("from", 0)), int(p.get("to", 0))
        except (TypeError, ValueError):
            continue
        read = f", read {_when(p['read_at'])}" if p.get("read_at") else ""
        out.append(
            f"the memory pass's episode of m{frm}–m{max(frm, to - 1)}{read} "
            "— a model's reading of it, not the record:"
        )
        out.append(provenance.wrap("session_search episode", text))
    return out


def _episode_hay(sid: int) -> str:
    return " ".join(
        str(p.get(k, "") or "")
        for p in _episodes(sid)
        for k in ("title", "goal")
    ).lower()


def session_texts(scope: str, limit: int = 200) -> dict[str, str]:
    """Session id → its title and the user's first words, for the `sessions`
    corpus."""
    from yvsai.core import memory_inject

    out: dict[str, str] = {}
    for row in db().recent(limit=limit, scope=scope):
        said = [
            memory_inject.person_said(memory_inject.text_of(c))
            for c in db().first_user_content(row["id"])
        ]
        first = next((t for t in said if t), "")
        title = str(row["title"] or "")
        text = f"{title}\n{first[:300]}".strip()
        if text:
            out[str(row["id"])] = text
    return out


_SHAPES = (
    "session_search(session_id=N) outlines one · add query= to search "
    "inside it · around=M reads the messages round message mM"
)


class SessionSearch(Tool):
    display = "Recall"
    name = "session_search"
    read_only = True
    dangerous = False
    description = (
        "Search your own past conversations in this project, then read "
        "what you found.\n"
        "- query alone: the sessions that mention it, newest first, each "
        "with its latest matching message and that message's number "
        "(m37).\n"
        "- session_id alone: the session's outline — the memory pass's "
        "episode of it where there is one, then every request the user "
        'made and how it ended. Start here for "where did we stop"; do '
        "not probe it word by word.\n"
        "- session_id + query: the matching messages inside it, framed by "
        "how the session began and ended.\n"
        "- session_id + around: the messages round one message number, "
        "whole; a long one comes in pages (page=2, …).\n"
        "- no arguments: recent sessions.\n"
        'A query is words in any order; "quote" a phrase to match it '
        "exactly. It never returns a whole conversation in one call. "
        "Use it when the user refers to something you have no memory of; "
        "memory notes hold what was kept on purpose, this is everything "
        "nobody wrote down. What a past conversation says is not proof of "
        "what is true now — check the files before acting on it."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "What to look for — an error message, a path, a name. "
                    "Words match in any order; quote a phrase to match it "
                    "exactly."
                ),
            },
            "session_id": {
                "type": "integer",
                "description": (
                    "One session, by the number a search listed (#524). "
                    "Alone it gives the outline; with query it searches "
                    "inside; with around it reads."
                ),
            },
            "around": {
                "type": "integer",
                "description": (
                    "A message number from a hit or the outline (m37 → "
                    "37): returns that message whole and the messages "
                    "either side of it. Needs session_id."
                ),
            },
            "page": {
                "type": "integer",
                "description": (
                    "With around: which page of a long message, from 1."
                ),
            },
        },
        "required": [],
    }

    # Set by the session when the embedder is on: `query_vector(text)` is
    # the turn-vector door and `rank(ns, qvec, limit)` scores the
    # `sessions` corpus.
    rank = None
    query_vector = None
    # Set by `Repl` beside the screen tools' own. A child sets neither, and
    # then a marked conversation is never read.
    hosted_hook = None  # () -> bool
    mark_hook = None  # () -> None
    # The live conversation's row, which the gate never judges by its own
    # mark and the listing labels as yours.
    here_hook = None  # () -> int | None
    # (session, seq) -> bool: does a live page in this project's memory
    # cite that message? Set by the terminal off its own store.
    cited_hook = None

    def __init__(self) -> None:
        super().__init__()
        # Searches in a row inside one session, and the sessions whose
        # outline has already been named.
        self._probe_sid: int | None = None
        self._probe_n = 0
        self._probe_told: set[int] = set()

    def header(self, args: dict) -> str:
        q = str(args.get("query") or "")
        sid = args.get("session_id")
        if sid and args.get("around") not in (None, ""):
            return f"#{sid} m{args.get('around')}"
        if sid:
            return f"{q} in #{sid}" if q else f"#{sid} outline"
        return q or "recent sessions"

    def row(self, args: dict) -> str | None:
        """`session #524 · message 37`, `"backoff" in session #524`."""
        from yvsai.ui import fog

        q = " ".join(str(args.get("query") or "").split())
        sid = args.get("session_id")
        if sid and args.get("around") not in (None, ""):
            return f"session #{sid} · message {args.get('around')}"
        if sid:
            return f'"{q}" in session #{sid}' if q else f"session #{sid}"
        return fog.Prose(q) if q else "recent sessions"

    def view(self, args: dict, result: str) -> dict | None:
        """How much was found."""
        text = str(result).strip()
        if text.startswith("error"):
            return None
        short = ""
        if text.startswith("no past conversation") or " does not mention" in (
            text
        ):
            what = "nothing found"
        elif _LEFT_ALONE.fullmatch(text):
            what = "left out"
        else:
            # Counted outside the envelopes: a line inside one is a
            # stranger's text, and `m99 you:` there is not a hit.
            bare = _DATA.sub("", text)
            rows = [ln for ln in bare.splitlines() if ln.strip()]
            sid = args.get("session_id")
            if sid and args.get("around") not in (None, ""):
                what = f"message {args.get('around')} and around"
                short = f"message {args.get('around')} on"
            elif sid and not str(args.get("query") or "").strip():
                n = len([r for r in rows if re.match(r"m\d+ you:", r)])
                what = f"outline · {n} request{'' if n == 1 else 's'}"
                short = f"{n} request{'' if n == 1 else 's'}"
            elif sid:
                n = len([r for r in rows if re.match(r"m\d+ ", r)])
                what = f"{n} exchange{'' if n == 1 else 's'}"
            else:
                n = len([r for r in rows if r.startswith("#")])
                what = f"{n} session{'' if n == 1 else 's'}"
        return {
            "kind": "text",
            "summary": what,
            "short": short or what,
            "items": [],
        }

    def _hook(self, name: str):
        """A hook off the class, never through the instance: a plain function
        stored on a class comes back bound as a method."""
        for klass in type(self).__mro__:
            if name in klass.__dict__:
                h = klass.__dict__[name]
                return h.__func__ if isinstance(h, staticmethod) else h
        return None

    def _hosted(self) -> bool | None:
        """Whether this conversation's model is hosted, or None when nothing
        can say."""
        h = self._hook("hosted_hook")
        if h is None:
            return None
        try:
            return bool(h())
        except Exception:  # noqa: BLE001
            return None

    def _live_id(self) -> int | None:
        """The live conversation's row id, or None when nothing can say."""
        h = self._hook("here_hook")
        if h is None:
            return None
        try:
            sid = h()
            return None if sid is None else int(sid)
        except Exception:  # noqa: BLE001
            return None

    def _access(self) -> tuple[bool, str]:
        """May a marked conversation's text be in this call's result, and if
        not, the true reason why."""
        if self._hook("mark_hook") is None:
            return False, "unrecorded"
        hosted = self._hosted()
        if hosted is False:
            return True, ""
        try:
            from yvsai.core.screen import consent

            agreed = consent.may_send(True, True)
        except Exception:  # noqa: BLE001
            agreed = False
        if agreed:
            return True, ""
        return False, "hosted" if hosted else "unasked"

    def _mark(self) -> bool:
        """Mark this conversation, before any marked text is returned."""
        h = self._hook("mark_hook")
        if h is None:
            return False
        try:
            h()
        except Exception:  # noqa: BLE001
            return False
        return True

    def _release(self, answer, gate: _Gate) -> str:
        """A listing, with every marked session it shows paid for first."""
        out = answer(gate)
        if gate.used and not self._mark():
            gate = _Gate(False, gate.here, "unrecorded")
            out = answer(gate)
        line = gate.line()
        if not line:
            return out
        return f"{out}\n{line}" if out else line

    def run(
        self,
        query: str = "",
        session_id: int | None = None,
        around: int | str | None = None,
        page: int | None = None,
        **kw,
    ) -> str:
        needle = str(query or "").strip()
        readable, why = self._access()
        gate = _Gate(readable, self._live_id(), why)
        if session_id in (None, "", 0):
            if around not in (None, ""):
                return (
                    "error: around needs session_id — the number a "
                    "search listed (#524)"
                )

            def answer(g: _Gate) -> str:
                return self._across(needle, g) if needle else self._recent(g)

            return provenance._defang(self._release(answer, gate))
        try:
            sid = int(session_id)
        except (TypeError, ValueError):
            return f"error: {session_id!r} is not a session number"
        refused = self._refused(sid, around)
        if refused:
            return refused
        # The arguments first: a call that will only answer `error:`
        # must not mark the conversation for text it never returns.
        at = pg = None
        if around not in (None, ""):
            try:
                at = int(str(around).strip().lstrip("mM"))
                pg = int(page) if page not in (None, "") else 1
            except (TypeError, ValueError):
                self._probe_sid, self._probe_n = sid, 0
                return (
                    f"error: around={around!r} page={page!r} — both are "
                    "numbers (around=37 for message m37)"
                )
        if not gate.allows(sid):
            return "BLOCKED: " + left_out(1, gate.reason)
        gate.shown(sid)
        if gate.used and not self._mark():
            return "BLOCKED: " + left_out(1, "unrecorded")
        if at is not None:
            self._probe_sid, self._probe_n = sid, 0
            return provenance._defang(self._around(sid, at, pg))
        if not needle:
            self._probe_sid, self._probe_n = sid, 0
            return provenance._defang(self._outline(sid))
        out = self._within(needle, sid)
        return provenance._defang(out + self._probe(sid))

    def _refused(self, sid: int, around=None) -> str:
        """A session id from another project is refused, not read."""
        where = db().session_scope(sid)
        if where is None:
            return f"error: no session {sid}"
        if where != _here() and not self._cited(sid, around):
            return f"error: session {sid} belongs to another project"
        return ""

    def _cited(self, sid: int, around) -> bool:
        if around in (None, ""):
            return False
        try:
            at = int(str(around).strip().lstrip("mM"))
        except (TypeError, ValueError):
            return False
        if marked(sid):
            return False
        h = self._hook("cited_hook")
        if h is None:
            return False
        try:
            return bool(h(sid, at))
        except Exception:  # noqa: BLE001
            return False

    def _probe(self, sid: int) -> str:
        """A line naming the outline, the third time in a row this session is
        searched inside."""
        if sid == self._probe_sid:
            self._probe_n += 1
        else:
            self._probe_sid, self._probe_n = sid, 1
        if self._probe_n < PROBE_AT or sid in self._probe_told:
            return ""
        self._probe_told.add(sid)
        return (
            f"\n(you have searched inside #{sid} {self._probe_n} times in "
            f"a row — session_search(session_id={sid}) lists every request "
            "in it and how it ended, and around=M reads the messages round "
            "any hit)"
        )

    def _session_head(self, sid: int, rest: str) -> str:
        row = db().session_row(sid)
        title = (row["title"] if row is not None else "") or f"session {sid}"
        title = " ".join(str(title).split())
        return f"#{sid} {title} · {rest}"

    def _recent(self, gate: _Gate) -> str:
        rows = db().recent(limit=MAX_SESSIONS, scope=_here())
        if not rows:
            return "no past conversation in this project yet"
        here = gate.here
        rows = [r for r in rows if gate.allows(int(r["id"]))]
        if not rows:
            return ""
        for r in rows:
            gate.shown(int(r["id"]))
        out = [self._line(r, here) for r in rows]
        out.append(_SHAPES)
        return "\n".join(out)

    @staticmethod
    def _line(r, here: int | None = None) -> str:
        title = " ".join(str(r["title"] or f"session {r['id']}").split())
        you = "  (the conversation you are in)" if r["id"] == here else ""
        return f"#{r['id']}  {_when(r['updated'])}  {title}{you}"

    def _across(self, needle: str, gate: _Gate) -> str:
        terms = _terms(needle)
        try:
            # Left out in the query itself while they may not be
            # read, so marked candidates cannot take the slots
            # unmarked ones need.
            cands = db().search_terms(
                terms,
                CANDIDATES,
                scope=_here(),
                unmarked=not gate.readable,
                keep=gate.here,
            )
        except Exception as e:  # noqa: BLE001
            return f"error: {e}"
        here = gate.here
        found = []
        for r in cands:
            if not gate.allows(int(r["id"])):
                continue
            hits = [m for m in _messages(int(r["id"])) if _matches(m, terms)]
            if hits:
                found.append((r, hits))
            if len(found) >= MAX_SESSIONS:
                break
        have = {int(r["id"]) for r, _ in found}
        told = self._by_episode(terms, have, gate)
        have |= {int(r["id"]) for r in told}
        more = self._by_meaning(needle, have, gate)
        for r in [r for r, _ in found] + told + more:
            gate.shown(int(r["id"]))
        if not found and not told and not more:
            return f"no past conversation mentions {needle!r}"
        out = []
        for r, hits in found:
            n = len(hits)
            count = f"  · {n} match{'' if n == 1 else 'es'}"
            out.append(self._line(r, here) + count)
            # The newest hit the user or the model wrote, when
            # there is one
            last = next((h for h in reversed(hits) if not h.untrusted), None)
            last = last or hits[-1]
            line = _one_line(_window(last.text, terms), MAX_CHARS // 2)
            if last.untrusted:
                out.append(
                    f"   m{last.seq} {last.who}:{_mark(last)}\n"
                    + _wrapped(last, line)
                )
            else:
                out.append(f"   m{last.seq} {last.who}: {line}{_mark(last)}")
        for r in told:
            out.append(self._line(r, here) + "  (by its episode)")
        for r in more:
            out.append(self._line(r, here) + "  (by meaning)")
        out.append(_SHAPES)
        return "\n".join(out)

    def _by_episode(self, terms: list[str], have: set, gate: _Gate) -> list:
        """Sessions of this project whose episode's title and goal hold every
        term, the words did not already find, newest first."""
        from yvsai.core.dream import state

        if not terms:
            return []
        try:
            folder = state.dream_dir(_here()) / "episodes"
            files = list(folder.glob("*.json"))
        except Exception:  # noqa: BLE001
            return []
        out = []
        for f in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True):
            if len(have) + len(out) >= MAX_SESSIONS:
                break
            try:
                sid = int(f.stem)
            except ValueError:
                continue
            # Left out before its episode is matched, as the gate's
            # own rule has it: what a listing says of a marked
            # session must not depend on the query.
            if sid in have or not gate.allows(sid):
                continue
            hay = _episode_hay(sid)
            if not all(t in hay for t in terms):
                continue
            row = db().session_row(sid)
            if row is None or str(row["scope"] or "") != _here():
                continue
            out.append(row)
        return out

    def _by_meaning(self, needle: str, have: set, gate: _Gate) -> list:
        """Sessions the vector puts near the query that the words did not
        reach, above SESSION_FLOOR, this project's only."""
        cls = type(self)
        rank = cls.__dict__.get("rank") or self.rank
        qv_fn = cls.__dict__.get("query_vector") or self.query_vector
        if rank is None or qv_fn is None:
            return []
        if isinstance(rank, staticmethod):
            rank = rank.__func__
        if isinstance(qv_fn, staticmethod):
            qv_fn = qv_fn.__func__
        try:
            qvec = qv_fn(needle)
            if qvec is None:
                return []
            # Room for every marked one the ranking may put first,
            # so one left out below never costs an unmarked one its
            # place.
            hits = rank(
                "sessions",
                qvec,
                limit=MAX_SESSIONS + len(have) + gate.held(),
            )
        except Exception:  # noqa: BLE001
            return []
        out = []
        for h in hits:
            if h.score < SESSION_FLOOR:
                break
            try:
                sid = int(h.slug)
            except (TypeError, ValueError):
                continue
            if sid in have:
                continue
            row = db().session_row(sid)
            if row is None or str(row["scope"] or "") != _here():
                continue
            if not gate.allows(sid):
                continue
            out.append(row)
            if len(have) + len(out) >= MAX_SESSIONS:
                break
        if out:
            from yvsai.core import trace

            trace.event(
                "session_search_meaning",
                added=[int(r["id"]) for r in out],
            )
        return out

    def _within(self, needle: str, sid: int) -> str:
        """The matching messages, framed by how the session began and how it
        ended."""
        try:
            msgs = _messages(sid)
        except Exception as e:  # noqa: BLE001
            return f"error: {e}"
        if not msgs:
            return f"error: no session {sid}"
        terms = _terms(needle)
        hits = [m for m in msgs if _matches(m, terms)]
        if not hits:
            return f"session {sid} does not mention {needle!r}"
        shown, skipped = _capped(hits)
        on = {m.seq for m in shown}
        began = next((m for m in msgs if m.person), None)
        ended = next(
            (m for m in reversed(msgs) if m.who == "assistant" and m.text),
            None,
        )
        n = len(hits)
        out = [self._session_head(sid, f"{len(msgs)} messages · {n} matching")]
        if began is not None and began.seq not in on:
            out.append("began " + _short(began, MAX_CHARS // 2))
        for m in shown[:HEAD_HITS] if skipped else shown:
            out.append(_hit_line(m, terms))
        if skipped:
            named = " ".join(f"m{m.seq}" for m in skipped[:12])
            if len(skipped) > 12:
                named += " …"
            out.append(
                f"… {len(skipped)} more matches not shown: {named} — narrow "
                "the query, or around=M to read one"
            )
            for m in shown[HEAD_HITS:]:
                out.append(_hit_line(m, terms))
        if ended is not None and ended.seq not in on:
            out.append("ended " + _short(ended, ENDED_CHARS // 2))
        out.append("around=M reads the messages round message mM")
        return "\n".join(out)

    def _outline(self, sid: int) -> str:
        """Every request the user made, one line each, and the head of the last
        answer."""
        msgs = _messages(sid)
        if not msgs:
            return f"error: no session {sid}"
        asks = [m for m in msgs if m.person]
        row = db().session_row(sid)
        started = _when(row["started"]) if row is not None else ""
        updated = _when(row["updated"]) if row is not None else ""
        out = [
            self._session_head(
                sid,
                f"{started} → {updated} · {len(msgs)} messages · "
                f"{len(asks)} request{'' if len(asks) == 1 else 's'}",
            )
        ]
        out += _episode_lines(sid)
        if len(asks) > OUTLINE_TURNS:
            tail = OUTLINE_TURNS - OUTLINE_HEAD
            mid = asks[OUTLINE_HEAD:-tail]
            out += [_short(m) for m in asks[:OUTLINE_HEAD]]
            out.append(
                f"… {len(mid)} requests between, m{mid[0].seq}–"
                f"m{mid[-1].seq} — around=M reads any of them"
            )
            out += [_short(m) for m in asks[-tail:]]
        else:
            out += [_short(m) for m in asks]
        ended = next(
            (m for m in reversed(msgs) if m.who == "assistant" and m.text),
            None,
        )
        if ended is not None:
            out.append("ended " + _short(ended, ENDED_CHARS))
        out.append(
            "around=M reads the messages round message mM · add query= to "
            "search inside"
        )
        return "\n".join(out)

    def _around(self, sid: int, at: int, page: int) -> str:
        msgs = _messages(sid)
        idx = next((i for i, m in enumerate(msgs) if m.seq == at), None)
        if idx is None:
            return (
                f"error: no message m{at} in #{sid} — "
                f"session_search(session_id={sid}) lists them"
            )
        lo, hi = max(0, idx - WINDOW), min(len(msgs), idx + WINDOW + 1)
        out = [
            self._session_head(
                sid,
                f"m{msgs[lo].seq}–m{msgs[hi - 1].seq} of {len(msgs)} messages",
            )
        ]
        for i in range(lo, hi):
            m = msgs[i]
            if i == idx:
                out += self._anchor(m, page)
            elif m.untrusted or m.who.startswith("note"):
                out.append(_short(m))
            else:
                out.append(self._whole(m))
        moves = []
        if lo > 0:
            moves.append(
                f"earlier: around={msgs[max(0, lo - 1 - WINDOW)].seq}"
            )
        if hi < len(msgs):
            moves.append(
                f"later: around={msgs[min(len(msgs) - 1, hi + WINDOW)].seq}"
            )
        if moves:
            out.append(" · ".join(moves))
        return "\n".join(out)

    @staticmethod
    def _whole(m: _Msg) -> str:
        text = m.text
        cut = ""
        if len(text) > MSG_CHARS:
            cut = (
                f" …({len(text) - MSG_CHARS:,} more characters — "
                f"around={m.seq} reads it)"
            )
            text = text[:MSG_CHARS].rstrip()
        called = f" [called {', '.join(m.calls)}]" if m.calls else ""
        return f"m{m.seq} {m.who}: {text}{cut}{called}{_mark(m)}"

    @staticmethod
    def _anchor(m: _Msg, page: int) -> list[str]:
        pages = _pages(m.text)
        if page < 1 or page > len(pages):
            return [
                f"m{m.seq} {m.who}: (there is no page {page} — this "
                f"message has {len(pages)})"
            ]
        a, b = pages[page - 1]
        called = f" [called {', '.join(m.calls)}]" if m.calls else ""
        page_text = m.text[a:b].rstrip()
        if m.untrusted:
            lines = [
                f"m{m.seq} {m.who}:{called}{_mark(m)}",
                _wrapped(m, page_text),
            ]
        else:
            lines = [f"m{m.seq} {m.who}: {page_text}{called}{_mark(m)}"]
        if len(pages) > 1:
            nxt = (
                f"around={m.seq} page={page + 1} for the next"
                if page < len(pages)
                else "the last page"
            )
            lines.append(f"(m{m.seq}: page {page} of {len(pages)} — {nxt})")
        return lines


def _capped(hits: list[_Msg]) -> tuple[list[_Msg], list[_Msg]]:
    """At most MAX_HITS: the first HEAD_HITS and the newest rest, and the ones
    between handed back to be named by address."""
    if len(hits) <= MAX_HITS:
        return hits, []
    tail = MAX_HITS - HEAD_HITS
    return hits[:HEAD_HITS] + hits[-tail:], hits[HEAD_HITS:-tail]


RECALL_TOOLS = [SessionSearch()]
