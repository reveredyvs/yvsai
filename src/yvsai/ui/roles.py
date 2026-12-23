"""Theme colours as roles, resolved at the last step before the terminal."""

from __future__ import annotations

import dataclasses
import functools

from prompt_toolkit.styles import Attrs
from prompt_toolkit.styles.style_transformation import StyleTransformation

from yvsai.ui import theme as _theme
from yvsai.ui.theme import Theme

_PREFIX = "0102"


def sentinel(i: int) -> str:
    """The reserved truecolour for the role at index `i`."""
    return f"#{_PREFIX}{i:02x}"


def is_sentinel(h: str | None) -> bool:
    h = (h or "").lstrip("#").lower()
    return len(h) == 6 and h.startswith(_PREFIX)


_SENTINELS: dict[str, str] = {
    field: sentinel(i) for i, field in enumerate(_theme.COLOUR_FIELDS)
}


@functools.lru_cache(maxsize=64)
def sentinel_theme(real: Theme) -> Theme:
    """`real` with every colour field set to its role's sentinel; its name,
    time of day and glyphs kept, since those are not colours."""
    return dataclasses.replace(real, **_SENTINELS)


class RoleColours(StyleTransformation):
    """Map each sentinel to the live theme's colour, foreground and back."""

    def __init__(self, real: Theme) -> None:
        self._gen = 0
        self._map: dict[str, str] = {}
        self.set(real)

    @property
    def real(self) -> Theme:
        return self._real

    def set(self, real: Theme) -> None:
        self._real = real
        self._map = {
            s.lstrip("#"): getattr(real, field).lstrip("#").lower()
            for field, s in _SENTINELS.items()
        }
        # Every set is a new hash, the same theme included
        self._gen += 1

    def transform_attrs(self, attrs: Attrs) -> Attrs:
        color = self._map.get(attrs.color or "", attrs.color)
        bgcolor = self._map.get(attrs.bgcolor or "", attrs.bgcolor)
        if color is attrs.color and bgcolor is attrs.bgcolor:
            return attrs
        return attrs._replace(color=color, bgcolor=bgcolor)

    def invalidation_hash(self):
        return ("roles", id(self), self._gen)
