"""The embeddings service: one query vector per turn, shared by every consumer,
and page vectors kept in the background.
"""

from __future__ import annotations

import hashlib
import threading

from yvsai.backend import embedder as _E
from yvsai.backend import server as _server
from yvsai.store import vectors as _V


class Embeddings:
    def __init__(
        self, mem, embedder, vectors, enabled: bool, why_not: str = ""
    ):
        self.mem = mem
        self.embedder = embedder
        self.vectors = vectors
        self.enabled = enabled
        self.why_not = why_not
        self.model = _E.MODEL_ID
        self._last: tuple[str, list[float]] | None = None
        self._indexing: threading.Thread | None = None
        self._index_lock = threading.Lock()
        self._noticed = False
        # Named corpora as ns → {key: text}. What is WANTED; the pass
        # embeds what is stale against the stored digests.
        self._corpora: dict[str, dict[str, str]] = {}
        if self.enabled and mem is not None:
            mem.vectors = vectors
            mem.vector_model = self.model
            mem.embed_text = self.page_vector_for

    # -- construction -----------------------------------------------------

    @classmethod
    def open(
        cls,
        mem,
        settings,
        index_path,
        embedder=None,
        installed=None,
        binary=None,
    ) -> Embeddings:
        installed = installed or _E.installed
        binary = binary or _server.find_binary
        on = bool((settings or {}).get("embeddings", True))
        why = ""
        if not on:
            why = "off by setting"
        elif not installed():
            why = (
                "the model file is not installed — /server install "
                "embedder fetches it (25 MB)"
            )
        elif binary() is None:
            why = "no llama-server binary was found"
        vectors = _V.VectorIndex(index_path) if not why else None
        emb = embedder if not why else None
        if not why and emb is None:
            emb = _E.Embedder(installed=installed)
        return cls(mem, emb, vectors, enabled=not why, why_not=why)

    # -- what boot says ---------------------------------------------------

    @property
    def active(self) -> bool:
        return bool(
            self.enabled
            and self.embedder is not None
            and not self.embedder.failed
        )

    def status(self) -> str:
        """One line for boot: which case holds."""
        if not self.enabled:
            return f"embeddings: off — {self.why_not}"
        if self.embedder is not None and self.embedder.failed:
            return f"embeddings: off — {self.embedder.reason}"
        if self.embedder is not None and self.embedder.running:
            n = self.vectors.count(self.model) if self.vectors else 0
            return f"embeddings: on — {n} pages embedded"
        return (
            "embeddings: on — memory is recalled by meaning too; the "
            "embedding server starts on first need"
        )

    def take_notice(self) -> str:
        """A failure after boot, said once."""
        if self.embedder is None or not self.embedder.failed:
            return ""
        if self._noticed:
            return ""
        self._noticed = True
        return f"embeddings: off for this session — {self.embedder.reason}"

    # -- the turn's vector ------------------------------------------------

    def turn_vector(self, text: str) -> list[float] | None:
        """The vector for the user's words, computed once per text."""
        if not self.active:
            return None
        text = str(text or "").strip()
        if not text:
            return None
        if self._last is not None and self._last[0] == text:
            return self._last[1]
        vec = self.embedder.query(text)
        if vec is None:
            return None
        self._last = (text, vec)
        self.index_pages()
        return vec

    def work_vector(self, text: str) -> list[float] | None:
        """A query vector for the model's own prose between rounds."""
        if not self.active or not self.embedder.running:
            return None
        text = str(text or "").strip()
        return self.embedder.query(text) if text else None

    def page_vector_for(self, text: str) -> list[float] | None:
        """One page's vector, for a write."""
        if not self.active or not self.embedder.running:
            return None
        # The turn's wait, not the indexing thread's: a write is on the
        # turn's thread (`_E.QUERY_TIMEOUT_S`, read now so a test's
        # short wall reaches it).
        got = self.embedder.embed_each([text], timeout=_E.QUERY_TIMEOUT_S)
        return got[0] if got else None

    # -- named corpora ----------------------------------------------------

    def want(self, ns: str, items: dict) -> None:
        """Declare the texts a namespace should hold."""
        texts = {str(k): str(v or "") for k, v in (items or {}).items()}
        self._corpora[ns] = texts
        if self.vectors is not None:
            try:
                self.vectors.drop_texts(ns, keep=set(texts))
            except Exception:  # noqa: BLE001
                pass

    def rank_corpus(self, ns: str, qvec, limit: int = 10) -> list[_V.VecHit]:
        if self.vectors is None or qvec is None:
            return []
        try:
            return self.vectors.search_texts(ns, qvec, self.model, limit=limit)
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    def _digest(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:16]

    def _stale_texts(self) -> list[tuple[str, str]]:
        """(ns, key) for every wanted text without a current vector."""
        out: list[tuple[str, str]] = []
        for ns, texts in self._corpora.items():
            wanted = {k: self._digest(t) for k, t in texts.items()}
            for key in self.vectors.stale_texts(ns, wanted, self.model):
                out.append((ns, key))
        return out

    # -- the page pass ----------------------------------------------------

    def _versions(self) -> dict[str, str]:
        out = {}
        for mark in self.mem.live_marks():
            slug, _, version = mark.partition("@")
            out[slug] = version or "1"
        return out

    def index_pages(self) -> threading.Thread | None:
        """Embed every live page without a current vector, on a daemon thread."""
        if not self.active or self.mem is None or self.vectors is None:
            return None
        with self._index_lock:
            if self._indexing is not None and self._indexing.is_alive():
                return self._indexing
            stale = self.vectors.stale(self._versions(), self.model)
            texts = self._stale_texts()
            if not stale and not texts:
                self.vectors.prune()
                return None
            th = threading.Thread(
                target=self._embed, args=(stale, texts), daemon=True
            )
            self._indexing = th
            th.start()
            return th

    def _embed(self, slugs: list[str], named=()) -> None:
        versions = self._versions()
        for i in range(0, len(slugs), _E.BATCH):
            batch = slugs[i : i + _E.BATCH]
            texts, keep = [], []
            for slug in batch:
                page = self.mem.read(slug)
                if page is None:
                    continue
                desc = str(page.meta.get("description", "") or "")
                parts = _E.page_parts(desc, page.body)
                texts.extend(parts)
                keep.append((slug, len(parts)))
            if not texts:
                continue
            # A page's parts make a batch of pages several times
            # longer, and one request past what the server takes
            # fails whole
            vecs: list = []
            for j in range(0, len(texts), _E.BATCH):
                vecs.extend(self.embedder.embed_each(texts[j : j + _E.BATCH]))
            try:
                at = 0
                for slug, n in keep:
                    head, rest = vecs[at], vecs[at + 1 : at + n]
                    at += n
                    if head:
                        self.vectors.put(
                            slug,
                            versions.get(slug, "1"),
                            self.model,
                            head,
                            parts=[v for v in rest if v],
                        )
            except Exception:  # noqa: BLE001
                return
        # Then the named texts, in batches, each stored under its
        # digest.
        named = list(named)
        for i in range(0, len(named), _E.BATCH):
            batch = named[i : i + _E.BATCH]
            body = [
                self._corpora.get(ns, {}).get(key, "") for ns, key in batch
            ]
            vecs = self.embedder.embed_each(body)
            try:
                for (ns, key), text, vec in zip(
                    batch, body, vecs, strict=True
                ):
                    if vec:
                        self.vectors.put_text(
                            ns, key, self._digest(text), self.model, vec
                        )
            except Exception:  # noqa: BLE001
                return
        try:
            from yvsai.core import trace

            trace.event("embed_pages", pages=len(slugs), texts=len(named))
        except Exception:  # noqa: BLE001
            pass

    # -- drift ------------------------------------------------------------

    def drift(self, anchor: str, work: str) -> float | None:
        """Cosine between an anchor text and the recent work, or None when
        nothing can measure it."""
        if not self.active or not self.embedder.running:
            return None
        anchor, work = str(anchor or "").strip(), str(work or "").strip()
        if not anchor or not work:
            return None
        cache = self.__dict__.setdefault("_anchor_cache", {})
        av = cache.get(anchor)
        wait = _E.QUERY_TIMEOUT_S
        if av is None:
            got = self.embedder.embed_each([anchor[:1500]], timeout=wait)
            av = got[0] if got else None
            if av is None:
                return None
            if len(cache) > 32:
                cache.clear()
            cache[anchor] = av
        wv = self.embedder.embed_each([work[:1500]], timeout=wait)
        if not wv or not wv[0]:
            return None
        return _V.cosine(av, wv[0])

    # -- long pages -------------------------------------------------------

    def rank_heads(self, heads: list) -> list:
        """`[(index, cosine)]` of a paged fetch's page heads against the turn's
        question."""
        if not self.active or self._last is None or not heads:
            return []
        qv = self._last[1]
        vecs = self.embedder.embed_each([str(h) for h in heads])
        if len(vecs) != len(heads):
            return []
        out = [(i, _V.cosine(qv, v)) for i, v in enumerate(vecs) if v]
        out.sort(key=lambda t: -t[1])
        if out:
            try:
                from yvsai.core import trace

                trace.event(
                    "page_nav",
                    pages=len(heads),
                    top=[(i + 1, round(c, 3)) for i, c in out[:3]],
                )
            except Exception:  # noqa: BLE001
                pass
        return out

    # -- ranking ----------------------------------------------------------

    def rank(self, qvec, exclude=(), limit: int = 10) -> list[_V.VecHit]:
        if self.vectors is None:
            return []
        return self.vectors.search(
            qvec, self.model, limit=limit, exclude=exclude
        )

    def close(self) -> None:
        th = self._indexing
        if th is not None and th.is_alive():
            th.join(5)
        if self.embedder is not None:
            self.embedder.stop()
        if self.vectors is not None:
            self.vectors.close()


