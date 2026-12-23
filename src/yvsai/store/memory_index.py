"""The derived index over the pages store."""

from __future__ import annotations

import math
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pages (
    slug          TEXT PRIMARY KEY,
    kind          TEXT NOT NULL DEFAULT 'project',
    tier          TEXT NOT NULL DEFAULT 'durable',
    scope         TEXT NOT NULL DEFAULT '',
    pinned        INTEGER NOT NULL DEFAULT 0,
    body          TEXT NOT NULL DEFAULT '',
    created_at    REAL NOT NULL DEFAULT 0,
    salience      REAL NOT NULL DEFAULT 1.0,
    uses          INTEGER NOT NULL DEFAULT 0,
    last_accessed REAL NOT NULL DEFAULT 0,
    tomb          INTEGER NOT NULL DEFAULT 0,
    expires_at    REAL NOT NULL DEFAULT 0,
    tainted       INTEGER NOT NULL DEFAULT 0,
    description   TEXT NOT NULL DEFAULT ''
);
CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
    slug UNINDEXED, body, description, name, tokenize='porter unicode61'
);
CREATE TABLE IF NOT EXISTS links (
    from_slug TEXT NOT NULL,
    to_slug   TEXT NOT NULL,
    PRIMARY KEY (from_slug, to_slug)
);
CREATE INDEX IF NOT EXISTS links_to ON links(to_slug);
CREATE TABLE IF NOT EXISTS sources (
    slug    TEXT NOT NULL,
    session INTEGER NOT NULL,
    seq     INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sources_at ON sources(session, seq);
"""

# The FTS table on its own, because it is the one part of the schema that
# cannot ALTER and has to be dropped and remade when its shape moves.
_FTS = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5("
    "slug UNINDEXED, body, description, name, tokenize='porter unicode61')"
)

# A wikilink in a page body: [[slug]].
_WIKILINK = re.compile(r"\[\[([a-z0-9][a-z0-9-]{0,39})\]\]")

# The decay knobs. Small and fixed; the shape (a salience term that fades with
# age plus a use term that fades with idleness) is the ai-memory formula.
_LAMBDA = 0.02  # age decay per day
_SIGMA = 0.6  # weight of the use term
_MU = 0.04  # idle decay per day
_DECAYS = ("durable",)  # the tier that fades; session ends, pinned never


# The recency term.
_FRESH_FLOOR = 0.9
# The constant of the `exp(-days / 90)` in `freshness`. The name says half-life
# and the number is not one.
_FRESH_HALFLIFE = 90.0


def freshness(created_at: float, now: float) -> float:
    """A gentle preference for the newer of two otherwise equal pages."""
    if not created_at:
        return _FRESH_FLOOR
    days = max(0.0, (now - created_at) / 86400)
    return _FRESH_FLOOR + (1.0 - _FRESH_FLOOR) * math.exp(
        -days / _FRESH_HALFLIFE
    )


def decay_score(
    salience: float,
    uses: int,
    age_days: float,
    idle_days: float,
    lam: float = _LAMBDA,
    sigma: float = _SIGMA,
    mu: float = _MU,
) -> float:
    """A page's staying-power."""
    return salience * math.exp(-lam * age_days) + sigma * math.log(
        1 + max(uses, 0)
    ) * math.exp(-mu * idle_days)


# Words that carry no retrieval signal, and no subject either.
STOP_WORDS = frozenset(
    "the a an of and or to in on at for is are was were be been being this "
    "that these those it its as with from by how do i you we they what when "
    "why where which who can could should would will may might not no yes if "
    "then than so but".split()
)

# Two hits whose bm25 scores are within this ratio of each other are a tie, and
# a tie is what authority decides. bm25 is more-negative-is- better
_TIE_RATIO = 1.25

# Authority.
_KIND_WEIGHT = {
    "feedback": 2.0,
    "user": 1.5,
    "project": 1.0,
    "reference": 1.0,
}
_TIER_WEIGHT = {
    "durable": 1.5,
    "session": 0.5,
}


@dataclass
class Hit:
    slug: str
    score: float  # the sort key's first term: relevance, banded
    kind: str
    tier: str
    scope: str
    relevance: float = 0.0  # raw bm25 (more negative = stronger match)
    authority: float = 1.0
    pinned: bool = False
    cosine: float = 0.0


@dataclass
class PageRow:
    slug: str
    kind: str
    tier: str
    scope: str
    pinned: bool
    body: str
    # Written in a turn that read text somebody else wrote. Not a verdict,
    # a place to look first.
    tainted: bool = False
    # The one line that says what the page is about. Read by the injection
    # gate beside the body, so a page matched on it can inject.
    description: str = ""


@dataclass
class Dynamics:
    created_at: float
    salience: float
    uses: int
    last_accessed: float
    tomb: bool


def assert_fts5(conn) -> None:
    """Raise a clear error if this SQLite build lacks FTS5."""
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS _fts5_probe USING fts5(x)"
        )
    except sqlite3.OperationalError as e:
        raise RuntimeError(
            "yvsai memory needs an FTS5-enabled SQLite build; this one lacks "
            f"it ({e}). Rebuild Python/SQLite with FTS5, or install a wheel "
            "that bundles it."
        ) from e


