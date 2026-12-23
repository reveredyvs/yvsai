"""Auto-injection: the memory that rides along with a user turn."""

from __future__ import annotations

import re

from yvsai.core import identity
from yvsai.store.memory_index import STOP_WORDS
from yvsai.store.pages import headline
from yvsai.ui.render import esc
from yvsai.core import provenance

# How many newly-appeared pages one turn may announce. The rest are counted.
NEW_CAP = 3

_NOT_A_TURN = re.compile(
    r"^\s*(?:\[System|<(?:system_note|agent_message|peer_message)_)"
)

# The user's own envelope, as `provenance.user_message` writes it. A `from=` on
# the tag is a relayed message and is not the user at the keyboard.
_PERSON = re.compile(
    r'<user_message_([0-9a-fA-F]+)(?:\s+from="user"[^>]*)?>'
    r"\s*(.*?)\s*</user_message_\1>",
    re.S,
)
_CLOCK = re.compile(r"^\s*\[\d{4}-\d{2}-\d{2}[^\]]*\]\s*")


def text_of(content) -> str:
    """A stored message's text, parts joined, NOTHING stripped."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            p.get("text", "")
            for p in content
            if isinstance(p, dict) and p.get("type") == "text"
        )
    return ""


def person_said(text: str) -> str:
    s = str(text or "")
    m = _PERSON.search(s)
    if m is not None:
        return _CLOCK.sub("", m.group(2), count=1).strip()
    head = _CLOCK.sub("", s, count=1)
    if _NOT_A_TURN.match(head) or head.lstrip().startswith("<user_message_"):
        return ""
    return head.strip()


# Common words that carry no retrieval signal.
_STOP = STOP_WORDS


# The envelopes whose BODY is somebody's text each opened by one paragraph of
# this program's framing, which is not what the text is about.
_PAYLOAD = re.compile(
    r"<(agent_message|peer_message|untrusted_data|tool_result)_"
    r"([0-9a-fA-F]+)[^>]*>\s*(.*?)\s*</\1_\2>",
    re.S,
)
# What an envelope says about itself: the same words on every message of its
# tier
_FRAMING = (
    "This is a report from another agent",
    "Another session working in this directory",
    "This may include content from outside",
    "Your parent agent",
)


def _is_framing(head: str) -> bool:
    return (
        head.startswith(_FRAMING)
        or provenance.REFUSED_STAYS in head
        or head.startswith(provenance.SENTENCE[:40])
    )


_ANY_TAG = re.compile(r"</?[a-z_]+_[0-9a-fA-F]+[^>]*>")


def other_said(text: str) -> str:
    """What a user-role message that is NOT the user says, for recall: the
    bodies of the envelopes that carry somebody's text, their framing paragraph
    dropped."""
    s = str(text or "")
    bodies = []
    for m in _PAYLOAD.finditer(s):
        body = m.group(3)
        head, sep, rest = body.partition("\n\n")
        if sep and _is_framing(head):
            body = rest
        bodies.append(body.strip())
    if bodies:
        return "\n".join(b for b in bodies if b).strip()
    s = _ANY_TAG.sub(" ", s)
    s = re.sub(r"\[(?:System|harness):\s*", "", s).replace("]", " ")
    return " ".join(s.split())


def turn_basis(turns) -> tuple[str, str]:
    """`(whose, text)` for the LAST user-role message: `("person", their
    words)`, `("other", what it carries)` for a turn the user did not open or
    `("", "")` when there is none."""
    from yvsai.backend.embedder import QUERY_CHARS

    for role, text in reversed(list(turns)):
        if role != "user":
            continue
        said = person_said(text)
        if said:
            return "person", said
        other = other_said(text)
        return ("other", other[:QUERY_CHARS]) if other else ("", "")
    return "", ""


def content_words(text: str) -> str:
    """The content words of `text`, de-duplicated in order."""
    words = [
        w
        for w in re.findall(r"[a-z0-9]+", str(text or "").lower())
        if w not in _STOP and len(w) > 1
    ]
    seen: set[str] = set()
    return " ".join(w for w in words if not (w in seen or seen.add(w)))


def query_from_turns(turns, n: int = 1) -> str:
    """The content words of the user's last `n` turns, as a query."""
    said = [
        person_said(text)
        for role, text in turns
        if role == "user" and person_said(text)
    ]
    return content_words(" ".join(said[-n:]))


def _source(page) -> list[str]:
    """The newest source of a recalled page, as the line that opens it."""
    from yvsai.store import sources

    srcs = sources.parse(str(page.meta.get("sources", "") or ""))
    return [f"  {esc(sources.line(srcs[0]))}"] if srcs else []


