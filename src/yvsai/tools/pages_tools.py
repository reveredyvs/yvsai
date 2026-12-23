"""The pages memory, exposed to the model."""

from __future__ import annotations

import re

from yvsai.store.memory_pages import Memory
from yvsai.store.pages import KINDS, TIERS


# `saved as <slug> [<scope> · <kind>/<tier>]`, memory_write's receipt.
_SAVED = re.compile(r"saved as (\S+) \[(\S+) · (\w+)/(\w+)\]")

_LISTED = re.compile(r"^- (\S+) \[(\w+)\]( pinned)? — (.*)$")


def _local(stamp: object, date_only: bool = False) -> str:
    """A page's stamp on the session's clock, its zone named."""
    from datetime import datetime

    raw = str(stamp or "").strip()
    if not raw:
        return ""
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        return raw[:16].replace("T", " ")
    if when.tzinfo is None:
        return raw[:10] if date_only else raw[:16].replace("T", " ")
    local = when.astimezone()
    if date_only:
        return local.strftime("%Y-%m-%d")
    return local.strftime("%Y-%m-%d %H:%M ") + (
        local.strftime("%Z") or local.strftime("%z")
    )


class _PageTool:
    """Shared schema plumbing; the registry only needs name/schema/run."""

    name = "unnamed"
    display = "Memory"
    dangerous = False
    description = ""
    parameters: dict = {"type": "object", "properties": {}}

    def __init__(self, mem: Memory):
        self.mem = mem

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def row(self, args: dict) -> str | None:
        """The page a call is about, by name."""
        return " ".join(str(args.get("name") or "").split()) or "a page"

    _DONE: dict = {}

    def view(self, args: dict, result: str) -> dict | None:
        """The default: what the call did, in a word."""
        text = str(result).strip()
        if not text or text.startswith("error"):
            return None
        first = text.split()[0]
        what = self._DONE.get(first) or first
        if first == "noted" and ":" in text:
            what = f"marked {text.rsplit(':', 1)[1].strip()}"
        return {"kind": "text", "summary": what, "short": what, "items": []}


