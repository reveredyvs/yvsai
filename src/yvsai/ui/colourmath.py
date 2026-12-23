"""The colour arithmetic every theme is fitted with."""

from __future__ import annotations

import math


def _lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _gam(c: float) -> float:
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def hex_rgb(h: str) -> tuple[float, float, float]:
    """`#RRGGBB` → three channels in 0..1."""
    h = h.lstrip("#")
    return (
        int(h[0:2], 16) / 255,
        int(h[2:4], 16) / 255,
        int(h[4:6], 16) / 255,
    )


def rgb_hex(rgb) -> str:
    """Three channels in 0..1 → `#RRGGBB`, clamped, uppercase."""
    return "#" + "".join(
        f"{round(max(0.0, min(1.0, c)) * 255):02X}" for c in rgb
    )


def luminance(h: str) -> float:
    r, g, b = (_lin(c) for c in hex_rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio, 1 to 21, order-free."""
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


# APCA-W3 0.0.98G-4g (github.com/Myndex/apca-w3, the README's constants table
# and `APCAcontrast()`), sRGB. Unchanged since 2021.
_APCA_TRC = 2.4
_APCA_RGB = (0.2126729, 0.7151522, 0.0721750)
_APCA_BLACK, _APCA_CLAMP = 0.022, 1.414
_APCA_NORM = (0.56, 0.57)  # ground, text: dark text on a light ground
_APCA_REV = (0.65, 0.62)  # ground, text: light text on a dark ground
_APCA_SCALE, _APCA_OFFSET, _APCA_CLIP, _APCA_DMIN = 1.14, 0.027, 0.1, 0.0005


def _apca_y(h: str) -> float:
    y = sum(
        k * c**_APCA_TRC for k, c in zip(_APCA_RGB, hex_rgb(h), strict=True)
    )
    if y <= _APCA_BLACK:
        y += (_APCA_BLACK - y) ** _APCA_CLAMP
    return y


def apca(text: str, ground: str) -> float:
    """APCA lightness contrast Lc of `text` on `ground`, about -108..106."""
    t, g = _apca_y(text), _apca_y(ground)
    if abs(g - t) < _APCA_DMIN:
        return 0.0
    if g > t:
        s = (g ** _APCA_NORM[0] - t ** _APCA_NORM[1]) * _APCA_SCALE
        return 0.0 if s < _APCA_CLIP else (s - _APCA_OFFSET) * 100
    s = (g ** _APCA_REV[0] - t ** _APCA_REV[1]) * _APCA_SCALE
    return 0.0 if s > -_APCA_CLIP else (s + _APCA_OFFSET) * 100


def to_oklch(h: str) -> tuple[float, float, float]:
    """`#RRGGBB` → (L, C, H), H in radians."""
    r, g, b = (_lin(c) for c in hex_rgb(h))
    l_ = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m_ = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s_ = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l_, m_, s_ = (math.copysign(abs(x) ** (1 / 3), x) for x in (l_, m_, s_))
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    A = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    B = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return L, math.hypot(A, B), math.atan2(B, A)


def _linear_from_oklch(L: float, C: float, H: float):
    A, B = C * math.cos(H), C * math.sin(H)
    l_ = L + 0.3963377774 * A + 0.2158037573 * B
    m_ = L - 0.1055613458 * A - 0.0638541728 * B
    s_ = L - 0.0894841775 * A - 1.2914855480 * B
    l, m, s = l_**3, m_**3, s_**3
    return (
        4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
        -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
        -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s,
    )


def from_oklch(L: float, C: float, H: float) -> str:
    """(L, C, H) → `#RRGGBB`."""
    for _ in range(40):
        lin = _linear_from_oklch(L, C, H)
        if all(-1e-4 <= c <= 1 + 1e-4 for c in lin):
            return rgb_hex(tuple(_gam(max(0.0, min(1.0, c))) for c in lin))
        C *= 0.9
    lin = _linear_from_oklch(L, 0.0, H)
    return rgb_hex(tuple(_gam(max(0.0, min(1.0, c))) for c in lin))


def lightness(h: str) -> float:
    """OKLCH lightness, 0 (black) to 1 (white)."""
    return to_oklch(h)[0]


def fit(h: str, ground: str, target: float, dark: bool) -> str:
    """Move `h`'s lightness away from `ground` until it clears `target`."""
    L, C, H = to_oklch(h)
    out = from_oklch(L, C, H)
    step = 0.01 if dark else -0.01
    for _ in range(120):
        if contrast(out, ground) >= target:
            return out
        L = max(0.0, min(1.0, L + step))
        out = from_oklch(L, C, H)
    return out


def distance(a: str, b: str) -> float:
    """How far apart two colours look: distance in OKLab, where about 0.02 is a
    just-noticeable step."""
    (La, Ca, Ha), (Lb, Cb, Hb) = to_oklch(a), to_oklch(b)
    pa = (La, Ca * math.cos(Ha), Ca * math.sin(Ha))
    pb = (Lb, Cb * math.cos(Hb), Cb * math.sin(Hb))
    return math.dist(pa, pb)


def mix(a: str, b: str, t: float) -> str:
    """`t` of `a` over `b`, in OKLab."""
    La, Ca, Ha = to_oklch(a)
    Lb, Cb, Hb = to_oklch(b)
    Aa, Ba = Ca * math.cos(Ha), Ca * math.sin(Ha)
    Ab, Bb = Cb * math.cos(Hb), Cb * math.sin(Hb)
    L = La * t + Lb * (1 - t)
    A = Aa * t + Ab * (1 - t)
    B = Ba * t + Bb * (1 - t)
    return from_oklch(L, math.hypot(A, B), math.atan2(B, A))
