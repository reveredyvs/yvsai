"""The parent side of the tree."""

from __future__ import annotations

import re

import time as _time

from yvsai.tools.registry import registry


def drain_child_suggestions(agent_id: str, staged: set) -> int:
    """Stage each child's proposed memories as pending rule proposals."""
    from yvsai.core import agents as _ag
    from yvsai.tools.pages_tools import PageWrite

    n = 0
    try:
        for child in _ag.children_of(agent_id):
            st = _ag.read_status(child.id)
            for note in st.get("suggested_memories") or []:
                key = (child.id, note)
                if key in staged:
                    continue
                staged.add(key)
                # `author` as well as `source`: the child WROTE
                # this, and a page signed with the parent's
                # name is the pronoun bug one generation down.
                who = f"agent {child.name or child.id[:8]}"
                PageWrite.propose(
                    "feedback", "durable", note, source=who, author=who
                )
                n += 1
    except Exception:  # noqa: BLE001
        pass
    return n


def sweep_worktrees(root_id: str) -> None:
    """The worktrees of agents that ended below `root_id`, judged, and each one
    kept or left that nobody has been told of queued as a note for this
    conversation."""
    from yvsai.core import agents as _ag
    from yvsai.core import provenance, worktree

    try:
        worktree.sweep(root_id)
        for line in worktree.untold(root_id):
            _ag.queue_notice(root_id, provenance.harness(line))
    except Exception:  # noqa: BLE001
        pass


def agents_running(app) -> int:
    """How many of my subagents are still alive."""
    now = _time.monotonic()
    cached = getattr(app, "_agents_count", None)
    if cached is not None and now - cached[0] < 1.0:
        return cached[1]
    n = app._count_agents()
    try:
        from yvsai.core import workflow_runs

        busy = sum(
            int(r.get("agents_running") or 0)
            for r in workflow_runs.runs()
            if r.get("state") == "running"
        )
    except Exception:  # noqa: BLE001
        busy = 0
    n = max(0, n - busy)
    app._agents_count = (now, n)
    return n


def start_team(app) -> None:
    """Take an identity, offer the tools, and answer children's prompts."""
    from yvsai.core import agents as _ag
    from yvsai.tools import agent as _agent_tools

    if _ag.me() is None:
        import os as _os

        # Adopt the previous session's root rather than minting a new
        # one.
        roots = [
            r
            for r in _ag.roster()
            if r.depth == 0
            and not r.parent
            and (not r.parent_pid or not _ag.parent_alive(r))
        ]
        mine = roots[-1] if roots else None
        for stale in roots[:-1]:
            # Older sessions that left nothing behind. A directory
            # per launch forever is also a roster() that grows
            # forever, and the status bar reads it.
            if not _ag.children_of(stale.id):
                _ag.forget(stale.id)
        if mine is None:
            mine = _ag.create(
                goal="the main conversation",
                depth=0,
                parent_pid=_os.getpid(),
            )
        else:
            # Take ownership: this process answers its children's
            # approvals now, and they check that pid to know they
            # still have somebody to report to.
            _ag.claim(mine.id, _os.getpid())
            _ag.kill_children(mine.id)
            # Keep the tree, drop the post.
            _ag.take_inbox(mine.id)
            mine = _ag.read_spec(mine.id)
        _ag.set_self(mine)
        try:
            _ag.register_root(
                mine.id,
                getattr(app, "_session_uuid", ""),
                _os.getpid(),
            )
        except Exception:  # noqa: BLE001
            pass
    # Each is handed its way to ask as it is registered.
    from yvsai.core import workflow_runs

    workflow_runs.bind(app)
    gate = getattr(app, "gate_tool", None)
    for tl in _agent_tools.agent_tools(0):
        registry.add_tool(tl)
        if gate is not None:
            try:
                gate(tl)
            except Exception:  # noqa: BLE001
                pass