class PageWrite(_PageTool):
    on_write = None
    stage = False
    pending: list = []
    # Its row is the write's announcement on screen, so it is never folded
    # into a run of memory calls (`Session._own_row`).
    own_row = True
    where = ""
    extra: dict = {}
    traced: dict = {}
    after = None
    name = "memory_write"
    description = (
        "Save or UPDATE a page that survives across sessions — in the same "
        "turn you learn the thing, not at the end of the task. Look at the "
        "MEMORY list in your prompt first: if a page there already covers "
        "this, pass its name and this replaces it — the old text is kept "
        "as history. Most saves are updates.\n\n"
        "A page is several paragraphs, not a line. It carries the thing "
        "itself; WHY it is true — what was seen, measured, decided or "
        "said; and HOW TO APPLY it next time. Link related pages as "
        "[[name]]. Write it as it should read a month from now, to "
        "someone who was not here. After its first line, ## headings — "
        "lesson: What happened, Cause, Cost, Next time; decision: "
        "Decision, Why, Rejected; preference: Rule, What it means, When "
        "it applies; else: What, Why we know, How to apply; last, ## "
        "History, dated lines.\n\n"
        "Save real things: a decision and its reason; a correction or a "
        "preference the user stated; how this project is set up, where it "
        "is going and what constrains it; a gotcha and what it cost; a "
        "pointer to a dashboard, ticket or document. Leave out what the "
        "code or git history already records, and the running commentary "
        "of the current task."
    )
    parameters = {
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": list(KINDS),
                "description": (
                    "user (who the person is — role, expertise, "
                    "preferences; the one kind kept globally, for every "
                    "project) | feedback (how they want the work done, "
                    "with the why; this project's store) | project (this "
                    "work: its state, decisions, constraints, gotchas, "
                    "procedures; this project's store, never global) | "
                    "reference (a pointer to something outside: a URL, a "
                    "ticket, a dashboard; this project's store)"
                ),
            },
            "tier": {
                "type": "string",
                "enum": list(TIERS),
                "description": (
                    "durable (default; fades if unread for months, a pin "
                    "keeps it) | session (gone when this session ends)"
                ),
            },
            "description": {
                "type": "string",
                "description": (
                    "one line saying what the page is about, in the words "
                    "a later search would use — indexed, and weighted "
                    "above the body"
                ),
            },
            "body": {
                "type": "string",
                "description": (
                    "the page: the thing, why, how to apply; first line "
                    "is the index entry"
                ),
            },
            "name": {
                "type": "string",
                "description": (
                    "the page this updates — a name from the MEMORY list "
                    "replaces that page and keeps the old text as history. "
                    "A name nothing uses yet starts a new page."
                ),
            },
            "pinned": {
                "type": "boolean",
                "description": "keep this page always in the prompt, no decay",
            },
            "distinct": {
                "type": "boolean",
                "description": (
                    "only after a refusal: this really is a separate note "
                    "from the page it named, and both are true"
                ),
            },
        },
        "required": ["kind", "tier", "description", "body", "name"],
    }

    def run(
        self,
        kind: str = "project",
        tier: str = "durable",
        body: str = "",
        name: str = "",
        pinned: bool = False,
        distinct: bool = False,
        description: str = "",
        **kw,
    ) -> str:
        from yvsai.core import trace

        if not (body or "").strip():
            return "error: body is empty — a page needs something to say"
        if not (name or "").strip():
            # Required, and OPTIONAL is what made adding the
            # default.
            return (
                "error: name is required — the page this writes to. Reuse "
                "a name from the MEMORY list to UPDATE that page (the old "
                "text is kept as history), or give a new short slug for a "
                "genuinely new note."
            )
        description = str(description or "").strip().splitlines()[0:1]
        description = description[0].strip() if description else ""
        if not description:
            return (
                "error: description is required — one line saying what "
                "this page is about, so it can be judged relevant later "
                "without opening it."
            )
        # Staged: recorded for approval, not applied.
        if PageWrite.stage:
            PageWrite.propose(
                kind,
                tier,
                body,
                source="the model",
                name=name,
                description=description,
            )
            # `pinned` is still not carried but the NAME is, now
            # that naming is required.
            return (
                "held for the user to approve — recorded, do not retry. "
                "/memory approve applies it. Carry on with the task."
            )
        # Whether this TURN read text somebody else wrote before the
        # model decided to remember something. Not a verdict on the
        # note.
        from yvsai.tools.registry import registry as _reg

        from yvsai.core import identity

        # Whether this note wants to REPLACE one already here
        try:
            near = None if distinct else self._near(body, name)
        except Exception:  # noqa: BLE001
            near = None
        if near is not None:
            return (
                f"error: {near[0]} already says something very close, and "
                "two live pages about one fact is how a stale value "
                f'survives. Either memory_write with name="{near[0]}" to '
                "replace it (the old text is kept as history), or "
                "memory_write again with distinct=true if both are "
                "genuinely true. Nothing was saved."
            )

        r = self.mem.write(
            kind,
            tier,
            body,
            name=name,
            pinned=bool(pinned),
            author=identity.whoami(),
            tainted=bool(getattr(_reg, "read_untrusted", False)),
            description=description,
            store=self.where,
            **self.extra,
        )
        trace.event(
            "memory_write",
            slug=r.slug,
            scope=r.scope,
            kind=kind,
            tier=tier,
            coerced=r.coerced,
            **self.traced,
        )
        if self.after is not None:
            try:
                self.after(r, kind, tier, description)
            except Exception:  # noqa: BLE001
                pass
        self._announce(f"{kind}: {r.slug}", staged=False, slug=r.slug)
        note = f"saved as {r.slug} [{r.scope} · {kind}/{tier}]"
        if r.coerced:
            note += (
                f" (coerced {', '.join(r.coerced)} to a valid value — "
                "check the kind/tier you meant)"
            )
        return note

    def _near(self, body: str, name: str):
        """The live page this note would replace (`Memory.supersedes`), asked
        before the write; a subclass narrows what may stand in its way."""
        return self.mem.supersedes(body, name)

    def row(self, args: dict) -> str | None:
        """`fog-rows-prose · Tool rows crop text…`: the page, and what it is
        about in the writer's own line."""
        from yvsai.ui import fog

        name = " ".join(str(args.get("name") or "").split())
        about = " ".join(str(args.get("description") or "").split())
        return fog.Prose(" · ".join(x for x in (name, about) if x) or "a page")

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result).strip()
        if not text or text.startswith("error"):
            return None
        if text.startswith("held for"):
            what = "held for approval"
            return {"kind": "text", "summary": what, "short": "held"}
        m = _SAVED.match(text)
        if not m:
            return None
        slug, scope, kind, tier = m.groups()
        page = None
        try:
            page = self.mem.read(slug)
        except Exception:  # noqa: BLE001
            page = None
        try:
            version = int(str((page.meta if page else {}).get("version") or 1))
        except ValueError:
            version = 1
        what = "updated" if version > 1 else "saved"
        where = "every project" if scope == "global" else "this project"
        items = []
        about = " ".join(str(args.get("description") or "").split())
        if about:
            items.append(about)
        items.append(f"{where} · {kind} · {tier}")
        if slug != str(args.get("name") or "").strip():
            items.append(f"saved under {slug}")
        if "(coerced" in text:
            items.append("a kind or tier was not valid and was replaced")
        said = f"{what} · {where}"
        return {
            "kind": "text",
            "summary": said,
            "short": what,
            "forms": [said, what],
            "items": items,
        }

    @staticmethod
    def _announce(summary: str, staged: bool, slug: str = "") -> None:
        # The slug rides along so the session can record its own save
        # as seen: a page it wrote this turn is not news to it next
        # turn.
        if PageWrite.on_write is not None:
            try:
                PageWrite.on_write(summary, staged, slug)
            except Exception:  # noqa: BLE001
                pass

    @classmethod
    def propose(
        cls,
        kind: str,
        tier: str,
        body: str,
        source: str = "you",
        author: str = "",
        name: str = "",
        description: str = "",
    ) -> None:
        """The one door for a STAGED write."""
        from yvsai.core import identity, trace
        from yvsai.store.pages import coerce_kind_tier

        kind, tier, _coerced = coerce_kind_tier(kind, tier)
        body = str(body or "").strip()
        if not body:
            return
        cls.pending.append(
            {
                "kind": kind,
                "tier": tier,
                "body": body[:2000],
                "name": name,
                "pinned": False,
                "source": source or "you",
                "author": author or identity.whoami(),
                "description": str(description or "").strip(),
            }
        )
        trace.event("memory_staged", kind=kind, tier=tier, source=source)
        cls._announce(f"proposed {kind} (from {source}): {body[:60]}", True)


