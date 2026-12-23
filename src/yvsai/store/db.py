"""One SQLite file for everything that accumulates."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from yvsai import paths

# Indexes are applied AFTER migration
INDEXES = """
CREATE INDEX IF NOT EXISTS idx_msg_session ON messages(session_id, seq);
CREATE INDEX IF NOT EXISTS idx_lesson_lookup ON lessons(kind, trigger, status);
"""

# What `messages.superseded` means. One column, three states, and the screen
# treats the last two oppositely.
LIVE = 0
COMPACTED = 1
REWOUND = 2


LESSONS_TABLE = """CREATE TABLE IF NOT EXISTS lessons (
    id          INTEGER PRIMARY KEY,
    kind        TEXT    NOT NULL,   -- failure|preference|style|project|user
    trigger     TEXT    NOT NULL,   -- exact match key, never fuzzy
    lesson      TEXT    NOT NULL,   -- built from a template, never from a
                                    -- substring of untrusted error text
    scope       TEXT    DEFAULT '', -- project key, '' = global
    status      TEXT    NOT NULL DEFAULT 'pending',
                                    -- pending | awaiting | active | quarantined
    confirms    INTEGER NOT NULL DEFAULT 1,
    regress     INTEGER NOT NULL DEFAULT 0,
    sessions    TEXT    NOT NULL DEFAULT '[]',
    evidence    TEXT    DEFAULT '', -- what was observed, so you can judge it
    created     REAL    NOT NULL,
    last_seen   REAL    NOT NULL,
    UNIQUE(kind, trigger, scope)
);"""

LOOP_FINDINGS_TABLE = """CREATE TABLE IF NOT EXISTS loop_findings (
    id          INTEGER PRIMARY KEY,
    session_id  INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    pos         INTEGER NOT NULL,   -- messages before it, so replay can
                                    -- redraw it in the right place
    text        TEXT    NOT NULL,   -- the display line, verbatim
    tone        TEXT    NOT NULL DEFAULT 'note',
    created     REAL    NOT NULL DEFAULT 0
);"""

USED_MODELS_TABLE = """CREATE TABLE IF NOT EXISTS used_models (
    pm    TEXT    PRIMARY KEY,   -- provider:model, or a local model name
    last  REAL    NOT NULL DEFAULT 0
);"""

SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY,
    started     REAL    NOT NULL,
    updated     REAL    NOT NULL,
    model       TEXT    DEFAULT '',
    title       TEXT    DEFAULT '',
    settings    TEXT    DEFAULT '{}',
    uuid        TEXT    DEFAULT ''
);
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY,
    session_id  INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,
    role        TEXT    NOT NULL,
    content     TEXT    NOT NULL DEFAULT '',
    tool_calls  TEXT,
    tool_call_id TEXT,
    name        TEXT,
    superseded  INTEGER NOT NULL DEFAULT 0,
    parts       INTEGER NOT NULL DEFAULT 0,
    created     REAL    NOT NULL DEFAULT 0
);
"""
    + LESSONS_TABLE
    + LOOP_FINDINGS_TABLE
    + USED_MODELS_TABLE
)


# Content parts are marked by a column, not by anything inside the text.
def _content(raw, is_parts=False):
    if not is_parts or not isinstance(raw, str):
        return raw
    try:
        out = json.loads(raw)
    except ValueError:
        # A torn row survives as its own text. A resume that raises
        # does not survive at all.
        return raw
    return out if isinstance(out, list) else raw


def _scope_map(home) -> dict[str, str]:
    """Uuid -> folded scope name, read from the session directories on disk."""
    out: dict[str, str] = {}
    try:
        proj = home / "projects"
        if proj.is_dir():
            for scope_dir in proj.iterdir():
                sess = scope_dir / "sessions"
                if sess.is_dir():
                    for u in sess.iterdir():
                        if u.is_dir():
                            out[u.name] = scope_dir.name
        legacy = home / "sessions"
        if legacy.is_dir():
            for u in legacy.iterdir():
                if u.is_dir():
                    out.setdefault(u.name, "global")
    except OSError:
        pass
    return out


PRINT_KEEP = 100