def bare(body: str) -> bool:
    """Is this page only its headline."""
    paragraphs = [
        p for p in re.split(r"\n\s*\n", str(body or "").strip()) if p.strip()
    ]
    return len(paragraphs) < 2


def authority(
    kind: str, tier: str, pinned: bool, body: str | None = None
) -> float:
    """The deterministic ranking multiplier for a page."""
    kind_w = _KIND_WEIGHT.get(kind, 1.0)
    if body is not None and bare(body):
        kind_w = 1.0
    factor = kind_w * _TIER_WEIGHT.get(tier, 1.0)
    if pinned:
        factor *= 3.0
    return factor


def _match_terms(query: str) -> str:
    """An FTS5 MATCH expression: the query's content words OR-ed together."""
    tokens = [
        t
        for t in re.findall(r"[a-z0-9]+", query.lower())
        if t not in STOP_WORDS
    ]
    return " OR ".join(tokens)


def relevance_band(relevance: float) -> int:
    """Lower is a better match."""
    strength = max(0.0, -relevance)
    if strength < 1.0:
        return 0
    return -int(math.log(strength) / math.log(_TIE_RATIO))


class MemoryIndex:
    def __init__(self, db_path: Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        c = self._conn()
        assert_fts5(c)
        c.executescript(_SCHEMA)
        self._migrate_columns()
        c.commit()

    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(str(self.path), timeout=10.0)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA busy_timeout=5000")
            self._local.conn = c
        return c

    def _migrate_columns(self) -> None:
        """Add the decay columns to an index built before they existed."""
        have = {
            r["name"] for r in self._conn().execute("PRAGMA table_info(pages)")
        }
        cols = {
            "created_at": "REAL NOT NULL DEFAULT 0",
            "salience": "REAL NOT NULL DEFAULT 1.0",
            "uses": "INTEGER NOT NULL DEFAULT 0",
            "last_accessed": "REAL NOT NULL DEFAULT 0",
            "tomb": "INTEGER NOT NULL DEFAULT 0",
            "expires_at": "REAL NOT NULL DEFAULT 0",
            "tainted": "INTEGER NOT NULL DEFAULT 0",
            "description": "TEXT NOT NULL DEFAULT ''",
        }
        for name, decl in cols.items():
            if name not in have:
                self._conn().execute(
                    f"ALTER TABLE pages ADD COLUMN {name} {decl}"
                )
        # The FTS table cannot ALTER. One built before the description
        # and name columns, or before the stemmer.
        row = (
            self._conn()
            .execute(
                "SELECT sql FROM sqlite_master WHERE type='table' "
                "AND name='pages_fts'"
            )
            .fetchone()
        )
        sql = str((row["sql"] if row else "") or "")
        if "description" not in sql or "porter" not in sql:
            self._conn().execute("DROP TABLE IF EXISTS pages_fts")
            self._conn().execute(_FTS)
            self._conn().execute(
                "INSERT INTO pages_fts (slug, body, description, name) "
                "SELECT slug, body, description, replace(slug, '-', ' ') "
                "FROM pages"
            )

    def index(
        self,
        slug: str,
        kind: str,
        tier: str,
        body: str,
        scope: str = "",
        pinned: bool = False,
        now: float | None = None,
        expires_at: float = 0.0,
        tainted: bool = False,
        created_at: float = 0.0,
        description: str = "",
        sources: str = "",
    ) -> None:
        """Upsert a page into the index."""
        ts = time.time() if now is None else now
        with self._conn():
            self._conn().execute(
                "INSERT INTO pages "
                "(slug, kind, tier, scope, pinned, body, created_at, "
                "expires_at, tainted, description) "
                "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(slug) DO UPDATE SET "
                "kind=excluded.kind, tier=excluded.tier, scope=excluded.scope, "
                "pinned=excluded.pinned, body=excluded.body, "
                "expires_at=excluded.expires_at, "
                "tainted=pages.tainted | excluded.tainted, "
                "description=excluded.description, "
                "created_at=CASE WHEN ? > 0 THEN ? ELSE pages.created_at END",
                (
                    slug,
                    kind,
                    tier,
                    scope,
                    1 if pinned else 0,
                    body,
                    created_at or ts,
                    expires_at,
                    1 if tainted else 0,
                    str(description or ""),
                    created_at,
                    created_at,
                ),
            )
            self._conn().execute("DELETE FROM pages_fts WHERE slug=?", (slug,))
            self._conn().execute(
                "INSERT INTO pages_fts (slug, body, description, name) "
                "VALUES (?,?,?,?)",
                (slug, body, str(description or ""), slug.replace("-", " ")),
            )
            # Refresh this page's outgoing links from its body.
            # Replaced whole, so an edit that drops a [[link]]
            # drops the edge too.
            self._conn().execute(
                "DELETE FROM links WHERE from_slug=?", (slug,)
            )
            targets = {m for m in _WIKILINK.findall(body) if m != slug}
            self._conn().executemany(
                "INSERT OR IGNORE INTO links (from_slug, to_slug) VALUES (?,?)",
                [(slug, tgt) for tgt in targets],
            )
            from yvsai.store import sources as _sources

            self._conn().execute("DELETE FROM sources WHERE slug=?", (slug,))
            self._conn().executemany(
                "INSERT INTO sources (slug, session, seq) VALUES (?,?,?)",
                [(slug, s.session, s.seq) for s in _sources.parse(sources)],
            )

    def reconcile(self, store, scope: str = "", keep=None) -> None:
        """Index every current page in a PageStore, tagging it with `scope`."""
        on_disk = set(store.list())
        # Rows this scope holds for pages that are no longer on disk
        # go.
        if keep is not None:
            for slug in self._slugs_in_scope(scope):
                if slug not in keep:
                    self.remove(slug)
        for slug in on_disk:
            page = store.read(slug)
            if page is None:
                continue
            pinned = str(page.meta.get("pinned", "")).strip().lower() == "true"
            self.index(
                slug,
                page.kind,
                page.tier,
                page.body,
                scope,
                pinned,
                expires_at=_parse_expiry(page.meta.get("expires_at", "")),
                created_at=_parse_expiry(page.meta.get("created", "")),
                description=str(page.meta.get("description", "") or ""),
                sources=str(page.meta.get("sources", "") or ""),
            )
            if str(page.meta.get("tomb", "")).strip().lower() == "true":
                self.tombstone(slug)

    def _slugs_in_scope(self, scope: str) -> list[str]:
        rows = (
            self._conn()
            .execute("SELECT slug FROM pages WHERE scope=?", (scope,))
            .fetchall()
        )
        return [r["slug"] for r in rows]

    def get(self, slug: str) -> PageRow | None:
        r = (
            self._conn()
            .execute(
                "SELECT slug, kind, tier, scope, pinned, body, tainted, "
                "description FROM pages WHERE slug=?",
                (slug,),
            )
            .fetchone()
        )
        if r is None:
            return None
        return PageRow(
            slug=r["slug"],
            kind=r["kind"],
            tier=r["tier"],
            scope=r["scope"],
            pinned=bool(r["pinned"]),
            body=r["body"],
            tainted=bool(r["tainted"]),
            description=str(r["description"] or ""),
        )

    def all(self) -> list[PageRow]:
        """Every live indexed page, for building the resident prompt block."""
        rows = (
            self._conn()
            .execute(
                "SELECT slug, kind, tier, scope, pinned, body, tainted, "
                "description FROM pages WHERE tomb = 0"
            )
            .fetchall()
        )
        return [
            PageRow(
                slug=r["slug"],
                kind=r["kind"],
                tier=r["tier"],
                scope=r["scope"],
                pinned=bool(r["pinned"]),
                body=r["body"],
                tainted=bool(r["tainted"]),
                description=str(r["description"] or ""),
            )
            for r in rows
        ]

    def remove(self, slug: str) -> None:
        with self._conn():
            self._conn().execute("DELETE FROM pages WHERE slug=?", (slug,))
            self._conn().execute("DELETE FROM pages_fts WHERE slug=?", (slug,))
            # Drop the page's edges too or backlinks()/neighbors()
            # return a slug that no longer exists.
            self._conn().execute(
                "DELETE FROM links WHERE from_slug=? OR to_slug=?",
                (slug, slug),
            )
            self._conn().execute("DELETE FROM sources WHERE slug=?", (slug,))

    def cited(self, session: int, seq: int, span: int = 3) -> bool:
        """Does a live page cite this message, or one within `span` of it?"""
        row = (
            self._conn()
            .execute(
                "SELECT 1 FROM sources s JOIN pages p ON p.slug = s.slug "
                "WHERE p.tomb = 0 AND s.session = ? AND ABS(s.seq - ?) <= ? "
                "LIMIT 1",
                (int(session), int(seq), int(span)),
            )
            .fetchone()
        )
        return row is not None

    def links_from(self, slug: str) -> list[str]:
        return [
            r["to_slug"]
            for r in self._conn().execute(
                "SELECT to_slug FROM links WHERE from_slug=?", (slug,)
            )
        ]

    def backlinks(self, slug: str) -> list[str]:
        return [
            r["from_slug"]
            for r in self._conn().execute(
                "SELECT from_slug FROM links WHERE to_slug=?", (slug,)
            )
        ]

    def neighbors(self, slug: str) -> list[str]:
        """The graph signal for retrieval expansion."""
        return sorted(set(self.links_from(slug)) | set(self.backlinks(slug)))

    def clear(self) -> None:
        """Empty the index."""
        with self._conn():
            self._conn().execute("DELETE FROM pages")
            self._conn().execute("DELETE FROM pages_fts")
            self._conn().execute("DELETE FROM links")

    def set_pinned(self, slug: str, on: bool) -> None:
        with self._conn():
            self._conn().execute(
                "UPDATE pages SET pinned=? WHERE slug=?",
                (1 if on else 0, slug),
            )

    def tombstone(self, slug: str) -> None:
        """Hide a page from search and the resident block, keeping the row and
        the markdown."""
        with self._conn():
            self._conn().execute(
                "UPDATE pages SET tomb=1 WHERE slug=?", (slug,)
            )

    def demote(self, slug: str, factor: float = 0.5) -> None:
        """Lower a page's salience."""
        with self._conn():
            self._conn().execute(
                "UPDATE pages SET salience = salience * ? WHERE slug=?",
                (factor, slug),
            )

    # -- decay, reinforcement, sweep -------------------------------------

    def dynamics(self, slug: str) -> Dynamics | None:
        r = (
            self._conn()
            .execute(
                "SELECT created_at, salience, uses, last_accessed, tomb "
                "FROM pages WHERE slug=?",
                (slug,),
            )
            .fetchone()
        )
        if r is None:
            return None
        return Dynamics(
            created_at=r["created_at"],
            salience=r["salience"],
            uses=r["uses"],
            last_accessed=r["last_accessed"],
            tomb=bool(r["tomb"]),
        )

    def reinforce(self, slug: str, now: float | None = None) -> None:
        """A retrieval reinforces a page: bump uses and last_accessed, but at
        most once a minute so a burst of reads does not inflate the count."""
        ts = time.time() if now is None else now
        d = self.dynamics(slug)
        if d is None or (ts - d.last_accessed) < 60:
            return
        with self._conn():
            self._conn().execute(
                "UPDATE pages SET uses = uses + 1, last_accessed = ? "
                "WHERE slug = ?",
                (ts, slug),
            )

    def sweep(
        self,
        now: float | None = None,
        cold_threshold: float = 0.2,
        session_floor: float = 0.0,
    ) -> list[str]:
        """Tombstone every fading page below the cold threshold."""
        ts = time.time() if now is None else now
        expired = [
            r["slug"]
            for r in self._conn()
            .execute(
                "SELECT slug FROM pages "
                "WHERE tomb = 0 AND expires_at > 0 AND expires_at < ?",
                (ts,),
            )
            .fetchall()
        ]
        # Session pages from a previous session: their tier says they
        # do not survive the session that wrote them.
        if session_floor:
            expired += [
                r["slug"]
                for r in self._conn()
                .execute(
                    "SELECT slug FROM pages WHERE tomb = 0 AND tier = 'session' "
                    "AND created_at < ?",
                    (session_floor,),
                )
                .fetchall()
            ]
        rows = (
            self._conn()
            .execute(
                "SELECT slug, tier, salience, uses, created_at, last_accessed "
                "FROM pages WHERE pinned = 0 AND tomb = 0"
            )
            .fetchall()
        )
        doomed: list[str] = list(expired)
        for r in rows:
            if r["slug"] in expired:
                continue
            if r["tier"] not in _DECAYS:
                continue
            age_days = max(0.0, (ts - r["created_at"]) / 86400)
            last = r["last_accessed"] or r["created_at"]
            idle_days = max(0.0, (ts - last) / 86400)
            score = decay_score(r["salience"], r["uses"], age_days, idle_days)
            if score < cold_threshold:
                doomed.append(r["slug"])
        # A page can be both expired and a stale session page; dedupe
        # so the caller does not amend its frontmatter (or count it)
        # twice.
        doomed = list(dict.fromkeys(doomed))
        if doomed:
            with self._conn():
                self._conn().executemany(
                    "UPDATE pages SET tomb = 1 WHERE slug = ?",
                    [(s,) for s in doomed],
                )
        return doomed

    def search(self, query: str, limit: int = 10) -> list[Hit]:
        terms = _match_terms(query)
        if not terms:
            return []
        rows = (
            self._conn()
            .execute(
                "SELECT p.slug, p.kind, p.tier, p.scope, p.pinned, "
                "p.created_at, p.body, "
                "bm25(pages_fts, 0.0, 1.0, 3.0, 2.0) AS rank "
                "FROM pages_fts JOIN pages p ON p.slug = pages_fts.slug "
                "WHERE pages_fts MATCH ? AND p.tomb = 0",
                (terms,),
            )
            .fetchall()
        )
        now = time.time()
        hits = []
        order = []
        for r in rows:
            auth = authority(
                r["kind"], r["tier"], bool(r["pinned"]), r["body"]
            )
            h = Hit(
                slug=r["slug"],
                score=float(relevance_band(r["rank"])),
                kind=r["kind"],
                tier=r["tier"],
                scope=r["scope"],
                relevance=r["rank"],
                authority=auth,
                pinned=bool(r["pinned"]),
            )
            hits.append(h)
            # Relevance decides; within a band, authority, then the
            # newer page, then the slug.
            order.append(
                (
                    h.score,
                    -auth,
                    -freshness(r["created_at"], now),
                    h.slug,
                    h,
                )
            )
        order.sort(key=lambda t: t[:4])
        return [t[4] for t in order[:limit]]

    def close(self) -> None:
        """Close this thread's connection."""
        c = getattr(self._local, "conn", None)
        if c is not None:
            try:
                c.close()
            finally:
                self._local.conn = None


def _parse_expiry(value: object) -> float:
    """A frontmatter expires_at (ISO date or datetime) as an epoch, 0 when it
    is absent or unparseable."""
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        from datetime import datetime, timezone

        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0