class PageSearch(_PageTool):
    name = "memory_search"
    description = (
        "Search saved pages by keyword, ranked. The MEMORY list in your "
        "prompt gives each page's name and one line: search when the "
        "request refers to earlier work, a past decision or a problem this "
        "project may have met before, and when that line is not enough to "
        "tell what a page holds. Returns each match's name and first line — "
        "memory_read opens one in full."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "words to look for — be specific",
            },
            "limit": {
                "type": "integer",
                "description": "max matches to return (default 10)",
            },
        },
        "required": ["query"],
    }

    def row(self, args: dict) -> str | None:
        # The words searched for.
        from yvsai.ui import fog

        q = " ".join(str(args.get("query") or "").split())
        return fog.Prose(q) if q else "an empty search"

    def view(self, args: dict, result: str) -> dict | None:
        """A count of matches, not the first match."""
        text = str(result).strip()
        if not text or text.startswith("error"):
            return None
        if text.startswith("no matches"):
            what = "no matches"
            items = []
        elif text.startswith("every word in"):
            what = "too common"
            items = []
        else:
            hits = [ln[2:] for ln in text.splitlines() if ln.startswith("- ")]
            n = len(hits)
            what = f"{n} match{'' if n == 1 else 'es'}"
            items = [_tidy_hit(h) for h in hits]
        return {"kind": "text", "summary": what, "short": what, "items": items}

    # Set by the session when the embedder is on: the query's vector, so
    # the hits inside a bm25 band are ordered by meaning.
    embed_query = None

    def run(self, query: str = "", limit: int = 10, **kw) -> str:
        from yvsai.store.pages import headline

        query = (query or "").strip()
        if not query:
            return "error: query is empty"
        if not _searchable(query):
            return (
                f"every word in {query!r} is too common to search on — use "
                "words the page itself would contain, or memory_list for "
                "every page"
            )
        qvec = None
        if PageSearch.embed_query is not None:
            try:
                qvec = PageSearch.embed_query(query)
            except Exception:  # noqa: BLE001
                qvec = None
        hits = self.mem.search(query, limit=limit or 10, qvec=qvec)
        if not hits:
            return f"no matches for {query!r} — memory_list shows every page"
        lines = []
        for h in hits:
            page = self.mem.read(h.slug)
            first = headline(page.body) if page else ""
            lines.append(f"- {h.slug} [{h.kind}] {first[:100]}")
        return "\n".join(lines)