class Database:
    def __init__(self, path: Path | None = None):
        self.path = path or paths.db_file()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        with self._conn() as c:
            c.executescript(SCHEMA)
        self._migrate()
        with self._conn() as c:
            c.executescript(INDEXES)

    # -- migrations -------------------------------------------------------

    SCHEMA_VERSION = 5

    def _columns(self, table: str) -> set[str]:
        return {
            r[1] for r in self._conn().execute(f"PRAGMA table_info({table})")
        }

    def _migrate(self) -> None:
        """Bring an existing database up to the current schema."""
        c = self._conn()
        have = c.execute("PRAGMA user_version").fetchone()[0]

        if have < self.SCHEMA_VERSION and "status" not in self._columns(
            "lessons"
        ):
            c.execute("BEGIN")
            try:
                c.execute("ALTER TABLE lessons RENAME TO lessons_v1")
                # A plain execute, not executescript: the
                # latter issues an implicit COMMIT that would
                # end this transaction under us.
                c.execute(LESSONS_TABLE)
                c.execute(
                    "INSERT INTO lessons "
                    "(kind, trigger, lesson, scope, status, confirms, "
                    " sessions, evidence, created, last_seen) "
                    "SELECT kind, trigger, lesson, '', 'pending', "
                    "       COALESCE(hits, 1), '[]', 'carried over from an "
                    "       earlier version', created, last_seen "
                    "FROM lessons_v1"
                )
                c.execute("DROP TABLE lessons_v1")
                c.execute("COMMIT")
            except Exception:  # noqa: BLE001
                c.execute("ROLLBACK")
                raise

        # Anything purely additive goes through ALTER, and is checked
        # on every open rather than behind the version number.
        for table, col, decl in [
            ("sessions", "settings", "TEXT DEFAULT '{}'"),
            # Compaction replaces the conversation in memory. The
            # rows stay, marked, because they have two readers.
            ("messages", "superseded", "INTEGER NOT NULL DEFAULT 0"),
            ("messages", "parts", "INTEGER NOT NULL DEFAULT 0"),
            ("messages", "created", "REAL NOT NULL DEFAULT 0"),
            # A stable external identity for a session, and the
            # name of its directory.
            ("sessions", "uuid", "TEXT DEFAULT ''"),
            ("sessions", "scope", "TEXT DEFAULT ''"),
            # What the model thought on an assistant turn.
            ("messages", "reasoning", "TEXT"),
            # A user named this conversation (/save).
            ("sessions", "named", "INTEGER DEFAULT 0"),
            ("sessions", "screened", "INTEGER NOT NULL DEFAULT 0"),
        ]:
            if col not in self._columns(table):
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

        # Backfill: every session needs a uuid, and each a distinct
        # one, so it is a row at a time rather than one UPDATE.
        import uuid as _uuid

        rows = c.execute(
            "SELECT id FROM sessions WHERE uuid IS NULL OR uuid=''"
        ).fetchall()
        for r in rows:
            c.execute(
                "UPDATE sessions SET uuid=? WHERE id=?",
                (_uuid.uuid4().hex, r[0]),
            )

        # Backfill scope: a session's project is written on disk as the
        # directory its uuid lives under, so read it back
        try:
            from yvsai import paths as _paths

            by_uuid = _scope_map(_paths.home())
            blank = c.execute(
                "SELECT id, uuid FROM sessions "
                "WHERE (scope IS NULL OR scope='') AND uuid<>''"
            ).fetchall()
            for r in blank:
                if sc := by_uuid.get(r[1]):
                    c.execute(
                        "UPDATE sessions SET scope=? WHERE id=?", (sc, r[0])
                    )
        except Exception:  # noqa: BLE001
            pass

        c.execute(f"PRAGMA user_version = {self.SCHEMA_VERSION}")

    def _conn(self) -> sqlite3.Connection:
        # sqlite3 connections are not thread-safe; the UI thread and
        # the model worker both write, so each gets its own.
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=10.0, isolation_level=None)
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.row_factory = sqlite3.Row
            self._local.conn = c
        return c

    # -- sessions ---------------------------------------------------------

    def new_session(
        self,
        model: str = "",
        settings: dict | None = None,
        uuid: str = "",
        scope: str | None = None,
    ) -> int:
        import uuid as _uuid

        # A caller may pre-pick the uuid. If none is given, mint one.
        sid_uuid = str(uuid) or _uuid.uuid4().hex
        scope_key = (
            paths._safe_scope(paths.current_scope())
            if scope is None
            else str(scope)
        )
        now = time.time()
        cur = self._conn().execute(
            "INSERT INTO sessions "
            "(started, updated, model, settings, uuid, scope) "
            "VALUES (?,?,?,?,?,?)",
            (
                now,
                now,
                model,
                json.dumps(settings or {}, default=str),
                sid_uuid,
                scope_key,
            ),
        )
        return int(cur.lastrowid)

    def session_uuid(self, session_id: int) -> str:
        """The session DIRECTORY this conversation belongs to."""
        row = (
            self._conn()
            .execute("SELECT uuid FROM sessions WHERE id=?", (session_id,))
            .fetchone()
        )
        return str(row[0]) if row and row[0] else ""

    def id_for_uuid(self, uuid: str) -> int | None:
        """The internal integer id for a session uuid, or None if unknown."""
        row = (
            self._conn()
            .execute("SELECT id FROM sessions WHERE uuid=?", (str(uuid),))
            .fetchone()
        )
        return int(row[0]) if row else None

    def unname(self, session_id: int) -> None:
        """Hand a user's name back to the automatic titler (`/rename`)."""
        self._conn().execute(
            "UPDATE sessions SET named=0 WHERE id=?", (session_id,)
        )

    def set_title(
        self, session_id: int, title: str, named: bool = False
    ) -> None:
        """Title the row."""
        if named:
            self._conn().execute(
                "UPDATE sessions SET title=?, updated=?, named=1 WHERE id=?",
                (title[:120], time.time(), session_id),
            )
            return
        self._conn().execute(
            "UPDATE sessions SET title=?, updated=? WHERE id=?",
            (title[:120], time.time(), session_id),
        )

    def note_ran_here(self, session_id: int, model: str) -> None:
        """Record that a turn of this conversation ran on this machine's
        server, if the row says nothing yet."""
        self._conn().execute(
            "UPDATE sessions SET model=? WHERE id=? AND COALESCE(model, '')=''",
            (model or "local", session_id),
        )

    def mark_screened(self, session_id: int) -> None:
        """Mark the row as holding text from an unprotected screen."""
        self._conn().execute(
            "UPDATE sessions SET screened=1 WHERE id=?", (session_id,)
        )

    def screened(self, session_id: int) -> bool:
        """Whether the row is marked."""
        row = (
            self._conn()
            .execute("SELECT screened FROM sessions WHERE id=?", (session_id,))
            .fetchone()
        )
        return bool(row and row[0])

    def is_named(self, session_id) -> bool:
        """Did a user name this conversation?"""
        try:
            r = (
                self._conn()
                .execute(
                    "SELECT named FROM sessions WHERE id=?", (session_id,)
                )
                .fetchone()
            )
        except Exception:  # noqa: BLE001
            return False
        return bool(r and r[0])

    def session_row(self, session_id: int):
        """One session's row, or None."""
        return (
            self._conn()
            .execute("SELECT * FROM sessions WHERE id=?", (session_id,))
            .fetchone()
        )

    def first_user_content(self, session_id: int, n: int = 2) -> list[str]:
        """The stored text of a session's first `n` user-role messages, for the
        sessions corpus: what a conversation was about is usually in its first
        turn, and reading two rows is cheaper than the whole record."""
        rows = self._conn().execute(
            "SELECT content, parts FROM messages WHERE session_id=? AND "
            "role='user' ORDER BY seq LIMIT ?",
            (session_id, n),
        )
        out = []
        for r in rows:
            c = _content(r["content"], r["parts"])
            out.append(c if isinstance(c, str) else str(c))
        return out

    def get_title(self, session_id) -> str:
        """A session's title, or ""."""
        try:
            r = (
                self._conn()
                .execute(
                    "SELECT title FROM sessions WHERE id=?", (session_id,)
                )
                .fetchone()
            )
            return (r[0] or "") if r else ""
        except Exception:  # noqa: BLE001
            return ""

    def next_seq(self, session_id: int) -> int:
        row = (
            self._conn()
            .execute(
                "SELECT COALESCE(MAX(seq), -1) + 1 AS n FROM messages "
                "WHERE session_id=?",
                (session_id,),
            )
            .fetchone()
        )
        return int(row["n"])

    def rewrite_history(
        self, session_id: int, messages: list, reason: str = "compact"
    ) -> None:
        """Replace the live conversation, keeping what it replaced."""
        c = self._conn()
        # One transaction.
        c.execute("BEGIN")
        try:
            c.execute(
                "UPDATE messages SET superseded=? WHERE session_id=? AND "
                "superseded=0",
                (REWOUND if reason == "rewind" else COMPACTED, session_id),
            )
            seq = self.next_seq(session_id)
            for i, m in enumerate(messages):
                self.add_message(
                    session_id,
                    seq + i,
                    m.role,
                    m.content,
                    tool_calls=m.tool_calls,
                    reasoning=getattr(m, "reasoning", None),
                    tool_call_id=m.tool_call_id,
                    name=m.name,
                    created=getattr(m, "at", None),
                )
        except BaseException:
            c.execute("ROLLBACK")
            raise
        c.execute("COMMIT")

    def add_message(
        self,
        session_id: int,
        seq: int,
        role: str,
        content: Any,
        tool_calls: list | None = None,
        tool_call_id: str | None = None,
        name: str | None = None,
        reasoning: str | None = None,
        created: float | None = None,
    ) -> None:
        parts = not isinstance(content, str)
        body = content if not parts else json.dumps(content, default=str)
        self._conn().execute(
            "INSERT INTO messages "
            "(session_id, seq, role, content, tool_calls, tool_call_id, "
            "name, parts, created, reasoning) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                session_id,
                seq,
                role,
                body,
                json.dumps(tool_calls, default=str) if tool_calls else None,
                tool_call_id,
                name,
                int(parts),
                created or time.time(),
                reasoning or None,
            ),
        )
        self._conn().execute(
            "UPDATE sessions SET updated=? WHERE id=?",
            (time.time(), session_id),
        )

    def add_loop_finding(
        self, session_id: int, pos: int, text: str, tone: str = "note"
    ) -> None:
        """A checker/verifier line, kept out of `messages` so it never reaches
        the model, but persisted so a resumed session can redraw it."""
        self._conn().execute(
            "INSERT INTO loop_findings "
            "(session_id, pos, text, tone, created) VALUES (?,?,?,?,?)",
            (session_id, int(pos), str(text), str(tone), time.time()),
        )

    def record_used_model(self, pm: str) -> None:
        """Remember a provider:model (or local model) the user ran on, so the
        prompt's inventory can show what has been used rather than every model
        a provider offers."""
        pm = str(pm or "").strip()
        if not pm:
            return
        self._conn().execute(
            "INSERT INTO used_models (pm, last) VALUES (?, ?) "
            "ON CONFLICT(pm) DO UPDATE SET last=excluded.last",
            (pm, time.time()),
        )

    def used_models(self) -> list[str]:
        """Every model ever used, most-recent first."""
        return [
            r[0]
            for r in self._conn().execute(
                "SELECT pm FROM used_models WHERE pm <> '' ORDER BY last DESC"
            )
        ]

    def loop_findings(self, session_id: int) -> list[sqlite3.Row]:
        return list(
            self._conn().execute(
                "SELECT pos, text, tone FROM loop_findings "
                "WHERE session_id=? ORDER BY pos, id",
                (session_id,),
            )
        )

    def spans(self, session_id: int) -> tuple[float, float]:
        r = (
            self._conn()
            .execute(
                "SELECT MIN(created) a, MAX(created) b FROM messages "
                "WHERE session_id=? AND created > 0",
                (session_id,),
            )
            .fetchone()
        )
        return float(r["a"] or 0.0), float(r["b"] or 0.0)

    def recent(
        self, limit: int = 20, scope: str | None = None
    ) -> list[sqlite3.Row]:
        """Sessions newest-first."""
        where = "WHERE n > 0"
        args: list = []
        if scope is not None:
            where += " AND s.scope = ?"
            args.append(str(scope))
        args.append(limit)
        return list(
            self._conn().execute(
                "SELECT s.*, (SELECT COUNT(*) FROM messages m "
                "             WHERE m.session_id=s.id) AS n "
                f"FROM sessions s {where} ORDER BY updated DESC LIMIT ?",
                tuple(args),
            )
        )

    def load_messages(
        self, session_id: int, include_superseded: bool = False
    ) -> list[dict]:
        """The conversation as it now stands."""
        where = "" if include_superseded else " AND superseded=0"
        rows = self._conn().execute(
            "SELECT role, content, tool_calls, tool_call_id, name, parts, "
            "reasoning, created "
            f"FROM messages WHERE session_id=?{where} ORDER BY seq",
            (session_id,),
        )
        out = []
        for r in rows:
            out.append(
                {
                    "role": r["role"],
                    "content": _content(r["content"], r["parts"]),
                    "tool_calls": json.loads(r["tool_calls"])
                    if r["tool_calls"]
                    else None,
                    "tool_call_id": r["tool_call_id"],
                    "reasoning": r["reasoning"],
                    "name": r["name"],
                    "created": r["created"],
                }
            )
        return out

    def record_rows(self, session_id: int) -> list[dict]:
        """Every row `session_search` may show, with whether it is live."""
        rows = self._conn().execute(
            "SELECT seq, role, content, parts, superseded, name, tool_calls, "
            "created "
            f"FROM messages WHERE session_id=? AND superseded!={REWOUND} "
            "ORDER BY seq",
            (session_id,),
        )
        out = []
        for r in rows:
            try:
                calls = json.loads(r["tool_calls"]) if r["tool_calls"] else []
            except (TypeError, ValueError):
                calls = []
            out.append(
                {
                    "seq": int(r["seq"]),
                    "role": r["role"],
                    "content": _content(r["content"], r["parts"]),
                    "superseded": int(r["superseded"] or 0),
                    "name": r["name"] or "",
                    "tool_calls": calls if isinstance(calls, list) else [],
                    "created": r["created"] or None,
                }
            )
        return out

    def screened_count(self, scope: str, but: int | None = None) -> int:
        """How many of a project's sessions are marked, leaving out `but`."""
        row = (
            self._conn()
            .execute(
                "SELECT COUNT(*) FROM sessions WHERE scope=? AND screened!=0 "
                "AND id!=?",
                (str(scope), -1 if but is None else int(but)),
            )
            .fetchone()
        )
        return int(row[0] or 0)

    def search_terms(
        self,
        terms: list[str],
        limit: int = 30,
        scope: str | None = None,
        unmarked: bool = False,
        keep: int | None = None,
    ) -> list[sqlite3.Row]:
        """Sessions with a message holding every one of `terms`, newest first."""
        terms = [t for t in (str(x) for x in terms) if t]
        if not terms:
            return []
        like = []
        args: list = []
        for t in terms:
            esc = t.replace("\\", "\\\\").replace("%", "\\%")
            esc = esc.replace("_", "\\_")
            like.append("m.content LIKE ? ESCAPE '\\'")
            args.append(f"%{esc}%")
        where = " AND ".join(like) + f" AND m.superseded!={REWOUND}"
        if scope is not None:
            where += " AND s.scope = ?"
            args.append(str(scope))
        if unmarked:
            where += " AND (s.screened = 0 OR s.id = ?)"
            args.append(-1 if keep is None else int(keep))
        args.append(limit)
        return list(
            self._conn().execute(
                "SELECT DISTINCT s.id, s.title, s.updated, s.started, s.uuid "
                "FROM sessions s JOIN messages m ON m.session_id=s.id "
                f"WHERE {where} ORDER BY s.updated DESC LIMIT ?",
                tuple(args),
            )
        )

    def full_record(self, session_id: int) -> list[dict]:
        rows = self._conn().execute(
            "SELECT role, content, tool_calls, tool_call_id, name, parts "
            f"FROM messages WHERE session_id=? AND superseded!={REWOUND} "
            "ORDER BY seq",
            (session_id,),
        )
        seen: set[tuple] = set()
        out = []
        for r in rows:
            key = (r["role"], r["content"], r["tool_call_id"])
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "role": r["role"],
                    "content": _content(r["content"], r["parts"]),
                    "tool_calls": json.loads(r["tool_calls"])
                    if r["tool_calls"]
                    else None,
                    "tool_call_id": r["tool_call_id"],
                    "name": r["name"],
                }
            )
        return out

    def search(
        self, needle: str, limit: int = 20, scope: str | None = None
    ) -> list[sqlite3.Row]:
        """Substring search across sessions."""
        where = "WHERE m.content LIKE ?"
        args: list = [f"%{needle}%"]
        if scope is not None:
            where += " AND s.scope = ?"
            args.append(str(scope))
        args.append(limit)
        return list(
            self._conn().execute(
                "SELECT DISTINCT s.id, s.title, s.updated, s.model "
                "FROM sessions s JOIN messages m ON m.session_id=s.id "
                f"{where} ORDER BY s.updated DESC LIMIT ?",
                tuple(args),
            )
        )

    def session_scope(self, session_id: int) -> str | None:
        """The folded project scope a session belongs to, or None if there is
        no such session."""
        row = (
            self._conn()
            .execute("SELECT scope FROM sessions WHERE id=?", (session_id,))
            .fetchone()
        )
        return None if row is None else (row["scope"] or "")

    def prune(self, keep: int = 200, keep_print: int = PRINT_KEEP) -> int:
        """Drop the oldest sessions beyond `keep`."""
        mark = "COALESCE(json_extract(settings, '$.print'), 0)"
        n = 0
        for printed, budget in ((0, keep), (1, keep_print)):
            cur = self._conn().execute(
                f"DELETE FROM sessions WHERE {mark} = ? AND id NOT IN "
                f"(SELECT id FROM sessions WHERE {mark} = ? "
                "ORDER BY updated DESC LIMIT ?)",
                (printed, printed, budget),
            )
            n += cur.rowcount or 0
        return n

    def print_sessions(self) -> set[int]:
        """The ids of the rows a `yvsai -p` run wrote."""
        rows = self._conn().execute(
            "SELECT id FROM sessions WHERE "
            "COALESCE(json_extract(settings, '$.print'), 0) = 1"
        )
        return {int(r["id"]) for r in rows}

    # -- lessons ----------------------------------------------------------

    def lesson_upsert(
        self,
        *,
        kind: str,
        trigger: str,
        lesson: str,
        scope: str = "",
        session: str = "",
        evidence: str = "",
        promote_at: int = 2,
        auto_pin: bool = True,
    ) -> dict:
        """Record an observation."""
        now = time.time()
        c = self._conn()
        row = c.execute(
            "SELECT * FROM lessons WHERE kind=? AND trigger=? AND scope=?",
            (kind, trigger, scope),
        ).fetchone()

        if row is None:
            status = (
                "pending"
                if promote_at > 1
                else ("active" if auto_pin else "awaiting")
            )
            c.execute(
                "INSERT INTO lessons (kind, trigger, lesson, scope, status, "
                "confirms, sessions, evidence, created, last_seen) "
                "VALUES (?,?,?,?,?,1,?,?,?,?)",
                (
                    kind,
                    trigger,
                    lesson,
                    scope,
                    status,
                    json.dumps([session] if session else []),
                    evidence,
                    now,
                    now,
                ),
            )
            return {
                "id": c.execute("SELECT last_insert_rowid()").fetchone()[0],
                "status": status,
                "confirms": 1,
                "new": True,
                "lesson": lesson,
                "kind": kind,
            }

        if row["status"] == "quarantined":
            return {
                "id": row["id"],
                "status": "quarantined",
                "new": False,
                "confirms": row["confirms"],
                "lesson": row["lesson"],
                "kind": kind,
            }

        seen = set(json.loads(row["sessions"] or "[]"))
        fresh_session = bool(session) and session not in seen
        if session:
            seen.add(session)
        confirms = row["confirms"] + (1 if fresh_session else 0)
        status = row["status"]

        # A DIFFERENT remedy under the same trigger is a contradiction,
        # not an update.
        if lesson.strip() and lesson.strip() != (row["lesson"] or "").strip():
            seen = {session} if session else set()
            confirms = 1
            status = "pending"

        if status == "pending" and len(seen) >= promote_at:
            status = "active" if auto_pin else "awaiting"
        c.execute(
            "UPDATE lessons SET confirms=?, sessions=?, status=?, lesson=?, "
            "last_seen=? WHERE id=?",
            (
                confirms,
                json.dumps(sorted(seen)),
                status,
                lesson,
                now,
                row["id"],
            ),
        )
        return {
            "id": row["id"],
            "status": status,
            "confirms": confirms,
            "new": False,
            "promoted": status != row["status"],
            "lesson": lesson,
            "kind": kind,
        }

    def lesson_regress(self, lesson_id: int, quarantine_at: int = 2) -> str:
        """The hint was injected and the same failure happened again."""
        c = self._conn()
        row = c.execute(
            "SELECT regress FROM lessons WHERE id=?", (lesson_id,)
        ).fetchone()
        if row is None:
            return "missing"
        n = row["regress"] + 1
        status = "quarantined" if n >= quarantine_at else None
        if status:
            c.execute(
                "UPDATE lessons SET regress=?, status=? WHERE id=?",
                (n, status, lesson_id),
            )
            return "quarantined"
        c.execute("UPDATE lessons SET regress=? WHERE id=?", (n, lesson_id))
        return "regressed"

    def lesson_find(
        self, kind: str, trigger: str, scope: str = ""
    ) -> sqlite3.Row | None:
        """Exact-key lookup."""
        return (
            self._conn()
            .execute(
                "SELECT * FROM lessons WHERE kind=? AND trigger=? "
                "AND scope IN ('', ?) AND status='active' "
                "ORDER BY (confirms - 2*regress) DESC LIMIT 1",
                (kind, trigger, scope),
            )
            .fetchone()
        )

    def lesson_health(self) -> dict:
        """How the store is doing."""
        rows = list(
            self._conn().execute(
                "SELECT status, confirms, regress, kind FROM lessons"
            )
        )
        active = [r for r in rows if r["status"] == "active"]
        harmful = [r for r in rows if r["regress"] > 0]
        return {
            "total": len(rows),
            "active": len(active),
            "quarantined": sum(
                1 for r in rows if r["status"] == "quarantined"
            ),
            "backfired": len(harmful),
            "backfire_pct": round(100 * len(harmful) / len(rows))
            if rows
            else 0,
        }

    def lessons(
        self,
        kind: str | None = None,
        status: str | None = None,
        scope: str | None = None,
        limit: int = 100,
    ) -> list[sqlite3.Row]:
        # Score decays with age so the capped budget stays current.
        # Things you stated explicitly are exempt.
        q = (
            "SELECT *, (confirms - 2*regress "
            " - CASE WHEN kind IN ('user','preference') THEN 0 "
            "        ELSE MIN(3, (strftime('%s','now') - last_seen) / 7776000.0) "
            "   END) AS score FROM lessons WHERE 1=1"
        )
        args: list = []
        if kind:
            q += " AND kind=?"
            args.append(kind)
        if status:
            q += " AND status=?"
            args.append(status)
        if scope is not None:
            q += " AND scope IN ('', ?)"
            args.append(scope)
        q += " ORDER BY status, score DESC, last_seen DESC LIMIT ?"
        args.append(limit)
        return list(self._conn().execute(q, args))

    def lesson_set_status(self, lesson_id: int, status: str) -> int:
        """Rows changed: zero when there is no such lesson, so the command
        cannot print a receipt for nothing."""
        return (
            self._conn()
            .execute(
                "UPDATE lessons SET status=? WHERE id=?", (status, lesson_id)
            )
            .rowcount
        )

    def lesson_delete(self, lesson_id: int) -> int:
        return (
            self._conn()
            .execute("DELETE FROM lessons WHERE id=?", (lesson_id,))
            .rowcount
            or 0
        )

    def forget_lessons(self) -> int:
        return self._conn().execute("DELETE FROM lessons").rowcount or 0

    def lesson_evict(self, keep: int = 64) -> int:
        """Bound the store by rule, never by rewriting."""
        return (
            self._conn()
            .execute(
                "DELETE FROM lessons WHERE id NOT IN ("
                "  SELECT id FROM lessons ORDER BY status='active' DESC, "
                "  (confirms - 2*regress) DESC, last_seen DESC LIMIT ?)",
                (keep,),
            )
            .rowcount
            or 0
        )

    def size_bytes(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0


_db: Database | None = None


def db() -> Database:
    global _db
    if _db is None:
        _db = Database()
    return _db
