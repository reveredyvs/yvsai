"""How much colour this terminal can show, and whether it wants any."""

from __future__ import annotations

import enum
import os
from collections.abc import Mapping


class Depth(enum.Enum):
    NONE = "none"
    C16 = "16"
    C256 = "256"
    TRUE = "truecolor"

    @property
    def rich(self) -> str | None:
        """`color_system` for rich's Console."""
        return {
            Depth.NONE: None,
            Depth.C16: "standard",
            Depth.C256: "256",
            Depth.TRUE: "truecolor",
        }[self]

    @property
    def ptk(self):
        """`color_depth` for prompt_toolkit's Application."""
        from prompt_toolkit.output import ColorDepth

        return {
            Depth.NONE: ColorDepth.DEPTH_1_BIT,
            Depth.C16: ColorDepth.DEPTH_4_BIT,
            Depth.C256: ColorDepth.DEPTH_8_BIT,
            Depth.TRUE: ColorDepth.DEPTH_24_BIT,
        }[self]


def detect(
    env: Mapping[str, str] | None = None, no_color: bool = False
) -> Depth:
    """Read the environment."""
    e = os.environ if env is None else env
    if no_color or "NO_COLOR" in e:
        return Depth.NONE
    term = (e.get("TERM") or "").lower()
    if term == "dumb":
        return Depth.NONE
    if (e.get("COLORTERM") or "").lower() in ("truecolor", "24bit"):
        return Depth.TRUE
    if "256color" in term:
        return Depth.C256
    # Sixteen, not none.
    return Depth.C16
