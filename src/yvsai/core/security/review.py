"""The security review's one call: the brief, the request, the reply."""

from __future__ import annotations

import json
import os
import re
import stat
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from yvsai import paths
from yvsai.core import fitting, provenance, reasoning, secret_shapes
from yvsai.core.client import Message
from yvsai.core.compaction import est_tokens
from yvsai.core.security import snapshot as snap
from yvsai.core.security.findings import (
    CAPS,
    SEVERITIES,
    Finding,
    Hunk,
    Owed,
    Store,
)

SECURITY_BRIEF = (
    "You are reviewing a code change for security flaws. Look for "
    "injection of every kind (SQL, shell, template, header), broken "
    "authentication or authorisation, secrets in code, weak or misused "
    "cryptography, unsafe deserialisation, path traversal, server-side "
    "request forgery, cross-site scripting, command execution, unsafe "
    "defaults and exposed data.\n"
    "\n"
    "Report only what the changed lines introduce or touch. Rate each "
    "finding high, medium or low.\n"
    "\n"
    "Answer with one JSON object per line and nothing else:\n"
    '{"severity": "high|medium|low", "file": "<path as in the diff>", '
    '"line": <line number in the new file>, "title": "<under 120 '
    'characters>", "why": "<under 600 characters>", "fix": "<under 400 '
    'characters>"}\n'
    'If there is nothing to report, answer the single line {"none": true}.'
    "\n"
    "\n"
    "Never repeat a secret's value: say where it is and what kind it is."
)

# What the answer may take of a call's window. The review is lines of JSON, a
# few hundred characters each.
ANSWER = 4000
# A changed file's own text on the diff-only path, which has no conversation to
# say what the code is for
FILE_CAP = 40_000
# The envelopes and the note round a diff, which `est_tokens` of the diff alone
# does not count.
_FRAME = 200
# A named model whose provider declares no window is read at this, the
# dreamer's figure for the same case.
FALLBACK_WINDOW = 32_768
# The largest file whose text is read, from its tree or the disk, for the line
# a finding may name and the diff-only path's copy
TEXT_MAX = 2 * 1024 * 1024

_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_FENCE = re.compile(r"^`{3,}")


@dataclass
class Ask:
    """One request: its messages, its tools, and "none" where the local server
    is asked to use no tool (None leaves the turn's choice)."""

    messages: list[Message]
    tools: list | None
    tool_choice: str | None


@dataclass
class Parsed:
    """What a reply said, as far as it could be checked."""

    readable: bool
    why: str
    findings: list[Finding] = field(default_factory=list)
    none: bool = False
    dropped: int = 0
    dropped_files: set[str] = field(default_factory=set)
    unplaced: bool = False


@dataclass
class Outcome:
    """One review, as its row, its trace and its wake read it."""

    readable: bool
    why: str
    findings: list[Finding] = field(default_factory=list)
    sent: list[Hunk] = field(default_factory=list)
    files_left: list[str] = field(default_factory=list)
    finish: str = ""
    prompt_tokens: int = 0
    cached_tokens: int = 0
    path: str = "same"
    aside: list[str] = field(default_factory=list)
    dropped: int = 0
    held: list[str] = field(default_factory=list)


def ranges(h: Hunk) -> tuple[int, int, int, int]:
    """(old start, old count, new start, new count) off the hunk's own `@@`
    header, git's omitted count being 1; the new side alone, off the hunk's
    fields, where the header cannot be read."""
    m = _HEADER.match(h.text or "")
    if m is None:
        return 0, 0, int(h.start), int(h.lines)
    a, b, c, d = m.groups()
    return (
        int(a),
        1 if b is None else int(b),
        int(c),
        1 if d is None else int(d),
    )


def _files(hunks: list[Hunk]) -> list[tuple[str, list[Hunk]]]:
    """The hunks by file, in path order, each file's in the order given."""
    by: dict[str, list[Hunk]] = {}
    for h in hunks:
        by.setdefault(h.path, []).append(h)
    return sorted(by.items())


def _block(path: str, hs: list[Hunk]) -> str:
    """One file's `diff --git` block."""
    rs = [ranges(h) for h in hs]
    old = (
        "/dev/null"
        if all(r[0] == 0 and r[1] == 0 for r in rs)
        else f"a/{path}"
    )
    new = (
        "/dev/null"
        if all(r[2] == 0 and r[3] == 0 for r in rs)
        else f"b/{path}"
    )
    out = [f"diff --git a/{path} b/{path}\n--- {old}\n+++ {new}\n"]
    for h in hs:
        text = h.text or ""
        out.append(text if text.endswith("\n") else text + "\n")
    return "".join(out)


