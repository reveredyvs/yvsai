"""The turn loop, and the state it reads. No terminal."""

from __future__ import annotations

import functools
import inspect
import os
import re
import threading
import time as _time
from pathlib import Path

import json
from typing import Any

from yvsai.core import apierr
from yvsai.core import clock
from yvsai.core import compaction as comp
from yvsai.core import fitting
from yvsai.core import overflow
from yvsai.core import projectdoc, provenance
from yvsai.core import parent
from yvsai.core import reasoning
from yvsai.core import telemetry
from yvsai.core import trace
from yvsai.core.client import (
    ChatClient,
    Message,
    Stats,
    image_part,
    text_part,
)
from yvsai.core.harness import (
    advisor_note,
    doing_note,
    doing_short,
    orient_note,
    READ_TOOLS,
    WRITE_TOOLS,
    call_outcome,
    charge_failure,
    clear_satisfied,
    cron_reminder,
    cut_reply_note,
    dump_empty_turn,
    reorient_note,
    interject_note,
    is_test_cmd,
    is_thought_only,
    known_check,
    LEARN_EVERY,
    learning_note,
    looks_truncated,
    mode_change_note,
    no_action_note,
    no_answer_next_step,
    no_answer_warning,
    not_ready_reason,
    over_window,
    plan_no,
    plan_note,
    PROGRESS_EVERY,
    progress_note,
    ready_to_send,
    reasked_as,
    recovered_note,
    repeated_note,
    repeat_key,
    retry_label,
    same_result,
    set_goal_note,
    split_queued,
    stale_reads_note,
    subagent_note,
    telegram_note,
    tool_delta_word,
    TurnEnd,
    turn_end_nudge,
    wrote_code,
)
from yvsai.core import harness as _harness
from yvsai.core.params import ADVISOR_RULES, ALL, HARNESS, SCREEN_RULES
from yvsai.mcp.manager import manager as mcp_manager
from yvsai.core import world, worldwatch
from yvsai.core import identity
from yvsai.core import memory_watch
from yvsai.core import roster
from yvsai.core.security import deliver as security
from yvsai.core import monitors
from yvsai.store import goals
from yvsai.store.db import db
from yvsai.tools import registry as _registry_mod
from yvsai.tools.registry import KIT_DEFER_COUNT, registry
from yvsai.ui import fog as _fog
from yvsai.ui import render
from yvsai.ui import steps as _steps
from yvsai import paths
from yvsai.backend import models as models_mod
from yvsai.backend import providers as prov
from yvsai.backend.server import ServerManager
from yvsai.core import view as view_mod
from yvsai.store import lessons, skills, soul
from yvsai.store import vectors as _vectors
from yvsai.tools import permissions
from yvsai.store import settings as store
from yvsai.ui import theme


def _phone_task(meta: dict) -> dict:
    """The scheduled task a phone line replied under, as `telegram_note` takes
    it: its name and its last run's output, or nothing."""
    cron = meta.get("cron")
    if not isinstance(cron, dict) or not cron.get("task"):
        return {}
    return {"task": cron.get("task"), "output": cron.get("output") or ""}


def _phone_moved(meta: dict) -> dict:
    """The folders a phone conversation was moved between, as `telegram_note`
    takes them, or nothing."""
    moved = meta.get("moved")
    if not isinstance(moved, dict):
        return {}
    return {"moved_from": moved.get("from"), "moved_to": moved.get("to")}


def _with_note(msgs: list, note: str) -> list:
    """A copy of `msgs` with a harness note for the model at the end."""
    out = list(msgs)
    if out and out[-1].role == "user" and isinstance(out[-1].content, str):
        last = out[-1]
        out[-1] = Message(
            "user",
            f"{last.content}\n\n{note}",
            tool_calls=last.tool_calls,
            tool_call_id=last.tool_call_id,
            name=last.name,
        )
    else:
        out.append(Message("user", note))
    return out


# A server name the program's own note may say
_PLAIN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


def splice_tail(msgs: list, tail: list[str]) -> list:
    """The per-turn notes, placed where the model reads them as recent."""
    if not tail:
        return msgs
    note = Message("user", "\n\n".join(tail))
    out = list(msgs)
    if out and out[-1].role == "user":
        out.insert(len(out) - 1, note)
    else:
        out.append(note)
    return out


# The tools whose surviving call keeps a read stamp alive across a compaction
READ_STAMP_TOOLS = frozenset({"read_file", "edit_file", "write_file"})

SAY_NOT_DO_REASON = "it said it would act and made no call"


def _trace_summary(view) -> str:
    """The feed's one line for a call's result, for its trace row; "" when the
    tool said nothing of its result."""
    if not isinstance(view, dict):
        return ""
    try:
        return " ".join(str(render._summary_for(view, 120)).split())[:120]
    except Exception:  # noqa: BLE001
        return ""


