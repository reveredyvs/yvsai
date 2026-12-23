"""Every key, declared once."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field


class Ctx(enum.Enum):
    """What is in front of you."""

    # The user's shell has the keyboard (`ui/shellpane.py`). First, because
    # then every key is the shell's, a card's included.
    SHELL = "shell"
    IDLE = "idle"
    # The composer holds a shell line, `!cmd` or `!!cmd` (`screen.
    # shell_mark`), with nothing in front of it and no turn running: Enter
    # runs it.
    BANG = "bang"
    # The find bar sits where its Escape rung does: the first view Escape
    # closes, ahead of any panel, because it holds the keyboard.
    FIND = "find"
    # A command's dialog (`ui/dialog.py`): after the cards, before the find
    # bar, since opening one closes the bar and both hold the keyboard.
    DIALOG = "dialog"
    # A drag's selection in the transcript (`ui/selection.py`)
    SELECTION = "selection"
    VOICE = "voice"
    ASIDE = "aside"
    BUSY = "busy"
    PALETTE = "palette"
    # The agent board, standing in for the transcript: after the palette in
    # Escape's order, before the turn (`Screen.context`).
    BOARD = "board"
    # The side column holding the keyboard: a view, after the board and
    # before the selection, so Esc gives the keyboard back and never stops
    # a turn.
    COLUMN = "column"
    # A peer's message standing in the corner (`ui/toasts.py`): a view,
    # answered after the palette and before a turn is stopped.
    TOAST = "toast"
    APPROVAL = "approval"
    QUESTION = "question"
    SECRET = "secret"
    HELP = "help"


@dataclass(frozen=True)
class Key:
    key: str  # as printed
    what: str  # what it does, lowercase, not a sentence
    group: str  # heading in the ? overlay
    contexts: tuple[Ctx, ...]  # where it applies
    rank: int = 50  # lower sorts earlier in the footer
    # prompt_toolkit key names, for the test that proves it is really
    # bound.
    ptk: tuple[str, ...] = field(default_factory=tuple)


_ALL = (Ctx.IDLE, Ctx.BUSY)

BINDINGS: tuple[Key, ...] = (
    # -- the two that must always be visible --------------------------------
    Key("?", "keys", "session", _ALL, rank=1, ptk=("?",)),
    Key("/", "commands", "session", (Ctx.IDLE,), rank=2),
    # -- an aside
    # ---------------------------------------------------------- Arrows
    # rather than j/k
    Key("↑↓", "scroll", "session", (Ctx.ASIDE,), rank=3),
    Key("esc", "dismiss", "session", (Ctx.ASIDE,), rank=4),
    # -- session ------------------------------------------------------------
    Key("^P", "params", "session", _ALL, rank=20, ptk=("c-p",)),
    Key("^L", "clear screen", "session", _ALL, rank=40, ptk=("c-l",)),
    Key("shift+drag", "the terminal's selection", "session", _ALL, rank=42),
    Key("^D", "quit", "session", _ALL, rank=45, ptk=("c-d",)),
    Key("^C", "stop, then quit", "session", _ALL, rank=44, ptk=("c-c",)),
    Key("s-tab", "cycle mode", "session", _ALL, rank=41, ptk=("s-tab",)),
    # The side column, shown or hidden; shown is the column or its strip.
    Key("^\\", "side column", "session", _ALL, rank=43, ptk=("c-\\",)),
    # -- the turn -----------------------------------------------------------
    Key("esc", "interrupt", "turn", (Ctx.BUSY,), rank=1, ptk=("escape",)),
    Key(
        "esc",
        "throw the recording away",
        "turn",
        (Ctx.VOICE,),
        rank=0,
        ptk=("escape",),
    ),
    # Only when idle with an empty composer, which is precisely when one
    # press does nothing
    Key("esc esc", "rewind to a prompt", "turn", (Ctx.IDLE,), rank=32, ptk=()),
    Key("^B", "send to background", "turn", (Ctx.BUSY,), rank=3, ptk=("c-b",)),
    Key(
        "enter",
        "send",
        "turn",
        (Ctx.IDLE, Ctx.BANG),
        rank=3,
        ptk=("c-m",),
    ),
    # The composer's shell mode (`Screen._shell_mark`).
    Key("!", "run; the model replies", "turn", (Ctx.IDLE,), rank=37),
    Key("!!", "run a shell command quietly", "turn", (Ctx.IDLE,), rank=38),
    Key(
        "esc",
        "leave shell mode",
        "turn",
        (Ctx.BANG,),
        rank=0,
        ptk=("escape",),
    ),
    Key("esc enter", "newline", "turn", (Ctx.IDLE,), rank=30),
    Key("tab", "complete", "turn", (Ctx.IDLE,), rank=31, ptk=("c-i",)),
    # -- moving around ------------------------------------------------------
    Key("↑↓", "history", "moving", (Ctx.IDLE, Ctx.BANG), rank=25),
    Key("pgup/pgdn", "scroll", "moving", _ALL, rank=26, ptk=("pageup",)),
    Key("^home/^end", "top / bottom", "moving", _ALL, rank=27),
    Key("^F", "find", "moving", _ALL, rank=36, ptk=("c-f",)),
    # -- blocks -------------------------------------------------------------
    Key("^T", "the whole plan", "blocks", _ALL, rank=34, ptk=("c-t",)),
    Key(
        "^V",
        "paste text or an image",
        "turn",
        (Ctx.IDLE,),
        rank=35,
        ptk=("c-v",),
    ),
    Key("^R", "toggle reasoning", "blocks", _ALL, rank=32, ptk=("c-r",)),
    Key("^O", "expand tool output", "blocks", _ALL, rank=33, ptk=("c-o",)),
    # The mouse, and it is here for the reason the whole file exists.
    Key("click", "open a link or a file", "blocks", _ALL, rank=34),
    Key("drag", "select and copy", "blocks", _ALL, rank=35),
    # -- a selection --------------------------------------------------------
    Key("esc", "clear the selection", "blocks", (Ctx.SELECTION,), rank=0),
    Key("^C", "copy the selection", "blocks", (Ctx.SELECTION,), rank=1),
    # -- the command palette ------------------------------------------------
    Key("↑↓", "choose", "palette", (Ctx.PALETTE,), rank=1),
    Key("enter", "run", "palette", (Ctx.PALETTE,), rank=2),
    Key("esc", "close", "palette", (Ctx.PALETTE,), rank=3),
    # -- answering ----------------------------------------------------------
    Key("←→", "choose", "answering", (Ctx.APPROVAL,), rank=1),
    Key("↑↓", "scroll the command", "answering", (Ctx.APPROVAL,), rank=4),
    Key("enter", "confirm", "answering", (Ctx.APPROVAL,), rank=2),
    Key("esc", "stop the turn", "answering", (Ctx.APPROVAL,), rank=0),
    # The letters answer outright, and only with nothing typed.
    Key(
        "o s a e d",
        "answer outright",
        "answering",
        (Ctx.APPROVAL,),
        rank=6,
        ptk=("o", "s", "a", "e", "d"),
    ),
    Key("enter", "submit", "answering", (Ctx.SECRET,), rank=4),
    Key("esc", "cancel · stop", "answering", (Ctx.SECRET,), rank=0),
    Key("esc", "skip all · stop", "questions", (Ctx.QUESTION,), rank=0),
    Key("↑↓", "choose", "questions", (Ctx.QUESTION,), rank=1),
    Key("←→", "question", "questions", (Ctx.QUESTION,), rank=2),
    Key("space", "tick", "questions", (Ctx.QUESTION,), rank=3, ptk=(" ",)),
    Key("enter", "next · send", "questions", (Ctx.QUESTION,), rank=4),
    Key(
        "tab",
        "next question",
        "questions",
        (Ctx.QUESTION,),
        rank=5,
        ptk=("c-i",),
    ),
    # -- find in the conversation -----------------------------------------
    # `esc` leads, as on every card
    Key("esc", "close", "find", (Ctx.FIND,), rank=0),
    Key("enter ↓", "next", "find", (Ctx.FIND,), rank=1),
    Key("↑", "previous", "find", (Ctx.FIND,), rank=2),
    Key("esc", "close · go back", "palette", (Ctx.DIALOG,), rank=10),
    Key("↑↓ ←→", "move · change", "palette", (Ctx.DIALOG,), rank=11),
    Key(
        "enter",
        "open · space toggles",
        "palette",
        (Ctx.DIALOG,),
        rank=13,
        ptk=("c-m", " "),
    ),
    Key(
        "tab s-tab",
        "the next tab",
        "palette",
        (Ctx.DIALOG,),
        rank=15,
        ptk=("c-i", "s-tab"),
    ),
    Key("esc", "back", "board", (Ctx.BOARD, Ctx.COLUMN), rank=0),
    Key("↑↓", "move", "board", (Ctx.BOARD, Ctx.COLUMN), rank=1),
    Key("enter", "step in", "board", (Ctx.BOARD,), rank=2),
    # -- the side column ----------------------------------------------------
    Key("enter", "open", "column", (Ctx.COLUMN,), rank=2, ptk=("c-m",)),
    Key(
        "←→",
        "fold · unfold",
        "column",
        (Ctx.COLUMN,),
        rank=3,
        ptk=("left", "right"),
    ),
    Key("tab", "next section", "column", (Ctx.COLUMN,), rank=7, ptk=("c-i",)),
    # -- the ? overlay ----------------------------------------------------
    Key("esc", "close", "session", (Ctx.HELP,), rank=1),
    # -- the shell pane ---------------------------------------------------
    # `^``, the mockup's spelling: Ctrl+` and Ctrl+Space both send NUL
    Key(
        "^`",
        "back to the conversation",
        "shell",
        (Ctx.SHELL,),
        rank=0,
        ptk=("c-@",),
    ),
    Key("esc ^C ^D", "go to the shell", "shell", (Ctx.SHELL,), rank=1),
    # The same key from the conversation's side.
    Key("^`", "to the shell, while open", "shell", ()),
    # -- a peer's message in the corner
    # ------------------------------------- Esc first, for the card rule
    Key("esc", "dismiss the message", "session", (Ctx.TOAST,), rank=0),
    Key(
        "^G",
        "reply to the message",
        "session",
        (Ctx.TOAST,),
        rank=1,
        ptk=("c-g",),
    ),
)

FOOTER_MAX = 5


def footer(ctx: Ctx, limit: int = FOOTER_MAX) -> list[Key]:
    """The few keys worth the bottom line, for the state you are in."""
    rows = [b for b in BINDINGS if ctx in b.contexts]
    rows.sort(key=lambda b: (b.rank, b.key))
    return rows[:limit]


def groups() -> dict[str, list[Key]]:
    """Everything, by heading, for the ? overlay."""
    out: dict[str, list[Key]] = {}
    for b in BINDINGS:
        out.setdefault(b.group, []).append(b)
    for rows in out.values():
        rows.sort(key=lambda b: (b.rank, b.key))
    return out
