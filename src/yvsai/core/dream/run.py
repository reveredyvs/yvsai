"""Functions over `app`, as `core/background.py` is, because the pass is the
Repl acting on its own behalf: it reads `app.settings`, draws on `app.screen`
and reports through `app._schedule`. `read.py` and `consolidate.py` are pure;
this is where they meet a model, the lock and the clock.
"""

from __future__ import annotations

import os
import threading
import time
from typing import NamedTuple

from yvsai import paths
from yvsai.core import trace
from yvsai.core.dream import consolidate as C
from yvsai.core.dream import read
from yvsai.core.dream import state

# Unreadable replies before a range is set aside.
STRIKES = 3
# How often the pass looks again while a turn is running.
WAIT_S = 1.0
# How many times one pass goes back over an inbox a cut reply left candidates
# in.
ROUNDS = 3
# How many complete replies may leave a candidate uncited, or refuse it for a
# reason another op could fix
PASSES = 2
# The answer's room, beside thinking's (`reasoning.side_call`): a quarter of
# the window, between these.
ANSWER_MIN = 4_000
ANSWER_MAX = 16_000
# What the brief does not cover of a call: the date note, each part's note and
# title, the envelopes, the sorter's index frame.
FRAME_TOKENS = 1_500
# The window when nothing declares one (`_window`).
FALLBACK_WINDOW = 32768
CHARS_PER_TOKEN = 3
MIN_BUDGET = 4_000
# Characters one call may read, whatever the window says
CALL_CHARS = 100_000
# The sorter's ceiling. It shows related pages whole where they fit, and a page
# may be 10,000 tokens.
SORT_CALL_CHARS = 400_000
# Conversations one reader call takes at most: each gets an episode and its
# items in the answer, and the answer's room is what runs out.
READ_SESSIONS = 6
PARALLEL = 4
_APPLY_LOCK = threading.Lock()


# The three answers a typed pass offers before it sends this machine's
# conversations to a hosted dream model.
SEND = "send them this time"
SKIP = "skip them"
STOP = "stop"


# -- the model -------------------------------------------------------------


def _wait(app) -> None:
    while getattr(getattr(app, "screen", None), "busy", False):
        time.sleep(WAIT_S)


def ask_for(app):
    """`ask(system, user) -> (text, finish)` on the dream model."""
    from yvsai.backend import providers as prov
    from yvsai.core import reasoning
    from yvsai.core.client import Message

    want = str(app.settings.get("dream_model", "") or "").strip()
    client, remote, model = app._reviewer_client(want)
    if client is None:

        def unready(system: str, user: str) -> tuple[str, str]:
            raise RuntimeError("no model to dream with: no endpoint is ready")

        return unready
    cs = prov.chat_settings(
        reasoning.side_call(
            app.settings, _budgets(app).answer, temperature=0.2
        ),
        remote,
    )
    if model:
        cs["_model_id"] = model
    cs["_bare_notes"] = True
    # However many threads ask this many calls are in flight, and one where
    # the model is this machine's.
    gate = threading.BoundedSemaphore(PARALLEL if remote is not None else 1)

    def ask(system: str, user: str) -> tuple[str, str]:
        _wait(app)
        with gate:
            text, stats, _calls = _own(client).stream_chat(
                [Message("system", system), Message("user", user)],
                cs,
                kind="memory",
            )
        return text or "", str(getattr(stats, "finish", "") or "")

    return ask


def _own(client):
    """A client of the call's own at the same endpoint."""
    from yvsai.core.client import ChatClient

    if not isinstance(client, ChatClient):
        return client
    return type(client)(
        base_url=client.base_url,
        api_key=client.api_key,
        auth_header=client.auth_header,
        auth_prefix=client.auth_prefix,
        extra_headers=client.extra_headers,
    )


def _width(app) -> int:
    """How many calls a pass keeps in flight: `PARALLEL` with a hosted memory
    model, one with this machine's."""
    return PARALLEL if _hosted(app) else 1