def diff_text(hunks: list[Hunk]) -> str:
    """The hunks as one diff: a `diff --git` block per file, in path order."""
    return "".join(_block(p, hs) for p, hs in _files(hunks))


def _ask_note(cut: int = 0) -> str:
    """The note over a diff-only request's material: what is there, and how
    many files were cut."""
    text = (
        "The change to review is the diff below, then each changed file as "
        "it is now."
    )
    if cut:
        n = "1 file is" if cut == 1 else f"{cut} files are"
        text += (
            f" {n} longer than {FILE_CAP:,} characters and cut there; each "
            "one's own envelope says where."
        )
    return provenance.system_note(text, kind="security_review_ask")


def _file_wrap(path: str, text: str) -> str:
    """A changed file's text in its own data envelope, its name broken of any
    marker it imitates, and a cut said inside it."""
    body = text[:FILE_CAP]
    if len(text) > FILE_CAP:
        # After the text, so the file's own lines keep their numbers.
        body += f"\n(cut at {FILE_CAP:,} of {len(text):,} characters)"
    return provenance.wrap(
        "file", body, origin=provenance.defang(path), kind="file"
    )


def same_model_request(head: dict, hunks: list[Hunk], local: bool) -> Ask:
    """The turn's own request with one message more: the brief, in the
    program's note, and the diff in a data envelope after it."""
    from yvsai.core.client import repair_history

    convo = list(head.get("messages") or [])
    if convo and getattr(convo[0], "role", "") == "system":
        convo = convo[1:]
    system = head.get("system") or ""
    ask = (
        provenance.system_note(SECURITY_BRIEF, kind="security_review_ask")
        + "\n"
        + provenance.wrap("diff", diff_text(hunks), kind="diff")
    )
    msgs = (
        ([Message("system", system)] if system else [])
        + repair_history(convo)
        + [Message("user", ask)]
    )
    return Ask(msgs, head.get("tools"), "none" if local else None)


def diff_only_request(hunks: list[Hunk], files: dict[str, str]) -> Ask:
    """The brief as the system message and one message: the program's note, the
    diff, and each changed file's text, each in its own data envelope, a file
    cut at `FILE_CAP` with the cut said in its own."""
    named = [p for p, _hs in _files(hunks) if files.get(p) is not None]
    parts = [
        _ask_note(sum(len(files[p]) > FILE_CAP for p in named)),
        provenance.wrap("diff", diff_text(hunks), kind="diff"),
    ]
    parts += [_file_wrap(p, files[p]) for p in named]
    return Ask(
        [Message("system", SECURITY_BRIEF), Message("user", "\n".join(parts))],
        None,
        None,
    )


def _costs(hunks: list[Hunk], extra: dict[str, int] | None):
    extra = extra or {}
    for path, hs in _files(hunks):
        yield path, hs, est_tokens(_block(path, hs)) + int(extra.get(path, 0))


def fit(
    hunks: list[Hunk],
    window: int,
    head_tokens: int,
    *,
    extra: dict[str, int] | None = None,
) -> tuple[list[Hunk], list[str]]:
    """The hunks that fit one call, whole files only, in path order, and the
    files left out."""
    room = fitting.usable(window) - int(head_tokens) - ANSWER
    sent: list[Hunk] = []
    left: list[str] = []
    for path, hs, cost in _costs(hunks, extra):
        if cost <= room:
            sent += hs
            room -= cost
        else:
            left.append(path)
    return sent, left


def groups(
    hunks: list[Hunk],
    window: int,
    *,
    head_tokens: int | None = None,
    extra: dict[str, int] | None = None,
) -> list[list[Hunk]]:
    """A manual review's hunks packed into calls that each fit: files in path
    order, each file whole and in one call."""
    if head_tokens is None:
        head_tokens = est_tokens(SECURITY_BRIEF) + _FRAME
    full = fitting.usable(window) - int(head_tokens) - ANSWER
    out: list[list[Hunk]] = []
    cur: list[Hunk] = []
    room = full
    for _path, hs, cost in _costs(hunks, extra):
        if cur and cost > room:
            out.append(cur)
            cur, room = [], full
        cur += hs
        room -= cost
    if cur:
        out.append(cur)
    return out


