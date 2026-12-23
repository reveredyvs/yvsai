"""`yvsai -p`: one prompt from the shell, the answer on stdout."""

from __future__ import annotations

from collections.abc import Callable

from yvsai.core import provenance

FLAGS = ("-p", "--print")

# Characters of piped stdin read into the prompt. A diff or a log is the case;
# a file far past this belongs in a path the model reads.
STDIN_CAP = 200_000

INSIDE = (
    "yvsai -p cannot run from inside yvsai: start a second agent with "
    "subagent_spawn instead."
)


def wanted(argv: list[str]) -> bool:
    """Whether the command line asks for a print run."""
    return bool(argv) and argv[0] in FLAGS


def parse(argv: list[str]) -> tuple[str | None, bool]:
    """(prompt, from_stdin) off `-p …`."""
    rest = argv[1:] if wanted(argv) else list(argv)
    if rest == ["-"]:
        return None, True
    words = " ".join(rest).strip()
    return (words or None), False


def inside_yvsai(env) -> bool:
    """A `-p` there would resolve its paths to the parent's session and step
    round the depth cap and `max_agents`."""
    return bool(str(env.get("YVSAI_SESSION", "") or "").strip())


def _capped(text: str) -> str:
    if len(text) <= STDIN_CAP:
        return text
    left = len(text) - STDIN_CAP
    return (
        text[:STDIN_CAP]
        # A footnote on the data, inside its envelope: parentheses, so
        # it is not a bracket shaped like this program's own notes.
        + f"\n(standard input cut here: {left:,} more characters were "
        "not read)"
    )


def compose(
    prompt: str | None, piped: str | None, from_stdin: bool
) -> tuple[str, Callable[[str], str]] | None:
    """The user's words and the `voice` `_send` wraps them in, or None when
    there is no prompt at all (a usage error)."""
    if from_stdin:
        words = (piped or "").strip()
        if not words:
            return None
        return _capped(words), provenance.user_message
    words = (prompt or "").strip()
    if not words:
        return None
    extra = (piped or "").strip()
    if not extra:
        return words, provenance.user_message
    outside = _capped(extra)

    def voice(text: str) -> str:
        return (
            provenance.user_message(text)
            + "\n"
            + provenance.wrap("standard input", outside, kind="piped")
        )

    return words, voice


def answer_of(messages) -> str:
    """The turn's final answer: the last assistant text, with the halves of a
    reply cut at the cap and carried on joined, and nothing the model said
    between its tool rounds."""
    import re

    parts: list[str] = []
    for m in reversed(list(messages or ())):
        if m.role == "assistant":
            if m.tool_calls:
                break
            if isinstance(m.content, str) and m.content.strip():
                parts.append(m.content)
            continue
        if (
            parts
            and m.role == "user"
            and isinstance(m.content, str)
            and re.match(
                r'\s*<system_note_[0-9a-fA-F]+\b[^>]*\bkind="continue"',
                m.content,
            )
        ):
            continue
        break
    return "".join(reversed(parts)).strip()


class Collect:
    """The answer's writer in a `-p` run (`Session._new_stream_writer`): `feed`
    and `finish`, which are what the turn calls, and nothing drawn."""

    def __init__(self):
        self.buf: list[str] = []

    def feed(self, chunk: str) -> None:
        self.buf.append(chunk)

    def finish(self) -> str:
        return "".join(self.buf)


USAGE = (
    'usage: yvsai -p "prompt"   (or: … | yvsai -p "prompt", '
    "yvsai -p - < prompt.txt)"
)

NO_MODEL = (
    "no model to answer: open yvsai and load one, start a server, or "
    "choose a hosted provider with /provider first"
)


class _Err:
    """The render sink: stderr, and plain text where stderr is not a terminal,
    since a log file full of escape codes is unreadable."""

    def __init__(self, stream):
        self.stream = stream
        self.tty = bool(getattr(stream, "isatty", lambda: False)())

    def write(self, s: str) -> None:
        if not self.tty:
            import re

            s = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07", "", s)
        try:
            self.stream.write(s)
        except (OSError, ValueError):
            pass

    def flush(self) -> None:
        try:
            self.stream.flush()
        except (OSError, ValueError):
            pass


def _read(stdin) -> str:
    raw = getattr(stdin, "buffer", None)
    if raw is not None:
        return raw.read().decode("utf-8", "replace")
    return stdin.read()


def main(argv, stdin=None, stdout=None, stderr=None, env=None) -> int:
    """One prompt, one turn, the answer on stdout."""
    import os
    import signal
    import sys

    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    env = os.environ if env is None else env

    if inside_yvsai(env):
        print(INSIDE, file=stderr)
        return 2
    prompt, from_stdin = parse(argv)
    piped = None
    tty = bool(getattr(stdin, "isatty", lambda: True)())
    if from_stdin or (prompt and not tty):
        piped = _read(stdin)
    composed = compose(prompt, piped, from_stdin)
    if composed is None:
        print(USAGE, file=stderr)
        return 2
    words, voice = composed

    from yvsai.ui import render

    render.set_sink(_Err(stderr))
    from yvsai.app import Repl

    repl = Repl()
    repl.screen = None
    repl._print_run = True
    try:
        repl.boot()
    except Exception as e:  # noqa: BLE001
        print(f"boot failed: {type(e).__name__}: {e}", file=stderr)
        return 1
    from yvsai.core.harness import ready_to_send

    if repl.client is None or not ready_to_send(
        repl.client, repl.remote, repl.srv.state.running
    ):
        print(NO_MODEL, file=stderr)
        return 1

    stopped = []

    def _stop(signum, frame):
        # Ctrl-C is Esc here: the flag, and a push into every blocking
        # call the turn can be inside.
        stopped.append(signum)
        try:
            repl._on_interrupt()
        except Exception:  # noqa: BLE001
            pass

    signal.signal(signal.SIGINT, _stop)
    began = len(repl.history)
    try:
        repl._send(words, voice=voice)
    except Exception as e:  # noqa: BLE001
        print(f"error: {type(e).__name__}: {e}", file=stderr)
        return 130 if stopped else 1
    if stopped:
        return 130
    answer = answer_of(repl.history[began:])
    if not answer:
        return 1
    stdout.write(answer + "\n")
    stdout.flush()
    return 0