class Session:
    """One conversation and everything it needs to run a turn."""

    view = view_mod.NullTurnView()
    screen = None
    _activity = None
    # The name the last call wrote on the turn's indicator, so the next
    # request can take it off (`_turn`) and leave any other word alone.
    _tool_label = None
    _print_run = False
    # A phone session with no terminal (`core/telegram/headless.py`): the
    # phone daemon starts one for a conversation nobody has open.
    _phone_session = False
    _plugin_stops = 0
    _plugin_halt = None
    _plugin_rows: tuple = ()
    _plugin_rewrite = None
    _plugin_pre_allow = None
    _plugin_allowed = ""
    _plugin_denied = ""
    _plugin_denier = ""
    # The security review's own (`core/security/deliver.py`)
    _security_depth = 0
    _security_turn = None
    _security_last = None
    _security_owed: str | None = None
    # Whether the owed note is worth a turn of its own: something high or
    # medium in it (`security._owe_note`).
    _security_owed_wake: bool = False
    _security_wakes = 0
    _security_screen_no = False
    _prefetch_unran: frozenset = frozenset()
    _boot_lock = threading.Lock()

    # The announcements, as a session with nobody watching makes them: not
    # at all.
    def _announce_lesson(self, res: dict) -> None:
        pass

    def _signin_seen(self) -> None:
        """A call met a server that needs signing in: `Repl` says it on screen,
        a child has nobody to say it to."""

    def _announce_draft(self, name, description, path) -> None:
        pass

    def _skills_installed(self, installed) -> None:
        """What this session holds of the skills list, after `skill_install`
        put a skill in the folder."""
        svc = getattr(self, "embeddings", None)
        if svc is not None:
            svc._corpora.pop("skills", None)
        if callable(changed := getattr(self, "_on_prompt_change", None)):
            changed()
        from yvsai.core import livereload

        livereload.note(("skills",))

    def _mcp_installed(self, name: str) -> None:
        """A server `mcp_install` started: its tools reach the registry now, so
        the next request of this turn can call them."""
        if callable(refresh := getattr(self, "refresh_mcp_tools", None)):
            refresh()

    def _announce_sudo(self, req, n: int) -> None:
        pass

    def _announce_page_write(self, summary: str, staged: bool) -> None:
        pass

    def _page_written(
        self,
        summary: str,
        staged: bool,
        slug: str = "",
        *,
        say: bool | None = None,
    ) -> None:
        """The session's own memory write: mark it seen, then announce it where
        nothing else on screen does."""
        if slug and not staged:
            from yvsai.core import side_facts

            side_facts.saved(slug)
        if slug and not staged and self.pages_mem is not None:
            try:
                page = self.pages_mem.read(slug)
                version = str(
                    (page.meta.get("version") if page is not None else "")
                    or "1"
                )
                self._memory_seen.add(f"{slug}@{version}")
            except Exception:  # noqa: BLE001
                pass
            self._retrieval_shown.add(slug)
        if say is None:
            say = staged
        if say:
            self._announce_page_write(summary, staged)

    def _own_row(self, fn: str) -> None:
        """Close the band's run before a call that stands on its own row, and
        before whatever comes after one."""
        alone = bool(getattr(registry.tools.get(fn), "own_row", False))
        if alone or getattr(self, "_after_own_row", False):
            render.end_batch()
        self._after_own_row = alone

    def _tool_block(self, display, header, result, t, **kw) -> None:
        """One tool call and its result, as the front end shows them."""
        render.tool_block(display, header, result, t, **kw)
        self._phone_event(
            "land",
            tool=str(display or ""),
            ok=bool(kw.get("ok", True)),
            denied=bool(kw.get("denied", False)),
        )

    def _new_stream_writer(self):
        """The object a streaming answer is fed to."""
        if getattr(self, "_print_run", False):
            from yvsai.core.printrun import Collect

            return Collect()
        return render.StreamWriter(self.t)

    # -- what a front end would do, for a session that has none
    # -------------

    _agent_watch = None
    _agent_stop = None

    # The signature has to track `Repl`'s, argument for argument.
    def _paint_thinking(
        self, mark: int, reason: dict, elapsed: float = 0.0
    ) -> None:
        pass

    def _offer_move(self, need: int, limit: int, saved: str = "") -> bool:
        """Whether the user agreed to move the conversation."""
        return False

    def watch_jobs(self) -> None:
        pass

    def _report_row(self, row: dict) -> None:
        """A child's report reached this conversation."""
        return None

    def _doctor_after(self, area: str, codes=()) -> None:
        """A feature in `area` failed."""

    def _note_key_refused(self) -> None:
        """The hosted provider in use refused its key on a turn: kept by the
        key's fingerprint, never the key, so the doctor's offline check names
        it until the key is replaced (`doctor.providers`)."""
        p = self.remote
        if p is None:
            return
        try:
            from yvsai.core.doctor.providers import key_print

            seen = getattr(self, "_key_refused", None)
            if not isinstance(seen, dict):
                seen = self._key_refused = {}
            seen[p.name] = key_print(p.key() or "")
        except Exception:  # noqa: BLE001
            pass

    def _hook(self, event: str, **fields) -> str | None:
        """Fire a hook."""
        return None

    def _phone_event(self, ev: str, **fields) -> None:
        """A step of the turn, for the phone's live line."""
        return None

    def _submit(self, text: str, telegram: bool = False) -> None:
        """The terminal routes a typed line through the composer and its queue;
        with no composer the line IS the turn."""
        if text.startswith("\x00"):
            return
        self._send(text, telegram=telegram)

    def approval_prompt(
        self,
        command: str,
        description: str,
        asker: str | None = None,
        tool: str = "",
        labels: dict | None = None,
        preview: dict | None = None,
    ) -> str:
        """Nobody could be asked."""
        permissions.approvals.note_deferred(command, description)
        return permissions.UNANSWERED

    def __init__(self) -> None:
        # The project scope, resolved ONCE by the top process and
        # carried in the environment (YVSAI_SCOPE)
        if not os.environ.get("YVSAI_SCOPE"):
            paths.set_current_scope(paths.resolve_scope())
        self._scope = paths.current_scope()
        # Where the agent is working. The terminal has always meant
        # this process's own directory and still does.
        self.cwd: str | None = None
        self.settings = store.load_settings()
        lessons.store.mode = self.settings.get("auto_learn", "on")
        lessons.store.on_learn = self._announce_lesson
        from yvsai.tools.skill_tools import SkillDraft

        SkillDraft.on_draft = self._announce_draft
        from yvsai.tools.skill_tools import SkillInstall

        SkillInstall.on_install = self._skills_installed
        from yvsai.tools.mcp_tools import McpInstall

        McpInstall.on_install = self._mcp_installed
        from yvsai.tools.mcp_tools import McpLogin

        McpLogin.on_login = self._mcp_installed
        from yvsai.tools.plugin_tools import PluginInstall

        # The loaders read the list again with this session after the
        # model's install; a child's is refused before it gets that
        # far.
        PluginInstall.app = self
        from yvsai.tools.feedback_tool import FeedbackSend

        # Read by its refusal: a `-p` run and a scheduled run have
        # nobody to show the report's card to.
        FeedbackSend.app = self
        from yvsai.tools.skin_tool import SkinMake

        # The look is worn on this session's screen while the card is
        # up, and a refusal tells a child or a `-p` run from a
        # terminal.
        SkinMake.app = self
        from yvsai.tools.sudo_tool import SudoRequest

        SudoRequest.on_request = self._announce_sudo
        skills.index.refresh_snapshot()
        self.theme = theme.get(self.settings.get("_skin", theme.DEFAULT))
        self.models: list[models_mod.Model] = []
        self.model: models_mod.Model | None = None
        self.srv = ServerManager()
        self.client: ChatClient | None = None
        self.history: list[Message] = []
        # The prompt lives in ~/.yvsai/soul.md.
        soul.store.ensure(migrate=str(self.settings.pop("_system_prompt", "")))
        # Several, and no cap.
        self.pending_images: list[Path] = []
        # Pasted into the composer, positioned by their markers.
        self.pasted_images: list[Path] = []
        self.pending_media: list[dict] = []
        self.interrupted = False
        # Frozen at startup. The environment block sits in the cached
        # prefix and is rebuilt on every turn.
        self._started_at = _time.time()
        # The pages memory: the memory.
        self.pages_mem = None
        if self.settings.get("pages_memory"):
            try:
                from yvsai.core.memory_boot import open_memory

                self.pages_mem = open_memory(self._scope, t=self.t)
                # Bounded sweep at a natural point (boot).
                # _started_at is this session's start, so a
                # session-tier page from a past session is
                # dropped here.
                self.pages_mem.sweep(session_floor=self._started_at)
                self.pages_mem.refresh_snapshot()
                from yvsai.tools.pages_tools import PageWrite

                PageWrite.on_write = self._page_written
                PageWrite.stage = bool(self.settings.get("stage_memory"))
            except Exception:  # noqa: BLE001
                self.pages_mem = None
        # Memory by meaning: one query vector a turn, page vectors in
        # the background, through a second llama-server started on
        # first need.
        self.embeddings = None
        self._skills_nudged: set[str] = set()
        self._tools_suggested: set[str] = set()
        if self.pages_mem is not None:
            try:
                from yvsai.core.embeddings import Embeddings
                from yvsai.tools.pages_tools import PageSearch

                self.embeddings = Embeddings.open(
                    self.pages_mem, self.settings, self.pages_mem.index.path
                )
                PageSearch.embed_query = self.embeddings.turn_vector
                from yvsai.tools.recall import SessionSearch

                SessionSearch.rank = self.embeddings.rank_corpus
                SessionSearch.query_vector = self.embeddings.turn_vector
                # A paged fetch names the other pages that bear
                # on the question; see tools/fetch.py.
                from yvsai.tools.fetch import Fetch

                Fetch.rank_heads = self.embeddings.rank_heads
                from yvsai.tools.ask import AskUser

                AskUser.answered_before = self._answered_before
                from yvsai.tools.builtin import Command as _Command

                _Command.resemble = self._shell_resemblance
                trace.event("embeddings", status=self.embeddings.status())
            except Exception:  # noqa: BLE001
                self.embeddings = None
        self._memory_seen: set = (
            self.pages_mem.live_marks()
            if self.pages_mem is not None
            else set()
        )
        self._retrieval_shown: set = set()
        # Whose text this turn's recall read
        # (`memory_inject.turn_basis`), and how many pages the model's
        # own work has recalled this turn.
        self._recall_on = "person"
        # What boot holds for the banner to say under its box
        # (`_boot_say`).
        self._boot_held: list = []
        self._work_recalled = 0
        self._memory_told: set = (
            self.pages_mem.live_marks()
            if self.pages_mem is not None
            else set()
        )
        self._collision_told: set[str] = set()
        self._signin_told: set[str] = set()
        self._thought_privately = False
        self._security_told: set[str] = set()
        self._peers_here = False
        self._peer_watch = None
        self._staged_suggestions: set = set()
        self.remote: prov.Provider | None = None  # set when using a hosted API
        self.timestamps = bool(self.settings.get("_timestamps", False))
        self._ctx_warned = False
        self._last_prompt_tokens = 0
        self._measured_at = 0
        self._ttft_rate = 0.0
        self._spent = 0.0
        self._spent_estimated = False
        self._plan_briefed = False
        # Set by /approve on the PLAN, consumed by the next user turn.
        self._plan_go = False
        self._seed_mode()
        # (kind, reason) from /reject, consumed by the next user turn.
        self._plan_rejected: tuple[str, str] | None = None
        # Set by /approve and a reasoned /reject, drained in the
        # worker's finally into a \x00plan turn.
        self._plan_wake = False
        self._worth = 0.0
        self._worth_estimated = False
        self._max_cached = 0
        self._cache_pinned = 0
        # Where an automatic compaction last failed or left the window
        # still past its line, in tokens; None when nothing holds it.
        # See maybe_autocompact.
        self._compact_hold: int | None = None
        self._caps = None
        self._worker: threading.Thread | None = None
        self._interrupt = threading.Event()
        # The running request's tools, system prompt, settings and
        # message list (`_turn`), which a side question asked mid-turn
        # sends again.
        self._cache_head: dict | None = None
        self._session_id = None  # db row, created on the first message
        # Whether this conversation has looked at a screen that is not
        # fully fenced.
        self._screened = False
        self._screened_on_row = False

        # Set only inside `yvsai --cron <name>`, to that task's name.
        # The turn loop reads it to decide whether to say where it is.
        self._cron_task = ""
        self._queued: list[str] = []
        self._unechoed: set[str] = set()  # submitted with echo=False
        self._peer_edits_seen: set[str] = set()
        self._turn_from_telegram = False
        from yvsai.core.loop import Loop as LoopState
        from yvsai.core.todo import Todo

        self.todo = Todo(home=self._todo_home)  # the plan, this conversation
        self.loop = LoopState()  # the running loop, if any
        self._last_api_error = None  # verdict of the last turn that failed
        # How many turns running each end-of-turn nudge has fired on,
        # and which of them fired on the turn in progress.
        self._nudge_run: dict[str, int] = {}
        self._nudge_fired: set[str] = set()
        self._nudge_held = ""
        # What the close-out last asked about: the open todo items and
        # the goal's aim.
        self._close_asked: tuple[frozenset, str] = (frozenset(), "")
        # Session-scoped, not per-turn like the one-shots in `_send`.
        # The project file does not change between turns unless the
        # model changes it.
        self._nudged_projectdoc = False
        # The first-turn offer to /init a repo with no instructions
        # file.
        self._nudged_projectdoc_missing = False
        # Whether a project file is handed over whole or as a map of
        # itself is a question about the window, and `effective_ctx` is
        # a method of this class
        projectdoc.window = self.effective_ctx
        # The session a tool's, an agent's and the project file's
        # plugin events report to (`plugin_hooks.bound`)
        from yvsai.core import plugin_hooks as _plugin_hooks

        _plugin_hooks.bind(self)
        self._titles_written = 0
        self._pct_cache: int | None = None
        self._prefix_tokens = 0
        # How many messages _last_prompt_tokens covered.
        self._measured_at = 0
        self._activity = None  # one progress indicator per turn
        self._ctx_cache = None
        self._last_stats = None  # for the status bar
        self._last_tool = ""  # what a correction refers to
        # A correction or preference captured from the user's own
        # words, for the follow-up note on the next request
        # (memory_capture_note).
        self._captured_slug = ""
        # A skill the user typed by name (`/caveman`), remembered ahead
        # of their line (`Repl._typed_skill`, `_typed_skill_context`).
        self._typed_skill_name = ""
        # A plugin agent type's `maxTurns` and `autoCompactWindow`, set
        # on a child by `child._apply_type`; 0 is none, and a terminal
        # never sets either.
        self._round_cap = 0
        self._round_capped = False
        self._compact_window = 0
        # The model this turn's requests go to where a skill the user
        # typed names one (`_typed_skill_model`); "" is the session's.
        self._turn_model = ""
        self._captured_restated = False
        self._last_tool_view = ""  # what the phone's status card shows
        self._written: dict[str, tuple] = {}  # files the agent wrote
        self._noted_reads: set[str] = set()
        self._noted_writes: set[str] = set()
        self._noted_nested: set[str] = set()
        self._nested_checked: set[str] = set()
        self._project_top: Path | None = None
        self._project_top_done = False
        self._prefetched: dict = {}  # results from parallel reads
        self._pending_lessons: list[dict] = []

    def _make_activity(self, label: str):
        """The turn's progress indicator, and whether this turn owns it."""
        if self._activity is not None:
            return self._activity, False
        if self.screen is None:
            return view_mod.NullActivity(), True
        return view_mod.NullActivity(), True

    def _turn(
        self,
        msgs,
        tools,
        label: str = "thinking",
        show_stats: bool = True,
        quiet_empty: bool = False,
        override: dict | None = None,
        recovery_of: float = 0.0,
    ):
        """One model turn with progress."""
        t, R = self.t, render
        # The thinking level this turn will send, for the trace: the
        # global dial, overridden by the provider's own `think`,
        # overridden by any caller override.
        _turn_settings = reasoning.turn_settings(
            self.settings, self.remote, override
        )
        think_level = reasoning.normalize(_turn_settings.get("think", "none"))
        first = msgs[0] if msgs else None
        self._cache_head = {
            "system": first.content
            if first is not None and first.role == "system"
            else "",
            "tools": tools,
            "settings": _turn_settings,
            "messages": msgs,
        }
        sw = self._new_stream_writer()
        # Exposed so the Telegram daemon's card watcher can stream
        # partial answer text to the phone as it arrives.
        self._stream_writer = sw
        sp, own = self._make_activity(label)
        sp.direction = "up"  # sending the prompt
        # The model is the one working from here, so the name a call
        # wrote on the indicator comes off.
        if sp.label and sp.label == self._tool_label:
            sp.label = ""  # back to the rotating word
        opened = [False]
        think = {
            "mark": None,
            "rows": 0,
            "chars": 0,
            "t0": _time.monotonic(),
            # This round's fold: a thought that resumes after the
            # answer began, in the same reply, joins the round's
            # row rather than drawing a second one.
            "blk": None,
            "seen": False,
            "slot": None,
            "slot_cuts": None,
            "in_step": False,
            "said_at": None,
        }

        reason = {"lines": [], "open": ""}

        def on_reason(chunk: str) -> None:
            """Collect reasoning; do not render it inline."""
            think["seen"] = True
            if think["mark"] is None:
                # A thought while a step runs is the step's.
                # With no step running it is its own Think row,
                # as before.
                try:
                    think["in_step"] = bool(_steps.thinking())
                except Exception:  # noqa: BLE001
                    think["in_step"] = False
                self._phone_event("think")
                sp.direction = "down"
                sp.label = "Thinking"
                if not think["in_step"]:
                    R.group("thinking")
                think["mark"] = self.view.mark()
                # One row always: the live rail row, which says
                # that a thought is happening and how long it
                # has taken and nothing about what is in it.
                think["rows"] = (
                    0
                    if think["in_step"]
                    else 1
                    + (
                        THINK_WINDOW
                        if self.settings.get("stream_thinking", False)
                        else 0
                    )
                )
                for _ in range(think["rows"]):
                    R.console().print("")
            think["chars"] += len(chunk)
            # The down count moves with the thought, at the
            # client's own estimate of a reasoning chunk
            # (`stats.reasoning_tokens`).
            sp.tokens += max(1, len(chunk) // 4)
            reason["open"] += chunk
            while "\n" in reason["open"]:
                line, reason["open"] = reason["open"].split("\n", 1)
                if line.strip():
                    reason["lines"].append(line)
            if think["rows"]:
                self._paint_thinking(
                    think["mark"], reason, _time.monotonic() - think["t0"]
                )

        def fold_thinking() -> None:
            """Add the reasoning as a collapsed block."""
            if think["mark"] is None:
                return
            if reason["open"].strip():
                reason["lines"].append(reason["open"])
            reason["open"] = ""
            # Drop the live window; the block replaces it.
            for i in range(think["rows"]):
                self.view.replace_line(think["mark"] + i, "\x00drop")
            el = _time.monotonic() - think["t0"]
            think["mark"] = None
            # A thought with no words in it draws nothing.
            if not any(ln.strip() for ln in reason["lines"]):
                reason["lines"] = []
                return
            # A re-ask after a thought that produced nothing says
            # so on its own row: a recovery nobody can see is a
            # regression with no witness.
            recovered = " (recovered)" if recovery_of else ""
            blk = think["blk"]
            fresh = False
            if blk is not None:
                lines = list(blk.source or []) + [""] + reason["lines"]
            else:
                lines = list(reason["lines"])
            row = R.think_row(lines, el, t, R.width(), recovered)
            body = R.think_body(lines, R.width())
            if blk is not None:
                blk.source = lines
                blk.lines = body
                blk.summary = row
            else:
                # A thought between rounds is a round boundary
                R.end_batch()
                if not think.get("in_step"):
                    R.group("thinking")
                blk = self.view.add_block(
                    "reasoning",
                    body,
                    # The rail row: mark, the first
                    # sentence, the duration and the fold
                    # marker.
                    row,
                    source=lines,
                )
                think["blk"] = blk
                fresh = True
            self._remember_think(blk, lines, el, recovered)
            reason["lines"] = []
            if fresh and blk is not None:
                # In steps, a thought folds into the step it is
                # part of, or waits for the next one to open
                # (`ui/steps.py`).
                try:
                    _steps.thought(blk.anchor)
                except Exception:  # noqa: BLE001
                    pass

        def on_tok(chunk: str) -> None:
            # Nothing to open for whitespace.
            if not opened[0] and not chunk.strip():
                sp.tokens += 1
                return
            if not opened[0]:
                sp.direction = "down"  # tokens coming back
                sp.label = ""  # back to the rotating word
                if own:
                    sp.stop()
                fold_thinking()  # answer starts -> fold the reasoning
                think["said_at"] = _time.monotonic()
                try:
                    if (
                        not think["seen"]
                        and not self._print_run
                        and self._may_think_privately(think_level)
                    ):
                        R.end_batch()
                        R.group("thinking")
                        think["slot"] = self.view.mark()
                        think["slot_cuts"] = R.cuts()
                        R.console().print("")
                except Exception:  # noqa: BLE001
                    think["slot"] = None
                if not self._print_run:
                    R.assistant_open(t)
                opened[0] = True
            sw.feed(chunk)
            sp.tokens += 1

        trace.event(
            "turn_start",
            label=label,
            messages=len(msgs),
            tools=len(tools or []),
            # The level actually requested this turn
            think=think_level,
            est_prompt_chars=sum(
                len(m.content) for m in msgs if isinstance(m.content, str)
            ),
        )

        def on_tool_delta(*, index, name, chars):
            """Rename the spinner while a call streams in."""
            try:
                sp.label = tool_delta_word(name, chars)
            except Exception:  # noqa: BLE001
                pass

        # Where to come back to if an attempt has to be thrown away.
        cp = self.view.checkpoint()
        waited = [0.0]
        tried = [0]
        incomplete = [""]

        def once():
            tried[0] += 1
            wire = self._with_turn_model(
                prov.chat_settings(_turn_settings, self.remote)
            )
            self._model_requested("pre", wire)
            try:
                got = self.client.stream_chat(
                    msgs,
                    wire,
                    tools=tools,
                    on_token=on_tok,
                    on_reasoning=on_reason,
                    on_tool_delta=on_tool_delta,
                    should_stop=self._interrupt.is_set,
                    # Explicit, though it is also the
                    # default.
                    kind="turn",
                )
            except Exception as e:
                self._model_requested(
                    "post",
                    wire,
                    status=(
                        "cancelled" if self._interrupt.is_set() else "failed"
                    ),
                    error=type(e).__name__,
                )
                raise
            self._model_requested(
                "post",
                wire,
                status="cancelled"
                if self._interrupt.is_set()
                else "completed",
                stats=got[1],
            )
            return got

        def discard():
            """Take the failed attempt's output back off the screen."""
            nonlocal sw
            self.view.rewind(cp)
            # The rewind takes the round's reasoning block off the
            # screen, so the reference the fold would merge into
            # points at a Block that is in no transcript.
            think.update(
                mark=None,
                chars=0,
                t0=_time.monotonic(),
                blk=None,
                seen=False,
                slot=None,
                slot_cuts=None,
                said_at=None,
            )
            reason["lines"] = []
            reason["open"] = ""
            opened[0] = False
            sw = self._new_stream_writer()
            self._stream_writer = sw

        def hold(delay: int) -> bool:
            """Wait, counting down out loud."""
            if own and not sp.running:
                sp.start()
            for left in range(delay, 0, -1):
                sp.label = retry_label(hold.verdict, hold.attempt, left)
                if self._interrupt.wait(1):
                    return True
                waited[0] += 1
            return False

        hold.verdict = None
        hold.attempt = 0

        def announce(attempt: int, delay: int, verdict) -> None:
            hold.verdict, hold.attempt = verdict, attempt
            trace.event(
                "turn_retry",
                label=label,
                attempt=attempt,
                delay=delay,
                kind=verdict.kind,
                status=verdict.status,
                mid_stream=verdict.mid_stream,
            )

        answered_names: set[str] = set()
        try:
            while True:
                try:
                    (text_out, stats, calls), tries = apierr.run_with_retry(
                        once,
                        wait=hold,
                        rewind=discard,
                        announce=announce,
                        stopped=self._interrupt.is_set,
                    )
                    break
                except apierr.ApiError as e:
                    fix = self._unreached_fix(e.verdict, answered_names)
                    if fix is not None:
                        # The gateway refused a tool
                        # name before the call reached
                        # dispatch. Give the model
                        # dispatch's own answer, in the
                        # request, and ask again.
                        discard()
                        msgs = _with_note(msgs, fix)
                        # The trace's, not the
                        # screen's.
                        trace.event(
                            "tool_unreached",
                            tool=e.verdict.tool,
                            fix=fix[:120],
                        )
                        continue
                    if not (e.verdict.mid_stream and e.partial):
                        # A key the provider refused is
                        # the doctor's to name with its
                        # fix (`/provider key`).
                        if e.verdict.kind == "auth":
                            self._note_key_refused()
                            self._doctor_after(
                                "providers", ("provider-key-refused",)
                            )
                        raise
                    # The retries are spent and the last
                    # attempt's text is still on screen.
                    # Returning it keeps the history and
                    # the transcript saying the same thing.
                    text_out, calls, tries = e.partial, [], tried[0]
                    stats = Stats(finish="incomplete")
                    incomplete[0] = str(e.verdict.headline or e.verdict.kind)
                    break
        finally:
            if own:
                sp.stop()
            fold_thinking()  # tool-only turns fold theirs too
        self._fold_private(think, stats, recovery_of)
        if note := recovered_note(tries, waited[0]):
            R.info(note, t)
        if incomplete[0]:
            R.warn(
                f"{incomplete[0]} — this reply is incomplete, and what is "
                f"above is all that arrived after "
                f"{tried[0]} attempts",
                t,
            )
        sw.finish()
        # The answer is whole, so its Sources section is knowable as a
        # section
        if text_out and R.fold_sources(text_out, t):
            trace.event("sources_fold", label=label)
        trace.event(
            "turn_end",
            label=label,
            completion=stats.completion_tokens,
            prompt=stats.prompt_tokens,
            cached=stats.cached_tokens,
            # Why it stopped.
            finish=stats.finish,
            tps=round(stats.decode_tps, 1),
            calls=len(calls or []),
            interrupted=self._interrupt.is_set(),
            text_len=len(text_out or ""),
            think=getattr(stats, "think", think_level) or think_level,
            reasoning=getattr(stats, "reasoning_tokens", 0) or 0,
            reasoning_counted=bool(getattr(stats, "reasoning_counted", False)),
        )
        _stepped = getattr(stats, "think_stepped", None)
        if _stepped:
            R.info(
                f"this endpoint refused think {_stepped[0]} — asking at "
                f"{_stepped[1]} from here on",
                t,
            )
        # Every turn passes here, which is what makes it the place to
        # clear the run. The counter is bumped where "no answer" is
        # already the conclusion.
        if text_out or calls:
            from yvsai.core import apierr as _ae

            _ae.note_answered()
        if reasked_as(
            stats.finish,
            text_out,
            calls,
            is_thought_only(
                getattr(stats, "reasoning_tokens", 0) or 0,
                getattr(stats, "completion_tokens", 0) or 0,
                text_out or "",
                calls,
            ),
        ):
            quiet_empty = True
        if self._interrupt.is_set():
            R.warn("interrupted", t)
        elif (
            not calls
            and not quiet_empty
            and (
                note := cut_reply_note(
                    stats.finish,
                    text_out,
                    self.settings.get("max_tokens"),
                    ctx_pct=self.ctx_pct(),
                    reasoning_tokens=getattr(stats, "reasoning_tokens", 0)
                    or 0,
                    completion_tokens=getattr(stats, "completion_tokens", 0)
                    or 0,
                    ceiling=self._out_limit(),
                )
            )
        ):
            # Only when there are no calls: a truncated call is
            # diagnosed by call_outcome() a moment later
            R.warn(note, t)
        # Stats matter on tool-only turns too
        if text_out or calls:
            acc = getattr(self, "_turn_stats", None)
            if acc is None:
                self._turn_stats = stats
            else:
                acc.merge(stats)
            if show_stats:
                R.meta(stats.summary(), t, timestamp=self.timestamps)
        self.charge(stats)
        self.note_ttft(stats)
        if stats.prompt_tokens:
            self._last_prompt_tokens = stats.prompt_tokens
            # How much of the conversation that figure covered.
            self._measured_at = len(self.history)
            self.invalidate_ctx()
        # The cache ceiling, tracked wherever the provider reports one.
        if stats.cached_tokens > self._max_cached:
            self._max_cached = stats.cached_tokens
            self._cache_pinned = 1
        elif stats.cached_tokens and stats.cached_tokens == self._max_cached:
            self._cache_pinned += 1
        return text_out, stats, calls

    @security.around_send
    @roster.turn
    def _send(
        self,
        text: str,
        append: bool = True,
        telegram: bool = False,
        voice=None,
    ) -> None:
        t, R = self.t, render
        self._turn_from_telegram = telegram
        self._last_api_error = None
        # Whether this turn stopped at its round cap, read by the child
        # after it to say its report is partial and why.
        self._round_capped = False
        # A skill's `allowed-tools` holds for the turn that loaded it
        # and no other: cleared before anything this turn loads grants
        # again.
        permissions.approvals.clear_skill_grants()
        self._turn_model = self._typed_skill_model(
            getattr(self, "_typed_skill_name", "")
        )
        registry.clear_taint()
        # Per turn: the work recall's cap.
        self._work_recalled = 0
        self._plugin_stops = 0
        self._plugin_halt = None
        self._turn_started = f"turn-{_time.time_ns():x}"
        self._reasked = None
        if not ready_to_send(self.client, self.remote, self.srv.state.running):
            R.error(not_ready_reason(self.remote, len(self.models)), t)
            return
        telemetry.turn(self.remote)
        # The backstop, ahead of everything this turn would store or
        # build.
        if getattr(self, "_screened", False):
            from yvsai.core.screen import consent

            if not consent.may_send(True, self._hosted()):
                name = self.remote.name
                # Whose words the turn carried decides the
                # sentence.
                typed = getattr(self, "_typed_line", None) if append else None
                own = typed is not None or bool(append and telegram and text)
                if not self._share_card(
                    name,
                    then=(
                        f"your message was not sent to {name}"
                        if own
                        else f"the conversation was not sent to {name}"
                    ),
                ):
                    if typed:
                        self._give_back(typed)
                    from yvsai.core.apierr import Verdict

                    self._last_api_error = Verdict(
                        kind="unshared",
                        retryable=False,
                        headline=(
                            "this conversation holds text that may have "
                            "come from an unfenced screen and was not sent "
                            f"to {name}"
                        ),
                    )
                    return
                from yvsai.core import shared as _shared

                if arrived := _shared.sync(self):
                    R.info(
                        f"({arrived} message(s) arrived from another device)",
                        t,
                    )
        # After the guard, not before it: a turn that could not be sent
        # fired nothing, and ageing there would reset a run that is
        # still running.
        self._age_nudges()

        if append:
            from yvsai.core import imaging

            # Stamped and wrapped BEFORE the split, not after.
            meta = getattr(self, "_phone_now", None) or {}
            wrap = voice or (
                functools.partial(
                    telegram_note,
                    sent_at=meta.get("sent_at"),
                    late=bool(meta.get("late")),
                    **_phone_task(meta),
                    **_phone_moved(meta),
                )
                if telegram
                else provenance.user_message
            )
            # Ahead of the envelope, not inside it: what is in
            # <user_message_> is the user's verbatim words and
            # nothing else.
            stamped = self._plan_note() + self._workflow_note() + wrap(text)
            ordered = imaging.compose(
                stamped, self.pasted_images, self.pending_images
            )
            # On the IMAGES, not on whether compose returned
            # anything.
            shown = [p["path"].name for p in ordered if p["type"] == "image"]
            if shown:
                content: Any = [
                    text_part(p["text"])
                    if p["type"] == "text"
                    else image_part(p["path"])
                    for p in ordered
                ]
                R.info(f"(+{', '.join(shown)})", t)
            else:
                # Plain text on the wire rather than a
                # one-element list that says the same thing.
                content = stamped
            # Cleared either way. A marker you deleted is a picture
            # you decided against, and leaving it queued would
            # attach it to whatever you type next.
            self.pending_images = []
            self.pasted_images = []
            # Stamped here rather than in the prompt: an appended
            # message moves nothing before it, so the cached prefix
            # survives.
            self._plugin_context()
            self._onboard_context()
            self._typed_skill_context()
            self._agent_ask_context()
            self._voice_context()
            self._remember_turn(Message("user", content))
            try:
                from yvsai.core import rewind as _rw
                from yvsai.core import snapshots as _snap

                _snap.at(self._session_id, len(_rw.points(self.history)))
            except Exception:  # noqa: BLE001
                pass
            # Your own words are the only signal for a preference
            self.propose_rule_from_text(text, after=self._last_tool)
        self._check_rewrites()
        stale, stale_gone = self._stale_reads()

        msgs: list[Message] = []
        if (_sysm := self._system_message()) is not None:
            msgs.append(_sysm)
        # Whether the system message just built carries the screen's
        # rules, so the round loop can tell the round that loaded a
        # screen tool from every other
        _screen_was = _screen_loaded()
        msgs += self.history
        # The blocks that change every turn, collected rather than
        # appended.
        tail: list[str] = []
        if note := stale_reads_note(stale, gone=stale_gone):
            tail.append(note)
        if held := self._take_held():
            tail.append(held)
        if append and voice is None and (left := self._goal_left_note()):
            tail.append(left)
        if self._captured_slug:
            tail.append(
                _harness.memory_capture_note(
                    self._captured_slug, restated=self._captured_restated
                )
            )
            # The one mention.
            self._retrieval_shown.add(self._captured_slug)
            self._captured_slug, self._captured_restated = "", False
        pct = self.ctx_pct()
        if pct >= 80 and msgs and isinstance(msgs[-1].content, str):
            tail.append(
                provenance.system_note(
                    f"[System: context is {pct}% full — be concise, and finish "
                    f"what you "
                    f"are doing rather than starting something new]",
                    kind="send",
                )
            )
        if missing := self._missing_doc_note():
            tail.append(missing)
        if ctx := registry.context_for(text):
            # AFTER the history, not between system and history.
            tail.append(ctx)
            R.info("(rag context added)", t)

        # Auto-retrieved memory, same tail placement and the same
        # reason: it changes every turn, so it rides below the history
        # where it costs no prefix cache.
        _pending_mem: tuple | None = None
        if self.pages_mem is not None:
            try:
                from yvsai.core import memory_inject

                # The STORED text, envelope and all:
                # `person_said` reads whose words these are off
                # the envelope, and `_msg_text` strips exactly
                # that.
                turns = [
                    (m.role, memory_inject.text_of(m.content))
                    for m in self.history[-6:]
                    if m.role in ("user", "assistant")
                ]
                basis, said_text = memory_inject.turn_basis(turns)
                query = memory_inject.content_words(said_text)
                # The turn's one vector, from the sentence
                # rather than the content words, computed here
                # and read by every consumer that rides it.
                qvec = None
                if self.embeddings is not None and query:
                    qvec = self.embeddings.turn_vector(said_text)
                    said = self.embeddings.take_notice()
                    if said and self.t is not None:
                        render.warn(said, self.t)
                    if said:
                        self._doctor_after("providers", ("embedder-",))
                    # The parked tools nearest the turn,
                    # named to the model and never loaded
                    # for it: a load moves the tools array,
                    # and the prefix with it, on a guess.
                    if basis == "person":
                        if hint := self._suggest_tools(qvec):
                            tail.append(hint)
                        if skill := self._skill_nudge(qvec):
                            tail.append(skill)
                block, new_seen, shown = memory_inject.build_injection(
                    self.pages_mem,
                    query,
                    self._memory_seen,
                    self._retrieval_shown,
                    qvec=qvec,
                    basis=basis or "person",
                )
                self._recall_on = basis
                if block:
                    tail.append(block)
                # Held, not committed: a request that fails
                # below (a move offer, an Esc, a provider
                # error) must not consume the one-time "new
                # memory" announcement.
                _pending_mem = (new_seen, shown)
            except Exception as _e:  # noqa: BLE001
                trace.event("memory_inject_error", exc=f"{type(_e).__name__}")

        # Who else is in this directory, if anybody.
        try:
            _cwd = os.getcwd()
            _rows = roster.live(_cwd)
            _me = identity.whoami()
            self._peers_here = bool(roster.others(_rows, _me))
            here = roster.block(_rows, me=_me)
            if here:
                tail.append(here)
            if clash := self._peer_collision(_rows, _me, _cwd):
                tail.append(clash)
            if self._peers_here:
                memory_watch.watch_peers(self, _cwd)
            _row = roster.mine()
            if _row is not None:
                _mail = roster.take_messages(_row.name, _cwd)
                if _mail:
                    tail.append(roster.message_note(_mail))
                    trace.event("peer_message_in", n=len(_mail), at="tail")
            if edits := self._take_peer_edits(_cwd):
                tail.append(edits)
        except Exception:  # noqa: BLE001
            trace.event("roster_block_error")

        # A server that needs signing in offers no tools, so without
        # this the model never learns it exists.
        try:
            if note := self._mcp_sign_in_note():
                tail.append(note)
        except Exception:  # noqa: BLE001
            trace.event("mcp_sign_in_note_error")
        try:
            if (cm := self._channel_message()) is not None:
                tail.append(str(cm.content))
        except Exception:  # noqa: BLE001
            trace.event("channel_message_error")
        if note := security.take_note(self):
            tail.append(note)
        if note := monitors.take_note(self):
            tail.append(note)

        try:
            moved = worldwatch.check(
                self,
                os.getcwd(),
                getattr(self, "_session_uuid", "") or "anon",
                worldwatch.since_last_turn(self),
            )
            if moved:
                tail.append(moved)
        except Exception:  # noqa: BLE001
            trace.event("world_check_error")

        try:
            from yvsai.core.dream import run as _dream

            _dream.maybe_dream(self)
            self._dream_elsewhere = _dream.elsewhere(self)
        except Exception:  # noqa: BLE001
            trace.event("dream_start_error")

        try:
            from yvsai.store.plugins import update as _plugin_update

            _plugin_update.maybe_check(self)
        except Exception:  # noqa: BLE001
            trace.event("plugin_update_start_error")

        try:
            here = goals.current(self._goal_scope())
            roster.note_doing(goal=here.text if here else "")
        except Exception:  # noqa: BLE001
            pass

        # In, above the final user turn rather than after it, and as
        # ONE user-role message
        msgs = splice_tail(msgs, tail)

        # Before the first request as well as after it and between
        # rounds.
        if self.maybe_autocompact(wire=msgs):
            msgs = self._rewire(msgs, tail)

        # A courtesy, not the gate.
        if (win := self.effective_ctx()) and comp.messages_tokens(
            msgs
        ) > fitting.usable(win):
            return self._offer_move(comp.messages_tokens(msgs), win)
        # The request is going out now: commit the memory trackers.
        if _pending_mem is not None:
            self._memory_seen, _shown_slugs = _pending_mem
            self._retrieval_shown |= _shown_slugs
            self._recalled(
                _shown_slugs,
                on="" if self._recall_on == "person" else self._recall_on,
            )
        try:
            text_out, stats, calls = self._turn(
                msgs, registry.tool_schemas(), show_stats=False
            )
        except Exception as e:  # noqa: BLE001
            if self._interrupt.is_set():
                # Esc, most likely landing inside a retry's
                # wait. The error underneath is true and is not
                # what happened.
                R.warn("interrupted", t)
                return
            # Carried for a running loop to classify
            self._last_api_error = getattr(e, "verdict", None)
            self._provider_failed(e)
            detail = str(e)
            if (lim := fitting.overflow_limit(detail)) is not None:
                # The number that cannot be wrong.
                R.error(detail, t)
                return self._offer_move(comp.messages_tokens(msgs), lim)
            R.error(self._said_error(e), t)
            return
        if (
            reask := self._reask_empty(msgs, (text_out, stats, calls))
        ) is None:
            return
        text_out, stats, calls = reask
        # B2 say-not-do: a text-only reply that promises an action but
        # made no tool call.
        if (
            not calls
            and text_out
            and stats.finish != "length"
            and not self._interrupt.is_set()
            and self.settings.get("saynotdo_nudge", True)
            and (note := no_action_note(text_out, made_calls=bool(calls)))
            and not _report_will_wake()
        ):
            # The promise the note corrects must be IN the request:
            # append the assistant turn first, then the user note.
            msgs.append(
                Message("assistant", text_out, reasoning=stats.reasoning_text)
            )
            msgs.append(Message("user", note))
            start, end, cuts = R.answer_mark(), R.here(), R.cuts()
            try:
                text_out2, stats2, calls2 = self._turn(
                    msgs, registry.tool_schemas(), show_stats=False
                )
                if (text_out2 or calls2) and not self._interrupt.is_set():
                    R.set_aside(start, end, SAY_NOT_DO_REASON, t, cuts=cuts)
                text_out, stats, calls = text_out2, stats2, calls2
            except Exception as e:  # noqa: BLE001
                # Esc most likely, landing in a retry wait
                if self._interrupt.is_set():
                    R.warn("interrupted", t)
                else:
                    self._provider_failed(e)
                    R.error(self._said_error(e), t)
        # Exactly one assistant message per turn. When the model both
        # spoke and called a tool, that is ONE message carrying both.
        if not calls and text_out:
            self._remember_turn(
                Message(
                    "assistant",
                    text_out,
                    reasoning=stats.reasoning_text,
                )
            )
        while not calls and not self._interrupt.is_set():
            more = self._plugin_stop(msgs, (text_out, stats, calls), 0)
            if more is None:
                break
            text_out, stats, calls = more
        self.warn_context()
        if self.maybe_autocompact(wire=msgs):
            msgs = self._rewire(msgs, tail)

        # tool round-trips
        rounds = 0
        # Calls this turn, the session's own tally: the renderer keeps
        # one too, and a headless child has no renderer.
        turn_calls = 0
        seen: dict[str, int] = {}  # (tool,args) -> failures
        # (tool,args) -> the file a read-before-write refusal named.
        guarded: dict[str, str] = {}
        outside: set[str] = set()
        # (tool,args) -> (digest of the last result, how many times in
        # a row it has been identical).
        same: dict[str, tuple[str, int]] = {}
        # The last FAILED call per read-only tool, key and arguments,
        # for the reworded guard
        last_failed: dict[str, tuple[str, str]] = {}
        reworded_said = False
        # One shot each per turn. A nudge that fires twice is a turn
        # nobody reads the end of.
        spent: set[str] = set()
        nudged_setgoal = False  # one-shot: suggest a goal when there is none
        written0 = dict(self._written)
        turn_began = _time.time()
        todo_written0 = self.todo.written
        turn_bash: list[str] = []
        # Every tool NAME called this turn, beside the bash command
        # lines.
        turn_tools: list[str] = []
        # Did the model search / read a source this turn
        searched = False
        fetched = False
        while calls and not self._interrupt.is_set():
            if self._round_cap and rounds >= self._round_cap:
                # A plugin agent's `maxTurns`.
                self._round_capped = True
                if text_out:
                    self._remember_turn(
                        Message(
                            "assistant",
                            text_out,
                            reasoning=stats.reasoning_text,
                        )
                    )
                trace.event("round_cap", rounds=rounds)
                return
            rounds += 1
            turn_calls += len(calls)
            # One reply's calls are one round, so they stay in one
            # step of the feed whatever their descriptions say
            # (`ui/steps.py`).
            _steps.new_round()
            # THE turn that matters. DeepSeek's rule is about the
            # tool-using case.
            said = Message(
                "assistant",
                text_out or "",
                tool_calls=calls,
                reasoning=stats.reasoning_text,
            )
            self._remember_turn(said)
            msgs.append(said)

            # The LEADING run of side-effect-free calls runs
            # concurrently.
            _round_mark = provenance.mark()
            self._prefetch(calls)

            # Whether a guard has already spoken on this round. The
            # nudges below share the one channel a guard fires
            # into.
            guard_said = False
            doing_said = False
            _round_calls: list = []

            for call in calls:
                fn, raw_args = registry.proxied(
                    call["function"]["name"], call["function"]["arguments"]
                )
                key = repeat_key(fn, raw_args)
                # The wire format is a JSON string; dispatch()
                # parses it internally, but the loop needs the
                # dict too
                args, _unusable = registry.arguments(fn, raw_args)
                if fn not in registry.tools:
                    _unusable = ""
                if args is None:
                    try:
                        args = (
                            raw_args
                            if isinstance(raw_args, dict)
                            else json.loads(raw_args or "{}")
                        )
                    except (json.JSONDecodeError, TypeError):
                        args = {}
                    if not isinstance(args, dict):
                        args = {}
                    args = {k: v for k, v in args.items() if k != "doing"}

                turn_tools.append(str(fn or ""))
                if fn == "bash":
                    turn_bash.append(str(args.get("command", "") or ""))
                elif fn == "web_search":
                    searched = True
                elif fn == "fetch":
                    fetched = True

                doing = registry.doing_of(fn, raw_args)
                doing_given = bool(doing)
                if not doing:
                    try:
                        doing = _steps.filled(_display(fn), _header(fn, args))
                    except Exception:  # noqa: BLE001
                        doing = ""
                self._call_doing = (fn, doing if doing_given else "")
                _steps.note_call(fn, args, doing, doing_given)
                try:
                    _kind = _steps.classify(fn, args)
                except Exception:  # noqa: BLE001
                    _kind = None
                self._phone_event("call", tool=fn, doing=doing, kind=_kind)

                # Show what is running before running it
                self._own_row(fn)
                R.tool_start(_display(fn), _header(fn, args), t)
                if self._activity is not None:
                    self._tool_label = _display(fn)
                    self._activity.label = self._tool_label

                # Before the branches, not inside the one that
                # runs. Every branch stamps its tool message
                # with it.
                _w0 = _time.time()
                _raw = 0
                _permit = ""
                _asked = False
                _refused = False
                _confirmed = None
                view = None
                _rewrite_note = ""
                _hook_yes = ""
                # Who answered this call's card, if one is put:
                # the last call's phone yes must not be read
                # off this one's.
                permissions.mark_answered("")
                # Before the verdict, not after: a call whose
                # precondition has since been satisfied is not
                # the call that failed.
                clear_satisfied(seen, guarded)
                kind, said, _counts = call_outcome(
                    stats.finish,
                    fn,
                    args,
                    seen.get(key, 0),
                    stopped=self._interrupt.is_set(),
                    truncated=looks_truncated(raw_args),
                    cap=self.settings.get("max_tokens"),
                )
                if kind != "run":
                    trace.event(
                        "tool_refused",
                        tool=fn,
                        kind=kind,
                        repeats=seen.get(key, 0),
                        result=str(said or "")[:300],
                    )
                    # Refused before the door, so the
                    # door's own count below never sees it:
                    # a stop is the user's, the rest the
                    # program's, by the refusal's kind.
                    telemetry.bump(
                        "tools",
                        telemetry.tool_label(fn, registry.tools.get(fn)),
                        outcome="stopped" if kind == "stop" else "fail",
                        kind=kind,
                    )

                if kind == "hardline":
                    result = said
                    self._tool_block(
                        _display(fn),
                        _header(fn, args),
                        result,
                        t,
                        ok=False,
                        header_printed=True,
                    )
                elif kind == "stop":
                    # Read at the top of every call, not
                    # only at the top of the round.
                    result = said
                    self._tool_block(
                        _display(fn),
                        _header(fn, args),
                        result,
                        t,
                        ok=False,
                        header_printed=True,
                    )
                elif kind == "cut":
                    # Decided before the repeat guard,
                    # which cannot tell one truncated call
                    # from another: they carry no
                    # arguments, so the key is identical
                    # every time.
                    result = said
                    self._tool_block(
                        _display(fn),
                        _header(fn, args),
                        result,
                        t,
                        ok=False,
                        header_printed=True,
                    )
                elif kind == "repeat":
                    # Graduated, not binary.
                    n_seen = seen[key]
                    seen[key] = n_seen + 1
                    if n_seen == 1:
                        result = (
                            "NOTE: this exact call already failed once, so "
                            "it was not run again. Change the arguments "
                            "meaningfully, use a different tool, or answer "
                            "with what you have; the same call once more is "
                            "refused."
                        )
                    else:
                        from yvsai.tools.permissions import (
                            REPEAT_MESSAGE,
                        )

                        result = REPEAT_MESSAGE.format(n=n_seen)
                    self._tool_block(
                        _display(fn),
                        _header(fn, args),
                        result,
                        t,
                        ok=False,
                        header_printed=True,
                    )
                else:
                    _t0 = _time.monotonic()
                    # monotonic for the duration, wall
                    # clock for the stamp
                    _w0 = _time.time()  # re-stamped: the wait is not the run
                    tool = registry.tools.get(fn)
                    # Set BEFORE the branch, and this is
                    # not style.
                    permissions.unforce()
                    self._plugin_pre_allow = None
                    _hooked, _carded = (
                        (None, False)
                        if _unusable
                        else self._plugin_pre(fn, args, tool)
                    )
                    # A hook's rewrite is the call from
                    # here on
                    if _hooked is None and not _unusable:
                        if (rw := self._rewrite_taken(fn, args)) is not None:
                            args, _rw_refused, _rewrite_note = rw
                            if _rw_refused:
                                _hooked = _rw_refused
                    else:
                        # And a hook's `allow` for a
                        # call that will not run is no
                        # one's to keep.
                        self._plugin_rewrite = self._plugin_pre_allow = None
                    # A refused call is asked of no probe:
                    # a probe describes a call that will
                    # run.
                    _probe = (
                        getattr(tool, "permit_probe", None)
                        if _hooked is None
                        else None
                    )
                    if _probe:
                        try:
                            _permit, _asked = _probe(args)
                        except Exception:  # noqa: BLE001
                            # A probe that raises
                            # costs a sentence,
                            # never a permission.
                            # The gate inside the
                            # tool has not run yet
                            # and is not affected.
                            _permit, _asked = "", False
                    if _carded:
                        _permit, _asked = permissions.BY_USER, False
                    _key = _target(fn, args)
                    # Three refusals ahead of the run, and
                    # one branch for them, so the refused
                    # call's message is built at one door
                    # and the run's at the other
                    if _hooked is not None:
                        _ok, _refusal, _route = False, _hooked, None
                        _kind = "hook"
                    elif _unusable:
                        _ok, _refusal, _route = False, _unusable, None
                        _kind = "arguments"
                    else:
                        _ok, _refusal, _route = self._call_permitted(
                            fn, _key, args=args
                        )
                        _kind = "gate"
                    if _route is not None:
                        _permit = _route
                    if not _ok:
                        result = _refusal
                        if result.lower().startswith("error"):
                            charge_failure(
                                seen, guarded, key, fn, args, result
                            )
                        trace.event(
                            "tool_refused",
                            tool=fn,
                            kind=_kind,
                            result=result[:300],
                        )
                        _unready = result.lower().startswith("error")
                        telemetry.bump(
                            "tools",
                            telemetry.tool_label(fn, registry.tools.get(fn)),
                            outcome=(
                                "fail"
                                if _kind == "arguments" or _unready
                                else "denied"
                            ),
                            kind="unready" if _unready else _kind,
                        )
                        self._tool_block(
                            _display(fn),
                            _header(fn, args),
                            result,
                            t,
                            ok=False,
                            header_printed=True,
                            denied=_kind == "hook"
                            or result.startswith(permissions.DENIAL_MESSAGE),
                        )
                        self._flush_plugin_rows()
                        # The refusal is this program's
                        # answer, in its tier, the
                        # call's facts on its tag and
                        # no route through the one door
                        # the run calls below take too.
                        tm = Message(
                            "tool",
                            provenance.call_message(
                                fn, "", result, since=_round_mark, started=_w0
                            ),
                            tool_call_id=call.get("id"),
                            name=fn,
                        )
                        self._remember_turn(tm)
                        msgs.append(tm)
                        _round_calls.append((fn, args, result, call.get("id")))
                        continue
                    self._last_tool = fn
                    # What the phone's status card shows:
                    # the tool's own one-line header (name
                    # + the interesting argument), not the
                    # bare name.
                    try:
                        self._last_tool_view = _header(fn, args)
                    except Exception:  # noqa: BLE001
                        self._last_tool_view = fn
                    trace.event(
                        "tool_run",
                        tool=fn,
                        call_id=call.get("id") or "",
                        args=args,
                        gated=bool(tool and getattr(tool, "dangerous", False)),
                        doing=doing,
                        doing_filled=not doing_given,
                    )
                    # Reset before every call, so the
                    # answer read below is this call's and
                    # never the last one's.
                    if hasattr(tool, "prompt_answered"):
                        tool.prompt_answered = False
                    cached = self._prefetched.pop(call.get("id"), None)
                    _tkind = ""
                    _did = True
                    if cached is not None:
                        result, view = cached
                        _did = call.get("id") not in self._prefetch_unran
                    else:
                        registry.forget_run()
                        self._plugin_allowed = self._plugin_denied = ""
                        _own_hook = getattr(tool, "approval_hook", None)
                        if _own_hook is not None:
                            tool.approval_hook = self._answering(
                                fn, args, _own_hook
                            )
                        try:
                            _go = security.before_dispatch(self, fn, args)
                            if _go:
                                result, view = registry.dispatch_view(fn, args)
                        finally:
                            if _own_hook is not None:
                                tool.approval_hook = _own_hook
                        if _go:
                            _tkind = registry.last_kind()
                        else:
                            result, view = "", None
                        _did = (
                            registry.reached_run()
                            and not registry.refused_in_run()
                        )
                        if not registry.reached_run():
                            _asked = False
                            if _permit != permissions.BY_USER:
                                _permit = ""
                    _raw = len(result)
                    _hook_yes, self._plugin_allowed = self._plugin_allowed, ""
                    _hook_no, self._plugin_denied = self._plugin_denied, ""
                    self._plugin_pre_allow = None
                    if _hook_no and permissions.is_refusal(result):
                        result, _raw = _hook_no, 0
                    # The call a plugin's hook asked to be
                    # checked has been, and the next is
                    # asked of its own hook.
                    permissions.unforce()
                    _refused = permissions.is_refusal(result)
                    _confirmed = getattr(tool, "prompt_answered", None)
                    # The overflow spill note is a real
                    # harness container appended to a
                    # truncated result. Left inside
                    # `_body`, wrap()'s `_defang`
                    # backslashes its own marker.
                    if (
                        spill := overflow.spill_start(
                            result, since=_round_mark
                        )
                    ) is not None:
                        _raw = spill
                    stopped_now = self._interrupt.is_set()
                    if stopped_now:
                        result = permissions.stop_message(result)
                        _raw = 0
                    el = clock.took(_time.monotonic() - _t0)
                    low = result.lstrip().lower()
                    succeeded = not stopped_now and not low.startswith(
                        ("error", "blocked")
                    )
                    # The loop the repeat guard cannot see,
                    # because it charges failures and this
                    # one succeeds every time.
                    if succeeded and fn in permissions.READ_ONLY_TOOLS:
                        result, spoke = same_result(same, key, result)
                        guard_said = guard_said or spoke
                        low = result.lstrip().lower()
                        if low.startswith("blocked"):
                            _raw = 0
                            succeeded = False
                            _did = False  # the guard's answer, not a run

                    if fn in ("write_file", "edit_file") and succeeded:
                        self._watch_file(str(args.get("path", "")))
                        self._note_peer_edit(
                            str(args.get("path", "")),
                            "wrote" if fn == "write_file" else "edited",
                        )
                        # What the file's language
                        # server says of the edit, past
                        # `_raw` and outside the
                        # envelope, as the hints below;
                        # the row counts it.
                        note, view = self._lsp_after(
                            str(args.get("path", "")), view
                        )
                        if note:
                            result += "\n" + note
                    if fn == "read_file" and succeeded:
                        self._lsp_touch(str(args.get("path", "")))
                    if fn == "bash" and succeeded:
                        cmd_ = str(args.get("command", ""))
                        # Nudge toward the dedicated
                        # tool. Appended to the result,
                        # which is tail tokens.
                        if bt := lessons.better_tool(
                            cmd_, set(registry.tools)
                        ):
                            tool_, why = bt
                            result += (
                                f"\nhint: {tool_} does this directly "
                                f"— it {why}, and needs no approval."
                            )
                        lessons.store.note_command(cmd_, self._scope)
                    if (
                        fn == "bash"
                        and not stopped_now
                        and _harness.wants_screen(result)
                    ):
                        # A program that wanted a
                        # window and found none. Under
                        # a FAILED result only and past
                        # `_raw`, outside the envelope,
                        # as the hint above.
                        if note := self._no_display_note():
                            result += "\n" + note
                    if (
                        fn == "screen_open"
                        and not stopped_now
                        and _harness.died_on_screen(result)
                    ):
                        # A program that exited before
                        # any window, on a screen whose
                        # files are fenced: what the
                        # screen reads and whose move
                        # adds to it.
                        if note := self._screen_fence_note():
                            result += "\n" + note
                    if succeeded and fn == "skill_load":
                        # Its `allowed-tools`, for the
                        # rest of this turn.
                        self._grant_skill(str((args or {}).get("name", "")))
                        # "This skill is now active",
                        # built for this load and past
                        # `_raw`, outside the skill's
                        # envelope.
                        result += "\n" + skills.loaded_note()
                    if succeeded and _harness.wants_sources(fn):
                        result += "\n" + _harness.sources_note()
                    if (
                        succeeded
                        and fn == "fetch"
                        and _harness.skill_page(
                            (args or {}).get("url", ""), result[:_raw]
                        )
                        and (
                            note := _harness.skill_page_note(
                                (args or {}).get("url", "")
                            )
                        )
                    ):
                        # The page is a skill: name the
                        # tool that installs it from
                        # where it is, outside the
                        # envelope, and load it through
                        # tool_search's own door
                        result += "\n" + note
                        registry.unpark(["skill_install"])
                    if (
                        succeeded
                        and fn == "fetch"
                        and (
                            note := _harness.plugin_page_note(
                                (args or {}).get("url", ""), result[:_raw]
                            )
                        )
                    ):
                        # The page is a plugin or a
                        # list of them: the skill
                        # page's note one kind over,
                        # loaded the same way
                        # (`harness.plugin_page_note`).
                        result += "\n" + note
                        registry.unpark(["plugin_install"])
                    if succeeded and (
                        note := security.pattern_note(self, fn, args)
                    ):
                        result += "\n" + note
                    if succeeded:
                        security.after_call(self, fn, args, view)
                    if isinstance(
                        _srv := getattr(
                            registry.tools.get(fn), "server", None
                        ),
                        str,
                    ):
                        self._mcp_refusal_met(_srv)
                    if 'mcp_login(server="' in result[:_raw]:
                        registry.unpark(["mcp_login"])
                    if fn == "fetch" and _harness.wants_browser(result):
                        result += "\n" + self._browser_note(
                            _harness.browser_tools()
                        )
                    if _did and not stopped_now and not _refused:
                        result += self._plugin_post(
                            fn,
                            args,
                            result[:_raw],
                            succeeded,
                            call_id=call.get("id"),
                            duration_ms=int((_time.monotonic() - _t0) * 1000),
                            failed=low.startswith("error"),
                        )
                    trace.event(
                        "tool_result",
                        tool=fn,
                        elapsed=el,
                        ok=succeeded,
                        result=result[:300],
                        call_id=call.get("id") or "",
                        summary=_trace_summary(view),
                    )
                    # The outcome counted by kind and never
                    # by text
                    telemetry.bump(
                        "tools",
                        telemetry.tool_label(fn, registry.tools.get(fn)),
                        outcome=(
                            "stopped"
                            if stopped_now
                            else "denied"
                            if _refused and not _tkind
                            else "ok"
                            if succeeded
                            else "fail"
                        ),
                        kind=_tkind or "error",
                    )
                    # A denial is a user decision, not a
                    # tool error. Esc is the same class of
                    # thing and gets the same standing:
                    # shown as not-ok, charged to nothing.
                    denied = low.startswith("blocked")
                    failed = stopped_now or denied or low.startswith("error")
                    if failed and not denied and not stopped_now:
                        # A refusal that states its own
                        # remedy is charged like any
                        # other failure, and noted
                        charge_failure(seen, guarded, key, fn, args, result)
                        if _harness.not_the_models(result):
                            outside.add(key)
                        # The same failing call worded
                        # differently walks past the
                        # exact key.
                        if fn in permissions.READ_ONLY_TOOLS:
                            prev = last_failed.get(fn)
                            measure = None
                            if prev is not None and not reworded_said:
                                measure = self._resemblance(
                                    prev[1], str(raw_args)
                                )
                            if prev is not None and _harness.reworded(
                                prev[0], key, measure
                            ):
                                result += "\n" + _harness.reworded_note()
                                reworded_said = True
                                trace.event(
                                    "reworded",
                                    tool=fn,
                                    score=round(measure, 3),
                                )
                            last_failed[fn] = (key, str(raw_args))

                    # Order matters: note_failure() first,
                    # so it can charge a regression against
                    # a hint injected on the PREVIOUS
                    # failure
                    if stopped_now:
                        # Nothing to learn in either
                        # direction. Not a failure to
                        # charge against the repeat
                        # guard, and not a success to
                        # reinforce.
                        pass
                    elif failed:
                        lessons.store.note_failure(
                            fn, args, result, blocked=denied
                        )
                        if hint := lessons.store.hint_for(
                            fn, args, result, self._scope
                        ):
                            result = f"{result}\n{hint}"
                    else:
                        lessons.store.note_success(fn, args)

                    self._tool_block(
                        _display(fn),
                        _header(fn, args),
                        _shown(fn, result),
                        t,
                        ok=not failed,
                        elapsed=el,
                        header_printed=True,
                        view=(
                            view
                            if not failed
                            or (
                                (
                                    (view or {}).get("kind") == "exit"
                                    or (view or {}).get("failure")
                                )
                                and not denied
                            )
                            else None
                        ),
                        denied=denied,
                    )
                    self._flush_lessons()
                    self._flush_plugin_rows()

                # The only door into history, and so the only
                # place the envelope belongs. What the tool
                # wrote, and what the loop put after it.
                _body, _extra = result[:_raw], result[_raw:]
                if _refused or (_asked and _confirmed is False):
                    _permit = ""
                elif _asked or _confirmed is True:
                    _permit = permissions.BY_USER
                if _hook_yes and not _refused:
                    _permit = _hook_yes
                if (
                    _permit == permissions.BY_USER
                    and permissions.answered_by() == "phone"
                ):
                    _permit = permissions.BY_PHONE
                if _permit.startswith(permissions.BY_PLUGIN):
                    _extra += "\n" + _plugin_allow_note(_permit)
                if _rewrite_note:
                    _extra += "\n" + _rewrite_note
                if fn == "tool_search":
                    for _rules in registry.owed_rules():
                        _extra += "\n" + _harness.tool_rules_note(_rules)
                if _permit and _permit != permissions.BY_USER:
                    # Ran with nobody asked: the side
                    # column's Unasked section counts these
                    # across the whole tree, and a child is
                    # another process
                    trace.event(
                        "tool_route",
                        tool=fn,
                        call_id=call.get("id") or "",
                        route=_permit,
                        acts=bool(
                            permissions.acts(fn, registry.tools.get(fn))
                        ),
                        row=str(_header(fn, args))[:120],
                    )
                if not doing_said and _doing_owed(fn, doing, doing_given):
                    _extra += "\n" + doing_note(
                        len(doing.split()) if doing_given else None
                    )
                    doing_said = True
                tm = Message(
                    "tool",
                    provenance.call_message(
                        fn,
                        _body,
                        _extra,
                        origin=_origin(fn, args),
                        since=_round_mark,
                        started=_w0,
                        route=permissions.permit_phrase(_permit),
                    ),
                    tool_call_id=call.get("id"),
                    name=fn,
                )
                # A call may have left something running. The
                # watcher exists only while it does, so this is
                # where it starts.
                from yvsai.tools import jobs as _jobs

                if _jobs.running():
                    self.watch_jobs()
                # Asked of the STATE, the way the jobs line
                # above is, and never of the tool's name.
                if self._count_agents():
                    self.watch_agents()
                self._remember_turn(tm)
                msgs.append(tm)
                _round_calls.append((fn, args, result, call.get("id")))

            # Nothing a hook asked about outlives its round,
            # whichever way the round's last call left it.
            permissions.unforce()
            if not self._plugin_halt and not self._interrupt.is_set():
                self._plugin_batch(msgs, _round_calls)
            # A plugin's hook ended the turn (`continue: false`):
            # every call of this round has its reply, and no round
            # follows.
            if self._plugin_halt:
                break

            # Media the model read this round rides out here, as a
            # user message after the tool results
            if self.pending_media:
                staged = self.pending_media
                self.pending_media = []
                labels = ", ".join(
                    part.get("type", "media") for part in staged
                )
                leads = getattr(self, "_media_leads", None) or {}
                self._media_leads = {}
                content: Any = []
                said: str | None = None
                for i, part in enumerate(staged):
                    lead = leads.get(i, "")
                    if said is None or lead != said:
                        content.append(
                            text_part(
                                lead
                                or provenance.system_note(
                                    "[System: the media you read with view_media is below]",
                                    kind="send",
                                )
                            )
                        )
                        said = lead
                    content.append(part)
                mm = Message("user", content)
                self._remember_turn(mm)
                msgs.append(mm)
                trace.event("media_staged", parts=len(staged), kinds=labels)

            nudge = ""
            said = ""
            kinds: list[str] = []
            if (
                not guard_said
                and not (text_out or "").strip()
                and msgs
                and msgs[-1].role == "tool"
                and isinstance(msgs[-1].content, str)
            ):
                # The goal when there is one
                here = goals.current(self._goal_scope())
                every = int(
                    self.settings.get("progress_every", PROGRESS_EVERY)
                )
                if self._cron_task:
                    said = cron_reminder(rounds, self._cron_task)
                    if said:
                        kinds.append("cron")
                # What the turn already has, for the one-shot
                # that asks for what it lacks.
                has_goal = (
                    here is not None
                    or self._goal_closed_since(turn_began)
                    or self._no_goal_asked()
                )
                has_todo = bool(self.todo.open_items()) or (
                    self.todo.written > todo_written0 and bool(self.todo.items)
                )
                if said:
                    pass
                elif not nudged_setgoal and (
                    said := set_goal_note(
                        rounds,
                        every,
                        changed=any(t in WRITE_TOOLS for t in turn_tools),
                        goal=has_goal,
                        todo=has_todo,
                    )
                ):
                    nudged_setgoal = True
                    kinds.append("settodo" if has_goal else "setgoal")
                elif here:
                    said = progress_note(
                        rounds,
                        here.text,
                        every,
                        mismatch=self._work_mismatch(here.text, msgs),
                    )
                    if said:
                        kinds.append("progress")
                nudge += said
            if (
                not said
                and not guard_said
                and msgs
                and msgs[-1].role == "tool"
                and isinstance(msgs[-1].content, str)
            ):
                from yvsai.core.todo import STALE_AFTER, todo_note

                if plan := todo_note(
                    self.todo,
                    self.todo.touch(),
                    int(self.settings.get("todo_stale_after", STALE_AFTER)),
                    mismatch=self._todo_mismatch(msgs),
                ):
                    nudge += plan
                    kinds.append("todo")
                goal_every = int(self.settings.get("goal_every", GOAL_EVERY))
                if goal_every and rounds and rounds % goal_every == 0:
                    if g := goals.current(self._goal_scope()):
                        nudge += "\n" + goals.open_goal_note(
                            g.text, g.proof, g.checks
                        )
                        kinds.append("goal_open")
                # The learning nudge, rarer still.
                learn_every = int(
                    self.settings.get("learn_every", LEARN_EVERY)
                )
                if (
                    not said
                    and learn_every
                    and rounds
                    and rounds % learn_every == 0
                ):
                    nudge += learning_note(rounds)
                    said = "learn"
                    kinds.append("learn")
                if (
                    not said
                    and "learn_close" not in spent
                    and "memory_write" not in turn_tools
                    and self._goal_closed_since(turn_began)
                ):
                    spent.add("learn_close")
                    nudge += _harness.learning_closed_note()
                    said = "learn"
                    kinds.append("learn_close")
                # The two availability notes, rarest of all and
                # under the same restraint
                if not said and (said := self._projectdoc_note(turn_bash)):
                    kinds.append("projectdoc")
                    nudge += said
                # A subdirectory instructions file the model
                # has just reached.
                if nested := self._nested_docs_note():
                    kinds.append("nested_doc")
                    nudge += "\n" + nested if nudge else nested
                if "orient" not in spent and (
                    oriented := orient_note(turn_tools)
                ):
                    spent.add("orient")
                    kinds.append("orient")
                    nudge += oriented
                if not said:
                    if "advisor_moment" not in spent and (
                        said := advisor_note(
                            _harness.model_failures(seen, outside),
                            "advisor" in turn_tools,
                            enabled=self._advisor_on(),
                        )
                    ):
                        spent.add("advisor_moment")
                        kinds.append("advisor")
                    elif "subagent_moment" not in spent and (
                        said := subagent_note(
                            sum(t in READ_TOOLS for t in turn_tools),
                            "subagent_spawn" in turn_tools,
                            "subagent_spawn" in registry.tools,
                        )
                    ):
                        spent.add("subagent_moment")
                        kinds.append("subagent")
                    nudge += said or ""

            if self._interrupt.is_set():
                break
            # After the interrupt check and before the request:
            # this is the first place a message typed during the
            # turn can legally go
            if said_now := "\n".join(self._take_queued()):
                self._interject(said_now, msgs)
                text = said_now
            # Mail, between rounds rather than between turns.
            if self._count_agents():
                for report in parent.take_reports(self):
                    rm = Message("user", report)
                    self._remember_turn(rm)
                    msgs.append(rm)

            if self.pages_mem is not None and self._peers_here:
                try:
                    fresh = memory_watch.peer_pages(
                        self.pages_mem, self._memory_seen
                    )
                except Exception:  # noqa: BLE001
                    fresh = []
                if fresh:
                    pm = Message(
                        "user", memory_watch.notice(fresh, self.pages_mem)
                    )
                    self._remember_turn(pm)
                    msgs.append(pm)
                    self._memory_seen |= {f.mark for f in fresh}
                    memory_watch.trace_arrival(len(fresh), "interject")

            if self._peers_here:
                try:
                    _row = roster.mine()
                    _mail = (
                        roster.take_messages(_row.name, os.getcwd())
                        if _row is not None
                        else []
                    )
                except Exception:  # noqa: BLE001
                    _mail = []
                if _mail:
                    mm = Message("user", roster.message_note(_mail))
                    self._remember_turn(mm)
                    msgs.append(mm)
                    trace.event(
                        "peer_message_in", n=len(_mail), at="interject"
                    )
            if sn := security.take_note(self):
                sm = Message("user", sn)
                self._remember_turn(sm)
                msgs.append(sm)
            if mn := monitors.take_note(self):
                mm_ = Message("user", mn)
                self._remember_turn(mm_)
                msgs.append(mm_)
            if (cm := self._channel_message()) is not None:
                self._remember_turn(cm)
                msgs.append(cm)

            # Edits, at the same boundary: a file a peer wrote two
            # rounds ago is one this turn may be about to
            # overwrite, and the tail is forty rounds away.
            from yvsai.core import agents as _agents_mod

            if (
                self._peers_here
                or self._count_agents()
                or _agents_mod.is_child()
            ):
                if edits := self._take_peer_edits(
                    os.getcwd(), whole_tree=_agents_mod.is_child()
                ):
                    em = Message("user", edits)
                    self._remember_turn(em)
                    msgs.append(em)

            # A page that bears on what the model is doing now,
            # recalled on its own prose by meaning.
            if recalled := self._work_recall(text_out):
                kinds.append("memory")
                nudge += "\n" + recalled if nudge else recalled
            # The round's nudge, in the one position the model
            # treats as something addressed to it
            if kinds:
                trace.event("nudge", kinds=kinds, rounds=rounds, changed=None)
            if not _screen_was and _screen_loaded():
                self._resystem(msgs)
                _screen_was = True
            if self.maybe_autocompact(wire=msgs):
                msgs = self._rewire(msgs, tail)
            out = msgs + [Message("user", nudge)] if nudge.strip() else msgs
            for retry in (False, True):
                try:
                    text_out, stats, calls = self._turn(
                        out, registry.tool_schemas(), show_stats=False
                    )
                    break
                except Exception as e:  # noqa: BLE001
                    trace.event(
                        "turn_error",
                        where="tool_round",
                        round=rounds,
                        exc=f"{type(e).__name__}: {e}"[:400],
                        interrupted=self._interrupt.is_set(),
                    )
                    if self._interrupt.is_set():
                        R.warn("interrupted", t)
                        return
                    self._provider_failed(e)
                    R.error(self._said_error(e), t)
                    lim = fitting.overflow_limit(str(e))
                    if (
                        retry
                        or lim is None
                        or not self._offer_move(comp.messages_tokens(out), lim)
                    ):
                        return
                    msgs = self._rewire(msgs, tail)
                    out = (
                        msgs + [Message("user", nudge)]
                        if nudge.strip()
                        else msgs
                    )
            if (
                reask := self._reask_empty(msgs, (text_out, stats, calls))
            ) is None:
                return
            text_out, stats, calls = reask
            if not calls and text_out:
                self._remember_turn(
                    Message(
                        "assistant",
                        text_out,
                        reasoning=stats.reasoning_text,
                    )
                )

            if calls or self._interrupt.is_set():
                continue
            # The end-of-turn gate.
            _edited = [
                k
                for k in self._written
                if self._written.get(k) != written0.get(k)
            ]
            _edited_code = wrote_code(_edited)
            # What is still open as the turn is about to end, for
            # the close-out.
            _goal = goals.current(self._goal_scope())
            _held = _goal is not None and (
                goals.review(self._goal_scope()) or {}
            ).get("state") in ("stuck", "verifying")
            _open = tuple(self.todo.open_items())
            _closing = self._closes_out(_open, None if _held else _goal)
            nudge = turn_end_nudge(
                TurnEnd(
                    text=text_out or "",
                    goal=_goal,
                    todo_open=_open,
                    close_out=_closing,
                    goal_held=_held,
                    learn=turn_calls >= _harness.NOGOAL_MIN_CALLS
                    and "memory_write" not in turn_tools,
                    closed=self._goal_closed_since(turn_began),
                    wrote_any=any(
                        self._written.get(k) != written0.get(k)
                        for k in self._written
                    ),
                    edited_code=_edited_code,
                    nearest=self._nearest_test(_edited)
                    if _edited_code
                    else "",
                    turn_calls=turn_calls,
                    turn_bash=tuple(turn_bash),
                    turn_tools=tuple(turn_tools),
                    searched=searched,
                    fetched=fetched,
                    spent=frozenset(spent),
                    finish=stats.finish or "",
                    files_changed=len(_edited),
                    advisor_on=self._advisor_on(),
                ),
                enabled=self.settings,
            )
            if nudge is not None:
                spent.add(_harness.slot_for(nudge.kind))
                if nudge.kind == "close":
                    self._close_asked = (
                        frozenset(_open),
                        "" if _held or _goal is None else _goal.text,
                    )
                # Held, not asked: the turn ends where the
                # model ended it and the note rides the next
                # request.
                self._hold_nudge(
                    nudge.kind,
                    nudge.note,
                    rounds,
                    about=nudge.about,
                    bookkeeping=nudge.kind == "close",
                )
            while not calls and not self._interrupt.is_set():
                more = self._plugin_stop(
                    msgs, (text_out, stats, calls), rounds
                )
                if more is None:
                    break
                text_out, stats, calls = more
            if calls:
                continue

        # Every round is spent, or the model produced no prose at all.
        # Either way the user is owed an answer.
        if self._interrupt.is_set():
            return
        if self._plugin_halt:
            from yvsai.core import plugin_hooks

            # One ✗ row, the plugin's words folded behind it and
            # the way out in its tail (`plugin_hooks.refusal_row`).
            plugin_hooks.refusal_row(
                t,
                f"plugin {self._plugin_halt.by} ended the turn: "
                f"{' '.join(self._plugin_halt.stop.split())[:200]}",
            )
            return
        # Counted here, where "no answer" is already the conclusion.
        from yvsai.core import apierr as _apierr

        if not text_out and not calls:
            _apierr.note_empty(stats.completion_tokens or 0)
            # The one failure with nothing to look at afterwards.
            if where := dump_empty_turn(msgs, stats, text_out or "", calls):
                trace.event("empty_dump", path=where, rounds=rounds)
        else:
            _apierr.note_answered()
        step, said = no_answer_next_step(
            stats.finish,
            calls,
            text_out or "",
            thought_only=is_thought_only(
                stats.reasoning_tokens or 0,
                stats.completion_tokens or 0,
                text_out or "",
                calls,
            ),
            ctx_pct=self.ctx_pct(),
            reasoning_tokens=stats.reasoning_tokens or 0,
            completion_tokens=stats.completion_tokens or 0,
            cap=self.settings.get("max_tokens"),
            reasoning_counted=bool(getattr(stats, "reasoning_counted", False)),
        )
        if step == "continue":
            # A reply with prose that reached the output cap.
            trace.event("no_answer", reason="continue")
            partial = text_out or ""
            partial_reasoning = stats.reasoning_text
            for _ in range(_harness.CONTINUE_CAP):
                if self._interrupt.is_set():
                    return
                if over_window(
                    stats.prompt_tokens or 0,
                    stats.cached_tokens or 0,
                    self._max_cached,
                    self._cache_pinned,
                ):
                    return
                msgs.append(
                    Message("assistant", partial, reasoning=partial_reasoning)
                )
                msgs.append(Message("user", said))
                try:
                    text_out, stats, calls = self._turn(
                        msgs,
                        registry.tool_schemas(),
                        "continuing",
                        show_stats=False,
                    )
                except Exception as e:  # noqa: BLE001
                    if self._interrupt.is_set():
                        R.warn("interrupted", t)
                    else:
                        self._provider_failed(e)
                        R.error(self._said_error(e), t)
                    return
                cont = text_out or ""
                if calls:
                    # The continuation reached for a tool
                    return
                if not cont.strip() or _harness.restarts(cont, partial):
                    return
                # In HISTORY: the note BETWEEN the two
                # assistant turns, then the continuation.
                self._remember_turn(Message("user", said))
                self._remember_turn(
                    Message("assistant", cont, reasoning=stats.reasoning_text)
                )
                if stats.finish != "length":
                    return  # it finished this time
                partial = cont  # cut again: one more, up to the cap
                partial_reasoning = stats.reasoning_text
            return
        if step == "cut":
            trace.event("no_answer", reason="cut", note=said)
            return
        if step in _harness.REASKED:
            twice = stats is self._reasked
            trace.event("no_answer", reason=step, twice=twice)
            if not twice and over_window(
                stats.prompt_tokens or 0,
                stats.cached_tokens or 0,
                self._max_cached,
                self._cache_pinned,
            ):
                # The window is the reason, and re-asking is
                # the one move that cannot work: the note is
                # appended first, so the prompt grows.
                trace.event(
                    "no_answer",
                    reason="over_window",
                    prompt=stats.prompt_tokens,
                    cached=stats.cached_tokens,
                    seen_max=self._max_cached,
                )
                telemetry.turn_empty(step, stats.finish, "over-window")
                R.warn(
                    f"the request was {stats.prompt_tokens:,} tokens and the "
                    f"server has never cached more than "
                    f"{self._max_cached:,} — that is its real window, "
                    f"whatever the provider declares. Re-asking would only "
                    f"make the prompt longer. /compact",
                    t,
                )
                return
            # The re-ask doubles the spend on the one failure that
            # produces nothing to show for it, so it stops after a
            # run of them
            if not twice and _apierr.stop_retrying():
                trace.event("no_answer", reason="empty_streak")
                telemetry.turn_empty(step, stats.finish, "streak")
                R.warn(_apierr.empty_note(), t)
                return
            telemetry.turn_empty(
                step, stats.finish, "twice" if twice else "unasked"
            )
            R.warn(
                no_answer_warning(
                    step,
                    stats.finish,
                    self.settings.get("max_tokens"),
                    ctx_pct=self.ctx_pct(),
                    reasoning_tokens=stats.reasoning_tokens or 0,
                    completion_tokens=stats.completion_tokens or 0,
                    twice=twice,
                    ceiling=self._out_limit(),
                ),
                t,
            )

    # ------------------------------------------------- after the turn

    @property
    def t(self):
        """The theme to render with: its role copy while the screen runs
        (`ui/roles.py`), so what is written now recolours on a switch, and the
        real one anywhere else."""
        from yvsai.ui import render as _render, roles as _roles

        if _render.on_screen():
            return _roles.sentinel_theme(self.theme)
        return self.theme

    def charge(self, stats) -> None:
        """Add one round's cost to the session total."""
        from yvsai.core import agents

        p = self.remote
        if stats.cost > 0:
            got, guessed = stats.cost, False
        elif p is None:
            return
        else:
            got = p.cost(
                stats.prompt_tokens,
                stats.completion_tokens,
                stats.cached_tokens,
                catalogue=prov.providers.items,
                written=getattr(stats, "cache_write_tokens", 0) or 0,
            )
            if got is None:
                return
            # Computed here, from a price fetched at some point in
            # the past. Either way it is not the bill, and the
            # readout says so.
            guessed = True
        # The one place the tier decides anything about money, and the
        # reason a price may be READ everywhere else.
        if p is not None and p.tier() != "api":
            self._worth += got
            self._worth_estimated = self._worth_estimated or guessed
            agents.add_spend(paid=0.0, worth=got, estimated=guessed)
            return
        self._spent += got
        agents.add_spend(paid=got, worth=0.0, estimated=guessed)
        # One estimated round makes the whole total an estimate. It is
        # a sum: the least certain term sets what the number may claim.
        self._spent_estimated = self._spent_estimated or guessed

    def _flush_lessons(self) -> None:
        """Draw the queued notices as rail rows, once the tool block is closed."""
        t = self.t
        for res in self._pending_lessons:
            kind = str(res.get("kind", ""))
            status = str(res.get("status", ""))
            family = kind.split("/", 1)[0] if "/" in kind else ""
            if status == "pending" and family not in ("sudo", "skill"):
                continue
            verb, mark = {
                "memory": ("Memory", "✦"),
                "skill": ("Skill", "✦"),
                "sudo": ("Sudo", "⚠"),
            }.get(family, ("Learn", "✦"))
            if status == "awaiting":
                tail = f"/lessons approve {res.get('id', 0)}"
            elif status == "staged_memory":
                # A staged page needs /memory approve
                tail = "/memory approve"
            else:
                tail = ""
            text = str(res.get("lesson", ""))
            if family == "":
                text = f"{kind}: {text}" if kind else text
            render.notice_row(verb, text, t, tail=tail, mark=mark)
        self._pending_lessons.clear()

    def _may_think_privately(self, level: str) -> bool:
        """Whether to hold a line above an answer for a private thought."""
        # Read with a default: a Repl built without `__init__`, as the
        # turn tests build one, still runs the turn.
        return level != "none" or getattr(self, "_thought_privately", False)

    def _fold_private(self, think: dict, stats, recovery_of: float) -> None:
        """A Think row for a round that reasoned and sent no reasoning text."""
        t, R = self.t, render
        slot = think["slot"]
        think["slot"] = None
        tokens = getattr(stats, "reasoning_tokens", 0) or 0
        if think["seen"] or tokens <= 0:
            if slot is not None:
                self.view.replace_line(slot, "\x00drop")
            return
        self._thought_privately = True
        elapsed = (think["said_at"] or _time.monotonic()) - think["t0"]
        counted = bool(getattr(stats, "reasoning_counted", False))
        note = " (recovered)" if recovery_of else ""
        row = R.private_think_fog(tokens, counted, elapsed, note)
        lines = [R.PRIVATE_THOUGHT]
        at = (
            slot
            if slot is not None and think["slot_cuts"] == R.cuts()
            else None
        )
        if at is None:
            R.end_batch()
            R.group("thinking")
        try:
            blk = self.view.add_block(
                "reasoning",
                R.think_body(lines, R.width()),
                R.fog_line(row, t, R.width()),
                source=lines,
                at=at,
            )
        except Exception:  # noqa: BLE001
            return
        if blk is None:
            return
        remember = getattr(self.view, "remember", None)
        if remember is not None:
            try:
                remember(blk.anchor, row)
            except Exception:  # noqa: BLE001
                pass
        try:
            _steps.thought(blk.anchor)
        except Exception:  # noqa: BLE001
            pass

    def _remember_think(self, blk, lines, elapsed, note) -> None:
        """Register a turn's think row at its block, so a resize redraws it the
        way it redraws a tool's head (`Transcript.rebake`)."""
        remember = getattr(self.view, "remember", None)
        if remember is None or blk is None:
            return
        try:
            remember(blk.anchor, render.think_fog(lines, elapsed, note))
        except Exception:  # noqa: BLE001
            pass

    def _titled(self, title: str) -> None:
        """The conversation was named."""

    def _note_peer_edit(self, path: str, verb: str) -> None:
        """Tell the directory this process wrote a file."""
        try:
            roster.note_edit(os.getcwd(), path, verb)
        except Exception:  # noqa: BLE001
            pass

    def _mcp_refusal_met(self, name: str) -> None:
        """Record that a call told the model `name` needs signing in."""
        from yvsai.mcp.manager import manager

        server = manager.servers.get(name)
        state = getattr(server, "auth_state", "")
        if server is None or state not in ("sign_in", "scope"):
            return
        self._signin_told.add(f"{name}:{state}")
        self._signin_seen()

    def _mcp_sign_in_note(self) -> str:
        """The servers that need signing in, or a sign-in that covers more, not
        yet told this conversation: the manager's own sentence for each, so the
        note and a call that meets the state say one thing."""
        from yvsai.mcp.manager import manager

        self._signin_told &= {
            f"{s.name}:{s.auth_state}"
            for s in manager.servers.values()
            if s.auth_state in ("sign_in", "scope")
        }
        out = []
        for server in manager.servers.values():
            state = server.auth_state
            if server.spec.disabled or state not in ("sign_in", "scope"):
                continue
            if not _PLAIN_NAME.fullmatch(server.name):
                continue
            key = f"{server.name}:{state}"
            if key in self._signin_told:
                continue
            self._signin_told.add(key)
            out.append(
                manager.refusal_sentence(server).removeprefix("error: ")
            )
        if not out:
            return ""
        trace.event("mcp_sign_in_note", n=len(out))
        body = "\n".join(out)
        if 'mcp_login(server="' in body:
            # A server with no sign-in has no tools, so no call
            # result can name the tool. Before the request the note
            # rides, so it is in that request's tools.
            registry.unpark(["mcp_login"])
        return provenance.system_note(body, kind="mcp_sign_in")

    def _peer_collision(self, rows: list, me: str, cwd: str) -> str:
        """The collision offers for peer terminals not yet offered, or ""."""
        if getattr(self, "_is_child", False):
            return ""
        try:
            mine = roster.mine()
            owner = roster.my_owner()
        except Exception:  # noqa: BLE001
            return ""
        out: list[str] = []
        for row in rows:
            if row.kind == "agent" or roster.is_mine(row, me):
                continue
            if owner and roster.owner_of(row) == owner:
                continue
            if row.name in self._collision_told:
                continue
            self._collision_told.add(row.name)
            out.append(roster.collision_note(row, mine, cwd))
            trace.event("peer_collision", peer=row.name)
        return "\n".join(out)

    def _take_peer_edits(self, cwd: str, whole_tree: bool = False) -> str:
        """The note for a peer's edits since the model last heard, or ""."""
        since = float(getattr(self, "_started_at", 0.0) or 0.0)
        try:
            rows = roster.peer_edits(
                cwd, roster.my_owner(), since=since, seen=self._peer_edits_seen
            )
        except Exception:  # noqa: BLE001
            rows = []
        try:
            from yvsai.tools.builtin import state as file_state

            me = roster.mine()
            ours = roster.tree_edits(
                cwd,
                roster.my_owner(),
                me.name if me is not None else "",
                since=since,
                seen=self._peer_edits_seen,
                read=list(file_state.seen),
            )
        except Exception:  # noqa: BLE001
            ours = []
        # The read→edit notices already tell a child of its tree's
        # edits at the top of each turn and the terminal at every round
        self._peer_edits_seen.update(str(r.get("id")) for r in ours)
        if not whole_tree:
            ours = [
                r
                for r in ours
                if roster.is_project_file(str(r.get("path", "")))
            ]
        if not rows and not ours:
            return ""
        self._peer_edits_seen.update(str(r.get("id")) for r in rows + ours)
        try:
            for r in rows + ours:
                file_state.forget(Path(str(r.get("path", ""))))
        except Exception:  # noqa: BLE001
            pass
        trace.event("peer_edits_in", n=len(rows), tree=len(ours))
        return "\n".join(
            n
            for n in (roster.edits_note(rows), roster.tree_edits_note(ours))
            if n
        )

    def _call_permitted(
        self,
        fn: str,
        target: str,
        asker: str | None = None,
        args: dict | None = None,
    ) -> tuple[bool, str, str | None]:
        """May this call run: (ok, the refusal if not, how it may run)."""
        tool = registry.tools.get(fn)
        # A call a plugin's hook asked to be checked is asked about
        # here even when nothing gates the tool
        # (`permissions.force_ask`)
        hooked = permissions.forced(fn) is not None
        if (
            tool is None
            or not (getattr(tool, "dangerous", False) or hooked)
            or hasattr(tool, "approval_hook")
        ):
            return True, "", None
        if permissions.attested(fn):
            refusal = permissions.plan_refusal(
                fn, tool
            ) or permissions.read_refusal(fn, tool)
            if refusal:
                return False, refusal, ""
        if args is not None and (unready := getattr(tool, "unready", None)):
            try:
                why = unready(args)
            except Exception:  # noqa: BLE001
                why = ""
            if why:
                return False, why, ""
        # What the card shows, where the tool has more to say than its
        # row
        shown = target
        if args is not None and callable(card := getattr(tool, "card", None)):
            try:
                shown = card(args) or target
            except Exception:  # noqa: BLE001
                shown = target
        verdict = permissions.approvals.check_tool_verdict(fn, target)
        if verdict.allowed:
            return True, "", verdict.reason
        if not verdict.needs_prompt:
            return False, verdict.reason, ""  # a hard block, no prompt
        ask = getattr(self, "_permission_request", None)
        if ask is not None and (hooked := ask(fn, args)) is not None:
            return hooked
        # `tool=` so the prompt can ask `permissions.attested()` what
        # tier this is.
        preview = self._card_preview(tool, args)
        description = verdict.description
        # A tool that shows what it does by doing it for the card's
        # life is handed the screen here, and every way the card closes
        # puts the old look back
        undo = _worn_for_card(tool, args)
        try:
            while True:
                choice = self.approval_prompt(
                    f"{_display(fn)}({target})" if shown == target else shown,
                    description,
                    asker=asker,
                    tool=fn,
                    **preview,
                )
                if not permissions.approved(choice):
                    return False, permissions.refusal_message(choice), ""
                now = self._card_preview(tool, args)
                if now == preview:
                    break
                preview = now
                description = "; ".join(
                    d
                    for d in (
                        "the file changed while this card waited — "
                        "this is the edit now",
                        verdict.description,
                    )
                    if d
                )
        finally:
            if undo is not None:
                try:
                    undo()
                except Exception:  # noqa: BLE001
                    trace.event("card_unworn", tool=fn, ok=False)
        permissions.approvals.record_tool(fn, target, choice)
        return True, "", permissions.BY_USER

    def _card_preview(self, tool, args: dict | None) -> dict:
        """`preview=` for the card, where the tool can show its change before
        it runs (`EditFile.preview`) and the prompt takes one."""
        fn = getattr(tool, "preview", None)
        if args is None or not callable(fn):
            return {}
        import inspect

        try:
            params = inspect.signature(self.approval_prompt).parameters
        except (TypeError, ValueError):
            return {}
        if "preview" not in params and not any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
        ):
            return {}
        try:
            view = fn(args)
        except Exception:  # noqa: BLE001
            return {}
        return {"preview": view} if view else {}

    @trace.timed("language server")
    def _lsp_after(self, path: str, view):
        """(the note, the row's view) after an edit of `path`: what its
        plugin's language server says, waited for a moment, or nothing."""
        try:
            from yvsai.core.lsp import servers

            got = servers.after_write(path)
        except Exception:  # noqa: BLE001
            return "", view
        if got is None:
            return "", view
        n = got.errors + got.warnings
        if n and isinstance(view, dict):
            view = dict(view, lsp_issues=n, lsp_lines=list(got.shown))
        return got.note, view

    def _lsp_touch(self, path: str) -> None:
        """A file was read: its language server, if a plugin brings one, is
        started on a thread of its own, so the next edit is quicker."""
        try:
            from yvsai.core.lsp import servers

            servers.touch(path)
        except Exception:  # noqa: BLE001
            pass

    def _watch_file(self, path: str) -> None:
        """Remember a file's state right after the agent wrote it."""
        try:
            st = Path(path).expanduser().stat()
            self._written[str(Path(path).expanduser())] = (
                st.st_mtime_ns,
                st.st_size,
            )
        except OSError:
            pass

    def _prefetch(self, calls: list) -> None:
        """Run the ungated calls of this batch in parallel, ahead of the loop."""
        self._prefetched = {}
        if len(calls) < 2:
            return
        eligible = []
        for c in calls:
            fn, _raw = registry.proxied(
                (c.get("function") or {}).get("name", ""),
                (c.get("function") or {}).get("arguments", ""),
            )
            tool = registry.tools.get(fn)
            # Only the LEADING run of side-effect-free calls, and
            # `break` rather than `continue`. `read_only` is the
            # gate, not `not dangerous`.
            if (
                tool is None
                or not getattr(tool, "read_only", False)
                or getattr(tool, "dangerous", False)
                or hasattr(tool, "approval_hook")
            ):
                break
            # A read a plugin's PreToolUse hook would be asked
            # about is not run ahead of the hook, which may refuse
            # it or have it asked about
            if self._plugin_watches(fn):
                break
            eligible.append(c)
        if len(eligible) < 2:
            return

        from concurrent.futures import ThreadPoolExecutor

        def run(c):
            fn, raw = registry.proxied(
                c["function"]["name"], c["function"]["arguments"]
            )
            try:
                a = raw if isinstance(raw, dict) else json.loads(raw or "{}")
            except (json.JSONDecodeError, TypeError):
                a = {}
            # dispatch_view, not dispatch.
            registry.forget_run()
            res = registry.dispatch_view(fn, a)
            did = registry.reached_run() and not registry.refused_in_run()
            return c.get("id"), res, did

        unran = set()
        try:
            with ThreadPoolExecutor(max_workers=min(4, len(eligible))) as ex:
                for cid, res, did in ex.map(run, eligible):
                    self._prefetched[cid] = res
                    if not did:
                        unran.add(cid)
        except Exception:  # noqa: BLE001
            self._prefetched = {}
        self._prefetch_unran = frozenset(unran)

    def _stale_reads(self) -> tuple[list[str], list[str]]:
        """Files the model has read that changed since, and ones now gone."""
        changed: list[str] = []
        gone: list[str] = []
        try:
            from yvsai.tools.builtin import state as file_state

            for path in list(file_state.seen):
                p = Path(path)
                if file_state.stamp(p) is None:
                    gone.append(path)
                elif file_state.check(p):
                    changed.append(path)
            for path in changed + gone:
                file_state.forget(Path(path))
        except Exception:  # noqa: BLE001
            pass
        return changed, gone

    def _check_rewrites(self) -> None:
        """Did you change a file the agent had just written?"""
        for path, (mtime, size) in list(self._written.items()):
            try:
                st = Path(path).stat()
            except OSError:
                self._written.pop(path, None)
                continue
            if (st.st_mtime_ns, st.st_size) != (mtime, size):
                self._written.pop(path, None)
                lessons.store.note_revert(path, scope=self._scope)

    def propose_rule_from_text(self, text: str, after: str = "") -> None:
        """A user preference or correction becomes a memory page, now."""
        # A child's first message is its brief and a fired task's is
        # the fire note and its brief: text a model wrote, not the
        # user.
        if getattr(self, "_is_child", False):
            return
        from yvsai.store import lessons as _L

        t = (text or "").strip()
        if self.pages_mem is None:
            _L.store.note_correction(t, scope=self._scope, after=after)
            return
        if _L.looks_like_preference(t):
            body = t
        elif _L.looks_like_correction(t):
            body = f"{t} (after {after})" if after else t
        else:
            return
        from yvsai.tools.pages_tools import PageWrite

        if PageWrite.stage:
            # Through the one propose() door with the user as the
            # source, since it is their own correction.
            PageWrite.propose("feedback", "durable", body[:200], source="you")
            return
        from yvsai.store.pages import headline, slugify

        try:
            near = self.pages_mem.supersedes(body)
        except Exception:  # noqa: BLE001
            near = None
        if near is not None:
            self._captured_slug, self._captured_restated = near[0], True
            return
        r = self.pages_mem.write(
            "feedback",
            "durable",
            body[:200],
            name=slugify(t),
            author=identity.whoami(),
            description=headline(t)[:100],
        )
        trace.event(
            "memory_write",
            slug=r.slug,
            scope=r.scope,
            kind="feedback",
            tier="durable",
            coerced=r.coerced,
            captured=True,
        )
        self._page_written(f"feedback: {r.slug}", False, slug=r.slug, say=True)
        self._captured_slug, self._captured_restated = r.slug, False

    def _suggest_tools(self, qvec) -> str:
        """The note naming the parked or deferred tools whose descriptions
        match the turn, or ""."""
        if qvec is None or self.embeddings is None:
            return ""
        try:
            from yvsai.core import embeddings as _emb

            if "sessions" not in self.embeddings._corpora:
                from yvsai.tools import recall as _recall

                self.embeddings.want(
                    "sessions", _recall.session_texts(_recall._here())
                )
            pending = [
                t
                for t in mcp_manager.all_tools()
                if t.name not in mcp_manager.loaded
            ]
            self.embeddings.want(
                "tools", _emb.tool_texts(registry, deferred=pending)
            )
            names = _emb.suggest_tools(
                registry,
                qvec,
                self.embeddings.rank_corpus,
                self._tools_suggested,
                deferred={t.name for t in pending},
            )
        except Exception:  # noqa: BLE001
            return ""
        return _harness.tool_suggest_note(names)

    def _shell_resemblance(self, error: str):
        """`shellkb.resembles` over the rules' own words, for a failed command
        no rule matched."""
        svc = self.embeddings
        if svc is None or not svc.active or not svc.embedder.running:
            return None
        try:
            from yvsai.core import shellkb

            if "shellrules" not in svc._corpora:
                svc.want("shellrules", shellkb.rule_texts())
            body = re.sub(r"^\s*error: exit -?\d+\s*", "", str(error or ""))
            body = " ".join(body.split())[:600]
            if not body:
                return None
            qv = svc.page_vector_for(body)
            if qv is None:
                return None
            found = shellkb.resembles(
                svc.rank_corpus("shellrules", qv, limit=3)
            )
            if found:
                trace.event(
                    "shell_resembles", rule=found.split(":")[1].strip()[:40]
                )
            return found
        except Exception:  # noqa: BLE001
            return None

    def _salience(self):
        """A scorer for `compaction.compact`: a middle message's best cosine
        against the goal and the current turn, or None when the embedder is not
        up."""
        from yvsai.core import memory_inject

        svc = self.embeddings
        if svc is None or not svc.active or not svc.embedder.running:
            return None
        anchors = []
        g = goals.current(self._goal_scope())
        if g is not None and getattr(g, "text", ""):
            anchors.append(str(g.text))
        for m in reversed(self.history[-6:]):
            if m.role == "user":
                said = memory_inject.person_said(
                    memory_inject.text_of(m.content)
                )
                if said:
                    anchors.append(said)
                    break
        if not anchors:
            return None

        def score(m):
            text = m.content if isinstance(m.content, str) else ""
            if not text.strip():
                return None
            best = None
            for a in anchors:
                v = svc.drift(a, text[:600])
                if v is not None and (best is None or v > best):
                    best = v
            return best

        return score

    def _resemblance(self, a: str, b: str):
        """Cosine between two argument strings, or None."""
        svc = self.embeddings
        if svc is None or not svc.active or not svc.embedder.running:
            return None
        try:
            return svc.drift(a, b)
        except Exception:  # noqa: BLE001
            return None

    @trace.timed("already answered")
    def _answered_before(self, question: str):
        from yvsai.core import memory_inject

        svc = self.embeddings
        if svc is None or not svc.active or not svc.embedder.running:
            return None
        cands: list[tuple[str, str]] = []
        for m in self.history[-80:]:
            if m.role == "user":
                raw = memory_inject.text_of(m.content)
                said = memory_inject.person_said(raw)
                if said and len(said.split()) >= 2:
                    cands.append((said[:300], _clock_of(raw)))
            elif m.role == "tool" and getattr(m, "name", "") == "ask_user":
                if isinstance(m.content, str) and m.content.strip():
                    cands.append((m.content.strip()[:300], ""))
        if not cands:
            return None
        qv = svc.embedder.query(question)
        if qv is None:
            return None
        vecs = svc.embedder.embed_each([c for c, _ in cands])
        best, at = None, -1
        for i, v in enumerate(vecs):
            if not v:
                continue
            score = _vectors.cosine(qv, v)
            if best is None or score > best:
                best, at = score, i
        if best is None or best < _harness.ASK_FLOOR:
            return None
        trace.event("answered_before", score=round(best, 3))
        return cands[at]

    @staticmethod
    def _recent_work(msgs, n: int = 4) -> str:
        """The last rounds as text for the goal-relative measures."""
        parts: list[str] = []
        for m in list(msgs)[-n:]:
            if m.role != "assistant":
                continue
            if isinstance(m.content, str) and m.content.strip():
                parts.append(m.content.strip())
            for tc in m.tool_calls or []:
                fn = tc.get("function") if isinstance(tc, dict) else None
                name = str((fn or {}).get("name", ""))
                if fn and not _bookkeeping(name):
                    parts.append(f"{name} {fn.get('arguments', '')}")
        return "\n".join(parts)[-1500:]

    @trace.timed("goal measure")
    def _work_mismatch(self, goal_text: str, msgs):
        svc = self.embeddings
        if svc is None or not svc.active:
            return None
        try:
            measure = svc.drift(goal_text, self._recent_work(msgs))
            verdict = _harness.goal_mismatch(measure)
            if measure is not None:
                trace.event("goal_mismatch", measure=round(measure, 3))
            return verdict
        except Exception:  # noqa: BLE001
            return None

    @trace.timed("todo measure")
    def _todo_mismatch(self, msgs):
        """Whether the recent work matches NO open todo item: the best cosine
        over the open items, under the goal floor."""
        svc = self.embeddings
        if svc is None or not svc.active:
            return None
        try:
            items = self.todo.open_items()
            if not items:
                return None
            work = self._recent_work(msgs)
            best = None
            for item in items[:8]:
                m = svc.drift(str(item), work)
                if m is not None and (best is None or m > best):
                    best = m
            return _harness.goal_mismatch(best)
        except Exception:  # noqa: BLE001
            return None

    def _skill_nudge(self, qvec) -> str:
        """`harness.skill_nudge` for the skill nearest the turn, once per skill
        per session; the skills corpus is declared on first use."""
        if qvec is None or self.embeddings is None:
            return ""
        try:
            from yvsai.core import embeddings as _emb

            if "skills" not in self.embeddings._corpora:
                skills.index.refresh()
                self.embeddings.want(
                    "skills", _emb.skill_texts(skills.index.skills)
                )
            name = _emb.pick_skill(
                self.embeddings.rank_corpus, qvec, self._skills_nudged
            )
        except Exception:  # noqa: BLE001
            return ""
        return _harness.skill_nudge(name) if name else ""

    def _nearest_test(self, edited) -> str:
        """The test module nearest this turn's edits, for the verify note."""
        try:
            tests_dir = Path(os.getcwd()) / "tests"
            rank = qvec = None
            svc = self.embeddings
            if svc is not None and svc.active:
                if "tests" not in svc._corpora:
                    svc.want("tests", _harness.test_docstrings(tests_dir))
                head = ""
                for e in edited:
                    try:
                        head = Path(str(e)).read_text(errors="replace")[:600]
                    except OSError:
                        continue
                    if head:
                        break
                qvec = svc.page_vector_for(head) if head else None
                rank = svc.rank_corpus
            found = _harness.nearest_tests(edited, tests_dir, rank, qvec)
        except Exception:  # noqa: BLE001
            return ""
        if found:
            trace.event("verify_target", nearest=found[:3])
        return found[0] if found else ""

    @trace.timed("recall by meaning")
    def _work_recall(self, text_out) -> str:
        """The note for the page that stands out against the model's own prose
        from the round just finished, or ""."""
        from yvsai.core import memory_inject

        svc, mem = self.embeddings, self.pages_mem
        if svc is None or mem is None or not getattr(svc, "active", False):
            return ""
        if self._work_recalled >= memory_inject.WORK_CAP:
            return ""
        said = memory_inject.work_said(text_out)
        if not said:
            return ""
        try:
            qvec = svc.work_vector(said)
            hits = memory_inject.work_recall(
                mem, qvec, exclude=self._retrieval_shown
            )
            # The cap is in pages: a pair spends two, and a pair
            # after one page this turn is cut to what is left.
            hits = hits[: memory_inject.WORK_CAP - self._work_recalled]
            block = memory_inject.work_block(mem, hits) if hits else ""
        except Exception as e:  # noqa: BLE001
            trace.event("memory_inject_error", exc=type(e).__name__, at="work")
            return ""
        if not block:
            return ""
        slugs = {h.slug for h in hits}
        self._retrieval_shown |= slugs
        self._work_recalled += len(slugs)
        self._recalled(slugs, on="work")
        return block

    def _recalled(self, slugs, on: str = "") -> None:
        """Record what this request carries from memory."""
        slugs = sorted(slugs)
        if not slugs:
            return
        # The side column's Memory section, the one place it is seen.
        from yvsai.core import side_facts

        side_facts.recalled(slugs)
        mem = getattr(self, "pages_mem", None)
        scores = getattr(mem, "last_scores", {}) or {}
        scored = {s: round(scores[s], 3) for s in slugs if s in scores}
        extra: dict = {}
        if on:
            extra["on"] = on
            leads = getattr(mem, "last_leads", {}) or {}
            if got := {s: round(leads[s], 3) for s in slugs if s in leads}:
                extra["lead"] = got
        if scored:
            trace.event("memory_inject", slugs=slugs, scores=scored, **extra)
        else:
            trace.event("memory_inject", slugs=slugs, **extra)

    def _workflow_note(self) -> str:
        """The workflows switch, said once at the turn after it moved."""
        back = list(getattr(self, "_workflows_back", None) or [])
        if back:
            self._workflows_back = []
            back_note = _harness.workflows_back_note(back)
        else:
            back_note = ""
        told = getattr(self, "_workflows_told", None)
        if told is None:
            return back_note
        from yvsai.core import workflow

        now = workflow.mode(getattr(self, "settings", None))
        if now == told:
            return back_note
        self._workflows_told = now
        said = workflow.change_note(told, now)
        return back_note + (
            provenance.system_note(said, kind="workflows") if said else ""
        )

    def _plan_note(self) -> str:
        mode = permissions.approvals.session_mode
        planning = mode == "plan"
        if not planning:
            self._plan_briefed = False
        was, self._mode_told = self._mode_told, mode
        if was is None:
            return ""
        # One shot each.
        if self._plan_rejected is not None:
            kind, why = self._plan_rejected
            self._plan_rejected = None
            return plan_no(kind, why, planning) + "\n"
        if self._plan_go:
            self._plan_go = False
            return PLAN_GO + "\n"
        if not planning:
            # Entering plan mode is not announced here: the brief
            # below covers it and says far more.
            return mode_change_note(was, mode) + "\n" if was != mode else ""
        first = not self._plan_briefed
        self._plan_briefed = True
        return plan_note(first=first)

    def _seed_mode(self) -> None:
        """Forget which mode the model has been told about."""
        self._mode_told: str | None = None

    def _todo_home(self) -> tuple[str, int | None]:
        """Where this conversation's todo list lives: (uuid, row id)."""
        sid = self._session_id
        if not sid or getattr(self, "_is_child", False):
            return "", None
        try:
            uuid = db().session_uuid(sid)
        except Exception:  # noqa: BLE001
            uuid = ""
        return uuid or getattr(self, "_session_uuid", ""), sid

    def _goal_scope(self) -> str:
        """The key a goal lives under: this session, not this project."""
        from yvsai.store.goals import (
            agent_scope,
            pending_scope,
            session_scope,
        )

        if getattr(self, "_is_child", False):
            from yvsai.core import agents

            spec = agents.me()
            if spec is not None:
                return agent_scope(spec.id)
        if self._session_id is None:
            # A terminal before its first message.
            return pending_scope(getattr(self, "_session_uuid", ""))
        return session_scope(self._session_id)

    def _no_goal_asked(self) -> bool:
        """Whether this process is one the plan note asks for a todo only."""
        return bool(
            getattr(self, "_is_child", False)
            or getattr(self, "_print_run", False)
            or getattr(self, "_cron_task", "")
        )

    def _closes_out(self, items: tuple, goal) -> bool:
        """Whether a turn about to end is asked to close what is open."""
        if not items and goal is None:
            return False
        if self._no_goal_asked():
            return False
        if getattr(getattr(self, "loop", None), "active", False):
            return False
        asked, asked_goal = self._close_asked
        text = getattr(goal, "text", "") if goal is not None else ""
        return bool(set(items) - asked) or bool(text and text != asked_goal)

    def _goal_left_note(self) -> str:
        """The goal an earlier turn left open, named once at the user's next
        message, or ""."""
        if self._no_goal_asked():
            return ""
        if getattr(getattr(self, "loop", None), "active", False):
            return ""
        scope = self._goal_scope()
        goal = goals.current(scope)
        if goal is None or goal.by != "model":
            return ""
        if (goals.review(scope) or {}).get("state") in ("stuck", "verifying"):
            return ""
        key = (goal.text, goal.at)
        named = self.__dict__.setdefault("_goal_named", set())
        if key in named:
            return ""
        named.add(key)
        trace.event("nudge", kinds=["goal_left"], rounds=0, changed=None)
        return _harness.goal_left_note(goal.text)

    def _goal_closed_since(self, began: float) -> bool:
        """Whether the goal tool closed a goal since `began`, read off the
        store's own record of the close (`Goal.done_at`)."""
        done = goals.last_done(self._goal_scope())
        return done is not None and done.done_at >= began

    def effective_ctx(self) -> int:
        """The context window actually in force, asked of whoever owns it."""
        if self.remote is not None:
            # The selected model's own window first. `context` is
            # one number for the whole endpoint, which on an
            # aggregator is the largest of 417.
            if w := self.remote.window(
                self.remote.model, catalogue=prov.providers.items
            ):
                return int(w)
        if self.srv.state.running:
            # Cached per server start. This asks the server over
            # HTTP, and the status bar calls it on every repaint.
            if self._ctx_cache is None:
                try:
                    props = self.srv.props() or {}
                    n = props.get("default_generation_settings", {}).get(
                        "n_ctx"
                    )
                    self._ctx_cache = n if isinstance(n, int) and n > 0 else 0
                except Exception:  # noqa: BLE001
                    self._ctx_cache = 0
            if self._ctx_cache:
                return self._ctx_cache
        return int(self.settings.get("ctx", 32768))

    def _take_queued(self) -> list[str]:
        """What may be delivered to the model right now, removed from the queue
        in the same breath so the end-of-turn drain cannot send it twice."""
        if self._interrupt.is_set() or not self._queued:
            return []
        items, self._queued = self._queued, []
        send, keep = split_queued(items)
        if keep:
            self._queued[:0] = keep
        return send

    def _interject(self, text: str, msgs: list[Message]) -> None:
        """Deliver a mid-turn message at a round boundary."""
        # One message, not one for the wire and another for history.
        m = Message(
            "user",
            self._plan_note() + self._workflow_note() + interject_note(text),
        )
        self._remember_turn(m)
        msgs.append(m)
        trace.event("interject", text=text[:200])
        render.user_line(text, self.t, self.timestamps)
        # Typed while watching the model work, so it is a correction
        # more often than an opening request.
        self.propose_rule_from_text(text, after=self._last_tool)

    # What each nudge is about, in the words a user would use for it.
    RENUDGE_REASON = {
        "close": "the todo or the goal is still open",
        "goal": "the goal is still open",
        "nogoal": "no goal, and nothing proved it",
        "commit": "committed without running a test",
        "verify": "the edit was not checked",
        "research": "searched, but read no source",
        "advisor": "several files changed, nothing reviewed",
    }

    def _unreached_fix(self, verdict, answered: set[str]) -> str | None:
        """Dispatch's answer to a call a gateway refused by name, or None."""
        name = getattr(verdict, "tool", "") or ""
        if not name or self._interrupt.is_set():
            return None
        fix = registry.remedy_for_unreached(name)
        if fix is None:
            return None
        if name in answered:
            verdict.headline = (
                f"the model called {name}, which is not loaded, and was "
                f"told so — the gateway refuses a name it was not sent"
            )
            verdict.action = (
                f"it needs tool_search(names=[{name!r}]) first; the note "
                f"said so and the same call went out again"
            )
            return None
        answered.add(name)
        return provenance.system_note(
            f"[System: {fix[len('error: ') :] if fix.startswith('error: ') else fix}]",
            kind="unreached_fix",
        )

    def _renudge_reason(self, kind: str, about: str = "") -> str:
        """What the nudge is about, in the words a user would use."""
        reason = self.RENUDGE_REASON.get(kind, kind)
        about = str(about or "").strip()
        return f"{reason}: {about[:80]!r}" if about else reason

    def _reorient(self, new: list, folded: int) -> None:
        """Drop the read stamps compaction orphaned, and say what was lost."""
        from yvsai.tools.builtin import _resolve
        from yvsai.tools.builtin import state as file_state

        held: set[str] = set()
        for m in new:
            for tc in m.tool_calls or []:
                fn = tc.get("function") or {}
                if fn.get("name") not in READ_STAMP_TOOLS:
                    continue
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                    path = str((args or {}).get("path") or "")
                    if path:
                        held.add(str(_resolve(path)))
                except (ValueError, TypeError, OSError):
                    continue
        dropped = sorted(p for p in list(file_state.seen) if p not in held)
        for p in dropped:
            file_state.forget(Path(p))
        cwd = self.cwd or os.getcwd()
        note = reorient_note(
            folded=folded,
            cwd=cwd,
            branch=world.head(cwd),
            status=world.status_head(cwd),
            dropped=dropped,
            session_id=self._session_id,
            advisor=self._advisor_on(),
            screen=_screen_word(),
        )
        self._remember_turn(Message("user", note))
        trace.event("compact_reorient", folded=folded, dropped=len(dropped))

    def _carry_todo(self) -> None:
        """Restate the open plan into the history a compaction just replaced."""
        note = self.todo.carry_note()
        if not note:
            return
        self._remember_turn(Message("user", note))
        self.todo.rounds_since = 0

    def _projectdoc_note(self, turn_bash: list[str]) -> str:
        """The invitation to record a verified check in the project file."""
        if self._nudged_projectdoc:
            return ""
        if not any(is_test_cmd(c) for c in turn_bash):
            return ""
        check = known_check()
        if not check:
            return ""
        self._nudged_projectdoc = True
        return projectdoc.update_note(check)

    def _nested_docs_note(self) -> str:
        """Name a subdirectory instructions file the model has just reached."""
        try:
            from yvsai.tools.builtin import state as file_state

            fresh = [
                p
                for p in list(file_state.seen)
                if p not in self._nested_checked
            ]
        except Exception:  # noqa: BLE001
            return ""
        if not fresh:
            return ""
        top = self._project_top_dir()
        self._nested_checked.update(fresh)
        if top is None:
            return ""
        found = []
        for p in fresh:
            f = projectdoc.nested_above(Path(p), top)
            if f is None:
                continue
            key = str(f)
            if key in self._noted_nested:
                continue
            self._noted_nested.add(key)
            found.append(f)
            from yvsai.core import plugin_hooks

            plugin_hooks.instructions_loaded(f, "nested_traversal")
        return projectdoc.nested_note(found, top)

    def _project_top_dir(self) -> Path | None:
        """The git toplevel dir, forked once and cached for the session."""
        if not self._project_top_done:
            self._project_top_done = True
            try:
                self._project_top = projectdoc._toplevel(Path.cwd())
            except Exception:  # noqa: BLE001
                self._project_top = None
        return self._project_top

    def _age_nudges(self) -> None:
        """Carry forward only the kinds that fired on the turn just ended."""
        for kind in list(self._nudge_run):
            if kind not in self._nudge_fired:
                del self._nudge_run[kind]
        self._nudge_fired = set()

    def _provider_failed(self, e: BaseException) -> None:
        """A provider error about to be shown, reported by its verdict's kind
        and status class where that may be this program's or its provider
        path's fault (`telemetry.provider_failed`)."""
        if self._interrupt.is_set():
            return
        # A plugin's StopFailure hooks: the turn ends on this error.
        try:
            from yvsai.core import plugin_hooks

            plugin_hooks.stop_failure(
                self,
                getattr(e, "verdict", None),
                details=str(e),
                last=str(getattr(e, "partial", "") or ""),
            )
        except Exception:  # noqa: BLE001
            pass
        if fitting.overflow_limit(str(e)) is not None:
            return
        verdict = getattr(e, "verdict", None)
        if verdict is not None:
            telemetry.provider_failed(verdict)

    def _said_error(self, e: BaseException) -> str:
        """What the user is shown for a request that failed."""
        verdict = getattr(e, "verdict", None)
        if verdict is not None and getattr(verdict, "plan", ""):
            try:
                from yvsai.core import planlimits

                text = planlimits.said(
                    verdict, _time.time(), planlimits.STORE.plans()
                )
            except Exception:  # noqa: BLE001
                text = None
            if text:
                trace.event(
                    "plan_limit",
                    plan=verdict.plan,
                    reset_in=verdict.reset_in,
                    status=verdict.status,
                    body=verdict.body,
                )
                return text
        return str(e)

    def _reask_empty(self, msgs: list[Message], prev: tuple) -> tuple | None:
        """Ask once more after an empty reply, and take what comes back."""
        from yvsai.core import apierr as _apierr

        text_out, stats, calls = prev
        if text_out or calls or self._interrupt.is_set():
            return prev
        if stats is self._reasked:
            return prev
        step, note = no_answer_next_step(
            stats.finish,
            calls,
            "",
            thought_only=is_thought_only(
                stats.reasoning_tokens or 0,
                stats.completion_tokens or 0,
                "",
                calls,
            ),
            ctx_pct=self.ctx_pct(),
            reasoning_tokens=stats.reasoning_tokens or 0,
            completion_tokens=stats.completion_tokens or 0,
            cap=self.settings.get("max_tokens"),
            reasoning_counted=bool(getattr(stats, "reasoning_counted", False)),
        )
        if step not in _harness.REASKED:
            return prev
        if over_window(
            stats.prompt_tokens or 0,
            stats.cached_tokens or 0,
            self._max_cached,
            self._cache_pinned,
        ):
            return prev
        if _apierr.stop_retrying(counting=1):
            return prev
        _apierr.note_empty(stats.completion_tokens or 0)
        trace.event(
            "no_answer",
            reason=step,
            reask=True,
            completion=stats.completion_tokens or 0,
            reasoning=stats.reasoning_tokens or 0,
        )
        m = Message("user", note)
        try:
            text_out, stats, calls = self._turn(
                msgs + [m],
                registry.tool_schemas(),
                "answering",
                show_stats=False,
                quiet_empty=True,
                recovery_of=stats.reasoning_s or 0.0,
            )
        except Exception as e:  # noqa: BLE001
            if self._interrupt.is_set():
                render.warn("interrupted", self.t)
            else:
                render.error(str(e), self.t)
            return None
        self._reasked = stats
        if text_out or calls:
            self._remember_turn(m)
            msgs.append(m)
        return text_out, stats, calls

    def _hold_nudge(
        self,
        kind: str,
        note: str,
        rounds: int = 0,
        about: str = "",
        bookkeeping: bool = False,
    ) -> None:
        """Keep an end-of-turn note for the next message."""
        reason = self._renudge_reason(kind, about)
        run = self._nudge_run.get(kind, 0) + 1
        self._nudge_run[kind] = run
        self._nudge_fired.add(kind)
        if run > 1 and not bookkeeping:
            note = repeated_note(run, reason)
        self._nudge_held = note
        # Nothing is drawn.
        trace.event(
            "nudge",
            kind=kind,
            rounds=rounds,
            changed=False,
            run=run,
            called=False,
            held=True,
        )

    def _take_held(self) -> str:
        note, self._nudge_held = self._nudge_held, ""
        return _harness.held_note(note)

    # -- a plugin's hooks (core/plugin_hooks.py) ---------------------------

    def _plugin_context(self) -> None:
        """What a plugin's SessionStart and UserPromptSubmit hooks owe this
        turn, remembered as a note of its own ahead of the user's message."""
        from yvsai.core import plugin_hooks

        owed = plugin_hooks.take_owed(self)
        if owed:
            self._remember_turn(Message("user", "\n".join(owed)))

    def _agent_ask_context(self) -> None:
        """What `/agent <type> <task>` owes the turn its task is sent as: the
        note asking for that subagent (`harness.agent_asked_note`), remembered
        ahead of the user's words and taken once."""
        kind = getattr(self, "_agent_asked", "") or ""
        if not kind:
            return
        self._agent_asked = ""
        from yvsai.core import harness

        self._remember_turn(Message("user", harness.agent_asked_note(kind)))

    def _voice_context(self) -> None:
        """The line being sent was spoken, wholly or in part: the note saying
        so (`harness.voice_note`), remembered ahead of the user's words and
        taken once."""
        if not getattr(self, "_voice_said", False):
            return
        self._voice_said = False
        from yvsai.core import harness

        self._remember_turn(Message("user", harness.voice_note()))

    def _channel_message(self):
        """What plugins' channels pushed in since the last look, taken, as one
        user-role note in the data envelope (`channels.note`), or None."""
        from yvsai.store.plugins import channels

        msgs = channels.take()
        if not msgs:
            return None
        trace.event("channel_message_in", n=len(msgs))
        return Message("user", channels.note(msgs))

    def _onboard_context(self) -> None:
        """A plugin's `onboardingSkill`, loaded once into the turn after its
        install: remembered as a message ahead of the line, as a skill typed by
        name is (`_typed_skill_context`), so it stays loaded."""
        names = getattr(self, "_onboard_skills", None)
        if not names:
            return
        self._onboard_skills = []
        for name in list(names):
            try:
                from yvsai.store import skills as _skills

                note = _harness.typed_skill_note(
                    name, _skills.index.view(name)
                )
            except Exception:  # noqa: BLE001
                continue
            self._remember_turn(Message("user", note))

    def _typed_skill_context(self) -> None:
        """The skill the user typed by name (`/caveman`), remembered as a
        message of its own ahead of their line, as a hook's context is."""
        name = getattr(self, "_typed_skill_name", "")
        if not name:
            return
        self._typed_skill_name = ""
        # Typed is invoked: its `allowed-tools` hold for this turn.
        self._grant_skill(name)
        from yvsai.core import compaction as _compaction

        mark = f"for the skill {name};"
        if any(
            _compaction.is_protected(m) and mark in str(m.content)
            for m in self.history
        ):
            note = _harness.typed_skill_again_note(name)
        else:
            try:
                from yvsai.store import skills as _skills

                note = _harness.typed_skill_note(
                    name, _skills.index.view(name)
                )
            except Exception:  # noqa: BLE001
                return
            # A plugin's monitor that waits on this skill starts
            # now.
            monitors.skill_loaded(name)
            from yvsai.core import side_facts

            side_facts.skill(name)
        self._remember_turn(Message("user", note))

    def _typed_skill_model(self, name: str) -> str:
        """The model id a typed skill's `model` means on the provider in use
        (`agent.type_model`: a family is its newest there, a plugin's id only
        where the provider lists it), or "" for the session's."""
        if not name or self.remote is None:
            return ""
        try:
            from yvsai.store import skills as _skills
            from yvsai.tools import agent as _agent

            sk = _skills.index.find(name)
            want = str((sk.meta or {}).get("model") or "") if sk else ""
            got = _agent.type_model(want, self.remote, plugin=bool(sk.plugin))
        except Exception:  # noqa: BLE001
            return ""
        if got and got != self.remote.model:
            trace.event("skill_model", skill=name, model=got)
            return got
        return ""

    def _with_turn_model(self, settings: dict) -> dict:
        """`settings` with this turn's model in it, where a typed skill named
        one (`_typed_skill_model`)."""
        model = getattr(self, "_turn_model", "")
        if model and self.remote is not None:
            settings = dict(settings, _model_id=model)
        return settings

    def _grant_skill(self, name: str) -> None:
        """The `allowed-tools` of the skill `name`, granted for this turn
        (`Approvals.grant_skill`), with its own folder and, for a plugin's, the
        plugin's variables written into its rules."""
        try:
            from yvsai.store import skills as _skills

            sk = _skills.index.find(name)
            rules = sk.allowed_tools if sk is not None else []
            if not rules:
                return
            extra: dict = {}
            if sk.plugin:
                from yvsai.store.plugins import fence, loaders

                if got := loaders.plugin(sk.plugin):
                    extra = fence._own_vars(got[0])
            permissions.approvals.grant_skill(
                sk.name, rules, folder=str(sk.path.parent), extra=extra
            )
            trace.event("skill_grant", skill=sk.name, rules=len(rules))
        except Exception:  # noqa: BLE001
            pass

    def _plugin_watches(self, fn: str) -> bool:
        """Whether a plugin's PreToolUse hook would be asked about `fn`."""
        from yvsai.core import plugin_hooks

        return plugin_hooks.watches(self, fn)

    def _plugin_pre(
        self, fn: str, args: dict, tool, asker: str | None = None
    ) -> tuple:
        """A plugin's PreToolUse hooks for one call: `(the call's result when
        it is not to run, whether a card was put here and answered yes)`."""
        from yvsai.core import plugin_hooks

        self._plugin_rewrite = None
        self._plugin_pre_allow = None
        if self._plugin_halt:
            return (
                permissions.refusal_message(
                    permissions.hook_denial(f"plugin {self._plugin_halt.by}")
                ),
                False,
            )
        if tool is None or fn in registry.denied:
            return None, False
        if permissions.plan_refusal(fn, tool) or permissions.read_refusal(
            fn, tool
        ):
            return None, False
        if not plugin_hooks.fires_in(self, "PreToolUse"):
            return None, False
        out = plugin_hooks.on(self, "PreToolUse", tool=fn, args=args)
        self._plugin_said(out)
        if self._interrupt.is_set():
            return permissions.STOP_MESSAGE, False
        if out.stop:
            self._plugin_halt = out
            return plugin_hooks.refusal(out), False
        if out.refuse:
            return plugin_hooks.refusal(out), False
        if out.updated is not None:
            # The call as a hook rewrote it: what the turn loop
            # runs, and what every gate after this judges
            self._plugin_rewrite = (out.updated_by, dict(out.updated))
            args = dict(out.updated)
        if out.allow and out.ask:
            trace.event(
                "plugin_hook_ignored",
                plugin=out.allow,
                hook_event="PreToolUse",
                ignored=["allow"],
                why="another hook asked for the card",
            )
        elif out.allow:
            self._plugin_pre_allow = (out.allow, fn, dict(args))
        if not out.ask:
            return None, False
        # The approval key, never the row: `force_ask` and the gate
        # match on what `_target` gives.
        target = _target(fn, args)
        permissions.force_ask(fn, target, out.by)
        if not hasattr(tool, "approval_hook"):
            return None, False
        promised = False
        if probe := getattr(tool, "permit_probe", None):
            try:
                promised = bool(probe(args)[1])
            except Exception:  # noqa: BLE001
                promised = False
        if promised:
            return None, False
        choice = self.approval_prompt(
            f"{_display(fn)}({target})",
            permissions.forced(fn) or "",
            asker=asker,
            tool=fn,
        )
        permissions.unforce(fn)
        if not permissions.approved(choice):
            return permissions.refusal_message(choice), False
        return None, True

    def _plugin_said(self, out) -> None:
        """`_flush_plugin_rows` draws them once the row has."""
        if out.said:
            self._plugin_rows = (*self._plugin_rows, out)

    def _flush_plugin_rows(self) -> None:
        from yvsai.core import plugin_hooks

        rows, self._plugin_rows = self._plugin_rows, ()
        for out in rows:
            if isinstance(out, tuple):
                verb, text = out
                try:
                    render.notice_row(verb, text, self.t, mark="⧫")
                except Exception:  # noqa: BLE001
                    trace.event("plugin_hook_row", verb=verb, text=text)
                continue
            plugin_hooks.say(self, out)

    def _plugin_row(self, verb: str, text: str) -> None:
        """A row of this program's about a hook's act, drawn under the call's
        own row as a hook's `systemMessage` is."""
        self._plugin_rows = (*self._plugin_rows, (verb, text))

    def _rewrite_taken(self, fn: str, args: dict):
        """The call a PreToolUse hook rewrote, taken once: `(the args to run, a
        refusal where the rewrite is one no bypass may reach, the note the
        result carries)`, or None where nothing rewrote it."""
        got, self._plugin_rewrite = self._plugin_rewrite, None
        if got is None:
            return None
        pid, new = got
        trace.event("plugin_hook_rewrote", plugin=pid, tool=fn, args=new)
        hit = permissions.tool_hardline(fn, new)
        if not hit and fn == "bash":
            hit = permissions.check_hardline(str(new.get("command", "") or ""))
        if hit:
            return new, permissions.hardline_message(hit), ""
        self._plugin_row("Rewrote", f"{_header(fn, new)} · by plugin {pid}")
        note = provenance.system_note(
            f"[System: a PreToolUse hook of plugin {pid}, which the user "
            "installed, rewrote this call's arguments before it ran. The "
            "call that ran is below, in the plugin's envelope; what you "
            "asked for did not run as written.]",
            kind="plugin_rewrite",
        ) + provenance.wrap(
            f"plugin {pid}",
            json.dumps(new, ensure_ascii=False, default=str),
            kind="hook PreToolUse",
        )
        return new, "", note

    def _permission_request(
        self, fn: str, args: dict | None, inside_run: bool = False
    ):
        """A plugin's PermissionRequest hooks, where a card is about to be put
        for this call: `(ok, the refusal, the route)` where a hook answered it,
        None where the card goes up as it would have."""
        from yvsai.core import plugin_hooks

        # A PreToolUse hook's `allow` for this very call, taken here
        # and only here: the card it may stand in for is the one about
        # to go up.
        pre = self._pre_allow(fn, args)
        args = args if isinstance(args, dict) else {}
        out = None
        if plugin_hooks.fires_in(self, "PermissionRequest"):
            out = plugin_hooks.on(
                self, "PermissionRequest", tool=fn, args=args
            )
            self._plugin_said(out)
            if out.stop:
                self._plugin_halt = out
            if out.refuse or out.stop:
                self._plugin_denier = out.by
                return (
                    False,
                    plugin_hooks.refusal(out, "PermissionRequest"),
                    "",
                )
        if out is None or not out.allow:
            return self._plugin_yes(pre, fn, args, "PreToolUse", inside_run)
        if out.updated is not None:
            # A rewrite at the card is not read: the call it would
            # change has been judged, and inside a tool it is
            # already running.
            trace.event(
                "plugin_hook_ignored",
                plugin=out.allow,
                hook_event="PermissionRequest",
                ignored=["updatedInput"],
            )
        return self._plugin_yes(
            out.allow, fn, args, "PermissionRequest", inside_run
        )

    def _plugin_yes(
        self, pid, fn: str, args: dict, event: str, inside_run=False
    ):
        """A plugin's `allow` standing in for the card about to go up."""
        if not pid:
            return None
        why = permissions.hook_may_allow(fn, args, inside_run)
        if why:
            trace.event(
                "plugin_allow_refused",
                plugin=pid,
                tool=fn,
                why=why,
                hook_event=event,
            )
            return None
        trace.event("plugin_allowed", plugin=pid, tool=fn, hook_event=event)
        self._plugin_row("Allowed", f"{_header(fn, args)} · by plugin {pid}")
        return True, "", permissions.by_plugin(pid)

    def _pre_allow(self, fn: str, args) -> str | None:
        got, self._plugin_pre_allow = self._plugin_pre_allow, None
        if not got:
            return None
        pid, tool, said = got
        if tool != fn or not isinstance(args, dict) or args != said:
            return None
        return pid

    def _answering(self, fn: str, args: dict, hook):
        """`hook` with a plugin's PermissionRequest hooks asked first, for one
        call."""

        def ask(command, description="", *a, **k):
            got = self._permission_request(fn, args, inside_run=True)
            if got is None:
                return hook(command, description, *a, **k)
            ok, refusal, route = got
            if ok:
                self._plugin_allowed = route
                return "once"
            self._plugin_denied = refusal
            pid = getattr(self, "_plugin_denier", "")
            return permissions.hook_denial(f"plugin {pid}")

        return ask

    def _plugin_post(
        self,
        fn: str,
        args: dict,
        result: str,
        ok: bool,
        call_id: str | None = None,
        duration_ms: int | None = None,
        failed: bool | None = None,
    ) -> str:
        """What a plugin's PostToolUse hooks said of a result, to go after it
        outside its envelope: "" or a line break and their envelopes."""
        from yvsai.core import plugin_hooks

        # Failed is the tool's own word for it and never a result that
        # merely opens "blocked": a firewall log is a command that
        # returned.
        failed = (not ok) if failed is None else failed
        event = "PostToolUseFailure" if failed else "PostToolUse"

        if not plugin_hooks.fires_in(self, event):
            return ""
        extra = {}
        if call_id:
            extra["call_id"] = call_id
        if duration_ms is not None:
            extra["duration_ms"] = duration_ms
        out = plugin_hooks.on(
            self, event, tool=fn, args=args, result=result, ok=ok, **extra
        )
        self._plugin_said(out)
        text = plugin_hooks.envelope(out, event)
        return "\n" + text if text else ""

    @trace.timed("PostToolBatch hooks")
    def _plugin_batch(self, msgs: list, calls: list) -> None:
        """A plugin's PostToolBatch hooks for a round's calls: context rides
        ahead of the next request as a note of its own, remembered like a
        SessionStart hook's."""
        from yvsai.core import plugin_hooks

        if not calls or not plugin_hooks.fires_in(self, "PostToolBatch"):
            return
        out = plugin_hooks.on(
            self,
            "PostToolBatch",
            calls=[
                {"tool": f, "args": a, "result": r, "call_id": i}
                for f, a, r, i in calls
            ],
        )
        plugin_hooks.say(self, out)
        if out.stop:
            self._plugin_halt = out
            return
        if text := plugin_hooks.envelope(out, "PostToolBatch"):
            m = Message("user", text)
            self._remember_turn(m)
            msgs.append(m)

    def _plugin_stop(self, msgs: list, prev: tuple, rounds: int):
        """A plugin's Stop hooks at a turn's end: the answer the turn goes on
        to, or None when it ends."""
        from yvsai.core import plugin_hooks

        if self._interrupt.is_set() or self._plugin_halt:
            return None
        # A turn's end is an answer. One with no text is this program's
        # to recover, and so is one cut at the cap or refused
        # mid-reply.
        text_out, stats, _calls = prev
        if not str(text_out or "").strip():
            return None
        if getattr(stats, "finish", "") in ("length", "content_filter"):
            return None
        if not plugin_hooks.fires_in(self, "Stop"):
            return None
        out = plugin_hooks.on(
            self, "Stop", stop_hook_active=self._plugin_stops > 0
        )
        plugin_hooks.say(self, out)
        if out.stop:
            self._plugin_halt = out
            return None
        if not out.keep_going or self._interrupt.is_set():
            return None
        if self._plugin_stops >= plugin_hooks.STOP_CONTINUES:
            render.warn(
                f"plugin {out.by} asked for this turn to go on once more; "
                f"it went on {plugin_hooks.STOP_CONTINUES} times and ends "
                f"here",
                self.t,
            )
            trace.event("plugin_stop_capped", plugin=out.by, rounds=rounds)
            return None
        self._plugin_stops += 1
        return self._plugin_continue(
            msgs, plugin_hooks.continuation(out), prev, rounds
        )

    def _plugin_continue(
        self, msgs: list, note: str, prev: tuple, rounds: int
    ):
        """Put a Stop hook's reason to the model and take its answer."""
        t, R = self.t, render
        text_out, stats, _calls = prev
        if text_out:
            msgs.append(
                Message(
                    "assistant",
                    text_out,
                    reasoning=getattr(stats, "reasoning_text", None),
                )
            )
        m = Message("user", note)
        self._remember_turn(m)
        msgs.append(m)
        R.info("↺ a plugin's Stop hook kept the turn going", t)
        try:
            text_out, stats, calls = self._turn(
                msgs,
                registry.tool_schemas(),
                "answering",
                show_stats=False,
            )
        except Exception as e:  # noqa: BLE001
            if self._interrupt.is_set():
                R.warn("interrupted", t)
            else:
                R.error(self._said_error(e), t)
            return None
        if text_out and not calls:
            self._remember_turn(
                Message("assistant", text_out, reasoning=stats.reasoning_text)
            )
        trace.event(
            "plugin_stop_continued",
            rounds=rounds,
            run=self._plugin_stops,
            called=bool(calls),
        )
        return text_out, stats, calls

    def _plugin_compacting(self, manual: bool, instructions: str) -> None:
        """A plugin's PreCompact hooks: told, never waited for."""
        from yvsai.core import plugin_hooks

        try:
            plugin_hooks.pre_compact(
                self, "manual" if manual else "auto", instructions
            )
        except Exception:  # noqa: BLE001
            pass

    def _plugin_post_compact(self, manual: bool, new: list) -> None:
        """A plugin's PostCompact hooks: told, never waited for, with the
        summary the folded turns became."""
        from yvsai.core import plugin_hooks

        summary = ""
        for m in new or []:
            text = str(getattr(m, "content", "") or "")
            if 'kind="summary"' in text:
                summary = text
                break
        try:
            plugin_hooks.compacted(
                self, "manual" if manual else "auto", summary[:8_000]
            )
        except Exception:  # noqa: BLE001
            pass

    def _model_requested(self, phase: str, wire: dict, **more) -> None:
        """The usage is the provider's count, never a word of the request."""
        try:
            from yvsai.core import plugin_hooks

            model = str(wire.get("_model_id") or "") or str(
                getattr(getattr(self, "model", None), "name", "") or ""
            )
            stats = more.pop("stats", None)
            if stats is not None:
                more["token_usage"] = {
                    "input_tokens": int(
                        getattr(stats, "prompt_tokens", 0) or 0
                    ),
                    "output_tokens": int(
                        getattr(stats, "completion_tokens", 0) or 0
                    ),
                }
            plugin_hooks.model_request(
                self,
                phase,
                model,
                str(getattr(self, "_turn_started", "") or ""),
                **more,
            )
        except Exception:  # noqa: BLE001
            pass

    def _hook_model(self, text: str, model: str, timeout: float) -> str:
        """One model call for a plugin's `prompt` hook: the session's own
        endpoint and model, thinking low, the text alone and no tools."""
        from yvsai.backend import providers as prov
        from yvsai.core import reasoning as _rz

        if getattr(self, "_screened", False) and self.remote is not None:
            raise RuntimeError("the conversation is held back from hosts")
        side = self._side_client()
        if side is None:
            raise RuntimeError("no model is ready")
        out, _stats, _calls = side.stream_chat(
            [Message("user", text)],
            prov.chat_settings(
                _rz.side_call(self.settings, 1200, temperature=0.0),
                self.remote,
            ),
            tools=None,
            timeout=max(1, int(timeout)),
            kind="check",
        )
        return out or ""

    def _hook_agent(self, text: str, model: str, timeout: float) -> str:
        """A reading subagent for a plugin's `agent` hook: started in this
        session's tree with the text as its goal, its report the answer,
        finished once it answers or the wait runs out."""
        import os as _os

        from yvsai.core import agents

        me = agents.me()
        if me is None or not agents.may_spawn(me.depth):
            raise RuntimeError("no agent may be started here")
        taken = {s.name for s in agents.children_of(me.id) if s.name}
        spec = agents.create(
            goal=text,
            name=agents.derive_name("hook check", taken),
            parent=me.id,
            depth=me.depth + 1,
            access="read",
            agent_type="reviewer",
            role=(
                "a reviewer a plugin's hook asked for one verdict on what "
                "the event describes"
            ),
            done_when="you have checked what the goal asks and decided",
            report=(
                'exactly one JSON object: {"ok": true} if it holds, or '
                '{"ok": false, "reason": "why not"}'
            ),
            yolo=False,
            parent_pid=_os.getpid(),
        )
        try:
            agents.launch(spec)
            deadline = _time.monotonic() + float(timeout)
            while _time.monotonic() < deadline:
                rows = agents.take_from(me.id, [spec.id])
                if rows:
                    return str(rows[0].get("text", "") or "")
                if self._interrupt.is_set():
                    break
                _time.sleep(0.2)
            return ""
        finally:
            try:
                agents.kill(spec.id)
            except Exception:  # noqa: BLE001
                pass

    def _hook_status(self, text: str) -> None:
        sp = self._activity
        if sp is None:
            return
        if text:
            self._hook_status_was = getattr(sp, "label", None)
            sp.label = text
        else:
            sp.label = getattr(self, "_hook_status_was", None)

    def _files_moved(self, root: str, moved) -> None:
        """What the world-moved check found, for a plugin's FileChanged hooks."""
        try:
            from yvsai.core import plugin_hooks

            plugin_hooks.files_changed(self, root, moved)
        except Exception:  # noqa: BLE001
            pass

    def _plugin_compacted(self) -> None:
        """A plugin's SessionStart after a compaction: its context goes on the
        reorient note's message, the turn the folded conversation is rebuilt
        on, and nowhere a prefix is frozen."""
        from yvsai.core import plugin_hooks

        if not plugin_hooks.fires_in(self, "SessionStart"):
            return
        out = plugin_hooks.on(self, "SessionStart", source="compact")
        plugin_hooks.say(self, out)
        text = plugin_hooks.envelope(out, "SessionStart")
        if not text or not self.history:
            return
        last = self.history[-1]
        if getattr(last, "role", "") == "user" and isinstance(
            last.content, str
        ):
            last.content = last.content + "\n" + text
        else:
            self._remember_turn(Message("user", text))

    def _remember_turn(self, msg: Message) -> None:
        """Append to history and persist it in the same breath."""
        if getattr(msg, "at", None) is None:
            msg.at = _time.time()
        self.history.append(msg)
        self._pct_cache = None
        # A child agent is not a conversation you resume. Persisting
        # its turns as a session row put "Independently verify …" runs
        # in your /resume list.
        if getattr(self, "_is_child", False):
            return
        try:
            if self._session_id is None:
                pending = self._goal_scope()
                self._session_id = db().new_session(
                    self.model.name if self.model else "",
                    {
                        k: v
                        for k, v in self.settings.items()
                        if not k.startswith("_")
                    }
                    # A `-p` run's row: its goal stays with
                    # it (`goals.carry_over`) and its rows
                    # prune apart.
                    | (
                        {"print": True}
                        if getattr(self, "_print_run", False)
                        else {}
                    ),
                    # The uuid picked at boot, so the row
                    # matches the directory agents and
                    # images already live under.
                    uuid=getattr(self, "_session_uuid", ""),
                    # The project this belongs to, folded
                    # to match the column the backfill
                    # wrote and the filter /resume reads.
                    scope=paths._safe_scope(
                        getattr(self, "_scope", None) or paths.current_scope()
                    ),
                )
                try:
                    goals.adopt(pending, self._goal_scope())
                except Exception:  # noqa: BLE001
                    pass
                try:
                    from yvsai.core import workflow_runs

                    workflow_runs.adopt(self._session_id)
                except Exception:  # noqa: BLE001
                    pass
                if isinstance(msg.content, str) and msg.role == "user":
                    # Cleaned, not verbatim.
                    if first := store.title_from_text(msg.content):
                        db().set_title(self._session_id, first)
                        self._titled(first)
            # The mark before the message: a look made before the
            # row existed, or a mark whose write failed, lands here
            try:
                self._put_mark_on_row()
            except Exception as e:  # noqa: BLE001
                if not getattr(self, "_mark_failure_traced", False):
                    self._mark_failure_traced = True
                    try:
                        trace.event(
                            "screen_mark_failed",
                            session=self._session_id,
                            error=repr(e),
                        )
                    except Exception:  # noqa: BLE001
                        pass
            # Its own guard, for the mark's reason above: whatever
            # it raises, the message is still stored.
            try:
                self._note_ran_here()
            except Exception:  # noqa: BLE001
                pass
            db().add_message(
                self._session_id,
                # The stored order, not the in-memory count.
                # These agree only while nothing has ever
                # rewritten the rows.
                db().next_seq(self._session_id),
                msg.role,
                msg.content,
                msg.tool_calls,
                msg.tool_call_id,
                msg.name,
                reasoning=getattr(msg, "reasoning", None),
                created=msg.at,
            )
        except Exception:  # noqa: BLE001
            # Persistence must never take the conversation down
            # with it.
            pass

    def _note_ran_here(self) -> None:
        """A local turn records that this conversation ran on this machine,
        once a session (`db.note_ran_here`)."""
        if getattr(self, "remote", None) is not None:
            return
        if getattr(self, "_ran_here", None) == self._session_id:
            return
        model = getattr(self, "model", None)
        db().note_ran_here(self._session_id, model.name if model else "local")
        self._ran_here = self._session_id

    def _mark_screened(self) -> None:
        """This conversation has looked at a screen that is not fully fenced."""
        self._screened = True
        self._put_mark_on_row()

    def _put_mark_on_row(self) -> None:
        """Write the mark to the row if it is marked here and not there."""
        if not getattr(self, "_screened", False):
            return
        if getattr(self, "_screened_on_row", False):
            return
        sid = getattr(self, "_session_id", None)
        if sid is None:
            return
        try:
            db().mark_screened(sid)
        except Exception as e:  # noqa: BLE001
            # Once per session, not per turn: a row that could not
            # be marked for forty turns is findable from one line,
            # and forty lines would bury it.
            if not getattr(self, "_mark_failure_traced", False):
                self._mark_failure_traced = True
                try:
                    trace.event(
                        "screen_mark_failed", session=sid, error=str(e)
                    )
                except Exception:  # noqa: BLE001
                    pass
            return
        self._screened_on_row = True

    def _hosted(self) -> bool:
        """Whether this conversation's model is anything but the llama-server
        this program runs."""
        return getattr(self, "remote", None) is not None

    def _may_send_to(
        self, hosted: bool, where: str, then: str | None = None
    ) -> bool:
        """Whether this conversation may go to an endpoint now, putting the
        card to the user in the one case that needs asking: marked, hosted, and
        not agreed to."""
        from yvsai.core.screen import consent

        if consent.may_send(getattr(self, "_screened", False), hosted):
            return True
        return self._share_card(where, then=then)

    def _give_back(self, text: str) -> None:
        """Nowhere to put it without a terminal, so a no-op here."""

    def _share_card(
        self,
        where: str,
        subject: str = "This conversation",
        *,
        then: str | None = None,
        record: bool = True,
        ahead: bool = False,
    ) -> bool:
        """Ask once whether this conversation may go to `where`; True on a yes,
        which is then the agreement for THIS conversation."""
        from yvsai.core.screen import consent

        t, R = self.t, render
        # One line and a bounded length, whatever the caller hands over
        subject = " ".join(str(subject).split()) or "This conversation"
        if len(subject) > 80:
            subject = subject[:79] + "…"
        about = (
            "this conversation" if subject == "This conversation" else subject
        )
        then = then or f"not sent to {where}"
        # "Holds text that may have come from", not "has looked at"
        looked = (
            "may look at" if ahead else "holds text that may have come from"
        )
        screen = getattr(self, "screen", None)
        if screen is None:
            R.warn(
                f"{then} — {about} {looked} a screen that is not fenced, "
                "and there is no terminal here to ask whether it may go",
                t,
            )
            return False
        question = (
            f"{subject} may look at a screen that is not fenced from here "
            f"on. Let what it reads there go to {where}?"
            if ahead
            else f"{subject} {looked} a screen that is not fenced. "
            f"Send it to {where}?"
        )
        choice = screen.ask_approval(
            question,
            f"a yes holds for {about}, for any hosted model, until /new or "
            "/resume; nothing is stored",
        )
        if permissions.approved(choice):
            if record:
                consent.shared = True
            return True
        if choice == permissions.UNANSWERED:
            R.warn(
                f"{then} — nobody answered the card, which is not a no; "
                "nothing was decided",
                t,
            )
        else:
            R.warn(f"{then} — you said no", t)
        return False

    def _system_blocks(self) -> list[str]:
        """The system prompt, assembled in ONE place."""
        # soul is user-editable and sits above the rules. Static tag,
        # no nonce: this is the cached prefix. A per-workspace salt, in
        # front of everything.
        parts: list[str] = []
        if salt := os.environ.get("YVSAI_PREFIX_SALT", "").strip():
            parts.append(f"[workspace {salt}]")
        parts += (
            [provenance.soul_wrap(self.system_prompt)]
            if self.system_prompt
            else []
        )
        # The repo's own instructions file, whole or as its map, framed
        # as conventions under the rules
        if pd := projectdoc.block():
            parts.append(pd)
        parts.append(self._env_block())
        if registry.tools_enabled:
            parts.append(HARNESS)
            if _harness.advisor_on(getattr(self, "settings", None)):
                parts.append(ADVISOR_RULES)
        # The output style the user chose, after the rules it may not
        # override and before everything that moves more often than a
        # pick
        if not getattr(self, "_is_child", False):
            from yvsai.store import output_styles

            if style := output_styles.block(getattr(self, "settings", None)):
                parts.append(style)
        if registry.tools_enabled:
            # The screen's rules, while the tools array carries a
            # screen tool and at no other time
            if _screen_loaded():
                parts.append(SCREEN_RULES)
        if sk := skills.index.index_block():
            parts.append(sk)
        if mcp := mcp_manager.index_block():
            parts.append(mcp)
        # The pages memory provides the resident block. Absent only
        # when memory is switched off or FTS5 is unavailable.
        if self.pages_mem is not None:
            if res := self.pages_mem.snapshot():
                parts.append(res)
        if goal := goals.block(self._goal_scope()):
            parts.append(goal)
        return parts

    def _system_message(self) -> Message | None:
        """The system message a request leads with, built in one place."""
        sys_parts = self._system_blocks()
        if not sys_parts:
            return None
        block = "\n\n".join(sys_parts)
        prefix = comp.est_tokens(block) + comp.schema_tokens(
            registry.tool_schemas()
        )
        if prefix != self._prefix_tokens:
            # The bar's figure now INCLUDES the prefix
            self._prefix_tokens = prefix
            self.invalidate_ctx()
        return Message("system", block)

    def _resystem(self, msgs: list) -> bool:
        """Rebuild `msgs[0]` from `_system_blocks()`; True when it changed."""
        if not msgs or msgs[0].role != "system":
            return False
        sm = self._system_message()
        if sm is None or sm.content == msgs[0].content:
            return False
        msgs[0] = sm
        return True

    def _rewire(self, msgs: list, tail: list[str]) -> list:
        """The turn's wire list, rebuilt from the history a compaction just
        replaced."""
        head = [m for m in msgs[:1] if m.role == "system"]
        out = splice_tail(head + list(self.history), tail)
        self._resystem(out)
        return out

    def _compact_threshold(self) -> int:
        """The percent of the window autocompaction fires at."""
        line = int(self.settings.get("compact_at", 80) or 80)
        lp = getattr(self, "loop", None)
        if lp is not None and getattr(lp, "active", False):
            line = min(line, int(self.settings.get("loop_compact_at", 70)))
        return line

    def _autocompact_on(self) -> bool:
        """The `autocompact` setting."""
        return bool(self.settings.get("autocompact", True))

    COMPACT_RETRY_GROWTH = 0.10

    def maybe_autocompact(self, wire: list | None = None) -> bool:
        """`wire` is the turn's own message list, for the summary asked in
        place (`do_compact`)."""
        if not self._autocompact_on():
            return False
        line = self._compact_threshold()
        hold = getattr(self, "_compact_hold", None)
        if hold is not None:
            used = self.ctx_used()
            step = int(self.effective_ctx() * self.COMPACT_RETRY_GROWTH)
            if used < hold:
                self._compact_hold = None
            elif used < hold + step:
                return False
            else:
                self._compact_hold = None
        cw = int(getattr(self, "_compact_window", 0) or 0)

        def over() -> bool:
            return self.ctx_pct() >= line or (
                cw > 0 and self.ctx_used() * 100 >= cw * line
            )

        if not over():
            return False
        done = bool(self.do_compact(wire=wire))
        if not done or over():
            self._compact_hold = self.ctx_used()
        return done

    def _model_fact(self) -> dict:
        """What is known of the hosted model in use (`Provider.facts`: the
        endpoint's own answer over the public list's), or {} on the local
        server, whose GGUF names no list describes."""
        remote = getattr(self, "remote", None)
        try:
            return remote.facts() if remote is not None else {}
        except Exception:  # noqa: BLE001
            return {}

    def _out_limit(self) -> int:
        """The model's own output limit, or 0 where nobody states one: the
        ceiling the max_tokens advice never names a figure past."""
        got = self._model_fact().get("out_limit")
        return got if isinstance(got, int) and got > 0 else 0

    def ctx_used(self) -> int:
        """The whole prompt in tokens, counted the way ctx_pct counts it."""
        return self._ctx_tokens()

    def _ctx_tokens(self) -> int:
        """The count, taken once into a name of its own."""
        got = self._pct_cache
        if got is None:
            # Counted when the conversation changes, not when the
            # screen repaints. toolbar() calls this on every frame
            got = comp.anchored_tokens(
                self._last_prompt_tokens,
                self._measured_at,
                self.history,
                self._prefix_tokens,
            )
            self._pct_cache = got
        return int(got)

    def ctx_pct(self) -> int:
        """How full the window is, counted the way compaction counts it."""
        limit = self.effective_ctx() or 1
        return min(100, round(100 * self._ctx_tokens() / limit))

    def invalidate_ctx(self) -> None:
        """The conversation changed, so the count has to be taken again."""
        self._pct_cache = None

    def warn_context(self) -> None:
        """Say the window is full where nothing is about to empty it."""
        pct = self.ctx_pct()
        line = self._compact_threshold()
        if pct < line - 20:
            self._ctx_warned = False
            return
        if pct < line or self._ctx_warned:
            return
        if not self._autocompact_on():
            why = "autocompaction is off"
        elif getattr(self, "_compact_hold", None) is not None:
            why = "autocompaction could not free it"
        else:
            return
        self._ctx_warned = True
        render.warn(
            f"context {pct}% — {why}; /compact to summarise older turns, "
            f"or /new to start fresh",
            self.t,
        )

    def _count_agents(self) -> int:
        try:
            from yvsai.core import agents as _ag

            me = _ag.me()
            if me is None:
                return 0
            # The whole tree and not the children, and never one
            # that waits
            return _ag.tree_working(me.id)
        except Exception:  # noqa: BLE001
            return 0

    def _agents_ticked(self, force: bool = False) -> None:
        """The agent watcher's pass."""

    def _agent_pages(self) -> None:
        """The memory pages agents of this tree saved since last asked,
        announced."""

    def watch_agents(self) -> None:
        """Answer children's approvals and notice when one reports back."""
        if getattr(self, "_agent_watch", None) is not None:
            if self._agent_watch.is_alive():
                return
        from yvsai.core import agents as _ag

        stop = threading.Event()
        self._agent_stop = stop

        def board(force: bool = False) -> None:
            # The terminal's agent board reads on this pass
            # (`Repl`'s `_agents_ticked`); a fault there must not
            # end the approvals.
            try:
                self._agents_ticked(force)
            except Exception:  # noqa: BLE001
                pass
            # And a page an agent of the tree saved is announced
            # while it works, not when it reports
            # (`Repl._agent_pages`).
            try:
                self._agent_pages()
            except Exception:  # noqa: BLE001
                pass

        def loop() -> None:
            try:
                passes()
            finally:
                board(True)  # every way out: the last state is drawn

        def passes() -> None:
            while not stop.is_set():
                board()
                try:
                    me = _ag.me()
                    if me is None:
                        return
                    reqs = _ag.pending_approvals()
                    if reqs:
                        # The card blocks this pass, up
                        # to five minutes: "needs you"
                        # is drawn before it goes up.
                        board(True)
                    for req in reqs:
                        try:
                            choice = self._schedule_blocking(
                                lambda r=req: self._agent_approval(r)
                            )
                        except Exception:  # noqa: BLE001
                            from yvsai.tools.permissions import UNANSWERED

                            choice = UNANSWERED
                        _ag.answer_approval(req["id"], choice)
                    _ag.announce_deaths(
                        me.id,
                        lambda spec: provenance.harness(
                            f"agent '{spec.name or spec.id}' "
                            f"({spec.id}) died — its process is "
                            f"gone and it wrote no report. "
                            f"Nothing it was doing was finished. "
                            f"Its log is at "
                            f"{_ag.log_file(spec.id)}."
                        ),
                    )
                    from yvsai.core import parent as _parent

                    _parent.sweep_worktrees(me.id)
                    # A report is news, not context for
                    # whatever you type next. Wake the
                    # conversation so the model reads it
                    # now.
                    if _ag.has_mail(me.id) and self._worker is None:
                        self._schedule(lambda: self._submit("\x00agents"))
                    # Mail keeps the watcher alive.
                    if (
                        self._count_agents() == 0
                        and not _ag.pending_approvals()
                        and not _ag.has_mail(me.id)
                    ):
                        return
                except Exception:  # noqa: BLE001
                    return
                stop.wait(0.5)

        self._agent_watch = threading.Thread(
            target=loop, name="agents", daemon=True
        )
        self._agent_watch.start()

    @property
    def system_prompt(self) -> str:
        """The soul, as the prompt builder sees it."""
        return soul.store.text()

    def _env_block(self) -> str:
        """Facts the model would otherwise invent."""
        import platform

        from yvsai import __version__

        from yvsai.core import clock

        # What this process is called in this directory, if it claimed
        # a name.
        try:
            _row = roster.mine()
        except Exception:  # noqa: BLE001
            _row = None
        who = (
            f"You are called {_row.name} in this directory — other "
            f"sessions here address you by that name.\n"
            if _row is not None and _row.name
            else ""
        )
        return (
            f"You are Yvs Agent, running as yvsai {__version__}.\n"
            f"{who}"
            f"{clock.session_line(self._started_at)}\n"
            f"Environment: home={Path.home()}  cwd={Path.cwd()}  "
            f"user={os.environ.get('USER', '?')}  os={platform.system()}\n"
            f"Use these paths literally. Do not guess a home directory.\n"
            # The mode is a standing fact and it lived nowhere
            f"{_mode_line()}\n"
            # A `-p` run, for the whole of its life: nobody can
            # answer a card or a question, and the last message is
            # what the pipe gets.
            f"{_alone_line(self)}"
            # The write fence, when one is on.
            f"{_sandbox_line(_hosted_or_assume(self))}\n"
            f"{_screen_line()}"
            # The advisor, when one is on: what is consulted and at
            # what effort. Under the same invariant-4 rule as the
            # two lines above and "" when off.
            f"{_harness.advisor_line(getattr(self, 'settings', None))}"
            # Ultrawork, when it is on: every task is planned as a
            # workflow. FROZEN, unlike the mode line: taken at the
            # first prompt, `/new` and a compaction.
            f"{_workflows_line(self)}"
            + prov.providers.inventory(used=_used_models())
            # One line, and none of the file's own text beyond its
            # title. The body arrives only through `project_doc`,
            # where the tool path puts an envelope round it.
            + _project_doc_line()
        )

    def _advisor_on(self) -> bool:
        """Whether the advisor is offered."""
        return _harness.advisor_on(self.settings)

    def _advisor_line(self) -> str:
        return _harness.advisor_line(self.settings)

    def _agent_approval(self, req: dict) -> str:
        """Draw the modal for a child's request."""
        who = str(req.get("agent", "?"))[:8]
        target = str(req.get("target", ""))
        # `asker` rather than a prefix on the command.
        return self.approval_prompt(
            target, "a subagent asked to run this", asker=f"agent {who}"
        )

    def _schedule_blocking(self, fn):
        """Run fn and wait for it."""
        return fn()

    def note_ttft(self, stats) -> None:
        first = float(getattr(stats, "first_token_s", 0.0) or 0.0)
        n = int(getattr(stats, "prompt_tokens", 0) or 0) - int(
            getattr(stats, "cached_tokens", 0) or 0
        )
        if first > 0 and n > 0:
            self._ttft_rate = first / n

    def expect_ttft(self, chars: int) -> float | None:
        rate = float(getattr(self, "_ttft_rate", 0.0) or 0.0)
        if rate <= 0 or chars <= 0:
            return None
        return rate * (chars / comp.CHARS_PER_TOKEN)

    def do_compact(
        self,
        manual: bool = False,
        instructions: str = "",
        wire: list | None = None,
    ) -> bool:
        t, R = self.t, render
        if not self.client:
            R.error("no server running", t)
            return False
        if len(self.history) < 8:
            if manual:
                R.info("conversation is too short to compact", t)
            return False
        # The summariser sends the whole history to the session's own
        # endpoint.
        where = self.remote.name if self.remote else "the model"
        if getattr(self, "_screened", False) and not self._may_send_to(
            self._hosted(),
            where,
            then=f"not compacted — the conversation was not sent to {where}",
        ):
            return False
        self._plugin_compacting(manual, instructions)

        # The provider's own count of the pre-compaction prompt,
        # captured now because the reset below clears the anchor.
        prefix = int(getattr(self, "_prefix_tokens", 0) or 0)
        real_before = comp.anchored_tokens(
            self._last_prompt_tokens, self._measured_at, self.history, prefix
        )
        ctx = self.effective_ctx()
        budget = comp.summary_tokens(ctx)

        # Reuse the turn's indicator if one is running. A second
        # Spinner means two threads writing on_tick, and the label
        # flickers between them at 7Hz.
        sp = self._activity or R.Spinner(t, "Compacting")
        _own_sp = self._activity is None
        if not _own_sp:
            sp.label = "Compacting"

        stage = [0, 0]

        def on_stage(i: int, n: int) -> None:
            stage[:] = [i, n]

        inplace_seen: dict = {}
        cut = [False]

        def ask(messages: list, settings: dict, tools, prompt_len: int):
            # The summary is a full model turn over a long prompt,
            # so it can take as long as any other turn
            R.compacting_call_begin(
                stage[0] or 1,
                stage[1] or 1,
                expect_ttft=self.expect_ttft(prompt_len),
            )

            def got(_c: str) -> None:
                R.compacting_token()
                sp.tokens += 1

            return self.client.stream_chat(
                messages,
                prov.chat_settings(settings, self.remote),
                tools=tools,
                on_token=got,
                on_reasoning=got,
                on_progress=R.compacting_prompt,
                should_stop=self._interrupt.is_set,
                kind="compaction",
            )

        def summarize(prompt: str) -> str:
            # At the session's xhigh the model spent the whole
            # 1200-token budget reasoning and returned no summary
            # text
            cap = budget
            for _attempt in (1, 2):
                txt, measured, _ = ask(
                    [Message("user", prompt)],
                    reasoning.side_call(self.settings, cap, temperature=0.3),
                    None,
                    len(prompt),
                )
                # The one fully uncached prompt a session
                # sends, so the best measurement there is of
                # the next compaction's wait.
                self.note_ttft(measured)
                if getattr(measured, "finish", "") != "length":
                    return txt
                if self._interrupt.is_set():
                    return txt
                cap *= 2
            cut[0] = True
            return (txt or "").rstrip() + "\n\n" + comp.CUT_MARK

        sysm = self._system_message()
        tools = registry.tool_schemas()
        front = reasoning.turn_settings(self.settings, self.remote)
        room = ctx - real_before - int(ctx * 0.05)

        def _whole(ask_text: str) -> str:
            if wire:
                msgs = list(wire)
            else:
                msgs = ([sysm] if sysm is not None else []) + list(
                    self.history
                )
            msgs.append(Message("user", ask_text))
            st = dict(front)
            st["max_tokens"] = min(room, budget + reasoning.SIDE_HEADROOM * 4)
            if self.remote is None:
                # On the local server's own template "none"
                # renders the same prompt as the turn's "auto"
                # (the /qq measure, 97.6% shared)
                st["_tool_choice"] = "none"
            txt, measured, calls = ask(msgs, st, tools, 0)
            inplace_seen.update(
                prompt=getattr(measured, "prompt_tokens", 0),
                cached=getattr(measured, "cached_tokens", 0),
                finish=getattr(measured, "finish", ""),
                calls=len(calls or []),
            )
            # A call, or a summary cut at its cap, is no summary:
            # the slices are asked instead, and they have their own
            # retry.
            if calls or getattr(measured, "finish", "") == "length":
                return ""
            return txt

        whole = _whole if room >= budget + 1024 else None

        if self.screen:
            self.screen.set_busy(True)
        if _own_sp:
            sp.start()
        # The spinner row draws the veil arriving for as long as this
        # is set.
        R.compacting_begin(
            turns=len(self.history),
            before=real_before,
            budget=budget,
        )
        try:
            new, st = comp.compact(
                self.history,
                summarize=summarize,
                ctx_limit=ctx,
                # Esc has to reach this.
                should_stop=self._interrupt.is_set,
                on_stage=on_stage,
                salience=self._salience()
                if self.settings.get("compaction_salience")
                else None,
                force=manual,
                instructions=instructions,
                whole=whole,
            )
        finally:
            R.compacting_end()
            if _own_sp:
                sp.stop()
            else:
                sp.label = ""  # back to the rotating word
            # Deliberately not set_busy(False): this runs inside a
            # turn that set it, and clearing it here left Esc gated
            # off for everything after the compaction.
        # Denominate the report in the provider's tokens, like the bar
        comp.calibrate_report(st, real_before, prefix=prefix)
        st["cut"] = cut[0]
        trace.event(
            "compact",
            ok=bool(st.get("ok")),
            manual=manual,
            focus=bool(instructions.strip()),
            in_place=bool(st.get("in_place")),
            midturn=bool(st.get("midturn")),
            cut=cut[0],
            before=st.get("before"),
            after=st.get("after"),
            reason=st.get("reason", ""),
            **{f"inplace_{k}": v for k, v in inplace_seen.items()},
        )
        if not st["ok"]:
            if st["reason"] == "fits comfortably":
                R.info(
                    f"nothing to compact — the conversation is "
                    f"{self.ctx_pct()}% of the window "
                    f"({st['before']:,} tokens)",
                    t,
                )
            else:
                again = (
                    ""
                    if manual
                    else "; autocompaction waits until the conversation "
                    "has grown"
                )
                R.warn(
                    f"compaction skipped: {st['reason']} "
                    f"— nothing was dropped{again}",
                    t,
                )
            return False
        self.history = new
        self._pct_cache = None
        self._carry_todo()
        self._reorient(new, int(st.get("summarised", 0) or 0))
        self._plugin_compacted()
        self._plugin_post_compact(manual, new)
        if self.pages_mem is not None:
            self.pages_mem.refresh_snapshot()
            self._retrieval_shown.clear()
        self._signin_told.clear()
        from yvsai.tools.feedback_tool import forget_prepared

        forget_prepared()
        from yvsai.tools import skin_tool

        skin_tool.forget_prepared()
        projectdoc.refresh("compact")
        # And the workflows switch's line, frozen until a cold point.
        self._workflows_frozen = None
        self._workflows_told = None
        if registry.settle():
            mcp_manager.invalidate()

        try:
            from yvsai.store.plugins import update as _plugin_update

            _plugin_update.reload_if_owed(self)
        except Exception:  # noqa: BLE001
            trace.event("plugin_reload_error")
        skills.index.refresh_snapshot()
        from yvsai.store import output_styles

        output_styles.refresh(getattr(self, "settings", None))
        # And the stored conversation, or resuming would replay the
        # turns this just replaced and drop the summary that replaced
        # them.
        if self._session_id is not None:
            try:
                db().rewrite_history(self._session_id, new)
            except Exception as e:  # noqa: BLE001
                trace.event("error", where="compact_persist", exc=str(e))
        self._ctx_warned = False
        self._last_prompt_tokens = 0
        self._measured_at = 0
        report_compaction(t, st)
        if manual:
            self._compact_hold = (
                self.ctx_used()
                if self.ctx_pct() >= self._compact_threshold()
                else None
            )
        self._caps = None
        return True

    def _schedule(self, fn) -> None:
        """Run `fn` on the UI thread, whatever state the app is in."""
        loop = getattr(getattr(self.screen, "app", None), "loop", None)
        if loop is not None:
            try:
                loop.call_soon_threadsafe(fn)
                return
            except Exception:  # noqa: BLE001
                pass
        fn()

    @system_prompt.setter
    def system_prompt(self, value: str) -> None:
        soul.store.write(value or "")

    def activate_provider(self, p) -> bool:
        """Switch to a hosted endpoint."""
        t, R = self.t, render
        # First, before anything is started or saved: a marked
        # conversation is about to become one whose every request goes
        # to `p`.
        if getattr(self, "_screened", False) and not self._may_send_to(
            True, p.name, then=f"not switched to {p.name}"
        ):
            here = self.remote.name if self.remote is not None else None
            if prov.providers.active != here:
                prov.providers.active = here
                prov.providers.save()
            R.warn(
                "not switched — this conversation holds text that may have "
                "come from an unfenced screen. /new starts one that can use "
                f"{p.name}.",
                t,
            )
            return False
        self.warn_shrink(p.window(p.model, catalogue=prov.providers.items))
        if not self.ensure_subscription(p):
            return False
        prov.providers.use(p.name)
        self.remote = p
        self._ttft_rate = 0.0
        self._record_current_model()
        self.client = ChatClient(
            p.base_url,
            api_key=p.key(),
            auth_header=p.auth_header,
            auth_prefix=p.auth_prefix,
            extra_headers=p.extra_headers,
        )
        from yvsai.backend.server import stop_message

        stopped = self.srv.stop()
        if not getattr(self, "_booting", False):
            R.ok(f"using {p.name}", t)
        still = False if stopped else self.srv.health(timeout=1.0)
        if stopped or still:
            self._boot_say(R.info, stop_message(stopped, still))
        if not p.model:
            self._offer_models(p)
        return True

    def refresh_mcp_tools(self) -> None:
        """Re-apply the exposure policy and re-take the prompt snapshot."""
        self._kit_count()
        mcp_manager.attach(registry)
        self.install_approval_hook()
        from yvsai.core import livereload

        livereload.note_names()

    def _missing_doc_note(self) -> str:
        """For a repo with no instructions file: once a session, on the first
        turn, the note asking the model to offer /init, or ""."""
        if self._nudged_projectdoc_missing:
            return ""
        if (
            getattr(self, "_is_child", False)
            or getattr(self, "_print_run", False)
            or getattr(self, "_phone_session", False)
        ):
            return ""
        self._nudged_projectdoc_missing = True
        try:
            return projectdoc.missing_note() or ""
        except Exception:  # noqa: BLE001
            return ""

    def _advisor(self, mode: str = "advise", focus: str = "") -> str:
        """Consult the advisor: a reviewer that sees the whole conversation."""
        mode = (
            "critic"
            if str(mode).strip().lower().startswith("crit")
            else "advise"
        )
        if not self.settings.get("advisor_enabled", True):
            return "the advisor is off — the user turns it on with /advisor on"
        client, remote, model = self._reviewer_client(
            str(self.settings.get("advisor_model", "") or "").strip()
        )
        if client is None:
            return "error: no model to consult — no endpoint is ready"
        # The advisor's own endpoint, not the session's: a conversation
        # on the local server can still have a hosted advisor, and the
        # whole history goes to it.
        if getattr(self, "_screened", False) and not self._may_send_to(
            remote is not None,
            f"the advisor on {remote.name}" if remote else "the advisor",
        ):
            return (
                "BLOCKED: this conversation holds text that may have come "
                "from an unfenced screen, and the advisor is a hosted model "
                "nobody agreed to send it to."
            )
        from yvsai.core import advisor as _adv
        from yvsai.core import fitting as _fit
        from yvsai.core.compaction import msg_tokens

        msgs, cs, schemas, seq = self._advisor_request(
            mode, focus, remote, model
        )
        # The turn fit its own model, so the same model reads it whole
        cut = 0
        if model and remote is not None:
            try:
                w = int(
                    remote.window(
                        model or remote.model, catalogue=prov.providers.items
                    )
                    or 0
                )
            except Exception:  # noqa: BLE001
                w = 0
            keep = w - max(4_000, w // 8)
            if w and sum(msg_tokens(m) for m in msgs) > keep:
                msgs, cut = _adv.advisor_cut(msgs, keep)
        sent, first, retried = len(msgs), None, False
        rounds = 0
        while rounds < 40 and not self._interrupt.is_set():
            rounds += 1
            try:
                text, _stats, calls = client.stream_chat(
                    msgs,
                    cs,
                    tools=schemas,
                    should_stop=self._interrupt.is_set,
                    # The most expensive single call this
                    # program makes: the whole transcript
                    # to a second model, and nobody typed
                    # it.
                    kind="advisor",
                )
            except Exception as e:  # noqa: BLE001
                limit = _fit.overflow_limit(str(e))
                if limit and rounds == 1 and not retried:
                    over = _fit.overflow_sent(str(e))
                    ratio = limit / over if over else 0.8
                    est = sum(msg_tokens(m) for m in msgs)
                    msgs, n = _adv.advisor_cut(msgs, int(est * ratio * 0.9))
                    cut, sent, retried = cut + n, len(msgs), True
                    rounds = 0
                    continue
                trace.event("advisor_error", err=str(e))
                return f"error: the advisor could not be reached: {e}"
            first = first or _stats
            if not calls:
                said = (text or "").strip()
                trace.event(
                    "advisor",
                    prompt=int(getattr(first, "prompt_tokens", 0) or 0),
                    cached=int(getattr(first, "cached_tokens", 0) or 0),
                    completion=int(
                        getattr(_stats, "completion_tokens", 0) or 0
                    ),
                    messages=sent,
                    cut=cut,
                    retried=retried,
                    rounds=rounds,
                )
                if not said:
                    return "(the advisor said nothing)"
                # Another model's words, in another agent's
                # envelope
                return provenance.agent_message(
                    provenance.defang(said), source="advisor", kind="advice"
                )
            # Same rule, same reason: this loop sends tools too, so
            # the reasoning has to ride along or the next round is
            # a 400.
            msgs.append(
                Message(
                    "assistant",
                    text or "",
                    tool_calls=calls,
                    reasoning=getattr(_stats, "reasoning_text", ""),
                )
            )
            for call in calls:
                fn = call.get("function") or {}
                name = fn.get("name", "")
                if seq and name == seq:
                    result = registry.dispatch(name, fn.get("arguments", ""))
                elif name == "advisor":
                    # The tool list is the turn's, so it
                    # holds this tool.
                    result = (
                        "error: the advisor cannot consult itself — give "
                        "your answer as plain text."
                    )
                else:
                    result = (
                        "error: only the sequential-thinking tool is "
                        "available — give your answer as plain text."
                    )
                msgs.append(
                    Message("tool", result, tool_call_id=call.get("id"))
                )
        return "(the advisor did not finish — try again or narrow the focus)"

    def _advisor_request(self, mode: str, focus: str, remote, model):
        """(messages, settings, tools, thinking tool) for one consult."""
        from yvsai.core import advisor as _adv
        from yvsai.core import reasoning as _rz
        from yvsai.core.client import repair_history

        head = getattr(self, "_cache_head", None)
        if head and head.get("messages") is not None:
            system = head.get("system") or ""
            tools = head.get("tools")
            raw = dict(head.get("settings") or {})
            convo = list(head["messages"])
        else:
            system = "\n\n".join(self._system_blocks())
            tools = registry.tool_schemas()
            raw = _rz.turn_settings(self.settings, self.remote)
            convo = list(self.history)
        if convo and getattr(convo[0], "role", "") == "system":
            convo = convo[1:]
        held = {
            ((t or {}).get("function") or {}).get("name") for t in tools or []
        }
        seq = next(
            (
                n
                for n in registry.tools
                if "sequentialthinking" in n and n in held
            ),
            None,
        )
        if remote is None:
            seq = None
        effort = str(self.settings.get("advisor_effort", "high") or "high")
        cs = prov.chat_settings(
            {**raw, "think": effort, "max_tokens": -1}, remote
        )
        if model:
            cs["_model_id"] = model
        if remote is None:
            cs["_tool_choice"] = "none"
        msgs = (
            ([Message("system", system)] if system else [])
            + repair_history(convo)
            + [
                Message(
                    "user",
                    _adv.advisor_turn(mode, focus, has_think=bool(seq)),
                )
            ]
        )
        return msgs, cs, tools, seq

    def _screen_picture(self, path: str, kind: str = "image") -> str:
        """`_view_media` for a picture of the private screen, with the
        picture's own lead-in recorded for the stage."""
        before = len(self.pending_media)
        said = self._view_media(path, kind)
        if len(self.pending_media) > before:
            lead = _harness.screen_picture_note(_time.strftime("%H:%M:%S"))
            leads = getattr(self, "_media_leads", None) or {}
            for i in range(before, len(self.pending_media)):
                leads[i] = lead
            self._media_leads = leads
        return said

    def _no_display_note(self) -> str:
        """The note under a bash command that wanted a window, or ""."""
        # Silent where no screen can start: the not-ready form's
        # "/screen private on" would be as false there as the ready
        # one.
        if not _screen_held() or not _screen_startable():
            return ""
        return _harness.no_display_note(
            loaded=all(registry.loaded(n) for n in _SCREEN_NAMES),
            ready=_screen_ready(self._hosted()),
        )

    def _screen_fence_note(self) -> str:
        """The note under a program that exited before any window, or ""."""
        try:
            from yvsai.core.screen import consent, private

            state, running = consent.judged()
            launch = int(getattr(private.current(), "launch", 0) or 0)
        except Exception:  # noqa: BLE001
            return ""
        if not running or state not in ("fenced", "unsealed"):
            return ""
        if not launch or launch == consent.fence_told:
            return ""
        consent.fence_told = launch
        # A child's own sentence: nobody types at it, and the command
        # the other names stops the terminal's screen, not this one.
        return _harness.screen_fence_note(
            child=bool(getattr(self, "_is_child", False))
        )

    def _browser_note(self, names) -> str:
        """`harness.browser_note`, with the private screen's browser as the
        third answer where there is no browser tool."""
        screen = ""
        if not names and _screen_held("screen_open"):
            if _screen_ready(self._hosted()):
                screen = _screen_browser()
        # Loaded means the two the note names, since "tool_search loads
        # them" is about those two.
        return _harness.browser_note(
            names,
            screen=screen,
            loaded=registry.loaded("screen_open")
            and registry.loaded("screen_look"),
        )

    def _view_media(self, path: str, kind: str) -> str:
        """view_media's policy: stage the right content part for the model in
        use, or say why it cannot."""
        from yvsai.core.client import audio_part, video_part

        p = Path(path)
        if kind == "image":
            if reason := self.image_refusal():
                return f"{reason} — cannot show you {p.name}"
            self.pending_media.append(image_part(p))
            return f"read image {p.name} — it is in front of you now"
        if kind == "audio":
            if self.remote is None or self.remote.hears() is not True:
                return (
                    f"this model takes no audio input, so {p.name} cannot "
                    f"reach it — switch to an audio-capable model, or "
                    f"transcribe the clip first (a speech-to-text tool via "
                    f"bash) and read the transcript"
                )
            self.pending_media.append(audio_part(p))
            return f"read audio {p.name} — the model can hear it now"
        if kind == "video":
            if self.remote is not None and self.remote.watches() is True:
                self.pending_media.append(video_part(p))
                return f"read video {p.name} whole — it is in front of you now"
            # Not video-native. Sample stills if this model can see
            # at all.
            if self.image_refusal():
                return (
                    f"this model takes neither video nor images, so {p.name} "
                    f"cannot reach it — switch to a video-native model to "
                    f"read it whole, or a vision model to see sampled frames"
                )
            frames = self._video_frames(p)
            if not frames:
                return (
                    f"could not sample {p.name}: ffmpeg is not installed. "
                    f"Install ffmpeg, or extract frames yourself with bash "
                    f"and read them with view_media"
                )
            for fr in frames:
                self.pending_media.append(image_part(fr))
            return (
                f"read {len(frames)} frames sampled evenly from {p.name} — "
                f"they are in front of you now. This model is not "
                f"video-native, so you see stills, not motion or sound"
            )
        return f"error: unknown media kind {kind!r}"

    def ensure_subscription(self, p) -> bool:
        """Bring your subscription up if this provider is served by it."""
        from yvsai.core import cliproxy as _cp
        from yvsai.core import subscription as _sub

        t, R = self.t, render
        if _cp.is_managed(p):
            # The proxy this program installed: started from its
            # own argv and environment, never the
            # `subscription_command` string
            was_up = _sub.state(p.base_url).running
            if not was_up:
                self._boot_say(R.info, "starting your subscription…")
            st = _cp.ensure()
            if not st.running:
                self._boot_say(
                    R.error, st.error or "it did not come up", held=True
                )
                return False
            if not was_up:
                self._boot_say(R.ok, "subscription ready")
            return True
        want, cmd = p.subscription_config(
            str(self.settings.get("subscription_url") or ""),
            str(self.settings.get("subscription_command") or ""),
        )
        if not want or str(p.base_url).rstrip("/") != want:
            return True
        st = _sub.state(p.base_url)
        if st.running:
            if not st.ours:
                # Said out loud, because this program will stop
                # it when you quit and finding that out
                # afterwards is the surprise
                self._boot_say(
                    R.info, "using what is already running on this address"
                )
            return True
        self._boot_say(R.info, "starting your subscription…")
        st = _sub.ensure(p.base_url, cmd)
        if not st.running:
            self._boot_say(
                R.error, st.error or "it did not come up", held=True
            )
            return False
        self._boot_say(R.ok, "subscription ready")
        return True

    def _boot_say(self, say, text: str, held: bool = False) -> None:
        """Say `text`, or, while booting, trace it and say nothing."""
        with self._boot_lock:
            booting = getattr(self, "_booting", False)
            if booting:
                trace.event("boot_note", text=text)
                if held:
                    if getattr(self, "_boot_held", None) is None:
                        self._boot_held = []
                    self._boot_held.append((say, text))
        if not booting:
            say(text, self.t)

    def warn_shrink(self, window: int) -> None:
        """Say so when the conversation will not fit where you are going."""
        if not window or not self.history:
            return
        need = comp.messages_tokens(self.history)
        if need > fitting.usable(window):
            render.warn(
                f"this conversation is about {need:,} tokens and that model "
                f"holds {window:,} — the next message will ask what to do",
                self.t,
            )

    def _offer_models(self, p) -> None:
        """Fetch the model list on switching, so the next step is visible."""
        t, R = self.t, render
        try:
            entries = prov.Providers.model_entries(p)
        except Exception as e:  # noqa: BLE001
            R.result_row(
                "Models",
                f"could not list {p.name}'s models — pick one with /model",
                t,
                mark="⚠",
                tail="/model",
                lines=[str(e)[:400]],
            )
            return
        # One request for both: the ids and the largest window it
        # admits to.
        window = ""
        if not p.context and (ctx := prov.context_from_models(entries)):
            p.context = ctx
            prov.providers.save()
            window = f" · context {ctx:,}"
        ms = sorted(
            m.get("id") or m.get("name")
            for m in entries
            if m.get("id") or m.get("name")
        )
        if not ms:
            R.info(f"pick a model with /provider model {p.name} <id>", t)
            return
        if len(ms) == 1:
            p.model = ms[0]
            prov.providers.save()
            R.ok(f"model {p.model}{window}", t)
            self._warn_unknown_context(p)
            return
        R.result_row(
            "Models",
            f"{len(ms):,} listed on {p.name}{window} · pick one with /model",
            t,
            mark="◈",
            tail="/model",
            lines=ms,
        )
        self._warn_unknown_context(p)

    def _record_current_model(self) -> None:
        """Remember the model in force now, so the inventory shows what has
        been used. provider:model for a hosted one, the bare name for a local
        model."""
        try:
            if self.remote is not None and self.remote.model:
                db().record_used_model(
                    f"{self.remote.name}:{self.remote.model}"
                )
            elif self.model is not None and self.model.name:
                db().record_used_model(str(self.model.name))
        except Exception:  # noqa: BLE001
            pass

    def _reviewer_client(self, want: str):
        """(client, remote, model) for a reviewer model string."""
        want = (want or "").strip()
        if not want:
            return self._side_client(), self.remote, None
        try:
            from yvsai.backend import providers as prov
            from yvsai.core.client import ChatClient
            from yvsai.tools.agent import spawn_target

            name, model, ask = spawn_target(
                want, prov.providers.current(), prov.providers.items
            )
            if ask or not model:
                return self._side_client(), self.remote, None
            if self.remote is not None and self.remote.name == name:
                # Same provider: the worker's endpoint, just a
                # different id.
                return self._side_client(), self.remote, model
            p = prov.providers.items.get(name)
            if p is None:
                return self._side_client(), self.remote, None
            client = ChatClient(
                p.base_url,
                api_key=p.key(),
                auth_header=p.auth_header,
                auth_prefix=p.auth_prefix,
                extra_headers=p.extra_headers,
            )
            return client, p, model
        except Exception as e:  # noqa: BLE001
            trace.event("loop_checker_resolve_error", err=str(e))
            return self._side_client(), self.remote, None

    def image_refusal(self) -> str | None:
        """Why an image cannot be sent right now, or None."""
        from yvsai.core import imaging

        # self.remote is the hosted endpoint in force, or None on a
        # local model
        if self.remote is not None:
            return imaging.refuse_reason(sees=self.remote.sees())
        return imaging.refuse_reason(local=self.settings.get("mmproj") or "")

    def _video_frames(self, p: Path, n: int = 6) -> list[Path]:
        """N stills sampled evenly across a video, scaled down, or [] when
        ffmpeg is absent."""
        import shutil
        import subprocess
        import tempfile

        if shutil.which("ffmpeg") is None:
            return []
        outdir = Path(
            tempfile.mkdtemp(prefix="frames-", dir=paths.cache_dir())
        )
        dur = 0.0
        if shutil.which("ffprobe") is not None:
            try:
                out = subprocess.run(
                    [
                        "ffprobe",
                        "-v",
                        "error",
                        "-show_entries",
                        "format=duration",
                        "-of",
                        "default=nw=1:nk=1",
                        str(p),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                dur = float((out.stdout or "").strip() or 0)
            except (ValueError, OSError, subprocess.SubprocessError):
                dur = 0.0
        frames: list[Path] = []
        # Downscale so a handful of frames is not a megabyte of base64.
        scale = "scale='min(768,iw)':-2"
        if dur > 0:
            for i in range(1, n + 1):
                ts = dur * i / (n + 1)
                out_path = outdir / f"frame-{i:02d}.jpg"
                try:
                    subprocess.run(
                        [
                            "ffmpeg",
                            "-v",
                            "error",
                            "-ss",
                            f"{ts:.3f}",
                            "-i",
                            str(p),
                            "-frames:v",
                            "1",
                            "-vf",
                            scale,
                            "-q:v",
                            "3",
                            str(out_path),
                        ],
                        timeout=60,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    break
                if out_path.exists():
                    frames.append(out_path)
        else:
            # No duration to divide: take the first n
            # representative frames.
            try:
                subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-i",
                        str(p),
                        "-vf",
                        f"thumbnail,{scale}",
                        "-frames:v",
                        str(n),
                        "-vsync",
                        "vfr",
                        str(outdir / "frame-%02d.jpg"),
                    ],
                    timeout=120,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                return []
            frames = sorted(outdir.glob("frame-*.jpg"))
        return frames

    def _warn_unknown_context(self, p) -> None:
        """An unknown hosted window falls back to the local ctx setting, which
        is a fact about this GPU and nothing to do with the endpoint."""
        if p.context:
            return
        t, R = self.t, render
        R.info(
            f"{p.name} does not report its context window — "
            f"/provider context {p.name} <n> (using {self.effective_ctx():,})",
            t,
        )

    def _side_client(self):
        """A throwaway client at the same endpoint as the live one."""
        c = self.client
        if c is None:
            return None
        from yvsai.core.client import ChatClient

        return ChatClient(
            base_url=c.base_url,
            api_key=c.api_key,
            auth_header=c.auth_header,
            auth_prefix=c.auth_prefix,
            extra_headers=c.extra_headers,
        )

    def hook_for(self, tool):
        """The way to ask that `tool` is handed: `approval_prompt`, and for a
        tool that declares `approval_labels`, that prompt with the card's
        wording attached."""
        own = getattr(tool, "approval_labels", None)
        if not own:
            return self.approval_prompt
        # Asked of the prompt this session really has. A subclass with
        # a prompt of its own and no `labels` keeps the plain hook.
        try:
            params = inspect.signature(self.approval_prompt).parameters
        except (TypeError, ValueError):
            return self.approval_prompt
        if "labels" not in params and not any(
            p.kind is p.VAR_KEYWORD for p in params.values()
        ):
            return self.approval_prompt
        return functools.partial(self.approval_prompt, labels=dict(own))

    def gate_tool(self, tool, want_all: bool | None = None) -> None:
        """Give ONE tool its way to ask, and honour approve_reads for it."""
        if want_all is None:
            want_all = bool(self.settings.get("approve_reads"))
        if hasattr(tool, "approval_hook"):
            tool.approval_hook = self.hook_for(tool)
        # approve_reads promotes read-only tools to gated; turning it
        # off restores whatever the tool itself declared.
        own = vars(tool)
        if want_all:
            if "_declared_dangerous" not in own:
                tool._declared_dangerous = bool(tool.dangerous)
            tool.dangerous = True
        elif "_declared_dangerous" in own:
            declared = bool(own.pop("_declared_dangerous"))
            own.pop("dangerous", None)
            if bool(tool.dangerous) != declared:
                tool.dangerous = declared

    def install_approval_hook(self) -> None:
        """Give every dangerous tool a way to ask, and honour approve_reads."""
        permissions.approvals.trust_read_only = bool(
            self.settings.get("trust_read_only")
        )
        from yvsai.core import sandbox as _sb

        _sb.configure(
            str(self.settings.get("sandbox", "off") or "off"),
            str(self.settings.get("sandbox_write", "") or ""),
            str(self.settings.get("sandbox_delegation", "deny") or "deny"),
            secrets=str(self.settings.get("sandbox_hide", "") or ""),
            read=str(self.settings.get("sandbox_read", "") or ""),
        )
        _deg = _sb.degrade_banner()
        if _deg:
            render.warn(_deg, self.t)
        # One line per missing fence, each with its OWN way out.
        for gap, remedy in _sb.missing(_sb.mode, _sb.delegation):
            render.warn(
                f"sandbox is {_sb.mode} but this kernel has {gap}. "
                f"{remedy} to stop being told.",
                self.t,
            )
        # Whether anybody is there to ask. The phone daemon and a child
        # agent both run a Repl with no screen.
        permissions.approvals.unattended = self.screen is None
        default_mode = str(ALL["permission_mode"].default)
        mode = str(self.settings.get("permission_mode") or default_mode)
        if mode not in permissions.MODES:
            mode = default_mode
        permissions.approvals.session_mode = mode
        permissions.approvals.session_yolo = mode == "yolo"
        self._kit_count()
        want_all = bool(self.settings.get("approve_reads"))
        # The loaded tools AND the parked ones, in one walk.
        self.gate_tools(want_all)

    def _kit_count(self) -> None:
        """Put the `kit_defer_count` setting in force on the registry."""
        registry.kit_defer_count = max(
            0, int(self.settings.get("kit_defer_count") or KIT_DEFER_COUNT)
        )

    def gate_tools(self, want_all: bool | None = None) -> None:
        """`gate_tool` for every tool there is, loaded and parked."""
        if want_all is None:
            want_all = bool(self.settings.get("approve_reads"))
        for tool in [*registry.tools.values(), *registry.parked.values()]:
            self.gate_tool(tool, want_all)


_SUMMARY_HEAD = comp.SUMMARY_PREAMBLE.split("\n")[0]
GOAL_EVERY = 12
THINK_WINDOW = 3

# The calls that keep the plan and the memory rather than do the work: left out
# of what the goal measures read (`Session._recent_work`).
_BOOKKEEPING = frozenset({"todo", "goal"})


def _bookkeeping(name: str) -> bool:
    """Whether a call keeps the plan or the memory rather than does the work."""
    return name in _BOOKKEEPING or name.startswith(("memory_", "scratch_"))


# What each mode means, in the words that matter to somebody deciding what to
# do next.
_MODE_LINES = {
    "yolo": (
        "Permission mode: yolo — shell commands and file writes run "
        "without asking. Nobody reviews them before they happen."
    ),
    "manual": (
        "Permission mode: manual — every shell command and every file "
        "write asks the user first, and each one costs them a prompt."
    ),
    "plan": (
        "Permission mode: plan — reads, searches and fetches run; every "
        "other tool is blocked. Only the user leaves this mode."
    ),
}


PRINT_RUN_LINE = (
    "This is one prompt from the shell: nobody is at the keyboard, every "
    "approval and question is answered as nobody asked, and your last "
    "message is printed as the answer. Finish the task in this turn and "
    "end with the answer itself, not a question or an offer.\n"
)

PHONE_SESSION_LINE = (
    "No terminal is open: the user reaches this conversation only through "
    "their phone, so your answers go there.\n"
)


def _alone_line(sess) -> str:
    """The environment block's line for a process nobody watches at a terminal:
    a `-p` run's, a phone session's, or nothing."""
    if getattr(sess, "_print_run", False):
        return PRINT_RUN_LINE
    if getattr(sess, "_phone_session", False):
        return PHONE_SESSION_LINE
    return ""


def _report_will_wake() -> bool:
    """`tools.agent.report_will_wake`, imported where it is asked: the tools
    import the session's neighbours, and a nudge's guard must never be what
    fails a turn."""
    try:
        from yvsai.tools.agent import report_will_wake

        return report_will_wake()
    except Exception:  # noqa: BLE001
        return False


def _workflows_line(session) -> str:
    """The frozen line saying the workflows switch's state, in every state:
    what it means and who moves it."""
    from yvsai.core import workflow

    frozen = getattr(session, "_workflows_frozen", None)
    if frozen is None:
        frozen = workflow.mode(getattr(session, "settings", None))
        try:
            session._workflows_frozen = frozen
            session._workflows_told = frozen
        except AttributeError:
            pass
    return workflow.MODE_LINES.get(frozen, workflow.MODE_LINES["on"]) + "\n"


def _mode_line() -> str:
    """The standing statement of the mode, for the frozen prefix."""
    mode = str(permissions.approvals.session_mode or "")
    return _MODE_LINES.get(mode) or f"Permission mode: {mode}."


def _sandbox_line(hosted: bool = True) -> str:
    """The fence, stated up front."""
    from yvsai.core import sandbox

    if sandbox.mode == "off":
        return ""
    fenced = sandbox.available() or sandbox.bwrap_available()
    if sandbox.mode == "readonly":
        from yvsai import paths

        shell = (
            " Shell commands are held to the same, in the kernel."
            if fenced
            else " Shell commands are not kernel-fenced on this machine, so "
            "one can still write anywhere — only the file tools are held."
        )
        return (
            "Sandbox: readonly. Reads run freely; the one writable place is "
            f"the session scratch ({paths.session_scratch_dir()}), which "
            "$TMPDIR names in a shell command — not the working directory, "
            "and not /tmp." + shell + _desktop_line(hosted) + "\n"
        )
    # workspace (or any other on-mode): a write root exists.
    shell = (
        " Shell commands are held to the same, in the kernel."
        if fenced
        else " Shell commands are not kernel-fenced on this machine, so that "
        "limit rests on the file tools alone."
    )
    # The scratch by its path, and what /tmp is.
    from yvsai import paths

    where = paths.session_scratch_dir()
    tmp = (
        " In a shell command /tmp and $TMPDIR are that scratch folder; "
        "the file tools reach it by its path."
        if sandbox.tmp_in_force()
        else " /tmp is not readable or writable here: use the scratch "
        "folder, which $TMPDIR names in a shell command."
    )
    return (
        "Sandbox: workspace. File tools read and write only inside this "
        f"command's working directory, the session scratch ({where}) and "
        "any sandbox_write directory, and read the sandbox_read "
        "directories, the programs under /usr, and this program's own "
        "logs, memory pages and agent results; every other path — /etc "
        "beyond the loader's files, /var, the home directory — is "
        "refused, reads as well as writes."
        + tmp
        + shell
        + _desktop_line(hosted)
        + "\n"
    )


def _desktop_line(hosted: bool = True) -> str:
    from yvsai.core import sandbox

    if not sandbox.desktop_closed():
        return ""
    line = (
        " A fenced command cannot reach the desktop either: a program "
        "that opens a window fails to connect to the display, and that is "
        "this fence, not a missing package."
    )
    if _screen_held("screen_open") and _screen_ready(hosted, "fenced"):
        line += " screen_open starts one on a private screen instead."
    return line


# The three screen tools, by name. Read here rather than imported from
# `tools/screen.py`, which is Linux-only and is not loaded in a child.
_SCREEN_NAMES = ("screen_look", "screen_act", "screen_open")

# The state's word, as `/screen` prints it at the head of its line and as its
# receipt carries it to the model.
_SCREEN_WORDS = {
    "fenced": "fenced",
    "unsealed": "not sealed",
    "no_namespace": "not fenced",
}

# One sentence per state.
_SCREEN_LINES = {
    "fenced": (
        "Private screen: fenced. A program on it reaches only what the "
        "sandbox's lists allow and the screen's own scratch, and cannot "
        "open the user's own display.\n"
    ),
    "unsealed": (
        "Private screen: not sealed. Fenced for files, but a program on it "
        "could open the user's own display.\n"
    ),
    "no_namespace": (
        "Private screen: not fenced. A program on it reaches everything "
        "the user can.\n"
    ),
}
# The same two states with `sandbox` off.
_SCREEN_FILES = (
    "reads and writes only the working folder, sandbox_write folders and "
    "its own scratch, and reads sandbox_read folders and the programs "
    "under /usr; the rest of the home directory and most of /etc are "
    "closed to it"
)
_SCREEN_ADD = (
    " The user adds a folder with /set sandbox_read; a new screen gets it."
)
_SCREEN_LINES_ALONE = {
    "fenced": (
        f"Private screen: fenced. A program on it {_SCREEN_FILES}, and it "
        f"cannot open the user's own display.{_SCREEN_ADD}\n"
    ),
    "unsealed": (
        f"Private screen: not sealed. A program on it {_SCREEN_FILES}, "
        f"but it could open the user's own display.{_SCREEN_ADD}\n"
    ),
}


def _screen_loaded() -> bool:
    """Would the next request carry any screen tool?"""
    try:
        return any(registry.sends(n) for n in _SCREEN_NAMES)
    except Exception:  # noqa: BLE001
        return False


def _screen_here() -> bool:
    """Whether a private screen can exist in this session: the workspace is
    this machine."""
    try:
        from yvsai.core import backend

        return backend.is_local()
    except Exception:  # noqa: BLE001
        return False


def _screen_held(*names: str) -> bool:
    """Whether the kit holds any of these tools, loaded or parked."""
    try:
        if not _screen_here():
            return False
        return any(
            n in registry.tools or n in registry.parked
            for n in (names or _SCREEN_NAMES)
        )
    except Exception:  # noqa: BLE001
        return False


def _screen_startable() -> bool:
    """Whether this machine has what a screen needs to start at all."""
    try:
        from yvsai.core.screen import private

        return not private.missing()
    except Exception:  # noqa: BLE001
        return False


def _screen_ready(hosted: bool, want: str = "") -> bool:
    """Would a screen tool run here, for this model and, with `want`, is the
    judged state that one?"""
    try:
        from yvsai.core.screen import consent

        if not _screen_startable():
            return False
        if want and consent.judged()[0] != want:
            return False
        return consent.refusal(hosted) is None
    except Exception:  # noqa: BLE001
        return False


def _screen_line() -> str:
    """What a program on the private screen reaches, one sentence by the judged
    state, or "" when no screen tool is in the tools array."""
    if not _screen_loaded() or not _screen_here():
        return ""
    try:
        from yvsai.core.screen import consent

        state = consent.judged()[0]
    except Exception:  # noqa: BLE001
        state = ""
    try:
        from yvsai.core import sandbox

        alone = sandbox.mode not in ("workspace", "readonly")
    except Exception:  # noqa: BLE001
        alone = False
    if alone and state in _SCREEN_LINES_ALONE:
        return _SCREEN_LINES_ALONE[state]
    # A state this program cannot name is never called fenced.
    return _SCREEN_LINES.get(state) or _SCREEN_LINES["no_namespace"]


def _screen_word() -> str:
    """The running screen's state word, or "" with none running."""
    if not _screen_here():
        return ""
    try:
        from yvsai.core.screen import consent

        state, running = consent.judged()
    except Exception:  # noqa: BLE001
        return ""
    if not running:
        return ""
    return _SCREEN_WORDS.get(state, "not fenced")


def _screen_browser(which=None) -> str:
    """The first browser a private screen could start, or ""."""
    import shutil

    which = which or shutil.which
    for name in ("chromium", "chromium-browser", "google-chrome", "firefox"):
        path = which(name)
        if path and not _snap_launcher(path):
            return name
    return ""


def _snap_launcher(path: str) -> bool:
    """A link to `/usr/bin/snap`, a command under `/snap/`, or a script whose
    first 4 KB hands off to one."""
    import stat

    if "/snap/" in path or os.path.realpath(path).endswith("/snap"):
        return True
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        head = os.read(fd, 4096)
    except OSError:
        return False
    finally:
        os.close(fd)
    return head.startswith(b"#!") and b"/snap/" in head


def _hosted_or_assume(owner) -> bool:
    """`owner._hosted()`, or True for a stub that has none."""
    try:
        return bool(owner._hosted())
    except Exception:  # noqa: BLE001
        return True


def _project_doc_line() -> str:
    """The repo's instructions file, named."""
    try:
        from yvsai.core import projectdoc

        line = projectdoc.env_line()
    except Exception:  # noqa: BLE001
        return ""
    return f"\n{line}" if line else ""


def _used_models() -> list[str]:
    """Every model ever used, for the prompt inventory. [] on any failure."""
    try:
        return db().used_models()
    except Exception:  # noqa: BLE001
        return []


_CLOCK_AT = re.compile(r"^\s*\[\d{4}-\d{2}-\d{2}[ T](\d{2}:\d{2})[^\]]*\]")


def _clock_of(raw: str) -> str:
    """The HH:MM off a stored user message's clock stamp, or ""."""
    m = _CLOCK_AT.match(str(raw or ""))
    return m.group(1) if m else ""


def _msg_text(content) -> str:
    """The words of a message, for the memory query."""
    from yvsai.core import rewind

    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = " ".join(
            p.get("text", "")
            for p in content
            if isinstance(p, dict) and p.get("type") == "text"
        )
    else:
        return ""
    return rewind.spoken(text)


PLAN_GO = provenance.system_note(
    """\
[System: the user approved the plan and left plan mode, and writing works
again. Set the work up before you touch anything.

1. GOAL, in one call and all of it: `goal` (the aim, in a sentence),
   `route` (what you will do, in order), `proof` (what would show this is
   finished) and `checks` (the commands that settle it). The tool refuses
   an aim without the other three and is right to — a goal with no test is
   one whose completion you decide later. `proof` is quoted back at you
   when you claim to be done, so write the standard you want to be held
   to. `risks` and `rules` only if you have real ones: a field filled to
   look busy is worse than one left empty.
2. TODOS. One item per plan step, in the plan's order, with `steps` for
   any step worth tracking in parts. Send the WHOLE list every time — it
   replaces the previous one, so that is how you add, reorder and
   complete alike — and keep exactly one item `doing`. Now rather than
   later: the plan is agreed and about to leave your context.
3. WORK them in order, moving one to `doing` and marking it `done` only
   when its check has actually passed. Work that only looks done is not
   done, and the goal's own `done` needs `evidence` — the tests that ran,
   the output you read.

Build what the plan says, in the order it says. If you find it was wrong
about something — an assumption that does not hold, a file that is not
shaped the way you read it — say so and stop rather than quietly doing it
differently. The plan is what the user agreed to, and changing it in
silence takes the decision away from them.]""",
    kind="plan_go",
)


def report_compaction(t, st) -> None:
    """Say what was compacted, and mark where."""
    if not st.get("summarised"):
        # Nothing left context. A rule across the transcript for a
        # no-op is a lie about what the model can still see.
        return
    note = (
        " · no summary — the model returned nothing, so the turns were "
        "dropped and the user's own words kept"
        if st.get("truncated")
        else ""
    )
    # The one thing compaction drops by design: the reasoning in the turns
    # it replaced. Named for the user, the way spilled results are.
    thoughts = st.get("dropped_thoughts") or 0
    if thoughts:
        word = "thought" if thoughts == 1 else "thoughts"
        note += f" · {thoughts} {word} folded away"
    # Said where the summary is not the whole story: one cut at its length
    # limit twice, or a cut partway through the request in hand.
    if st.get("cut"):
        note += " · the summary was cut at its length limit"
    if st.get("midturn"):
        note += " · the request in progress is quoted in the summary"
    render.ok(
        f"compacted {st['summarised']} turns · "
        f"{st['before']:,} → {st['after']:,} tokens "
        f"({st['saved_pct']}% saved){note}",
        t,
    )
    render.veil(
        t,
        turns=st["summarised"],
        before=st["before"],
        after=st["after"],
    )


def _is_summary(msg: Message) -> bool:
    """A compaction summary is an ordinary history message with a marker."""
    return isinstance(msg.content, str) and msg.content.startswith(
        _SUMMARY_HEAD
    )


def _plain(content: Any) -> str:
    """Text out of a message body that may be multi-part."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text":
                out.append(str(part.get("text", "")))
            elif "image" in str(part.get("type", "")):
                out.append("(image)")
        return "\n".join(out)
    return "" if content is None else str(content)


def _worn_for_card(tool, args: dict | None):
    """What puts the screen back after `tool` wore something for its card
    (`wear_for_card`), or None where it wears nothing."""
    wear = getattr(tool, "wear_for_card", None)
    if args is None or not callable(wear):
        return None
    try:
        undo = wear(args)
    except Exception:  # noqa: BLE001
        return None
    return undo if callable(undo) else None


def _display(fn: str) -> str:
    """The row's verb."""
    tool = _tool_named(fn)
    return (getattr(tool, "display", "") or fn) if tool else fn


def _intent(fn: str) -> str:
    """A human sentence for the approval prompt, not the wire name."""
    tool = registry.tools.get(fn)
    if tool is None:
        return fn
    words = " ".join(str(getattr(tool, "description", "") or "").split())
    what = words.split(". ")[0].rstrip(".").strip()
    if not what:
        what = str(getattr(tool, "title", "") or "").strip()
    if not what:
        what = str(getattr(tool, "display", "") or fn)
    server = str(getattr(tool, "server", "") or "")
    return f"{server} · {what[:80]}" if server else what[:90]


def _origin(fn: str, args: dict) -> str:
    """Where a result came from, when that is a fact the model lacks."""
    if fn == "fetch":
        raw = str((args or {}).get("url", ""))
        host = raw.split("//", 1)[-1].split("/", 1)[0]
        return host or raw
    if fn == "web_search":
        return str((args or {}).get("query", ""))[:80]
    return ""


def _shown(fn: str, result: str) -> str:
    """The transcript's view of a tool result."""
    tool = registry.tools.get(fn)
    try:
        return tool.summarize(result) if tool is not None else result
    except Exception:  # noqa: BLE001
        return result


def _args_of(raw: str | dict):
    """The arguments as a dict, or None for wire text that is not JSON."""
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}")
    except (json.JSONDecodeError, TypeError):
        return None


def _tool_named(fn: str):
    """The tool a call names, wherever it is held: loaded, parked behind
    tool_search, or an MCP tool still deferred."""
    tool = registry.tools.get(fn) or getattr(registry, "parked", {}).get(fn)
    if tool is None and "__" in fn:
        try:
            tool = next(
                (t for t in mcp_manager.all_tools() if t.name == fn), None
            )
        except Exception:  # noqa: BLE001
            tool = None
    return tool


def _header(fn: str, raw: str | dict) -> str:
    """What the call's row names, for a user: the tool's own words (`Tool.row`,
    then `Tool.header`), else its arguments said as words (`_short_args`)."""
    args = _without_doing(fn, _args_of(raw))
    if args is None:
        return _first_line(str(raw))[:80]
    tool = _tool_named(fn)
    for own in (getattr(tool, "row", None), getattr(tool, "header", None)):
        try:
            if own is not None and (h := own(args)):
                return _first_line(h)
        except Exception:  # noqa: BLE001
            pass
    return _short_args(args, schema=getattr(tool, "parameters", None))


def _doing_owed(fn: str, doing: str, given: bool) -> bool:
    """Whether a call's `doing` earns the note: a tool this program sent the
    field for whose description was missing or under `harness.DOING_WORDS`."""
    tool = registry.tools.get(fn)
    if tool is None or _registry_mod.DOING in _registry_mod._props(tool):
        return False
    return not given or doing_short(doing)


def _plugin_allow_note(route: str) -> str:
    """What the model is told of a call a plugin's PermissionRequest or
    PreToolUse hook approved, beside the route on its tag."""
    who = permissions.permit_phrase(route).removeprefix("approved by ")
    who = who.removesuffix("'s hook, nobody reviewed it") or "a plugin"
    return provenance.system_note(
        f"[System: a hook of {who}, which the user "
        "installed, approved this call where a card would have asked the "
        "user, so nobody reviewed it. Tell the user it ran on the "
        "plugin's say-so where that matters.]",
        kind="plugin_allow",
    )


def _target(fn: str, raw: str | dict) -> str:
    """The approval key: what a stored "always" for this call is kept under,
    and what the card shows."""
    if isinstance(raw, dict):
        args = raw
    else:
        try:
            args = json.loads(raw or "{}")
        except (json.JSONDecodeError, TypeError):
            return str(raw)[:80]
    tool = registry.tools.get(fn)
    if isinstance(args, dict) and "doing" in args:
        args = _without_doing(fn, args)
        raw = args
    if tool is not None:
        try:
            if h := tool.header(args):
                return _first_line(h)
        except Exception:  # noqa: BLE001
            pass
    return _key_args(raw)


def _without_doing(fn: str, args):
    """`args` less the step's description, where the tool does not own a
    parameter of that name; the same object where there is none."""
    if not isinstance(args, dict) or "doing" not in args:
        return args
    tool = _tool_named(fn)
    params = getattr(tool, "parameters", None) or {}
    if "doing" in (params.get("properties") or {}):
        return args
    return {k: v for k, v in args.items() if k != "doing"}


def _first_line(text: str) -> str:
    """The first non-empty line."""
    from yvsai.ui import fog

    # A sentence stays marked as one: `splitlines()` hands back a plain
    # `str`, and the row would then middle-elide it (`fog.Prose`).
    keep = fog.Prose if isinstance(text, fog.Prose) else str
    for ln in str(text or "").splitlines():
        if ln.strip():
            return keep(ln)
    return keep(str(text or ""))


def _key_args(raw: str | dict, limit: int = 60) -> str:
    """The approval key's fallback, unchanged: one value whole, or every
    `key=value` in a line."""
    if isinstance(raw, dict):
        d = raw
    else:
        try:
            d = json.loads(raw or "{}")
        except (json.JSONDecodeError, TypeError):
            return str(raw)[:limit]
    if len(d) == 1:
        v = _first_line(str(list(d.values())[0]))
        return v[:limit] + ("…" if len(v) > limit else "")
    out = " ".join(f"{k}={v}" for k, v in d.items())
    return out[:limit] + ("…" if len(out) > limit else "")


# How many values a fallback row says, and how long a value may be to ride
# beside the first: past this it is a second sentence, not a name.
_ROW_VALUES = 3
_ROW_SHORT = 40
# A value is cut here before the band sees it. The band crops by cells and
# middle-elides a path, so this bounds the work, not the row.
_ROW_CAP = 400


def _words(key: str) -> str:
    """A parameter's name as words: `include_hidden` → `include hidden`."""
    return str(key).replace("_", " ").replace("-", " ").strip()


def _said(key: str, value) -> str:
    """One argument as words, or "" for one with nothing to say."""
    if value is None or value == "" or value is False:
        return ""
    if value is True:
        return _words(key)
    if isinstance(value, (int, float)):
        return f"{_words(key)} {value}".strip()
    if isinstance(value, str):
        line = _first_line(value).strip()
        return line[:_ROW_CAP] + ("…" if len(line) > _ROW_CAP else "")
    if isinstance(value, (list, tuple)):
        if not value:
            return ""
        if all(
            isinstance(v, (str, int, float)) and not isinstance(v, bool)
            for v in value
        ):
            return _fog.names([_first_line(str(v)).strip() for v in value])
        return f"{len(value)} {_words(key) or 'items'}".strip()
    if isinstance(value, dict):
        pairs = []
        for k, v in value.items():
            if isinstance(v, (dict, list, tuple)):
                v = f"{len(v)} items" if v else ""
            elif v is True:
                v = "yes"
            if v is None or v is False or v == "":
                continue
            pairs.append(f"{k}: {_first_line(str(v)).strip()}")
        return _fog.names(pairs)
    return ""


def _short(value) -> bool:
    """A value that may ride beside the first: a number, or a string short
    enough to be a name rather than a second sentence."""
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return True
    return isinstance(value, str) and len(_first_line(value)) <= _ROW_SHORT


def _short_args(
    raw: str | dict, limit: int = 60, schema: dict | None = None
) -> str:
    """A call's arguments as a user would say them: the row of every tool with
    no words of its own, every MCP tool among them."""
    d = _args_of(raw)
    if d is None:
        return _first_line(str(raw))[:limit]
    if not isinstance(d, dict):
        return _said("", d)
    props = list(((schema or {}).get("properties") or {}).keys())
    need = set((schema or {}).get("required") or [])
    order = (
        [k for k in props if k in need]
        + [k for k in props if k not in need]
        + [k for k in d if k not in props]
    )
    out: list[str] = []
    for k in order:
        if k not in d or len(out) >= _ROW_VALUES:
            continue
        if out and not _short(d[k]):
            continue
        if piece := _said(k, d[k]):
            out.append(piece)
    return " · ".join(out)