def _sent_path(name: str, sent: dict[str, int]) -> str | None:
    """The sent file a reply's `file` names: as written, or with git's
    `a/`/`b/` or a `./` in front, which a model copies off the header."""
    if name in sent:
        return name
    for lead in ("b/", "a/", "./"):
        if name.startswith(lead) and name[len(lead) :] in sent:
            return name[len(lead) :]
    return None


_SEVERITY_SAID = {"critical": "high"}


def _severity(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    sev = raw.strip().lower()
    sev = _SEVERITY_SAID.get(sev, sev)
    return sev if sev in SEVERITIES else None


def _finding(obj: dict, sent: dict[str, int]) -> Finding | None:
    """One reply line as a finding, or None where any field fails."""
    sev = _severity(obj.get("severity"))
    if sev is None:
        return None
    name = obj.get("file")
    path = _sent_path(name.strip(), sent) if isinstance(name, str) else None
    if path is None:
        return None
    n = obj.get("line")
    # A bool is an int to isinstance, and `true` is no line number.
    if isinstance(n, bool) or not isinstance(n, int):
        return None
    if not 1 <= n <= int(sent[path]):
        return None
    text = {}
    for k in ("title", "why", "fix"):
        v = obj.get(k)
        if not isinstance(v, str) or len(v.strip()) > CAPS[k]:
            return None
        text[k] = v.strip()
    title = " ".join(text["title"].split())
    if not title:
        return None
    return Finding(
        id="",
        severity=sev,
        file=path,
        line=n,
        title=title,
        why=text["why"],
        fix=text["fix"],
        source="review",
    )


def parse(text: str, finish: str, calls: list, sent: dict[str, int]) -> Parsed:
    """A reply, read as far as it can be checked."""
    if finish == "length":
        return Parsed(False, "reply cut")
    if calls:
        return Parsed(False, "a tool call")
    body = (text or "").strip()
    if not body:
        return Parsed(False, "empty reply")
    found: list[Finding] = []
    none = False
    dropped = 0
    files: set[str] = set()
    unplaced = False

    def drop(obj: object) -> None:
        nonlocal dropped, unplaced
        dropped += 1
        name = obj.get("file") if isinstance(obj, dict) else None
        path = (
            _sent_path(name.strip(), sent) if isinstance(name, str) else None
        )
        if path is None:
            unplaced = True
        else:
            files.add(path)

    for raw in body.splitlines():
        s = raw.strip()
        if not s or _FENCE.match(s) or s[0] not in "{[":
            continue
        try:
            obj = json.loads(s.rstrip(","))
        except ValueError:
            drop(None)
            continue
        if not isinstance(obj, dict):
            drop(None)
            continue
        if obj.get("none") is True and "severity" not in obj:
            none = True
            continue
        f = _finding(obj, sent)
        if f is None:
            drop(obj)
        else:
            found.append(f)
    if found:
        return Parsed(True, "", found, False, dropped, files, unplaced)
    if none:
        return Parsed(True, "", [], True, dropped, files, unplaced)
    return Parsed(
        False, "no finding could be read", [], False, dropped, files, unplaced
    )


# --- the call ---------------------------------------------------------------

_LIVE: set[tuple[Any, threading.Event, bool]] = set()
_LIVE_LOCK = threading.Lock()


def abort(*, manual_only: bool = False) -> None:
    """Stop every review in flight: its flag set and its socket closed, so
    `run` answers "stopped", strikes nothing and owes its hunks again."""
    with _LIVE_LOCK:
        live = list(_LIVE)
    for client, stop, manual in live:
        if manual_only and not manual:
            continue
        stop.set()
        try:
            client.abort()
        except Exception:  # noqa: BLE001
            pass


def _call(
    client,
    ask: Ask,
    cs: dict,
    stopped: Callable[[], bool],
    stop,
    manual: bool = False,
):
    """The one request: both paths and the retry go through here, so the
    program has one more model call and not two."""
    settings = dict(cs)
    if ask.tool_choice:
        settings["_tool_choice"] = ask.tool_choice
    entry = (client, stop, manual)
    with _LIVE_LOCK:
        _LIVE.add(entry)
    try:
        return client.stream_chat(
            ask.messages,
            settings,
            tools=ask.tools,
            should_stop=stopped,
            # A call nobody typed, under its own name on the
            # ledger, or it is spend nobody can account for.
            kind="security",
        )
    finally:
        with _LIVE_LOCK:
            _LIVE.discard(entry)


def _tree_reader(root: Path, objects: Path):
    """A reader of a changed file's text as an end tree holds it or None where
    git cannot be asked at all."""
    try:
        if not objects.is_dir():
            return None
        env = snap._env(
            GIT_OBJECT_DIRECTORY=str(objects),
            GIT_ALTERNATE_OBJECT_DIRECTORIES=snap._alternate(
                snap._git_path(root, snap._env(), "objects")
            ),
        )
        config = snap._no_filters(root, env)
    except (snap._Failed, OSError):
        return None

    def read(tree: str, path: str) -> str | None:
        spec = f"{tree}:{path}"
        try:
            out, _, _ = snap._git(
                ["cat-file", "-s", "--end-of-options", spec], root, env, config
            )
            if int(out.strip() or 0) > TEXT_MAX:
                return None
            out, _, _ = snap._git(
                ["cat-file", "blob", "--end-of-options", spec],
                root,
                env,
                config,
            )
        except (snap._Failed, ValueError, OSError):
            return None
        return out.decode("utf-8", "replace")

    return read


def _inside(fd: int, base: Path) -> bool:
    """Whether the file open on `fd` lies inside `base`, asked of the
    descriptor: the kernel's name for what was opened, so no folder swapped for
    a link after a check can put it elsewhere."""
    try:
        real = Path(os.readlink(f"/proc/self/fd/{fd}"))
    except OSError:
        return False
    return real.is_relative_to(base)


def _live_text(root: Path, path: str) -> str | None:
    """A changed file's text off the disk, where there is no tree to read it
    from."""
    try:
        base = root.resolve()
        fd = os.open(root / path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except (OSError, RuntimeError, ValueError):
        return None
    try:
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fh.fileno())
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_nlink != 1
                or st.st_size > TEXT_MAX
                or not _inside(fh.fileno(), base)
            ):
                return None
            raw = fh.read(TEXT_MAX + 1)
    except OSError:
        return None
    if len(raw) > TEXT_MAX:
        return None
    return raw.decode("utf-8", "replace")


