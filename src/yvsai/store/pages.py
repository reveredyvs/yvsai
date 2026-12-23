"""The pages store: markdown is the source of truth."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

_FENCE = "---"

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")

# The closed vocabularies.
KINDS = ("user", "feedback", "project", "reference")
LEGACY_KINDS = {
    "who": "user",
    "rule": "feedback",
    "fact": "project",
    "snag": "project",
    "howto": "project",
}
TIERS = ("durable", "session")


@dataclass
class Page:
    kind: str = "project"
    tier: str = "durable"
    body: str = ""
    meta: dict[str, str] = field(default_factory=dict)
    coerced: list[str] = field(default_factory=list)


def coerce_kind_tier(kind: str, tier: str) -> tuple[str, str, list[str]]:
    """Force kind/tier into the known sets, naming what was coerced."""
    coerced: list[str] = []
    kind = LEGACY_KINDS.get(kind, kind)
    if kind not in KINDS:
        coerced.append("kind")
        kind = "project"
    if tier not in TIERS:
        coerced.append("tier")
        tier = "durable"
    return kind, tier, coerced


def parse_page(text: str) -> Page:
    """Read a page's frontmatter and body from its markdown text."""
    meta, body = _split(text)
    kind, tier, coerced = coerce_kind_tier(
        meta.get("kind", "project"), meta.get("tier", "durable")
    )
    return Page(kind=kind, tier=tier, body=body, meta=meta, coerced=coerced)


def new_page(kind: str, tier: str, body: str, **meta: object) -> Page:
    """Build a page from what the model supplied, coercing kind/tier."""
    kind, tier, coerced = coerce_kind_tier(kind, tier)
    return Page(
        kind=kind,
        tier=tier,
        body=body,
        meta={k: str(v) for k, v in meta.items()},
        coerced=coerced,
    )


def emit_page(page: Page) -> str:
    """Render a page back to markdown."""
    lines = [_FENCE, f"kind: {page.kind}", f"tier: {page.tier}"]
    for key, val in page.meta.items():
        if key not in ("kind", "tier"):
            lines.append(f"{key}: {_one_line(val)}")
    lines.append(_FENCE)
    return "\n".join(lines) + "\n" + page.body


def _one_line(val: object) -> str:
    return " ".join(str(val).splitlines())


