"""What an answer looks like on the phone: the model's Markdown made safe for
each rung of the format ladder, and cut into parts a send will take.
"""

from __future__ import annotations

import html
import re
from typing import NamedTuple

from yvsai.ui import mathtext

RICH_MAX = 32768
RICH_BLOCKS = 500
PLAIN_MAX = 4096
MAX_PARTS = 3
RUNGS = ("rich", "html", "plain")
FILE_NAME = "answer.md"
FILE_NOTE = f"(the whole answer is in {FILE_NAME})"

# Below this a part cannot hold a number, a fence's opener and closer and a
# character of text, so a cut could make no progress.
MIN_LIMIT = 128
# An opener's info string is a language name. One longer than this is not a
# language, and it is cut so the opener fits any part.
INFO_MAX = 32


class _Fence(NamedTuple):
    char: str
    n: int
    opener: str
    info: str

    def closer(self) -> str:
        return self.char * self.n


_OPEN = re.compile(r"^ {0,3}(?:(`{3,})([^`]*)|(~{3,})(.*))$")
_CLOSE = re.compile(r"^ {0,3}(`+|~+)\s*$")


def _opens(line: str) -> _Fence | None:
    """The fence `line` opens, by CommonMark's rule: three or more of one mark,
    and a backtick fence's info string holds no backtick."""
    m = _OPEN.match(line)
    if m is None:
        return None
    if m.group(1):
        return _Fence("`", len(m.group(1)), line, m.group(2).strip())
    return _Fence("~", len(m.group(3)), line, m.group(4).strip())


def _closes(line: str, fence: _Fence) -> bool:
    m = _CLOSE.match(line)
    return bool(
        m and m.group(1)[0] == fence.char and len(m.group(1)) >= fence.n
    )


def _advance(fence: _Fence | None, line: str) -> _Fence | None:
    """The fence open after `line`, given the one open before it."""
    if fence is None:
        return _opens(line)
    return None if _closes(line, fence) else fence


def _segments(text: str) -> list[tuple[_Fence | None, str]]:
    """`text` as runs of prose and whole fences, in order; joining the pieces
    with newlines gives `text` back."""
    lines = text.split("\n")
    out: list[tuple[_Fence | None, str]] = []
    prose: list[str] = []
    i = 0
    while i < len(lines):
        fence = _opens(lines[i])
        if fence is None:
            prose.append(lines[i])
            i += 1
            continue
        if prose:
            out.append((None, "\n".join(prose)))
            prose = []
        j = i + 1
        while j < len(lines) and not _closes(lines[j], fence):
            j += 1
        end = min(j + 1, len(lines))
        out.append((fence, "\n".join(lines[i:end])))
        i = end
    if prose:
        out.append((None, "\n".join(prose)))
    return out


def _fence_body(fence: _Fence, seg: str) -> str:
    lines = seg.split("\n")[1:]
    if lines and _closes(lines[-1], fence):
        lines = lines[:-1]
    return "\n".join(lines)


# ----------------------------------------------------------- holding text

_HELD = re.compile("\ue000(\\d+)\ue001")


class _Held:
    def __init__(self) -> None:
        self.pieces: list[str] = []

    def hold(self, piece: str) -> str:
        self.pieces.append(piece)
        return f"\ue000{len(self.pieces) - 1}\ue001"

    def back(self, text: str) -> str:
        for _ in range(len(self.pieces) + 1):
            if not _HELD.search(text):
                break
            text = _HELD.sub(lambda m: self.pieces[int(m.group(1))], text)
        return text


def _unmarked(text: str) -> str:
    return text.replace("\ue000", "").replace("\ue001", "")


_TICKS = re.compile(r"`+")
# Where a code span may not reach across: a paragraph's end (a blank line), or,
# for the rich rung, any line's end.
_PARAGRAPHS = re.compile(r"(\n(?:[^\S\n]*\n)+)")
_LINES = re.compile(r"(\n)")


def _code_spans(text: str, hold, *, one_line: bool = False) -> str:
    """`text` with each code span replaced by `hold(span, body)`."""
    if "`" not in text:
        return text
    pieces = (_LINES if one_line else _PARAGRAPHS).split(text)
    return "".join(
        _spans_in(piece, hold) if k % 2 == 0 else piece
        for k, piece in enumerate(pieces)
    )