def _lines(text: str) -> int:
    return text.count("\n") + (1 if text and not text.endswith("\n") else 0)


def _head(sess, manual: bool) -> dict:
    """What the same-model path sends ahead of its ask."""
    head = None if manual else getattr(sess, "_cache_head", None)
    if head and head.get("messages") is not None:
        return head
    from yvsai.tools.registry import registry

    return {
        "system": "\n\n".join(sess._system_blocks()),
        "tools": registry.tool_schemas(),
        "settings": reasoning.turn_settings(
            sess.settings, getattr(sess, "remote", None)
        ),
        "messages": list(getattr(sess, "history", None) or []),
    }


def _head_tokens(head: dict) -> int:
    from yvsai.core.compaction import messages_tokens, schema_tokens

    msgs = list(head.get("messages") or [])
    lead = 0
    if not (msgs and getattr(msgs[0], "role", "") == "system"):
        lead = est_tokens(head.get("system") or "")
    return (
        lead
        + messages_tokens(msgs)
        + schema_tokens(head.get("tools"))
        + est_tokens(SECURITY_BRIEF)
        + _FRAME
    )


def _text_costs(texts: dict[str, str | None]) -> dict[str, int]:
    """What each file's text adds to a call on the diff-only path."""
    return {
        p: est_tokens(t[:FILE_CAP]) + _FRAME // 2
        for p, t in texts.items()
        if t is not None
    }


def _fit_diff(hunks, window: int, texts: dict[str, str | None]):
    """`fit` for the diff-only path, where each file's text rides too."""
    return fit(
        hunks,
        window,
        est_tokens(SECURITY_BRIEF) + _FRAME,
        extra=_text_costs(texts),
    )