def _tidy_hit(hit: str) -> str:
    m = re.match(r"^(\S+) \[(\w+)\] ?(.*)$", hit)
    if not m:
        return hit
    slug, kind, first = m.groups()
    return f"{slug} · {kind}" + (f" — {first}" if first else "")


def _searchable(query: str) -> bool:
    """Whether any word of `query` survives the index's stop list."""
    import re

    from yvsai.store.memory_index import STOP_WORDS

    return any(
        t not in STOP_WORDS for t in re.findall(r"[a-z0-9]+", query.lower())
    )


class PageList(_PageTool):
    """Every saved page, read now."""

    name = "memory_list"
    MAX_ROWS = 60
    description = (
        "Every saved page as it stands now — name, kind, what it is about, "
        "whether it is pinned, when it was saved and last updated, when "
        "it was last read — about the user "
        "(every project) and about this project. The MEMORY list in your "
        "prompt is as of this session's start, so a page saved since, by "
        "you or another session, is not on it. Use this "
        "when asked what you remember, when the list is not enough to "
        "find a page, and before saving, to find the page to update. "
        "memory_read opens one in full."
    )
    parameters = {
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": list(KINDS),
                "description": "only pages of this kind; omit for all",
            },
        },
        "required": [],
    }

    def row(self, args: dict) -> str | None:
        kind = " ".join(str(args.get("kind") or "").split())
        return f"{kind} pages" if kind else "every page"

    def view(self, args: dict, result: str) -> dict | None:
        """The count: the rows are behind the fold."""
        text = str(result).strip()
        if not text or text.startswith("error"):
            return None
        kind = str(args.get("kind") or "").strip()
        short = ""
        if text.startswith("no pages"):
            what = "no pages"
        elif text.startswith(f"no {kind} pages"):
            what, short = f"no {kind} pages", "no pages"
        else:
            first = text.splitlines()[0].split(" — ")[0]
            what = first.replace(f"{kind} page", "page") if kind else first
        items = []
        for ln in text.splitlines()[1:]:
            m = _LISTED.match(ln)
            if m:
                slug, k, pin, rest = m.groups()
                items.append(
                    f"{slug} · {k}{' · pinned' if pin else ''} — {rest}"
                )
            elif ln.endswith(":"):
                items.append(ln)
            elif ln.startswith("…and "):
                items.append(ln.split(" — ")[0])
        return {
            "kind": "text",
            "summary": what,
            "short": short or what,
            "items": items,
        }

    def run(self, kind: str = "", **kw) -> str:
        import time

        from yvsai.store.pages import headline

        kind = (kind or "").strip().lower()
        if kind and kind not in KINDS:
            return f"error: kind must be one of {', '.join(KINDS)}"
        every = self.mem.rows()
        rows = [r for r in every if not kind or r.kind == kind]
        if not every:
            return (
                "no pages in either store — nothing has been saved about "
                "the user or this project yet"
            )
        if not rows:
            return (
                f"no {kind} pages ({len(every)} of other kinds — "
                "memory_list with no kind lists them)"
            )

        def line(r) -> str:
            page = self.mem.read(r.slug)
            about = ""
            if page is not None:
                about = str(page.meta.get("description", "") or "").strip()
                about = about or headline(page.body)
            about = " ".join(about.split())
            if len(about) > 100:
                about = about[:99] + "…"
            dyn = self.mem.index.dynamics(r.slug)
            seen = dyn.last_accessed if dyn is not None else 0.0
            read = (
                f"read {_ago(time.time() - seen)} ago"
                if seen
                else ("never read")
            )
            pin = " pinned" if r.pinned else ""
            dates = ""
            if page is not None:
                c = str(page.meta.get("created", "") or "")
                u = str(page.meta.get("updated", "") or "")
                if c:
                    dates += f" · saved {_local(c, date_only=True)}"
                if u and u != c:
                    dates += f" · updated {_local(u, date_only=True)}"
            return f"- {r.slug} [{r.kind}]{pin} — {about}{dates} · {read}"

        mine = [r for r in rows if r.scope == "global"]
        here = [r for r in rows if r.scope != "global"]
        order = lambda r: (
            not r.pinned,
            KINDS.index(r.kind)  # noqa: E731
            if r.kind in KINDS
            else len(KINDS),
            r.slug,
        )
        what = f"{kind} " if kind else ""
        out = [
            f"{len(rows)} {what}page{'' if len(rows) == 1 else 's'} — "
            f"{len(mine)} about the user, {len(here)} in this project "
            "(read now; memory_read(name) opens one)"
        ]
        shown = 0
        for label, group in (
            ("about you — every project:", mine),
            ("this project:", here),
        ):
            if not group or shown >= self.MAX_ROWS:
                continue
            out.append(label)
            for r in sorted(group, key=order):
                if shown >= self.MAX_ROWS:
                    break
                out.append(line(r))
                shown += 1
        if shown < len(rows):
            out.append(
                f"…and {len(rows) - shown} more — kind= narrows the list, "
                "memory_search finds a page by its words"
            )
        return "\n".join(out)