# -- tool suggestion ---------------------------------------------------------
TOOL_FLOOR = 0.35
TOOL_CAP = 3


def tool_texts(registry, deferred=()) -> dict[str, str]:
    """Name → description for every tool the model cannot call yet: the kit's
    parked built-ins and the MCP tools still deferred."""
    out: dict[str, str] = {}
    for name, tool in getattr(registry, "parked", {}).items():
        out[str(name)] = str(getattr(tool, "description", "") or "")
    for tool in deferred:
        out[str(tool.name)] = str(
            getattr(tool, "description", "")
            or getattr(tool, "title", "")
            or ""
        )
    return out


def suggest_tools(
    registry,
    qvec,
    rank,
    said: set,
    floor: float = TOOL_FLOOR,
    deferred=(),
) -> list[str]:
    """The parked or deferred tools nearest the turn that have not been named
    yet this conversation, up to `TOOL_CAP`."""
    if qvec is None:
        return []
    try:
        hits = rank("tools", qvec, limit=TOOL_CAP + 8)
    except Exception:  # noqa: BLE001
        return []
    parked = getattr(registry, "parked", {})
    names: list[str] = []
    scores: dict[str, float] = {}
    for h in hits:
        if len(names) >= TOOL_CAP:
            break
        if h.score < floor:
            break
        if h.slug in registry.tools or h.slug in said:
            continue
        if h.slug not in parked and h.slug not in deferred:
            continue
        said.add(h.slug)
        names.append(h.slug)
        scores[h.slug] = round(h.score, 3)
    if names:
        try:
            from yvsai.core import trace

            trace.event("tool_suggest", tools=names, scores=scores)
        except Exception:  # noqa: BLE001
            pass
    return names


# -- skill nudge -------------------------------------------------------------
SKILL_FLOOR = 0.45


def skill_texts(skills) -> dict[str, str]:
    """Name → description for the skills index (`skills.index.skills`)."""
    return {
        str(name): str(getattr(sk, "description", "") or "")
        for name, sk in dict(skills).items()
    }


def pick_skill(rank, qvec, nudged: set, floor: float = SKILL_FLOOR) -> str:
    """The nearest skill not yet nudged this session, above the floor, or "";
    the name is added to `nudged` so it is said once."""
    if qvec is None:
        return ""
    try:
        hits = rank("skills", qvec, limit=5)
    except Exception:  # noqa: BLE001
        return ""
    for h in hits:
        if h.score < floor:
            break
        if h.slug in nudged:
            continue
        nudged.add(h.slug)
        try:
            from yvsai.core import trace

            trace.event("skill_nudge", skill=h.slug, score=round(h.score, 3))
        except Exception:  # noqa: BLE001
            pass
        return h.slug
    return ""