def _window(sess, named: bool, remote, model) -> int:
    """The reviewer's window: the one a named model's provider declares for it,
    else the session's own."""
    if named and model and remote is not None:
        from yvsai.backend import providers as prov

        try:
            w = remote.window(model, catalogue=prov.providers.items)
        except Exception:  # noqa: BLE001
            w = 0
        return int(w or 0) or FALLBACK_WINDOW
    try:
        return int(sess.effective_ctx() or 0) or FALLBACK_WINDOW
    except Exception:  # noqa: BLE001
        return FALLBACK_WINDOW


def _settings(raw: dict, remote, model, *, side: bool) -> dict:
    """The call's settings, for the reviewer's provider and its model id."""
    from yvsai.backend import providers as prov

    raw = dict(raw)
    if side:
        raw = reasoning.side_call(raw, ANSWER)
    cs = dict(prov.chat_settings(raw, remote))
    if model:
        cs["_model_id"] = model
    return cs


def _span(h: Hunk) -> tuple[int, int]:
    """The new-side lines a hunk covers, first and last; a hunk that only
    deletes covers the line its deletion sits at."""
    _a, _b, c, d = ranges(h)
    return c, c + max(d, 1) - 1


def _holder(f: Finding, sent: list[Hunk]) -> Hunk | None:
    """The sent hunk whose new side holds the finding's line, or None."""
    for h in sent:
        lo, hi = _span(h)
        if h.path == f.file and lo <= f.line <= hi:
            return h
    return None


def _covering(f: Finding, sent: list[Hunk]) -> str:
    """The key of the sent hunk whose new side holds the finding's line, else
    the nearest hunk of its file: the finding's `hunk`."""
    held = _holder(f, sent)
    if held is not None:
        return held.key
    best, gap = "", None
    for h in sent:
        if h.path != f.file:
            continue
        lo, hi = _span(h)
        g = min(abs(f.line - lo), abs(f.line - hi))
        if gap is None or g < gap:
            best, gap = h.key, g
    return best


def _removed(h: Hunk) -> set[int]:
    """The old-side numbers of the lines the hunk removes or replaces."""
    a, _b, _c, _d = ranges(h)
    out: set[int] = set()
    n = a
    for row in (h.text or "").splitlines()[1:]:
        if row.startswith("-"):
            out.add(n)
            n += 1
        elif row.startswith(" "):
            n += 1
    return out


def _settled(
    store: Store,
    sent: list[Hunk],
    trees: dict,
    raised: list[Finding],
    root: Path,
    skip: set[str],
) -> set[str]:
    """The ids of the review's own open findings this diff shows fixed."""
    by_file: dict[str, list[Hunk]] = {}
    for h in sent:
        by_file.setdefault(h.path, []).append(h)
    texts: dict[tuple[str, str], str | None] = {}
    reader: list = []

    def text(tree: str, path: str) -> str | None:
        if (tree, path) not in texts:
            if not reader:
                reader.append(
                    _tree_reader(root, snap.objects_dir(store.scope))
                    or (lambda _t, _p: None)
                )
            texts[(tree, path)] = reader[0](tree, path)
        return texts[(tree, path)]

    def same_file(a: str, b: str, path: str) -> bool:
        if a == b:
            return True
        x = text(a, path)
        return x is not None and x == text(b, path)

    out: set[str] = set()
    for f in store.findings():
        if (
            f.status != "open"
            or f.source != "review"
            or not f.tree
            or f.id in skip
        ):
            continue
        for h in by_file.get(f.file, ()):
            old = (trees.get(h.key) or ("", ""))[0]
            if not old or f.line not in _removed(h):
                continue
            if not same_file(f.tree, old, f.file):
                continue
            lo, hi = _span(h)
            again = any(
                n.file == f.file and lo <= n.line <= hi for n in raised
            )
            if not again:
                out.add(f.id)
            break
    return out


def _covered(store: Store, root: Path, files: set[str]) -> set[str]:
    """The owed and set-aside hunks of `files` that a typed review of the
    working tree has just read."""
    from yvsai.core.security import scope

    rows = [o for o in store.owed_rows() if o.path in files]
    if not rows:
        return set()
    objects = snap.objects_dir(store.scope)
    pairs: dict[tuple[str, str], list] = {}
    for o in rows:
        pairs.setdefault((o.start_tree, o.end_tree), []).append(o)
    out: set[str] = set()
    for (a, b), items in pairs.items():
        got = snap.diff_or_none(
            root, objects, a, b, sorted({o.path for o in items})
        )
        if got is None:
            continue
        by_key = {h.key: h for h in got}
        for o in items:
            h = by_key.get(o.key)
            kept = (
                None
                if h is None
                else scope._kept(root, root / h.path, h.added)
            )
            if kept == "all":
                out.add(o.key)
    return out