def _split(text: str) -> tuple[dict[str, str], str]:
    """Return (frontmatter dict, body) for a page's raw text."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != _FENCE:
        return {}, text.strip()
    meta: dict[str, str] = {}
    for i in range(1, len(lines)):
        if lines[i].strip() == _FENCE:
            body = "\n".join(lines[i + 1 :]).strip()
            return meta, body
        key, sep, val = lines[i].partition(":")
        if sep:
            meta[key.strip()] = val.strip()
    return meta, ""


def headline(text: str) -> str:
    """The first non-empty line."""
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


SLUG_MAX = 80


def slugify(text: str) -> str:
    """A filename-safe slug from a headline: lowercase words joined by hyphens,
    capped at `SLUG_MAX` characters on a word boundary, `note` when nothing
    survives."""
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    base = ""
    for w in words:
        joined = f"{base}-{w}" if base else w
        if len(joined) > SLUG_MAX:
            break
        base = joined
    if not base and words:
        base = words[0][:SLUG_MAX]
    return base if base and SLUG.fullmatch(base) else "note"


class PageStore:
    """The on-disk pages, under `<root>/pages/`."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def pages_dir(self) -> Path:
        return self.root / "pages"

    def versions_dir(self) -> Path:
        return self.pages_dir() / ".versions"

    def path(self, slug: str) -> Path:
        return self.pages_dir() / f"{slug}.md"

    def write(self, page: Page, name: str = "", drop: tuple = ()) -> str:
        """Persist a page, returning its slug."""
        slug = slugify(name) if name else slugify(headline(page.body))
        dest = self.path(slug)
        version = 1
        meta: dict[str, str] = {}
        if dest.exists():
            old = self.read(slug)
            old_ver = _int(old.meta.get("version") if old else "1")
            self._archive(slug, old_ver)
            version = old_ver + 1
            if old is not None:
                meta.update(old.meta)
        meta.update(page.meta)
        for key in drop:
            meta.pop(key, None)
        meta["version"] = str(version)
        stamped = Page(page.kind, page.tier, page.body, meta, page.coerced)
        self._atomic_write(dest, emit_page(stamped))
        return slug

    def move(self, old: str, new: str) -> str:
        """The page and every archived version of it under a new name, the
        version numbers kept, returning the new slug."""
        slug = slugify(new)
        src, dest = self.path(old), self.path(slug)
        if dest.exists():
            raise FileExistsError(slug)
        d = self.versions_dir()
        if d.is_dir():
            for f in list(d.glob(f"{old}.v*.md")):
                m = re.fullmatch(rf"{re.escape(old)}\.v(\d+)", f.stem)
                if m:
                    f.replace(d / f"{slug}.v{m.group(1)}.md")
        src.replace(dest)
        return slug

    def restore(self, slug: str, version: int) -> bool:
        """Make an archived version the page again, byte for byte, and drop
        every archived version from that one on."""
        d = self.versions_dir()
        src = d / f"{slug}.v{int(version)}.md"
        try:
            text = src.read_text(errors="replace")
        except OSError:
            return False
        self._atomic_write(self.path(slug), text)
        for f in list(d.glob(f"{slug}.v*.md")):
            m = re.fullmatch(rf"{re.escape(slug)}\.v(\d+)", f.stem)
            if m and int(m.group(1)) >= int(version):
                f.unlink(missing_ok=True)
        return True

    def versions(self, slug: str) -> list[Page]:
        """Superseded versions of a page, newest first."""
        d = self.versions_dir()
        if not d.is_dir():
            return []
        found: list[tuple[int, Page]] = []
        for f in d.glob(f"{slug}.v*.md"):
            m = re.fullmatch(rf"{re.escape(slug)}\.v(\d+)", f.stem)
            if m:
                found.append(
                    (
                        int(m.group(1)),
                        parse_page(f.read_text(errors="replace")),
                    )
                )
        return [p for _, p in sorted(found, reverse=True, key=lambda t: t[0])]

    def _archive(self, slug: str, version: int) -> None:
        text = self.path(slug).read_text(errors="replace")
        self._atomic_write(self.versions_dir() / f"{slug}.v{version}.md", text)

    def read(self, slug: str) -> Page | None:
        try:
            return parse_page(self.path(slug).read_text(errors="replace"))
        except OSError:
            return None

    def delete(self, slug: str) -> bool:
        """Remove a page and every superseded version of it."""
        dest = self.path(slug)
        existed = dest.exists()
        try:
            dest.unlink()
        except OSError:
            pass
        d = self.versions_dir()
        if d.is_dir():
            for f in d.glob(f"{slug}.v*.md"):
                if re.fullmatch(rf"{re.escape(slug)}\.v\d+", f.stem):
                    try:
                        f.unlink()
                    except OSError:
                        pass
        return existed

    def amend(self, slug: str, **meta_updates: object) -> bool:
        """Update a page's frontmatter in place, WITHOUT a version bump."""
        page = self.read(slug)
        if page is None:
            return False
        for k, v in meta_updates.items():
            if v is None:
                page.meta.pop(k, None)
            else:
                page.meta[k] = str(v)
        self._atomic_write(self.path(slug), emit_page(page))
        return True

    def list(self) -> list[str]:
        d = self.pages_dir()
        if not d.is_dir():
            return []
        return sorted(f.stem for f in d.glob("*.md") if SLUG.fullmatch(f.stem))

    @staticmethod
    def _atomic_write(dest: Path, text: str) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(dest.parent), prefix=".tmp-")
        try:
            with os.fdopen(fd, "w") as fh:
                fh.write(text if text.endswith("\n") else text + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, dest)
        except Exception:
            Path(tmp).unlink(missing_ok=True)
            raise


def _int(value: str | None) -> int:
    """A frontmatter integer, or 1 when it is missing or malformed."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 1
