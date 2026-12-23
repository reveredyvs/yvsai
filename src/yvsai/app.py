"""The REPL: scrolling transcript, prompt_toolkit input, toggleable panel."""

from __future__ import annotations

from functools import partial as _partial
import os
import threading
import time as _time
from pathlib import Path

from yvsai import paths
from yvsai.core import ask as ask_mod
from yvsai.core.telegram import glue as tgglue
from yvsai.core import background
from yvsai.core import changes
from yvsai.core import fetching
from yvsai.core import hooks
from yvsai.core import sound
from yvsai.core import loopdriver
from yvsai.core import parent
from yvsai.core import roster
from yvsai.core.security import deliver
from yvsai.core import worldwatch
from yvsai.core import shared
from yvsai.core import telemetry
from yvsai.core import trace
from yvsai.store import goals
from yvsai.store import soul
from yvsai.store.db import db
from yvsai.ui import adapters
from yvsai.core.session import (
    THINK_WINDOW,
    Session,
    _display,
    _header,
    _is_summary,
    _plain,
)

# Re-exported, not used here.
from yvsai.core.harness import (  # noqa: F401
    advisor_end_note,
    advisor_note,
    orient_note,
    cron_notice,
    interject_note,
    job_notice,
    mode_change_note,
    plan_no,
    plan_note,
    progress_note,
    split_queued,
    subagent_note,
    telegram_note,
)
from yvsai.core.session import (  # noqa: F401
    GOAL_EVERY,
    PLAN_GO,
    _intent,
    report_compaction,
)
from yvsai.ui import palette
from yvsai.ui import toasts
from yvsai.ui import screen as screen_mod
from yvsai.tools import permissions
from yvsai.tools import plan as plan_mod
from yvsai.backend import providers as prov
from yvsai.ui import banner
from yvsai.ui import render
from yvsai.ui import status
from yvsai.ui import theme as theme_mod
from yvsai.store import settings as store
from yvsai.backend import models as models_mod
from yvsai.core.client import (
    ChatClient,
    Message,
    close_tool_tail,
)
from yvsai import commands
from yvsai.tools.registry import registry
from yvsai.mcp.manager import manager as mcp_manager

# Rows of reasoning visible while it thinks. Enough to follow the thread, few
# enough that the conversation above stays on screen.


# The per-turn harness logic lives in core/harness.py now, the dynamic
# counterpart to the static HARNESS block in core/params.py.
from yvsai.core.harness import (
    command_note,
    earlier_note,
    local_warnings,
    models_readout,
    not_ready_reason,
    provider_switched_note,
    qq_note,
    shell_note,
    should_restore_provider,
)


# How many rounds of silent tool work before the request is restated, and how
# often after that.
OVERFLOW_TIMEOUT = 120.0


# Tool rounds between reminders that the goal is still open. Rarer than the
# plan's, because a goal changes far less often than a plan does.


from yvsai.backend.server import cuda_ok, find_binary
from yvsai.core import provenance

# Command help now lives with each command in yvsai/commands/*.py, so it cannot
# drift out of sync with the implementation.


def _title_ask() -> str:
    """The titler's ask, this program's note; the opening rides after it, each
    row in its own container (`Repl.maybe_title`)."""
    return provenance.system_note(
        "[System: name this conversation in under eight words, as a "
        "title. Answer with the title alone — no quotes, no preamble, no "
        "full stop. Its opening follows. " + provenance.READER_KEY + "]",
        kind="title_ask",
    )


def _plugin_cards(app) -> None:
    from yvsai.store.plugins import suggest, update

    for offer in (
        update.reload_if_owed,
        suggest.offer,
        update.offer,
        update.offer_changed,
    ):
        try:
            offer(app)
        except Exception as e:  # noqa: BLE001
            trace.event("plugin_card_error", exc=type(e).__name__)


def _command_text(
    transcript, mark: int, end: int | None, *, whole: bool = False
) -> str:
    """A function of the transcript rather than a method, so `_record_command`
    still runs on the stand-in apps its tests build."""
    try:
        import re as _re

        from yvsai.ui import links as _links
        from yvsai.ui.screen import live_rows

        # Its rows, not its lines: a resize lays a drawing's rows over
        # the lines it owns
        raw = "\n".join(_told_rows(transcript, mark, end, live_rows, whole))
        # A link's per-cell tokens are the screen's, never text: this
        # body goes to the model as the command's output.
        body = _links.strip(_re.sub(r"\x1b\[[0-9;]*m", "", raw))
        return body.strip()
    except Exception:  # noqa: BLE001
        return ""


def _told_rows(
    transcript, mark: int, end: int | None, live_rows, whole: bool = False
):
    """The row is told; a failure's or a warning's fold is told under it as
    well."""
    from yvsai.ui import fog as _fog

    lines = transcript.lines
    stop = len(lines) if end is None else end
    blocks = getattr(transcript, "blocks", {}) or {}
    sources = getattr(transcript, "sources", {}) or {}
    out: list[str] = []
    for i in range(max(0, mark), stop):
        blk = blocks.get(i)
        if blk is None:
            out.extend(live_rows([lines[i]]))
            continue
        out.append(blk.summary)
        marked = getattr(sources.get(i), "mark", "") in ("✗", "⚠")
        if whole or marked or getattr(blk.source, "told", False):
            body = getattr(blk.source, "lines", None)
            # A fold's lines are a stranger's as often as ours:
            # flattened as `kept_body` flattens them for the
            # screen.
            out.extend(_fog._flat(str(x)) for x in (body or blk.lines))
    return out


def _held_row(
    verb: str,
    text: str,
    *,
    tail: str = "",
    mark: str = "⚠",
    lines=(),
    path: bool = False,
):
    """A note boot holds for under the box (`Session._boot_say`), as one rail
    row with its detail folded."""
    lines = [str(x) for x in lines]

    def say(_text: str, t) -> None:
        render.result_row(
            verb, text, t, tail=tail, mark=mark, lines=lines, path=path
        )

    return say, "\n".join([text, *lines])


def _lines_row(
    verb: str, noun: str, what: str, lines, *, tail: str = "", mark="⚠"
):
    """Several sentences of one kind as one held row that counts them, every
    sentence behind it."""
    lines = list(lines)
    n = len(lines)
    head = f"{n} {noun}{'' if n == 1 else 's'} {what}"
    return _held_row(verb, head, tail=tail, mark=mark, lines=lines)


def _theme_row(lines):
    """Theme files that cannot be in force as written, as one held row: each is
    drawn as its base under its own name, which the row says."""
    return _lines_row(
        "Skin", "theme file", "not in force", lines, tail="its base drawn"
    )


def _altered_row(lines):
    """Plugins whose folder is not what their card showed, as one held row
    naming them: each sentence was four wrapped rows."""
    import re

    ids = [
        m.group(1)
        for ln in lines
        if (m := re.match(r"plugin (\S+) loads nothing", str(ln)))
    ]
    from yvsai.ui import fog

    who = fog.names(ids) if len(ids) == len(lines) else f"{len(lines)} plugins"
    return _held_row(
        "Plugin",
        f"{who} · nothing loaded until approved again",
        tail="card at next message",
        lines=lines,
    )


def _seed_row():
    """What `paths.ensure()`'s seed added to skills this home already had, as
    one held row, or None."""
    from yvsai.store import skills

    added = sorted(str(k) for k in (skills.last_added or ()))
    if not added:
        return None
    n = len(added)
    k = len({a.split("/", 1)[0] for a in added})
    head = (
        f"added {n} file{'' if n == 1 else 's'} to {k} bundled "
        f"skill{'' if k == 1 else 's'} · yours unchanged"
    )
    return _held_row("Skills", head, mark="✦", lines=added)