def _owe(store: Store, hunks: list[Hunk], trees: dict) -> None:
    store.owe(
        [Owed(h.key, h.path, *trees[h.key]) for h in hunks if h.key in trees]
    )


def _failed(
    store: Store,
    out: Outcome,
    hunks: list[Hunk],
    struck: list[Hunk],
    trees: dict,
    manual: bool,
) -> Outcome:
    """A review that read nothing: strike what failed, then owe every hunk, in
    that order (`Store.owe` leaves out what a third strike set aside)."""
    if not manual:
        out.aside = sorted(store.strike({h.key for h in struck}))
        _owe(store, hunks, trees)
    return out


def _may_send(sess, remote) -> bool:
    """Whether the conversation may go with the review."""
    if not getattr(sess, "_screened", False):
        return True
    from yvsai.core.screen import consent

    return consent.may_send(True, remote is not None)


def _read_texts(
    hunks: list[Hunk], trees: dict, root: Path, store: Store
) -> tuple[dict[str, str | None], dict[str, int]]:
    """Each file's text and line count: from the end tree its hunks came from,
    else off the disk."""
    from_tree = None
    if any(h.key in trees for h in hunks):
        from_tree = _tree_reader(root, snap.objects_dir(store.scope))
    texts: dict[str, str | None] = {}
    counts: dict[str, int] = {}
    for p, hs in _files(hunks):
        tree = next(
            (trees[h.key][1] for h in reversed(hs) if h.key in trees), None
        )
        if tree:
            text = from_tree(tree, p) if from_tree else None
        else:
            text = _live_text(root, p)
        texts[p] = text
        if text is not None:
            counts[p] = _lines(text)
        else:
            # Unreadable: gone, too large, a tree pruned away: the
            # lines its own hunks name are the lines it has.
            counts[p] = max(
                (max(0, r[2] + r[3] - 1) for r in map(ranges, hs)), default=0
            )
    return texts, counts


def batches(
    sess,
    hunks: list[Hunk],
    *,
    store: Store | None = None,
    root: Path | None = None,
    trees: dict[str, tuple[str, str]] | None = None,
) -> list[list[Hunk]]:
    store = store if store is not None else Store(paths.current_scope())
    if root is None:
        root = snap.repo_root(Path.cwd()) or Path.cwd()
    hunks = list(hunks)
    if not hunks:
        return []
    want = str(
        (getattr(sess, "settings", None) or {}).get("security_model", "") or ""
    ).strip()
    try:
        _client, remote, model = sess._reviewer_client(want)
        window = _window(sess, bool(want), remote, model)
        if not want and _may_send(sess, remote):
            head = _head_tokens(_head(sess, True))
            return groups(hunks, window, head_tokens=head)
    except Exception:  # noqa: BLE001
        return [hunks]
    texts, _counts = _read_texts(hunks, dict(trees or {}), Path(root), store)
    return groups(hunks, window, extra=_text_costs(texts))