def _escaped(text: str, at: int) -> bool:
    """Whether an odd run of backslashes stands before `text[at]`, so
    CommonMark reads that character as itself."""
    k = at
    while k > 0 and text[k - 1] == "\\":
        k -= 1
    return (at - k) % 2 == 1


def _spans_in(text: str, hold) -> str:
    runs = list(_TICKS.finditer(text))
    after: list[int | None] = [None] * len(runs)
    seen: dict[int, int] = {}
    for i in range(len(runs) - 1, -1, -1):
        n = len(runs[i].group(0))
        after[i] = seen.get(n)
        seen[n] = i
    out, at, i = [], 0, 0
    while i < len(runs):
        j = after[i]
        if j is None or _escaped(text, runs[i].start()):
            # An escaped run's first tick is a character and the
            # rest a shorter run, whose span a reader may or may
            # not open.
            i += 1
            continue
        body = text[runs[i].end() : runs[j].start()].replace("\n", " ")
        if len(body) > 2 and body[0] == body[-1] == " " and body.strip(" "):
            body = body[1:-1]
        out.append(text[at : runs[i].start()])
        out.append(hold(text[runs[i].start() : runs[j].end()], body))
        at = runs[j].end()
        i = j + 1
    out.append(text[at:])
    return "".join(out)


_SENT = "\ue002"


def _maths(text: str, hold) -> str:
    r"""`text` with each span `mathtext` calls maths replaced by `hold(span)`,
    the span as written but for `<`, which is `\lt`."""
    if "$" not in text:
        return text

    def one(m: re.Match) -> str:
        if m.group(1) is None and (
            mathtext.spans(m.group(0), lambda _: _SENT) == _SENT
        ):
            return hold(m.group(0).replace("<", "\\lt "))
        return m.group(0)

    return mathtext._SPANS.sub(one, text)


# ------------------------------------------------------------ rich rung

_IMAGE = re.compile(
    r"!\[([^\]\n]*)\]\(\s*(<[^>\n]*>|(?:[^\s()]|\([^\s()]*\))+)"
    r'((?:\s+"[^"\n]*")?)\s*\)'
)
# A `$`, a `<` or a `![` an even number of backslashes stands before is live;
# an odd number has escaped it already.
_LIVE = re.compile(r"(\\*)(\$|<|!(?=\[))")


def _escape_live(m: re.Match) -> str:
    slashes, mark = m.group(1), m.group(2)
    if len(slashes) % 2:
        return m.group(0)
    return slashes + ("!\\" if mark == "!" else "\\" + mark)


def _rich_prose(text: str) -> str:
    held = _Held()
    text = _code_spans(
        _unmarked(text),
        lambda span, _body: held.hold(span),
        one_line=True,
    )
    text = _maths(text, held.hold)

    def link(m: re.Match) -> str:
        dest = m.group(2)
        words = m.group(1).strip() or dest.strip("<>")
        return "[" + words + held.hold(f"]({dest}{m.group(3)})")

    text = _IMAGE.sub(link, text)
    text = _LIVE.sub(_escape_live, text)
    return held.back(text)


def rich_markdown(text: str) -> str:
    """The model's Markdown for `sendRichMessage`: images as links, HTML and
    every dollar that is not maths escaped, code as written."""
    return "\n".join(
        seg if fence else _rich_prose(seg) for fence, seg in _segments(text)
    )


# ------------------------------------------------------------ HTML rung


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