def _together(fns: list, width: int) -> list[tuple[object, Exception | None]]:
    """Each callable's `(value, error)`, in order, at most `width` running at
    once."""
    out: list[tuple[object, Exception | None]] = [(None, None)] * len(fns)
    gate = threading.Semaphore(max(1, width))

    def one(i: int, fn) -> None:
        try:
            out[i] = (fn(), None)
        except Exception as e:  # noqa: BLE001
            out[i] = (None, e)
        finally:
            gate.release()

    threads = []
    for i, fn in enumerate(fns):
        gate.acquire()
        th = threading.Thread(
            target=one, args=(i, fn), name="dream-call", daemon=True
        )
        th.start()
        threads.append(th)
    for th in threads:
        th.join()
    return out


def _wave(queue: list, width: int) -> tuple[list, list]:
    """The reader batches to send together, and the rest in order."""
    taken: list = []
    rest: list = []
    ahead: set = set()
    for batch in queue:
        sids = {p.owed.session_id for p in batch.parts}
        if len(taken) < width and not sids & ahead:
            taken.append(batch)
        else:
            rest.append(batch)
        ahead |= sids
    return taken, rest


def _hosted(app) -> bool:
    """Is the dream model somewhere other than this machine's server?"""
    try:
        want = str(app.settings.get("dream_model", "") or "").strip()
        return app._reviewer_client(want)[1] is not None
    except Exception:  # noqa: BLE001
        return True


class Budgets(NamedTuple):
    read: int  # characters a reader call may send
    sort: int  # characters a sorting call may send
    answer: int  # tokens the answer may take, thinking aside


def _window(app) -> int:
    """The dream model's window: the one its provider declares for it, or the
    session's own when no `dream_model` is named, and 32k when nothing says."""
    want = str(app.settings.get("dream_model", "") or "").strip()
    if want:
        try:
            from yvsai.backend import providers as prov

            _client, remote, model = app._reviewer_client(want)
            if remote is not None:
                w = remote.window(
                    model or remote.model, catalogue=prov.providers.items
                )
                if w:
                    return int(w)
        except Exception:  # noqa: BLE001
            pass
        return FALLBACK_WINDOW
    try:
        return int(app.effective_ctx() or 0) or FALLBACK_WINDOW
    except Exception:  # noqa: BLE001
        return FALLBACK_WINDOW


