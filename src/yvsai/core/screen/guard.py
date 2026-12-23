"""The block list: four groups of act that always ask the user first."""

from __future__ import annotations

import re

GROUPS = ("send", "money", "destroy", "secret")

# Roles a press commits through: a button, a toggle, a menu entry of any kind,
# a link, a row in a list.
_PRESSABLE = (
    "push button",
    "toggle button",
    "menu",
    "menu item",
    "check menu item",
    "radio menu item",
    "link",
    "list item",
)

# Acts that put text into an element.
_WRITES = ("set_text", "type")

# Applications whose every window is a secret: the authentication prompt, the
# settings panels and the installers.
_SECRET_APPS = (
    "polkit",
    "gnome-control-center",
    "systemsettings",
    "gnome-software",
    "software-properties",
    "synaptic",
)

# Send splits in two.
_SEND_ANY = ("send", "publish", "submit")
_SEND_START = ("post", "reply", "share", "tweet", "email")

_MONEY = (
    "pay",
    "buy",
    "purchase",
    "checkout",
    "place order",
    "subscribe",
    "donate",
    "transfer",
)

_DESTROY = (
    "delete",
    "remove",
    "erase",
    "format",
    "empty trash",
    "empty bin",
    "discard",
    "uninstall",
    "wipe",
)


def _words(options: tuple[str, ...]) -> str:
    # Whole words and not substrings: "Resend", "Sender", "Payload" and
    # "Formatting" all contain a rule's letters and none of them is the
    # act.
    return r"\b(?:" + "|".join(re.escape(o) for o in options) + r")\b"


_RE_SEND_ANY = re.compile(_words(_SEND_ANY))
_RE_SEND_START = re.compile(_words(_SEND_START))
_RE_MONEY = re.compile(_words(_MONEY))
_RE_DESTROY = re.compile(_words(_DESTROY))


def _label(label: str) -> str:
    # Case-folded, whitespace runs (a no-break space on a web page
    # included) collapsed to one space
    text = re.sub(r"\s+", " ", (label or "").casefold().replace("_", ""))
    return re.sub(r"^[^\w]+", "", text)


def classify(act: str, role: str, label: str, app: str) -> str | None:
    """The group an act belongs to, or None when it belongs to none."""
    role = (role or "").casefold()
    name = (app or "").casefold()
    if any(stem in name for stem in _SECRET_APPS):
        return "secret"
    if role == "password text" and act in _WRITES:
        return "secret"
    if role not in _PRESSABLE and act != "activate":
        return None
    text = _label(label)
    if _RE_SEND_ANY.search(text) or _RE_SEND_START.match(text):
        return "send"
    if _RE_MONEY.search(text):
        return "money"
    if _RE_DESTROY.search(text):
        return "destroy"
    return None


def asks(group: str, fully_fenced: bool) -> bool:
    """Whether this group stops for the user on this kind of screen."""
    if group == "destroy":
        return not fully_fenced
    return True


_ABOUT = {
    "send": "sends something to someone",
    "money": "spends or moves money",
    "destroy": "destroys something that may not come back",
    "secret": "handles a password or other secret",
}


def _flat(value: str | None) -> str:
    # Whatever a stranger wrote goes in one line: a newline in a window
    # title must not be able to draw a line of its own on the card.
    return re.sub(r"[\s\x00-\x1f\x7f-\x9f]+", " ", value or "").strip()


def sentence(
    group: str,
    app: str,
    window: str,
    role: str,
    label: str,
    text: str,
    pasted: bool = False,
    dropped: bool = False,
) -> str:
    """The body of the approval card: what is about to be done, and to what."""
    about = _ABOUT.get(group, "is not on any list this program knows")
    role = _flat(role)
    lines = [
        f"This act {about}.",
        f"Application: {_flat(app)}",
        f"Window: {_flat(window)}",
        f"Element: {role} {_flat(label)!r}",
    ]
    if dropped:
        lines.append(
            "Text: whatever the drag carries, dropped here — not shown"
        )
    elif pasted:
        lines.append(
            "Text: whatever is selected on the screen, pasted by the "
            "middle click — not shown"
        )
    elif role.casefold() == "password text":
        lines.append(f"Text: {len(text or '')} characters, not shown")
    elif text:
        lines.append(f"Text: {_flat(text)}")
    return "\n".join(lines)