# A backslash before ASCII punctuation is CommonMark's escape: the character,
# and no markup.
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")
_LINK = re.compile(
    r"(!?)\[([^\]\n]*)\]\(\s*<?((?:[^\s<>()]|\([^\s<>()]*\))+)>?"
    r'(?:\s+"[^"\n]*")?\s*\)'
)
# Only these become a link. `javascript:` and its kind are text.
_SAFE_URL = re.compile(r"^(?:https?://|tg://|mailto:)[^\s\"'<>\\]*$", re.I)
_EMPHASIS = (
    (re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*"), "b"),
    (re.compile(r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)"), "b"),
    (re.compile(r"~~(?=\S)(.+?)(?<=\S)~~"), "s"),
    (re.compile(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])"), "i"),
    (re.compile(r"(?<![\w_])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w_])"), "i"),
)
_TAG = re.compile(r"<(/?)(b|i|s|code|pre|a|blockquote)\b[^>]*>")


def _well_formed(text: str) -> bool:
    """Whether every tag `_inline_html` wrote closes in order."""
    stack: list[str] = []
    for m in _TAG.finditer(text):
        if not m.group(1):
            stack.append(m.group(2))
        elif not stack or stack.pop() != m.group(2):
            return False
    return not stack


def _inline_html(text: str) -> str:
    held = _Held()
    text = _code_spans(
        _unmarked(text),
        lambda _span, body: held.hold(f"<code>{_esc(body)}</code>"),
    )
    text = mathtext.spans(text, lambda out: held.hold(_esc(out)))
    text = _ESCAPED.sub(lambda m: held.hold(_esc(m.group(1))), text)

    def link(m: re.Match) -> str:
        url = m.group(3)
        if not _SAFE_URL.match(url):
            return held.hold(_esc(m.group(0)))
        words = m.group(2).strip() or url
        return held.hold(f'<a href="{_esc(url)}">') + words + held.hold("</a>")

    plain = _esc(_LINK.sub(link, text))
    marked = plain
    for pattern, tag in _EMPHASIS:
        marked = pattern.sub(rf"<{tag}>\1</{tag}>", marked)
    out = held.back(marked)
    return out if _well_formed(out) else held.back(plain)


_HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.*?)(?:\s+#+)?\s*$")
_QUOTE = re.compile(r"^ {0,3}> ?")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")


def _table_at(lines: list[str], i: int) -> int:
    """How many lines from `i` are a table: a row opening with `|` over a rule
    of dashes, and the rows under it."""
    if not lines[i].lstrip().startswith("|") or i + 1 >= len(lines):
        return 0
    if not _TABLE_RULE.match(lines[i + 1]) or "-" not in lines[i + 1]:
        return 0
    j = i + 2
    while j < len(lines) and lines[j].strip() and "|" in lines[j]:
        j += 1
    return j - i


def _html_prose(text: str) -> str:
    lines = text.split("\n")
    out: list[str] = []
    run: list[str] = []

    def flush() -> None:
        if run:
            out.append(_inline_html("\n".join(run)))
            run.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        rows = _table_at(lines, i)
        if rows:
            flush()
            out.append(
                "<pre>" + _esc("\n".join(lines[i : i + rows])) + "</pre>"
            )
            i += rows
            continue
        if _QUOTE.match(line):
            flush()
            j = i
            while j < len(lines) and _QUOTE.match(lines[j]):
                j += 1
            said = "\n".join(_QUOTE.sub("", ln) for ln in lines[i:j])
            out.append(f"<blockquote>{_inline_html(said)}</blockquote>")
            i = j
            continue
        head = _HEADING.match(line)
        if head:
            flush()
            out.append(f"<b>{_inline_html(head.group(1))}</b>")
        else:
            run.append(line)
        i += 1
    flush()
    return "\n".join(out)


_LANG = re.compile(r"[\w+#.-]{1,32}")


def to_html(text: str) -> str:
    """Telegram HTML: bold, italic, strike, code, a fenced block with its
    language, links to http, https, tg and mailto, quotes, a heading as bold
    and a table as preformatted."""
    out = []
    for fence, seg in _segments(text):
        if fence is None:
            out.append(_html_prose(seg))
            continue
        body = _esc(_fence_body(fence, seg))
        lang = _LANG.match(fence.info.split(" ")[0]) if fence.info else None
        if lang and lang.group(0) == fence.info.split(" ")[0]:
            cls = f'<code class="language-{lang.group(0)}">'
            out.append(f"<pre>{cls}{body}</code></pre>")
        else:
            out.append(f"<pre>{body}</pre>")
    return "\n".join(out)


# ----------------------------------------------------------- plain rung


def _inline_plain(text: str) -> str:
    held = _Held()
    text = _code_spans(_unmarked(text), lambda _span, body: held.hold(body))
    text = mathtext.spans(text, held.hold)
    text = _ESCAPED.sub(lambda m: held.hold(m.group(1)), text)

    def link(m: re.Match) -> str:
        url, words = m.group(3), m.group(2).strip()
        if not words or words == url:
            return held.hold(url)
        return words + held.hold(f" ({url})")

    text = _LINK.sub(link, text)
    for pattern, _tag in _EMPHASIS:
        text = pattern.sub(r"\1", text)
    return held.back(text)


def to_plain(text: str) -> str:
    """The text with its markup taken off: a heading is its words, a link its
    words and address, a fence its code."""
    out = []
    for fence, seg in _segments(text):
        if fence is not None:
            out.append(_fence_body(fence, seg))
            continue
        lines = []
        for line in seg.split("\n"):
            head = _HEADING.match(line)
            lines.append(head.group(1) if head else _QUOTE.sub("", line))
        out.append(_inline_plain("\n".join(lines)))
    return "\n".join(out)


def untrusted(text: str) -> str:
    """`text` as one fenced block it cannot close."""
    longest = max((len(m.group(0)) for m in _TICKS.finditer(text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{text}\n{fence}"


# -------------------------------------------------------------- cutting


def units(text: str) -> int:
    """`text`'s length as Telegram counts it: in UTF-16 code units, so an emoji
    outside the basic plane is two."""
    return len(text) if text.isascii() else len(text.encode("utf-16-le")) // 2


def _fit(text: str, room: int) -> int:
    """How many characters of `text` fit in `room` UTF-16 units."""
    if text.isascii():
        return min(len(text), room)
    used = 0
    for k, ch in enumerate(text):
        used += 2 if ord(ch) > 0xFFFF else 1
        if used > room:
            return k
    return len(text)


def _blocks(before: _Fence | None, after: _Fence | None, line: str) -> int:
    """What `line` adds to a part's count of blocks: a fence is one however
    long, and a line of prose at most one."""
    if before is None:
        return 1 if (after is not None or line.strip()) else 0
    return 0


def _cut(lines: list[str], budget: int, blocks: int | None) -> list[str]:
    """`lines` as parts of at most `budget` UTF-16 units and `blocks` blocks,
    unnumbered."""
    lines = list(lines)
    parts: list[str] = []
    reopen: _Fence | None = None
    i = 0
    while i < len(lines):
        body: list[str] = []
        marks: set[int] = set()
        size = count = 0
        fence: _Fence | None = None
        if reopen is not None:
            body, marks = [reopen.opener], {0}
            size, count, fence = units(reopen.opener), 1, reopen
        head = len(body)
        blank: tuple[int, int, _Fence | None] | None = None
        full = False
        while i < len(lines):
            line = lines[i]
            after = _advance(fence, line)
            add = units(line) + (1 if body else 0)
            need = 1 + after.n if after is not None else 0
            more = count + _blocks(fence, after, line)
            if size + add + need <= budget and (
                blocks is None or more <= blocks
            ):
                if after is not fence:
                    marks.add(len(body))
                body.append(line)
                size, count, fence = size + add, more, after
                i += 1
                if (
                    not line.strip()
                    and len(body) - 1 > head
                    and size * 2 >= budget
                ):
                    blank = (len(body) - 1, i, fence)
                continue
            full = True
            break
        if full and blank is not None:
            keep, i, fence = blank
            body = body[:keep]
        elif full and len(body) == head:
            opened = _opens(line) if fence is None else None
            if opened is not None and len(opened.info) > INFO_MAX:
                # An opener too long for a part is a language
                # name nobody wrote; it is cut, and the line is
                # tried again.
                lines[i] = (
                    line[: len(line) - len(opened.info)]
                    + opened.info[:INFO_MAX]
                )
                continue
            room = budget - size - (1 if body else 0)
            room -= 1 + fence.n if fence is not None else 0
            take = max(1, _fit(line, room))
            if take < len(line) and take > 1 and line[take - 1] == "\\":
                # A cut between a backslash and what it escapes
                # leaves the escape alone at a part's end and
                # the mark live at the next one's start.
                take -= 1
            body.append(line[:take])
            lines[i] = line[take:]
        if fence is None:
            while len(body) > head and not body[-1].strip():
                body.pop()
            while len(body) > head and not body[head].strip():
                body.pop(head)
                marks = {m - 1 for m in marks if m > head} | {
                    m for m in marks if m < head
                }
        reopen = fence
        if fence is not None:
            marks.add(len(body))
            body.append(fence.closer())
        if any(ln.strip() for k, ln in enumerate(body) if k not in marks):
            parts.append("\n".join(body))
    return parts


# A first line that starts a structure would be broken by a number in front of
# it, so the number goes on its own line.
_STRUCTURE = re.compile(r"^\s*(?:[#>|`~$]|\[\^|[-*+]\s|\d+[.)]\s|$)")


def _numbered(part: str, i: int, n: int) -> str:
    tag = f"({i}/{n})"
    first = part.split("\n", 1)[0]
    return f"{tag}\n{part}" if _STRUCTURE.match(first) else f"{tag} {part}"


def split(text: str, limit: int, *, blocks: int | None = None) -> list[str]:
    """`text` cut into parts of at most `limit` UTF-16 units (and, given,
    `blocks` blocks), each numbered `(i/n)` on its first line when there is
    more than one; the number counts toward the limit."""
    if limit < MIN_LIMIT:
        raise ValueError(f"a part limit under {MIN_LIMIT} cannot hold a fence")
    if blocks is not None and blocks < 3:
        raise ValueError(
            "a block cap under 3 cannot hold a number and a fence"
        )
    text = text.replace("\r\n", "\n")
    if not text.strip():
        return []
    lines = text.split("\n")
    parts = _cut(lines, limit, blocks)
    if len(parts) <= 1:
        return parts
    width = 1
    while True:
        # "(i/n)" and its space or newline; i is never wider than n.
        room = limit - (2 * width + 4)
        parts = _cut(lines, room, None if blocks is None else blocks - 1)
        if len(str(len(parts))) <= width:
            break
        width = len(str(len(parts)))
    n = len(parts)
    return [_numbered(p, k, n) for k, p in enumerate(parts, 1)]


def plan(text: str, rung: str) -> tuple[list[str], str | None]:
    """The messages to send `text` as on `rung`, and the text to attach whole
    as `answer.md` when it would take more than `MAX_PARTS`."""
    _raw, sent, whole = _plan(text, rung)
    return sent, whole


def rest(text: str, rung: str, sent: int) -> str:
    """The Markdown of `text` past the first `sent` of its parts on `rung`,
    numbers kept, for the next rung to take up from."""
    if sent <= 0:
        return text
    raw, _sent, _whole = _plan(text, rung)
    return "\n\n".join(raw[sent:])


def _plan(text: str, rung: str) -> tuple[list[str], list[str], str | None]:
    """`plan`'s parts as cut, as sent, and the whole to attach."""
    if rung not in RUNGS:
        raise ValueError(f"no rung {rung!r}; one of {', '.join(RUNGS)}")
    text = text.replace("\r\n", "\n")
    if not text.strip():
        return [], [], None
    convert = {"rich": rich_markdown, "html": to_html, "plain": to_plain}
    if rung == "rich":
        limit, cap = RICH_MAX, RICH_BLOCKS
    else:
        limit, cap = PLAIN_MAX, None
    budget = limit
    while True:
        parts, whole = _parts_of(text, budget, cap)
        sent = [convert[rung](p) for p in parts]
        if rung != "rich" or budget <= MIN_LIMIT:
            return parts, sent, whole
        worst = max(units(p) for p in sent)
        if worst <= limit:
            return parts, sent, whole
        budget = max(MIN_LIMIT, budget * limit // worst - 1)


def _parts_of(
    text: str, budget: int, cap: int | None
) -> tuple[list[str], str | None]:
    """`text` cut to `budget`, or past `MAX_PARTS` its first part with a note
    and the whole to attach."""
    parts = split(text, budget, blocks=cap)
    if len(parts) <= MAX_PARTS:
        return parts, None
    room = budget - units(FILE_NOTE) - 2
    first = _cut(text.split("\n"), room, None if cap is None else cap - 1)
    return [first[0] + "\n\n" + FILE_NOTE], text