def _budgets(app) -> Budgets:
    """What one call may send and take back, so that the two fit the window
    together."""
    from yvsai.core import reasoning
    from yvsai.core.compaction import est_tokens

    window = _window(app)
    answer = max(ANSWER_MIN, min(ANSWER_MAX, window // 4))
    brief = max(
        est_tokens(read.reader_system()), est_tokens(C.consolidator_system())
    )
    room = window - brief - FRAME_TOKENS - answer - reasoning.SIDE_HEADROOM
    chars = max(MIN_BUDGET, room * CHARS_PER_TOKEN)
    return Budgets(min(CALL_CHARS, chars), min(SORT_CALL_CHARS, chars), answer)


def local_only(owed: list) -> list[int]:
    return [o.session_id for o in owed if str(o.model or "").strip()]


def owed_local(app, every: bool) -> int:
    here = getattr(app, "_scope", "") or "global"
    held = _held_here(app)
    n = 0
    for scope in _scopes(here) if every else [here]:
        owed, _ = read.owed(
            scope, state.load(scope), time.time(), held=held, retry=True
        )
        n += len(local_only(owed))
    return n


def _held_here(app) -> frozenset:
    sid = getattr(app, "_session_id", None)
    if sid is None or not getattr(app, "_screened", False):
        return frozenset()
    return frozenset({int(sid)})


# -- what is shown ---------------------------------------------------------


_STEPS = threading.Lock()


def _label(app, scope: str, text: str, where: str = "") -> None:
    """The bottom bar's word (`☾` is the bar's), and the lock's step for every
    other terminal in the project."""
    with _STEPS:
        steps = getattr(app, "_dream_steps", None)
        if steps is None:
            steps = app._dream_steps = {}
        if text:
            steps[scope] = " · ".join(x for x in (where, text) if x)
        else:
            steps.pop(scope, None)
        if len(steps) > 1:
            label = f"dreaming · {len(steps)} projects at once"
            walk = getattr(app, "_dream_walk", None)
            if walk:
                label += f" · {walk[0]} of {walk[1]} done"
        elif steps:
            label = "dreaming · " + next(iter(steps.values()))
        else:
            label = ""
        app._background_label = label
    if text:
        state.set_step(scope, text)
    screen = getattr(app, "screen", None)
    if screen is not None:
        try:
            screen.invalidate()
        except Exception:  # noqa: BLE001
            pass


def _sayer(app):
    """A line on screen from the dream thread; never one that raises."""
    from yvsai.ui import render

    def say(line: str) -> None:
        def show() -> None:
            try:
                render.info(render.esc(line), app.t)
            except Exception:  # noqa: BLE001
                trace.event("dream_say_error")

        try:
            app._schedule(show)
        except Exception:  # noqa: BLE001
            pass

    return say


def _row_sayer(app):
    """A rail row from the dream thread, its lines folded behind it; never one
    that raises."""
    from yvsai.ui import render

    def say(text: str, lines=(), mark: str = "⧫") -> None:
        def show() -> None:
            try:
                render.result_row(
                    "Dream", text, app.t, mark=mark, lines=list(lines)
                )
            except Exception:  # noqa: BLE001
                trace.event("dream_say_error")

        try:
            app._schedule(show)
        except Exception:  # noqa: BLE001
            pass

    return say


def elsewhere(app) -> str:
    """`dreaming in <name>` when another live process holds this project's
    lock."""
    scope = getattr(app, "_scope", "") or "global"
    held = state.lock_holder(scope)
    if not held or int(held.get("pid") or 0) == os.getpid():
        return ""
    return f"dreaming in {held.get('name') or 'another terminal'}"


# -- the pass --------------------------------------------------------------


def run_pass(
    app,
    scope: str,
    mem,
    ask,
    *,
    by_hand: bool,
    send_local: bool | None,
    say=None,
    where: str = "",
    failed: list | None = None,
) -> list[str]:
    from yvsai.core import identity

    say = say or (lambda line: None)
    if not state.take_lock(scope, identity.whoami()):
        return []
    acts: list[str] = []
    try:
        _run(
            app,
            scope,
            mem,
            ask,
            by_hand,
            bool(send_local),
            say,
            where,
            acts,
            failed,
        )
    finally:
        state.release_lock(scope)
        _label(app, scope, "")
    return acts


def _run(
    app, scope, mem, ask, by_hand, send_local, say, where, acts, failed=None
) -> None:
    now = time.time()
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    if by_hand:
        # Where somebody typed `/dream`: every project here is caught
        # up
        state.reoffer_unwritten(scope)
    st = state.load(scope)
    owed, skipped = read.owed(
        scope, st, now, held=_held_here(app), retry=by_hand
    )
    held_local: list[int] = []
    if not send_local and owed and _hosted(app):
        local = set(local_only(owed))
        held_local = [o.session_id for o in owed if o.session_id in local]
        owed = [o for o in owed if o.session_id not in local]
    st["held_local"] = held_local
    state.save(scope, st)
    if by_hand and not where:
        _say_left(say, owed, skipped, held_local, scope)
    sizes = _budgets(app)
    tally = {
        "read": 0,
        "refused": 0,
        "downgraded": 0,
        "left": 0,
        "none": 0,
        "passed_over": 0,
        "refusals": [],
    }
    try:
        _read_all(
            app,
            scope,
            owed,
            ask,
            sizes.read,
            today,
            say,
            by_hand,
            where,
            tally,
        )
        _consolidate(
            app,
            scope,
            mem,
            ask,
            sizes.sort,
            today,
            say,
            by_hand,
            where,
            acts,
            tally,
        )
    except Exception as e:  # noqa: BLE001
        st = state.load(scope)
        st["retry_after"] = time.time() + state.RETRY_AFTER
        st["last_error"] = f"{type(e).__name__}: {e}"
        state.save(scope, st)
        trace.event("dream_failed", exc=type(e).__name__, by_hand=by_hand)
        if failed is not None:
            failed.append(e)
        if by_hand:
            say(f"dreaming stopped{_in(where)}: {e}")
        return
    st = state.load(scope)
    st["last_run"] = time.time()
    # What `/dream status` lists, the lines no longer printed as they
    # happen.
    st["last_pass"] = {
        "changes": acts[:200],
        "refused": tally["refusals"][:100],
    }
    st.pop("retry_after", None)
    st.pop("last_error", None)
    waiting = sum(len(r.get("cands") or []) for _, r in state.inbox(scope))
    if by_hand and not waiting:
        # The automatic pass waits for this (`state.due`): the catch-up
        # is one somebody typed, and it is not over while candidates
        # wait
        st["caught_up"] = True
    state.save(scope, st)
    state.prune_done(scope, time.time())
    n_left = len(skipped) + tally["left"]
    left = {"skipped": n_left} if n_left else {}
    if by_hand or acts:
        # The daily pass speaks only when it changed a page: nobody
        # asked it, and "1 passed over" every morning is a line nobody
        # reads.
        _say_tally(
            say,
            len(acts),
            tally,
            waiting,
            len(skipped) + tally["left"],
            where=where,
        )
    trace.event(
        "dream",
        read=tally["read"],
        acts=len(acts),
        none=tally["none"],
        passed_over=tally["passed_over"],
        waiting=waiting,
        refused=tally["refused"],
        downgraded=tally["downgraded"],
        held_local=len(held_local),
        by_hand=by_hand,
        **left,
    )


def _in(where: str) -> str:
    """` in <project>` under `/dream all`, where several projects' lines arrive
    in whatever order they finish."""
    return f" in {where}" if where else ""


def _n(k: int, one: str, many: str = "") -> str:
    return f"{k} {one if k == 1 else (many or one + 's')}"


def _say_tally(
    say,
    acts: int,
    tally: dict,
    waiting: int,
    left_out: int = 0,
    where: str = "",
) -> None:
    """What came of a pass, in one line, the only line it prints."""

    parts = []
    if acts:
        parts.append(_n(acts, "change"))
    if tally["none"]:
        parts.append(f"{tally['none']} judged to change nothing")
    if tally["passed_over"]:
        parts.append(f"{tally['passed_over']} passed over")
    if waiting:
        parts.append(f"{waiting} still waiting — /dream again to sort them")
    if left_out:
        parts.append(
            f"{_n(left_out, 'conversation')} left out — they hold text that "
            "may have come from an unfenced screen"
        )
    if parts:
        say(f"dreaming done{_in(where)}: " + ", ".join(parts))


def _say_left(say, owed, skipped, held_local, scope) -> None:
    """The conversations it leaves out are said in its end line (`_say_tally`)."""
    quiet = not (owed or skipped or held_local or state.inbox(scope))
    if quiet:
        say("nothing new to read back over — every session is folded in")


def _row_times(sid: int) -> dict[int, float]:
    """When each message was written, for the source line."""
    from yvsai.store.db import db
    from yvsai.tools.recall import marked

    if marked(sid):
        return {}
    out = {}
    for r in db().record_rows(sid):
        try:
            out[int(r["seq"])] = float(r.get("created") or 0.0)
        except (TypeError, ValueError):
            continue
    return out


def _at(times: dict[int, float], seq: int) -> str:
    """When the cited message was written, to the minute."""
    before = [s for s in times if s <= seq] or list(times)
    when = times.get(seq) or (times[max(before)] if before else 0.0)
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(when or time.time()))


def _place(cands: list[dict], parts: list) -> tuple[list[dict], int]:
    """One that names no session of the call lands on the call's only part, or
    is dropped and counted when the call held several: guessed, it would carry
    an address in a conversation that never said it."""
    by = {p.owed.session_id: p for p in parts}
    out, unplaced = [], 0
    for c in cands:
        sid = c.get("session")
        if sid not in by:
            if len(parts) != 1:
                unplaced += 1
                continue
            sid = parts[0].owed.session_id
        out.append({**c, "session": sid})
    return out, unplaced


def _settle(c: dict, part, times: dict) -> dict:
    seq = c.get("seq")
    if c.get("source") != "you" or seq is None:
        last = max(part.from_seq, part.to_seq - 1)
        seq = (
            part.from_seq
            if seq is None
            else min(max(seq, part.from_seq), last)
        )
    out = {**c, "seq": int(seq), "at": _at(times, int(seq))}
    return read.redact_candidate(out)


def _strike(st: dict, part) -> None:
    sid = part.owed.session_id
    strikes = st.setdefault("strikes", {})
    key = f"{sid}:{part.from_seq}"
    n = int(strikes.get(key, 0) or 0) + 1
    if n < STRIKES:
        strikes[key] = n
        return
    strikes.pop(key, None)
    aside = st.setdefault("aside", [])
    entry = f"{sid}:{part.from_seq}-{part.to_seq}"
    if entry not in aside:
        aside.append(entry)


def _cleared(st: dict, sid: int, frm: int) -> None:
    (st.get("strikes") or {}).pop(f"{sid}:{frm}", None)
    st["aside"] = [
        a
        for a in st.get("aside") or []
        if not str(a).startswith(f"{sid}:{frm}-")
    ]


def _read_all(
    app, scope, owed, ask, budget, today, say, by_hand, where, tally
):
    from yvsai.tools.recall import marked

    held = _held_here(app)
    chosen = len(owed)
    owed = [
        o
        for o in owed
        if o.session_id not in held and not marked(o.session_id)
    ]
    tally["left"] += chosen - len(owed)
    lines = {o.session_id: read.material(o) for o in owed}
    st = state.load(scope)
    marks = st.setdefault("read", {})
    for o in owed:
        if not lines[o.session_id]:
            if marked(o.session_id):
                # Marked between the check above and the read,
                # which refused it: not empty, so not marked as
                # read.
                tally["left"] += 1
                continue
            # Tool calls and harness text alone: nothing for a
            # reader, so read, and marked as read.
            marks[str(o.session_id)] = o.to_seq
            _cleared(st, o.session_id, o.from_seq)
    state.save(scope, st)
    struck = {str(k).split(":", 1)[0] for k in (st.get("strikes") or {})}
    struck |= {str(a).split(":", 1)[0] for a in st.get("aside") or []}
    alone = frozenset(int(s) for s in struck if s.isdigit())
    queue = list(
        read.pack(owed, lines, budget, alone=alone, most=READ_SESSIONS)
    )
    total = len(queue)
    failed: set[int] = set()
    times: dict[int, dict] = {}
    width = _width(app)
    i = 0
    while queue:
        wave, queue = _wave(queue, width)
        calls = []
        for batch in wave:
            parts = [p for p in batch.parts if p.owed.session_id not in failed]
            if parts:
                calls.append(parts)
        if not calls:
            continue
        i += len(calls)
        _label(app, scope, f"reading {i}/{total}", where)
        replies = _together(
            [
                lambda parts=parts: ask(
                    read.reader_system(),
                    read.reader_user(read.Batch(parts), today),
                )
                for parts in calls
            ],
            width,
        )
        error = None
        for parts, (reply, exc) in zip(calls, replies, strict=True):
            if exc is not None:
                error = error or exc
                continue
            text, finish = reply
            cands, episodes, readable = read.parse_reply(text)
            if readable and not (cands or episodes) and parts[0].n > 1:
                readable = False
            if readable and finish == "length" and len(parts) > 1:
                queue[0:0] = [read.Batch([p]) for p in parts]
                total += len(parts)
                trace.event("dream_read", sessions=len(parts), cut=True)
                continue
            if not readable:
                st = state.load(scope)
                for p in parts:
                    _strike(st, p)
                    failed.add(p.owed.session_id)
                state.save(scope, st)
                trace.event("dream_read", sessions=len(parts), readable=False)
                continue
            placed, unplaced = _place(cands, parts)
            told = {e["session"]: e for e in _place(episodes, parts)[0]}
            left: list = []
            if len(parts) > 1:
                answered = (
                    {c["session"] for c in placed}
                    | set(told)
                    | read.nones(text)
                )
                left = [p for p in parts if p.owed.session_id not in answered]
                if left:
                    queue[0:0] = [read.Batch([p]) for p in left]
                    total += len(left)
                    parts = [p for p in parts if p not in left]
            checked, down = read.check_sources(placed, lines)
            tally["downgraded"] += down
            st = state.load(scope)
            for p in parts:
                sid = p.owed.session_id
                if sid not in times:
                    times[sid] = _row_times(sid)
                mine = [
                    _settle(c, p, times[sid])
                    for c in checked
                    if c["session"] == sid
                ]
                ep = told.get(sid)
                if ep is not None:
                    ep = {**read.redact_value(ep), "read_at": time.time()}
                    state.write_episode(
                        scope,
                        sid,
                        p.from_seq,
                        p.to_seq,
                        ep,
                        title=p.owed.title,
                    )
                if mine:
                    state.write_inbox(
                        scope,
                        sid,
                        p.from_seq,
                        p.to_seq,
                        {
                            "session": sid,
                            "scope": scope,
                            "title": p.owed.title,
                            "from": p.from_seq,
                            "to": p.to_seq,
                            "part": [p.k, p.n],
                            "read_at": time.time(),
                            "cands": mine,
                            "episode": ep or {},
                        },
                    )
                st.setdefault("read", {})[str(sid)] = p.to_seq
                _cleared(st, sid, p.from_seq)
                if p.k == p.n:
                    tally["read"] += 1
            state.save(scope, st)
            trace.event(
                "dream_read",
                sessions=len(parts),
                cands=len(checked),
                episodes=len(told),
                downgraded=down,
                unplaced=unplaced,
                left_out=len(left),
                finish=finish,
            )

        if error is not None:
            raise error


def _consolidate(
    app, scope, mem, ask, budget, today, say, by_hand, where, acts, tally
):
    # A file struck this pass is not sent again in it
    struck: set[str] = set()
    if by_hand:
        # As a typed `/dream` retries the ranges set aside.
        state.reoffer_unjudged(scope)
    for _ in range(ROUNDS):
        files = [f for f in state.inbox(scope) if str(f[0]) not in struck]
        if not files:
            return
        queue = [(b, budget) for b in C.batch(files, budget)]
        moved = False
        j = 0
        while queue:
            files_in, room = queue.pop(0)
            j += 1
            total = j + len(queue)
            _label(app, scope, f"sorting {j}/{total}", where)
            cands = C.number(files_in)
            # Before the pages are read, so a page about the user
            # that lands while they are read or the call is out
            # counts as new.
            person = C.person_pages(mem)
            episodes = [C._episode_text(rec) for _, rec in files_in]
            related, index = C.fit(
                cands,
                C.related(mem, cands),
                C.index_lines(mem),
                room,
                episodes,
            )
            try:
                text, finish = ask(
                    C.consolidator_system(),
                    C.consolidator_user(
                        cands,
                        related,
                        index,
                        today,
                        episodes,
                    ),
                )
            except Exception as e:  # noqa: BLE001
                halves = _halved(e, files_in, room)
                if halves is None:
                    raise
                j -= 1
                trace.event(
                    "dream_overflow",
                    files=len(files_in),
                    room=room,
                    then=len(halves),
                )
                if not halves:
                    # Too big for any room: struck like an
                    # unreadable reply, so three nights set
                    # it aside rather than every night
                    # stopping on it.
                    moved |= _unjudged(files_in)
                    struck.update(str(path) for path, _ in files_in)
                queue[:0] = halves
                continue
            decisions, readable = C.parse_decisions(text)
            if not readable:
                trace.event(
                    "dream_consolidate",
                    files=len(files_in),
                    readable=False,
                    finish=str(finish or ""),
                )
                if str(finish or "") == "length" and len(files_in) > 1:
                    j -= 1
                    queue[:0] = [([item], room) for item in files_in]
                    continue
                moved |= _unjudged(files_in)
                struck.update(str(path) for path, _ in files_in)
                continue
            with _APPLY_LOCK:
                out = C.apply(
                    mem,
                    decisions,
                    cands,
                    shown={e[0] for e in related if e[2] is None},
                    partial={
                        e[0]: set(e[2]) for e in related if e[2] is not None
                    },
                    today=today,
                    seen={e[0]: C.mark(e[1]) for e in related},
                    person_pages=person,
                )
            whole = C.complete(finish, decisions)
            for f, (path, record) in enumerate(files_in):
                mine = [c for c in cands if c["_file"] == f]
                theirs = record.get("cands") or []
                judged, left = _sorted(theirs, mine, out, whole)
                for c in judged:
                    if c.get("passed_over"):
                        tally["passed_over"] += 1
                    elif all(
                        x.startswith("none") for x in c.get("judged_by") or []
                    ):
                        tally["none"] += 1
                ids = {c["id"] for c in mine}
                said = (record.get("decisions") or []) + [
                    e for e in out.log if ids & set(e["from"])
                ]
                kept = (record.get("judged") or []) + judged
                if not left:
                    rec = {
                        **record,
                        "cands": kept,
                        "judged_at": time.time(),
                        "decisions": said,
                    }
                    rec.pop("judged", None)
                    state.to_done(path, rec)
                    moved = True
                elif left != theirs:
                    state.rewrite_inbox(
                        path,
                        {
                            **record,
                            "cands": left,
                            "judged": kept,
                            "decisions": said,
                        },
                    )
                    moved = True
            for e in out.log:
                trace.event(
                    "dream_act",
                    op=e["op"],
                    name=e["name"],
                    result="; ".join(e["result"]),
                )
            acts.extend(out.lines)
            tally["refusals"].extend(out.refused)
            tally["refused"] += len(out.refused)
            trace.event(
                "dream_consolidate",
                files=len(files_in),
                cands=len(cands),
                acts=len(out.lines),
                refused=len(out.refused),
                complete=whole,
            )
        if not moved:
            return


def _halved(e: Exception, files_in, room: int):
    """A call the window refused, sent again smaller: its files apart, or one
    file with half the room beside it, down to MIN_BUDGET."""
    from yvsai.core import fitting

    if fitting.overflow_limit(str(e)) is None:
        return None
    if len(files_in) > 1:
        mid = len(files_in) // 2
        return [(files_in[:mid], room), (files_in[mid:], room)]
    if room // 2 >= MIN_BUDGET:
        return [(files_in, room // 2)]
    return []


def _sorted(theirs, mine, out, whole) -> tuple[list, list]:
    """A file's candidates after a reply: those judged, and those that go back
    to the inbox."""
    # What judged each, by the call's own numbers, which restart every
    # round
    by: dict[str, list[str]] = {}
    for e in out.log:
        if e["op"] == "none":
            line = "none" + (f": {e['why']}" if e.get("why") else "")
        else:
            line = f"{e['op']} {e['name']}: " + "; ".join(e["result"])
        for i in e["from"]:
            by.setdefault(i, []).append(line)
    judged, left = [], []
    for orig, c in zip(theirs, mine, strict=False):
        if c["id"] in out.cited:
            judged.append({**orig, "judged_by": by.get(c["id"], [])})
            continue
        orig = dict(orig)
        n = int(orig.get("passes", 0) or 0)
        if c["id"] in out.again:
            orig["refused"] = out.again[c["id"]]
            # A race is the program's timing, not the reply's: no
            # try.
            if c["id"] not in getattr(out, "raced", ()):
                n += 1
        elif whole:
            orig.pop("refused", None)
            n += 1
        if n:
            orig["passes"] = n
        if n >= PASSES:
            orig["passed_over"] = True
            orig["judged_by"] = ["passed over"]
            judged.append(orig)
        else:
            left.append(orig)
    return judged, left


def _unjudged(files_in) -> bool:
    """An unreadable judgement: a strike on each file, and at `STRIKES` the
    file goes to `done/` marked unjudged rather than costing a call on every
    pass for good."""
    moved = False
    for path, record in files_in:
        n = int(record.get("strikes", 0) or 0) + 1
        if n >= STRIKES:
            state.to_done(path, {**record, "strikes": n, "unjudged": True})
            moved = True
        else:
            state.rewrite_inbox(path, {**record, "strikes": n})
    return moved


# -- when it runs ----------------------------------------------------------


def _start(app, go) -> None:
    def body() -> None:
        try:
            go()
        except Exception as e:  # noqa: BLE001
            trace.event("dream_thread_error", exc=type(e).__name__)

    app._dream_thread = threading.Thread(
        target=body, name="dream", daemon=True
    )
    app._dream_thread.start()


def _running(app) -> bool:
    th = getattr(app, "_dream_thread", None)
    return th is not None and th.is_alive()


def maybe_dream(app) -> None:
    """The daily pass, unattended, if one is owed."""
    if not app.settings.get("dream", True):
        return
    # A terminal's only: a subagent and a scheduled run are this program
    # with no screen, and the first turn after a day is often a cron run
    # overnight
    if (
        getattr(app, "_is_child", False)
        or getattr(app, "screen", None) is None
    ):
        return
    if getattr(app, "pages_mem", None) is None or _running(app):
        return
    scope = getattr(app, "_scope", "") or "global"
    if not state.due(state.load(scope), time.time()):
        return
    _start(
        app,
        lambda: run_pass(
            app,
            scope,
            app.pages_mem,
            ask_for(app),
            by_hand=False,
            send_local=False,
            say=_sayer(app),
        ),
    )


def _scopes(here: str) -> list[str]:
    """Every project with sessions, this one first."""
    from yvsai.store.db import db

    found = {str(r["scope"] or "") for r in db().recent(limit=-1)}
    found.discard("")
    rest = sorted(s for s in found if s != paths._safe_scope(here))
    return [here, *rest]


def _open(scope: str):
    from yvsai.store.memory_pages import Memory

    return Memory(
        global_dir=paths.global_memory_dir(),
        project_dir=paths.project_memory_dir(scope),
        index_path=paths.memory_index_file(scope),
        scope=scope,
    )


def dream_now(app, *, all_projects: bool, send_local) -> None:
    """A typed pass, on the dream thread; the terminal never waits."""
    say = _sayer(app)
    if _running(app):
        say("a dream pass is already running")
        return
    here = getattr(app, "_scope", "") or "global"

    def go() -> None:
        ask = ask_for(app)
        scopes = _scopes(here) if all_projects else [here]
        count = threading.Lock()
        done = {"projects": 0, "changes": 0}
        halted: list = []

        tallies: list[str] = []

        def told(line: str) -> None:
            if all_projects and line.startswith("dreaming done"):
                tallies.append(line.removeprefix("dreaming done in "))
                return
            say(line)

        def one(scope: str) -> None:
            if halted:
                return
            mine = paths._safe_scope(scope) == paths._safe_scope(here)
            mem = app.pages_mem if mine and app.pages_mem else _open(scope)
            acts: list[str] = []
            try:
                acts = run_pass(
                    app,
                    scope,
                    mem,
                    ask,
                    by_hand=True,
                    send_local=send_local,
                    say=told,
                    where=paths._safe_scope(scope) if all_projects else "",
                    failed=halted,
                )
            finally:
                if mem is not getattr(app, "pages_mem", None):
                    mem.close()
                with count:
                    done["projects"] += 1
                    done["changes"] += len(acts)
                    if all_projects:
                        app._dream_walk = (done["projects"], len(scopes))

        if not all_projects:
            one(here)
            return
        app._dream_walk = (0, len(scopes))
        try:
            # Projects side by side with a hosted model; the calls
            # they make between them stay inside `ask`'s gate.
            got = _together([lambda s=s: one(s) for s in scopes], _width(app))
        finally:
            app._dream_walk = None
        for scope, (_, exc) in zip(scopes, got, strict=True):
            if exc is not None:
                trace.event(
                    "dream_thread_error", exc=type(exc).__name__, scope=scope
                )
        row = _row_sayer(app)
        if halted:
            row(
                f"stopped: {done['projects']} of {len(scopes)} projects "
                f"looked at, {_n(done['changes'], 'change')} — /dream all "
                "again carries on",
                tallies,
                mark="⚠",
            )
            return
        row(
            f"finished: {_n(len(scopes), 'project')}, "
            f"{_n(done['changes'], 'change')}",
            tallies,
        )

    _start(app, go)