def reconcile_io(app, agent_id: str) -> None:
    """Fold this conversation's reads and writes into the shared indexes."""
    try:
        import os as _os

        from yvsai.core import agents as _ag
        from yvsai.tools.builtin import state as _fs

        cwd = _os.getcwd()
        fresh = [p for p in list(_fs.seen) if p not in app._noted_reads]
        for p in fresh:
            app._noted_reads.add(p)
        if fresh:
            _ag.note_reads_under(agent_id, fresh, cwd)
        for p in list(app._written):
            if p in app._noted_writes:
                continue
            app._noted_writes.add(p)
            _ag.note_write(agent_id, p)
    except Exception:  # noqa: BLE001
        pass


# Two sentences from different children above this cosine are one finding
# twice.
REPEAT_COS = 0.92
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _embedder_of(app):
    """`embed_each` of a running embedder, or None."""
    svc = getattr(app, "embeddings", None)
    emb = getattr(svc, "embedder", None)
    if svc is None or emb is None or not getattr(svc, "active", False):
        return None
    if not getattr(emb, "running", False):
        return None
    return emb.embed_each


def mark_repeats(rows: list, embed, name_of=None, floor: float = REPEAT_COS):
    """Mark, in place, each sentence of a later report that restates a sentence
    of an earlier report from a DIFFERENT sender: `" (also reported by NAME)"`
    appended to the sentence."""
    if embed is None or len(rows) < 2:
        return 0
    if name_of is None:

        def name_of(fid: str) -> str:
            from yvsai.core import agents as _ag

            spec = _ag.read_spec(fid)
            name = getattr(spec, "name", "") if spec is not None else ""
            return f"agent {name}" if name else f"agent {fid}"

    units: list[tuple[int, int, str]] = []  # (row, sentence index, text)
    split: list[list[str]] = []
    for i, r in enumerate(rows):
        parts = [
            x for x in _SENTENCE.split(str(r.get("text", "")).strip()) if x
        ]
        split.append(parts)
        for j, x in enumerate(parts):
            if len(x.split()) >= 3:
                units.append((i, j, x))
    if len(units) < 2:
        return 0
    try:
        vecs = embed([u[2] for u in units])
    except Exception:  # noqa: BLE001
        return 0
    if len(vecs) != len(units):
        return 0
    from yvsai.store.vectors import cosine

    marked = 0
    for a, (ri, si, _) in enumerate(units):
        if not vecs[a]:
            continue
        for b in range(a):
            rj, _sj, _ = units[b]
            if rj >= ri or not vecs[b]:
                continue
            if str(rows[rj].get("from", "")) == str(rows[ri].get("from", "")):
                continue
            if cosine(vecs[a], vecs[b]) >= floor:
                who = name_of(str(rows[rj].get("from", "")))
                split[ri][si] = split[ri][si] + f" (also reported by {who})"
                marked += 1
                break
    if marked:
        for i, r in enumerate(rows):
            r["text"] = " ".join(split[i])
        try:
            from yvsai.core import trace

            trace.event("report_marks", marked=marked, reports=len(rows))
        except Exception:  # noqa: BLE001
            pass
    return marked


def take_reports(app) -> list[str]:
    """Messages my children have sent me, and read→edit notices."""
    from yvsai.core import agents as _ag

    me = _ag.me()
    if me is None:
        return []
    try:
        reconcile_io(app, me.id)
        # A child's proposed memories join the staging area, tagged as
        # the child
        if getattr(app, "pages_mem", None) is not None:
            drain_child_suggestions(
                me.id, getattr(app, "_staged_suggestions", set())
            )
        out = []
        # The seam the screen hangs on.
        row = getattr(app, "_report_row", None)
        # A memory page an agent saved is announced before its report,
        # which counts it
        pages = getattr(app, "_agent_pages", None)
        if pages is not None:
            try:
                pages()
            except Exception:  # noqa: BLE001
                pass
        rows = list(_ag.take_inbox(me.id))
        mark_repeats(rows, _embedder_of(app))
        for m in rows:
            out.append(_ag.envelope(m))
            if row is not None:
                try:
                    row(m)
                except Exception:  # noqa: BLE001
                    pass
        if ready := _ag.ready_note(rows):
            out.append(ready)
        # Read→edit notices ride the same drain: bracketed harness
        # text, already worded, quotable and marked.
        out.extend(_ag.take_notices(me.id))
        return out
    except Exception:  # noqa: BLE001
        return []
