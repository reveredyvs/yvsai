"""A fetched page, turned into something worth putting in a prompt."""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

# A page larger than this is a download, not a document. The cap is on the
# *output*, not the fetch: a 2 MB HTML file can extract to two paragraphs.
MAX_CHARS = 40_000

MIN_READABLE = 120
SHELL_BYTES = 2_000

# The sentence the shell refusal is built on, shared with the note that names a
# browser tool
SHELL_MARK = (
    "no readable text in it. The page probably renders with JavaScript"
)

# A sign-in page: a password field and almost nothing else.
LOGIN_WALL = "This page answered with a sign-in form"
WALL_CHARS = 1_500
_PASSWORD = re.compile(r"<input[^>]+type=[\"']?password", re.I)

# Links and no prose.
THIN_PAGE = "This page came back as links and almost no text"
_LINKISH = re.compile(r"!?\[[^\]]*\]\([^)]*\)")

# Types we convert rather than refuse. Everything else is named and refused,
# the way read_file refuses a binary rather than filling the turn with bytes.
_TEXTUAL = (
    "text/",
    "application/json",
    "application/xml",
    "+json",
    "+xml",
    "application/javascript",
    "application/x-yaml",
)


@dataclass
class Readable:
    """What the fetch tool hands back."""

    url: str
    title: str
    content_type: str
    markdown: str
    truncated: bool = False
    pages: int = 1
    # The first HEAD_CHARS of every page, only past NAV_PAGES pages, so the
    # fetch tool can say which other pages bear on the question.
    heads: list = field(default_factory=list)
    refused: bool = False


def _decode(body: bytes, content_type: str) -> str:
    """Bytes to text, preferring what the page says about itself."""
    m = re.search(r"charset=([\w\-]+)", content_type or "", re.I)
    if not m:
        head = body[:4096].decode("ascii", "replace")
        m = re.search(r"""charset=["']?([\w\-]+)""", head, re.I)
    for enc in ([m.group(1)] if m else []) + ["utf-8", "latin-1"]:
        try:
            return body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", "replace")


# Elements that are furniture wherever they appear. Readability scores by text
# density, which keeps a wordy cookie banner sitting beside the article.
_FURNITURE_TAGS = (
    "script",
    "style",
    "noscript",
    "iframe",
    "svg",
    "form",
    "nav",
    "footer",
    "aside",
    "template",
)
# A word in a class or an id, not a substring. The `hidden` attribute those
# toasts carry is the fix not taken.
_FURNITURE_ATTR = re.compile(
    r"cookie|consent|gdpr|banner|newsletter|subscribe|signup|paywall|"
    r"social|share|related|sidebar|promo|advert|\bads?\b|popup|modal|"
    r"breadcrumb|skip-link|\bflash(?:es)?\b|\btoast\b",
    re.I,
)


_CONTENT_FURNITURE = ("aside",)


def _strip_furniture(page: str, keep: tuple[str, ...] = ()) -> str:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(page, "html.parser")
    for el in soup.find_all([t for t in _FURNITURE_TAGS if t not in keep]):
        el.decompose()
    for el in soup.find_all(attrs={"class": _FURNITURE_ATTR}):
        el.decompose()
    for el in soup.find_all(attrs={"id": _FURNITURE_ATTR}):
        el.decompose()
    for el in soup.find_all(
        attrs={
            "role": re.compile(
                r"banner|navigation|complementary|contentinfo", re.I
            )
        }
    ):
        el.decompose()
    # A page header outside the article is the logo and the login links.
    # One inside <article> or <main> usually holds the title, so it stays.
    for el in soup.find_all("header"):
        if not el.find_parent(["article", "main"]):
            el.decompose()
    for el in soup.find_all("img"):
        if (el.get("src") or "").strip().lower().startswith("data:"):
            el.decompose()
    return str(soup)


# The tags whose contents no reader wants under any layout.
_SCRIPT_TAGS = ("script", "style", "noscript", "template", "svg")


def _strip_light(page: str) -> str:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(page, "html.parser")
    for el in soup.find_all(_SCRIPT_TAGS):
        el.decompose()
    for el in soup.find_all("img"):
        if (el.get("src") or "").strip().lower().startswith("data:"):
            el.decompose()
    return str(soup)


