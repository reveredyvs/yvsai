"""Page vectors, beside the FTS table in the same index.db."""

from __future__ import annotations

import math
import operator
import sqlite3
import struct
import threading
from dataclasses import dataclass
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS vectors (
    slug    TEXT PRIMARY KEY,
    version TEXT NOT NULL DEFAULT '1',
    model   TEXT NOT NULL DEFAULT '',
    dims    INTEGER NOT NULL DEFAULT 0,
    vec     BLOB NOT NULL,
    parts   INTEGER NOT NULL DEFAULT -1,
    parts_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS parts (
    slug    TEXT NOT NULL,
    n       INTEGER NOT NULL,
    vec     BLOB NOT NULL,
    PRIMARY KEY (slug, n)
);
CREATE TABLE IF NOT EXISTS texts (
    ns      TEXT NOT NULL,
    key     TEXT NOT NULL,
    digest  TEXT NOT NULL DEFAULT '',
    model   TEXT NOT NULL DEFAULT '',
    vec     BLOB NOT NULL,
    PRIMARY KEY (ns, key)
);
"""


@dataclass
class Stored:
    version: str
    model: str
    vec: list[float]


@dataclass
class VecHit:
    slug: str
    score: float  # cosine, 1.0 is identical
    pinned: bool = False


def normalise(vec) -> list[float]:
    """The unit vector, or the zero vector unchanged."""
    v = [float(x) for x in vec]
    n = math.sqrt(sum(x * x for x in v))
    if n == 0.0:
        return v
    return [x / n for x in v]


def _dot(a, b) -> float:
    try:
        import numpy as np  # noqa: PLC0415

        return float(
            np.dot(np.asarray(a, dtype=float), np.asarray(b, dtype=float))
        )
    except ImportError:
        return float(sum(map(operator.mul, a, b)))


def cosine(a, b) -> float:
    return _dot(normalise(a), normalise(b))


def pack(vec) -> bytes:
    v = normalise(vec)
    return struct.pack(f"<{len(v)}f", *v)


def unpack(blob: bytes) -> list[float]:
    n = len(blob) // 4
    return list(struct.unpack(f"<{n}f", blob[: n * 4]))


class VectorIndex:
    def __init__(self, db_path: Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Per-thread connections, like MemoryIndex: opened at boot on
        # the UI thread, read from the turn's worker and the embedding
        # thread.
        self._local = threading.local()
        c = self._conn()
        c.executescript(_SCHEMA)
        c.commit()
        self._migrate(c)

    @staticmethod
    def _migrate(c) -> None:
        """Give an index.db from the one-vector schema its two parts columns."""
        cols = {r[1] for r in c.execute("PRAGMA table_info(vectors)")}
        for name, decl in (
            ("parts", "INTEGER NOT NULL DEFAULT -1"),
            ("parts_at", "TEXT NOT NULL DEFAULT ''"),
        ):
            if name in cols:
                continue
            try:
                c.execute(f"ALTER TABLE vectors ADD COLUMN {name} {decl}")
                c.commit()
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise

    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(str(self.path), timeout=10.0)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA busy_timeout=5000")
            self._local.conn = c
        return c

    def put(
        self, slug: str, version: str, model: str, vec, parts=None
    ) -> None:
        """Store a page's head vector and, with `parts`, the vectors of the
        rest of it."""
        blob = pack(vec)
        kept = [pack(p) for p in (parts or ()) if p]
        n = -1 if parts is None else len(kept)
        at = "" if parts is None else str(version)
        with self._conn():
            self._conn().execute(
                "INSERT INTO vectors (slug, version, model, dims, vec, parts, "
                "parts_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT(slug) DO UPDATE "
                "SET version=excluded.version, model=excluded.model, "
                "dims=excluded.dims, vec=excluded.vec, parts=excluded.parts, "
                "parts_at=excluded.parts_at",
                (slug, str(version), model, len(blob) // 4, blob, n, at),
            )
            self._conn().execute("DELETE FROM parts WHERE slug=?", (slug,))
            self._conn().executemany(
                "INSERT INTO parts (slug, n, vec) VALUES (?,?,?)",
                [(slug, i, b) for i, b in enumerate(kept, 1)],
            )

    def get_parts(self, slug: str) -> list[list[float]]:
        """The vectors of a page past its head, in order; [] for a page with
        none, or none known."""
        rows = (
            self._conn()
            .execute("SELECT vec FROM parts WHERE slug=? ORDER BY n", (slug,))
            .fetchall()
        )
        return [unpack(r["vec"]) for r in rows]

    def get(self, slug: str) -> Stored | None:
        r = (
            self._conn()
            .execute(
                "SELECT version, model, vec FROM vectors WHERE slug=?", (slug,)
            )
            .fetchone()
        )
        if r is None:
            return None
        return Stored(str(r["version"]), str(r["model"]), unpack(r["vec"]))

    def count(self, model: str) -> int:
        r = (
            self._conn()
            .execute(
                "SELECT COUNT(*) AS n FROM vectors WHERE model=?", (model,)
            )
            .fetchone()
        )
        return int(r["n"]) if r else 0

    def stale(self, marks: dict, model: str) -> list[str]:
        """The slugs in `marks` (slug → version) with no vector, a vector from
        another model, one from an older version, or parts not yet known."""
        have = {
            r["slug"]: (
                str(r["version"]),
                str(r["model"]),
                int(r["parts"]) >= 0 and r["parts_at"] == r["version"],
            )
            for r in self._conn().execute(
                "SELECT slug, version, model, parts, parts_at FROM vectors"
            )
        }
        out = []
        for slug, version in marks.items():
            got = have.get(slug)
            if got != (str(version), model, True):
                out.append(slug)
        return sorted(out)

    def remove(self, slug: str) -> None:
        with self._conn():
            self._conn().execute("DELETE FROM vectors WHERE slug=?", (slug,))
            self._conn().execute("DELETE FROM parts WHERE slug=?", (slug,))

    def prune(self) -> list[str]:
        """Drop the rows whose page is gone from `pages`."""
        rows = (
            self._conn()
            .execute(
                "SELECT v.slug FROM vectors v LEFT JOIN pages p ON p.slug = v.slug "
                "WHERE p.slug IS NULL"
            )
            .fetchall()
        )
        gone = [r["slug"] for r in rows]
        # Parts whose head is gone: by a peer's delete, or a terminal
        # on the one-vector code removing the row. Read first and
        # written only when there are any.
        orphans = [
            r["slug"]
            for r in self._conn().execute(
                "SELECT DISTINCT slug FROM parts WHERE slug NOT IN "
                "(SELECT slug FROM vectors)"
            )
        ]
        if gone or orphans:
            with self._conn():
                self._conn().executemany(
                    "DELETE FROM vectors WHERE slug=?", [(s,) for s in gone]
                )
                self._conn().executemany(
                    "DELETE FROM parts WHERE slug=?",
                    [(s,) for s in {*gone, *orphans}],
                )
        return gone

    def search(
        self, qvec, model: str, limit: int | None = 10, exclude=()
    ) -> list[VecHit]:
        """Every live page of `model` scored against `qvec`, best first;
        `limit=None` returns them all."""
        q = normalise(qvec)
        if not any(q):
            return []
        exclude = set(exclude)
        rows = (
            self._conn()
            .execute(
                "SELECT v.slug, v.vec, p.pinned FROM vectors v "
                "JOIN pages p ON p.slug = v.slug "
                "WHERE v.model = ? AND p.tomb = 0",
                (model,),
            )
            .fetchall()
        )
        best: dict[str, VecHit] = {}
        for r in rows:
            if r["slug"] in exclude:
                continue
            best[r["slug"]] = VecHit(
                r["slug"], _dot(q, unpack(r["vec"])), bool(r["pinned"])
            )
        # A page scores by the best of its vectors: the head above, and
        # the parts of a long page here.
        for r in self._conn().execute(
            "SELECT pt.slug, pt.vec FROM parts pt "
            "JOIN vectors v ON v.slug = pt.slug "
            "JOIN pages p ON p.slug = pt.slug "
            "WHERE v.model = ? AND p.tomb = 0 AND v.parts_at = v.version",
            (model,),
        ):
            hit = best.get(r["slug"])
            if hit is not None:
                hit.score = max(hit.score, _dot(q, unpack(r["vec"])))
        out = sorted(best.values(), key=lambda h: (-h.score, h.slug))
        return out if limit is None else out[:limit]

    # -- named texts: tool descriptions, skill lines, test docstrings
    # ------

    def put_text(
        self, ns: str, key: str, digest: str, model: str, vec
    ) -> None:
        with self._conn():
            self._conn().execute(
                "INSERT INTO texts (ns, key, digest, model, vec) "
                "VALUES (?,?,?,?,?) ON CONFLICT(ns, key) DO UPDATE SET "
                "digest=excluded.digest, model=excluded.model, "
                "vec=excluded.vec",
                (ns, key, str(digest), model, pack(vec)),
            )

    def stale_texts(self, ns: str, wanted: dict, model: str) -> list[str]:
        """The keys in `wanted` (key → digest) with no vector, another model's,
        or an older digest's."""
        have = {
            r["key"]: (str(r["digest"]), str(r["model"]))
            for r in self._conn().execute(
                "SELECT key, digest, model FROM texts WHERE ns=?", (ns,)
            )
        }
        return sorted(
            k
            for k, digest in wanted.items()
            if have.get(k) != (str(digest), model)
        )

    def drop_texts(self, ns: str, keep) -> list[str]:
        """Remove every key of `ns` not in `keep`."""
        keep = set(keep)
        rows = (
            self._conn()
            .execute("SELECT key FROM texts WHERE ns=?", (ns,))
            .fetchall()
        )
        gone = [r["key"] for r in rows if r["key"] not in keep]
        if gone:
            with self._conn():
                self._conn().executemany(
                    "DELETE FROM texts WHERE ns=? AND key=?",
                    [(ns, k) for k in gone],
                )
        return gone

    def search_texts(
        self, ns: str, qvec, model: str, limit: int | None = 10
    ) -> list[VecHit]:
        q = normalise(qvec)
        if not any(q):
            return []
        rows = (
            self._conn()
            .execute(
                "SELECT key, vec FROM texts WHERE ns=? AND model=?",
                (ns, model),
            )
            .fetchall()
        )
        out = [VecHit(r["key"], _dot(q, unpack(r["vec"]))) for r in rows]
        out.sort(key=lambda h: (-h.score, h.slug))
        return out if limit is None else out[:limit]

    def close(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            try:
                c.close()
            finally:
                self._local.conn = None