def _ago(secs: float) -> str:
    secs = max(0, int(secs))
    if secs < 3600:
        return f"{max(1, secs // 60)}m"
    if secs < 86400:
        return f"{secs // 3600}h"
    return f"{secs // 86400}d"


def _sources(page) -> str:
    """Empty for a page that names none."""
    from yvsai.store import sources

    srcs = sources.parse(str(page.meta.get("sources", "") or ""))
    if not srcs:
        return ""
    return "\n" + "\n".join(sources.line(s) for s in srcs)


def _judged(page) -> str:
    """What the memory pass judged of a page: its status and confidence, as it
    wrote them."""
    status = str(page.meta.get("status", "") or "").strip()
    confidence = str(page.meta.get("confidence", "") or "").strip()
    if not status and not confidence:
        return ""
    said = ", ".join(
        x
        for x in (status, f"confidence {confidence}" if confidence else "")
        if x
    )
    return f"\njudged: {said} (the memory pass's own estimate)"


class PageRead(_PageTool):
    name = "memory_read"
    description = (
        "Open one saved page in full by its name. Read the page before you "
        "act on what a name or a search line suggests — the reasoning and "
        "how to apply it are in the page, not in its first line. The "
        "footer gives its version and when it was saved and updated, in "
        "the session's time zone; every earlier version is kept, and "
        "version=N opens one as it was."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "the page's name"},
            "version": {
                "type": "integer",
                "description": (
                    "an earlier version to open as it was; omit for the "
                    "page as it stands"
                ),
            },
        },
        "required": ["name"],
    }

    def header(self, args: dict) -> str:
        return str(args.get("name", ""))

    def _revision_line(self, name: str, page) -> str:
        try:
            version = int(str(page.meta.get("version", "") or 0))
        except ValueError:
            version = 0
        if not version:
            return ""

        def at(key: str) -> str:
            return str(page.meta.get(key, "") or "")

        saved, when, before = (
            at("created"),
            at("updated"),
            at("previous_update"),
        )
        line = f"\n\n— version {version}"
        if saved:
            line += f", saved {_local(saved)}"
        if when and when != saved:
            line += f", updated {_local(when)}"
        if before and before != saved:
            line += f" (before that {_local(before)})"
        if version > 1:
            line += f"; earlier versions open with version=1…{version - 1}"
        seen = self.__dict__.setdefault("_read_versions", {})
        before = seen.get(name)
        if before and before != version:
            line += (
                f"; changed since you last read it (v{before} → v{version})"
            )
        seen[name] = version
        return line

    def _old(self, name: str, want: int, now: int) -> str:
        """An archived version, said to be one, with its own stamps."""
        kept = self.mem.archived(name)
        old = self.mem.version_of(name, want) if want in kept else None
        if old is None:
            have = ", ".join(str(v) for v in kept) or "none"
            return (
                f"error: {name!r} has no version {want} — earlier versions "
                f"kept: {have}; the page as it stands is version {now}"
            )
        when = _local(old.meta.get("updated") or old.meta.get("created"))
        return (
            old.body
            + f"\n\n— version {want} of {now}"
            + (f", written {when}" if when else "")
            + "; superseded — memory_read without version opens the page"
            " as it stands"
        )

    def view(self, args: dict, result: str) -> dict | None:
        """A size: the name is already on the header line above it."""
        text = str(result)
        if text.startswith("error"):
            return None
        size = len(text)
        how = f"{size / 1024:.1f} kB" if size >= 1024 else f"{size} B"
        return {"kind": "text", "summary": how, "short": how, "items": []}

    def _open(self, name: str):
        """The page by name; a subclass may look in a second store."""
        return self.mem.open(name)

    def run(self, name: str = "", version: int = 0, **kw) -> str:
        name = (name or "").strip()
        if not name:
            return "error: name is required"
        page = self._open(name)
        if page is None:
            return f"error: no page named {name!r} — try memory_search"
        try:
            want = int(version or 0)
        except (TypeError, ValueError):
            return "error: version must be a whole number"
        try:
            now = int(str(page.meta.get("version", "") or 1))
        except ValueError:
            now = 1
        if want and want != now:
            return self._old(name, want, now)
        body = (
            page.body
            + self._revision_line(name, page)
            + _judged(page)
            + _sources(page)
        )
        if str(page.meta.get("description", "")).strip():
            return body
        # A page from before the field existed
        from yvsai.core import provenance

        return (
            body
            + "\n\n"
            + provenance.system_note(
                "[System: this page has no description. When you next update "
                "it, give it one line saying what it is about, in the words a "
                "later search would use.]",
                kind="memory",
            )
        )