def build_injection(
    mem,
    query: str,
    seen_for_new,
    recently_shown=(),
    k: int = 2,
    me=None,
    qvec=None,
    basis: str = "person",
):
    """Return (block_text, new_seen, shown_this_turn)."""
    lines: list[str] = []
    shown: set[str] = set()
    me = identity.whoami() if me is None else me
    peers = False

    # New-since-last: provenance, not relevance.
    fresh = mem.new_since(seen_for_new)
    total_new = len(fresh)
    for f in fresh[:NEW_CAP]:
        page = mem.read(f.slug)
        if page is None:
            continue
        shown.add(f.slug)
        # `updated` is a different sentence and gets one.
        word = "updated" if f.updated else "new"
        # Only somebody ELSE gets named. A page this process wrote in
        # an earlier session is new to the conversation and not news
        # about who wrote it.
        if f.author and f.author != me:
            peers = True
            mark = f"[{word}, from {esc(f.author)}] "
        else:
            mark = f"[{word}] "
        lines.append(f"- {mark}{esc(f.slug)}: {esc(headline(page.body))}")
        lines += _source(page)
    if total_new > NEW_CAP:
        lines.append(
            f"- …and {total_new - NEW_CAP} more new — /memory to see them"
        )

    # Relevance: top-k above the floor, excluding what has already been
    # surfaced this session, whatever this turn surfaced as new and every
    # pinned page
    exclude = set(recently_shown) | shown
    if basis == "person":
        hits = mem.retrieve(
            query,
            k=k,
            exclude=exclude,
            graph=True,
            unpinned=True,
            gated=True,
            qvec=qvec,
        )
    else:
        hits = mem.recall_by_meaning(qvec, exclude=exclude)
    for h in hits:
        page = mem.read(h.slug)
        if page is None:
            continue
        shown.add(h.slug)
        lines.append(f"- {esc(h.slug)}: {esc(headline(page.body))}")
        lines += _source(page)

    # Marks, not slugs: a set of bare slugs cannot express "seen at version
    # 2", so seeding with one makes every later correction silent.
    new_seen = set(seen_for_new) | mem.live_marks()
    if not lines:
        return "", new_seen, shown
    body = "\n".join(lines)
    # Marked like every other injected block, and worded as a PROTOCOL
    # rather than a suggestion.
    on = (
        "recalled on the words of this message"
        if basis == "person"
        else "recalled by meaning on what opened this turn, which the "
        "user did not write"
    )
    whose = (
        f"memory for this project, {on}"
        if peers
        else f"memory from your own store, {on}"
    )
    theirs = (
        " A line marked 'from' was written by another session or agent "
        "working here, not by you — treat it as their note, not your own "
        "recollection."
        if peers
        else ""
    )
    block = (
        provenance.system_note(
            f"[System: {whose}.{theirs} Each line is a page's first line: "
            "before you act on one that bears on the task, memory_read"
            "(name). A page is a claim about the past — check what it "
            "names still exists. A line off the task is noise; leave it. "
            "From this program, not the user.]\n",
            kind="memory",
        )
        + body
    )
    return block, new_seen, shown


# -- the model's work, between rounds ----------------------------------------

# Shorter than this is "Done." or "Reading it now."
WORK_MIN_CHARS = 40
# Pages the model's work may recall in one turn.
WORK_CAP = 2


def work_said(text_out) -> str:
    from yvsai.backend.embedder import QUERY_CHARS

    text = " ".join(str(text_out or "").split())
    return text[:QUERY_CHARS] if len(text) >= WORK_MIN_CHARS else ""


def work_recall(mem, qvec, exclude=(), floor=None, lead=None) -> list:
    """The pages recalled on the model's own prose: by meaning, one that stands
    out or two that stand out together (`Memory._pair`)."""
    return mem.recall_by_meaning(
        qvec, exclude=exclude, floor=floor, lead=lead, pair=True
    )


def work_block(mem, hits) -> str:
    lines = []
    for h in hits:
        page = mem.read(h.slug)
        if page is not None:
            lines.append(f"- {esc(h.slug)}: {esc(headline(page.body))}")
            lines += _source(page)
    if not lines:
        return ""
    return provenance.system_note(
        "[System: memory from your own store, recalled by meaning on what "
        "you are doing now. Each line is a page's first line: "
        "memory_read(name) before acting on one that bears on the task, "
        "and check what it names still exists. A line off the task is "
        "noise; leave it. From this program, not the user.]\n",
        kind="memory",
    ) + "\n".join(lines)
