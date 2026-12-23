"""What an answer cited, as a block grouped by host."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

# A markdown link with an http(s) target.
_LINK = re.compile(r"\[([^\]\n]+)\]\(\s*<?(https?://[^\s>)]+)>?\s*\)")
# A bare address as a whole item: `- https://…`, `• …`, `1. …`, `<…>`, or the
# address alone on its line.
_BARE = re.compile(
    r"^\s{0,3}(?:(?:[-*+•]|\d{1,3}[.)])\s+)?"
    r"(?:<(https?://[^\s<>]+)>|(https?://[^\s<>]+?))[.,;]?\s*$"
)
# How an item with a link opens: a list marker, or the link itself (bold or
# not).
_ITEM = re.compile(r"^\s{0,3}(?:(?:[-*+•]|\d{1,3}[.)])\s|(?:\*\*|__)?\[)")

# The heading, alone on its line: `Sources`, `Sources:`, `Sources:`, `##
# Sources`. Alone is the whole of the control.
_HEAD = re.compile(
    r"^\s{0,3}(?:#{1,6}\s+)?(?:\*\*|__)?\s*sources\s*:?\s*(?:\*\*|__)?\s*$",
    re.I,
)
_HEAD_INLINE = re.compile(
    r"^\s{0,3}(?:#{1,6}\s+)?(?:\*\*|__)?\s*sources\s*:\s*(?:\*\*|__)?\s*(?=\[)",
    re.I,
)

# How much room the path column will not go below before the title gives some
# back. Under this a path is an ellipsis with a slash on it.
_PATH_MIN = 10
# The body's own indent inside the rail, and the branch glyph and the space
# after it: what a page row spends before its title starts.
_LEAD = 4


@dataclass(frozen=True, slots=True)
class Source:
    """A page an answer drew on."""

    title: str
    url: str


def parse(text: str, at_end: bool = False) -> list[Source]:
    """The Sources section at the END of an answer, as its links."""
    lines = str(text or "").splitlines()
    start, head_rest = -1, ""
    for i, line in enumerate(lines):
        if _HEAD.match(line):
            start, head_rest = i + 1, ""
        elif m := _HEAD_INLINE.match(line):
            start, head_rest = i + 1, line[m.end() :]
    if start < 0:
        return []
    out: list[Source] = list(_links(head_rest))
    for line in lines[start:]:
        if not line.strip():
            continue
        found = list(_links(line)) if _ITEM.match(line) else []
        if not found and (m := _BARE.match(line)):
            # No title to give, so none is invented: the page is
            # its path under its host (`body`), which is what a
            # user would read off the address anyway.
            found = [Source(title="", url=m.group(1) or m.group(2))]
        if not found:
            # Prose under the heading ends the section.
            return [] if at_end else out
        out.extend(found)
    return out


def _links(line: str):
    for m in _LINK.finditer(line):
        title = m.group(1).strip()
        url = m.group(2).strip()
        yield Source(title=title or host(url), url=url)


def host(url: str) -> str:
    """The site, as a user says it: no scheme, no `www.`."""
    h = (urlsplit(str(url or "")).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def path(url: str) -> str:
    """Everything after the host, with the trailing slash dropped."""
    sp = urlsplit(str(url or ""))
    p = sp.path or "/"
    if sp.query:
        p = f"{p}?{sp.query}"
    return p.rstrip("/") or "/"


def groups(srcs: list[Source]) -> list[tuple[str, list[Source]]]:
    out: dict[str, list[Source]] = {}
    for s in srcs:
        out.setdefault(host(s.url), []).append(s)
    return list(out.items())


def head(srcs: list[Source]) -> str:
    """What the folded row says: `3 pages · 2 sites`."""
    n, m = len(srcs), len(groups(srcs))
    return f"{n} page{'' if n == 1 else 's'} · {m} site{'' if m == 1 else 's'}"


def targets(srcs: list[Source]) -> dict[int, str]:
    """Body row index -> the full URL on it, for the click."""
    out: dict[int, str] = {}
    i = 0
    for _, items in groups(srcs):
        i += 1  # the host row
        for s in items:
            out[i] = s.url
            i += 1
    return out


def body(srcs: list[Source], t, cols: int) -> list[str]:
    """The tree, as rows that fit: a host, then its pages."""
    from yvsai.ui import fog
    from yvsai.ui.render import _render_to_line, esc, visible_len

    if not srcs:
        return []
    avail = max(20, cols - len(fog.GUTTER) - 2)
    room = avail - _LEAD
    longest = max((visible_len(s.title) for s in srcs if s.title), default=0)
    # The title column is as wide as it needs to be, until the path would
    # fall under what a path is worth reading at.
    title_w = max(6, min(longest, room - 2 - _PATH_MIN))
    path_w = max(4, room - 2 - title_w)

    def line(text: str, style: str) -> str:
        return _render_to_line(
            f"[{t.border}]{fog.GUTTER}[/]  [{style}]{esc(text)}[/]"
        )

    out: list[str] = []
    for site, items in groups(srcs):
        out.append(line(fog._cut(site, avail), t.label))
        for n, s in enumerate(items):
            # `└` on the last page of a host: the branch is what
            # says where one site's list ends
            branch = "└" if n == len(items) - 1 else "├"
            if not s.title:
                # A bare address: the path is the page, and it
                # takes the whole row.
                where = fog._elide(path(s.url), room)
                out.append(line(f"  {branch} {where}", t.muted))
                continue
            # Title as prose, path as an identifier
            title = fog._pad(fog._crop_tail(s.title, title_w), title_w)
            where = fog._elide(path(s.url), path_w)
            out.append(line(f"  {branch} {title}  {where}", t.muted))
    return out