class PagePin(_PageTool):
    _DONE = {"pinned": "pinned", "unpinned": "unpinned"}
    name = "memory_pin"
    description = (
        "Pin a page so it stays in the prompt in full and never decays, or "
        "unpin it. Pin the handful of things you always need in view; leave "
        "the rest to search."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "the page's name"},
            "on": {
                "type": "boolean",
                "description": "true to pin (default), false to unpin",
            },
        },
        "required": ["name"],
    }

    def run(self, name: str = "", on: bool = True, **kw) -> str:
        from yvsai.core import trace

        if not self.mem.pin((name or "").strip(), on=bool(on)):
            return f"error: no page named {name!r}"
        trace.event("memory_pin", slug=name, on=bool(on))
        return f"{'pinned' if on else 'unpinned'} {name}"


class PageForget(_PageTool):
    _DONE = {"deleted": "deleted"}
    name = "memory_forget"
    description = (
        "Delete a page: the note, its earlier versions and its index entry "
        "are removed from disk at once. There is no undo and nothing keeps "
        "a copy, so use it when the user asks for something to be gone — "
        "for a note that is merely stale or wrong, memory_feedback hides it "
        "without destroying it."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "the page's name"},
        },
        "required": ["name"],
    }

    def run(self, name: str = "", **kw) -> str:
        from yvsai.core import trace

        if not self.mem.forget((name or "").strip()):
            return f"error: no page named {name!r}"
        trace.event("memory_forget", slug=name)
        return f"deleted {name} — the page and its versions are gone"


class PageFeedback(_PageTool):
    name = "memory_feedback"
    description = (
        "Mark how a page held up: helpful (reinforce), stale (aging out), "
        "or wrong (tombstone). Call it when a retrieved page proved right "
        "or misleading — the store learns what to keep from this."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "the page's name"},
            "verdict": {
                "type": "string",
                "enum": ["helpful", "stale", "wrong"],
                "description": "helpful | stale | wrong",
            },
        },
        "required": ["name", "verdict"],
    }

    def run(self, name: str = "", verdict: str = "", **kw) -> str:
        from yvsai.core import trace

        verdict = (verdict or "").strip().lower()
        if verdict not in ("helpful", "stale", "wrong"):
            return "error: verdict must be helpful, stale, or wrong"
        if not self.mem.feedback((name or "").strip(), verdict):
            return f"error: no page named {name!r}"
        trace.event("memory_feedback", slug=name, verdict=verdict)
        return f"noted {name}: {verdict}"


def write_tools(mem: Memory) -> list:
    return [
        PageWrite(mem),
        PagePin(mem),
        PageForget(mem),
        PageFeedback(mem),
    ]


def read_tools(mem: Memory) -> list:
    return [PageList(mem), PageSearch(mem), PageRead(mem)]