def html_to_markdown(page: str, url: str = "") -> tuple[str, str]:
    """(title, markdown) for one HTML document."""
    from readability import Document

    cleaned = _strip_furniture(page)
    if _gutted(cleaned, page):
        cleaned = _strip_furniture(page, keep=_CONTENT_FURNITURE)
        if _gutted(cleaned, page):
            cleaned = _strip_light(page)
    doc = Document(cleaned)
    title = (doc.short_title() or "").strip()
    try:
        article = doc.summary(html_partial=True)
    except Exception:  # noqa: BLE001
        article = cleaned
    if _collapsed(article, cleaned):
        # The extractor threw the page away.
        article = cleaned

    from bs4 import BeautifulSoup

    soup = BeautifulSoup(article, "html.parser")
    if url:
        for tag, attr in (("a", "href"), ("img", "src")):
            for el in soup.find_all(tag):
                if el.get(attr):
                    el[attr] = urljoin(url, el[attr])

    from markdownify import markdownify

    md = markdownify(str(soup), heading_style="ATX", bullets="-")
    md = _recover_tables(cleaned, md, url)
    md = _strip_residue(md)
    md = re.sub(r"\n{3,}", "\n\n", md).strip()
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
        title = html.unescape(m.group(1)).strip() if m else ""
    return title, md


_RESIDUE = re.compile(
    r"^[ \t]*(?:#+[ \t]*|\[?(?:skip[ \t]+)?advertisement\]?(?:\([^)\n]*\))?"
    r"|\[?skip[ \t]+to[ \t]+(?:main[ \t]+)?content\]?"
    r"(?:\([^)\n]*\))?"
    r"[ \t]*)$\n?",
    re.I | re.M,
)


def _strip_residue(md: str) -> str:
    """Drop the residue lines, in prose only."""
    parts = md.split("```")
    for i in range(0, len(parts), 2):
        parts[i] = _RESIDUE.sub("", parts[i])
    return "```".join(parts)


def _visible_len(markup: str) -> int:
    from bs4 import BeautifulSoup

    return len(BeautifulSoup(markup, "html.parser").get_text(" ", strip=True))


# How little the extractor may return before we stop believing it. readability
# is built for articles and scores by prose density
COLLAPSE_RATIO = 0.25
COLLAPSE_FLOOR = 400


def _collapsed(extracted: str, cleaned: str) -> bool:
    ext, full = _visible_len(extracted), _visible_len(cleaned)
    if full < 150:
        return False  # nothing much either way
    return ext < COLLAPSE_FLOOR or (ext / full) < COLLAPSE_RATIO


def _gutted(cleaned: str, page: str) -> bool:
    """Did the furniture strip take the page's text with the furniture?"""
    full = _visible_len(_strip_light(page))
    if full < 150:
        return False
    kept = _visible_len(cleaned)
    return kept < MIN_READABLE or (kept / full) < COLLAPSE_RATIO


def _recover_tables(cleaned: str, md: str, url: str) -> str:
    """Put back any data table readability threw away."""
    from bs4 import BeautifulSoup
    from markdownify import markdownify

    soup = BeautifulSoup(cleaned, "html.parser")
    recovered = []
    for table in soup.find_all("table"):
        cells = table.find_all(["td", "th"])
        if len(cells) < 4:
            continue  # layout, not data
        probe = next(
            (c.get_text(strip=True) for c in cells if c.get_text(strip=True)),
            "",
        )
        if probe and probe in md:
            continue
        if url:
            for el in table.find_all("a"):
                if el.get("href"):
                    el["href"] = urljoin(url, el["href"])
        out = markdownify(str(table), heading_style="ATX").strip()
        if out:
            recovered.append(out)
    if not recovered:
        return md
    return md.rstrip() + "\n\n" + "\n\n".join(recovered)


def _is_textual(content_type: str) -> bool:
    ct = (content_type or "").lower()
    return any(marker in ct for marker in _TEXTUAL)


def _looks_binary(body: bytes) -> bool:
    """A NUL byte, or a lot of bytes no text encoding would produce."""
    sample = body[:4096]
    if b"\x00" in sample:
        return True
    odd = sum(1 for b in sample if b < 9 or (13 < b < 32))
    return bool(sample) and odd / len(sample) > 0.05


# How far back the cut may search for a paragraph break, as a fraction of the
# cap.
_BACKOFF = 0.10


NAV_PAGES = 3
HEAD_CHARS = 500


def _pages(text: str) -> list[str]:
    """Cheap: this is a string already in memory, and the alternative is
    arithmetic that has to agree with itself from two directions."""
    pages: list[str] = []
    rest = text
    while rest:
        if len(rest) <= MAX_CHARS:
            pages.append(rest)
            break
        cut = rest[:MAX_CHARS].rstrip()
        boundary = cut.rfind("\n\n")
        if boundary > MAX_CHARS * (1 - _BACKOFF):
            cut = cut[:boundary]
        pages.append(cut)
        rest = rest[len(cut) :].lstrip("\n")
    return pages


def page_heads(text: str) -> list[str]:
    """The first HEAD_CHARS of every page of a text that pages at all; [] for
    one that fits."""
    if len(text) <= MAX_CHARS:
        return []
    return [p[:HEAD_CHARS] for p in _pages(text)]