def run(
    sess,
    hunks: list[Hunk],
    *,
    manual: bool = False,
    should_stop: Callable[[], bool] | None = None,
    store: Store | None = None,
    root: Path | None = None,
    trees: dict[str, tuple[str, str]] | None = None,
    settle: bool = True,
) -> Outcome:
    """Review `hunks` in one call and record what a readable answer said."""
    store = store if store is not None else Store(paths.current_scope())
    if root is None:
        root = snap.repo_root(Path.cwd()) or Path.cwd()
    root = Path(root)
    trees = dict(trees or {})
    hunks = list(hunks)
    if not hunks:
        return Outcome(False, "nothing to review")
    stop = threading.Event()

    def stopped() -> bool:
        return stop.is_set() or bool(should_stop is not None and should_stop())

    def halted(**kw) -> Outcome:
        if not manual:
            _owe(store, hunks, trees)
        return Outcome(False, "stopped", **kw)

    want = str(
        (getattr(sess, "settings", None) or {}).get("security_model", "") or ""
    ).strip()
    client, remote, model = sess._reviewer_client(want)
    if client is None:
        return _failed(
            store,
            Outcome(False, "no model is ready"),
            hunks,
            [],
            trees,
            manual,
        )

    texts, counts = _read_texts(hunks, trees, root, store)
    window = _window(sess, bool(want), remote, model)
    path = "diff" if want else "same"
    head = None
    sent: list[Hunk] = []
    left: list[str] = []
    if path == "same":
        head = _head(sess, manual)
        raw = dict(head.get("settings") or {})
        sent, left = fit(hunks, window, _head_tokens(head))
        if not sent or not _may_send(sess, remote):
            path = "diff"
    else:
        raw = reasoning.turn_settings(getattr(sess, "settings", {}), remote)

    def diff_ask():
        s, lf = _fit_diff(hunks, window, texts)
        sent_texts = {
            h.path: texts[h.path] for h in s if texts.get(h.path) is not None
        }
        return s, lf, diff_only_request(s, sent_texts)

    if path == "diff":
        sent, left, ask = diff_ask()
    else:
        ask = same_model_request(head, sent, local=remote is None)

    retried = False
    while True:
        if not sent:
            out = Outcome(
                False, "nothing fit the window", files_left=left, path=path
            )
            return _failed(store, out, hunks, hunks, trees, manual)
        lh = [h for h in hunks if h.path in set(left)]
        cs = _settings(raw, remote, model, side=path == "diff")
        if stopped():
            return halted(sent=sent, files_left=left, path=path)
        try:
            text, stats, calls = _call(
                client, ask, cs, stopped, stop, manual=manual
            )
        except Exception as e:  # noqa: BLE001
            if stopped():
                return halted(sent=sent, files_left=left, path=path)
            said = str(e).strip()
            line = said.splitlines()[0][:200] if said else type(e).__name__
            too_big = fitting.overflow_limit(said) is not None
            out = Outcome(
                False,
                f"provider error: {line}",
                sent=sent,
                files_left=left,
                path=path,
            )
            return _failed(
                store,
                out,
                hunks,
                (sent if too_big else []) + lh,
                trees,
                manual,
            )
        if stopped():
            return halted(sent=sent, files_left=left, path=path)
        finish = str(getattr(stats, "finish", "") or "")
        parsed = parse(
            text, finish, calls, {h.path: counts[h.path] for h in sent}
        )
        if (
            not parsed.readable
            and parsed.why == "a tool call"
            and path == "same"
            and not retried
        ):
            retried, path = True, "diff"
            sent, left, ask = diff_ask()
            continue
        break

    out = Outcome(
        parsed.readable,
        parsed.why,
        sent=sent,
        files_left=left,
        finish=finish,
        prompt_tokens=int(getattr(stats, "prompt_tokens", 0) or 0),
        cached_tokens=int(getattr(stats, "cached_tokens", 0) or 0),
        path=path,
        dropped=parsed.dropped,
    )
    if not parsed.readable:
        return _failed(store, out, hunks, hunks, trees, manual)
    held = (
        {h.path for h in sent}
        if parsed.unplaced
        else set(parsed.dropped_files)
    )
    out.held = sorted(held)
    hh = [h for h in sent if h.path in held]
    keys = {h.key for h in sent if h.path not in held}
    session = getattr(sess, "_session_id", None)
    if isinstance(session, bool) or not isinstance(session, int):
        session = None
    for f in parsed.findings:
        f.hunk = _covering(f, sent)
        # Where the line is: the end tree of the hunk that holds it, or
        # unknown, which a later review never settles by line
        # (`_settled`).
        holder = _holder(f, sent)
        f.tree = (trees.get(holder.key) or ("", ""))[1] if holder else ""
        f.session = session
        f.title = secret_shapes.redact(f.title)
        f.why = secret_shapes.redact(f.why)
        f.fix = secret_shapes.redact(f.fix)
    # Reviewed, struck no longer, aside no longer, owed no longer.
    store.mark_reviewed(keys)
    out.findings = store.add(parsed.findings)
    if settle and not parsed.dropped:
        store.settle_review(
            _settled(
                store,
                sent,
                trees,
                parsed.findings,
                root,
                skip={f.id for f in out.findings},
            )
        )
    if manual and settle:
        whole = {h.path for h in sent} - held
        store.mark_reviewed(_covered(store, root, whole))
    owed = lh + hh
    if owed and not manual:
        out.aside = sorted(store.strike({h.key for h in owed}))
        _owe(store, owed, trees)
    return out