class Repl(Session):
    """A Session with a terminal in front of it."""

    def __init__(self) -> None:
        super().__init__()
        commands.load()  # registers every /command
        self.screen: screen_mod.Screen | None = None
        self.transcript = screen_mod.Transcript()
        self.view = adapters.TranscriptView(self.transcript)
        self.session = None  # prompt_toolkit session, built lazily
        self._job_watch = None  # started with the first background job
        # The scheduled-task clock. None until boot, and it only starts
        # a thread if there is a task to watch.
        self.cron = None
        self._agent_watch = None  # exists only while children do
        self._tg = None
        self._phone_meta: dict[str, dict] = {}
        self._phone_now: dict | None = None
        # When you last drove the terminal. A loop that pauses while
        # you are away says so on the phone by comparing against this.
        self._last_activity = _time.time()
        self._hooks = dict(hooks.DEFAULT_HOOKS)
        # Whether this machine can make a noise at all.
        self._can_play = None
        # Phone messages that arrived mid-turn, their own lane so the
        # terminal queue (and split_queued) stay untouched.
        self._tg_inbox: list[str] = []
        self._steps = changes.Steps()
        self._cycled_from: str | None = None

    # -------------------------------------------------------------- input

    def _make_completer(self):
        from prompt_toolkit.completion import Completer, Completion

        class PathCompleter(Completer):
            """Completes `@path` mentions, and nothing else."""

            def get_completions(self, document, complete_event):
                text = document.text_before_cursor
                if "@" not in text or text.startswith("/"):
                    return
                frag = text.rsplit("@", 1)[1]
                if " " in frag:
                    return
                base = Path(frag).expanduser()
                d = base if base.is_dir() else (base.parent or Path("."))
                stem = "" if base.is_dir() else base.name
                try:
                    for f in sorted(d.iterdir())[:200]:
                        if f.name.startswith(stem):
                            yield Completion(
                                str(f) + ("/" if f.is_dir() else ""),
                                start_position=-len(frag),
                                display=f.name,
                                display_meta="dir" if f.is_dir() else "file",
                            )
                except OSError:
                    pass

        return PathCompleter()

    def restyle(self) -> None:
        if self.session is not None:
            self.session.restyle(self.theme)

    # ------------------------------------------------------------ commands

    def cmd(self, line: str) -> bool:
        """Dispatch a /command."""
        parts = line[1:].split(maxsplit=1)
        typed = parts[0] if parts else ""
        word = typed.lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        cmd = commands.get(word)
        if cmd is None:
            # Counted as `unknown`, never by its word: what is
            # typed after a slash is as often a path dropped on the
            # prompt.
            telemetry.bump(
                "commands",
                telemetry.command_label(None),
                outcome="fail",
                kind="unknown_command",
            )
            t, R = self.t, render
            hint = commands.suggest(word)
            # Echoed as typed.
            if hint:
                R.error(
                    f"unknown command /{typed} — did you mean "
                    f"{' or '.join('/' + h for h in hint)}?",
                    t,
                )
            else:
                # No spelling near it: an intent, perhaps. The
                # commands' own sentences are a corpus when the
                # embedder is up, and the nearest are offered
                # by meaning.
                meant = self._commands_by_meaning(typed)
                if meant:
                    R.error(
                        f"unknown command /{typed} — by meaning, perhaps "
                        f"{' or '.join(meant)}?",
                        t,
                    )
                else:
                    R.error(f"unknown command /{typed} — try /help", t)
            return True

        # The verb table, before the handler sees a word of it
        verb, arg, known = commands.resolve(cmd, arg)
        if not known:
            t, R = self.t, render
            # One wording for every command, built in `commands`
            # beside the table it reads
            commands.say_unknown_verb(cmd, arg.split()[0], t)
            telemetry.bump(
                "commands",
                telemetry.command_label(cmd.name),
                outcome="fail",
                kind="unknown_verb",
            )
            return True
        if verb is not None and verb in cmd.confirm:
            why = cmd.verbs.get(verb) or f"/{cmd.name} {verb}"
            if not commands.confirmed(self, f"/{cmd.name} {arg}", why):
                return True

        trace.event("command", name=word, arg=arg)
        listing = (
            cmd.view
            and verb is None
            and not (arg and not cmd.free)
            and not (arg and cmd.redraws)
        ) or (verb is not None and verb in cmd.lists)
        try:
            if listing and getattr(self, "screen", None) is not None:
                commands.run_listing(self, cmd, arg)
                result = True
            else:
                result = cmd.handler(self, arg)
        except Exception as e:  # noqa: BLE001
            # A broken command must not take the session down with
            # it.
            import traceback as _tb

            trace.event(
                "error",
                where=f"/{word}",
                exc=f"{type(e).__name__}: {e}",
                tb=_tb.format_exc()[-600:],
            )
            render.error(f"/{word} failed: {e}", self.t)
            # A broken command is the program's own bug: its class
            # and frames go, never its message.
            telemetry.bump(
                "commands",
                telemetry.command_label(cmd.name),
                outcome="fail",
                kind=type(e).__name__,
            )
            telemetry.failure("command", e)
            return True
        telemetry.bump(
            "commands", telemetry.command_label(cmd.name), outcome="ok"
        )
        return True if result is None else bool(result)

    def _replay(self, msgs: list[Message], turns: int = 0) -> None:
        """Redraw a resumed conversation, through the live renderers."""
        t, R = self.t, render
        from yvsai.core import provenance
        from yvsai.ui import steps as _feed_steps

        # Out of its container, as the live screen shows it.
        results = {
            m.tool_call_id: provenance.strip(_plain(m.content))
            for m in msgs
            if m.role == "tool" and m.tool_call_id
        }

        # Count back over whole exchanges, not messages.
        start, seen = 0, 0
        if turns > 0:
            for i in range(len(msgs) - 1, -1, -1):
                if msgs[i].role == "user" and not _is_summary(msgs[i]):
                    seen += 1
                    if seen > turns:
                        start = i + 1
                        break
        if note := earlier_note(start):
            R.meta(note, t)

        findings: list[tuple[int, str, str]] = []
        sid = getattr(self, "_session_id", None)
        if start == 0 and sid is not None:
            try:
                findings = [
                    (int(r["pos"]), r["text"], r["tone"])
                    for r in db().loop_findings(sid)
                ]
            except Exception:  # noqa: BLE001
                findings = []
        fi = 0

        def _flush(upto: int) -> None:
            nonlocal fi
            while fi < len(findings) and findings[fi][0] <= upto:
                _pos, _txt, _tone = findings[fi]
                R.loop_check(_txt, t, _tone)
                fi += 1

        count = 0
        for m in msgs[start:]:
            _flush(count)  # findings anchored after this many messages
            count += 1
            if _is_summary(m):
                # The fog rule, on a replay: above this line is
                # what you both still have, below it the model
                # has a summary and you have the turns
                # themselves.
                R.meta(
                    "◇ compacted here — above this the model has a summary, "
                    "the rest is yours to scroll",
                    t,
                )
                continue
            if m.role == "user":
                shown = R.strip_program_notes(_plain(m.content))
                if shown:
                    R.user_line(shown, t)
            elif m.role == "assistant":
                body = _plain(m.content).strip()
                if body:
                    R.assistant_open(t)
                    writer = R.StreamWriter(t)
                    writer.feed(body)
                    writer.finish()
                _feed_steps.new_round()
                for call in m.tool_calls or []:
                    fn, args = registry.proxied(
                        (call.get("function") or {}).get("name", "?"),
                        (call.get("function") or {}).get("arguments", ""),
                    )
                    out = results.get(call.get("id"), "")
                    try:
                        _given = registry.doing_of(fn, args)
                        _parsed, _ = registry.arguments(fn, args)
                        _feed_steps.note_call(
                            fn,
                            dict(_parsed or {}),
                            _given
                            or _feed_steps.filled(
                                _display(fn), _header(fn, args)
                            ),
                            bool(_given),
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    ok = (
                        not out.lstrip()
                        .lower()
                        .startswith(("error", "blocked"))
                    )
                    R.tool_block(
                        _display(fn),
                        _header(fn, args),
                        out or "(result not recorded)",
                        t,
                        ok=ok,
                        max_lines=2,
                    )
        _flush(count)  # any findings anchored past the last message
        _feed_steps.boundary()

    def open_in_editor(self, path: str) -> bool:
        """Open a real file in $EDITOR, handing over the terminal."""
        import subprocess

        t, R = self.t, render
        editor = os.environ.get("EDITOR") or os.environ.get("VISUAL") or "nano"

        def _edit():
            return subprocess.run([editor, path])

        try:
            r = self.screen.run_detached(_edit) if self.screen else _edit()
        except FileNotFoundError:
            R.error(f"{editor} not found — set $EDITOR", t)
            return False
        except Exception as e:  # noqa: BLE001
            R.error(f"{type(e).__name__}: {e}", t)
            return False
        if r.returncode != 0:
            R.warn(f"{editor} exited {r.returncode}", t)
        return r.returncode == 0

    def _give_back(self, text: str) -> None:
        """A line the turn refused to send goes back into the composer, the way
        Esc returns a queued one."""
        if getattr(self, "screen", None) is not None:
            self._schedule(lambda: self.screen.restore_input(text))

    def _titled(self, title: str) -> None:
        """Every title write ends here: the model's own, the derived first
        line, /save and /resume."""
        screen = getattr(self, "screen", None)
        if screen is not None:
            screen.set_title(title)
        # And the phone's topic, which is named after the conversation.
        try:
            tgglue.sync_conv(self, title=title)
        except Exception:  # noqa: BLE001
            pass

    def _echo_user(self, text: str) -> bool:
        if text in self._unechoed:
            self._unechoed.discard(text)
            return False
        render.user_line(text, self.t, self.timestamps)
        return True

    def _send_line(self, text: str, telegram: bool = False, typed=False):
        """Send a line from the composer as a turn, expanded."""
        self._typed_line = text if typed and not telegram else None
        voice = self._take_attached(text)
        self._phone_now = tgglue.take_meta(self, text) if telegram else None
        line = text
        if self._phone_now and self._phone_now.get("extra"):
            line = f"{text}\n{self._phone_now['extra']}"
        # A task `/agent` sent: its type rides this turn as a note
        # (`Session._agent_ask_context`), keyed by the line as an
        # attached report is
        asks = getattr(self, "_agent_asks", None) or {}
        self._agent_asked = asks.pop(text, "") if not telegram else ""
        self._voice_said = self._spoken(text, telegram=telegram)
        try:
            self.send(self.expand_input(line), telegram=telegram, voice=voice)
        finally:
            self._typed_line = None
            self._phone_now = None

    def _spoken(self, line: str, telegram: bool = False) -> bool:
        """Whether `line` holds words the push-to-talk bar heard."""
        if telegram:
            return False
        bar = getattr(getattr(self, "screen", None), "voice", None)
        if bar is None:
            return False
        try:
            return bool(bar.spoken(line))
        except Exception:  # noqa: BLE001
            return False

    def _attach(
        self, line: str, source: str, payload: str, kind: str = "attached"
    ) -> None:
        """Data to ride beside `line` when it is sent as a turn, after the
        user's envelope and outside it (`_take_attached`)."""
        att = getattr(self, "_attached", None)
        if att is None:
            att = self._attached = {}
        att[line] = (source, payload, kind)

    def _take_attached(self, line: str):
        """The voice `_send` wraps `line` in when something was attached to it,
        taken once; None otherwise, the user's own envelope."""
        att = getattr(self, "_attached", None) or {}
        got = att.pop(line, None)
        if got is None:
            return None
        source, payload, kind = (*got, "attached")[:3]
        from yvsai.core import provenance

        def voice(text: str) -> str:
            return (
                provenance.user_message(text)
                + "\n"
                + provenance.wrap(source, payload, kind=kind)
            )

        return voice

    def _cycle_mode(self) -> None:
        """Next permission mode, now, on the UI thread."""
        from yvsai.commands.tools import apply_mode

        try:
            cur = permissions.approvals.session_mode
            # Where the presses began, for the one row they fold
            # into.
            if getattr(self, "_cycled_from", None) is None:
                self._cycled_from = cur
            # `quiet` belongs to apply_mode.
            apply_mode(self, permissions.next_mode(cur), quiet=True)
            if self.screen:
                self.screen.invalidate()
        except Exception as e:  # noqa: BLE001
            render.error(f"mode: {type(e).__name__}: {e}", self.t)

    def _flush_cycle(self) -> None:
        """Shift+Tab's presses as one Set row, once they have stopped."""
        was = getattr(self, "_cycled_from", None)
        self._cycled_from = None
        now = permissions.approvals.session_mode
        if was is None or was == now:
            return
        from yvsai.commands.tools import mode_change

        try:
            mode_change(self, was, now)
        except Exception:  # noqa: BLE001
            pass

    def _link_opened(self, target: str, ok: bool) -> None:
        # A started opener is not an opened file
        t, R = self.t, render
        if not ok:
            R.result_row(
                "Open",
                target,
                t,
                mark="✗",
                path=True,
                tail="no opener",
                lines=["no xdg-open, or it does not exist"],
            )
        if self.screen:
            self.screen.invalidate()

    def _reasoning_caps(self):
        """What the loaded template can be told."""
        from yvsai.core import reasoning as rz

        if getattr(self, "_caps", None) is None:
            props = {}
            try:
                props = self.srv.props() or {}
            except Exception:  # noqa: BLE001
                pass
            self._caps = rz.Caps.from_props(props)
            # Where a request reads them (`chat_body`, local only),
            # and never saved: they are the loaded template's, not
            # a choice.
            if self._caps.levels:
                self.settings["_local_efforts"] = list(self._caps.levels)
            else:
                self.settings.pop("_local_efforts", None)
        return self._caps

    def _paint_thinking(
        self, mark: int, reason: dict, elapsed: float = 0.0
    ) -> None:
        """Repaint what is on screen while it thinks, in place."""
        t = self.t
        # The row at `mark` is always drawn, whatever the setting says:
        # it carries the fact and the clock, not the thought.
        self.transcript.replace_line(
            mark,
            render.think_live(
                elapsed,
                t,
                render.width(),
                render.think_latest(reason["lines"], reason["open"]),
            ),
        )
        if not self.settings.get("stream_thinking", False):
            return
        # The window sits UNDER that row, hence the +1.
        pending = [reason["open"]] if reason["open"].strip() else []
        tail = (reason["lines"] + pending)[-THINK_WINDOW:]
        avail = max(20, render.width() - 6)
        for i in range(THINK_WINDOW):
            text = tail[i] if i < len(tail) else ""
            text = text.strip()[:avail]
            body = f"    \x1b[2;3m{text}\x1b[0m" if text else ""
            self.transcript.replace_line(mark + 1 + i, body)

    def _watch_default(self) -> bool:
        """Whether a private screen opens its view-only window with nobody
        having asked."""
        return bool(self.settings.get("screen_watch", True))

    def _screen_secret(self, title: str):
        """`screen_act`'s masked prompt, in-app and only there."""
        if self.screen is None:
            return None
        return self.screen.ask_secret(title)

    def _signin_browser(self, link: str) -> bool:
        """`mcp_login`'s link, mid-turn: a rail row, which closes the band's
        batch, naming the page by its host where a browser opened it and
        printing the link whole only where it has to be copied."""
        from yvsai.commands.mcp import _open_browser

        return _open_browser(self, link)

    def _server_asks(self, questions: list, timeout: float):
        """A server's question (`mcp/elicit.py`) on the question card, said
        whole above it first."""
        if questions:
            q = questions[0]
            render.notice_row(
                "Asks", f"{q.header} has a question", self.t, mark="?"
            )
            render.info(q.question, self.t)
        return self.ask_questions(questions, timeout)

    def _signin_paste(self, prompt: str, done):
        """The paste offered while the browser is open, on the in-app prompt
        the browser's own answer can close."""
        from yvsai.commands.mcp import _paste_prompt

        paste = _paste_prompt(self)
        if paste is None:
            done.wait()
            return ""
        return paste(prompt, done)

    def _signin_client(self, issuer: str, redirect: str) -> tuple[str, str]:
        """A client id for a server that registers nobody, asked of the user."""
        from yvsai.commands.mcp import _ask_client

        return _ask_client(self, issuer, redirect)

    def ask_secret(self, prompt: str, note: str = "") -> str | None:
        """Ask for a secret."""
        label = (note or prompt).strip().rstrip(">").strip()
        if self.screen is not None:
            return self.screen.ask_secret(label)
        if getattr(self, "_print_run", False):
            # The tty path reads stdin, and in a `-p` run stdin may
            # be the pipe: the piped text would be taken for the
            # secret. Nobody is there to type one.
            render.warn(f"{label}: nobody is here to type a secret", self.t)
            return None
        if getattr(self, "_phone_session", False):
            render.warn(f"{label}: nobody is at a terminal to type it", self.t)
            return None
        try:
            return prov.prompt_secret(prompt, note)
        except prov.PromptUnavailable as e:
            render.error(f"cannot ask for a secret here — {e}", self.t)
            return None

    def _announce_page_write(self, summary: str, staged: bool) -> None:
        """Surface a model-authored pages-memory write, the same way the flat
        store's writes are surfaced."""
        self._pending_lessons.append(
            {
                "kind": "memory/staged" if staged else "memory/write",
                "status": "staged_memory" if staged else "active",
                "lesson": summary,
                "confirms": 1,
                "id": 0,
            }
        )

    def _announce_draft(self, name, description, path) -> None:
        """A drafted skill is text the model composed that it intends to follow
        later."""
        self._pending_lessons.append(
            {
                "kind": "skill/draft",
                "status": "pending",
                "lesson": f"{name} — {description} · /skills accept {name}",
                "confirms": 1,
                "id": 0,
            }
        )

    def _show_artifact(self, kind: str, body: str, summary: str) -> None:
        import yvsai.commands as C

        from yvsai.ui import mdpanel

        R = render
        # `render.width()`, not `self.width()`.
        width = max(30, R.width() - 8)
        lines = mdpanel.to_lines(body, width)
        path = plan_mod.plan_path() if kind == "plan" else plan_mod.spec_path()
        lines += ["", f"  {path}"]
        C.show_panel(self, kind, lines)
        R.console().print(
            f"  [{self.t.label}]◈ {kind.capitalize()}[/] "
            f"[{self.t.muted}]— {R.esc(summary)}[/]"
        )
        nxt = (
            "/approve when you have read it, or say what to change"
            if kind == "spec"
            else "say go when you are ready — Shift+Tab leaves plan mode"
        )
        R.info(nxt, self.t)
        trace.event("plan_artifact", kind=kind, size=len(body))

    def _announce_sudo(self, req, n: int) -> None:
        """A privileged command the model wants."""
        self._pending_lessons.append(
            {
                "kind": "sudo/queued",
                "status": "pending",
                "lesson": f"{req.as_shell()}  —  {req.why} · /sudo run {n}",
                "confirms": 1,
                "id": 0,
            }
        )

    def _announce_lesson(self, res: dict) -> None:
        """One line, whenever something is learned."""
        # Queued rather than printed: this fires between a tool call
        # and its result, so printing here splits the block in half.
        self._pending_lessons.append(res)

    def _offer_trust(self, after) -> bool:
        """Put the folder trust card up once the screen runs, in a folder
        nobody trusted, ahead of the setup card; `after` is what a start owes
        once it has gone (`commands/trust.ask`)."""
        from yvsai.commands import trust as _trust

        try:
            _trust.wire(self)
            _trust.sync_tool(self)
            seeded = getattr(self, "_trust_seeded", None)
            if seeded:
                render.info(
                    f"trust: {len(seeded)} folders this home already ran "
                    f"in are trusted; /trust says which this is",
                    self.t,
                )
            from yvsai.core import trust as _gate

            if said := _gate.problem():
                render.warn(said, self.t)
            if not _trust.wanted():
                return False
            self.screen.app.pre_run_callables.append(
                lambda: _trust.ask(self, after)
            )
            return True
        except Exception:  # noqa: BLE001
            return False

    def _offer_setup(self, fresh: bool) -> None:
        """Put `/setup` up once the screen runs, at a home's first start and at
        any start where nothing answers."""
        from yvsai.commands import setup as _setup
        from yvsai.core.harness import ready_to_send

        try:
            works = ready_to_send(
                self.client, self.remote, self.srv.state.running
            ) or bool(self.models)
            if not _setup.wanted(fresh, works):
                return
            self.screen.app.pre_run_callables.append(
                lambda: self._submit("/setup", echo=False)
            )
        except Exception:  # noqa: BLE001
            pass

    def _offer_notice(self) -> None:
        """Put telemetry's notice up once the screen runs, once per home until
        shown (`/telemetry notice`), after the setup card where there is one;
        nothing automatic is sent before it has been shown."""
        from yvsai.commands import telemetry as _notice

        try:
            if not _notice.wanted(str(self._setting("telemetry", "all"))):
                return
            self.screen.app.pre_run_callables.append(self._notice_when_free)
        except Exception:  # noqa: BLE001
            pass

    def _notice_when_free(self) -> None:
        """Submit the notice once no worker runs."""
        from yvsai.commands import setup as _setup

        if _setup.owns_notice(self):
            return
        w = getattr(self, "_worker", None)
        if w is None or not w.is_alive():
            self._submit("/telemetry notice", echo=False)
            return

        def wait() -> None:
            w.join()
            self._schedule(self._notice_when_free)

        threading.Thread(
            target=wait, daemon=True, name="telemetry-notice"
        ).start()

    def _start_telemetry(self) -> None:
        """The day's batch on a thread of its own, once a day, from a terminal
        only (`core/telemetry.batch`): the finished days, and what is installed
        today."""
        # The level as it stands, the home's level file included: an
        # off another terminal set since this one loaded its settings
        # holds.
        level = telemetry.level() or str(self._setting("telemetry", "off"))

        def work() -> None:
            try:
                telemetry.batch(
                    level, snapshot=lambda: telemetry.snapshot(self)
                )
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(
            target=work, daemon=True, name="telemetry-batch"
        ).start()

    def _start_update_check(self) -> None:
        """Look for a newer yvsagent once the banner is up and every ten
        minutes after, on a thread of its own (core/update.py)."""
        from yvsai import __version__
        from yvsai.core import update

        self._update_rows = getattr(self, "_update_rows", None) or []
        said = update.after_restart(None, __version__)
        if said:
            self._update_rows.append(f"yvsai is {said}")
        from yvsai.core.doctor import auto as _doctor_auto

        _doctor_auto.daily(self, updated=bool(said))
        stop = self._update_stop = threading.Event()

        def work() -> None:
            own = None
            while not stop.is_set():
                try:
                    if self._setting("updates", "auto") != "off":
                        if own is None:
                            own = update.npms_own()
                        if not own:
                            return
                        self._update_tick()
                except Exception:  # noqa: BLE001
                    pass
                if stop.wait(update.EVERY):
                    return

        threading.Thread(target=work, daemon=True, name="update-check").start()

    def _update_tick(self) -> None:
        """One tick: the setting as it is now, so `/set updates off` holds the
        next one and `on` starts them again."""
        from yvsai import __version__
        from yvsai.core import update

        mode = str(self._setting("updates", "auto") or "auto")
        self._tell_update(update.run(mode, __version__))

    def _tell_update(self, out, asked: bool = False) -> None:
        """Say an update's answer once a process: every ten minutes an install
        not yet restarted is "installed" again and a notice is "out" again, and
        a row each time would be a row an hour six times over."""
        from yvsai import __version__
        from yvsai.core import update

        if out.kind == "none":
            return
        told = getattr(self, "_update_told", None)
        if told is None:
            told = self._update_told = set()
        key = (out.kind, out.version, out.command)
        if key in told and not asked:
            return
        told.add(key)
        text = update.row(out, __version__)
        self._update_rows = getattr(self, "_update_rows", None) or []
        self._update_rows.append(text)
        trace.event("update", kind=out.kind, version=out.version)
        loop = getattr(getattr(self.screen, "app", None), "loop", None)
        if loop is not None:
            try:
                loop.call_soon_threadsafe(
                    lambda: toasts.say(self, "⬆", "update", [text], tone="ok")
                )
            except RuntimeError:
                pass

    def _typed_skill(self, text: str) -> str | None:
        """The skill a typed `/word` names, where no built-in command has that
        word (`SkillIndex.typed`), else None."""
        if not commands.is_command(text):
            return None
        commands.load()
        parts = text[1:].split(maxsplit=1)
        word = parts[0] if parts else ""
        if not word or commands.get(word.lower()) is not None:
            return None
        try:
            from yvsai.store import skills

            return skills.index.typed(word)
        except Exception:  # noqa: BLE001
            return None

    def _expansion_refused(self, text: str) -> bool:
        """A plugin's UserPromptExpansion hooks for the skill `text` names
        (`plugin_hooks.expansion`): True where one blocked it, which is said
        here, and the line is then not sent."""
        from yvsai.core import plugin_hooks

        name = self._typed_skill_name
        parts = text[1:].split(maxsplit=1)
        try:
            why = plugin_hooks.expansion(
                self,
                name,
                parts[1] if len(parts) > 1 else "",
                "plugin" if ":" in name else "user",
                text,
            )
        except Exception:  # noqa: BLE001
            return False
        if why:
            plugin_hooks.refusal_row(self.t, why)
        return bool(why)

    def _typed_workflow(self, text: str) -> str | None:
        """A built-in keeps its word, as for a skill, and a skill of the same
        name is asked first by the worker."""
        if not commands.is_command(text):
            return None
        commands.load()
        parts = text[1:].split(maxsplit=1)
        word = parts[0] if parts else ""
        if not word or commands.get(word.lower()) is not None:
            return None
        from yvsai.core import workflow_sources as ws

        src = ws.typed(word)
        return src.name if src is not None else None

    def _run_typed_workflow(self, text: str, full: str, telegram=False):
        """A typed workflow, run on this worker with a rail row per phase and
        per agent, and its result handed to the model beside the line the user
        typed."""
        from yvsai.core import workflow
        from yvsai.tools.permissions import approvals

        echoed = self._echo_user(text)
        if getattr(approvals, "session_mode", "") == "plan":
            render.warn(
                f"{full} not run: plan mode writes nothing, and a "
                f"workflow's agents are writers — /mode to leave it",
                self.t,
            )
            return
        if workflow.mode(getattr(self, "settings", None)) == "off":
            render.warn(
                f"{full} not run: workflows are off, so nothing can start "
                f"one — /workflows on turns them back on",
                self.t,
            )
            return
        parts = text[1:].split(maxsplit=1)
        args = workflow.typed_args(parts[1] if len(parts) > 1 else "")
        if not self._workflow_shown(full, args):
            return
        render.notice_row("Flow", full, self.t, "started", mark="◈")
        marks = {"reported": "⧫", "failed": "✗", "stopped": "✗"}
        t0 = _time.monotonic()

        def row(kind: str, said: str, state: str) -> None:
            if kind == "phase":
                render.notice_row("Phase", said, self.t, mark="▸")
            elif kind == "log":
                render.notice_row("Log", said, self.t, mark="·")
            elif kind == "agent" and state in marks:
                render.notice_row(
                    "Agent", said, self.t, state, mark=marks[state]
                )

        from yvsai.core import workflow_runs

        # A `+500k` in the line is the run's budget: the line is the
        # user's, and it is not in the history yet for `person_budget`.
        budget = workflow_runs.budget_in(text)
        out = workflow.drive(
            full,
            args,
            on_event=row,
            app=self,
            **({"budget": budget} if budget else {}),
        )
        took = f"{_time.monotonic() - t0:.0f}s"
        n = f"{out.agents} agent{'' if out.agents == 1 else 's'}"
        if out.stopped:
            render.notice_row("Flow", full, self.t, "stopped", mark="✗")
            return
        if out.timed_out:
            state = "timed out"
        elif out.error:
            state = "failed"
        else:
            state = f"done · {n} · {took}"
        render.notice_row(
            "Flow",
            full,
            self.t,
            state,
            mark="✗" if out.error or out.timed_out else "◈",
        )
        self._attach(
            text,
            f"workflow {full}",
            workflow.result_text(full, out),
            kind="workflow",
        )
        self._send_line(text, telegram=telegram, typed=echoed)

    def _workflow_shown(self, full: str, args) -> bool:
        """Whether the typed workflow `full` may run: a repository's script is
        shown on its own card first, the first time and whenever its sha256
        changes, and the yes kept (`workflow_sources.trust`)."""
        from yvsai.core import workflow_sources as ws
        from yvsai.tools.permissions import approved
        from yvsai.tools.workflow_tool import ONCE_LABELS, WorkflowRun

        src = ws.find(full)
        if src is None or ws.trusted(src):
            return True
        if why := ws.hidden(src.text):
            render.warn(f"{full} not run: {why}", self.t)
            return False
        command, _what = WorkflowRun().card(src, args)
        choice = self.approval_prompt(
            command,
            f"run this repository's workflow {src.name} — shown to you "
            f"once, and again whenever it changes",
            tool="workflow_run",
            labels=ONCE_LABELS,
        )
        if not approved(choice):
            render.warn(
                f"{full} not run: its card was not answered yes", self.t
            )
            return False
        ws.trust(src)
        return True

    def _doctor_after(self, area: str, codes=()) -> None:
        """A feature in `area` failed: the doctor's quick check of it, said
        once (`core/doctor/auto.py`)."""
        from yvsai.core.doctor import auto

        auto.after_failure(self, area, codes)

    def _drain_limit_rows(self) -> None:
        rows = getattr(self, "_limit_rows", None) or []
        while rows:
            text, tail = rows.pop(0)
            render.notice_row("Limit", text, self.t, tail=tail, mark="⚠")

    def _limits_after_turn(self) -> None:
        """Draw the rows the last reading found, then read the plans' windows
        again on a thread of its own (`planlimits.kick`)."""
        try:
            from yvsai.core import planlimits

            self._limit_rows = getattr(self, "_limit_rows", None) or []
            self._drain_limit_rows()

            def then() -> None:
                self._limit_rows.extend(planlimits.STORE.warnings())

            planlimits.kick(then=then)
        except Exception:  # noqa: BLE001
            pass

    def _drain_update_rows(self) -> None:
        """The update's rows, each drawn once (`_start_update_check`)."""
        rows = getattr(self, "_update_rows", None) or []
        while rows:
            render.notice_row("Update", rows.pop(0), self.t, mark="⬆")

    def _start_issues_check(self) -> None:
        """What the server knows of the failures this install sent, once a day,
        on a thread of its own (`telemetry.check_issues`)."""
        from yvsai import __version__

        self._issue_rows = getattr(self, "_issue_rows", None) or []
        try:
            if not telemetry.issues_due():
                return
        except Exception:  # noqa: BLE001
            return

        def work() -> None:
            try:
                rows = telemetry.check_issues(__version__)
            except Exception:  # noqa: BLE001
                return
            self._issue_rows.extend(rows)

        threading.Thread(target=work, daemon=True, name="known-issues").start()

    def _drain_issue_rows(self) -> None:
        """A fix the server knows of, said once ever: claimed as it is drawn,
        so a terminal that quit before a line was typed leaves it for the next
        day's ask, and two terminals draw it once."""
        rows = getattr(self, "_issue_rows", None) or []
        while rows:
            row = rows.pop(0)
            if not telemetry.claim_issue(row):
                continue
            render.notice_row(
                "Fixed",
                row.arg,
                self.t,
                tail="/update" if row.update else "",
                mark="✓",
            )

    def _offer_carried_goal(self) -> None:
        """Offer the newest open goal from another session in this project."""
        from yvsai.store import goals

        self._goal_offer = None
        if goals.current(self._goal_scope()) is not None:
            return  # this conversation already has one
        found = goals.carry_over(self._goal_scope())
        if found is None:
            return
        _, g = found
        self._goal_offer = found
        t, R = self.t, render
        age = goals.age_label(g)
        when = f", set {age} ago" if age else ""
        R.info(
            f"the last conversation here was working towards {g.text!r}{when}",
            t,
        )
        R.info("/goal keep to carry it over · /goal drop to start clean", t)

    def _offer_move(self, need: int, limit: int, saved: str = "") -> bool:
        """A conversation that will not fit."""
        from yvsai.core import fitting
        from yvsai.core.ask import Question

        t, R = self.t, render
        cands = fitting.candidates(need, prov.providers.items)
        head, opts, actions = fitting.overflow_question(
            need, limit, cands, saved
        )
        act = "compact"
        if self.screen is not None:
            # A list, because ask_question puts a *set* of
            # questions on screen now.
            asked_at = _time.monotonic()
            answers = self.screen.ask_question(
                [Question(question=head, options=opts, header="Context")],
                OVERFLOW_TIMEOUT,
            )
            waited = _time.monotonic() - asked_at
            chosen, _note = answers[0] if answers else ([], "")
            if chosen:
                # Anything not on the list is a decision to
                # handle it yourself, not a mandate to cut.
                act = actions.get(chosen[0], "stop")
            elif waited >= OVERFLOW_TIMEOUT * 0.9:
                # A real timeout: nobody is here, and the turn
                # continuing beats it parked until somebody
                # comes back.
                R.info("no answer — compacting so the turn can go on", t)
            else:
                # A card dismissed in seconds is somebody at
                # the keyboard saying no.
                act = "stop"
                R.info("left as it is — nothing was changed", t)
        trace.event("overflow", need=need, limit=limit, chose=act)
        return self._apply_move(act)

    def _apply_move(self, act: str) -> bool:
        """Carry out one answer."""
        t, R = self.t, render
        if act == "compact":
            return bool(self.do_compact(manual=True))
        if act == "new":
            from yvsai.commands.session import reset_for_new, say_screen_left

            back = ""
            for m in reversed(self.history):
                if m.role == "user" and isinstance(m.content, str):
                    back = m.content
                    break
            stopped = reset_for_new(self)
            self.paint_banner()
            say_screen_left(self, stopped)
            if back and self.screen is not None:
                self._schedule(lambda: self.screen.restore_input(back))
            return False
        if ":" in str(act):
            name, _, mdl = str(act).partition(":")
            p = prov.providers.items.get(name)
            if p is None:
                R.error(f"no provider {name!r}", t)
                return False
            was = p.model
            if mdl and mdl != p.model:
                p.model = mdl
                prov.providers.save()
            if not self.activate_provider(p):
                if p.model != was:
                    p.model = was
                    prov.providers.save()
                return False
            # The one switch with no command echo.
            self._remember_turn(Message("user", provider_switched_note()))
            return True
        return False

    def edit_system_prompt(self) -> None:
        """Open soul.md in $EDITOR."""
        t, R = self.t, render
        path = soul.store.ensure()
        before = path.read_text(errors="replace")
        if not self.open_in_editor(str(path)):
            return
        after = path.read_text(errors="replace")
        soul.store.refresh()
        if after == before:
            R.info("soul unchanged", t)
        elif soul.store.error:
            R.warn(soul.store.error, t)
        else:
            R.ok(f"soul updated · {soul.store.stats()['tokens']} tokens", t)
        self._on_prompt_change()

    def _on_prompt_change(self) -> None:
        """Everything that has to happen when position zero of the prompt
        moves."""
        self._ctx_warned = False
        self._last_prompt_tokens = 0
        self._measured_at = 0

    @property
    def _session_id(self) -> int | None:
        """The conversation's database row, mirrored into the job list."""
        return getattr(self, "_session_row", None)

    @_session_id.setter
    def _session_id(self, value: int | None) -> None:
        self._session_row = value
        try:
            from yvsai.tools import jobs as _jobs

            _jobs.set_session(value)
        except Exception:  # noqa: BLE001
            pass
        try:
            from yvsai.core import trace as _trace

            _trace.tracer.session = str(value) if value is not None else ""
        except Exception:  # noqa: BLE001
            pass
        try:
            # Record which session this terminal is on, so the
            # Telegram bot can list every session open in a
            # terminal.
            from yvsai.core import agents as _ag

            if (me := _ag.me()) is not None:
                _ag.write_status(me.id, session=value)
                _ag.set_root_session(me.id, value)
        except Exception:  # noqa: BLE001
            pass
        try:
            from yvsai.core import shared as _shared

            _shared.set_current(value)
        except Exception:  # noqa: BLE001
            pass

    def _seed_used_models(self) -> None:
        """Past hosted sessions logged nothing, so this is the floor the
        going-forward tracker builds on."""
        try:
            for name, p in prov.providers.items.items():
                if getattr(p, "model", ""):
                    db().record_used_model(f"{name}:{p.model}")
        except Exception:  # noqa: BLE001
            pass

    def _system_text(self) -> str:
        """What /context measures."""
        return "\n\n".join(self._system_blocks())

    # -- /qq : a quick side question that never touches the conversation
    # --------

    QQ_TITLE = "qq · not saved"
    # The waiting panel's clock, in seconds.
    QQ_TICK_S = 1.0
    # As tall as the answer, up to what the terminal has: `show_aside` caps
    # any number at its room.
    QQ_ROWS = 10_000

    def _qq_head(self) -> dict:
        """What a side question sends ahead of its question."""
        head = getattr(self, "_cache_head", None)
        worker = getattr(self, "_worker", None)
        if head and worker is not None and worker.is_alive():
            return head
        from yvsai.core import reasoning as _rz

        return {
            "system": self._system_text(),
            "tools": registry.tool_schemas(),
            "settings": _rz.turn_settings(self.settings, self.remote),
            "messages": None,
        }

    def _qq_messages(
        self, question: str, system: str | None = None, messages=None
    ) -> list[Message]:
        """The request for a side-ask: the system message, a race-safe snapshot
        of the conversation repaired to a valid shape, and the question behind
        a marker that states the contract."""
        from yvsai.core.client import repair_history

        convo = list(self.history if messages is None else messages)
        if convo and getattr(convo[0], "role", "") == "system":
            convo = convo[1:]
        snapshot = repair_history(convo)
        sys = self._system_text() if system is None else system
        msgs: list[Message] = [Message("system", sys)] if sys else []
        msgs += snapshot
        msgs.append(
            Message(
                "user",
                qq_note()
                + "\n"
                + provenance.user_message(
                    (question or "").strip(), kind="side_question"
                ),
            )
        )
        return msgs

    def _qq(self, question: str) -> None:  # noqa: C901
        """Run a side-ask in a panel of its own."""
        t, R = self.t, render
        q = (question or "").strip()
        if not q:
            last = getattr(self, "_qq_last", None)
            if last and self.screen is not None:
                self.screen.show_aside(
                    self.QQ_TITLE, last, rows=self.QQ_ROWS, markdown=True
                )
            else:
                R.info("usage: /qq <a quick side question>", t)
            return
        side = self._side_client()
        if side is None:
            R.error(not_ready_reason(self.remote, len(self.models)), t)
            return
        # The whole conversation goes with the question, on its own
        # thread and outside `_send`, so the backstop there never sees
        # it: this door asks for itself.
        where = self.remote.name if self.remote else "the model"
        if getattr(self, "_screened", False) and not self._may_send_to(
            self._hosted(),
            where,
            then=f"the side question was not sent to {where}",
        ):
            return
        head = self._qq_head()
        settings = dict(head.get("settings") or {})
        if self.remote is None:
            settings["_tool_choice"] = "none"
        stop = threading.Event()

        def cancel() -> None:
            stop.set()
            try:
                getattr(side, "abort", lambda: None)()
            except Exception:  # noqa: BLE001
                pass

        screen = self.screen
        panel = None
        if screen is not None:
            panel = screen.show_aside(
                "qq · answering…",
                f"❯ {q}\n\nanswering…",
                rows=self.QQ_ROWS,
                on_close=cancel,
                markdown=True,
            )
        done, lock = threading.Event(), threading.Lock()
        if isinstance(panel, dict) and hasattr(screen, "update_aside"):

            def tick() -> None:
                n = 0
                while not done.wait(self.QQ_TICK_S):
                    n += 1
                    # Under the lock the answer is put
                    # under, so a tick cannot land on top
                    # of it.
                    with lock:
                        if done.is_set() or not screen.update_aside(
                            panel, f"qq · answering… {n}s"
                        ):
                            return

            threading.Thread(target=tick, daemon=True).start()
        try:
            text_out, stats, calls = side.stream_chat(
                self._qq_messages(q, head.get("system"), head.get("messages")),
                prov.chat_settings(settings, self.remote),
                tools=head.get("tools"),
                should_stop=stop.is_set,
                kind="aside",
            )
        except Exception as e:  # noqa: BLE001
            with lock:
                done.set()
            if not stop.is_set():
                self._qq_show(panel, f"❯ {q}\n\nqq failed: {e}")
            return
        with lock:
            done.set()
        if stop.is_set() or self.screen is None:
            return  # closed, or the UI is gone: nowhere to show it
        answer = (text_out or "").strip()
        if calls:
            answer = (
                answer + "\n(it asked for a tool; tools are off for a side "
                "question, so the call was not run.)"
            ).strip()
        if getattr(stats, "finish", "") == "length":
            answer = (answer + "\n(cut off at the output cap.)").strip()
        try:
            trace.event(
                "aside",
                prompt=getattr(stats, "prompt_tokens", 0),
                cached=getattr(stats, "cached_tokens", 0),
                completion=getattr(stats, "completion_tokens", 0),
                finish=getattr(stats, "finish", ""),
                tools=len(head.get("tools") or []),
            )
        except Exception:  # noqa: BLE001
            pass
        text = f"❯ {q}\n\n{answer or '(no answer)'}"
        self._qq_last = text
        self._qq_show(panel, text)

    def _qq_show(self, panel, text: str) -> None:
        screen = self.screen
        if screen is None:
            return
        upd = getattr(screen, "update_aside", None)
        if isinstance(panel, dict) and upd is not None:
            upd(panel, self.QQ_TITLE, text)
            return
        screen.show_aside(
            self.QQ_TITLE, text, rows=self.QQ_ROWS, markdown=True
        )

    # ---------------------------------------------------------- approvals

    def approval_prompt(
        self,
        command: str,
        description: str,
        asker: str | None = None,
        tool: str = "",
        labels: dict | None = None,
        preview: dict | None = None,
    ) -> str:  # noqa: D401
        """Ask the user."""
        # Before any UI, and before the phone. A hook may refuse an act
        # and may never permit one, so the only thing that can come
        # back here is a reason to stop.
        if why := self._hook(
            "approval", command=command, reason=description, asker=asker
        ):
            trace.event(
                "approval",
                command=command,
                reason=description,
                choice="hook_denied",
                note=why,
            )
            return permissions.hook_denial(why)
        permissions.mark_answered("")
        kind = None
        try:
            if tgglue.phone(self) is not None:
                kind = tgglue.phone_card_kind(command, tool)
        except Exception:  # noqa: BLE001
            kind = None
        alone = permissions.TERMINAL_ONLY.get(tool)
        to_phone = kind is not None and kind[0] == "approval"
        # A plugin's Notification hooks, beside the user's `approval`
        # and after it and only where a card is about to be put. Told,
        # never waited for.
        if self.screen is not None or to_phone:
            from yvsai.core import plugin_hooks

            plugin_hooks.notify(
                self,
                message=f"yvsai needs your permission: {alone or command}",
                notification_type="permission_prompt",
            )
        if self.screen is not None:
            worded = {"labels": labels} if labels else {}
            if preview:
                worded["preview"] = preview
            said = getattr(self, "_call_doing", None)
            if (
                not asker
                and isinstance(said, tuple)
                and len(said) == 2
                and said[0] == tool
                and said[1]
            ):
                worded["reason"] = said[1]
            if kind is not None:
                choice = tgglue.approval_raced(
                    self,
                    command,
                    description,
                    asker,
                    tool=tool,
                    kind=kind,
                    **worded,
                )
            else:
                choice = self.screen.ask_approval(
                    command, description, asker=asker, **worded
                )
            trace.event(
                "approval", command=command, reason=description, choice=choice
            )
            self._touched()
            return choice
        if to_phone:
            # No terminal to ask, but a phone is there
            choice = tgglue.approval_alone(
                self, command, description, asker, tool=tool, kind=kind
            )
            trace.event(
                "approval", command=command, reason=description, choice=choice
            )
            return choice
        if kind is not None and kind[0] == "line":
            tgglue.approval_alone(
                self, command, description, asker, tool=tool, kind=kind
            )
        trace.event(
            "approval",
            command=command,
            reason=description,
            choice=permissions.UNANSWERED,
            note="no interactive session",
        )
        # Headless: nobody could be asked.
        permissions.approvals.note_deferred(command, description)
        return permissions.UNANSWERED

    # ----------------------------------------------------------------- mcp

    def _start_mcp(self, again: bool = False) -> None:
        """Connect configured MCP servers, in the background."""
        mcp_manager.mode = str(self.settings.get("mcp_mode", "auto"))
        mcp_manager.window = self.effective_ctx
        mcp_manager.reload()
        if mcp_manager.config_error and not again:
            self._boot_say(render.warn, mcp_manager.config_error, held=True)
        from yvsai.store.plugins import store as _plugin_store

        if _plugin_store.owed() and not again:
            # mcp.json alone, read for the banner's count
            return
        if not any(not s.spec.disabled for s in mcp_manager.servers.values()):
            return

        def go() -> None:
            failed = False
            for err in mcp_manager.start_all():
                trace.event("mcp_error", detail=err)
                failed = True
            if failed:
                self._doctor_after("extensions")
            self.refresh_mcp_tools()
            # Traced and nothing else, a start error left a server
            # that needs signing in silent until somebody opened
            # /mcp.
            self._say_sign_ins()
            # And the column's servers, which nothing else
            # refreshes until the first turn ends.
            self._side_refresh()

        threading.Thread(target=go, name="mcp-start", daemon=True).start()

    def _settle_soon(self) -> None:
        """Start the plugin check once the first frame is drawn."""
        import asyncio

        try:
            asyncio.get_running_loop().call_soon(self._settle_plugins)
        except RuntimeError:
            self._settle_plugins()

    def _settle_plugins(self) -> None:
        """The check of every plugin folder against its digest, on a thread of
        its own, and then what the hold kept back."""
        ready = getattr(self, "_plugins_ready", None) or threading.Event()
        self._plugins_ready = ready

        def work() -> None:
            from yvsai.store.plugins import store as _plugin_store

            try:
                _plugin_store.settle(paths.current_scope())
            except Exception:  # noqa: BLE001
                pass
            try:
                self._plugins_settled()
            except Exception as e:  # noqa: BLE001
                trace.event("error", where="plugin-settle", exc=repr(e))
            finally:
                ready.set()

        threading.Thread(
            target=work, name="plugin-settle", daemon=True
        ).start()

    def _plugins_settled(self) -> None:
        R = render
        scope = paths.current_scope()
        from yvsai.core import livereload, plugin_hooks
        from yvsai.store.plugins import loaders

        if loaders.active(scope):
            from yvsai.store import agent_types, skills
            from yvsai.tools import agent

            skills.index.refresh(force=True)
            skills.index.refresh_snapshot()
            self._skills_installed(None)
            said = set(agent_types.problems())
            agent_types.reload()
            agent.retype()
            new = [x for x in agent_types.problems() if x not in said]
            if new:
                self._boot_say(
                    *_lines_row("Agents", "agent type file", "not read", new),
                    held=True,
                )
            mine, problems = theme_mod.load_user(paths.themes_dir())
            theme_mod.set_user(mine)
            said = set(getattr(self, "_theme_problems", ()))
            if new := [x for x in problems if x not in said]:
                self._boot_say(*_theme_row(new), held=True)
            self._theme_problems = problems
            skin = self.settings.get("_skin")
            if skin in mine and self.theme.name != skin:
                from yvsai.commands import system as _system

                _system.apply_look(self)
        if gone := loaders.altered_lines(scope):
            self._boot_say(*_altered_row(gone), held=True)
        # A plugin's language server is started by the first file of
        # its kind, never here; only the tool that asks one is offered
        # now.
        from yvsai.core.lsp import servers as _lsp

        _lsp.sync_tool()
        self._start_mcp(again=True)
        from yvsai.ui import banner as _banner

        if _banner.retake(self) and self.screen is not None:
            self.screen.invalidate()
        plugin_hooks.session_start(self, "startup")
        from yvsai.core import monitors

        monitors.sync()
        livereload.prime(self)
        from yvsai.store.plugins import store as _plugin_store

        _plugin_store.paid()
        self._side_refresh()
        self._side_refresh()

    def _hold_kept(self, kept) -> None:
        """What was said before the screen opened (`render.Kept`), said under
        the banner with what boot held, never in the shell."""
        lines = kept.lines()
        for ln in lines:
            trace.event("boot_note", text=render.plain_text(ln).strip())
        with self._boot_lock:
            if getattr(self, "_boot_held", None) is None:
                self._boot_held = []
            self._boot_held.extend(
                (lambda text, t: render.line(text), ln) for ln in lines
            )

    @staticmethod
    def _trace_kept(kept) -> None:
        """What the quit path said once the screen had closed goes to the trace
        and not under the user's prompt (`render.Kept`)."""
        for ln in kept.lines():
            trace.event("after_screen", text=render.plain_text(ln).strip())

    @trace.timed("plugin check")
    def _plugins_wait(self) -> None:
        """A typed line waits for the plugin check and what follows it, so its
        hooks, its cards and its reload check see every plugin."""
        ready = getattr(self, "_plugins_ready", None)
        if ready is not None:
            ready.wait()

    def _signin_seen(self) -> None:
        self._say_sign_ins(mid_turn=True)

    def _say_sign_ins(self, mid_turn: bool = False) -> None:
        """Each server found needing a sign-in, said once on screen with the
        command."""
        shown = self.__dict__.setdefault("_signin_shown", set())
        servers = list(mcp_manager.servers.values())
        shown &= {
            f"{s.name}:{s.auth_state}"
            for s in servers
            if getattr(s, "auth_state", "") in ("sign_in", "scope")
        }
        for server in servers:
            state = getattr(server, "auth_state", "")
            if server.spec.disabled or state not in ("sign_in", "scope"):
                continue
            key = f"{server.name}:{state}"
            if key in shown:
                continue
            shown.add(key)
            what = (
                "needs signing in"
                if state == "sign_in"
                else "needs a sign-in that covers more"
            )
            text = f"{server.name} {what} · /mcp login {server.name}"
            if mid_turn:
                render.notice_row("Sign-in", text, self.t)
                continue
            self._boot_say(render.info, text, held=True)

    def reload_mcp(self) -> None:
        from yvsai.core import livereload

        mcp_manager.reload()
        for err in mcp_manager.start_all():
            livereload.warning_row(self.t, err)
        self.refresh_mcp_tools()

    # --------------------------------------------------------------- model

    def go_local(self) -> bool:
        """Leave whatever hosted endpoint was in force."""
        if self.remote is None:
            return False
        self.remote = None
        prov.providers.active = None
        prov.providers.save()
        self._ctx_cache = None  # the window belonged to the endpoint
        return True

    def load(self, m: models_mod.Model) -> None:
        self._ctx_cache = None  # a new server may allocate a different window
        t, R = self.t, render
        explicit_ctxw = int(self.settings.get("ctxw") or 0)
        for k, v in m.profile.items():
            if not k.startswith("_"):
                self.settings[k] = v
        from yvsai.backend import modelflags

        own_flags = modelflags.apply(self.settings, m.name)
        if explicit_ctxw:
            self.settings["ctxw"] = explicit_ctxw
        if m.mmproj:
            self.settings["mmproj"] = str(m.mmproj)
        if m.drafter:
            self.settings["draft_model"] = str(m.drafter)

        sp = self._activity or R.Spinner(t, f"Loading {m.name}")
        _own_sp = self._activity is None
        if _own_sp:
            sp.start()
        else:
            sp.label = f"Loading {m.name}"
        ok = self.srv.start(m, self.settings)
        loaded = self.srv.state.loaded_model or m
        if _own_sp:
            sp.stop()
        else:
            sp.label = ""
        if not ok:
            R.error(f"could not start: {self.srv.state.last_error}", t)
            return
        self.model = loaded
        self._record_current_model()
        # Loading a local model *is* switching to local.
        if self.go_local():
            R.info("left the hosted endpoint — on the local model now", t)
        if self.srv.state.settings:
            self.settings.update(self.srv.state.settings)
        self.client = ChatClient(f"{self.srv.base_url()}/v1")
        self._caps = None
        self._reasoning_caps()
        self.settings["_last_model"] = loaded.name
        store.save_settings(self.settings)
        note = self.srv.state.config_note
        if own_flags:
            note = (
                f"{note} · your launch flags" if note else "your launch flags"
            )
        R.ok(f"{loaded.name} ready" + (f"  ({note})" if note else ""), t)
        if pn := self.srv.state.port_note:
            R.warn(pn, t)
            if who := self.srv.state.port_holder:
                R.info(f"held by {who}", t)
        # A flag the server threw away is a setting that is not in
        # force, and one that looks exactly like a setting that is.
        if gone := self.srv.state.discarded:
            R.warn(
                f"the server discarded {', '.join(gone)} for this model — "
                f"not in force, and not asked for again",
                t,
            )
        status.print_status(self)

    # ---------------------------------------------------------------- chat

    def expand_input(self, text: str) -> str:
        """@path inlines a file's contents, and nothing else changes."""
        import re

        def inline(m: re.Match) -> str:
            p = Path(m.group(1)).expanduser()
            if not p.is_file():
                return m.group(0)
            try:
                body = p.read_text(errors="replace")[:20000]
            except OSError:
                return m.group(0)
            render.info(f"inlined {p.name} ({len(body)} chars)", self.t)
            return f"\n\n--- {p} ---\n{body}\n--- end ---\n"

        return re.sub(r"(?<!\S)@(\S+)", inline, text)

    # Commands whose output tells the model nothing it needs, or is large
    # enough to be worth more than it says.
    _QUIET_COMMANDS = {
        "rewind",
        "resume",
        "help",
        "skin",
        "panel",
        "params",
        "log",
        "clear",
        "sessions",
        "lessons",
        "quit",
        "q",
        "exit",
    }

    _UNTOLD_COMMANDS = {"telemetry", "update", "feedback", "agent", "usage"}

    def _record_command(
        self, line: str, mark: int, said: str = "", end: int | None = None
    ) -> None:
        dlg = getattr(getattr(self, "screen", None), "dialog", None)
        if commands.opens_dialog(line) and dlg is not None and dlg.is_open:
            return
        word = line[1:].split(maxsplit=1)[0].lower() if len(line) > 1 else ""
        if word in self._UNTOLD_COMMANDS:
            return
        body = ""
        if word not in self._QUIET_COMMANDS:
            body = _command_text(self.transcript, mark, end)
            if said:
                body = f"{body}\n{said}" if body else said
        if len(body) > 800:
            body = body[:600] + "\n…[truncated]…"
        self._remember_turn(Message("user", command_note(line, body)))
        trace.event("user_command", command=line, output=body[:300])

    @staticmethod
    def _shell_summary(out: str) -> str:
        n = len([l for l in out.split("\n") if l.strip()])
        if not n:
            return "(no output)\n"
        return f"{n} line{'' if n == 1 else 's'}\n"

    @staticmethod
    def _shell_view(cmdline: str, out: str, code: int, job=None) -> dict:
        """What a `!` row says and opens on, in the bash tool's own shape."""
        if job is not None:
            said = f"job {job.id}"
            return {
                "kind": "text",
                "summary": f"still running · {said}",
                "short": said,
                "items": [f"/jobs {job.id} to follow it"],
            }
        body = [ln for ln in (out or "").splitlines() if ln.strip()]
        given = [ln for ln in cmdline.splitlines() if ln.strip()]
        return {
            "kind": "exit",
            "code": int(code or 0),
            "lines": len(body),
            "tail": body[-6:],
            "lines_in": max(1, len(given)),
            "command": cmdline,
        }

    def _run_bang(self, text: str) -> None:
        """A shell line from the composer: `!cmd` runs and gives the model a
        turn to read it, `!!cmd` runs and is recorded for its next turn."""
        render.user_line(text, self.t, self.timestamps)
        if text.startswith("!!"):
            self.shell(text[2:])
        else:
            self.shell(text[1:], wake=True)

    def shell(self, cmdline: str, wake: bool = False) -> None:
        """!cmd: you run a program yourself, and the model gets to see it."""
        t, R = self.t, render
        if not cmdline.strip():
            return
        out, note = "", ""
        try:
            import subprocess as sp

            from yvsai.core.shellkb import SHELL
            from yvsai.tools.builtin import run_interruptible

            # sudo has no terminal here either, so it is rewritten
            # to ask graphically, with -k first so the credential
            # lasts one command.
            from yvsai.tools import sudo as sudo_mod

            line, extra_env = sudo_mod.rewrite_line(cmdline)
            # Through bash, like the model's tool, and not
            # shlex.split.
            if extra_env:
                # A privileged command never fails on the
                # clock.
                from yvsai.tools.builtin import run_or_detach

                out, code, job = run_or_detach(
                    line, timeout=120, env_extra=extra_env
                )
                if job is not None:
                    R.ok(
                        f"still running — job {job.id}, /jobs {job.id} to "
                        f"follow it",
                        t,
                    )
                    note = f" (job {job.id})"
                elif code:
                    note = f" (exited {code})"
                R.tool_block(
                    "Shell",
                    cmdline,
                    self._shell_summary(out) + out,
                    t,
                    ok=job is not None or not code,
                    max_lines=3,
                    view=self._shell_view(cmdline, out, code, job),
                )
                R.open_last_call()
                out = out or ""
            else:
                r = run_interruptible(
                    [SHELL, "-c", line], timeout=120, env=extra_env
                )
                out = r.stdout or ""
                if r.returncode:
                    note = f" (exited {r.returncode})"
                # Through the same chrome as a tool call.
                # tool_block treats the first line as a
                # summary, so shell output gets one
                R.tool_block(
                    "Shell",
                    cmdline,
                    self._shell_summary(out) + out,
                    t,
                    ok=not r.returncode,
                    max_lines=3,
                    view=self._shell_view(cmdline, out, r.returncode),
                )
                R.open_last_call()
        except FileNotFoundError:
            # bash is what is missing now, not the program named on
            # the line
            out = "no shell to run it with"
            R.tool_block("Shell", cmdline, out, t, ok=False, max_lines=3)
        except sp.TimeoutExpired:
            out = "timed out after 120s"
            R.tool_block("Shell", cmdline, out, t, ok=False, max_lines=3)
        except Exception as e:  # noqa: BLE001
            out = f"{type(e).__name__}: {e}"
            R.tool_block("Shell", cmdline, out, t, ok=False, max_lines=3)

        # What the MODEL gets is bounded separately and more generously
        # than what is shown: you can re-open the fold on screen, it
        # cannot.
        body = out.strip()
        lines_ = body.split("\n")
        if len(lines_) > 40 or len(body) > 2000:
            body = "\n".join(lines_[:30])[:2000] + "\n…[truncated]…"
        self._remember_turn(
            Message("user", shell_note(cmdline, note, body, wake))
        )
        trace.event(
            "user_shell", command=cmdline, exit=note.strip(), output=body[:300]
        )
        if wake:
            # !!: the output is already in history, so there is
            # nothing to send; the model just needs a turn in which
            # to read it.
            self.reply_to_history()

    def _make_activity(self, label: str):
        """The terminal's indicator."""
        if self._activity is None and self.screen is not None:
            sp = adapters.SpinnerActivity(render.Spinner(self.t, label))
            sp.start()
            return sp, True
        return super()._make_activity(label)

    def send(self, text: str, telegram: bool = False, voice=None) -> None:
        """One user turn."""
        from yvsai.core import plugin_hooks

        self._plugins_wait()
        if plugin_hooks.prompt_refused(self, text):
            typed = getattr(self, "_typed_line", None)
            if typed and not telegram:
                self._give_back(typed)
            return
        self._turn_stats = None
        # Anything the phone added to this same conversation, before
        # the request rather than after it.
        if arrived := shared.sync(self):
            render.info(
                f"({arrived} message(s) arrived from another device)", self.t
            )
        if pending := permissions.approvals.take_deferred_news():
            render.warn(
                f"{pending} approval question(s) were deferred while "
                f"nobody was here — /deferred to see them",
                self.t,
            )
        # Anything a subagent reported since the last turn goes in
        # first, so it is context for this message rather than an
        # answer to it.
        for report in parent.take_reports(self):
            self._remember_turn(Message("user", report))
        if not telegram:
            background.check_unheard(self)
            self._drain_update_rows()
            self._drain_limit_rows()
            self._drain_issue_rows()
            from yvsai.commands import feedback as _feedback

            _feedback.drain_rows(self)
            from yvsai.core.doctor import auto as _doctor_auto

            _doctor_auto.drain(self)
            # What this repository suggests, at the first typed
            # turn in the project, and an update that changes what
            # a plugin runs, waiting for its card
            _plugin_cards(self)
        from yvsai.core import livereload

        livereload.check(self)
        from yvsai.tools import agent as agent_tool

        try:
            agent_tool.retype()
        except Exception:  # noqa: BLE001
            pass
        # Asked to be asked.
        if ask_mod.wants_questions(text):
            self._remember_turn(Message("user", ask_mod.ask_note()))
        began = tgglue.turn_start(
            self,
            telegram,
            None if telegram else getattr(self, "_typed_line", None),
        )
        try:
            # Once.
            if self._send(text, telegram=telegram, voice=voice):
                self._send(text, append=False, telegram=telegram, voice=voice)
        finally:
            try:
                tgglue.turn_end(self, began, telegram)
            except Exception:  # noqa: BLE001
                pass
            # Flush here as well as after each tool block
            self._flush_lessons()
            # Off the turn, after the reply has landed. The user is
            # reading it, not waiting for the conversation to be
            # named.
            try:
                self.maybe_title()
            except Exception:  # noqa: BLE001
                pass
            acc = getattr(self, "_turn_stats", None)
            if acc is not None:
                render.turn_footer(self.t, acc)
            if acc is not None:
                self._last_stats = acc
            self._turn_stats = None
            # When this session stopped working, which is when the
            # window a change can land in unobserved opens.
            self._turn_settled()
            self._hook_turn_end()
            # A plan's window past 80% or 95%: what the last
            # reading found is drawn here, the turn being over
            self._limits_after_turn()

    def _turn_settled(self) -> None:
        """When this session stopped working, and the world as it stands now:
        the baseline the NEXT turn compares against."""
        self._turn_ended_at = _time.time()
        try:
            worldwatch.settle(
                self,
                os.getcwd(),
                getattr(self, "_session_uuid", "") or "anon",
            )
        except Exception:  # noqa: BLE001
            pass

    def reply_to_history(self) -> None:
        """Take a turn on what is already in the conversation."""
        try:
            self._send("", append=False)
        finally:
            Repl._turn_settled(self)

    def _commands_by_meaning(self, typed: str) -> list[str]:
        """`commands.suggest_by_meaning` over the commands corpus for a typed
        line no spelling was near."""
        svc = getattr(self, "embeddings", None)
        if svc is None or not svc.active or not svc.embedder.running:
            return []
        try:
            if "commands" not in svc._corpora:
                svc.want("commands", commands.command_texts())
            qvec = svc.embedder.query(typed)
            found = commands.suggest_by_meaning(svc.rank_corpus, qvec)
            if found:
                trace.event("command_suggest", typed=typed[:60], found=found)
            return found
        except Exception:  # noqa: BLE001
            return []

    def _report_row(self, row: dict) -> None:
        """Draw a child's report as its own row, the report behind it."""
        from yvsai.core import agents as _ag

        try:
            meta = row.get("meta") or {}
            spec = _ag.read_spec(str(row.get("from", "")))
            who = (
                spec.name
                if spec is not None and spec.name
                else str(row.get("from", ""))[:8]
            )
            render.report_row(
                who,
                str(meta.get("status") or ""),
                str(row.get("text", "")).strip(),
                getattr(self, "t", None),
                meta=meta,
            )
        except Exception:  # noqa: BLE001
            pass

    def _phone_event(self, ev: str, **fields) -> None:
        """A step of the turn, sent to the phone daemon for the live line
        (`telegram.glue.progress`)."""
        try:
            tgglue.progress(self, ev, **fields)
        except Exception:  # noqa: BLE001
            pass

    def _hook(self, event: str, **fields) -> str | None:
        """Fire whatever hooks.json binds to `event`."""
        alone = getattr(self, "_print_run", False) or getattr(
            self, "_phone_session", False
        )
        if alone and event != "approval":
            return None
        try:
            if self._can_play is None:
                self._can_play = sound.find_player() is not None
            cfg = hooks.active(self._hooks, self.settings, self._can_play)
            return hooks.fire(event, cfg, fields)
        except Exception as e:  # noqa: BLE001
            trace.event("hook_error", hook_event=event, error=str(e))
            return None

    def ask_questions(self, qs, timeout):
        """ask_user's door, so the chime has one place to live."""
        self._hook("ask", count=len(qs))
        # And a plugin's Notification hooks after the user's, for the
        # approval card's reason.
        from yvsai.core import plugin_hooks

        plugin_hooks.notify(
            self,
            message="yvsai has a question for you",
            notification_type="elicitation_dialog",
        )
        try:
            return tgglue.ask_hook(self, qs, timeout)
        finally:
            self._touched()

    def _touched(self) -> None:
        """Mark you as present, because you just answered something."""
        self._last_activity = _time.time()

    def _hook_turn_end(self) -> None:
        """The finished-turn chime, if the turn was long enough to want one."""
        after = self.settings.get("sound_after", 10)
        last = getattr(self, "_last_activity", 0.0)
        if hooks.turn_end_due(_time.time(), last, after):
            self._hook("turn_end", idle=round(_time.time() - last, 1))
        if getattr(self, "cron", None) is not None:
            try:
                self.cron.start()
            except Exception:  # noqa: BLE001
                pass

    def _terminal_idle_seconds(self) -> float:
        import time as _t

        return max(0.0, _t.time() - getattr(self, "_last_activity", _t.time()))

    # ---------------------------------------------------------------- boot

    def take_pasted_image(self, data: bytes) -> int:
        """Save clipboard bytes and return the marker number they get."""
        from yvsai.core import imaging

        try:
            self.pasted_images.append(imaging.save_bytes(data))
        except OSError:
            return 0
        return len(self.pasted_images)

    def maybe_title(self, force: bool = False) -> str | None:
        """Have the model name this conversation, off the turn."""
        if self._session_id is None or self.client is None:
            return
        n = len(self.history)
        if force:
            if self._titles_written == store.PINNED:
                try:
                    db().unname(self._session_id)
                except Exception:  # noqa: BLE001
                    pass
            self._titles_written = max(self._titles_written, 0)
        elif not store.title_due(n, self._titles_written):
            return
        # The conversation's head goes to the session's own endpoint.
        if getattr(self, "_screened", False):
            from yvsai.core.screen import consent

            if not consent.may_send(True, self._hosted()):
                return
        self._titles_written += 1
        said = [
            m
            for m in self.history
            if m.role in ("user", "assistant") and isinstance(m.content, str)
        ]
        said = said[-12:] if force else said[:12]
        if not said:
            return
        ask = (
            _title_ask()
            + "\n"
            + "\n".join(
                provenance.row(m.role, m.content, at=m.at, cap=400)
                for m in said
            )
        )

        def work() -> str | None:
            from yvsai.core import reasoning as _rz

            try:
                out, _stats, _calls = self.client.stream_chat(
                    [Message("user", ask)],
                    # The chat path, not the native one:
                    # /completion is llama.cpp's and a
                    # hosted endpoint does not have it.
                    prov.chat_settings(
                        _rz.side_call(self.settings, 700, temperature=0.3),
                        self.remote,
                    ),
                    tools=None,
                    kind="title",
                )
            except Exception:  # noqa: BLE001
                return None
            title = store.clean_written_title(out or "")
            if title:
                try:
                    db().set_title(self._session_id, title)
                except Exception:  # noqa: BLE001
                    pass
                self._titled(title)
                roster.note_doing(title=title)
            return title or None

        if force:
            return work()
        threading.Thread(target=work, name="title", daemon=True).start()
        return None

    def paint_banner(self, record: bool = True) -> None:
        """The opening screen."""
        if getattr(self, "_print_run", False) or getattr(
            self, "_phone_session", False
        ):
            banner.release_held(self)
            return
        banner.paint(self, record)

    def repaint_banner(self) -> bool:
        """Redraw the banner in place, in the new skin."""
        return banner.repaint(self)

    def _register_security_tools(self) -> None:
        """`security_dismiss`, the terminal's and nobody else's."""
        if self._print_run:
            return
        from yvsai.tools.security import SECURITY_TOOLS

        for tl in SECURITY_TOOLS:
            registry.add_tool(tl)

    def _register_builtin_tools(self) -> None:
        """Every tool the model always has, in one place."""
        # tools on by default; the approval gate is what keeps this
        # safe
        from yvsai.tools.builtin import BUILTIN_TOOLS

        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
        # Memory tools, when memory is available. All six ride the
        # parent's writer set; a child keeps propose-only
        # (suggest_memory).
        if self.pages_mem is not None:
            from yvsai.tools.pages_tools import (
                read_tools as _pages_read,
                write_tools as _pages_write,
            )

            for tl in _pages_write(self.pages_mem):
                registry.add_tool(tl)
            for tl in _pages_read(self.pages_mem):
                registry.add_tool(tl)
        # Who else is in this directory, and how to say something to
        # one of them. Registered for a child as well.
        from yvsai.tools.roster_tool import ROSTER_TOOLS

        for tl in ROSTER_TOOLS:
            registry.add_tool(tl)
        from yvsai.tools.todo import TodoTool

        registry.add_tool(TodoTool(self.todo))
        # Scheduling. Registered here and NOT in a fired run. A tool
        # that is not offered is one the model cannot get wrong.
        from yvsai.tools.cron import CRON_TOOLS
        from yvsai.tools import cron as _cron_tools

        _cron_tools.on_change = _partial(background.cron_changed, self)
        # The keep card for a task past its seven days: the user's own
        # `/cron keep`, offered where they are, phone included.
        _cron_tools.keep_hook = self.approval_prompt
        _cron_tools.stop_hook = self._interrupt.is_set
        for tl in CRON_TOOLS:
            registry.add_tool(tl)
        # Only the main conversation asks: a subagent has no terminal,
        # and routing its question to the parent would be one model
        # answering for the user.
        from yvsai.tools.ask import ask_tools

        for tl in ask_tools(0):
            registry.add_tool(tl)
        from yvsai.tools.goal import GOAL_TOOLS, GoalTool as _Goal

        _Goal.scope_hook = staticmethod(lambda: self._goal_scope())
        _Goal.session_hook = staticmethod(lambda: self)
        for tl in GOAL_TOOLS:
            registry.add_tool(tl)
        from yvsai.tools.view_media import MEDIA_TOOLS
        from yvsai.tools.view_media import ViewMedia as _ViewMedia

        # Registered here rather than in BUILTIN_TOOLS. Before
        # install_approval_hook so the gate reaches it.
        for tl in MEDIA_TOOLS:
            registry.add_tool(tl)
        _ViewMedia.media_hook = self._view_media
        # The keys an MCP server needs are typed here, masked, after
        # the yes
        from yvsai.tools.mcp_tools import McpInstall, McpLogin

        McpInstall.secret_hook = staticmethod(self._screen_secret)
        # A sign-in is the user's, in their browser: the terminal shows
        # the link, offers the paste and asks a client id.
        McpLogin.browser_hook = staticmethod(self._signin_browser)
        McpLogin.paste_hook = staticmethod(self._signin_paste)
        McpLogin.client_hook = staticmethod(self._signin_client)
        from yvsai.mcp.manager import manager as _mcp

        _mcp.login_tool = True
        # A server's question for the user (`mcp/elicit.py`) goes on
        # the question card, through the door `ask_user` uses and only
        # where there is a card
        _mcp.card_hook = self._server_asks if self.screen is not None else None
        self._register_security_tools()
        # `doctor`: parked; a child registers it in `core/child.py`.
        from yvsai.tools.doctor_tool import DOCTOR_TOOLS

        for tl in DOCTOR_TOOLS:
            registry.add_tool(tl)
        # `transcribe`: parked, and only where a speech engine is
        # installed (`tools/voice_tool.py`); a child registers it too.
        from yvsai.tools.voice_tool import voice_tools

        for tl in voice_tools(self._setting):
            registry.add_tool(tl)
        # `lsp`: offered while an enabled plugin brings a language
        # server; asked again when the plugin check settles
        # (`_plugins_settled`).
        from yvsai.core.lsp import servers as _lsp

        _lsp.sync_tool()
        import sys as _sys

        # The private screen is X and a Linux kernel fence, so its
        # tools exist on Linux and nowhere else.
        if _sys.platform == "linux":
            from yvsai.tools.screen import SCREEN_TOOLS, _ScreenTool

            for tl in SCREEN_TOOLS:
                registry.add_tool(tl)
            _ScreenTool.picture_hook = self._screen_picture
            _ScreenTool.mark_hook = self._mark_screened
            _ScreenTool.hosted_hook = staticmethod(
                lambda: self.remote is not None
            )
            # The masked prompt for `screen_act`'s ask_password: a
            # bound method, so a test can drive the body and not
            # grep it.
            _ScreenTool.secret_hook = staticmethod(self._screen_secret)
            # How a screen killed for Esc says so: from the
            # escalation's timer thread, so through the UI thread
            # like any other notice.
            from yvsai.core.screen import private as _private

            _private.said = lambda text: self._schedule(
                lambda: render.warn(text, self.t)
            )
            from yvsai.core.screen import watch as _watch

            if not self._print_run and not self._phone_session:
                _watch.auto = self._watch_default
        # Recall reads other conversations, and one that looked at an
        # unfenced screen is read only where this one may hold it
        from yvsai.tools.recall import SessionSearch

        SessionSearch.mark_hook = self._mark_screened
        SessionSearch.hosted_hook = self._hosted
        SessionSearch.here_hook = staticmethod(lambda: self._session_id)
        # A page's source may be another project's session; this
        # store's index says which messages a live page cites.
        SessionSearch.cited_hook = staticmethod(
            lambda sid, seq: bool(
                getattr(self, "pages_mem", None)
                and self.pages_mem.index.cited(sid, seq)
            )
        )
        from yvsai.tools.project_doc import project_doc_tools

        # Only when the repo actually ships one.
        for tl in project_doc_tools():
            registry.add_tool(tl)
        from yvsai.tools.scratch import SCRATCH_TOOLS

        # The main conversation gets a scratchpad too, not children
        # only
        for tl in SCRATCH_TOOLS:
            registry.add_tool(tl)
        from yvsai.tools.plan import PLAN_TOOLS
        from yvsai.tools.plan import AskForApproval as _AskApproval

        # Registered always, not only in plan mode.
        for tl in PLAN_TOOLS:
            registry.add_tool(tl)
        # approval_hook is wired by install_approval_hook below, like
        # every other tool that asks. Only the panel needs pointing
        # back here.
        _AskApproval.show_hook = self._show_artifact
        # The ask hook, not the approval hook. Assigned on the class
        # and read off type(...).__dict__ there, the dance ask.py
        # already documents.
        _AskApproval.ask_hook = (
            _partial(tgglue.ask_hook, self)
            if self.screen is not None
            else None
        )
        # The advisor: the hook is always set so it is ready, but the
        # tool is offered only when the user has turned it on
        from yvsai.tools.advisor import AdvisorTool as _Advisor

        _Advisor.advisor_hook = staticmethod(self._advisor)
        # Offered only while the setting is on.
        if self._advisor_on():
            registry.add_tool(_Advisor())

    def boot(self) -> None:
        t, R = self.t, render
        # Boot ends by painting the banner, and the banner already
        # names the provider it settled on.
        self._booting = True

        # One root, created before anything reads from it.
        paths.ensure()
        # Bound the history.
        try:
            db().prune(200)
        except Exception:  # noqa: BLE001
            pass
        # And the security review's snapshot trees past two days, on a
        # thread of their own (`deliver.at_boot`).
        deliver.at_boot()
        moved = paths.migrate()
        regrouped = paths.move_agent_folders()
        n_legacy = store.import_legacy_conversations()

        # The endpoint chosen last time, decided here because the
        # readout below depends on it and the exit restores it.
        active = prov.providers.current()
        restore = should_restore_provider(
            active, bool(active and active.key())
        )

        cuda_ok_, why = cuda_ok()
        self.models = models_mod.discover()
        # A hosted provider needs no llama-server and no local .gguf.
        for line in local_warnings(
            find_binary() is not None, len(self.models), restore
        ):
            self._boot_say(R.warn, line, held=True)

        self._gpu_line = banner.describe_gpu(self, cuda_ok_)

        for said in store.migrations_applied():
            self._boot_say(R.warn, f"settings: {said}", held=True)
        if note := permissions.mode_note(permissions.approvals.session_mode):
            self._boot_say(R.warn, note, held=True)
        self._hooks, hook_notes = hooks.load(paths.hooks_file())
        for said in hook_notes:
            self._boot_say(R.warn, said, held=True)
        from yvsai.tools import rows as _rows

        home = _rows.home(str(paths.home()))
        if moved:
            n = len(moved)
            self._boot_say(
                *_held_row(
                    "Moved",
                    f"{n} item{'' if n == 1 else 's'} into {home}",
                    tail="originals kept",
                    mark="✦",
                    lines=[f"{m} → {paths.home()}" for m in moved],
                ),
                held=True,
            )
        if regrouped:
            types = _rows.home(str(paths.agent_types_dir()))
            self._boot_say(
                *_held_row(
                    "Moved",
                    f"your agent types into {types}",
                    mark="✦",
                    lines=regrouped,
                ),
                held=True,
            )
        if seeded := _seed_row():
            self._boot_say(*seeded, held=True)
        from yvsai.store import agent_types as _agent_types

        if bad := _agent_types.problems():
            self._boot_say(
                *_lines_row("Agents", "agent type file", "not read", bad),
                held=True,
            )
        from yvsai.store.plugins import loaders as _plugin_loaders
        from yvsai.store.plugins import store as _plugin_store

        if not _plugin_store.owed():
            gone = _plugin_loaders.altered_lines(paths.current_scope())
            if gone:
                self._boot_say(*_altered_row(gone), held=True)
        # A theme file that cannot be in force as written, for the same
        # reason: it is named, with why, and its base is what is on
        # screen.
        if bad := list(getattr(self, "_theme_problems", ())):
            self._boot_say(*_theme_row(bad), held=True)
        # The repo-local tier is gone; a store left from it is no
        # longer read.
        if orphan := paths.orphaned_repo_store():
            self._boot_say(
                *_held_row(
                    "Store",
                    str(orphan),
                    path=True,
                    tail="old, no longer read",
                    lines=[
                        f"an old repo-local store at {orphan}",
                        f"history and settings live under {paths.home()}",
                    ],
                ),
                held=True,
            )
        if n_legacy:
            self._boot_say(
                R.ok,
                f"imported {n_legacy} saved conversation(s) into the database",
                held=True,
            )
        if not cuda_ok_:
            # Why is the row: it names what to install, and the
            # fold would hide the one thing to act on.
            self._boot_say(
                *_held_row("CUDA", str(why), tail="runs on the CPU"),
                held=True,
            )

        self._register_builtin_tools()
        self.refresh_mcp_tools()
        # The clock over the scheduled tools. The announcement is a
        # main-thread drain rather than a push.
        from yvsai.core.cron.tick import Ticker as _Ticker

        self.cron = _Ticker(
            announce=lambda *a, **kw: self._schedule(
                lambda: background.check_cron(self)
            ),
            started=lambda: roster.started(roster.mine()),
        )
        if not self._print_run and not self._phone_session:
            self.cron.start()
        # Last thing boot does that a hook could care about: the config
        # is read, the tools are registered, the provider is restored.
        # Nothing here may block.
        self._hook("session_start")
        self._seed_used_models()  # the inventory's floor
        registry.tools_enabled = True
        self.install_approval_hook()
        from yvsai.tools.builtin import Command as _Command

        _Command.progress_hook = _partial(background.bash_progress, self)
        from yvsai.tools.ask import AskUser as _Ask

        # Left None when there is no screen, which the tool answers
        # rather than hangs on
        _Ask.ask_hook = (
            self.ask_questions
            if self.screen is not None or self._phone_session
            else None
        )
        import uuid as _uuid

        # A phone session is handed the uuid the phone daemon keys its
        # conversation by (`_boot_uuid`)
        self._session_uuid = (
            getattr(self, "_boot_uuid", "") or _uuid.uuid4().hex
        )
        paths.set_current_session(self._session_uuid)
        try:
            # The handler first, because the row ADVERTISES it and
            # a row claiming a wake it cannot take is a kill.
            # `install_wake` returns what actually happened.
            if not self._print_run:
                woke = background.install_wake(self)
                roster.register(
                    cwd=os.getcwd(),
                    uuid=self._session_uuid,
                    wake="usr1" if woke else "",
                )
        except Exception:  # noqa: BLE001
            pass
        from yvsai.core import plugin_hooks
        from yvsai.store.plugins import store as _plugin_store

        if not _plugin_store.owed():
            plugin_hooks.session_start(self, "startup")
        self._start_mcp()
        parent.start_team(self)

        # The endpoint chosen last time, before falling back to a local
        # model; decided at the top, where the readout needed it.
        if restore:
            self.activate_provider(active)
            self.paint_banner()
            self._first_run_setup()
            background.peek_unheard(self)
            return

        if self.srv.adopt_running(int(self.settings.get("port", 8080))):
            self.client = ChatClient(f"{self.srv.base_url()}/v1")
            mid = self.client.model_id() or ""
            # adopt the matching Model so the status bar is not
            # left blank
            self.model = next((m for m in self.models if m.name == mid), None)
            self._boot_say(
                R.ok,
                f"adopted running server · {mid or self.srv.base_url()}",
                held=True,
            )
            self.paint_banner()
            self._first_run_setup()
            background.peek_unheard(self)
            return

        # Nothing is loaded.
        last = str(self.settings.get("_last_model") or "")
        if line := models_readout([m.name for m in self.models], last):
            self._boot_say(R.info, line, held=True)
        self.paint_banner()
        self._first_run_setup()
        background.peek_unheard(self)

    def _first_run_setup(self) -> None:
        """Once per home: what this machine is missing, and the offer."""
        if self.screen is None:
            return
        t, R = self.t, render
        try:
            from yvsai.core import deps
        except Exception:  # noqa: BLE001
            return
        try:
            if deps.setup_done():
                return
            gone = deps.missing()
            deps.mark_setup()
            if not gone:
                return
            names = ", ".join(n.key for n in gone[:4])
            more = f" and {len(gone) - 4} more" if len(gone) > 4 else ""
            R.warn(f"{len(gone)} helpers missing: {names}{more}", t)
            R.info("/deps to read what each one is for · /deps install", t)
        except Exception:  # noqa: BLE001
            return

    def _agent_pages(self) -> None:
        """Announce the memory pages agents of this tree saved: one rail row
        each, drawn on the UI thread, and a trace row."""
        import threading

        from yvsai.core import agent_memory, agents as _ag

        me = _ag.me()
        if me is None:
            return
        lock = self.__dict__.setdefault("_agent_pages_lock", threading.Lock())
        with lock:
            told = self.__dict__.setdefault("_agent_pages_told", {})
            rows = agent_memory.take_new(
                me.id, told, since=float(getattr(self, "_started_at", 0) or 0)
            )
        if rows:
            self._schedule(lambda: agent_memory.announce(self, rows))

    def _agents_ticked(self, force: bool = False) -> None:
        """The agent watcher's pass: the board, if it is up, reads again (at
        most once a second, or now when forced)."""
        from yvsai.ui import board

        board.tick(self.screen, force=force)
        self._side_refresh(throttle=True)

    def watch_jobs(self) -> None:
        """Start the job watcher."""
        background.watch_jobs(self)

    def _on_interrupt(self) -> None:
        """Esc."""
        self._interrupt.set()
        trace.event("interrupt")
        # A loop pauses on the FIRST press and nothing here does it
        if self.client is not None:
            try:
                self.client.abort()
            except Exception:  # noqa: BLE001
                pass
        try:
            from yvsai.tools.agent import AgentWait
            from yvsai.tools.builtin import Command, abort_walks

            Command.abort_running()
            # Esc ends a wait the way it ends a command: the
            # children run on, and their reports arrive as
            # messages.
            AgentWait.abort()
            fetching.abort_live()
            # And a search: the walk stops at its next file and the
            # rg it may be waiting on is killed.
            abort_walks()
            from yvsai.mcp.transport import Transport

            Transport.abort_inflight()
            # And an MCP install's download
            from yvsai.mcp import install as mcp_install

            mcp_install.abort()
            # And a sign-in waiting on the user's browser, or
            # parked in a request to its authorization server.
            from yvsai.mcp import oauth

            oauth.abort()
            # And a question to a plugin's language server, or the
            # wait for its word on an edit; the server itself runs
            # on.
            from yvsai.core.lsp import servers as lsp_servers

            lsp_servers.abort()
            # And a plugin workflow: Node and every agent it
            # started.
            from yvsai.core import workflow

            workflow.abort()
        except Exception:  # noqa: BLE001
            pass
        try:
            from yvsai.core.voice import client as voice_client
            from yvsai.core.voice import install as voice_install

            voice_install.abort()
            voice_client.abort()
        except Exception:  # noqa: BLE001
            pass
        try:
            from yvsai.core.screen import private

            private.abort()
        except Exception:  # noqa: BLE001
            pass
        # And a plugin's hook running now. Its own try, as the
        # screen's.
        try:
            from yvsai.core import plugin_hooks

            plugin_hooks.abort(self._interrupt)
        except Exception:  # noqa: BLE001
            pass
        try:
            from yvsai.core.security import deliver as security

            security.abort()
        except Exception:  # noqa: BLE001
            pass
        try:
            from yvsai.core.doctor import providers as doctor_providers

            doctor_providers.abort()
        except Exception:  # noqa: BLE001
            pass
        if self._activity is not None:
            try:
                from yvsai.core import plugin_hooks

                plugin_hooks.interrupted(
                    self, getattr(self, "_turn_started", "")
                )
            except Exception:  # noqa: BLE001
                pass

    # -- telegram bridge ---------------------------------------------------

    _TG_IMAGE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")

    # A voice/audio transcriber, wired by the Moonshine work; None until
    # then.
    transcribe_hook = None

    @staticmethod
    def _echoes(text: str) -> bool:
        """Does this line earn a timestamped card in the transcript?"""
        c = commands.named(text)
        if commands.opens_dialog(text):
            return False
        if commands.is_switch(text):
            return False
        return c is None or not c.view

    def _run_live(self, text: str) -> None:
        """A `live` command, run beside a turn rather than after it."""
        self._run_command(text, telegram=None)

    def _run_command(self, text: str, telegram: bool | None = False) -> bool:
        """Run a command line, typed or a dialog's, and leave what it owes."""
        steps = getattr(self, "_steps", None)
        step = steps is not None and steps.take(text)
        if not step and self._echoes(text):
            render.user_line(text, self.t, self.timestamps)
        mark = self.transcript.mark()
        shown_before = getattr(getattr(self, "screen", None), "_aside", None)
        got: list = []
        went_on = True
        # A command from the phone never opens a dialog: it would take
        # the terminal's keyboard from whoever is at it, for a list the
        # phone cannot see.
        guard = telegram is not None
        if guard:
            self._no_dialog = telegram
        try:
            with changes.collecting(quiet=step) as got:
                went_on = self.cmd(text)
        finally:
            if guard:
                self._no_dialog = False
            if step:
                steps.done(text, got)
            banner.model_moved(self)
            scr = getattr(self, "screen", None)
            if scr is not None:
                scr.invalidate()
        if step:
            self._settle_steps()
            return went_on
        end = self.transcript.mark()
        said = changes.draw(self, got) if got else ""
        if went_on:
            self._record_command(text, mark, said=said, end=end)
        if telegram:
            try:
                body = _command_text(self.transcript, mark, end, whole=True)
                if said:
                    body = f"{body}\n{said}" if body else said
                aside = getattr(getattr(self, "screen", None), "_aside", None)
                if aside is not None and aside is not shown_before:
                    rows = "\n".join(str(r) for r in aside.get("lines") or ())
                    body = f"{body}\n{rows}" if body else rows
                tgglue.command_said(self, text, body)
            except Exception:  # noqa: BLE001
                pass
        return went_on

    def _dialog_line(self, line: str) -> None:
        """A dialog is about to send `line`."""
        if commands.is_switch(line):
            self._steps.sent(line)

    def _dialog_closed(self) -> None:
        """A dialog closed, by whatever route: what it changed is owed."""
        self._settle_steps()

    def _settle_steps(self) -> None:
        """Draw and tell a dialog's net change, once it is owed."""
        steps = getattr(self, "_steps", None)
        if steps is None:
            return
        dlg = getattr(getattr(self, "screen", None), "dialog", None)
        net = steps.settle(bool(dlg is not None and dlg.is_open))
        if not net:
            return
        changes.draw(self, net)
        for c in net:
            mark = self.transcript.mark()
            self._record_command(c.line, mark, said=c.said(), end=mark)

    def _queue_view(self) -> list[tuple[str, bool]]:
        """What the block above the composer shows of the queue: each line
        typed during the turn, and whether it waits for the turn's end."""
        steps = getattr(self, "_steps", None)
        items = [
            q
            for q in list(self._queued)
            if steps is None or not steps.waiting(q)
        ]
        now, later = split_queued(items)
        return [(q, False) for q in now] + [(q, True) for q in later]

    def _unqueue(self) -> str:
        """↑ on an empty composer: the queue's plain messages, joined, out of
        the queue and back to edit; where there are none, the last command."""
        steps = getattr(self, "_steps", None)
        items, self._queued = self._queued, []

        def step(q: str) -> bool:
            return steps is not None and steps.waiting(q)

        plain = [
            q
            for q in items
            if not step(q) and not q.strip().startswith(("/", "!"))
        ]
        if plain:
            keep = [q for q in items if q not in plain or step(q)]
            taken = "\n".join(plain)
        else:
            mine = [i for i, q in enumerate(items) if not step(q)]
            if not mine:
                self._queued[:0] = items
                return ""
            taken = items[mine[-1]]
            keep = items[: mine[-1]] + items[mine[-1] + 1 :]
        self._queued[:0] = keep
        return taken

    def _queue_next(self) -> str | None:
        """What the end of a turn sends from the queue: the plain messages at
        its head as one message, as a step's delivery joins them, else the
        first line; None with nothing queued."""
        if not self._queued:
            return None
        items, self._queued = self._queued, []
        now, later = split_queued(items)
        if len(now) > 1:
            first, rest = "\n".join(now), later
        else:
            first, rest = items[0], items[1:]
        self._queued[:0] = rest
        return first

    def _submit(  # noqa: C901
        self, text: str, telegram: bool = False, echo: bool = True
    ) -> None:
        """Called on the UI thread when you press enter."""
        # A real typed line marks you present. Not a phone turn (you
        # are not at this terminal) and not a synthetic wake (\x00loop,
        # \x00jobs).
        if not telegram and not text.startswith("\x00"):
            self._last_activity = _time.time()
            worker = getattr(self, "_worker", None)
            flush = getattr(self, "_flush_cycle", None)
            if flush is not None and not (worker and worker.is_alive()):
                flush()
        if not text.startswith("\x00"):
            deliver.typed(self)
        if not echo:
            self._unechoed.add(text)
        # /qq is the ONE input that bypasses the queue below.
        # Everything else typed mid-turn queues; this is the single
        # documented exception to that rule.
        if text.startswith("/qq ") or text == "/qq":
            arg = text[3:].strip()
            if not arg and not telegram:
                # Bare, the command decides (`cmd_qq`): the
                # question field where no dialog is up, the
                # last answer where the field's own row sent
                # it.
                commands.get("qq").handler(self, "")
                return
            threading.Thread(target=lambda: self._qq(arg), daemon=True).start()
            return
        if self._worker and self._worker.is_alive():
            live = None if telegram else commands.named(text)
            if live is not None and commands.runs_live(text):
                # A view or a switch runs now, the way /qq
                # does: asking what the context holds, or
                # turning yolo off, is not a turn and has no
                # business waiting for one.
                threading.Thread(
                    target=lambda: self._run_live(text), daemon=True
                ).start()
                return
            if telegram:
                self._tg_inbox.append(text)
                render.console().print(
                    f"  [{self.t.muted}]queued ({len(self._tg_inbox)}) from "
                    f"your phone — sends at the next step[/]",
                    no_wrap=True,
                    overflow="ignore",
                    crop=True,
                )
                return
            self._queued.append(text)
            if getattr(self, "screen", None) is not None:
                self.screen.invalidate()
            return
        self._interrupt.clear()
        fetching.resume()
        # The screen's stop, beside it and for its reason.
        try:
            from yvsai.core.screen import private

            private.resume()
        except Exception:  # noqa: BLE001
            pass
        # And speech's, for the same reason.
        try:
            from yvsai.core.voice import client as voice_client
            from yvsai.core.voice import install as voice_install

            voice_install.resume()
            voice_client.resume()
        except Exception:  # noqa: BLE001
            pass
        try:
            from yvsai.mcp.transport import Transport
            from yvsai.tools.builtin import resume_walks

            Transport.resume_all()
            resume_walks()
        except Exception:  # noqa: BLE001
            pass
        # The doctor's, for the same reason.
        try:
            from yvsai.core.doctor import providers as doctor_providers

            doctor_providers.resume()
        except Exception:  # noqa: BLE001
            pass
        trace.event("submit", text=text)
        # ONE indicator for the whole turn, tools included.
        label = ""
        if text.startswith("/"):
            label = (text[1:].split() or ["command"])[0]
        elif text.startswith("!"):
            label = "shell"
        self._activity = render.Spinner(self.t, label)
        self._activity.start()

        def work() -> None:
            try:
                # Every line waits for the plugin check after
                # the first frame and what follows it
                self._plugins_wait()
                if text == "\x00jobs":
                    self.reply_to_history()
                elif text == deliver.WAKE:
                    deliver.wake(self)
                elif text == "\x00agents":
                    # A subagent reported. send() drains
                    # the inbox at its top, so all this
                    # turn has to do is exist
                    for report in parent.take_reports(self):
                        self._remember_turn(Message("user", report))
                    self.reply_to_history()
                elif text == "\x00peer":
                    _row = roster.mine()
                    _mail = (
                        roster.take_messages(_row.name, os.getcwd())
                        if _row is not None
                        else []
                    )
                    if _mail:
                        self._remember_turn(
                            Message("user", roster.message_note(_mail))
                        )
                        self.reply_to_history()
                elif text == "\x00plan":
                    # /approve or a reasoned /reject just
                    # changed the plan state, and the
                    # command is the message
                    note = self._plan_note()
                    if note.strip():
                        self._remember_turn(Message("user", note))
                        self.reply_to_history()
                elif text == "\x00loop":
                    # One step of a running loop. Scheduled
                    # by this same worker's finally after
                    # every turn while the loop is active.
                    loopdriver.step(self)
                elif text.startswith("!"):
                    self._run_bang(text)
                elif not self._typed_skill(text) and (
                    flow := self._typed_workflow(text)
                ):
                    self._run_typed_workflow(text, flow, telegram=telegram)
                elif commands.is_command(text) and not self._typed_skill(text):
                    if not self._run_command(text, telegram=telegram):
                        self.screen.exit()
                        return
                else:
                    # `/caveman`: a skill typed by name is
                    # a turn, the line as typed, with the
                    # skill riding it (`_typed_skill`).
                    self._typed_skill_name = self._typed_skill(text) or ""
                    # A plugin's UserPromptExpansion hooks
                    # may keep the skill from being used,
                    # and then the line is not sent, as a
                    # refused UserPromptSubmit is not.
                    refused = bool(
                        self._typed_skill_name
                    ) and self._expansion_refused(text)
                    if refused:
                        self._typed_skill_name = ""
                        return
                    echoed = self._echo_user(text)
                    lp = getattr(self, "loop", None)
                    if lp is not None and lp.active and lp.paused:
                        lp.paused = False
                        lp.bounces = 0
                        loopdriver.cancel_pause_watcher(self)  # you answered
                        render.info("loop resumed", self.t)
                    try:
                        self._send_line(text, telegram=telegram, typed=echoed)
                    finally:
                        # A line a hook refused, or
                        # that met no model, never
                        # reached `_send`, which takes
                        # the name
                        self._typed_skill_name = ""
            except Exception as e:  # noqa: BLE001
                import traceback as _tb

                trace.event(
                    "error",
                    where="worker",
                    exc=f"{type(e).__name__}: {e}",
                    tb=_tb.format_exc()[-800:],
                )
                render.error(f"{type(e).__name__}: {e}", self.t)
                telemetry.failure("worker", e)
            finally:
                # Every way a turn can end passes through here,
                # which is the point
                try:
                    if close_tool_tail(self.history):
                        self._remember_turn(self.history.pop())
                except Exception:  # noqa: BLE001
                    pass
                if getattr(self, "_project_doc_pending", False):
                    self._project_doc_pending = False
                    try:
                        from yvsai.tools.project_doc import sync_project_doc

                        if sync_project_doc():
                            render.ok("project_doc is live", self.t)
                    except Exception:  # noqa: BLE001
                        pass
                if self._activity is not None:
                    self._activity.stop()
                    self._activity = None
                # Shift+Tab pressed during the turn, as one row
                # under it.
                self._flush_cycle()
                if self.screen:
                    # What the turn or the command changed,
                    # for the column: a goal set, a todo
                    # closed, a server signed in.
                    self._side_refresh()
                    self.screen.set_busy(False)
                    self.screen.invalidate()
                # Drain anything typed during the turn, a stop
                # included.
                self._worker = None
                if (nxt := self._queue_next()) is not None:
                    self._schedule(lambda: self._submit(nxt))
                elif self._tg_inbox and not self._interrupt.is_set():
                    # A phone message that arrived mid-turn
                    # becomes the next turn, carrying
                    # telegram_note.
                    nxt = self._tg_inbox.pop(0)
                    self._schedule(lambda: self._submit(nxt, telegram=True))
                elif self._plan_wake and not self._interrupt.is_set():
                    # /approve or /reject asked the model
                    # to continue. Fired here, after
                    # self._worker is cleared, for the
                    # reason the loop heartbeat is.
                    self._plan_wake = False
                    self._schedule(lambda: self._submit("\x00plan"))
                elif deliver.wants_wake(self) and not self._interrupt.is_set():
                    self._schedule(lambda: deliver.submit_wake(self))
                elif getattr(self, "loop", None) is not None and (
                    self.loop.active and not self.loop.paused
                ):
                    # The loop's heartbeat. It rides here
                    # rather than in a timer so anything
                    # you typed drains first (the branch
                    # above).
                    loopdriver.reschedule_loop(self)

        if self.screen:
            self.screen.set_busy(True)
        self._worker = threading.Thread(target=work, daemon=True)
        self._worker.start()

    def _side_refresh(self, throttle: bool = False) -> None:
        """Collect the side column's snapshot and show it."""
        side = getattr(getattr(self, "screen", None), "side", None)
        if side is None:
            return
        try:
            side.refresh(self, throttle=throttle)
        except Exception:  # noqa: BLE001
            pass

    def _setting(self, name: str, default):
        """A setting as it stands now."""
        return self.settings.get(name, default)

    def _ask_terminal(self) -> None:
        """Sets `_bg_seen` (`#RRGGBB` or None) and `_light_seen`, the time
        `light` names."""
        import os
        import sys

        from yvsai.ui import termbg

        light = self.settings.get("light", "auto")
        ground = self.settings.get("ground", "auto")
        self._bg_seen = None
        if "auto" in (light, ground):
            try:
                if sys.stdin.isatty() and sys.stdout.isatty():
                    self._bg_seen = termbg.ask(sys.stdin.fileno())
            except (AttributeError, OSError, ValueError):
                self._bg_seen = None
        self._light_seen = termbg.resolve(
            light, os.environ, None, reported=self._bg_seen
        )

    def run(self) -> None:
        """Full-screen: transcript pane on top, docked composer below."""
        hist = paths.history_file()
        hist.parent.mkdir(parents=True, exist_ok=True)
        # Telemetry's level, read live off the settings. Before boot,
        # so a boot that fails is reported.
        telemetry.install(lambda: self._setting("telemetry", "all"))
        telemetry.watch_threads()
        # A plugin's monitors run in a terminal and nowhere else
        from yvsai.core import monitors

        monitors.enable(self)

        from yvsai.tools import agent as agent_tools

        agent_tools.REPORT_STARTS_TURN = True
        # And a watch on a running job can wake this process and no
        # other, for the same reason (`tools/jobs.CAN_WAKE`,
        # `job_watch`).
        from yvsai.tools import jobs as _jobs_mod

        _jobs_mod.CAN_WAKE = True
        background.watch_workflows(self)

        mine, self._theme_problems = theme_mod.load_user(paths.themes_dir())
        theme_mod.set_user(mine)
        self._ask_terminal()
        from yvsai.commands.system import theme_for, wear_marks

        self.theme = theme_for(
            self, self.settings.get("_skin", theme_mod.DEFAULT)
        )

        self._theme_problems = list(self._theme_problems) + wear_marks(
            self, self.theme
        )

        # The root's weight, which strong text is drawn against
        render.set_heavy(
            self.settings.get("text_weight", "regular") == "heavy"
        )

        # everything rendered from here on lands in the transcript
        # buffer
        kept = render.kept_sink()
        render.set_sink(self.transcript)
        render.set_transcript(self.transcript)
        if kept is not None:
            self._hold_kept(kept)

        completer = self._make_completer()
        self.screen = screen_mod.Screen(
            self.theme,
            str(hist),
            self.transcript,
            ground=self.settings.get("ground", "auto"),
            setting=self._setting,
            completer=completer,
            status=_partial(status.toolbar, self),
            on_submit=self._submit,
            on_interrupt=self._on_interrupt,
            on_background=_partial(background.on_background, self),
            on_link=self._link_opened,
            # The palette resolves its own rows from the buffer
            # text. It is a view over the composer, not an input
            # owner, so this is the only wiring it needs.
            palette_items=lambda text: palette.rows_for(self, text),
            # This conversation's jobs, newest first, as (id, row).
            jobs_items=_partial(background.job_panel_rows, self),
            slate=_partial(status.slate_label, self),
            # The mode, peeled off so the rule can colour it
            slate_mode=_partial(status.slate_mode, self),
            slate_cost=_partial(status.slate_cost, self),
            plan=lambda: self.todo,
            # Resolved per frame like the plan: /goal clear
            # replaces it, and a strip holding the old object keeps
            # drawing a goal the project no longer has.
            goal=lambda: goals.current(self._goal_scope()),
            on_image=self.take_pasted_image,
            queued=self._queue_view,
            on_unqueue=self._unqueue,
        )
        # The window is named from the first frame: the program until
        # the conversation has a title, then the title (`_titled`).
        self._titled("")
        # The side column and the corner's toasts, before boot. The
        # hook is the TRANSCRIPT's width for the same reason.
        from yvsai.ui import sidebar as _sidebar
        from yvsai.ui import toasts as _toasts

        _sidebar.Sidebar().attach(self.screen)
        _toasts.Toasts().attach(self.screen)
        # Hold space to talk (`ui/voicebar.py`): attached always, ready
        # only while `voice` is on, this machine can record and an
        # engine is installed
        from yvsai.ui.voicebar import LiveBackend

        self.screen.attach_voice(LiveBackend(self._setting))
        # A plugin channel's message is toasted in this corner as it
        # arrives (`store/plugins/channels.py`); a child attaches none.
        from yvsai.store.plugins import channels as _channels

        _channels.attach(self)
        render.set_width_hook(self.screen.body_width)
        # The feed in steps or in calls, read per call so `/set feed`
        # is in force at the next one (`ui/steps.py`).
        from yvsai.ui import steps as _feed_steps

        _feed_steps.set_mode_reader(
            lambda: str(self.settings.get("feed", "steps") or "steps")
        )

        def _tick(
            elapsed: float, tokens: int, word: str = "", direction: str = "up"
        ) -> None:
            # One thread already ticks at ~7 Hz for the status bar;
            # the running tool's glyph rides on it rather than
            # starting a second.
            self.screen.tick(elapsed, tokens, word, direction)
            self._side_refresh(throttle=True)
            if elapsed >= 0:
                render.pulse_live_tool()
            else:
                render.clear_live_tool()

        render.Spinner.on_tick = _tick
        self.session = self.screen  # /skin restyles through this
        # Shift+Tab, straight through rather than as a queued turn.
        self.screen.on_mode_cycle = self._cycle_mode
        # A dialog's steps and its close, for the one row it leaves.
        self.screen.on_dialog_line = self._dialog_line
        self.screen.on_dialog_closed = self._dialog_closed
        # Esc Esc's picker asks for the prompts; the screen cannot know
        # what a rewind point is (`ui/rewind_pick.py`).
        from yvsai.commands.session import rewind_rows

        self.screen.rewind_rows = _partial(rewind_rows, self)

        # Read before boot, which marks the home as set up: a home's
        # first start is the one where the helpers have never been
        # offered.
        from yvsai.core import deps as _deps

        fresh = not _deps.setup_done()
        from yvsai.core import trust as _trust_gate

        try:
            self._trust_seeded = _trust_gate.install()
        except Exception:  # noqa: BLE001
            self._trust_seeded = None
        from yvsai.core import doctor as _doctor
        from yvsai.core.doctor import auto as _doctor_auto

        try:
            _doctor.attach(self)
            crashed = _doctor_auto.mark_start()
            if crashed:
                self._booting = True
                _doctor_auto.at_start(self, True)
        except Exception:  # noqa: BLE001
            crashed = False
        # paint the banner into the buffer before the first frame
        try:
            self.boot()
        except Exception as e:  # noqa: BLE001
            render.error(f"boot failed: {type(e).__name__}: {e}", self.t)
            telemetry.failure("boot", e)
            trace.event("error", where="boot", exc=f"{type(e).__name__}: {e}")
            if not crashed:
                self._booting = True
                _doctor_auto.at_start(self, True)
            banner.release_held(self)

        def _then() -> None:
            self._offer_setup(fresh)
            self._offer_notice()

        if not self._offer_trust(_then):
            _then()
        self._start_update_check()
        self._start_telemetry()
        # The phone daemon, where one runs: this terminal claims its
        # conversation there, on a thread, so a slow socket never holds
        # the first frame.
        tgglue.attach_soon(self)
        from yvsai.commands import feedback as _feedback

        _feedback.start_check(self)
        self._start_issues_check()
        self._limits_after_turn()
        from yvsai.backend import scout

        scout.start()
        from yvsai.core import livereload
        from yvsai.store.plugins import store as _plugin_store

        if _plugin_store.owed():
            # The check, after the first frame: prompt_toolkit runs
            # these before its first draw, and `call_soon` lands
            # after it.
            self._plugins_ready = threading.Event()
            self.screen.app.pre_run_callables.append(self._settle_soon)
        else:
            livereload.prime(self)
        # The column's first snapshot: the fog, and whatever boot
        # found.
        self._side_refresh()
        try:
            self._offer_carried_goal()
        except Exception:  # noqa: BLE001
            pass

        try:
            self.screen.run()
        finally:
            # Ended cleanly: the next start has nothing to check
            # for.
            _doctor_auto.mark_clean()
            # Before the sink is dropped, so a command hook that
            # prints still has somewhere to print to.
            self._hook("session_end")
            from yvsai.core import plugin_hooks

            plugin_hooks.session_end(self, "prompt_input_exit", wait=1.5)
            monitors.disable()
            after = render.Kept()
            render.set_sink(after)
            render.set_transcript(None)
            render.set_width_hook(None)
            store.save_settings(self.settings)
            try:
                tgglue.detach(self)
            except Exception:  # noqa: BLE001
                pass
            # Give the slot back, beside the phone's lease and for
            # its reason: a dead row is already ignorable, so this
            # is not correctness
            try:
                roster.resign()
            except Exception:  # noqa: BLE001
                pass
            try:
                from yvsai.core import agents as _ag

                me = _ag.me()
                if me is not None and (n := _ag.kill_children(me.id)):
                    render.info(f"stopped {n} subagent(s)", self.t)
                if me is not None:
                    from yvsai.core import worktree

                    for line in worktree.untold(me.id):
                        render.info(line, self.t)
            except Exception:  # noqa: BLE001
                pass
            # The private screen, beside the subagents and for
            # their reason.
            try:
                from yvsai.core.screen import private

                if private.stop_current():
                    render.info(private.ENDED_WITH_CONVERSATION, self.t)
            except Exception:  # noqa: BLE001
                pass
            registry.shutdown()
            # The subscription endpoint, if this process started
            # it.
            try:
                from yvsai.core import subscription as _sub

                if _sub.stop():
                    render.info("stopped your subscription", self.t)
            except Exception:  # noqa: BLE001
                pass
            self.srv.stop(wait_vram=False)
            self._trace_kept(after)


def main() -> None:
    # Before anything opens a file. Every real process comes through here.
    paths.private_umask()
    # Before anything is launched: no empty or relative PYTHONPATH
    # component may hand a launch its own folder's code (see the function).
    paths.clean_pythonpath()
    # A built package's helpers (bwrap, rg) sit in vendor/bin beside the
    # binary; on PATH before anything probes for them.
    paths.prepend_vendor_path()
    # A compiled binary carries its own OpenSSL, whose baked CA path is the
    # build container's (RHEL) and is absent on a Debian user's box
    from yvsai.core import tls as _tls

    _tls.ensure()
    import sys as _sys

    # One prompt from the shell, the answer on stdout (`core/printrun.py`).
    from yvsai.core import printrun as _printrun

    if _printrun.wanted(_sys.argv[1:]):
        code = _printrun.main(_sys.argv[1:])
        _sys.stdout.flush()
        _sys.stderr.flush()
        _sys.exit(code)

    # `yvsai doctor`: the checks with no boot behind them, so it answers on
    # the day the app will not open (`core/doctor/cli.py`).
    if _sys.argv[1:2] == ["doctor"]:
        from yvsai.core.doctor import cli as _doctor_cli

        code = _doctor_cli.main(_sys.argv[2:])
        _sys.stdout.flush()
        _sys.exit(code)

    # `yvsai update [--check]`: the newest yvsagent from npm, now, with no
    # boot and the app not open (`core/update.py`).
    if _sys.argv[1:2] == ["update"]:
        from yvsai.core import update as _update

        code = _update.main(_sys.argv[2:])
        _sys.stdout.flush()
        _sys.exit(code)

    # A CLI that ignores --help and launches a full-screen app instead is a
    # papercut, and it makes the thing impossible to probe from a script.

    if any(a in ("-h", "--help") for a in _sys.argv[1:]):
        from yvsai import __version__, paths as _p

        print(
            f"yvsai {__version__} — terminal chat client for local and "
            f"hosted models\n"
        )
        print("usage: yvsai [-h] [--version] [--home DIR]")
        print("       yvsai -p PROMPT         one answer, on stdout")
        print("       yvsai doctor [-v]       what is missing or broken here")
        print("       yvsai update [--check]  install the newest from npm\n")
        print(f"  state lives in {_p.home()}")
        print(
            "  YVSAI_HOME=DIR moves it; nothing is written to the current "
            "directory\n"
        )
        print("  inside the app, /help lists every command")
        return
    if any(a == "--version" for a in _sys.argv[1:]):
        from yvsai import __version__

        print(__version__)
        return
    if any(a == "--probe-fts5" for a in _sys.argv[1:]):
        # The build asks this of the finished binary: the pages memory
        # is silently absent without FTS5, and the container's SQLite
        # is not the host's.
        import sqlite3

        c = sqlite3.connect(":memory:")
        try:
            c.execute("create virtual table t using fts5(x)")
        except sqlite3.OperationalError as e:
            print(f"no FTS5: {e}")
            _sys.exit(1)
        print("fts5 ok")
        return
    if any(a == "--probe-imports" for a in _sys.argv[1:]):
        from yvsai import probe

        missed = probe.missing_stdlib(["sympy", "mpmath", "pygments"])
        for module, name in missed:
            print(f"{module}: no {name}")
        if missed:
            _sys.exit(1)
        print("imports ok")
        return
    for i, a in enumerate(_sys.argv[1:]):
        if a == "--home" and i + 2 <= len(_sys.argv[1:]):
            import os as _os

            _os.environ["YVSAI_HOME"] = _sys.argv[i + 2]

    # The sandbox stage: this program re-invoked to fence itself and then
    # become a command.
    for i, a in enumerate(_sys.argv[1:]):
        if a == "--stage" and i + 2 <= len(_sys.argv[1:]):
            from yvsai.core.sandbox import stage_main

            _sys.exit(stage_main(_sys.argv[i + 2]))

    # A private screen's supervisor: this program again, owning one X
    # server, its bus and its programs until its stdin ends.
    for i, a in enumerate(_sys.argv[1:]):
        if a == "--screen-host" and i + 2 <= len(_sys.argv[1:]):
            from yvsai.core.screen.host import host_main

            _sys.exit(host_main(_sys.argv[i + 2]))

    # The view-only window of `/screen watch`. See core/screen/viewer.py.
    for i, a in enumerate(_sys.argv[1:]):
        if a == "--screen-view" and i + 2 <= len(_sys.argv[1:]):
            from yvsai.core.screen.viewer import view_main

            _sys.exit(view_main(_sys.argv[i + 2]))

    # A phone session: this program with no terminal, started by the phone
    # daemon for a conversation nobody has open, until it yields
    if _sys.argv[1:2] == ["--telegram-session"]:
        from yvsai.core.telegram import headless as _headless

        _sys.exit(_headless.main(_sys.argv[2:]))

    # A subagent: the same program with no terminal. It runs one task to an
    # answer and exits, so it never reaches the full-screen app at all.
    for i, a in enumerate(_sys.argv[1:]):
        if a == "--child" and i + 2 <= len(_sys.argv[1:]):
            from yvsai.core.child import run_child

            _sys.exit(run_child(_sys.argv[i + 2]))

    # The phone daemon: one a home, holding the Telegram poll and the
    # socket every session speaks to the phone through.
    if _sys.argv[1:2] == ["--telegram-daemon"]:
        from yvsai.core.telegram.daemon_main import main as _tg_main

        _sys.exit(_tg_main(_sys.argv[2:]))

    # One fired scheduled task, and the health check over all of them. Both
    # are complete features on their own.
    for i, a in enumerate(_sys.argv[1:]):
        if a == "--cron" and i + 2 <= len(_sys.argv[1:]):
            from yvsai.core.cron.run import main as _cron_main

            _sys.exit(_cron_main(_sys.argv[i + 2 :]))
        if a == "--cron-health":
            from yvsai.core.cron.run import health_main

            _sys.exit(health_main())

    first = _sys.argv[1] if len(_sys.argv) > 1 else ""
    if first and not first.startswith("-"):
        import difflib

        near = difflib.get_close_matches(first, ["doctor", "update"], 1)
        hint = f"; did you mean {near[0]}?" if near else ""
        print(
            f"yvsai: no command {first!r}{hint}\n"
            "yvsai -h lists what it takes; inside the app, /help",
            file=_sys.stderr,
        )
        _sys.exit(2)

    try:
        from yvsai.store.plugins import store as _plugin_store

        _plugin_store.slim()
        if any(i.enabled for i in _plugin_store.load().values()):
            _plugin_store.hold()
    except Exception:  # noqa: BLE001
        pass
    before = render.Kept()
    render.set_sink(before)
    try:
        Repl().run()
    except BaseException:
        if render.kept_sink() is before:
            render.set_sink(None)
            for ln in before.lines():
                _sys.stdout.write(ln + "\n")
        raise