def _heads(text: str, n: int) -> list[str]:
    return page_heads(text) if n > NAV_PAGES else []


def bound(text: str, page: int = 1) -> tuple[str, int, bool]:
    """One page of `text`, how many pages there are, and whether more follow."""
    total = max(1, -(-len(text) // MAX_CHARS))
    if len(text) <= MAX_CHARS:
        return text, 1, False

    pages = _pages(text)
    total = len(pages)
    want = max(1, int(page or 1))
    n = min(want, total)
    body = pages[n - 1]
    if want > total:
        # Asked past the end.
        return (
            f"{body}\n\n… there is no page {want}: this page has "
            f"{total} in all, and this is the last",
            total,
            False,
        )
    if n >= total:
        # The last page carries no footer about paging, and `truncated`
        # is False
        return body, total, False
    return (
        f"{body}\n\n… page {n} of {total} — fetch this url again with "
        f"page={n + 1} for the next",
        total,
        True,
    )


def body_to_markdown(
    body: bytes, content_type: str, url: str, page: int = 1
) -> Readable:
    """One response body, rendered."""
    ct = (content_type or "").split(";")[0].strip().lower() or "unknown"

    if ct == "application/pdf" or body[:5] == b"%PDF-":
        return _pdf(body, url, ct, page)

    if not _is_textual(content_type) or _looks_binary(body):
        return Readable(
            url=url,
            title="",
            content_type=ct,
            markdown=(
                f"refused: {ct}, {len(body):,} bytes. This tool reads text — "
                f"HTML, plain text, JSON, XML and PDF. Binary content would "
                f"fill the context with bytes nobody can read."
            ),
            refused=True,
        )

    text = _decode(body, content_type)

    if "json" in ct:
        try:
            text = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
        except ValueError:
            pass  # not valid JSON after all; the raw text is still useful
        md, n, cut = bound(text, page)
        return Readable(
            url, "", ct, md, truncated=cut, pages=n, heads=_heads(text, n)
        )

    if "html" in ct:
        title, md = html_to_markdown(text, url)
        # A server may answer 200 with a JavaScript shell and no
        # content.
        if len(md.strip()) < MIN_READABLE and len(body) > SHELL_BYTES:
            return Readable(
                url,
                title,
                ct,
                f"refused: {len(body):,} bytes of HTML with {SHELL_MARK}, "
                f"or the request was blocked. Try an API or feed the site "
                f"offers, or a different source.",
                refused=True,
            )
        if _PASSWORD.search(text) and len(md.strip()) < WALL_CHARS:
            # A head line, not a pattern over the text, so it needs
            # no fence-awareness and cannot eat a line of the page.
            md = (
                f"{LOGIN_WALL} — a login wall, not the page asked for. "
                f"What it showed:\n\n{md}"
            )
        elif (
            len(body) > SHELL_BYTES
            and len(_LINKISH.sub("", md).strip()) < MIN_READABLE
        ):
            md = (
                f"{THIN_PAGE} — a page that renders in a browser, or an "
                f"index. What it showed:\n\n{md}"
            )
        whole = md
        md, n, cut = bound(md, page)
        return Readable(
            url, title, ct, md, truncated=cut, pages=n, heads=_heads(whole, n)
        )

    md, n, cut = bound(text, page)
    return Readable(
        url, "", ct, md, truncated=cut, pages=n, heads=_heads(text, n)
    )


# The Latin typographic ligatures, folded back into their letters.
_LIGATURES = str.maketrans(
    {
        "\ufb00": "ff",
        "\ufb01": "fi",
        "\ufb02": "fl",
        "\ufb03": "ffi",
        "\ufb04": "ffl",
        "\ufb05": "st",
        "\ufb06": "st",
    }
)


def _pdf(body: bytes, url: str, ct: str, page: int = 1) -> Readable:
    try:
        import io

        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(body))
        pages = [
            (p.extract_text() or "").strip().translate(_LIGATURES)
            for p in reader.pages
        ]
    except Exception as e:  # noqa: BLE001
        return Readable(
            url, "", ct, f"refused: could not read the PDF ({e})", refused=True
        )
    text = "\n\n".join(
        f"### page {i}\n\n{t}" for i, t in enumerate(pages, 1) if t
    )
    if not text.strip():
        return Readable(
            url,
            "",
            ct,
            "refused: the PDF has no extractable text — it is probably scanned "
            "images, which would need OCR.",
            refused=True,
        )
    md, n, cut = bound(text, page)
    note = "*Extracted from PDF; columns and tables may be reordered.*\n\n"
    return Readable(
        url, "", ct, note + md, truncated=cut, pages=n, heads=_heads(text, n)
    )
